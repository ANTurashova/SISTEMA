"""Запуски: ответ, вход в ChatGPT, /stop, очередь, память, запись файлов моделью."""
from __future__ import annotations

import asyncio

import pytest

from bot import texts
from bot.runner import Runner
from bot.sender import TopicGone
from bot.llm.base import ModelError
from .fakes import FakeAdapter
from core.runs.models import SessionMessage, TaskRun, UsageRecord
from core.spheres import services
from core.spheres.models import Sphere, Topic
from sistema_django.config import parse_settings

pytestmark = pytest.mark.django_db(transaction=True)


async def sphere_topic(chat_id=-100, title="ALPHA") -> Topic:
    await services.register_pending_chat(chat_id, title)
    await services.set_chat_kind(chat_id, Sphere.Kind.SPHERE)
    return await services.find_topic(chat_id, None)


async def test_answer_is_sent_and_usage_saved(data_dir, settings_obj, sender):
    topic = await sphere_topic()
    adapter = FakeAdapter(["Привет!"])
    run = await Runner(sender, adapter, settings_obj).run(topic, "привет", [5])
    assert sender.texts() == ["Привет!"]
    run = await TaskRun.objects.aget(pk=run.pk)
    assert run.status == TaskRun.Status.COMPLETED and run.input_message_ids == [5]
    assert run.model == "gpt-6.1-terra" and len(run.sent_message_ids) == 1
    usage = await UsageRecord.objects.aget(run=run)
    assert usage.source == "reported" and usage.input_tokens == 100
    req = adapter.requests[0]
    assert "не называй его по имени" in req.system_prompt
    assert req.workdir == data_dir / "memory/spheres/alpha/agents/general"
    assert not (data_dir / "tmp" / str(run.pk)).exists()


async def test_stop_cancels_current_and_queued(data_dir, settings_obj, sender):
    topic = await sphere_topic()
    runner = Runner(sender, FakeAdapter(["долгий ответ"], delay=5), settings_obj)
    first = asyncio.create_task(runner.run(topic, "1", [1]))
    await asyncio.sleep(0.2)
    second = asyncio.create_task(runner.run(topic, "2", [2]))
    third = asyncio.create_task(runner.run(topic, "3", [3]))
    await asyncio.sleep(0.2)
    assert runner.is_busy(topic.id) and runner.queue_len(topic.id) == 2
    assert await runner.stop(topic.id)
    _, r2, r3 = await asyncio.wait_for(asyncio.gather(first, second, third), 5)
    assert r2.pk == r3.pk and r2.input_message_ids == [2, 3]
    statuses = {r.status async for r in TaskRun.objects.all()}
    assert statuses == {TaskRun.Status.CANCELLED}
    assert sender.texts() == []


async def test_history_survives_new_runner_and_reset_keeps_markdown(data_dir, settings_obj, sender):
    topic = await sphere_topic()
    answer = ('Запомнила.\n```sistema-memory\n'
              '[{"file":"sphere.md","section":"Решения","key":"costume","text":"Чёрный костюм"}]\n```')
    run = await Runner(sender, FakeAdapter([answer]), settings_obj).run(topic, "Утверждаю наряд.", [1])
    assert run.memory_changes[0]["key"] == "costume"
    assert sender.texts()[-1] == "Запомнила. 📝"
    other = await sphere_topic(-200, "Другая сфера")
    model = FakeAdapter(["Поняла."])
    runner = Runner(sender, model, settings_obj)
    await runner.run(other, "Тест", [1])
    assert "Чёрный костюм" not in model.requests[-1].prompt
    await runner.run(topic, "Что я сказала?", [2])
    assert "Утверждаю наряд." in model.requests[-1].prompt
    assert "Чёрный костюм" in model.requests[-1].prompt
    await runner.reset(topic.pk)
    await runner.run(topic, "Что записано?", [3])
    assert "Утверждаю наряд." not in model.requests[-1].prompt
    assert "Чёрный костюм" in model.requests[-1].prompt
    assert not await SessionMessage.objects.filter(session__topic=topic, session__is_active=False).aexists()


