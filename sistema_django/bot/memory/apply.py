"""Проверка и применение записей памяти (раздел 5.3). Пишет только код, модель — только предлагает."""
from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath

from core.spheres.files import atomic_write

from . import mdfile

log = logging.getLogger(__name__)

KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
MAX_TEXT = 500
MAX_REWRITE = 4000
REWRITABLE = {"status", "sphere_md", "agent"}

_locks: dict[Path, asyncio.Lock] = defaultdict(asyncio.Lock)


@dataclass
class Scope:
    """Куда агенту разрешено писать.

    root — от какой папки считаются пути: папка сферы, у менеджера — вся память.
    agent — папка агента темы (agents/<agent>/): из папок агентов писать можно только в неё.
    """
    root: Path
    is_manager: bool = False
    agent: str = ""


@dataclass
class Target:
    path: Path
    rel: str
    kind: str
    label: str


@dataclass
class Change:
    label: str
    rel: str
    key: str | None = None
    section: str | None = None
    action: str = ""


@dataclass
class Report:
    applied: list[Change] = field(default_factory=list)
    rejected: list[tuple[str, str]] = field(default_factory=list)

    def as_json(self) -> list[dict]:
        out = [{"file": c.rel, "key": c.key, "section": c.section, "action": c.action} for c in self.applied]
        out += [{"rejected": what, "reason": why} for what, why in self.rejected]
        return out


def resolve(file: str, scope: Scope) -> Target | str:
    """Путь из блока → разрешённая цель, или строка с причиной отказа."""
    if not isinstance(file, str) or not file.strip():
        return "нет пути"
    rel = PurePosixPath(file.strip())
    if rel.is_absolute() or ".." in rel.parts or rel.suffix != ".md":
        return "путь вне папки или не .md"
    parts = rel.parts
    if not scope.is_manager:
        return _hyperchat_target(rel, scope.root, scope.agent)
    if parts == ("owner", "profile.md"):
        return Target(scope.root / rel, str(rel), "profile", "профиль")
    if len(parts) >= 2 and parts[0] == "manager":
        sub = _hyperchat_target(PurePosixPath(*parts[1:]), scope.root / "manager", scope.agent)
        if not isinstance(sub, str):
            sub.rel = str(rel)
        return sub
    if parts[0] == "spheres":
        return "файлы сфер менеджер не меняет — только их агенты"
    return "запись сюда менеджеру не разрешена"


def _hyperchat_target(rel: PurePosixPath, root: Path, agent: str) -> Target | str:
    """Файл внутри гиперчата: общая память, сводка или файл в своей папке агента."""
    parts = rel.parts
    if parts == ("sphere.md",):
        return Target(root / rel, str(rel), "sphere_md", "общая память")
    if parts == ("status.md",):
        return Target(root / rel, str(rel), "status", "сводка сферы")
    if len(parts) == 3 and parts[0] == "agents" and NAME_RE.match(parts[1]) and NAME_RE.match(rel.stem):
        name = parts[1]
        if name != agent:
            return f"папка агента {name}: менять её может только он сам"
        if not (root / "agents" / name).is_dir():
            return f"нет агента {name} (агенты создаются только темами)"
        label = f"агент {name}" if parts[2] == "agent.md" else f"агент {name}: {parts[2]}"
        return Target(root / rel, str(rel), "agent", label)
    return "запись в этот файл не разрешена"


async def apply_entries(entries: list[dict], scope: Scope, *, from_compact: bool = False,
                        today: str | None = None) -> Report:
    report = Report()
    today = today or date.today().isoformat()
    for entry in entries:
        what = str(entry.get("file", "?"))[:120]
        try:
            change = await _apply_one(entry, scope, from_compact, today)
        except Exception as exc:
            log.exception("memory entry failed")
            change = f"ошибка: {type(exc).__name__}"
        if isinstance(change, str):
            report.rejected.append((what, change))
        elif change is not None:
            report.applied.append(change)
    if report.rejected:
        log.info("memory entries rejected: %s", report.rejected)
    return report


async def _apply_one(entry: dict, scope: Scope, from_compact: bool, today: str) -> Change | str | None:
    target = resolve(entry.get("file"), scope)
    if isinstance(target, str):
        return target
    root = scope.root.resolve()
    current = scope.root
    for part in target.path.relative_to(scope.root).parts:
        current /= part
        if current.is_symlink():
            return "символьные ссылки не разрешены"
    if not target.path.resolve().is_relative_to(root):
        return "путь вне папки"

    if "rewrite" in entry:
        body = entry["rewrite"]
        if target.kind not in REWRITABLE or (from_compact and target.kind != "status"):
            return "rewrite для этого файла не разрешён"
        if not isinstance(body, str) or not body.strip() or len(body) > MAX_REWRITE:
            return "rewrite пустой или длиннее 4000 символов"
        async with _locks[target.path]:
            if target.path.exists() and target.path.read_text(encoding="utf-8") == body.strip() + "\n":
                return None
            await asyncio.to_thread(atomic_write, target.path, body.strip() + "\n")
        return Change(target.label, target.rel, action="rewritten")

    key = entry.get("key")
    if not isinstance(key, str) or not KEY_RE.match(key):
        return "неверный key"
    if not target.path.exists() and target.kind != "agent":
        return "файла нет"

    if entry.get("remove") is True:
        if from_compact:
            return "сжатие не удаляет записи памяти"
        if not target.path.exists():
            return None
        async with _locks[target.path]:
            text = await asyncio.to_thread(target.path.read_text, encoding="utf-8")
            new, changed = mdfile.remove(text, key, today)
            if changed:
                await asyncio.to_thread(atomic_write, target.path, new)
        return Change(target.label, target.rel, key, None, "removed") if changed else None

    section, value = entry.get("section"), entry.get("text")
    if not isinstance(section, str) or not section.strip() or len(section) > 60 or any(
        ch in section for ch in "\r\n"
    ):
        return "неверный раздел"
    section = section.strip().lstrip("#").strip()
    if not section:
        return "неверный раздел"
    if section == mdfile.ARCHIVE:
        return "в Архив напрямую писать нельзя"
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT or any(
        ch in value.strip() for ch in "\r\n"
    ):
        return "текст пустой, многострочный или длиннее 500 символов"
    if from_compact and section == "Решения":
        section, value = "Открытые вопросы", f"{value.strip().rstrip('.')} (подтвердить)"

    async with _locks[target.path]:
        exists = target.path.exists()
        text = await asyncio.to_thread(target.path.read_text, encoding="utf-8") if exists \
            else f"# {target.path.stem}\n"
        if from_compact and any(
            existing.section != mdfile.ARCHIVE for existing in mdfile.MdDoc(text).entries(key)
        ):
            return "сжатие не заменяет существующие записи"
        new, action = mdfile.upsert(text, section, key, value, today)
        if action == "same":
            return None
        await asyncio.to_thread(atomic_write, target.path, new)
    return Change(target.label, target.rel, key, section, action)
