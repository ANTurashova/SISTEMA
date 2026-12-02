"""Обработчики Telegram. Решения — в core.spheres.services и bot.runner; здесь только разбор
событий. Настройки, Runner и пачки сообщений aiogram передаёт обработчикам по именам параметров
(settings, runner, groups, speech)."""
from __future__ import annotations

from aiogram import Dispatcher

from sistema_django.config import Settings

from ..runner import Runner
from ..speech import Transcriber
from . import chats, commands, messages, models
from .guard import GuardMiddleware
from .messages import MessageGroups

__all__ = ["GuardMiddleware", "build_dispatcher"]


def build_dispatcher(settings: Settings, runner: Runner, speech: Transcriber | None = None) -> Dispatcher:
    dp = Dispatcher(settings=settings, runner=runner, groups=MessageGroups(runner), speech=speech)
    dp.update.outer_middleware(GuardMiddleware(settings))
    for module in (chats, commands, models, messages):
        dp.include_router(module.router())
    return dp
