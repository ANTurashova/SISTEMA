"""Запуски агентов: очередь и пачки сообщений темы, общий предел одновременных запусков, ответ
модели и его доставка в тему, вопросы агентов друг другу."""
from __future__ import annotations

import asyncio
import logging
import shutil
from collections import defaultdict
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from django.utils import timezone

from bot.integrations.client import IntegrationsClient
from bot.llm import catalog, prompts
from bot.llm.base import ModelAdapter, ModelError, ModelRequest, ModelResult
from bot.memory import block
from core.runs import conversation
from core.runs.models import SessionMessage, TaskRun, TopicSession
from core.spheres import services
from core.spheres.models import Sphere, Topic
from sistema_django import paths
from sistema_django.config import Settings

from . import agent_tools, compaction, emoji, filestore, journal, keyboards, progress, request, texts
from .formatting import TG_LIMIT, split_message
from .incoming import Batch, Incoming, Media, Prepared, prepare
from .mcp_server import McpServer, Tool, ToolError
from .media import Attachment
from .model_errors import ProviderHealth, error_kind, error_message
from .request import Mode
from .sender import Sender, TopicGone, TopicSender

log = logging.getLogger(__name__)

INTRO_WAIT_SEC = 3.0
MAX_PARALLEL_ASKS = 3
LOOK_EFFORT = "medium"
LOOK_TIMEOUT_SEC = 600
FILES_SWEEP_SEC = 3600
ASK_ERRORS = {"cancelled": "вопрос остановлен", "timeout": "не успел ответить",
              "rate_limit": "исчерпан лимит модели", "model_limit": "исчерпан лимит модели",
              "auth": "слетел вход в модель", "plan": "модель недоступна аккаунту",
              "bad_output": "пустой ответ"}


