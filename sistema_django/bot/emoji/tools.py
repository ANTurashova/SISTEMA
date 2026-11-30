"""Смайлы в работе агента: пометка о смайлах в сообщении пользователя, проверка смайлов в ответе и
инструменты emoji_* (смотреть и искать, прислать пак на выбор, запомнить и убрать)."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING

from bot.mcp_server import Tool, ToolError
from core.spheres.models import Topic

from . import library
from .describe import describe, load_info, stale
from .library import NAME_RE, find_entry, read
from .render import MARKUP_RE, find_text, offer_chunks, pack_text
from .telegram import Pack, PackError, Packs

if TYPE_CHECKING:
    from bot.runner import Runner
    from core.runs.models import TaskRun

log = logging.getLogger(__name__)

PACK_WAIT_SEC = 150
LINK_RE = re.compile(r"(?:t\.me|telegram\.me)/(?:addemoji|addstickers)/([A-Za-z0-9_]+)", re.I)


async def drop_unknown(packs: Packs | None, text: str) -> str:
    """Смайлы, которых Telegram не знает (агент ошибся в id), → обычный эмодзи из скобок.
    Иначе Telegram отклонит всё сообщение (DOCUMENT_INVALID) и не покажет ни одного смайла."""
    ids = [m.group(2) for m in MARKUP_RE.finditer(text)]
    if packs is None or not ids:
        return text
    try:
        known = await packs.existing(ids)
    except Exception as exc:
        log.warning("custom emoji check failed: %s", exc)
        return text
    unknown = set(ids) - known
    if unknown:
        log.warning("answer has unknown custom emoji ids: %s", ", ".join(sorted(unknown)))
    return MARKUP_RE.sub(lambda m: m.group(0) if m.group(2) in known else m.group(1), text)


def custom_emoji_ids(*entity_lists) -> list[str]:
    return list(dict.fromkeys(e.custom_emoji_id for entities in entity_lists for e in entities or []
                              if e.type == "custom_emoji" and e.custom_emoji_id))


async def remember_from(runner: Runner, topic: Topic, ids: list[str]) -> str:
    """Смайлы в сообщении: из каких паков и что с ними в библиотеке сферы — пометка для агента.
    Сам бот ничего не сохраняет и не запускает описание."""
    packs = runner.packs
    if packs is None or not ids:
        return ""
    try:
        sets = await packs.set_names(ids)
    except Exception as exc:
        log.warning("custom emoji lookup failed: %s", exc)
        return ""
    data = await asyncio.to_thread(read, topic)
    notes = []
    for name in dict.fromkeys(sets.values()):
        try:
            pack = await packs.pack(name)
        except Exception as exc:
            log.warning("sticker set %s failed: %s", name, exc)
            continue
        mine = [i for i, n in sets.items() if n == name]
        entry = find_entry(data["packs"], name)
        if entry is None:
            state = "нет в библиотеке сферы"
        elif "chosen" not in entry:
            state = "весь пак в библиотеке"
        else:
            state = (f"в библиотеке выбрано {len(entry['chosen'])} из {len(pack.emoji)}, из присланных в "
                     f"выборе {sum(i in entry['chosen'] for i in mine)}")
        if any(o.lower() == name.lower() for o in data["offers"]):
            state += "; ты ждёшь выбора пользователя из этого пака"
        notes.append(f"«{pack.title}» ({pack.name}): смайлов в сообщении {len(mine)}, {state}")
    note = f"[Бот: премиум-смайлы из паков: {'; '.join(notes)}]" if notes else ""
    return note


def tools_for(runner: Runner, caller: Topic, run: TaskRun, incoming: list[str] | None = None) -> list[Tool]:
    """incoming — id премиум-смайлов из самих новых сообщений, без цитат."""
    packs = runner.packs
    if packs is None:
        return []

    async def get(raw) -> Pack:
        name = pack_name(raw)
        try:
            pack = await packs.pack(name)
        except PackError as exc:
            raise ToolError(str(exc)) from None
        if not pack.is_emoji:
            raise ToolError(f"«{pack.title}» — пак обычных стикеров: их нельзя вставить в текст. "
                            "Нужен пак смайлов (ссылка t.me/addemoji/…).")
        return pack

    async def by_pack(args: dict) -> list[tuple[Pack, list[str]]]:
        """Смайлы из сообщений пользователя (what=message) или перечисленные id (what=ids), по пакам."""
        if args.get("what") == "ids":
            raw = args.get("ids") if isinstance(args.get("ids"), list) else []
            ids = list(dict.fromkeys(str(i).strip() for i in raw if str(i).strip().isdigit()))
            if not ids:
                raise ToolError("ids — список id смайлов (цифры из разметки tg://emoji?id=…).")
        else:
            ids = incoming or []
            if not ids:
                raise ToolError("В сообщении пользователя нет премиум-смайлов. Если он написал «все» — "
                                "what=all и имя пака; если речь о смайлах из библиотеки или твоего "
                                "ответа — what=ids и их id.")
        sets = await packs.set_names(ids)
        names = list(dict.fromkeys(sets.values()))
        if args.get("pack"):
            names = [n for n in names if n.lower() == pack_name(args["pack"]).lower()]
        if not names:
            raise ToolError("Таких смайлов в Telegram нет." if args.get("what") == "ids"
                            else "Смайлов из этого пака в сообщении пользователя нет.")
        return [(await get(n), [i for i in ids if sets.get(i) == n]) for n in names]

    def note_of(args: dict) -> str:
        return args.get("note").strip() if isinstance(args.get("note"), str) else ""

    async def described(pack: Pack, ids: list[str] | None) -> tuple[dict, str]:
        """Описания нужных смайлов; None — только для явно запрошенного целого пака."""
        info = await asyncio.to_thread(load_info, pack.name)
        if not stale(pack, info, ids):
            return info, ""
        runner.step(run, f"🔍 разглядываю смайлы из «{pack.title}»")
        task = runner.spawn(describe(runner, caller, pack, run, ids=ids))
        try:
            info = await asyncio.wait_for(asyncio.shield(task), PACK_WAIT_SEC)
        except asyncio.TimeoutError:
            return await asyncio.to_thread(load_info, pack.name), (
                "\n\n(Описания ещё готовятся в фоне. Не жди повторно в этом ответе.)")
        late = "\n\n(Не все описания удалось получить. Не угадывай по заготовкам.)" if stale(pack, info, ids) else ""
        return info, late

    async def emoji_pack(args: dict) -> str:
        pack = await get(args.get("pack"))
        entry = find_entry(await asyncio.to_thread(library.load, caller), pack.name)
        ids = None
        if args.get("whole") is not True:
            sent = set(incoming or [])
            ids = [eid for _, eid in pack.emoji if eid in sent]
            if not ids:
                if entry is None:
                    raise ToolError("В библиотеке нет этого пака и пользователь не прислал из него смайлы. "
                                    "Весь пак описывай только по отдельной просьбе (whole=true).")
                ids = entry.get("chosen")
        info, late = await described(pack, ids)
        return pack_text(pack, info, entry, ids=ids) + late

    async def emoji_find(args: dict) -> str:
        query = args.get("query") if isinstance(args.get("query"), str) else ""
        runner.step(run, f"✨ ищу смайлы: {query[:40]}")
        return await asyncio.to_thread(find_text, caller, query)

    async def emoji_offer(args: dict) -> str:
        pack = await get(args.get("pack"))
        runner.step(run, f"✨ присылаю пак «{pack.title}» на выбор")
        for chunk in offer_chunks(pack):
            if await runner.telegram.send(caller, chunk, markdown=True) is None:
                raise ToolError("Не получилось отправить пак в Telegram.")
        await asyncio.to_thread(library.add_offer, caller, pack.name)
        return (f"Пак «{pack.title}» ({len(pack.emoji)} смайлов) и просьба выбрать уже в теме. Не повторяй "
                "смайлы в ответе: коротко скажи, что ждёшь его выбора.")

    async def emoji_keep(args: dict) -> str:
        what = args.get("what")
        if what == "all":
            pack = await get(args.get("pack"))
            runner.step(run, f"✨ запоминаю пак «{pack.title}»")
            result = await asyncio.to_thread(library.keep_all, caller, pack, note_of(args))
            runner.spawn(describe(runner, caller, pack))
            return "Запомнила: " + result
        if what not in ("message", "ids"):
            raise ToolError(WHAT_ERROR)
        selection = await by_pack(args)
        results = []
        for pack, ids in selection:
            runner.step(run, f"✨ запоминаю смайлы из «{pack.title}»")
            results.append(await asyncio.to_thread(library.keep_some, caller, pack, ids, note_of(args)))
        result = "Запомнила: " + "; ".join(results)
        if len(selection) > 1:
            for pack, ids in selection:
                runner.spawn(describe(runner, caller, pack, run, ids=ids))
            return result + "\nНедостающие описания только выбранных смайлов готовятся в фоне."
        pack, ids = selection[0]
        info, late = await described(pack, ids)
        entry = find_entry(await asyncio.to_thread(library.load, caller), pack.name)
        return result + "\n\n" + pack_text(pack, info, entry, ids=ids) + late

    async def emoji_drop(args: dict) -> str:
        what = args.get("what")
        if what == "all":
            name = pack_name(args.get("pack"))
            runner.step(run, "✨ убираю пак")
            return await asyncio.to_thread(library.drop_pack, caller, name)
        if what not in ("message", "ids"):
            raise ToolError(WHAT_ERROR)
        results = []
        for pack, ids in await by_pack(args):
            runner.step(run, f"✨ убираю смайлы из «{pack.title}»")
            results.append(await asyncio.to_thread(library.drop_some, caller, pack, ids))
        return "; ".join(results)

    pack_prop = {"type": "string", "description": "имя пака или ссылка t.me/addemoji/имя"}
    what_prop = {"type": "string", "enum": ["message", "ids", "all"],
                 "description": "message — смайлы из сообщения пользователя (бот берёт их сам); ids — смайлы "
                                "по id (из библиотеки, emoji_pack или твоих ответов); all — весь пак"}
    ids_prop = {"type": "array", "items": {"type": "string"}, "description": "при what=ids: id смайлов"}
    return [
        Tool("emoji_pack", "Смайлы пака с описанием, разметкой и составными картинками. По умолчанию "
             "только присланные пользователем из этого пака или сохранённые в библиотеке сферы.",
             {"type": "object", "properties": {"pack": pack_prop, "whole": {
                 "type": "boolean", "description": "true — весь пак, только по явной просьбе или при поиске новых паков"}},
              "required": ["pack"]}, emoji_pack),
        Tool("emoji_find", "Найти по описанию смайлы, которые можно брать в этой сфере (из библиотеки).",
             {"type": "object", "properties": {
                 "query": {"type": "string", "description": "что ищем словами: «тыква», «белое сердце», «буква А»"}},
              "required": ["query"]}, emoji_find),
        Tool("emoji_offer", "Прислать пользователю весь пак сообщениями, чтобы он выбрал смайлы: скопирует, "
             "удалит лишние и пришлёт обратно (или напишет «все» / «никакие»).",
             {"type": "object", "properties": {"pack": pack_prop}, "required": ["pack"]}, emoji_offer),
        Tool("emoji_keep", "Запомнить в библиотеке сферы: смайлы из сообщения пользователя (what=message), смайлы "
             "по id (what=ids) или весь пак (what=all, нужен pack). Описывает только сохранённое; для нескольких "
             "паков вызывай один раз без фильтра pack, их описания готовятся в фоне.",
             {"type": "object", "properties": {
                 "what": what_prop, "ids": ids_prop,
                 "pack": {"type": "string", "description": "имя пака или ссылка; при message — только этот пак "
                          "(необязательно)"},
                 "note": {"type": "string", "description": "к чему подходит, коротко (необязательно)"}},
              "required": ["what"]}, emoji_keep),
        Tool("emoji_drop", "Убрать из библиотеки сферы: смайлы из сообщения пользователя (what=message), смайлы по "
             "id (what=ids) или весь пак (what=all, нужен pack; так же отменяется ожидание выбора).",
             {"type": "object", "properties": {"what": what_prop, "ids": ids_prop, "pack": pack_prop},
              "required": ["what"]}, emoji_drop),
    ]


WHAT_ERROR = "what — message (смайлы из сообщения пользователя), ids (смайлы по id) или all (весь пак)."


def pack_name(raw) -> str:
    raw = raw.strip() if isinstance(raw, str) else ""
    match = LINK_RE.search(raw)
    name = match.group(1) if match else raw
    if not NAME_RE.match(name):
        raise ToolError("Нужно имя пака (латиница, цифры, _) или ссылка t.me/addemoji/имя.")
    return name
