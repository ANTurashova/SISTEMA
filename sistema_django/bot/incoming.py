"""Входящие сообщения темы: пачка сообщений на один ответ и подготовка вложений для модели."""
from __future__ import annotations

import logging
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Protocol

from django.utils import timezone

from core.runs.models import TaskRun
from core.runs.conversation import TurnInput
from core.spheres.models import Topic

from . import texts
from .media import Attachment, MediaTooLarge

log = logging.getLogger(__name__)
RECENT_MEDIA_SEC = 30 * 60
RECENT_MEDIA_LIMIT = 10
RECENT_MEDIA_TOPICS = 128


class Media(Protocol):
    async def download(self, attachment: Attachment, target: Path) -> None: ...


@dataclass
class Incoming:
    text: str
    ids: list[int]
    attachment: Attachment | None = None
    sent_at: datetime = field(default_factory=timezone.now)
    forwarded_from: str = ""
    from_agent: str = ""
    hop: int = 0
    author: str = ""
    emoji_ids: list[str] = field(default_factory=list)
    media_group_id: str | None = None

    @property
    def message_id(self) -> int | None:
        return self.ids[0] if self.ids else None

    def turn(self, text: str) -> TurnInput:
        return TurnInput(self.message_id, text, self.sent_at, self.forwarded_from, self.from_agent, self.author)


@dataclass
class Batch:
    """Сообщения, на которые агент даст один ответ. Пока ответ не начался, пачка пополняется."""
    kind: str
    generation: int
    items: list[Incoming]
    task: asyncio.Task[TaskRun] | None = None

    def message_ids(self) -> list[int]:
        return [mid for item in self.items for mid in item.ids]

    def media_refs(self) -> list[dict]:
        return [{"message_id": item.message_id, "file_id": item.attachment.file_id,
                 "kind": "photo" if item.attachment.is_image else "file"}
                for item in self.items if item.attachment]

    def hop(self) -> int:
        """Место в цепочке поручений: если пользователь написал сам — 0."""
        if any(not item.from_agent for item in self.items):
            return 0
        return max(item.hop for item in self.items)

    def emoji_ids(self) -> list[str]:
        return list(dict.fromkeys(eid for item in self.items for eid in item.emoji_ids))


@dataclass(frozen=True)
class _MediaRef:
    file: Attachment
    group: str | None


class RecentMedia:
    """Последняя пачка вложений темы. Только ссылки Telegram, без копий файлов и подписей."""

    def __init__(self) -> None:
        self._topics: OrderedDict[int, tuple[float, tuple[int, ...], list[_MediaRef]]] = OrderedDict()

    def clear(self, topic_id: int) -> None:
        self._topics.pop(topic_id, None)

    def recall(self, topic: Topic, batch: Batch) -> list[Attachment]:
        if batch.kind != TaskRun.Kind.ANSWER or not any(i.message_id and not i.from_agent for i in batch.items):
            return []
        now = time.monotonic()
        guests = tuple(topic.sphere.guest_user_ids)
        entry = self._topics.get(topic.id)
        previous = entry[2] if entry and now < entry[0] and guests == entry[1] else []
        if entry and not previous:
            self.clear(topic.id)
        current = [_MediaRef(i.attachment, i.media_group_id) for i in batch.items if i.attachment]
        if not current:
            return [ref.file for ref in previous]
        groups = {ref.group for ref in current if ref.group}
        seen = {ref.file.file_id for ref in current}
        extra = [ref for ref in previous if ref.group in groups and ref.file.file_id not in seen]
        unique = {ref.file.file_id: ref for ref in [*current, *extra]}
        self._topics[topic.id] = (now + RECENT_MEDIA_SEC, guests, list(unique.values())[:RECENT_MEDIA_LIMIT])
        self._topics.move_to_end(topic.id)
        if len(self._topics) > RECENT_MEDIA_TOPICS:
            self._topics.popitem(last=False)
        return [ref.file for ref in extra]


@dataclass
class Prepared:
    """Пачка для модели: тексты (в запрос и в историю), картинки и замечания для пользователя."""
    inputs: list[TurnInput] = field(default_factory=list)
    history: list[TurnInput] = field(default_factory=list)
    images: list[Path] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    recalled: list[str] = field(default_factory=list)
    downloaded: int = 0

    def add(self, item: Incoming, text: str, *, history: str | None = None) -> None:
        self.inputs.append(item.turn(text))
        self.history.append(item.turn(text if history is None else history))

    def own_text(self) -> str:
        """Что написал сам пользователь (без пересылок) — по нему выбирается модель."""
        return "\n".join(item.text for item in self.inputs if not item.forwarded_from)


def size_label(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} МБ" if n >= 1024 * 1024 else f"{n // 1024 + 1} КБ"


async def prepare(batch: Batch, folder: Path, media: Media | None, *, vision: bool,
                  stopped: Callable[[], bool], recalled: Sequence[Attachment] = ()) -> Prepared:
    """Скачать вложения пачки в folder. Картинку модель видит сама, другой файл читает по пути;
    после ответа их удаляют, в историю попадает только пометка."""
    prepared = Prepared()

    async def download(attachment: Attachment, idx: int, *, notify: bool = True) -> str:
        error = ""
        if attachment.is_image and not vision:
            error = texts.PHOTO_UNSUPPORTED
        elif media is None:
            error = texts.MEDIA_DOWNLOAD_FAILED
        else:
            where = folder if attachment.is_image else folder / str(idx)
            dest = where / (f"{idx}{attachment.suffix}" if attachment.is_image else attachment.safe_name())
            try:
                where.mkdir(mode=0o700, parents=True, exist_ok=True)
                await media.download(attachment, dest)
                if stopped():
                    return ""
                size = size_label(dest.stat().st_size)
            except MediaTooLarge:
                error = texts.MEDIA_TOO_LARGE
            except Exception as exc:
                log.warning("Media download failed (%s)", type(exc).__name__)
                error = texts.MEDIA_DOWNLOAD_FAILED
            else:
                prepared.downloaded += 1
                if attachment.is_image:
                    prepared.images.append(dest)
                    return f"[Фото №{len(prepared.images)}, файл {dest}]"
                return f"[Файл «{attachment.name}» ({size}), путь {dest}]"
        if notify:
            prepared.notices.append(error)
        return ""

    for idx, item in enumerate(batch.items, 1):
        if stopped():
            break
        attachment = item.attachment
        if attachment is None:
            prepared.add(item, item.text)
            continue
        label = await download(attachment, idx)
        if label:
            caption = f"\nПодпись: {item.text}" if item.text else ""
            name = "Фото" if attachment.is_image else f"Файл «{attachment.name}»"
            prepared.add(item, label + caption, history=f"[{name}]{caption}")
        elif item.text:
            prepared.add(item, item.text)
    explicit = any(i.attachment for i in batch.items)
    for idx, attachment in enumerate(recalled, len(batch.items) + 1):
        if stopped():
            break
        label = await download(attachment, idx, notify=explicit)
        if label:
            prepared.recalled.append(label)
    return prepared
