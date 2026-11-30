"""Файлы памяти в запросе: агенты гиперчата, общая память и сводка сферы, свой agent.md и
список своих файлов. Длинные файлы сокращаются, важные разделы остаются."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from bot import access
from bot.memory.mdfile import ENTRY_RE, MdDoc, entry_value
from core.spheres import files
from core.spheres.models import Topic
from sistema_django import paths

MEMORY_FILE_CHARS = 10_500
MEMORY_TOTAL_CHARS = 28_000
CATALOG_MAX_AGENTS = 40
CATALOG_CHARS = 3000


def memory_context(topic: Topic) -> str:
    root, home = access.memory_root(topic), topic.sphere.folder()
    me = topic.slug
    sections = []
    catalog = agents_catalog(home, access.home_prefix(topic), exclude=me)
    if catalog:
        sections.append("Агенты гиперчата (папка — название: роль):\n" + catalog)
    candidates = [home / "sphere.md"]
    if not access.is_manager(topic):
        candidates.append(home / "status.md")
    candidates.append(access.tools_dir(topic) / "README.md")
    if me:
        candidates.append(files.agent_file(topic.agent_dir()))
        own = _own_files(topic.agent_dir())
        if own:
            sections.append("Другие файлы в твоей папке (читай, когда нужны): " + own)
    if access.is_manager(topic):
        candidates += sorted((root / "spheres").glob("*/status.md"))
    remaining = MEMORY_TOTAL_CHARS - sum(map(len, sections))
    for path in candidates:
        if remaining <= 0:
            break
        if not path.resolve().is_relative_to(root.resolve()):
            continue
        text = read_text(path)
        if not text:
            continue
        label = str(path.relative_to(root))
        length = min(remaining - len(label) - 4, MEMORY_FILE_CHARS)
        if length <= 0:
            break
        if len(text) > length:
            doc = MdDoc(text)
            important = "\n\n".join(filter(None, (
                doc.section_text(sec) for sec in ("Решения", "Задачи", "Открытые вопросы")
            )))
            hint = "\n[Файл сокращён; при необходимости прочитай его целиком.]"
            available = max(0, length - len(hint))
            head = available // 4 if important else available
            text = (text[:head] + "\n\n" + important)[:available] + hint[:length - available]
        sections.append(f"{label}:\n{text}")
        remaining -= len(sections[-1]) + 2
    return "\n\n".join(sections)


def agents_catalog(home: Path, prefix: str = "", exclude: str = "") -> str:
    """Агенты гиперчата одной строкой каждый: папка, название, роль, дата последнего изменения."""
    folder = home / "agents"
    if not folder.is_dir():
        return ""
    lines = []
    for agent in sorted(folder.iterdir())[:CATALOG_MAX_AGENTS + 1]:
        if (agent.name == exclude or agent.name.startswith((".", "_")) or agent.is_symlink()
                or not agent.is_dir()):
            continue
        title, role = _title_and_role(read_text(files.agent_file(agent)), agent.name)
        updated = _updated(agent)
        line = f"- {prefix}agents/{agent.name}/ — «{title}»: {role[:180] or 'роль не задана'}"
        lines.append(line + (f" (изменён {updated})" if updated else ""))
    return "\n".join(lines[:CATALOG_MAX_AGENTS])[:CATALOG_CHARS]


def agent_role(topic: Topic) -> str:
    """Строка роли агента из его agent.md — для списка агентов."""
    if not topic.slug:
        return ""
    return _title_and_role(read_text(files.agent_file(topic.agent_dir())), topic.slug)[1]


def _title_and_role(text: str, fallback: str) -> tuple[str, str]:
    lines = text.splitlines()
    title = next((line[2:].strip() for line in lines if line.startswith("# ")), fallback)
    doc = MdDoc(text)
    for name, start, end in doc.sections():
        if name.startswith("Роль"):
            for line in doc.lines[start + 1:end]:
                if line.strip():
                    m = ENTRY_RE.match(line)
                    return title, entry_value(m.group("rest")) if m else line.strip()
    first = next((line.strip() for line in lines if line.strip() and not line.startswith("#")), "")
    return title, first


def _updated(agent: Path) -> str:
    try:
        stamps = [p.stat().st_mtime for p in agent.rglob("*")
                  if p.is_file() and not any(part.startswith(".") for part in p.relative_to(agent).parts)]
    except OSError:
        return ""
    return datetime.fromtimestamp(max(stamps)).strftime("%Y-%m-%d") if stamps else ""


def _own_files(agent: Path) -> str:
    out = []
    for path in sorted(agent.rglob("*")):
        rel = path.relative_to(agent)
        if (path.is_file() and not path.is_symlink() and str(rel) != "agent.md"
                and not any(part.startswith(".") for part in rel.parts)):
            size = path.stat().st_size
            out.append(f"{rel} ({size // 1024 + 1} КБ)" if size >= 1024 else f"{rel} ({size} Б)")
    more = f" и ещё {len(out) - 30}" if len(out) > 30 else ""
    return ", ".join(out[:30]) + more


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def guest_titles() -> list[str]:
    """Названия гостевых сфер — по их папкам, без базы (промпт собирается вне async-ORM)."""
    titles = []
    folder = paths.guests_dir()
    if folder.is_dir():
        for sphere in sorted(folder.iterdir()):
            if sphere.is_dir() and not sphere.name.startswith((".", "_")):
                first = read_text(sphere / "sphere.md").splitlines()[:1]
                titles.append(first[0].lstrip("# ").strip() if first else sphere.name)
    return titles