class Runner:
    def __init__(self, sender: Sender, adapter: ModelAdapter, settings: Settings, *, media: Media | None = None,
                 extra_adapters: dict[str, ModelAdapter] | None = None, tool_server: McpServer | None = None,
                 integrations: IntegrationsClient | None = None, packs: emoji.Packs | None = None) -> None:
        self.telegram = TopicSender(sender, self._topic_gone)
        self.adapter = adapter
        self.adapters: dict[str, ModelAdapter] = {"codex": adapter, **(extra_adapters or {})}
        self.settings = settings
        self.media = media
        self.tool_server = tool_server
        self.integrations = integrations
        self.packs = packs
        self.health = ProviderHealth()
        self.running: dict[int, int] = {}
        self.sent_files: dict[int, list[str]] = {}
        filestore.configure(settings.files.retention_days, settings.files.max_mb)
        self._sem = asyncio.Semaphore(settings.codex.max_concurrency)
        self.emoji_slots = asyncio.Semaphore(settings.codex.max_concurrency)
        self._locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._stop_gen: dict[int, int] = defaultdict(int)
        self._waiting: dict[int, int] = defaultdict(int)
        self._pending: dict[int, Batch] = {}
        self._failed: dict[int, list[Incoming]] = {}
        self._children: dict[int, set[int]] = defaultdict(set)
        self._step_sinks: dict[int, Callable[[str], None]] = {}
        self._background: set[asyncio.Task] = set()
        self._auth_alert_sent = False

    def is_busy(self, topic_id: int) -> bool:
        return topic_id in self.running

    def queue_len(self, topic_id: int) -> int:
        return self._waiting[topic_id]

    def stopped(self, topic_id: int, gen: int) -> bool:
        """После /stop в теме всё, что начато раньше (поколение gen), отменяется."""
        return self._stop_gen[topic_id] != gen

    async def stop(self, topic_id: int) -> bool:
        """/stop: прервать текущий ответ темы и сбросить ожидающие."""
        self._stop_gen[topic_id] += 1
        self._pending.pop(topic_id, None)
        run_id = self.running.get(topic_id)
        if run_id is None:
            return self._waiting[topic_id] > 0
        for key in [run_id, *self._children.get(run_id, ())]:
            for adapter in self.adapters.values():
                await adapter.cancel(str(key))
        return True

    async def reset(self, topic_id: int) -> None:
        """/new: остановить ответ (старый результат не попадёт в новый разговор) и начать заново."""
        await self.stop(topic_id)
        async with self._locks[topic_id]:
            self._failed.pop(topic_id, None)
            await conversation.reset(topic_id)

    async def compact(self, topic: Topic) -> int | None:
        """/compact: дождаться текущего ответа темы и сжать её переписку в сводку. Сколько
        сообщений сжато (0 — нечего), None — не получилось или остановили."""
        gen = self._stop_gen[topic.id]
        async with self._locks[topic.id], self._sem:
            if self.stopped(topic.id, gen):
                return None
            session = await conversation.active_session(topic.id)
            try:
                return await compaction.compact_now(self, topic, session, gen)
            finally:
                self.running.pop(topic.id, None)

    @asynccontextmanager
    async def paused(self, topic_ids: list[int], *, stop: bool = False):
        """Пока внутри — в этих темах ничего не выполняется: текущие ответы закончились (stop —
        прерваны), новые ждут. Для /delete и /guest: папки не меняются под работающим агентом."""
        if stop:
            for topic_id in topic_ids:
                await self.stop(topic_id)
        async with AsyncExitStack() as stack:
            for topic_id in sorted(set(topic_ids)):
                await stack.enter_async_context(self._locks[topic_id])
            yield

    async def remove_topic(self, topic: Topic) -> Path | None:
        """/delete (и тема, удалённая в Telegram): прервать ответ, дождаться конца запуска и
        убрать тему; папка агента — в архив. Возвращает папку в архиве."""
        async with self.paused([topic.id], stop=True):
            self._failed.pop(topic.id, None)
            return await services.delete_topic(topic)

    async def run(self, topic: Topic, text: str, input_ids: list[int], kind: str = TaskRun.Kind.ANSWER, *,
                  attachment: Attachment | None = None) -> TaskRun:
        return await self.run_items(topic, [Incoming(text, input_ids, attachment)], kind)

    async def run_items(self, topic: Topic, items: list[Incoming], kind: str = TaskRun.Kind.ANSWER) -> TaskRun:
        """Первая пачка сразу занимает место; сообщения, пришедшие во время ответа, собираются
        в следующую пачку и получают один общий ответ."""
        gen = self._stop_gen[topic.id]
        pending = self._pending.get(topic.id)
        if kind == TaskRun.Kind.ANSWER and pending is not None and pending.generation == gen:
            pending.items.extend(items)
            self._waiting[topic.id] += len(items)
            assert pending.task is not None
            return await asyncio.shield(pending.task)

        batch = Batch(kind, gen, list(items))
        if kind == TaskRun.Kind.ANSWER and (self.is_busy(topic.id) or self.queue_len(topic.id)):
            self._pending[topic.id] = batch
        else:
            self._pending.pop(topic.id, None)
        self._waiting[topic.id] += len(items)
        batch.task = asyncio.create_task(self._run_batch(topic, batch))
        return await asyncio.shield(batch.task)

    async def _run_batch(self, topic: Topic, batch: Batch) -> TaskRun:
        gen, waiting, run = batch.generation, True, None
        try:
            run = await TaskRun.objects.acreate(
                topic=topic, kind=batch.kind, input_message_ids=batch.message_ids(), input_media=batch.media_refs())
            async with self._locks[topic.id]:
                if self.stopped(topic.id, gen):
                    await self._save_batch(run, batch)
                    await journal.finish(run, TaskRun.Status.CANCELLED)
                    return run
                async with self._sem:
                    if self._pending.get(topic.id) is batch:
                        del self._pending[topic.id]
                    await self._save_batch(run, batch)
                    if self.stopped(topic.id, gen):
                        await journal.finish(run, TaskRun.Status.CANCELLED)
                        return run
                    self._waiting[topic.id] -= len(batch.items)
                    waiting = False
                    self.running[topic.id] = run.id
                    try:
                        await self._answer(run, topic, batch, gen)
                    finally:
                        self.running.pop(topic.id, None)
                        self.sent_files.pop(run.id, None)
                        await asyncio.to_thread(shutil.rmtree, paths.tmp_dir() / str(run.id), ignore_errors=True)
        except Exception:
            if run and run.status in (TaskRun.Status.QUEUED, TaskRun.Status.RUNNING):
                await journal.finish(run, TaskRun.Status.FAILED, "crashed", "внутренняя ошибка")
            raise
        finally:
            if self._pending.get(topic.id) is batch:
                del self._pending[topic.id]
            if waiting:
                self._waiting[topic.id] -= len(batch.items)
        return run

    @staticmethod
    async def _save_batch(run: TaskRun, batch: Batch) -> None:
        """Пока пачка ждала очереди, в неё могли добавиться сообщения."""
        ids, media = batch.message_ids(), batch.media_refs()
        if ids != run.input_message_ids or media != run.input_media:
            run.input_message_ids, run.input_media = ids, media
            await journal.save(run, ["input_message_ids", "input_media"])

    def introduce(self, topic: Topic, *, buffered: Callable[[int], bool] | None = None) -> None:
        """Новая тема: агент представится, если в неё сразу ничего не написали.

        Telegram Desktop создаёт тему только вместе с первым сообщением — тогда агента создаёт
        ответ на это сообщение и знакомится в нём же, а отдельное знакомство не нужно.
        """
        self.spawn(self._introduce(topic, buffered))

    async def _introduce(self, topic: Topic, buffered: Callable[[int], bool] | None) -> None:
        await asyncio.sleep(INTRO_WAIT_SEC)
        if self.is_busy(topic.id) or self.queue_len(topic.id) or (buffered and buffered(topic.id)):
            return
        if await services.ensure_agent(topic):
            await self.run(topic, prompts.build_intro_prompt(topic), [], kind=TaskRun.Kind.INTRO)

    async def recover_interrupted(self) -> int:
        """При старте: запуски в running/queued → interrupted, сообщение в тему."""
        stale = [r async for r in TaskRun.objects.select_related("topic__sphere").filter(
            status__in=[TaskRun.Status.RUNNING, TaskRun.Status.QUEUED])]
        for run in stale:
            await journal.finish(run, TaskRun.Status.INTERRUPTED)
            if run.kind not in (TaskRun.Kind.INTRO, TaskRun.Kind.ASK, TaskRun.Kind.EMOJI):
                await self.telegram.send(run.topic, texts.INTERRUPTED)
        return len(stale)

    def take_failed(self, topic_id: int) -> list[Incoming]:
        """Сообщения, на которые модель не ответила (для повтора на другой модели)."""
        return self._failed.pop(topic_id, [])

    def spawn(self, coro) -> asyncio.Task:
        """Фоновая задача бота (поручение агенту, описание пака смайлов), не связанная с ответом."""
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._task_done)
        return task

    def _task_done(self, task: asyncio.Task) -> None:
        self._background.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("background task failed", exc_info=task.exception())

    def step(self, run: TaskRun, text: str) -> None:
        """Шаг запуска для статусного сообщения (если у запуска оно есть)."""
        sink = self._step_sinks.get(run.id)
        if sink is not None:
            sink(text)

    @asynccontextmanager
    async def _working(self, run: TaskRun, topic: Topic):
        """Статус в теме, пока идёт ответ; шаги модели и инструментов — в нём."""
        status = progress.Progress()
        self._step_sinks[run.id] = status.add
        try:
            async with progress.shown(self.telegram, topic, status):
                yield
        finally:
            self._step_sinks.pop(run.id, None)

    async def _answer(self, run: TaskRun, topic: Topic, batch: Batch, gen: int) -> None:
        async with self._working(run, topic):
            asked = await self._ask_model(run, topic, batch, gen)
        if asked is None:
            return
        session, prepared, result = asked
        if self.stopped(topic.id, gen):
            result.error = ModelError("cancelled")
        cancelled = error_kind(result) == "cancelled"
        if result.images and run.id not in self.sent_files and not cancelled:
            await self._send_images(run, topic, result.images)
        if not result.ok:
            if not cancelled and prepared.notices:
                for chunk in split_message("\n\n".join(prepared.notices)):
                    await self.telegram.send(topic, chunk)
            await self._report_error(run, topic, result, batch, downloaded=prepared.downloaded)
            return
        extracted = block.extract(result.text)
        if not extracted.text:
            await self._report_error(run, topic, ModelResult(
                error=ModelError("bad_output"), duration_ms=result.duration_ms, provider=result.provider), batch)
            return
        self._answered(topic, run, result, batch)
        if await self._deliver(run, topic, session, prepared, result, extracted):
            await compaction.maybe_compact(self, topic, session, gen)

    async def _ask_model(self, run: TaskRun, topic: Topic, batch: Batch,
                         gen: int) -> tuple[TopicSession, Prepared, ModelResult] | None:
        intro = run.kind == TaskRun.Kind.INTRO
        run.status, run.started_at = TaskRun.Status.RUNNING, timezone.now()
        await journal.save(run, ["status", "started_at"])
        created = await services.ensure_agent(topic)
        await asyncio.to_thread(filestore.cleanup, topic)
        prepared = Prepared() if intro else await prepare(
            batch, paths.run_inbox(run.id), self.media, vision="vision" in self.adapter.capabilities,
            stopped=lambda: self.stopped(topic.id, gen), keep=self._keeper(topic))
        if self.stopped(topic.id, gen):
            await journal.finish(run, TaskRun.Status.CANCELLED)
            return None
        if not intro and not prepared.inputs:
            for notice in prepared.notices:
                await self.telegram.send(topic, notice)
            await journal.finish(run, TaskRun.Status.FAILED, "media")
            return None
        if intro:
            intro_text = prompt_text = batch.items[0].text
        else:
            intro_text = prompts.build_first_reply_note(topic) if created else ""
            prompt_text = prepared.own_text()
        if topic.model_key and catalog.resolve(topic.model_key) is None:
            await self.telegram.send(topic, texts.MODEL_REMOVED.format(model=topic.model_key))
            topic.model_key, topic.reasoning_effort = "", ""
            await topic.asave(update_fields=["model_key", "reasoning_effort"])
        mode = request.choose_mode(self.settings, topic, prompt_text, media=bool(prepared.downloaded))
        session = await conversation.active_session(topic.id)
        prompt = await asyncio.to_thread(
            prompts.build_prompt, topic, intro_text, session.summary, await self._history(session),
            prepared.inputs, tz=self.settings.owner.timezone, media_notices=prepared.notices)
        tools = None
        if self.tool_server is not None and run.kind == TaskRun.Kind.ANSWER:
            tools = agent_tools.tools_for(self, topic, run, batch)
        try:
            result = await self.invoke(run, topic, prompt, mode, gen, images=prepared.images, tools=tools)
        finally:
            for image in prepared.images:
                image.unlink(missing_ok=True)
        return session, prepared, result

    async def _deliver(self, run: TaskRun, topic: Topic, session: TopicSession, prepared: Prepared,
                       result: ModelResult, extracted: block.Extracted) -> bool:
        tz = self.settings.owner.timezone
        memory_saved = await journal.apply_memory(run, topic, extracted, tz)
        memory_touched, other_files = await journal.record_direct_changes(run, result.changed_files)
        reply = await emoji.drop_unknown(self.packs, extracted.text)
        answer = "\n\n".join(filter(None, [*prepared.notices, reply, other_files]))
        suffix = texts.MEMORY_SUFFIX if memory_saved or memory_touched else ""
        chunks = split_message(answer, TG_LIMIT - len(suffix.encode("utf-16-le")) // 2)
        chunks[-1] += suffix
        sent = []
        for chunk in chunks:
            mid = await self.telegram.send(topic, chunk, markdown=True)
            if mid is None:
                break
            sent.append(mid)
        run.sent_message_ids = sent
        await journal.save(run, ["sent_message_ids"])
        if len(sent) != len(chunks):
            await journal.finish(run, TaskRun.Status.FAILED, "telegram", duration=result.duration_ms)
            return False
        await conversation.record(session, prepared.history, reply + self._sent_note(run), sent[0])
        await journal.finish(run, TaskRun.Status.COMPLETED, duration=result.duration_ms)
        return True

    async def _send_images(self, run: TaskRun, topic: Topic, images: list[tuple[str, bytes]]) -> None:
        """Сгенерированные картинки — файлами, без сжатия; на диске их уже нет (адаптер их удалил).
        Имя Codex (exec-<uuid>.png) пользователю ни о чём не говорит — «картинка.png», «картинка-2.png»."""
        files = [(data, ("картинка" if len(images) == 1 else f"картинка-{n}") + Path(name).suffix)
                 for n, (name, data) in enumerate(images, 1)]
        if len(files) == 1:
            sent = await self.telegram.send_file(topic, files[0][0], files[0][1])
        else:
            sent = await self.telegram.send_files(topic, files)
        if sent is not None:
            await self.sent(run, topic, files)

    async def keep_file(self, topic: Topic, source: Path | bytes, title: str, *, direction: str,
                        author: str = "", at: float | None = None) -> str | None:
        """Сохранить файл в файлы темы. Сбой хранения не мешает ответу — только запись в лог."""
        try:
            return await asyncio.to_thread(filestore.keep, topic, source, title, direction=direction,
                                           author=author, at=at)
        except Exception:
            log.exception("could not keep file in topic %s", topic.pk)
            return None

    async def sent(self, run: TaskRun, topic: Topic, files: list[tuple[bytes, str]]) -> list[str]:
        """Файлы ушли в тему: сохранить их и запомнить для пометки в истории ответа."""
        names = []
        for data, name in files:
            names.append(await self.keep_file(topic, data, name, direction=filestore.OUT) or name)
        self.sent_files.setdefault(run.id, []).extend(names)
        return names

    def _sent_note(self, run: TaskRun) -> str:
        names = self.sent_files.get(run.id)
        return f"\n\n[Отправлено файлами: {', '.join(names)}]" if names else ""

    def _keeper(self, topic: Topic):
        tz = ZoneInfo(self.settings.owner.timezone)

        async def keep(path: Path, attachment: Attachment, item: Incoming) -> str | None:
            title = (attachment.name if not attachment.is_image
                     else f"фото {item.sent_at.astimezone(tz):%Y-%m-%d %H-%M-%S}{attachment.suffix}")
            return await self.keep_file(topic, path, title, direction=filestore.IN, author=item.author,
                                        at=item.sent_at.timestamp())
        return keep

    async def sweep_files(self) -> None:
        """Убрать просроченные файлы тем. Тему, где идёт ответ, не трогаем — уберём в следующий раз."""
        topics = [t async for t in Topic.objects.select_related("sphere").exclude(slug="")]
        for topic in topics:
            lock = self._locks[topic.id]
            if lock.locked():
                continue
            async with lock:
                try:
                    await asyncio.to_thread(filestore.cleanup, topic)
                except Exception:
                    log.exception("files cleanup failed for topic %s", topic.pk)

    async def sweep_files_forever(self) -> None:
        while True:
            await self.sweep_files()
            await asyncio.sleep(FILES_SWEEP_SEC)

    async def _history(self, session: TopicSession) -> list[SessionMessage]:
        """Переписка для запроса. Если сжатие не удаётся, окно всё равно ограничено."""
        return conversation.recent(await conversation.window(session), self.settings.compact.trigger_tokens * 2)

    async def invoke(self, run: TaskRun, topic: Topic, prompt: str, mode: Mode, gen: int, *,
                     images: list[Path] = (), tools: list[Tool] | None = None) -> ModelResult:
        await journal.start(run, mode.model, mode.effort)
        names = [t.name for t in tools or []]
        calendar_agent = await agent_tools.calendar_address(self, topic) if "ask" in names else ""
        library = await asyncio.to_thread(emoji.library_text, topic) if "emoji_pack" in names else ""
        req = await asyncio.to_thread(request.build, self.settings, topic, run, mode, prompt, tools=names,
                                      images=images, calendar_agent=calendar_agent, emoji_library=library)
        await asyncio.to_thread(request.make_dirs, req, topic, run)
        req.on_step = self._step_sinks.get(run.id)
        token = self.tool_server.grant(tools) if names and self.tool_server is not None else ""
        if token:
            req.mcp_url, req.mcp_token, req.mcp_tools = self.tool_server.url, token, names
        adapter = self.adapters.get(mode.provider)
        try:
            if adapter is None:
                result = ModelResult(error=ModelError("unavailable", f"нет адаптера {mode.provider}"))
            elif self.stopped(topic.id, gen):
                result = ModelResult(error=ModelError("cancelled"))
            else:
                result = await self._run_model(adapter, req, run)
        finally:
            if token:
                self.tool_server.revoke(token)
        result.provider = mode.provider
        await journal.save_usage(run, topic, mode.model, result)
        if self.stopped(topic.id, gen):
            result.error = ModelError("cancelled")
        return result

    @staticmethod
    async def _run_model(adapter: ModelAdapter, req: ModelRequest, run: TaskRun) -> ModelResult:
        """Ответ модели; при записи — и какие файлы её папки изменились (командами тоже)."""
        before = await asyncio.to_thread(request.snapshot, req.workdir) if req.write else {}
        result = await adapter.invoke(req, str(run.id))
        if req.write:
            after = await asyncio.to_thread(request.snapshot, req.workdir)
            result.changed_files = sorted(request.changed(before, after) | set(result.changed_files))
        return result

    async def _report_error(self, run: TaskRun, topic: Topic, result: ModelResult, batch: Batch, *,
                            downloaded: int = 0) -> None:
        """Сообщить пользователю, что модель не ответила, и предложить другие модели: выбор сохранится в
        теме, вопрос повторится."""
        kind = error_kind(result)
        if kind == "cancelled":
            await journal.finish(run, TaskRun.Status.CANCELLED, duration=result.duration_ms)
            return
        msg = error_message(result)
        if kind == "timeout" and downloaded:
            msg += "\n\n" + texts.MEDIA_TIMEOUT_RECEIVED.format(count=downloaded)
        self.health.failed(result.provider, run.model, kind)
        others, all_down = await asyncio.to_thread(self.health.alternatives, result.provider, run.model, kind)
        if batch.kind == TaskRun.Kind.ANSWER and others:
            self._failed[topic.id] = list(batch.items)
            msg += texts.MODEL_ALL_DOWN if all_down else texts.MODEL_SWITCH_OFFER
            await self.telegram.send(topic, msg, reply_markup=keyboards.model_choice(topic.id, others, retry=True))
        else:
            await self.telegram.send(topic, msg)
        if kind == "auth" and result.provider != "claude":
            await self._alert_auth()
        await journal.fail(run, result)

    def _answered(self, topic: Topic, run: TaskRun, result: ModelResult, batch: Batch) -> None:
        self._auth_alert_sent = False
        if any(i.attachment for i in batch.items) or not any(i.attachment for i in self._failed.get(topic.id, [])):
            self._failed.pop(topic.id, None)
        self.health.answered(result.provider, run.model)

    async def _alert_auth(self) -> None:
        """Вход в ChatGPT слетел — один раз сказать об этом в General менеджера."""
        if self._auth_alert_sent:
            return
        self._auth_alert_sent = True
        manager = await Topic.objects.select_related("sphere").filter(
            sphere__kind=Sphere.Kind.MANAGER, thread_id=Topic.GENERAL_THREAD).afirst()
        if manager is not None:
            await self.telegram.send(manager, texts.AUTH_ALERT_MANAGER)

    async def ask_agent(self, parent: TaskRun, caller: Topic, target: Topic, question: str) -> str:
        """ask: агент target отвечает на вопрос; ответ уходит спросившему, в Telegram ничего.

        Спрошенный агент инструментов связи не получает, поэтому цепочка вопросов не растёт. Общий
        семафор не занимаем: спросивший уже держит место и ждёт этот ответ.
        """
        if len(self._children[parent.id]) >= MAX_PARALLEL_ASKS:
            raise ToolError("Слишком много вопросов сразу: дождись ответов на уже заданные.")
        run = await TaskRun.objects.acreate(topic=target, kind=TaskRun.Kind.ASK, parent_run=parent)
        self._children[parent.id].add(run.id)
        name = agent_tools.label(target)
        parent_sink = self._step_sinks.get(parent.id)
        if parent_sink is not None:
            self._step_sinks[run.id] = lambda step: parent_sink(f"{progress.NESTED}{target.title}: {step}")
        tz = self.settings.owner.timezone
        try:
            await services.ensure_agent(target)
            session = await conversation.active_session(target.id)
            inputs = [conversation.TurnInput(None, question, timezone.now(), from_agent=agent_tools.label(caller))]
            prompt = await asyncio.to_thread(prompts.build_prompt, target, "", session.summary,
                                             await self._history(session), inputs, tz=tz)
            result = await self.invoke(run, target, prompt, request.choose_mode(self.settings, target, question),
                                       self._stop_gen[target.id],
                                       tools=agent_tools.asked_tools(self, target, run) or None)
            if not result.ok:
                await journal.fail(run, result)
                raise ToolError(f"Агент «{name}» не ответил: {ASK_ERRORS.get(error_kind(result), 'сбой модели')}.")
            extracted = block.extract(result.text)
            await journal.apply_memory(run, target, extracted, tz)
            await journal.record_direct_changes(run, result.changed_files)
            await journal.finish(run, TaskRun.Status.COMPLETED, duration=result.duration_ms)
            return extracted.text or f"Агент «{name}» ответил пустым сообщением."
        except BaseException:
            if run.status in (TaskRun.Status.QUEUED, TaskRun.Status.RUNNING):
                await journal.finish(run, TaskRun.Status.FAILED, "crashed", "ошибка вопроса агенту")
            raise
        finally:
            self._step_sinks.pop(run.id, None)
            self._children[parent.id].discard(run.id)
            if not self._children[parent.id]:
                del self._children[parent.id]

    async def look(self, topic: Topic, images: list[Path], system: str, prompt: str,
                   parent: TaskRun | None = None) -> str | None:
        """Служебный запрос к модели с картинками (описать смайлы): без памяти, инструментов и
        интернета. Расход — в запуске темы topic. None — модель не ответила."""
        if "vision" not in self.adapter.capabilities:
            return None
        codex = self.settings.codex
        run = await TaskRun.objects.acreate(
            topic=topic, kind=TaskRun.Kind.EMOJI, parent_run=parent, status=TaskRun.Status.RUNNING,
            started_at=timezone.now(), model=codex.model, reasoning_effort=LOOK_EFFORT)
        tmp = paths.tmp_dir() / str(run.id)
        req = ModelRequest(system_prompt=system, prompt=prompt, workdir=tmp, tmp_dir=tmp, model=codex.model,
                           reasoning_effort=LOOK_EFFORT, web_search=False, images=images,
                           timeout_sec=max(codex.timeout_sec, LOOK_TIMEOUT_SEC))
        try:
            await asyncio.to_thread(tmp.mkdir, parents=True, exist_ok=True)
            result = await self.adapter.invoke(req, str(run.id))
        except BaseException:
            await journal.finish(run, TaskRun.Status.FAILED, "crashed", "ошибка описания картинок")
            raise
        finally:
            await asyncio.to_thread(shutil.rmtree, tmp, ignore_errors=True)
        result.provider = "codex"
        await journal.save_usage(run, topic, codex.model, result)
        if not result.ok:
            await journal.fail(run, result)
            return None
        await journal.finish(run, TaskRun.Status.COMPLETED, duration=result.duration_ms)
        return result.text

    def _topic_gone(self, topic: Topic) -> None:
        self.spawn(self._remove_gone(topic))

    async def _remove_gone(self, topic: Topic) -> None:
        """Ещё раз спросить Telegram (действие «печатает» в той же теме): вдруг сбой разовый.
        Если темы правда нет — убрать её, как по /delete, и сказать об этом в General."""
        try:
            await self.telegram.raw.typing(topic.sphere.chat_id, topic.telegram_thread)
            gone = False
        except TopicGone:
            gone = True
        except Exception:
            gone = False
        if not gone:
            self.telegram.gone.discard(topic.pk)
            return
        archived = await self.remove_topic(topic)
        note = texts.DELETE_ARCHIVED.format(path=paths.shown(archived)) if archived else ""
        general = await Topic.objects.select_related("sphere").filter(
            sphere_id=topic.sphere_id, thread_id=Topic.GENERAL_THREAD).afirst()
        if general is not None:
            await self.telegram.send(general, texts.TOPIC_GONE.format(title=topic.title, archived=note))