async def test_long_conversation_is_compacted_into_summary(data_dir, sender):
    settings = parse_settings({
        "owner": {"telegram_user_ids": [1], "timezone": "Europe/Moscow"},
        "codex": {"model": "gpt-6.1-terra", "light": {"model": "gpt-6.1-terra", "reasoning_effort": "low"}},
        "compact": {"trigger_tokens": 1000},
    })
    topic = await sphere_topic()
    answer = "Ответ про костюмы." * 29
    adapter = FakeAdapter([answer] * 7 + ["Контекст: обсуждали костюмы.", "Помню."])
    runner = Runner(sender, adapter, settings)
    for n in range(1, 8):
        await runner.run(topic, f"вопрос {n}", [n])
    assert sender.texts()[-1] == texts.COMPACT_DONE.format(count=8)
    compact = await TaskRun.objects.aget(kind=TaskRun.Kind.COMPACT)
    assert compact.status == TaskRun.Status.COMPLETED
    assert '"текст": "вопрос 1"' in adapter.requests[-1].prompt
    history = [m.text async for m in SessionMessage.objects.filter(session__topic=topic)]
    assert history == ["вопрос 5", answer, "вопрос 6", answer, "вопрос 7", answer]
    await runner.run(topic, "что обсуждали?", [8])
    assert "Сводка предыдущего разговора:\nКонтекст: обсуждали костюмы." in adapter.requests[-1].prompt


async def test_manual_compact_ignores_threshold_and_memory(data_dir, settings_obj, sender):
    topic = await sphere_topic()
    summary = ('Контекст: обсуждали костюмы.\n```sistema-memory\n'
               '[{"file":"agents/general/agent.md","section":"Факты","key":"k","text":"Из сжатия"}]\n```')
    adapter = FakeAdapter(["Ответ 1.", "Ответ 2.", "Ответ 3.", summary, "Помню."])
    runner = Runner(sender, adapter, settings_obj)
    for n in range(1, 4):
        await runner.run(topic, f"вопрос {n}", [n])
    agent_md = (topic.agent_dir() / "agent.md").read_text()

    assert await runner.compact(topic) == 2
    assert sender.texts()[-1] == texts.COMPACT_DONE.format(count=2)
    history = [m.text async for m in SessionMessage.objects.filter(session__topic=topic)]
    assert history == ["вопрос 2", "Ответ 2.", "вопрос 3", "Ответ 3."]
    assert (topic.agent_dir() / "agent.md").read_text() == agent_md and not runner.running
    assert await runner.compact(topic) == 0
    await runner.run(topic, "что обсуждали?", [4])
    assert "Сводка предыдущего разговора:\nКонтекст: обсуждали костюмы." in adapter.requests[-1].prompt


async def test_topic_deleted_in_telegram_is_archived(data_dir, settings_obj, sender, monkeypatch):
    """Тему удалили в самом Telegram: бот узнаёт об этом при первой отправке и убирает её, как /delete."""
    general = await sphere_topic()
    topic = await services.topic_created(-100, 10, "Дизайнер")
    await services.ensure_agent(topic)
    (topic.agent_dir() / "palette.csv").write_text("red\n")

    async def gone_in_10(original):
        async def call(chat_id, thread_id, *args, **kwargs):
            if thread_id == 10:
                raise TopicGone("Bad Request: message thread not found")
            return await original(chat_id, thread_id, *args, **kwargs)
        return call

    monkeypatch.setattr(sender, "send", await gone_in_10(sender.send))
    monkeypatch.setattr(sender, "typing", await gone_in_10(sender.typing))
    runner = Runner(sender, FakeAdapter(["Ответ в удалённую тему"]), settings_obj)
    await runner.run(topic, "привет", [1])
    await asyncio.wait_for(asyncio.gather(*runner._background), 5)

    assert not await Topic.objects.filter(pk=topic.pk).aexists()
    archive = general.sphere.folder() / "agents/_archive"
    assert [(p / "palette.csv").exists() for p in archive.iterdir()] == [True]
    assert sender.texts() == [texts.TOPIC_GONE.format(
        title="Дизайнер", archived=texts.DELETE_ARCHIVED.format(path=f"spheres/alpha/agents/_archive/"
                                                                       f"{next(archive.iterdir()).name}"))]


