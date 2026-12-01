from __future__ import annotations

import pytest

from sistema_django.config import parse_settings

OWNER_A, OWNER_B, STRANGER = 123456789, 987654321, 42


@pytest.fixture(autouse=True)
async def _close_db_connections():
    """Async-ORM держит соединение в служебном потоке — закрываем, чтобы тестовая БД удалялась."""
    yield
    from asgiref.sync import sync_to_async
    from django.db import connections
    await sync_to_async(connections.close_all)()


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """Отдельная sistema_data для каждого теста."""
    d = tmp_path / "sistema_data"
    d.mkdir()
    monkeypatch.setenv("SISTEMA_DATA_DIR", str(d))
    return d


@pytest.fixture
def settings_obj():
    return parse_settings({
        "owner": {"telegram_user_ids": [OWNER_A, OWNER_B], "timezone": "Europe/Moscow"},
        "codex": {"max_concurrency": 2, "timeout_sec": 30, "model": "gpt-6.1-terra",
                  "light": {"model": "gpt-6.1-terra", "reasoning_effort": "low", "max_chars": 300}},
    })


class FakeSender:
    """Вместо Telegram: запоминает отправленное."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, int | None, str]] = []
        self.markups: list = []
        self.deleted: list[int] = []
        self.files: list[tuple] = []
        self.albums: list[tuple[list[str], str]] = []
        self._next = 1000

    async def send(self, chat_id, thread_id, text, *, markdown=False, reply_markup=None):
        self._next += 1
        self.sent.append((chat_id, thread_id, text))
        self.markups.append(reply_markup)
        return self._next

    async def send_file(self, chat_id, thread_id, data, filename, *, caption=""):
        self._next += 1
        self.files.append((thread_id, filename, data))
        return self._next

    async def send_files(self, chat_id, thread_id, files, *, caption=""):
        self.albums.append(([name for _, name in files], caption))
        return [await self.send_file(chat_id, thread_id, data, name) for data, name in files]

    async def edit(self, chat_id, message_id, text):
        pass

    async def delete(self, chat_id, message_id):
        self.deleted.append(message_id)

    async def typing(self, chat_id, thread_id):
        pass

    def texts(self) -> list[str]:
        return [t for _, _, t in self.sent]


@pytest.fixture
def sender():
    return FakeSender()
