"""Права агентов: что читать, куда писать, какие файлы отправлять и к кому обращаться.

Владелец и его агенты видят свою память, но не гостевые сферы. Гостевая сфера видит только
свою папку. По-настоящему запреты держат «коробки» моделей (у Claude — и на чтение), у GPT
чтение ограничивает промпт.
"""
from __future__ import annotations

import os
from pathlib import Path

from bot.mcp_server import ToolError
from bot.memory.apply import Scope
from core.spheres.models import Sphere, Topic
from sistema_django import paths

MAX_SEND_BYTES = 50 * 1024 * 1024


def is_manager(topic: Topic) -> bool:
    return topic.sphere.kind == Sphere.Kind.MANAGER


def memory_root(topic: Topic) -> Path:
    """От какой папки считаются пути в промпте и в блоке sistema-memory: папка сферы,
    у менеджера — вся память (он видит все сферы)."""
    return paths.memory_dir() if is_manager(topic) else topic.sphere.folder()


def home_prefix(topic: Topic) -> str:
    """Папка гиперчата относительно memory_root: «manager/» у менеджера, иначе пусто."""
    return "manager/" if is_manager(topic) else ""


def workdir(topic: Topic) -> Path:
    """Рабочая папка запуска — папка агента темы: писать модель может только туда."""
    return topic.agent_dir() if topic.slug else memory_root(topic)


def read_dirs(topic: Topic) -> list[Path]:
    """Что агенту можно читать помимо своей папки: свой гиперчат, у менеджера — вся память."""
    root = memory_root(topic)
    return [] if workdir(topic) == root else [root]


def deny_dirs(topic: Topic) -> list[Path]:
    """Что читать нельзя: гостю — память владельца, его общие папки и других гостей;
    владельцу и его агентам — гостевые сферы."""
    if not topic.sphere.is_guest:
        return [paths.guests_dir()]
    home = topic.sphere.folder()
    guests = paths.guests_dir()
    others = [p for p in guests.iterdir() if p.is_dir() and p != home] if guests.is_dir() else []
    return [paths.memory_dir(), *paths.shared_dirs(), *others]


def shared_dirs(topic: Topic) -> list[Path]:
    """Общие папки владельца (sandbox с его проектами); гостевой сфере их нет."""
    return [] if topic.sphere.is_guest else paths.shared_dirs()


def tools_dir(topic: Topic) -> Path:
    """Постоянная папка инструментов сферы (библиотеки, программы, модели). У каждой сферы своя,
    у менеджера и у гостей — тоже: чужой установленный код агенты не запускают. Точка в имени —
    чтобы списки файлов и поиск по памяти её не задевали."""
    return topic.sphere.folder() / ".tools"


def tools_env(tools: Path) -> dict[str, str]:
    """Окружение команд модели: pip ставит в папку инструментов, Python и PATH видят её."""
    return {
        "PYTHONUSERBASE": str(tools / "python"),
        "PIP_USER": "1",
        "PIP_NO_CACHE_DIR": "1",
        "XDG_CACHE_HOME": str(tools / "cache"),
        "PATH": f"{tools / 'bin'}:{tools / 'python' / 'bin'}:{os.environ.get('PATH', '')}",
    }


def memory_scope(topic: Topic) -> Scope:
    """Куда агент пишет блоком sistema-memory."""
    return Scope(memory_root(topic), is_manager(topic), topic.slug)


def can_reach(caller: Topic, sphere: Sphere) -> bool:
    """ask и send: агент сферы — к агентам своей сферы, агенты менеджера — к любой сфере."""
    return sphere.pk == caller.sphere_id or is_manager(caller)


def sendable_file(caller: Topic, raw, run_dirs: list[Path] = ()) -> Path:
    """Файл для send_file: только из того, что агенту можно читать.

    Агент сферы — своя сфера; агенты менеджера — вся память владельца; гостевая сфера — только
    своя папка; владельцу ещё общие папки. run_dirs — временные папки этого запуска (присланные
    файлы, файлы на отправку). Символьные ссылки раскрываются до проверки.
    """
    raw = raw.strip() if isinstance(raw, str) else ""
    if not raw:
        raise ToolError("Не указан путь к файлу.")
    given = Path(raw).expanduser()
    candidates = [given] if given.is_absolute() else [workdir(caller) / given, memory_root(caller) / given]
    real = [c.resolve() for c in candidates]
    path = next((p for p in real if p.is_file()), real[0])
    roots = [r.resolve() for r in (memory_root(caller), *run_dirs, *shared_dirs(caller))]
    denied = [d.resolve() for d in deny_dirs(caller)]
    if not any(path.is_relative_to(r) for r in roots) or any(path.is_relative_to(d) for d in denied):
        raise ToolError("Этот файл отправить нельзя: можно только файлы, которые тебе разрешено читать.")
    if not path.is_file():
        raise ToolError(f"Нет такого файла: {raw}")
    if path.stat().st_size > MAX_SEND_BYTES:
        raise ToolError("Файл больше 50 МБ — Telegram такой от бота не примет.")
    return path