async def test_agent_works_in_own_folder_and_reads_neighbours(data_dir, settings_obj, sender):
    general = await sphere_topic()
    folder = general.sphere.folder()
    gamma = await services.topic_created(-100, 20, "GAMMA")
    await services.ensure_agent(gamma)
    (gamma.agent_dir() / "agent.md").write_text("# GAMMA\n\n## Роль\n- **role**: Клип GAMMA. _(2026-11-20)_\n")
    beta = await services.topic_created(-100, 10, "BETA")
    await services.ensure_agent(beta)

    answer = ('Записала.\n```sistema-memory\n['
              '{"file":"agents/beta/plan.md","section":"Задачи","key":"cover","text":"Снять кавер"},'
              '{"file":"agents/gamma/agent.md","section":"Задачи","key":"x","text":"Чужое"}]\n```')
    adapter = FakeAdapter([answer])
    run = await Runner(sender, adapter, settings_obj).run(beta, "Как там GAMMA?", [1])
    req = adapter.requests[0]
    assert req.workdir == folder / "agents/beta" and req.read_dirs == [folder]
    assert "- agents/gamma/ — «GAMMA»: Клип GAMMA" in req.prompt
    assert "agents/beta/ —" not in req.prompt
    assert "agents/beta/agent.md:\n# BETA" in req.prompt
    assert (folder / "agents/beta/plan.md").exists()
    assert "Чужое" not in (folder / "agents/gamma/agent.md").read_text()
    assert [r["reason"] for r in run.memory_changes if "rejected" in r] == [
        "папка агента gamma: менять её может только он сам"]


async def test_model_writes_files_and_owner_sees_what_changed(
    data_dir, settings_obj, sender, tmp_path, monkeypatch,
):
    topic = await sphere_topic()
    shared = tmp_path / "sandbox"
    shared.mkdir()
    monkeypatch.setenv("SISTEMA_SHARED_DIRS", str(shared))

    class WritingAdapter(FakeAdapter):
        async def invoke(self, req, run_key):
            (req.workdir / "notes.md").write_text("Заметки\n")
            (shared / "app.py").write_text("print(1)\n")
            result = await super().invoke(req, run_key)
            result.changed_files = [str(shared / "app.py")]
            result.images = [("exec-1f2a.png", b"PNG")]
            return result

    adapter = WritingAdapter(["Сделала."])
    run = await Runner(sender, adapter, settings_obj).run(topic, "Обнови сводку и app.py", [1])
    req = adapter.requests[0]
    tools = data_dir / "memory/spheres/alpha/.tools"
    assert req.write and req.network and req.extra_dirs == [shared.resolve(), tools]
    assert req.env["PYTHONUSERBASE"] == str(tools / "python") and req.env["PIP_USER"] == "1"
    assert req.env["PATH"].startswith(f"{tools / 'bin'}:") and str(tools) in req.system_prompt
    assert str(shared.resolve()) in req.system_prompt and "интернет" in req.system_prompt
    reply = sender.texts()[-1]
    assert reply == f"Сделала.\n\nИзменены файлы: {shared / 'app.py'} 📝"
    assert {"file": "spheres/alpha/agents/general/notes.md", "action": "direct"} in run.memory_changes
    assert [f[1:] for f in sender.files] == [("картинка.png", b"PNG")]


def _models_env(data_dir, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(data_dir / "claude"))
    (data_dir / "claude").mkdir()
    (data_dir / "claude/.credentials.json").write_text("{}")


def _buttons(sender):
    return [b.callback_data.split(":")[1] for row in sender.markups[-1].inline_keyboard for b in row]


async def test_claude_limit_offers_gpt_then_everything_down(data_dir, settings_obj, sender, monkeypatch):
    """Лимит общий на всех моделях поставщика: Claude кончился — только GPT; кончился и GPT — честно."""
    _models_env(data_dir, monkeypatch)
    settings_obj.models.default = "claude-sonnet"
    claude = FakeAdapter([ModelError("rate_limit", "limit")])
    codex = FakeAdapter([ModelError("rate_limit", "usage limit")])
    runner = Runner(sender, codex, settings_obj, extra_adapters={"claude": claude})
    topic = await sphere_topic()
    await runner.run(topic, "Какая погода?", [1])
    assert sender.texts()[-1].startswith(texts.ERRORS["rate_limit_claude"])
    assert _buttons(sender) == ["gpt-sol", "gpt-terra"]

    topic.model_key, topic.reasoning_effort = "gpt-sol", "medium"
    await runner.run_items(topic, runner.take_failed(topic.id))
    assert "Какая погода?" in codex.requests[-1].prompt
    assert texts.MODEL_ALL_DOWN in sender.texts()[-1]
    assert _buttons(sender) == ["claude-opus", "claude-sonnet"]
