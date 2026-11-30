from __future__ import annotations

from aiogram.types import CallbackQuery

from core.spheres.models import Topic


async def topic_from_callback(cb: CallbackQuery, topic_id: int) -> Topic | None:
    """Тема кнопки — только если кнопка нажата в чате этой темы."""
    topic = await Topic.objects.select_related("sphere").filter(pk=topic_id).afirst()
    if topic is None or cb.message is None or topic.sphere.chat_id != cb.message.chat.id:
        return None
    return topic
