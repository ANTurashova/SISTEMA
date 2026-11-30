"""Скачивание фото и файлов из Telegram."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest

MAX_FILE_BYTES = 20 * 1024 * 1024

IMAGE_DOCUMENT_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}


class MediaError(Exception):
    """Причина, по которой отдельное вложение нельзя обработать."""


class MediaTooLarge(MediaError):
    pass


@dataclass(frozen=True)
class Attachment:
    """Вложение: картинка (её смотрит модель) или любой другой файл — тогда name, исходное имя."""
    file_id: str
    file_size: int | None = None
    suffix: str = ".jpg"
    name: str = ""

    @property
    def is_image(self) -> bool:
        return not self.name

    def safe_name(self) -> str:
        """Имя для диска: без папок и служебных символов, не длиннее 120 символов."""
        stem = re.sub(r"[\x00-\x1f/\\:*?\"<>|]+", "_", Path(self.name).name).strip(" .")
        return stem[-120:] or "file"


class TelegramMedia:
    def __init__(self, bot: Bot) -> None:
        self.bot = bot

    async def download(self, attachment: Attachment, target: Path) -> None:
        if attachment.file_size is not None and attachment.file_size > MAX_FILE_BYTES:
            raise MediaTooLarge()
        try:
            info = await self.bot.get_file(attachment.file_id)
        except TelegramBadRequest as exc:
            if "file is too big" in exc.message.lower():
                raise MediaTooLarge() from None
            raise
        if info.file_size is not None and info.file_size > MAX_FILE_BYTES:
            raise MediaTooLarge()
        if not info.file_path:
            raise MediaError("Telegram не вернул путь к файлу")
        await self.bot.download_file(info.file_path, destination=target, timeout=30)
        if target.stat().st_size > MAX_FILE_BYTES:
            target.unlink(missing_ok=True)
            raise MediaTooLarge()
