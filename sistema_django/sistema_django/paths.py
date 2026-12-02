"""Все пути SISTEMA вычисляются от двух корней: папки кода и папки данных."""
from __future__ import annotations

import os
from pathlib import Path

DJANGO_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = DJANGO_DIR.parent
TEMPLATES_DIR = DJANGO_DIR / "templates"


def data_dir() -> Path:
    """Папка данных: $SISTEMA_DATA_DIR или sistema_data рядом с репозиторием."""
    raw = os.environ.get("SISTEMA_DATA_DIR")
    return Path(raw).expanduser().resolve() if raw else (REPO_DIR.parent / "sistema_data").resolve()


def env_file() -> Path:
    return data_dir() / ".env"


def settings_file() -> Path:
    return data_dir() / "settings.yaml"


def memory_dir() -> Path:
    """Корень памяти (Markdown). Рабочая папка менеджера — здесь, без секретов."""
    return data_dir() / "memory"


def shown(path: Path) -> Path:
    """Путь для сообщения пользователю: от папки памяти (если внутри неё), иначе полный."""
    try:
        return path.relative_to(memory_dir())
    except ValueError:
        return path


def owner_profile() -> Path:
    return memory_dir() / "owner" / "profile.md"


def manager_dir() -> Path:
    return memory_dir() / "manager"


def spheres_dir() -> Path:
    return memory_dir() / "spheres"


def guests_dir() -> Path:
    """Гостевые сферы (ими пользуются другие люди) — вне памяти владельца, менеджер их не видит."""
    return data_dir() / "guests"


def shared_dirs() -> list[Path]:
    """Общие папки для всех агентов (чтение и запись), например sandbox.

    Задаются переменной SISTEMA_SHARED_DIRS (несколько — через двоеточие).
    Несуществующие папки пропускаются.
    """
    raw = os.environ.get("SISTEMA_SHARED_DIRS", "")
    dirs = [Path(p).expanduser().resolve() for p in raw.split(os.pathsep) if p.strip()]
    return [d for d in dirs if d.is_dir()]


def claude_dir() -> Path:
    """Вход Claude Code в claude.ai (в Docker CLAUDE_CONFIG_DIR=/data/claude)."""
    raw = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(raw) if raw else data_dir() / "claude"


def whisper_dir() -> Path:
    """Модель расшифровки голосовых (скачивается один раз, ~1,6 ГБ)."""
    return data_dir() / "whisper"


def tmp_dir() -> Path:
    return data_dir() / "tmp"


def run_inbox(run_id: int) -> Path:
    """Присланные в запуск фото: агент может их читать и сохранить к себе; удаляются после ответа."""
    return tmp_dir() / str(run_id) / "in"


def run_outbox(run_id: int) -> Path:
    """Файлы, которые агент делает, чтобы прислать (send_file): удаляются после ответа."""
    return tmp_dir() / str(run_id) / "out"


def logs_dir() -> Path:
    return data_dir() / "logs"
