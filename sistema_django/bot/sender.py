"""Отправка в Telegram с повторами при сетевых сбоях (раздел 7.4)."""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Protocol, TypeVar

from aiogram import Bot
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.types import BufferedInputFile, InputMediaDocument

from core.spheres.models import Topic

from .formatting import cap_emoji, markdown_to_html, plain_emoji

log = logging.getLogger(__name__)
ATTEMPTS = 3
ALBUM_MAX_FILES = 10
ALBUM_MAX_BYTES = 50 * 1024 * 1024
_THREAD_GONE = ("message thread not found", "topic_deleted", "topic_id_invalid")


def album_chunks(files: list[tuple[bytes, str]]) -> list[list[tuple[bytes, str]]]:
    """Файлы по альбомам Telegram: не больше 10 штук и (с запасом) 50 МБ на один запрос."""
    albums: list[list[tuple[bytes, str]]] = []
    size = 0
    for file in files:
        if not albums or len(albums[-1]) >= ALBUM_MAX_FILES or size + len(file[0]) > ALBUM_MAX_BYTES:
            albums.append([])
            size = 0
        albums[-1].append(file)
        size += len(file[0])
    return albums


class TopicGone(Exception):
    """Темы, в которую шлёт бот, в Telegram больше нет."""


class Sender(Protocol):
    async def send(self, chat_id: int, thread_id: int | None, text: str, *,
                   markdown: bool = False, reply_markup=None) -> int: ...
    async def send_file(self, chat_id: int, thread_id: int | None, data: bytes, filename: str, *,
                        caption: str = "") -> int: ...
    async def send_files(self, chat_id: int, thread_id: int | None, files: list[tuple[bytes, str]], *,
                         caption: str = "") -> list[int]: ...
    async def edit(self, chat_id: int, message_id: int, text: str) -> None: ...
    async def delete(self, chat_id: int, message_id: int) -> None: ...
    async def typing(self, chat_id: int, thread_id: int | None) -> None: ...


class TelegramSender:
    def __init__(self, bot: Bot) -> None:
        self.bot = bot

    async def _retry(self, make_call):
        for attempt in range(1, ATTEMPTS + 1):
            try:
                return await make_call()
            except TelegramBadRequest as exc:
                if any(text in exc.message.lower() for text in _THREAD_GONE):
                    raise TopicGone(exc.message) from None
                raise
            except TelegramRetryAfter as exc:
                if attempt == ATTEMPTS:
                    raise
                await asyncio.sleep(exc.retry_after)
            except TelegramNetworkError:
                if attempt == ATTEMPTS:
                    raise
                await asyncio.sleep(2 * attempt)

    async def send(self, chat_id: int, thread_id: int | None, text: str, *,
                   markdown: bool = False, reply_markup=None) -> int:
        async def send(body: str, parse_mode: ParseMode | None = None) -> int:
            msg = await self._retry(lambda: self.bot.send_message(
                chat_id, body, message_thread_id=thread_id, disable_web_page_preview=True,
                parse_mode=parse_mode, reply_markup=reply_markup,
            ))
            return msg.message_id

        if markdown:
            text = cap_emoji(text)
            html = markdown_to_html(text)
            for body in dict.fromkeys(filter(None, (html, plain_emoji(html)))):
                try:
                    return await send(body, ParseMode.HTML)
                except TelegramBadRequest as exc:
                    if "<tg-emoji" in body:
                        log.warning("Telegram rejected custom emoji (%s); sending ordinary emoji", exc.message)
                        continue
                    if not any(error in exc.message.lower() for error in (
                        "can't parse entities", "message is too long", "message text is empty",
                    )):
                        raise
                    log.warning("Telegram rejected formatted answer; sending plain text")
                    break
            text = plain_emoji(text)
        return await send(text)

    async def send_file(self, chat_id: int, thread_id: int | None, data: bytes, filename: str, *,
                        caption: str = "") -> int:
        """Всегда документом, байт в байт: картинки тоже (фото Telegram пережимает и уменьшает)."""
        caption = caption[:1024] or None
        msg = await self._retry(lambda: self.bot.send_document(
            chat_id, BufferedInputFile(data, filename), caption=caption, message_thread_id=thread_id,
            disable_content_type_detection=True))
        return msg.message_id

    async def send_files(self, chat_id: int, thread_id: int | None, files: list[tuple[bytes, str]], *,
                         caption: str = "") -> list[int]:
        """Несколько файлов — альбомом документов (одно сообщение на до 10 файлов), байт в байт.
        Подпись — под последним файлом. Если Telegram альбом не принял — по одному."""
        ids: list[int] = []
        albums = album_chunks(files)
        for n, album in enumerate(albums):
            last_caption = caption if n == len(albums) - 1 else ""
            if len(album) == 1:
                data, name = album[0]
                ids.append(await self.send_file(chat_id, thread_id, data, name, caption=last_caption))
                continue
            media = [InputMediaDocument(media=BufferedInputFile(data, name), disable_content_type_detection=True,
                                        caption=(last_caption[:1024] or None) if i == len(album) - 1 else None)
                     for i, (data, name) in enumerate(album)]
            try:
                msgs = await self._retry(lambda: self.bot.send_media_group(chat_id, media, message_thread_id=thread_id))
            except TelegramBadRequest as exc:
                log.warning("Telegram rejected album of files (%s); sending one by one", exc.message)
                for i, (data, name) in enumerate(album):
                    ids.append(await self.send_file(chat_id, thread_id, data, name,
                                                    caption=last_caption if i == len(album) - 1 else ""))
                continue
            ids.extend(m.message_id for m in msgs)
        return ids

    async def edit(self, chat_id: int, message_id: int, text: str) -> None:
        await self._retry(lambda: self.bot.edit_message_text(text, chat_id=chat_id, message_id=message_id))

    async def delete(self, chat_id: int, message_id: int) -> None:
        await self._retry(lambda: self.bot.delete_message(chat_id, message_id))

    async def typing(self, chat_id: int, thread_id: int | None) -> None:
        await self._retry(lambda: self.bot.send_chat_action(chat_id, ChatAction.TYPING, message_thread_id=thread_id))


