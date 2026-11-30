"""Библиотека смайлов гиперчата: паки целиком или выбранные смайлы, паки, присланные на выбор.

У каждой сферы и у менеджера своя — файл .emoji.json в папке сферы (точка — чтобы память его не
видела). Содержимое пака бот берёт у Telegram.
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import date
from pathlib import Path

from core.spheres.models import Topic

from .telegram import Pack

NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
_lock = threading.Lock()


def library_file(topic: Topic) -> Path:
    return topic.sphere.folder() / ".emoji.json"


def read(topic: Topic) -> dict:
    """{"packs": [{name, title, count, added, note, chosen?}], "offers": [имя пака]}.

    Нет chosen — пак взят целиком; chosen — список id: можно только эти смайлы. offers — паки,
    которые бот прислал пользователю целиком на выбор: ждём его ответа."""
    try:
        data = json.loads(library_file(topic).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if isinstance(data, list):
        data = {"packs": data}
    if not isinstance(data, dict):
        data = {}
    packs = [p for p in data.get("packs") or [] if isinstance(p, dict) and NAME_RE.match(str(p.get("name", "")))]
    for p in packs:
        if "chosen" in p and not isinstance(p["chosen"], list):
            p.pop("chosen")
    offers = [o for o in data.get("offers") or [] if isinstance(o, str) and NAME_RE.match(o)]
    return {"packs": packs, "offers": offers}


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def load(topic: Topic) -> list[dict]:
    return read(topic)["packs"]


def offers(topic: Topic) -> list[str]:
    return read(topic)["offers"]


def find_entry(packs: list[dict], name: str) -> dict | None:
    return next((p for p in packs if p["name"].lower() == name.lower()), None)


def _change(topic: Topic, change) -> str:
    """Изменить библиотеку под замком: change(data) -> текст итога."""
    with _lock:
        data = read(topic)
        result = change(data)
        write_json(library_file(topic), data)
        return result


def _clear_offer(data: dict, name: str) -> None:
    data["offers"] = [o for o in data["offers"] if o.lower() != name.lower()]


def _entry(data: dict, pack: Pack) -> dict:
    entry = find_entry(data["packs"], pack.name)
    if entry is None:
        entry = {"name": pack.name, "added": date.today().isoformat(), "chosen": []}
        data["packs"].append(entry)
    entry.update(title=pack.title, count=len(pack.emoji))
    return entry


def keep_all(topic: Topic, pack: Pack, note: str = "") -> str:
    def change(data: dict) -> str:
        entry = _entry(data, pack)
        entry.pop("chosen", None)
        if note:
            entry["note"] = note[:200]
        _clear_offer(data, pack.name)
        return f"«{pack.title}» — весь пак ({len(pack.emoji)} смайлов)"
    return _change(topic, change)


def keep_some(topic: Topic, pack: Pack, ids: list[str], note: str = "") -> str:
    """Добавить смайлы к выбору (пак, взятый целиком, так и остаётся целым)."""
    wanted = set(ids)
    valid = [eid for _, eid in pack.emoji if eid in wanted]

    def change(data: dict) -> str:
        entry = _entry(data, pack)
        if note:
            entry["note"] = note[:200]
        _clear_offer(data, pack.name)
        if "chosen" not in entry:
            return f"«{pack.title}» — весь пак и так в библиотеке"
        entry["chosen"] = list(dict.fromkeys(entry["chosen"] + valid))
        return f"«{pack.title}» — +{len(valid)}, выбрано {len(entry['chosen'])} из {len(pack.emoji)}"
    return _change(topic, change)


def drop_some(topic: Topic, pack: Pack, ids: list[str]) -> str:
    gone = set(ids)

    def change(data: dict) -> str:
        entry = find_entry(data["packs"], pack.name)
        if entry is None:
            return f"«{pack.title}» — пака и так нет в библиотеке"
        before = entry["chosen"] if "chosen" in entry else [eid for _, eid in pack.emoji]
        entry["chosen"] = [eid for eid in before if eid not in gone]
        if not entry["chosen"]:
            data["packs"].remove(entry)
            return f"«{pack.title}» — убраны все смайлы, пака больше нет в библиотеке"
        return f"«{pack.title}» — −{len(before) - len(entry['chosen'])}, осталось {len(entry['chosen'])} из {len(pack.emoji)}"
    return _change(topic, change)


def drop_pack(topic: Topic, name: str) -> str:
    def change(data: dict) -> str:
        entry = find_entry(data["packs"], name)
        offered = any(o.lower() == name.lower() for o in data["offers"])
        _clear_offer(data, name)
        if entry is None:
            return "Выбор отменён, пак не сохранён." if offered else f"Пака «{name}» нет в библиотеке."
        data["packs"].remove(entry)
        return f"Пак «{entry.get('title') or name}» убран из библиотеки."
    return _change(topic, change)


def add_offer(topic: Topic, name: str) -> None:
    def change(data: dict) -> str:
        _clear_offer(data, name)
        data["offers"].append(name)
        return ""
    _change(topic, change)


def allowed(entry: dict, emoji_id: str) -> bool:
    return "chosen" not in entry or emoji_id in entry["chosen"]
