"""Файлы темы: одна копия одинаковых файлов, срок с последнего упоминания, лимит, список для агента."""
from __future__ import annotations

import os
import time

import pytest

from bot import filestore
from core.spheres import services

pytestmark = pytest.mark.django_db(transaction=True)
DAY = 86400


async def test_topic_files_kept_for_a_week(data_dir):
    await services.register_pending_chat(-100, "Учёба")
    await services.set_chat_kind(-100, services.Sphere.Kind.SPHERE)
    topic = await services.topic_created(-100, 10, "Рин")
    await services.ensure_agent(topic)
    root = filestore.folder(topic)
    now = time.time()
    filestore.configure(retention_days=7, max_mb=10)

    assert filestore.keep(topic, b"questions", "Вопросы.docx", direction="in", author="Рин",
                          at=now - 6 * DAY) == "agents/rin/.files/Вопросы.docx"
    filestore.keep(topic, b"old", "Старое.pdf", direction="in", at=now - 8 * DAY)
    filestore.keep(topic, b"answers", "Вопросы.docx", direction="out", at=now - 2 * DAY)
    filestore.keep(topic, b"questions", "Вопросы (копия).docx", direction="in", author="Рин", at=now - DAY)
    (root / "чужое.txt").write_text("x")
    os.utime(root / "чужое.txt", (now - 9 * DAY, now - 9 * DAY))

    filestore.cleanup(topic, now)
    assert sorted(p.name for p in root.iterdir() if not p.name.startswith(".")) == [
        "index.json", "Вопросы (2).docx", "Вопросы.docx"]
    assert filestore.listing(topic, "Europe/Moscow").splitlines()[0].endswith(
        "от Рин: agents/rin/.files/Вопросы.docx (1 КБ)")
    assert "от тебя: agents/rin/.files/Вопросы (2).docx (1 КБ), исходное имя «Вопросы.docx»" in \
        filestore.listing(topic, "Europe/Moscow")

    filestore.configure(retention_days=7, max_mb=1)
    filestore.keep(topic, b"x" * (1024 * 1024), "Скан.pdf", direction="in", at=now)
    assert {p.name for p in root.iterdir() if not p.name.startswith(".")} == {"index.json", "Скан.pdf"}

    filestore.configure(retention_days=7, max_mb=5120)
    await services.delete_topic(topic)
    assert not any(data_dir.rglob(".files"))
