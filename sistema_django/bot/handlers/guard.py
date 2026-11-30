"""Проверка до любой обработки: повторы update_id и кто может писать боту."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Update

from core.runs.models import ProcessedUpdate
from core.spheres import services
from sistema_django.config import Settings


class GuardMiddleware(BaseMiddleware):
    """Владелец — везде; гость гостевой сферы — только в её гиперчате; остальные — молча мимо."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        assert isinstance(event, Update)
        _, created = await ProcessedUpdate.objects.aget_or_create(update_id=event.update_id)
        if not created:
            return None
        if event.my_chat_member is not None:
            return await handler(event, data)
        user = data.get("event_from_user")
        if user is None or user.is_bot:
            return None
        if not self.settings.is_owner(user.id):
            chat = data.get("event_chat")
            if chat is None or not await services.is_guest_of(chat.id, user.id):
                return None
        return await handler(event, data)
