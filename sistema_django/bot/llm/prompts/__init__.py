"""Промпты агентов: правила (rules), файлы памяти в запросе (context), сборка запроса (build)."""
from .build import build_first_reply_note, build_intro_prompt, build_prompt, build_system_prompt
from .context import agent_role
from .rules import OUTBOX_FOLDER

__all__ = ["OUTBOX_FOLDER", "agent_role", "build_first_reply_note", "build_intro_prompt", "build_prompt",
           "build_system_prompt"]
