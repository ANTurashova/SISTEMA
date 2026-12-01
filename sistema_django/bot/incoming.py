"""Входящие сообщения темы: пачка сообщений на один ответ и подготовка вложений для модели."""
from __future__ import annotations

import logging
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Protocol

from django.utils import timezone

from core.runs.models import TaskRun
from core.runs.conversation import TurnInput

from . import texts
from .media import Attachment, MediaTooLarge

log = logging.getLogger(__name__)


class Media(Protocol):
    async def download(self, attachment: Attachment, target: Path) -> None: ...


Keep = Callable[[Path, Attachment, "Incoming"], Awaitable[str | None]]
"""Сохранить скачанное вложение в файлы темы; вернуть путь, как в промпте (или None)."""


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


@dataclass
class Prepared:
    """Пачка для модели: тексты (в запрос и в историю), картинки и замечания для пользователя."""
    inputs: list[TurnInput] = field(default_factory=list)
    history: list[TurnInput] = field(default_factory=list)
    images: list[Path] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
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
                  stopped: Callable[[], bool], keep: Keep | None = None) -> Prepared:
    """Скачать вложения пачки в folder и сохранить их в файлы темы (keep). Картинку модель видит
    сама, другой файл читает по пути; из folder их удаляют после ответа, в файлах темы они живут
    неделю. В историю попадает пометка с путём в файлах темы."""
    prepared = Prepared()

    async def download(item: Incoming, attachment: Attachment, idx: int) -> tuple[str, str]:
        """(пометка для запроса, путь в файлах темы); пометка пустая — вложение модели не передаётся."""
        if media is None:
            prepared.notices.append(texts.MEDIA_DOWNLOAD_FAILED)
            return "", ""
        where = folder if attachment.is_image else folder / str(idx)
        dest = where / (f"{idx}{attachment.suffix}" if attachment.is_image else attachment.safe_name())
        try:
            where.mkdir(mode=0o700, parents=True, exist_ok=True)
            await media.download(attachment, dest)
            if stopped():
                return "", ""
            size = size_label(dest.stat().st_size)
        except MediaTooLarge:
            prepared.notices.append(texts.MEDIA_TOO_LARGE)
            return "", ""
        except Exception as exc:
            log.warning("Media download failed (%s)", type(exc).__name__)
            prepared.notices.append(texts.MEDIA_DOWNLOAD_FAILED)
            return "", ""
        prepared.downloaded += 1
        saved = (await keep(dest, attachment, item) if keep else None) or ""
        path = saved or str(dest)
        if attachment.is_image:
            if not vision:
                prepared.notices.append(texts.PHOTO_UNSUPPORTED)
                return "", saved
            prepared.images.append(dest)
            return f"[Фото №{len(prepared.images)}, файл {path}]", saved
        return f"[Файл «{attachment.name}» ({size}), путь {path}]", saved

    for idx, item in enumerate(batch.items, 1):
        if stopped():
            break
        attachment = item.attachment
        if attachment is None:
            prepared.add(item, item.text)
            continue
        label, saved = await download(item, attachment, idx)
        caption = f"\nПодпись: {item.text}" if item.text else ""
        name = "Фото" if attachment.is_image else f"Файл «{attachment.name}»"
        where = f", {saved}" if saved else ""
        if label:
            prepared.add(item, label + caption, history=f"[{name}{where}]{caption}")
        elif saved:
            prepared.add(item, f"[{name}{where}]{caption}")
        elif item.text:
            prepared.add(item, item.text)
    return prepared
