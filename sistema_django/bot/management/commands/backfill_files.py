"""Разово подтянуть в файлы тем вложения, присланные до появления хранилища: python manage.py backfill_files

Ссылки Telegram на присланные файлы есть в запусках (TaskRun.input_media) — файлы скачиваются
заново и сохраняются с датой сообщения, как если бы хранилище уже работало. Файлы, которые
отправляли агенты, не восстановить: они нигде не сохранялись. Можно запускать при работающем боте.
"""
from __future__ import annotations

import asyncio
import os
import re
import tempfile
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from aiogram import Bot
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from bot import filestore
from bot.media import Attachment, TelegramMedia
from core.runs.models import SessionMessage, TaskRun
from sistema_django.config import ConfigError, load_settings

FILE_NAME = re.compile(r"\[Файл «([^»]+)»")


class Command(BaseCommand):
    help = "Подтянуть в файлы тем вложения, присланные за последние дни (по умолчанию — срок хранения)"

    def add_arguments(self, parser) -> None:
        parser.add_argument("--days", type=int, default=None)

    def handle(self, *args, days=None, **options) -> None:
        try:
            settings = load_settings()
        except ConfigError as exc:
            raise CommandError(str(exc)) from None
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if not token:
            raise CommandError("Нет TELEGRAM_BOT_TOKEN")
        filestore.configure(settings.files.retention_days, settings.files.max_mb)
        days = days or settings.files.retention_days
        asyncio.run(self._run(token, days, ZoneInfo(settings.owner.timezone)))

    async def _run(self, token: str, days: int, tz: ZoneInfo) -> None:
        bot = Bot(token)
        media = TelegramMedia(bot)
        since = timezone.now() - timedelta(days=days)
        runs = [r async for r in TaskRun.objects.select_related("topic__sphere")
                .filter(created_at__gte=since, kind=TaskRun.Kind.ANSWER).exclude(input_media=[])
                .exclude(topic__slug="").order_by("created_at")]
        saved: dict[int, int] = {}
        failed = 0
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cache: dict[str, Path] = {}
                for run in runs:
                    topic = run.topic
                    for ref in run.input_media:
                        message = await SessionMessage.objects.filter(
                            session__topic=topic, role=SessionMessage.Role.USER,
                            telegram_message_id=ref.get("message_id")).afirst()
                        moment = message.created_at if message else run.created_at
                        is_photo = ref.get("kind") == "photo"
                        found = FILE_NAME.search(message.text) if message and not is_photo else None
                        title = (f"фото {moment.astimezone(tz):%Y-%m-%d %H-%M-%S}.jpg" if is_photo
                                 else found.group(1) if found else f"файл-{ref.get('message_id')}")
                        file_id = ref.get("file_id", "")
                        path = cache.get(file_id)
                        if path is None:
                            path = Path(tmp) / str(len(cache))
                            try:
                                await media.download(Attachment(file_id), path)
                            except Exception as exc:
                                self.stderr.write(f"тема {topic.pk}: не скачался файл ({type(exc).__name__})")
                                failed += 1
                                continue
                            cache[file_id] = path
                        await asyncio.to_thread(filestore.keep, topic, path, title, direction=filestore.IN,
                                                author=message.author if message else "",
                                                at=moment.timestamp())
                        saved[topic.pk] = saved.get(topic.pk, 0) + 1
                for run in {r.topic.pk: r for r in runs}.values():
                    await asyncio.to_thread(filestore.cleanup, run.topic)
        finally:
            await bot.session.close()
        for topic_id, count in saved.items():
            self.stdout.write(f"тема {topic_id}: вложений обработано {count}")
        self.stdout.write(f"готово; не скачалось: {failed}")
