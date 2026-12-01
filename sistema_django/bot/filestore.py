"""Файлы темы: всё, что агенту прислали, и всё, что он отправил, — в agents/<имя>/.files/.

Файл хранится files.retention_days (неделю) с последнего упоминания: если его снова прислали
или агент снова его отправил, срок продлевается. Одинаковые по содержимому файлы хранятся одной
копией. Если файлы агента занимают больше files.max_mb, первыми удаляются самые давние.

Файл лежит под исходным именем (при повторной отправке придёт с понятным названием), сведения о
нём — в .files/index.json. Изменения индекса идут под файловой блокировкой: пишут ответы темы,
уборка и разовая подгрузка старых вложений (backfill_files).
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from bot import access
from core.spheres.files import FILES_FOLDER
from core.spheres.models import Topic

log = logging.getLogger(__name__)

INDEX = "index.json"
LOCK = ".lock"
LISTING_MAX = 40
IN, OUT = "in", "out"
DAY = 86400

_retention_days = 7
_max_bytes = 5 * 1024 ** 3


def configure(retention_days: int, max_mb: int) -> None:
    global _retention_days, _max_bytes
    _retention_days, _max_bytes = retention_days, max_mb * 1024 * 1024


def retention_days() -> int:
    return _retention_days


def folder(topic: Topic) -> Path | None:
    """Папка файлов темы; у темы без агента (нет папки) — None."""
    return topic.agent_dir() / FILES_FOLDER if topic.slug else None


def relative(topic: Topic, name: str) -> str:
    """Путь файла, как все пути в промпте: от папки сферы (у менеджера — от папки памяти)."""
    return str((topic.agent_dir() / FILES_FOLDER / name).relative_to(access.memory_root(topic)))


def safe_name(title: str) -> str:
    stem = re.sub(r"[\x00-\x1f/\\:*?\"<>|]+", "_", Path(title).name).strip(" .")
    return stem[-120:] or "file"


@contextmanager
def _locked(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / LOCK).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield _load(root)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _load(root: Path) -> dict[str, dict]:
    try:
        data = json.loads((root / INDEX).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        log.warning("files index in %s is broken; starting a new one", root)
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _save(root: Path, index: dict[str, dict]) -> None:
    tmp = root / f".{INDEX}.tmp"
    tmp.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, root / INDEX)


def _free_name(root: Path, index: dict, title: str) -> str:
    name = safe_name(title)
    stem, suffix = Path(name).stem, Path(name).suffix
    n = 2
    while name in index or name in (INDEX, LOCK) or (root / name).exists():
        name = f"{stem} ({n}){suffix}"
        n += 1
    return name


def keep(topic: Topic, source: Path | bytes, title: str, *, direction: str, author: str = "",
         at: float | None = None) -> str | None:
    root = folder(topic)
    if root is None:
        return None
    return relative(topic, keep_in(root, source, title, direction=direction, author=author, at=at))


def keep_in(root: Path, source: Path | bytes, title: str, *, direction: str, author: str = "",
            at: float | None = None) -> str:
    """Сохранить файл (или продлить срок уже сохранённого такого же). Возвращает имя в папке."""
    data = source if isinstance(source, bytes) else source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    now = time.time() if at is None else at
    with _locked(root) as index:
        name = next((n for n, e in index.items() if e.get("sha256") == digest and (root / n).is_file()), None)
        if name is None:
            name = _free_name(root, index, title)
            tmp = root / f".{name}.part"
            tmp.write_bytes(data)
            os.replace(tmp, root / name)
            index[name] = {"title": title, "sha256": digest, "size": len(data), "seen": now}
        entry = index[name]
        if now >= entry.get("seen", 0):
            entry.update(seen=now, direction=direction, author=author)
        _evict(root, index, spare=name)
        _save(root, index)
    return name


def _remove(root: Path, index: dict, name: str) -> None:
    index.pop(name, None)
    (root / name).unlink(missing_ok=True)


def _evict(root: Path, index: dict, spare: str = "") -> None:
    """Сверх лимита — удалить самые давние (кроме только что сохранённого)."""
    total = sum(e.get("size", 0) for e in index.values())
    for name in sorted(index, key=lambda n: index[n].get("seen", 0)):
        if total <= _max_bytes:
            break
        if name != spare:
            total -= index[name].get("size", 0)
            _remove(root, index, name)


def cleanup(topic: Topic, now: float | None = None) -> None:
    root = folder(topic)
    if root is not None and root.is_dir():
        cleanup_in(root, now)


def cleanup_in(root: Path, now: float | None = None) -> None:
    """Убрать файлы старше срока, записи без файлов и чужие файлы старше срока."""
    now = time.time() if now is None else now
    expired = now - _retention_days * DAY
    with _locked(root) as index:
        for name in list(index):
            if index[name].get("seen", 0) < expired or not (root / name).is_file():
                _remove(root, index, name)
        _evict(root, index)
        for path in root.iterdir():
            if path.name in (INDEX, LOCK) or path.name in index or not path.is_file():
                continue
            try:
                if path.stat().st_mtime < expired:
                    path.unlink()
            except OSError:
                continue
        _save(root, index)


def listing(topic: Topic, tz: str) -> str:
    """Файлы темы для запроса: свежие сверху."""
    root = folder(topic)
    if root is None or not (root / INDEX).is_file():
        return ""
    index = _load(root)
    names = sorted((n for n in index if (root / n).is_file()), key=lambda n: -index[n].get("seen", 0))
    lines = []
    for name in names[:LISTING_MAX]:
        e = index[name]
        when = datetime.fromtimestamp(e.get("seen", 0), ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M")
        who = "от тебя" if e.get("direction") == OUT else f"от {e.get('author') or 'пользователя'}"
        line = f"- {when}, {who}: {relative(topic, name)} ({_size(e.get('size', 0))})"
        if e.get("title") and e["title"] != name:
            line += f", исходное имя «{e['title']}»"
        lines.append(line)
    if len(names) > LISTING_MAX:
        lines.append(f"- и ещё {len(names) - LISTING_MAX} — смотри {relative(topic, INDEX)}")
    return "\n".join(lines)


def _size(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} МБ" if n >= 1024 * 1024 else f"{n // 1024 + 1} КБ"


def days_label(days: int) -> str:
    if days % 10 == 1 and days % 100 != 11:
        return f"{days} день"
    if 2 <= days % 10 <= 4 and not 12 <= days % 100 <= 14:
        return f"{days} дня"
    return f"{days} дней"