T = TypeVar("T")


class TopicSender:
    """Отправка в тему для запусков: сбой Telegram не роняет ответ (вместо id — None).

    Тему, удалённую в самом Telegram, бот иначе не замечает: при первом «темы нет» вызывается
    on_gone(topic) — один раз на тему, пока она в gone.
    """

    def __init__(self, sender: Sender, on_gone: Callable[[Topic], None]) -> None:
        self.raw = sender
        self.on_gone = on_gone
        self.gone: set[int] = set()

    async def send(self, topic: Topic, text: str, *, markdown: bool = False, reply_markup=None) -> int | None:
        return await self._call(topic, self.raw.send(topic.sphere.chat_id, topic.telegram_thread, text,
                                                     markdown=markdown, reply_markup=reply_markup))

    async def send_file(self, topic: Topic, data: bytes, filename: str, caption: str = "") -> int | None:
        return await self._call(topic, self.raw.send_file(topic.sphere.chat_id, topic.telegram_thread, data,
                                                          filename, caption=caption))

    async def send_files(self, topic: Topic, files: list[tuple[bytes, str]], caption: str = "") -> list[int] | None:
        return await self._call(topic, self.raw.send_files(topic.sphere.chat_id, topic.telegram_thread, files,
                                                           caption=caption))

    async def typing(self, topic: Topic) -> None:
        await self._call(topic, self.raw.typing(topic.sphere.chat_id, topic.telegram_thread))

    async def edit(self, topic: Topic, message_id: int, text: str) -> None:
        await self._call(topic, self.raw.edit(topic.sphere.chat_id, message_id, text))

    async def delete(self, topic: Topic, message_id: int) -> None:
        await self._call(topic, self.raw.delete(topic.sphere.chat_id, message_id))

    async def _call(self, topic: Topic, call: Awaitable[T]) -> T | None:
        try:
            return await call
        except TopicGone as exc:
            log.warning("topic %s is gone in Telegram: %s", topic.pk, exc)
            if topic.pk not in self.gone and not topic.is_general:
                self.gone.add(topic.pk)
                self.on_gone(topic)
            return None
        except Exception:
            log.exception("telegram call failed")
            return None
