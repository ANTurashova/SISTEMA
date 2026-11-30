"""Паки премиум-смайлов у Telegram: состав пака, чьи это смайлы, превью картинок."""
from __future__ import annotations

import asyncio
import logging
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)


@dataclass
class Pack:
    name: str
    title: str
    emoji: list[tuple[str, str]]
    is_emoji: bool = True


class PackError(Exception):
    """Пака нет или Telegram его не отдал — текст для агента."""


class Packs(Protocol):
    async def pack(self, name: str) -> Pack: ...
    async def set_names(self, ids: list[str]) -> dict[str, str]: ...
    async def existing(self, ids: list[str]) -> set[str]: ...
    async def previews(self, name: str, ids: list[str]) -> dict[str, bytes]: ...


class TelegramPacks:
    """Паки — у Telegram (getStickerSet, getCustomEmojiStickers, превью смайлов)."""

    def __init__(self, bot) -> None:
        self.bot = bot
        self._sets: dict[str, str] = {}
        self._valid: set[str] = set()

    async def pack(self, name: str) -> Pack:
        from aiogram.exceptions import TelegramBadRequest
        try:
            s = await self.bot.get_sticker_set(name)
        except TelegramBadRequest:
            raise PackError(f"В Telegram нет пака «{name}».") from None
        return Pack(s.name, s.title, [(st.emoji or "⭐", st.custom_emoji_id) for st in s.stickers
                                      if st.custom_emoji_id],
                    is_emoji=s.sticker_type == "custom_emoji")

    async def _lookup(self, ids: list[str]) -> None:
        missing = [i for i in dict.fromkeys(ids) if i not in self._valid]
        for start in range(0, len(missing), 200):
            for st in await self.bot.get_custom_emoji_stickers(missing[start:start + 200]):
                if st.custom_emoji_id:
                    self._valid.add(st.custom_emoji_id)
                    if st.set_name:
                        self._sets[st.custom_emoji_id] = st.set_name

    async def set_names(self, ids: list[str]) -> dict[str, str]:
        await self._lookup(ids)
        return {i: self._sets[i] for i in ids if i in self._sets}

    async def existing(self, ids: list[str]) -> set[str]:
        """Какие из id — настоящие смайлы (Telegram не знает id — отклоняет всё сообщение)."""
        await self._lookup(ids)
        return {i for i in ids if i in self._valid}

    async def previews(self, name: str, ids: list[str]) -> dict[str, bytes]:
        """Картинки смайлов: превью Telegram (100×100 WEBP), иначе сам смайл (WEBP) или первый
        кадр видео-смайла. Анимации Lottie (.tgs) без превью пропускаются."""
        s = await self.bot.get_sticker_set(name)
        wanted, sem = set(ids), asyncio.Semaphore(8)

        async def one(st) -> tuple[str, bytes] | None:
            async with sem:
                try:
                    if st.thumbnail:
                        return st.custom_emoji_id, await self._download(st.thumbnail.file_id)
                    if st.is_video:
                        return st.custom_emoji_id, await asyncio.to_thread(
                            _video_frame, await self._download(st.file_id))
                    if not st.is_animated:
                        return st.custom_emoji_id, await self._download(st.file_id)
                except Exception as exc:
                    log.warning("emoji preview %s failed: %s", st.custom_emoji_id, exc)
                return None

        found = await asyncio.gather(*(one(st) for st in s.stickers if st.custom_emoji_id in wanted))
        return dict(item for item in found if item)

    async def _download(self, file_id: str) -> bytes:
        return (await self.bot.download(file_id, timeout=30)).getvalue()


def _video_frame(data: bytes) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp) / "in.webm", Path(tmp) / "out.png"
        src.write_bytes(data)
        subprocess.run(["ffmpeg", "-v", "error", "-c:v", "libvpx-vp9", "-i", str(src),
                        "-frames:v", "1", str(dst)], check=True, timeout=30)
        return dst.read_bytes()
