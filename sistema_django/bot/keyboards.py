"""Inline-кнопки. callback_data: <действие>:<значение>:<id> (до 64 байт)."""
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from . import texts


def _kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows])


def chat_kind(chat_id: int) -> InlineKeyboardMarkup:
    return _kb([
        [(texts.BTN_SPHERE, f"chat:sphere:{chat_id}")],
        [(texts.BTN_MANAGER, f"chat:manager:{chat_id}")],
        [(texts.BTN_NO, f"chat:ignored:{chat_id}")],
    ])


def model_choice(topic_id: int, choices, *, retry: bool = False,
                 warn: set[str] | None = None) -> InlineKeyboardMarkup:
    """Кнопки моделей: GPT — одной строкой, под ней Claude, внизу «по умолчанию».

    retry — кнопки под сообщением об ошибке: после выбора бот повторит вопрос на новой модели.
    warn — поставщики с проблемой (лимит, вход): их кнопки помечены ⚠️.
    """
    tail = ":r" if retry else ""
    warn = warn or set()
    rows: list[list[tuple[str, str]]] = []
    for provider in ("codex", "claude"):
        row = [(("⚠️ " if provider in warn or f"{provider}:{c.model}" in warn else "") + c.label,
                f"mdl:{c.key}:{topic_id}{tail}") for c in choices if c.provider == provider]
        if row:
            rows.append(row)
    if not retry:
        rows.append([(texts.BTN_MODEL_DEFAULT, f"mdl:-:{topic_id}")])
    return _kb(rows)


def effort_choice(topic_id: int, model_key: str, *, retry: bool = False) -> InlineKeyboardMarkup:
    tail = ":r" if retry else ""
    return _kb([[(texts.EFFORT_LABELS[e], f"eff:{model_key}:{e}:{topic_id}{tail}")
                 for e in ("high", "medium", "low")]])


def delete_confirm(topic_id: int) -> InlineKeyboardMarkup:
    return _kb([[(texts.BTN_DELETE, f"del:yes:{topic_id}"), (texts.BTN_CANCEL, f"del:no:{topic_id}")]])


def action_confirm(action_id: int, verb: str) -> InlineKeyboardMarkup:
    """Подтверждение изменения во внешнем сервисе (календарь): act:yes|no:<id>."""
    return _kb([[(f"✅ {verb}", f"act:yes:{action_id}"), (texts.BTN_ACTION_NO, f"act:no:{action_id}")]])
