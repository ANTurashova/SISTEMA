"""Вид ошибки модели по её тексту: таблицы «вид — признаки», первое совпадение сверху побеждает.

Тексты — официальные: Claude — code.claude.com/docs/en/errors, Codex — справка OpenAI и
github.com/openai/codex/issues/53020.
"""
from __future__ import annotations

import re

from .base import ErrorKind

PROVIDER_ERRORS = ("auth", "rate_limit", "plan")

Table = tuple[tuple[ErrorKind, re.Pattern], ...]


def _table(*rows: tuple[ErrorKind, str]) -> Table:
    return tuple((kind, re.compile(pattern, re.I)) for kind, pattern in rows)


CODEX = _table(
    ("auth", r"\b401\b|unauthorized|not logged in|login required|token.*expired"),
    ("rate_limit", r"\b429\b|usage limit|rate limit|too many requests"),
    ("plan", r"model is not supported when using codex with a chatgpt account|model_not_found"),
)

CLAUDE = _table(
    ("plan", r"disabled claude subscription access|oauth_org_not_allowed|does not have access to claude|"
             r"organization has been disabled|max or pro is required|subscription"),
    ("model_limit", r"hit your (opus|sonnet|fable) limit"),
    ("rate_limit", r"\b429\b|hit your ([\w-]+ )?limit|usage limit|rate.?limit|limit reached|"
                   r"overloaded|too many requests|limiting requests"),
    ("auth", r"\b401\b|not logged in|/login|authentication|oauth|invalid api key|"
             r"credentials|token.*(expired|revoked)|login expired"),
)


def classify(table: Table, message: str) -> ErrorKind:
    return next((kind for kind, pattern in table if pattern.search(message)), "crashed")


_RESET_RE = re.compile(r"\b(?:resets (?:at )?|try again (?:at|in) )([^·\n]+)", re.I)
_CLOCK_12H_RE = re.compile(r"\b(1[0-2]|0?[1-9]):([0-5]\d)\s*(am|pm)\b", re.I)


def reset_time(detail: str) -> str:
    """Когда восстановится лимит — из текста ошибки («resets 3:45pm», «try again at 4:12 PM»)."""
    match = _RESET_RE.search(detail)
    if not match:
        return ""
    when = match[1].split("(", 1)[0].strip().rstrip(".").rstrip()
    if not re.search(r"\d", when):
        return ""

    def to_24h(m: re.Match) -> str:
        hour = int(m[1]) % 12 + (12 if m[3].lower() == "pm" else 0)
        return f"{hour:02d}:{m[2]}"

    return _CLOCK_12H_RE.sub(to_24h, when)
