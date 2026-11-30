"""Статус ответа в теме: «печатает…» и одно сообщение «Думаю… 10 с» или шаги агента; после ответа
сообщение удаляется."""
from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager

from core.spheres.models import Topic

from . import texts
from .sender import TopicSender

TYPING_EVERY = 4.0
STATUS_AFTER = 10.0
STEPS_AFTER = 5.0
STEP_EDIT_EVERY = 5.0
CLOCK_TICK = 5
MAX_SHOWN_STEPS = 8
NESTED = "↳ "


def clock_tick(elapsed: float) -> int:
    return int(elapsed // CLOCK_TICK * CLOCK_TICK)


def clock(elapsed: float) -> str:
    """« 15 с», « 1 мин 5 с»; меньше 5 с — пусто («Работаю…»)."""
    sec = clock_tick(elapsed)
    if sec < CLOCK_TICK:
        return ""
    minutes, sec = divmod(sec, 60)
    if not minutes:
        return f" {sec} с"
    return f" {minutes} мин" + (f" {sec} с" if sec else "")


class Progress:
    """Что агент делает прямо сейчас: шаги одного ответа для статусного сообщения."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.steps: list[str] = []
        self.changed = asyncio.Event()

    def add(self, text: str) -> None:
        if self.steps and self.steps[-1] == text:
            return
        self.steps.append(text)
        self.changed.set()

    def render(self, elapsed: float) -> str:
        if not self.steps:
            return texts.THINKING.format(time=clock(elapsed))
        shown = self.steps[-MAX_SHOWN_STEPS:]
        lines = [texts.WORKING.format(time=clock(elapsed))]
        if len(self.steps) > len(shown):
            lines.append(texts.EARLIER_STEPS.format(n=len(self.steps) - len(shown)))
        for i, step in enumerate(shown):
            if step.startswith(NESTED):
                lines.append("      " + step)
            else:
                lines.append(("⏳ " if i == len(shown) - 1 else "✓ ") + step)
        return "\n".join(lines)


@asynccontextmanager
async def shown(telegram: TopicSender, topic: Topic, progress: Progress):
    """Пока внутри — в теме идёт статус; на выходе статусное сообщение удаляется."""
    task = asyncio.create_task(_show(telegram, topic, progress))
    try:
        yield progress
    finally:
        task.cancel()
        status_id, = await asyncio.gather(task, return_exceptions=True)
        if isinstance(status_id, int):
            await telegram.delete(topic, status_id)


async def _show(telegram: TopicSender, topic: Topic, progress: Progress) -> int | None:
    """«печатает» раз в 4 с и статус, который обновляется каждые 5 с: шаги — через 5 с, просто
    «Думаю…» — через 10 с. Возвращает id статусного сообщения (при отмене)."""
    status_id: int | None = None
    last_edit = last_typing = -TYPING_EVERY
    seen_steps, shown_tick = 0, -1
    try:
        while True:
            elapsed = time.monotonic() - progress.started
            if elapsed - last_typing >= TYPING_EVERY:
                await telegram.typing(topic)
                last_typing = elapsed
            to_tick = (elapsed // CLOCK_TICK + 1) * CLOCK_TICK - elapsed + 0.05
            try:
                await asyncio.wait_for(progress.changed.wait(), min(TYPING_EVERY, to_tick))
            except asyncio.TimeoutError:
                pass
            progress.changed.clear()
            elapsed = time.monotonic() - progress.started
            if elapsed < (STEPS_AFTER if progress.steps else STATUS_AFTER):
                continue
            new_steps = len(progress.steps) != seen_steps
            tick = clock_tick(elapsed)
            if status_id is None:
                status_id = await telegram.send(topic, progress.render(elapsed))
            elif tick != shown_tick or (new_steps and elapsed - last_edit >= STEP_EDIT_EVERY):
                await telegram.edit(topic, status_id, progress.render(elapsed))
            else:
                continue
            last_edit, seen_steps, shown_tick = elapsed, len(progress.steps), tick
    except asyncio.CancelledError:
        return status_id
