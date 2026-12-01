"""Инструменты SISTEMA для агентов: список агентов, вопрос агенту (ask), поручение (send),
отправка файлов в тему (send_file); для ответа к ним добавляются Календарь, Яндекс Трекер
(каждый — только своей теме) и смайлы.

Права проверяет бот:
- агент сферы обращается только к агентам своей сферы;
- агенты менеджера — к своим агентам и к агентам любой сферы;
- агент Календаря (bot/calendar.py) открыт всем сферам, кроме гостевых;
- спрошенный через ask агент инструментов связи не получает (цепочка вопросов не растёт);
  агенты Календаря и Трекера при этом могут читать свой сервис;
- поручения по цепочке ограничены MAX_HOPS, чтобы агенты не гоняли их по кругу.
"""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from bot.integrations.models import PendingAction
from bot.llm import prompts
from bot.llm.base import SEND_FILE_DESCRIPTION, SEND_FILE_SCHEMA, SEND_FILES_MAX
from core.runs.models import TaskRun
from core.spheres.models import Sphere, Topic
from sistema_django import paths

from . import access, calendar, emoji, keyboards, texts, tracker
from .formatting import split_message
from .incoming import Batch, Incoming
from .mcp_server import Tool, ToolError

if TYPE_CHECKING:
    from .runner import Runner

MAX_HOPS = 2
MAX_TEXT = 4000
MANAGER_REF = "manager"

_AGENT_PROP = {"type": "string", "description": "адрес агента: имя папки (aptechka) или сфера/имя"}


def label(topic: Topic) -> str:
    return f"{topic.sphere.title} / {topic.title}"


def _short_label(caller: Topic, target: Topic) -> str:
    """Агент своего гиперчата — просто название темы, чужого — «Сфера / Тема»."""
    return target.title if target.sphere_id == caller.sphere_id else label(target)


def address(caller: Topic, target: Topic) -> str:
    if target.sphere_id == caller.sphere_id:
        return target.slug
    ref = MANAGER_REF if target.sphere.kind == Sphere.Kind.MANAGER else target.sphere.slug
    return f"{ref}/{target.slug}"


async def resolve(caller: Topic, ref: str, open_ids: frozenset[int] = frozenset()) -> Topic:
    """open_ids — агенты, открытые всем сферам владельца (Календарь); гостевым сферам — нет."""
    ref = (ref or "").strip().strip("/").removeprefix("agents/")
    if not ref:
        raise ToolError("Не указан агент. Список агентов — инструмент agents.")
    where, _, slug = ref.rpartition("/")
    slug = slug.strip()
    if not where or where == caller.sphere.slug:
        sphere = caller.sphere
    elif where == MANAGER_REF:
        sphere = await Sphere.objects.filter(kind=Sphere.Kind.MANAGER).afirst()
    else:
        sphere = await Sphere.objects.filter(kind=Sphere.Kind.SPHERE, slug=where, guest_name="").afirst()
    if sphere is None:
        raise ToolError(f"Нет сферы «{where}». Список агентов — инструмент agents.")
    target = await Topic.objects.select_related("sphere").filter(sphere=sphere, slug=slug).afirst()
    is_open = target is not None and target.pk in open_ids and not caller.sphere.is_guest
    if not access.can_reach(caller, sphere) and not is_open:
        raise ToolError("Агенты других сфер тебе недоступны: обращаться можно только к агентам своей сферы.")
    if target is None:
        raise ToolError(f"Нет агента «{ref}». Список агентов — инструмент agents.")
    if target.pk == caller.pk:
        raise ToolError("Это ты сама.")
    return target


async def list_agents(caller: Topic, open_ids: frozenset[int] = frozenset()) -> str:
    if access.is_manager(caller):
        spheres = [caller.sphere] + [s async for s in Sphere.objects.filter(kind=Sphere.Kind.SPHERE,
                                                                            guest_name="").order_by("title")]
    else:
        spheres = [caller.sphere]
    blocks = []
    for sphere in spheres:
        topics = [t async for t in Topic.objects.select_related("sphere").filter(sphere=sphere)
                  .exclude(slug="").exclude(pk=caller.pk).order_by("thread_id")]
        if sphere.pk == caller.sphere_id:
            head = "Агенты твоего гиперчата (адрес — имя):"
        else:
            head = f"Сфера «{sphere.title}» (адрес — {sphere.slug}/имя):"
        lines = []
        for t in topics:
            role = await asyncio.to_thread(prompts.agent_role, t)
            lines.append(f"- {address(caller, t)} — «{t.title}»: {role[:200] or 'роль не задана'}")
        blocks.append(head + "\n" + ("\n".join(lines) or "- (других агентов нет)"))
    if not access.is_manager(caller) and not caller.sphere.is_guest:
        shared = [t async for t in Topic.objects.select_related("sphere").filter(pk__in=open_ids)
                  .exclude(sphere=caller.sphere)]
        if shared:
            blocks.append("Агенты, открытые всем сферам:\n" + "\n".join(
                f"- {address(caller, t)} — «{label(t)}»" for t in shared))
    return "\n\n".join(blocks)


