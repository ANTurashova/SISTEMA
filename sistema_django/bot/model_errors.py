"""Модель не ответила: текст для пользователя и какие модели предложить на замену."""
from __future__ import annotations

import time

from bot.llm import catalog
from bot.llm.base import ModelResult
from bot.llm.errors import PROVIDER_ERRORS, reset_time

from . import texts

LIMIT_MEMORY_SEC = 3600


def error_kind(result: ModelResult) -> str:
    return result.error.kind if result.error else "bad_output"


def error_message(result: ModelResult) -> str:
    kind = error_kind(result)
    key = f"{kind}_claude" if result.provider == "claude" and f"{kind}_claude" in texts.ERRORS else kind
    msg = texts.ERRORS.get(key, texts.ERRORS["crashed"])
    if result.error and kind in ("rate_limit", "model_limit"):
        when = reset_time(result.error.detail)
        if when:
            msg += texts.LIMIT_RESETS.format(when=when)
    return msg


class ProviderHealth:
    """Кто недавно упёрся в лимит, подписку или вход: «claude» (весь поставщик) или
    «claude:<модель>» (отдельный лимит семейства) -> причина. Помнится час или до удачного ответа.

    Правила — по официальным текстам ошибок (code.claude.com/docs/en/errors, справка OpenAI):
    - общий лимит, вход, подписка (auth, rate_limit, plan) — недоступен весь поставщик:
      лимит ChatGPT Plus и сессионный/недельный лимит Claude общие на все модели;
    - отдельный лимит семейства Claude (model_limit: «hit your Opus limit») — только это семейство;
    - закончилась подписка Plus (plan у Codex) — добавляется бесплатная модель (free в models.list);
    - сбой или таймаут одной модели — все, кроме неё.
    """

    def __init__(self) -> None:
        self._down: dict[str, tuple[float, str]] = {}

    def failed(self, provider: str, model: str, kind: str) -> None:
        if kind in PROVIDER_ERRORS:
            self._down[provider] = (time.monotonic(), kind)
        elif kind == "model_limit":
            self._down[f"{provider}:{model}"] = (time.monotonic(), kind)

    def answered(self, provider: str, model: str) -> None:
        self._down.pop(provider, None)
        self._down.pop(f"{provider}:{model}", None)

    def down(self) -> dict[str, str]:
        now = time.monotonic()
        return {key: why for key, (when, why) in self._down.items() if now - when < LIMIT_MEMORY_SEC}

    def alternatives(self, provider: str, model: str, kind: str) -> tuple[list[catalog.ModelChoice], bool]:
        """Модели на замену упавшей: (модели, «сейчас недоступно всё»). Если недоступно всё —
        все модели, кроме упавшей: лимит мог восстановиться."""
        down = self.down()
        everything = catalog.choices()

        def failed(c: catalog.ModelChoice) -> bool:
            return c.provider == provider and (kind in PROVIDER_ERRORS or c.model == model)

        offer = [c for c in everything if not failed(c) and c.provider not in down
                 and f"{c.provider}:{c.model}" not in down]
        free = catalog.free_choice()
        if down.get("codex") == "plan" and free and free.model != model:
            offer.append(free)
        if offer:
            return offer, False
        fallback = [c for c in everything if not failed(c)]
        return fallback, bool(fallback)
