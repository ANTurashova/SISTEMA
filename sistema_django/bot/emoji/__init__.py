"""Премиум-смайлы Telegram в ответах агентов.

Смайл в тексте (и у пользователя, и у агента) — `![🎃](tg://emoji?id=…)`; бот превращает его в <tg-emoji>
(formatting.py). Работает, если у владельца бота есть Telegram Premium. Что запомнить, решает пользователь:
пак целиком или только выбранные смайлы; сам бот ничего не сохраняет. Поиска паков по слову в
Telegram нет — новые паки агент ищет в интернете.

- telegram — паки у Telegram;
- library — библиотека гиперчата: что сфера запомнила;
- describe — описания смайлов по картинкам (агент сам их не видит);
- render — тексты о смайлах для агента;
- tools — инструменты emoji_* и пометки о смайлах в сообщениях.
"""
from .library import load
from .render import library_text
from .telegram import Pack, PackError, Packs, TelegramPacks
from .tools import custom_emoji_ids, drop_unknown, remember_from, tools_for

__all__ = ["Pack", "PackError", "Packs", "TelegramPacks", "custom_emoji_ids", "drop_unknown", "library_text",
           "load", "remember_from", "tools_for"]
