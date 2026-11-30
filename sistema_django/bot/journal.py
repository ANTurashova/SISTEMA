"""Журнал запусков: статус, расход и что агент поменял в памяти и файлах."""
from __future__ import annotations

import logging
from pathlib import Path
from zoneinfo import ZoneInfo

from django.db import DatabaseError
from django.utils import timezone

from bot import access
from bot.llm.base import ModelResult
from bot.memory import apply, block
from core.runs.models import TaskRun, UsageRecord
from core.spheres.models import Topic
from sistema_django import paths

log = logging.getLogger(__name__)
SHOWN_FILES = 6


async def save(run: TaskRun, fields: list[str]) -> None:
    """Сохранить поля запуска; запуск, удалённый вместе с темой, — не ошибка."""
    try:
        await run.asave(update_fields=fields)
    except DatabaseError:
        if await TaskRun.objects.filter(pk=run.pk).aexists():
            raise
        log.info("run %s was deleted with its topic", run.pk)


async def start(run: TaskRun, model: str, effort: str) -> None:
    run.status = TaskRun.Status.RUNNING
    run.started_at = run.started_at or timezone.now()
    run.model, run.reasoning_effort = model, effort
    await save(run, ["status", "started_at", "model", "reasoning_effort"])


async def finish(run: TaskRun, status: str, error_kind: str = "", error_text: str = "",
                 duration: int | None = None) -> None:
    run.status, run.finished_at = status, timezone.now()
    run.error_kind, run.error_text = error_kind, error_text[:2000]
    run.duration_ms = duration
    await save(run, ["status", "finished_at", "error_kind", "error_text", "duration_ms"])


async def fail(run: TaskRun, result: ModelResult) -> None:
    """Модель не ответила: отменён (/stop) или ошибка."""
    kind = result.error.kind if result.error else "bad_output"
    status = TaskRun.Status.CANCELLED if kind == "cancelled" else TaskRun.Status.FAILED
    await finish(run, status, kind, result.error.detail if result.error else "", result.duration_ms)


async def save_usage(run: TaskRun, topic: Topic, model: str, result: ModelResult) -> None:
    if result.usage is None:
        return
    u = result.usage
    await UsageRecord.objects.acreate(
        run=run, topic=topic, sphere=topic.sphere, model=result.model or model,
        agent_kind="general" if topic.is_general else "agent",
        input_tokens=u.input_tokens, cached_input_tokens=u.cached_input_tokens,
        output_tokens=u.output_tokens, reasoning_tokens=u.reasoning_tokens,
        source=result.usage_source, duration_ms=result.duration_ms)


async def apply_memory(run: TaskRun, topic: Topic, extracted: block.Extracted, tz: str) -> bool:
    """Записать блок sistema-memory из ответа. True — что-то записано."""
    if not extracted.error and not extracted.entries:
        return False
    changes = await apply.apply_entries(
        extracted.entries, access.memory_scope(topic), from_compact=run.kind == TaskRun.Kind.COMPACT,
        today=timezone.localdate(timezone=ZoneInfo(tz)).isoformat(),
    )
    if extracted.error:
        changes.rejected.append(("sistema-memory", extracted.error))
    run.memory_changes = changes.as_json()
    await save(run, ["memory_changes"])
    return bool(changes.applied)


async def record_direct_changes(run: TaskRun, changed: list[str]) -> tuple[bool, str]:
    """Файлы, которые модель изменила сама. Временная папка запуска (файлы на отправку) и папка
    инструментов сферы — не изменения. Возвращает (менялась ли память, строка про файлы вне памяти)."""
    temporary = paths.tmp_dir().resolve()
    changed = [raw for raw in changed if not Path(raw).resolve().is_relative_to(temporary)
               and ".tools" not in Path(raw).parts]
    if not changed:
        return False, ""
    roots = [paths.memory_dir().resolve(), paths.guests_dir().resolve()]
    in_memory, other = [], []
    for raw in changed:
        path = Path(raw).resolve()
        root = next((r for r in roots if path.is_relative_to(r)), None)
        if root is not None:
            in_memory.append(str(path.relative_to(root)))
        else:
            other.append(str(raw))
    run.memory_changes = list(run.memory_changes or []) + [
        {"file": p, "action": "direct"} for p in in_memory + other]
    await save(run, ["memory_changes"])
    more = f" и ещё {len(other) - SHOWN_FILES}" if len(other) > SHOWN_FILES else ""
    return bool(in_memory), ("Изменены файлы: " + ", ".join(other[:SHOWN_FILES]) + more) if other else ""
