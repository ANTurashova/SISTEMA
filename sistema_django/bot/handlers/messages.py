"""Обычные сообщения в темах: текст, вложение, ответ на сообщение, пересылка — в пачку и агенту."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.types import (Message, MessageOriginChannel, MessageOriginChat, MessageOriginHiddenUser,
                           MessageOriginUser)

from core.spheres import services
from core.spheres.models import Topic
from sistema_django import paths
from sistema_django.config import Settings

from .. import emoji, progress, texts
from ..formatting import entities_to_markdown, quote_markdown, split_message
from ..incoming import Incoming
from ..media import IMAGE_DOCUMENT_TYPES, MAX_FILE_BYTES, Attachment, MediaTooLarge, TelegramMedia
from ..runner import Runner
from ..speech import Transcriber
from .chats import late_registration

log = logging.getLogger(__name__)

MESSAGE_WAIT_SEC = 0.3
ALBUM_WAIT_SEC = 1.0
EXPECTED_MEDIA_WAIT_SEC = 5.0
BATCH_MAX_WAIT_SEC = 8.0
MEDIA_WORDS = re.compile(r"\b(?:файл|документ|фот[оок]|скан|вложени|шаблон|пример|архив|альбом|пдф)\w*", re.I)
REPLY_TEXT_LIMIT = 3000


def router() -> Router:
    r = Router(name="messages")
    r.message.register(on_message, F.chat.type == ChatType.SUPERGROUP)
    return r


@dataclass
class _Group:
    items: list[Incoming]
    flush_at: float
    latest_flush: float
    changed: asyncio.Event = field(default_factory=asyncio.Event)


def _wait_for(items: list[Incoming]) -> float:
    if any(item.media_group_id for item in items):
        return ALBUM_WAIT_SEC
    if not any(item.attachment for item in items) and any(MEDIA_WORDS.search(item.text) for item in items):
        return EXPECTED_MEDIA_WAIT_SEC
    return MESSAGE_WAIT_SEC


class MessageGroups:
    """Пачки по теме и автору: его сообщения, пересылки и альбомы подряд идут в один ответ."""

    def __init__(self, runner: Runner) -> None:
        self.runner = runner
        self._groups: dict[tuple[int, int], _Group] = {}

    def has_pending(self, topic_id: int) -> bool:
        return any(key[0] == topic_id for key in self._groups)

    def cancel(self, topic_id: int) -> bool:
        """/stop, /new, /delete: несобранные пачки темы — не отправлять."""
        keys = [key for key in self._groups if key[0] == topic_id]
        for key in keys:
            self._groups.pop(key).changed.set()
        return bool(keys)

    async def collect(self, topic: Topic, author_id: int, item: Incoming) -> None:
        key = (topic.id, author_id)
        loop = asyncio.get_running_loop()
        now = loop.time()
        group = self._groups.get(key)
        if group is not None:
            group.items.append(item)
            group.flush_at = min(group.latest_flush, now + _wait_for(group.items))
            group.changed.set()
            return
        items = [item]
        group = self._groups[key] = _Group(items, now + _wait_for(items), now + BATCH_MAX_WAIT_SEC)
        try:
            while self._groups.get(key) is group:
                remaining = group.flush_at - loop.time()
                if remaining <= 0:
                    break
                group.changed.clear()
                try:
                    async with asyncio.timeout(remaining):
                        await group.changed.wait()
                except TimeoutError:
                    pass
            if self._groups.get(key) is not group:
                return
        finally:
            if self._groups.get(key) is group:
                del self._groups[key]
        await self.runner.run_items(topic, sorted(group.items, key=lambda i: i.message_id or 0))


def forwarded_from(message: Message) -> str:
    origin = message.forward_origin
    if isinstance(origin, MessageOriginUser):
        return origin.sender_user.full_name
    if isinstance(origin, MessageOriginHiddenUser):
        return origin.sender_user_name
    if isinstance(origin, MessageOriginChat):
        return origin.sender_chat.title or "чат (без названия)"
    if isinstance(origin, MessageOriginChannel):
        return origin.chat.title or "канал (без названия)"
    return ""


def attachment_of(msg) -> Attachment | None:
    """Вложение сообщения: фото (самый большой размер), картинка файлом или любой другой файл."""
    if getattr(msg, "photo", None):
        photo = max(msg.photo, key=lambda p: (p.width * p.height, p.file_size or 0))
        return Attachment(photo.file_id, photo.file_size)
    doc = getattr(msg, "document", None)
    if doc is None:
        return None
    doc_type = (doc.mime_type or "").lower()
    if doc_type in IMAGE_DOCUMENT_TYPES:
        return Attachment(doc.file_id, doc.file_size, IMAGE_DOCUMENT_TYPES[doc_type])
    return Attachment(doc.file_id, doc.file_size, Path(doc.file_name or "").suffix, doc.file_name or "file")


def reply_context(message: Message, settings: Settings) -> tuple[str, Attachment | None]:
    """Сообщение, на которое отвечает пользователь: пометка с его текстом (или выделенной цитатой) и вложение
    (фото или файл — так агент получает заново файл из прошлых сообщений).

    В темах форума Telegram ставит «ответ» на сообщение о создании темы у каждого сообщения —
    это не ответ. Ответ на сообщение из другого чата (external_reply) — вложение и цитата.
    """
    target = message.reply_to_message
    if target is not None and (target.forum_topic_created is not None
                               or target.message_id == message.message_thread_id):
        target = None
    external = message.external_reply
    if target is None and external is None:
        return "", None
    if message.quote is not None and message.quote.text:
        quoted = entities_to_markdown(message.quote.text, message.quote.entities)
    elif target is not None:
        quoted = entities_to_markdown(target.text or target.caption or "", target.entities or target.caption_entities)
    else:
        quoted = ""
    attachment = attachment_of(target if target is not None else external)
    if target is None:
        who = "из другого чата"
    elif target.forward_origin is not None:
        who = f"(переслано от {forwarded_from(target)})"
    elif target.from_user is not None and target.from_user.is_bot:
        who = "агента"
    elif target.from_user is not None and settings.is_owner(target.from_user.id):
        who = "пользователя"
    else:
        who = target.from_user.full_name if target.from_user else ""
    note = f"[В ответ на сообщение {who}".replace("  ", " ")
    if attachment:
        note += " с " + ("фото" if attachment.is_image else f"файлом «{attachment.name}»")
    if quoted:
        note += f": «{quoted[:REPLY_TEXT_LIMIT]}" + ("…" if len(quoted) > REPLY_TEXT_LIMIT else "") + "»"
    return note + "]", attachment


def _text(message: Message, attachment: Attachment | None) -> str:
    if message.text:
        preview = message.link_preview_options.url if message.link_preview_options else None
        return entities_to_markdown(message.text, message.entities, preview)
    if message.sticker:
        return f"[Стикер {message.sticker.emoji}]" if message.sticker.emoji else "[Стикер]"
    return entities_to_markdown(message.caption or "", message.caption_entities) if attachment else ""


async def transcribe_voice(message: Message, bot: Bot, runner: Runner, topic: Topic,
                           speech: Transcriber | None) -> str:
    """Голосовое → текст. Расшифровка сразу показывается в теме — цитатой.
    Пустая строка — голосовое дальше не передаётся (о причине уже сказано)."""
    if speech is None:
        await runner.telegram.send(topic, texts.VOICE_UNSUPPORTED)
        return ""
    voice = message.voice
    target = paths.tmp_dir() / "voice" / f"{message.chat.id}_{message.message_id}.ogg"
    target.parent.mkdir(parents=True, exist_ok=True)
    status = progress.Progress()
    status.add(texts.VOICE_TRANSCRIBING)
    try:
        async with progress.shown(runner.telegram, topic, status):
            await TelegramMedia(bot).download(Attachment(voice.file_id, voice.file_size, ".ogg", "voice.ogg"),
                                              target)
            text = await speech.transcribe(target)
    except MediaTooLarge:
        await runner.telegram.send(topic, texts.MEDIA_TOO_LARGE)
        return ""
    except Exception:
        log.exception("voice transcription failed")
        await runner.telegram.send(topic, texts.VOICE_FAILED)
        return ""
    finally:
        target.unlink(missing_ok=True)
    if not text:
        await runner.telegram.send(topic, texts.VOICE_EMPTY)
        return ""
    for part in split_message(text):
        await runner.telegram.send(topic, quote_markdown(part), markdown=True)
    return text


async def on_message(message: Message, bot: Bot, runner: Runner, settings: Settings,
                     groups: MessageGroups, speech: Transcriber | None = None) -> None:
    if message.from_user is None:
        return
    topic = await services.find_topic(message.chat.id, message.message_thread_id)
    if topic is None:
        topic = await late_registration(message, bot)
        if topic is None:
            return
    attachment = attachment_of(message)
    voice_text = ""
    if attachment is None and message.voice:
        voice_text = await transcribe_voice(message, bot, runner, topic, speech)
        if not voice_text:
            return
    if attachment is None and (message.video or message.video_note or message.audio or message.animation):
        await message.reply(texts.MEDIA_UNSUPPORTED)
        return
    if attachment and attachment.file_size is not None and attachment.file_size > MAX_FILE_BYTES:
        await message.reply(texts.MEDIA_TOO_LARGE)
        return
    text = _text(message, attachment)
    if voice_text:
        caption = entities_to_markdown(message.caption or "", message.caption_entities)
        text = "\n".join(filter(None, [texts.VOICE_FOR_AGENT.format(text=voice_text), caption]))
    reply_note, replied = reply_context(message, settings)
    media_group_id = message.media_group_id if attachment else None
    if replied is not None and attachment is None:
        if replied.file_size is None or replied.file_size <= MAX_FILE_BYTES:
            attachment = replied
            if message.reply_to_message is not None:
                media_group_id = message.reply_to_message.media_group_id
        else:
            reply_note = reply_note[:-1] + " — вложение больше 20 МБ, не передано]"
    elif replied is not None:
        reply_note = reply_note[:-1] + " — его вложение не передано: в ответе своё]"
    emoji_ids = emoji.custom_emoji_ids(message.entities, message.caption_entities)
    packs_note = await emoji.remember_from(runner, topic, emoji_ids)
    text = "\n".join(filter(None, [reply_note, text, packs_note]))
    if not text and not attachment:
        await message.reply(texts.MEDIA_UNSUPPORTED)
        return
    user = message.from_user
    author = await services.message_author(topic.sphere, user.id, user.first_name, owner=settings.is_owner(user.id))
    item = Incoming(text, [message.message_id], attachment, message.date,
                    forwarded_from=forwarded_from(message), author=author, emoji_ids=emoji_ids,
                    media_group_id=media_group_id)
    await groups.collect(topic, user.id, item)
