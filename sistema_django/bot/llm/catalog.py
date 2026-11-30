"""Каталог моделей для выбора в теме (/model).

Список ведётся вручную в settings.yaml (models.list) с точными версиями — его обновляют, когда
выходят новые модели (вместе с обновлением Codex и Claude Code в Dockerfile). Тема хранит id
модели из этого списка; если модель из списка убрали — тема отвечает моделью по умолчанию.

/model делает бесплатную проверку (refresh): есть ли вход в ChatGPT и Claude и есть ли модели
GPT из списка в текущем списке OpenAI для этого аккаунта — если нет, пора обновить список.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
from dataclasses import dataclass

from sistema_django import paths
from sistema_django.config import DEFAULT_MODELS, ModelEntry

from core.process_env import clean_env

log = logging.getLogger(__name__)

EFFORTS = ("low", "medium", "high")


@dataclass(frozen=True)
class ModelChoice:
    key: str
    provider: str
    model: str
    label: str
    free: bool = False


_entries: list[ModelChoice] = []


def configure(entries: list[ModelEntry]) -> None:
    """Список из settings.yaml (models.list); вызывается при старте бота."""
    global _entries
    _entries = [ModelChoice(e.id, e.provider, e.model, e.label, e.free) for e in entries]


configure(DEFAULT_MODELS)


_claude_status_ok: bool | None = None


def claude_logged_in() -> bool:
    return (paths.claude_dir() / ".credentials.json").exists() and _claude_status_ok is not False


def choices() -> list[ModelChoice]:
    """Модели для /model: из списка, без бесплатной; Claude — только если есть вход."""
    claude_ok = claude_logged_in()
    return [c for c in _entries if not c.free and (c.provider != "claude" or claude_ok)]


def free_choice() -> ModelChoice | None:
    """Модель бесплатного ChatGPT — на случай, когда подписка Plus закончилась."""
    return next((c for c in _entries if c.free), None)


def resolve(key: str) -> ModelChoice | None:
    """id из темы -> модель. None, если такой модели больше нет в списке."""
    return next((c for c in _entries if c.key == key), None) if key else None


def by_model(provider: str, model: str) -> ModelChoice | None:
    return next((c for c in _entries if c.provider == provider and c.model == model), None)


def label_for(key: str) -> str:
    choice = resolve(key)
    return choice.label if choice else f"{key} (нет в списке моделей)"


async def _run(*args: str, timeout: float = 20) -> tuple[int, str, str]:
    """(код, stdout, stderr). `codex login status` пишет ответ в stderr."""
    env = clean_env()
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
    except OSError as exc:
        return -1, "", str(exc)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return -1, "", "timeout"
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _openai_models(raw: str) -> set[str] | None:
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    models = data.get("models") if isinstance(data, dict) else data
    if not isinstance(models, list):
        return None
    return {m.get("slug") for m in models if isinstance(m, dict) and m.get("slug")}


async def refresh() -> dict[str, str]:
    """Бесплатная проверка для /model (лимиты не тратятся). Возвращает проблемы:
    «codex» / «claude» -> что не так с поставщиком, «codex:<модель>» -> что не так с моделью.
    """
    global _claude_status_ok
    problems: dict[str, str] = {}
    codex, claude = shutil.which("codex"), shutil.which("claude")
    jobs = []
    if codex:
        jobs += [_run(codex, "debug", "models"), _run(codex, "login", "status")]
    if claude:
        jobs.append(_run(claude, "auth", "status"))
    results = await asyncio.gather(*jobs)
    if codex:
        rc, out, err = results[1]
        if rc != 0 or "logged in" not in (out + err).lower():
            problems["codex"] = "не выполнен вход (scripts/codex_login.sh)"
        rc, out, _ = results[0]
        available = _openai_models(out) if rc == 0 else None
        if available:
            for c in _entries:
                if c.provider == "codex" and c.model not in available:
                    problems[f"codex:{c.model}"] = "нет в списке OpenAI — пора обновить список моделей"
    if claude:
        rc, out, _ = results[-1]
        try:
            status = json.loads(out)
        except ValueError:
            status = {}
        _claude_status_ok = bool(status.get("loggedIn"))
        if not _claude_status_ok:
            problems["claude"] = "не выполнен вход (scripts/claude_login.sh)"
    return problems
