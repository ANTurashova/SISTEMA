"""Создание папок и файлов памяти из шаблонов."""
from __future__ import annotations

import os
import shutil
import tempfile
from datetime import date
from pathlib import Path
from string import Template

from sistema_django import paths

FILES_FOLDER = ".files"  # файлы темы за неделю (bot/filestore.py)


def drop_topic_files(folder: Path) -> None:
    """Удалить временные файлы тем (.files) в папке агента или во всех агентах папки сферы."""
    targets = [folder / FILES_FOLDER] + list(folder.glob(f"agents/*/{FILES_FOLDER}"))
    for target in targets:
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, ignore_errors=True)


def _template(name: str, **values: str) -> str:
    text = (paths.TEMPLATES_DIR / "memory" / name).read_text(encoding="utf-8")
    return Template(text).safe_substitute(date=date.today().isoformat(), **values)


def atomic_write(path: Path, text: str) -> None:
    """Запись через временный файл + rename: файл никогда не остаётся наполовину записанным."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _create_if_missing(path: Path, text: str) -> bool:
    if path.exists():
        return False
    atomic_write(path, text)
    return True


def ensure_base_dirs() -> None:
    """Базовая структура sistema_data; вызывается при старте бота."""
    for d in (paths.memory_dir(), paths.spheres_dir(), paths.manager_dir() / "agents",
              paths.tmp_dir(), paths.logs_dir()):
        d.mkdir(parents=True, exist_ok=True)
    _create_if_missing(paths.owner_profile(), _template("profile.md"))
    _create_if_missing(paths.manager_dir() / "sphere.md", _template("manager.md"))


def create_sphere(slug: str, title: str) -> Path:
    folder = paths.spheres_dir() / slug
    (folder / "agents").mkdir(parents=True, exist_ok=True)
    _create_if_missing(folder / "sphere.md", _template("sphere.md", title=title))
    _create_if_missing(folder / "status.md", _template("status.md", title=title))
    return folder


def agent_file(agent_dir: Path) -> Path:
    return agent_dir / "agent.md"


NO_ROLE = "Пока не задана: уточняется в первом разговоре."


def create_agent(agent_dir: Path, title: str, role: str = NO_ROLE) -> bool:
    """Папка агента и agent.md из шаблона. Возвращает True, если файл создан заново."""
    agent_dir.mkdir(parents=True, exist_ok=True)
    return _create_if_missing(agent_file(agent_dir), _template("agent.md", title=title, role=role))


def archive(path: Path) -> Path | None:
    """Перенести файл или папку в _archive рядом (агенты архив не видят). Возвращает новый путь."""
    if not path.exists():
        return None
    target_dir = path.parent / "_archive"
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = date.today().isoformat()
    target = target_dir / f"{path.stem}-{stamp}{path.suffix}"
    n = 2
    while target.exists():
        target = target_dir / f"{path.stem}-{stamp}-{n}{path.suffix}"
        n += 1
    path.rename(target)
    return target


def existing_slugs(folder: Path) -> set[str]:
    if not folder.exists():
        return set()
    return {p.stem if p.is_file() else p.name for p in folder.iterdir() if not p.name.startswith((".", "_"))}
