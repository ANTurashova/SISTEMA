"""Регистрация гиперчатов и тем, папки агентов, перенос старой памяти."""
from __future__ import annotations

import pytest

from core.runs.models import TaskRun, UsageRecord
from core.spheres import services
from core.spheres.models import Sphere, Topic
from sistema_django import paths

pytestmark = pytest.mark.django_db(transaction=True)


async def make_sphere(chat_id=-100, title="ALPHA") -> Sphere:
    await services.register_pending_chat(chat_id, title)
    return (await services.set_chat_kind(chat_id, Sphere.Kind.SPHERE)).sphere


async def test_new_sphere_creates_folder_and_general(data_dir):
    sphere = await make_sphere()
    assert sphere.slug == "alpha"
    folder = paths.spheres_dir() / "alpha"
    assert (folder / "sphere.md").read_text().startswith("# ALPHA")
    assert (folder / "status.md").exists()
    general = await services.find_topic(-100, None)
    assert general.is_general and general.slug == "general"
    assert "Главный агент сферы «ALPHA»" in (folder / "agents/general/agent.md").read_text()


async def test_new_topic_is_agent_with_own_folder(data_dir):
    await make_sphere()
    topic = await services.topic_created(-100, 10, "Кавер BETA")
    assert await services.ensure_agent(topic)
    assert not await services.ensure_agent(topic)
    assert (paths.spheres_dir() / "alpha/agents/kaver-beta/agent.md").read_text().startswith("# Кавер BETA")
    twin = await services.topic_created(-100, 11, "Кавер BETA")
    await services.ensure_agent(twin)
    assert twin.slug == "kaver-beta-2"
    named_general = await services.topic_created(-100, 12, "General")
    await services.ensure_agent(named_general)
    assert named_general.slug == "general-2"

    await services.register_pending_chat(-1, "Менеджер")
    await services.set_chat_kind(-1, Sphere.Kind.MANAGER)
    calendar = await services.topic_created(-1, 5, "Календарь")
    assert await services.ensure_agent(calendar)
    assert (paths.manager_dir() / "agents/kalendar/agent.md").exists()


async def test_delete_topic_archives_agent_folder(data_dir):
    sphere = await make_sphere()
    folder = paths.spheres_dir() / "alpha"
    topic = await services.topic_created(-100, 10, "Дизайнер")
    await services.ensure_agent(topic)
    (topic.agent_dir() / "palette.csv").write_text("red\n")
    run = await TaskRun.objects.acreate(topic=topic)
    await UsageRecord.objects.acreate(run=run, topic=topic, sphere=sphere, agent_kind="agent",
                                      model="gpt-6.1-terra", input_tokens=500, source="reported")
    archived = await services.delete_topic(topic)
    assert archived.parent == folder / "agents/_archive" and (archived / "palette.csv").exists()
    assert not (folder / "agents/dizayner").exists()
    assert not await Topic.objects.filter(sphere=sphere, thread_id=10).aexists()
    usage = await UsageRecord.objects.aget()
    assert usage.run_id is None and usage.topic_id is None and usage.sphere_id == sphere.pk
