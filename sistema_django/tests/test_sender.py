"""Отправка нескольких файлов: альбомами документов, с запасным путём по одному."""
from __future__ import annotations

from types import SimpleNamespace

from aiogram.exceptions import TelegramBadRequest

from bot.sender import TelegramSender


class FakeBot:
    def __init__(self, reject_albums: bool = False) -> None:
        self.reject_albums = reject_albums
        self.calls: list[tuple] = []
        self._next = 0

    def _msg(self):
        self._next += 1
        return SimpleNamespace(message_id=self._next)

    async def send_media_group(self, chat_id, media, message_thread_id=None):
        if self.reject_albums:
            raise TelegramBadRequest(method=None, message="Bad Request: some error")
        self.calls.append(("album", [m.media.filename for m in media], [m.caption for m in media]))
        return [self._msg() for _ in media]

    async def send_document(self, chat_id, document, caption=None, message_thread_id=None,
                            disable_content_type_detection=None):
        self.calls.append(("doc", document.filename, caption))
        return self._msg()


async def test_send_files_as_albums():
    files = [(b"x", f"{i}.docx") for i in range(1, 12)]
    bot = FakeBot()
    ids = await TelegramSender(bot).send_files(-1, 7, files, caption="Готово")
    assert ids == list(range(1, 12))
    assert bot.calls == [("album", [f"{i}.docx" for i in range(1, 11)], [None] * 10),
                         ("doc", "11.docx", "Готово")]

    bot = FakeBot(reject_albums=True)
    assert await TelegramSender(bot).send_files(-1, 7, files[:2], caption="c") == [1, 2]
    assert bot.calls == [("doc", "1.docx", None), ("doc", "2.docx", "c")]
