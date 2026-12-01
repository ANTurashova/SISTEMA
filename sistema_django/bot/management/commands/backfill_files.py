"""Разово подтянуть в файлы тем вложения, присланные до появления хранилища: python manage.py backfill_files

  --days N             за сколько дней (по умолчанию — срок хранения);
  --since ГГГГ-ММ-ДД   с начала этого дня (часовой пояс владельца) вместо --days;
  --topic ID           только эти темы; --exclude-topic ID — кроме этих (оба можно повторять).

Ссылки Telegram на присланные файлы есть в запусках (TaskRun.input_media) — файлы скачиваются
заново и сохраняются с датой сообщения, как если бы хранилище уже работало. Файлы, которые
отправляли агенты, не восстановить: они нигде не сохранялись. Можно запускать при работающем боте.
"""
from __future__ import annotations

import asyncio
import os
import re
import tempfile
from datetime import date, datetime, time, timedelta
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
        parser.add_argument("--since", type=date.fromisoformat, default=None)
        parser.add_argument("--topic", type=int, action="append", default=[])
        parser.add_argument("--exclude-topic", type=int, action="append", default=[])

    def handle(self, *args, days=None, since=None, topic=(), exclude_topic=(), **options) -> None:
        try:
            settings = load_settings()
        except ConfigError as exc:
            raise CommandError(str(exc)) from None
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if not token:
            raise CommandError("Нет TELEGRAM_BOT_TOKEN")
        filestore.configure(settings.files.retention_days, settings.files.max_mb)
        tz = ZoneInfo(settings.owner.timezone)
        start = (datetime.combine(since, time.min, tzinfo=tz) if since
                 else timezone.now() - timedelta(days=days or settings.files.retention_days))
        asyncio.run(self._run(token, start, tz, list(topic), list(exclude_topic)))

    async def _run(self, token: str, since: datetime, tz: ZoneInfo, only: list[int], skip: list[int]) -> None:
        bot = Bot(token)
        media = TelegramMedia(bot)
        runs = TaskRun.objects.select_related("topic__sphere").filter(
            created_at__gte=since, kind=TaskRun.Kind.ANSWER).exclude(input_media=[]).exclude(topic__slug="")
        if only:
            runs = runs.filter(topic_id__in=only)
        if skip:
            runs = runs.exclude(topic_id__in=skip)
        runs = [r async for r in runs.order_by("created_at")]
        saved: dict[int, int] = {}
        failed = 0
        # Сообщения из отменённых запусков в историю не попали — имя файла берём из другого
        # сообщения с тем же файлом (один файл часто присылают несколько раз).
        items, names = [], {}
        for run in runs:
            for ref in run.input_media:
                message = await SessionMessage.objects.filter(
                    session__topic=run.topic, role=SessionMessage.Role.USER,
                    telegram_message_id=ref.get("message_id")).afirst()
                found = FILE_NAME.search(message.text) if message and ref.get("kind") != "photo" else None
                if found:
                    names.setdefault(ref.get("file_id", ""), found.group(1))
                items.append((run, ref, message))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cache: dict[str, Path] = {}
                for run, ref, message in items:
                    topic = run.topic
                    moment = message.created_at if message else run.created_at
                    file_id = ref.get("file_id", "")
                    title = (f"фото {moment.astimezone(tz):%Y-%m-%d %H-%M-%S}.jpg" if ref.get("kind") == "photo"
                             else names.get(file_id) or f"файл-{ref.get('message_id')}")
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