async def open_topic_ids(runner: Runner) -> frozenset[int]:
    """Агенты, к которым может обратиться агент любой сферы (кроме гостевых): тема Календаря."""
    if runner.integrations is None:
        return frozenset()
    topic = await calendar.find_calendar_topic(runner.settings)
    return frozenset({topic.id}) if topic else frozenset()


async def calendar_address(runner: Runner, caller: Topic) -> str:
    """Адрес агента Календаря — для остальных агентов владельца: о календаре спрашивают его."""
    if runner.integrations is None or caller.sphere.is_guest:
        return ""
    cal = await calendar.find_calendar_topic(runner.settings)
    return address(caller, cal) if cal is not None and cal.pk != caller.pk else ""


def tools_for(runner: Runner, caller: Topic, run: TaskRun, batch: Batch) -> list[Tool]:
    """Все инструменты ответа агента caller на пачку сообщений."""
    return [*link_tools(runner, caller, run, batch.hop()),
            *calendar_tools(runner, caller, run, write=True),
            *tracker_tools(runner, caller, run, write=True),
            *emoji.tools_for(runner, caller, run, batch.emoji_ids())]


def asked_tools(runner: Runner, target: Topic, run: TaskRun) -> list[Tool]:
    """Агенту, которого спросили через ask: только чтение своего внешнего сервиса."""
    return [*calendar_tools(runner, target, run, write=False), *tracker_tools(runner, target, run, write=False)]


def tracker_tools(runner: Runner, caller: Topic, run: TaskRun, *, write: bool) -> list[Tool]:
    """Яндекс Трекер — только агенту темы Трекера. write=False — только чтение (его спросили)."""
    if (runner.integrations is None or runner.tool_server is None or caller.sphere.is_guest
            or not tracker.is_tracker_topic(runner.settings, caller)):
        return []
    return tracker.tools_for(runner.integrations, caller, lambda s: runner.step(run, s),
                             _proposer(runner, tracker.SERVICE, tracker.VERB), write=write,
                             tz_name=runner.settings.owner.timezone)


def _proposer(runner: Runner, service: str, verbs: dict[str, str]):
    async def propose(topic: Topic, kind: str, text: str, payload: dict) -> None:
        """Изменение во внешнем сервисе — сообщение с кнопками; выполнится после нажатия пользователя."""
        action = await PendingAction.objects.acreate(topic=topic, service=service, kind=kind,
                                                     payload=payload, preview=text)
        mid = await runner.telegram.send(topic, text, reply_markup=keyboards.action_confirm(action.id, verbs[kind]))
        if mid is None:
            action.status = PendingAction.Status.FAILED
            await action.asave(update_fields=["status"])
            raise ToolError("Не получилось показать пользователю кнопку подтверждения в Telegram.")
        action.message_id = mid
        await action.asave(update_fields=["message_id"])
    return propose


def calendar_tools(runner: Runner, caller: Topic, run: TaskRun, *, write: bool) -> list[Tool]:
    """Google Календарь — только агенту темы Календаря. write=False — только чтение (его спросили)."""
    if (runner.integrations is None or runner.tool_server is None
            or not calendar.is_calendar_topic(runner.settings, caller)):
        return []
    return calendar.tools_for(runner.integrations, runner.settings, caller, lambda s: runner.step(run, s),
                              _proposer(runner, "calendar", calendar.VERB), write=write)


