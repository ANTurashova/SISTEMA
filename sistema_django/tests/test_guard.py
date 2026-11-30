"""Allowlist и дедупликация до любой обработки."""
from __future__ import annotations

import pytest
from aiogram.types import Update, User

from bot.handlers import GuardMiddleware

from .conftest import OWNER_A, OWNER_B, STRANGER

pytestmark = pytest.mark.django_db(transaction=True)


def update(uid: int, chat_member=False) -> Update:
    base = {"update_id": uid}
    if chat_member:
        base["my_chat_member"] = {
            "chat": {"id": -100, "type": "supergroup", "title": "X"},
            "from": {"id": STRANGER, "is_bot": False, "first_name": "S"},
            "date": 0,
            "old_chat_member": {"status": "left", "user": {"id": 1, "is_bot": True, "first_name": "b"}},
            "new_chat_member": {"status": "member", "user": {"id": 1, "is_bot": True, "first_name": "b"}},
        }
    return Update.model_validate(base)


async def call(mw, upd, user_id, is_bot=False):
    seen = []

    async def handler(event, data):
        seen.append(event.update_id)

    data = {"event_from_user": User(id=user_id, is_bot=is_bot, first_name="x")} if user_id else {}
    await mw(handler, upd, data)
    return seen


async def test_owner_accounts_pass(settings_obj):
    mw = GuardMiddleware(settings_obj)
    assert await call(mw, update(1), OWNER_A) == [1]
    assert await call(mw, update(2), OWNER_B) == [2]


async def test_stranger_and_bots_ignored(settings_obj):
    mw = GuardMiddleware(settings_obj)
    assert await call(mw, update(3), STRANGER) == []
    assert await call(mw, update(4), OWNER_A, is_bot=True) == []
    assert await call(mw, update(5), None) == []
