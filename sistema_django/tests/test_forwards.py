import asyncio
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from aiogram.types import Update

from bot import handlers
from bot.runner import Runner
from .fakes import FakeAdapter
from core.spheres import services
from core.spheres.models import Sphere

from .conftest import OWNER_A

pytestmark = pytest.mark.django_db(transaction=True)


async def test_messages_in_a_row_get_one_answer(data_dir, settings_obj, sender, monkeypatch):
    await services.register_pending_chat(-100, "ALPHA")
    await services.set_chat_kind(-100, Sphere.Kind.SPHERE)
    adapter = FakeAdapter(["Общий ответ", "Ответ на обычное сообщение"])
    runner = Runner(sender, adapter, settings_obj)
    monkeypatch.setattr(runner, "reset", AsyncMock())
    dispatcher = handlers.build_dispatcher(settings_obj, runner)

    def update(mid, text, *, forwarded=True, entities=None):
        message = {
            "message_id": mid, "date": 1700000000, "text": text,
            "chat": {"id": -100, "type": "supergroup"},
            "from": {"id": OWNER_A, "is_bot": False, "first_name": "A"},
        }
        if entities:
            message["entities"] = entities
        if forwarded:
            message["forward_origin"] = {"type": "hidden_user", "date": 1600000000, "sender_user_name": "Б"}
        return Update.model_validate({"update_id": mid, "message": message})

    async with Bot("123:TEST").context() as bot:
        async def later(upd):
            await asyncio.sleep(0.1)
            await dispatcher.feed_update(bot, upd)

        await asyncio.gather(
            dispatcher.feed_update(bot, update(9, "Сохрани это себе", forwarded=False)),
            later(update(12, "Последняя пересылка")),
            later(update(10, "Первая пересылка")),
            later(update(11, "/new")),
        )
        assert sender.texts() == ["Общий ответ"]
        assert len(adapter.requests) == 1
        prompt = adapter.requests[0].prompt
        assert (prompt.index("Сохрани это себе") < prompt.index("Первая пересылка") < prompt.index('"/new"')
                < prompt.index("Последняя пересылка"))
        assert prompt.count('"переслано от": "Б"') == 3

        await asyncio.wait_for(
            dispatcher.feed_update(bot, update(13, "Сообщение ❤️ от себя, приятного просмотра", forwarded=False,
                                               entities=[{"type": "text_link", "offset": 32, "length": 9,
                                                          "url": "https://youtu.be/x"}])), timeout=2,
        )
        monkeypatch.setattr(runner, "run_items", AsyncMock())
        chat = {"id": -100, "type": "supergroup", "is_forum": True}
        bot_photo = {"message_id": 5, "date": 1700000000, "chat": chat, "message_thread_id": 3,
                     "from": {"id": 1, "is_bot": True, "first_name": "SISTEMA"}, "caption": "Котик",
                     "photo": [{"file_id": "small", "file_unique_id": "s", "width": 90, "height": 90},
                               {"file_id": "big", "file_unique_id": "b", "width": 900, "height": 900}]}
        topic_start = {"message_id": 3, "date": 1700000000, "chat": chat,
                       "forum_topic_created": {"name": "Тема", "icon_color": 1}}
        bot_doc = {"message_id": 6, "date": 1700000000, "chat": chat, "message_thread_id": 3,
                   "from": {"id": 1, "is_bot": True, "first_name": "SISTEMA"},
                   "document": {"file_id": "doc", "file_unique_id": "d", "file_name": "Отчёт.docx",
                                "mime_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}}
        for mid, target in ((14, bot_photo), (15, topic_start), (16, bot_doc)):
            await dispatcher.feed_update(bot, Update.model_validate({"update_id": mid, "message": {
                "message_id": mid, "date": 1700000000, "text": "Видишь фотку?", "chat": chat,
                "message_thread_id": 3, "is_topic_message": True, "reply_to_message": target,
                "from": {"id": OWNER_A, "is_bot": False, "first_name": "A"}}}))
        (reply,), (plain,), (doc_reply,) = [call.args[1] for call in runner.run_items.await_args_list]
        assert reply.attachment.file_id == "big"
        assert reply.text == "[В ответ на сообщение агента с фото: «Котик»]\nВидишь фотку?"
        assert plain.attachment is None and plain.text == "Видишь фотку?"
        assert doc_reply.attachment.name == "Отчёт.docx" and not doc_reply.attachment.is_image
        assert doc_reply.text.startswith("[В ответ на сообщение агента с файлом «Отчёт.docx»]")
    runner.reset.assert_not_awaited()
    assert sender.texts() == ["Общий ответ", "Ответ на обычное сообщение"]
    history, new_message = adapter.requests[1].prompt.split("Новое сообщение пользователя", 1)
    assert history.count('"переслано от": "Б"') == 3
    assert "приятного [просмотра](https://youtu.be/x)" in new_message and "переслано от" not in new_message