def link_tools(runner: Runner, caller: Topic, run: TaskRun, hop: int) -> list[Tool]:
    """Связь с другими агентами и отправка файлов."""

    async def agents(args: dict) -> str:
        runner.step(run, "👥 смотрю список агентов")
        return await list_agents(caller, await open_topic_ids(runner))

    async def ask(args: dict) -> str:
        target = await resolve(caller, args.get("agent", ""), await open_topic_ids(runner))
        question = _text(args.get("question"))
        runner.step(run, f"💬 спрашиваю «{_short_label(caller, target)}»")
        return await runner.ask_agent(run, caller, target, question)

    async def send(args: dict) -> str:
        """Поручение появляется в теме агента, и он отвечает там, как на сообщение пользователя."""
        target = await resolve(caller, args.get("agent", ""), await open_topic_ids(runner))
        text = _text(args.get("text"))
        runner.step(run, f"📨 передаю поручение «{_short_label(caller, target)}»")
        who = label(caller)
        ids = []
        for chunk in split_message(texts.AGENT_MESSAGE.format(who=who, text=text)):
            mid = await runner.telegram.send(target, chunk)
            if mid is None and target.pk in runner.telegram.gone:
                raise ToolError(f"Темы агента «{target.title}» больше нет в Telegram: бот убирает его из SISTEMA.")
            if mid is None:
                raise ToolError("Не получилось отправить сообщение в тему агента.")
            ids.append(mid)
        runner.spawn(runner.run_items(target, [Incoming(text, ids, from_agent=who, hop=hop + 1)]))
        return (f"Поручение отправлено агенту «{label(target)}». Он выполнит его в своей теме, "
                "там же появится его ответ.")

    async def send_file(args: dict) -> str:
        """Один файл (path) или несколько (paths) — несколько приходят одним сообщением-альбомом."""
        run_dirs = [paths.run_inbox(run.id), paths.run_outbox(run.id)]
        found = [await asyncio.to_thread(access.sendable_file, caller, raw, run_dirs) for raw in _file_args(args)]
        files = list(dict.fromkeys(found))
        caption = (args.get("caption") if isinstance(args.get("caption"), str) else "").strip()
        names = ", ".join(p.name for p in files)
        runner.step(run, f"📎 отправляю {names}")
        data = [(await asyncio.to_thread(p.read_bytes), p.name) for p in files]
        if len(data) == 1:
            sent = await runner.telegram.send_file(caller, data[0][0], data[0][1], caption)
        else:
            sent = await runner.telegram.send_files(caller, data, caption)
        if sent is None:
            raise ToolError("Не получилось отправить в Telegram: " + ("файл." if len(data) == 1 else "файлы."))
        await runner.sent(run, caller, data)
        return f"Файл {names} отправлен в тему." if len(files) == 1 else f"Файлы отправлены в тему: {names}."

    tools = [
        Tool("send_file", SEND_FILE_DESCRIPTION, SEND_FILE_SCHEMA, send_file),
        Tool("agents", "Список агентов, к которым можно обратиться: адрес, название и роль.",
             {"type": "object", "properties": {}}, agents),
        Tool("ask", "Спросить другого агента и получить его ответ. Он отвечает по своей памяти и "
             "файлам; в его теме ничего не появляется. Дай в вопросе весь нужный контекст.",
             {"type": "object", "properties": {
                 "agent": _AGENT_PROP,
                 "question": {"type": "string", "description": "вопрос с нужным контекстом"}},
              "required": ["agent", "question"]}, ask),
    ]
    if hop < MAX_HOPS:
        tools.append(Tool(
            "send", "Передать поручение другому агенту: сообщение появится в его теме, и он выполнит "
            "его там. Дай в поручении весь нужный контекст — агент не видит этот разговор.",
            {"type": "object", "properties": {
                "agent": _AGENT_PROP,
                "text": {"type": "string", "description": "поручение с нужным контекстом"}},
             "required": ["agent", "text"]}, send))
    return tools


def _file_args(args: dict) -> list:
    """Пути для send_file: path и/или список paths."""
    raw = args.get("paths")
    many = raw if isinstance(raw, list) else [raw] if isinstance(raw, str) else []
    given = [*([args["path"]] if args.get("path") else []), *many]
    if not given:
        raise ToolError("Не указан путь к файлу: path — для одного файла, paths — для нескольких.")
    if len(given) > SEND_FILES_MAX:
        raise ToolError(f"Не больше {SEND_FILES_MAX} файлов за вызов: остальные пришли следующим вызовом.")
    return given


def _text(value) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise ToolError("Пустой текст.")
    if len(text) > MAX_TEXT:
        raise ToolError(f"Слишком длинно: не больше {MAX_TEXT} символов.")
    return text
