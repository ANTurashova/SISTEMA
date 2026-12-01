"""Сжатие разговора: старшая часть переписки уходит в сводку, свежая (около половины порога)
остаётся дословно."""
from __future__ import annotations

import asyncio
import shutil
from typing import TYPE_CHECKING

from bot.llm import prompts
from bot.llm.base import ModelError
from bot.memory import block
from core.runs import conversation
from core.runs.models import TaskRun, TopicSession
from core.spheres.models import Topic
from core.tokens import estimate_tokens
from sistema_django import paths

from . import journal, progress, texts
from .request import Mode

if TYPE_CHECKING:
    from .runner import Runner


def _due(runner: Runner, session: TopicSession, messages: list) -> bool:
    failed_at = session.compact_failed_window
    return (len(messages) > conversation.KEEP_RECENT
            and (failed_at is None or len(messages) >= failed_at + conversation.COMPACT_BACKOFF)
            and sum(estimate_tokens(m.text) for m in messages) > runner.settings.compact.trigger_tokens)


async def _postpone(session: TopicSession, size: int) -> None:
    """Следующая попытка — не после каждого ответа, а через COMPACT_BACKOFF сообщений."""
    session.compact_failed_window = size
    await session.asave(update_fields=["compact_failed_window"])


async def maybe_compact(runner: Runner, topic: Topic, session: TopicSession, gen: int) -> None:
    """После ответа: если переписка выросла за порог, сжать старшую часть."""
    messages = await conversation.window(session)
    if runner.stopped(topic.id, gen) or not _due(runner, session, messages):
        return
    old, _ = conversation.split_for_compact(messages, runner.settings.compact.trigger_tokens // 2)
    if old:
        await _compact(runner, topic, session, gen, old, len(messages), manual=False)


async def compact_now(runner: Runner, topic: Topic, session: TopicSession, gen: int) -> int | None:
    """/compact: в сводку уходит всё, кроме последних сообщений (не меньше KEEP_RECENT, начиная с
    сообщения собеседника). Порог не нужен. Память в файлах при ручном сжатии не меняется.
    Возвращает, сколько сообщений сжато (0 — нечего), None — не получилось."""
    messages = await conversation.window(session)
    old, _ = conversation.split_for_compact(messages, 0)
    if not old:
        return 0
    return await _compact(runner, topic, session, gen, old, len(messages), manual=True)


async def _compact(runner: Runner, topic: Topic, session: TopicSession, gen: int, old: list,
                   size: int, *, manual: bool) -> int | None:
    tz = runner.settings.owner.timezone
    prompt = prompts.build_prompt(topic, "", session.summary, old, [], compact=True, tz=tz)
    run = await TaskRun.objects.acreate(topic=topic, kind=TaskRun.Kind.COMPACT)
    runner.running[topic.id] = run.id
    light = runner.settings.codex.light
    try:
        async with progress.shown(runner.telegram, topic, progress.Progress()):
            result = await runner.invoke(run, topic, prompt, Mode(light.model, light.reasoning_effort, "light"), gen)
        if not result.error:
            extracted = block.extract(result.text)
            if not extracted.text or len(extracted.text) > conversation.SUMMARY_MAX_CHARS:
                result.error = ModelError("bad_output", "нет сводки или сводка слишком длинная")
        if result.error:
            await journal.fail(run, result)
            if result.error.kind != "cancelled":
                if not manual:
                    await _postpone(session, size)
                await runner.telegram.send(topic, texts.COMPACT_FAILED)
            return None
        await conversation.save_summary(session, extracted.text, old)
        memory_saved = False if manual else await journal.apply_memory(run, topic, extracted, tz)
        await runner.telegram.send(topic, texts.COMPACT_DONE.format(count=len(old))
                                   + (texts.MEMORY_SUFFIX if memory_saved else ""))
        await journal.finish(run, TaskRun.Status.COMPLETED, duration=result.duration_ms)
        return len(old)
    except Exception:
        await journal.finish(run, TaskRun.Status.FAILED, "crashed", "ошибка сжатия")
        if not manual:
            await _postpone(session, size)
        raise
    finally:
        await asyncio.to_thread(shutil.rmtree, paths.tmp_dir() / str(run.id), ignore_errors=True)
