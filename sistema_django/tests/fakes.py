"""Фейковый адаптер для тестов: возвращает заданные ответы, запоминает запросы."""
from __future__ import annotations

import asyncio

from bot.llm.base import ModelError, ModelRequest, ModelResult, Usage


class FakeAdapter:
    capabilities = {"vision", "web_search", "reasoning_effort"}

    def __init__(self, replies: list[str | ModelError] | None = None, delay: float = 0) -> None:
        self.replies = list(replies or ["Готово."])
        self.delay = delay
        self.requests: list[ModelRequest] = []
        self._events: dict[str, asyncio.Event] = {}

    async def invoke(self, req: ModelRequest, run_key: str) -> ModelResult:
        self.requests.append(req)
        ev = self._events.setdefault(run_key, asyncio.Event())
        if self.delay:
            try:
                await asyncio.wait_for(ev.wait(), timeout=self.delay)
                return ModelResult(error=ModelError("cancelled"))
            except asyncio.TimeoutError:
                pass
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, ModelError):
            return ModelResult(error=reply)
        return ModelResult(text=reply, usage=Usage(input_tokens=100, output_tokens=10),
                           usage_source="reported", duration_ms=5)

    async def cancel(self, run_key: str) -> bool:
        ev = self._events.get(run_key)
        if ev is None:
            return False
        ev.set()
        return True
