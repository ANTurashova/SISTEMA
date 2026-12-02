"""Запуск бота: python manage.py runbot"""
from __future__ import annotations

import asyncio
import fcntl
import importlib.util
import json
import logging
import os
import shutil
from logging.handlers import RotatingFileHandler

from aiogram import Bot
from aiogram.types import BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats
from django.core.management.base import BaseCommand, CommandError

from bot import texts
from bot.emoji import TelegramPacks
from bot.handlers import build_dispatcher
from bot.mcp_server import McpServer
from bot.media import TelegramMedia
from bot.runner import Runner
from bot.sender import TelegramSender
from bot.speech import Transcriber
from bot.integrations.client import IntegrationsClient
from bot.llm import catalog, codex
from bot.llm.claude import ClaudeAdapter
from bot.llm.codex import CodexAdapter
from core.spheres import files, services
from sistema_django import paths
from sistema_django.config import ConfigError, load_settings


class JsonFormatter(logging.Formatter):
    """Логи в JSON. Тексты сообщений и ответов модели в лог не пишутся (раздел 10)."""

    def format(self, record: logging.LogRecord) -> str:
        data = {"ts": self.formatTime(record), "level": record.levelname,
                "logger": record.name, "msg": record.getMessage()}
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False)


def setup_logging() -> None:
    paths.logs_dir().mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(paths.logs_dir() / "bot.log", maxBytes=5_000_000, backupCount=5,
                                  encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler, console], force=True)
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


def _protect_memory() -> None:
    """Запретить другим процессам (в т.ч. командам модели) читать память и /proc бота: там токены."""
    try:
        import ctypes
        PR_SET_DUMPABLE = 4
        if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "prctl")
    except Exception as exc:
        logging.getLogger("sistema.bot").warning("PR_SET_DUMPABLE не установлен: %s", exc)


def _speech(settings) -> Transcriber | None:
    """Расшифровка голосовых: выключена в settings.yaml или нет faster-whisper — голосовые не принимаются."""
    if not settings.speech.enabled:
        return None
    if importlib.util.find_spec("faster_whisper") is None:
        logging.getLogger("sistema.bot").warning("faster-whisper не установлен: голосовые не расшифровываются")
        return None
    return Transcriber(settings.speech, paths.whisper_dir())


class Command(BaseCommand):
    help = "Запустить Telegram-бота SISTEMA"

    def handle(self, *args, **options) -> None:
        try:
            settings = load_settings()
        except ConfigError as exc:
            raise CommandError(str(exc)) from None
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if not token:
            raise CommandError(f"Нет TELEGRAM_BOT_TOKEN в {paths.env_file()}")
        paths.data_dir().mkdir(parents=True, exist_ok=True)
        with (paths.data_dir() / ".bot.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise CommandError("Для этой папки данных бот уже запущен.") from None
            setup_logging()
            _protect_memory()
            files.ensure_base_dirs()
            services.ensure_all_agents()
            codex.clear_generated_images()
            shutil.rmtree(paths.tmp_dir(), ignore_errors=True)
            paths.tmp_dir().mkdir(parents=True, exist_ok=True)
            asyncio.run(self._main(settings, token))

    async def _main(self, settings, token: str) -> None:
        log = logging.getLogger("sistema.bot")
        bot = Bot(token)
        catalog.configure(settings.models.entries)
        adapter = CodexAdapter(settings.codex.resolved_binary())
        extra = {}
        claude_bin = shutil.which("claude")
        if claude_bin:
            extra["claude"] = ClaudeAdapter(claude_bin)
        tool_server = McpServer()
        await tool_server.start()
        integrations = IntegrationsClient.from_env(settings.integrations.url)
        runner = Runner(TelegramSender(bot), adapter, settings, media=TelegramMedia(bot),
                        extra_adapters=extra, tool_server=tool_server, integrations=integrations,
                        packs=TelegramPacks(bot))
        speech = _speech(settings)
        dp = build_dispatcher(settings, runner, speech)
        interrupted = await runner.recover_interrupted()
        runner.spawn(runner.sweep_files_forever())
        if speech is not None:
            runner.spawn(speech.preload())
        await bot.set_my_commands(
            [BotCommand(command=c, description=d) for c, d in texts.COMMANDS],
            scope=BotCommandScopeAllGroupChats())
        await bot.set_my_commands(
            [BotCommand(command=c, description=d) for c, d in texts.COMMANDS_PRIVATE],
            scope=BotCommandScopeAllPrivateChats())
        me = await bot.get_me()
        log.info("bot started as @%s, interrupted runs: %s, calendar: %s", me.username, interrupted,
                 "on" if integrations else "off")
        try:
            await dp.start_polling(bot, allowed_updates=["message", "callback_query", "my_chat_member"])
        finally:
            await tool_server.stop()
            await bot.session.close()
