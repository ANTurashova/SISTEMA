"""Связь агентов: вопрос соседу (ask), поручение (send) и права доступа."""
from __future__ import annotations

import asyncio
import shutil

import aiohttp
import pytest

from bot import access
from bot.mcp_server import McpServer, ToolError
from bot.media import Attachment
from bot import agent_tools, texts
from bot.runner import Incoming, Runner
from bot.llm.base import MCP_TOOL_TIMEOUT_SEC
from .fakes import FakeAdapter
from core.runs.models import SessionMessage, TaskRun
from core.spheres import services
from core.spheres.models import Sphere

pytestmark = pytest.mark.django_db(transaction=True)


async def agent(chat_id: int, thread_id: int, title: str):
    topic = await services.topic_created(chat_id, thread_id, title)
    await services.ensure_agent(topic)
    return topic


async def hyperchat(chat_id: int, title: str, kind=Sphere.Kind.SPHERE) -> None:
    await services.register_pending_chat(chat_id, title)
    await services.set_chat_kind(chat_id, kind)


async def call_tool(req, name: str, args: dict) -> tuple[int, dict]:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
    async with aiohttp.ClientSession() as http:
        async with http.post(req.mcp_url, json=body,
                             headers={"Authorization": f"Bearer {req.mcp_token}"}) as resp:
            return resp.status, (await resp.json() if resp.status == 200 else {})


async def test_agent_asks_neighbour_through_mcp(data_dir, settings_obj, sender):
    await hyperchat(-100, "ALPHA")
    await hyperchat(-200, "Здоровье")
    beta, gamma = await agent(-100, 10, "BETA"), await agent(-100, 20, "GAMMA")
    await agent(-200, 5, "Аптечка")
    server = McpServer()
    await server.start()
    seen = {}

    class ToolCallingAdapter(FakeAdapter):
        async def invoke(self, req, run_key):
            self.requests.append(req)
            if not req.mcp_url:
                return await FakeAdapter(["У GAMMA съёмка в пятницу."]).invoke(req, run_key)
            _, ok = await call_tool(req, "ask", {"agent": "gamma", "question": "Когда съёмка?"})
            _, other = await call_tool(req, "ask", {"agent": "zdorove/aptechka", "question": "?"})
            seen["req"], seen["other"] = req, other["result"]
            seen["files"] = [(await call_tool(req, "send_file", {"path": p}))[1]["result"]["isError"]
                             for p in ("agent.md", "agents/gamma/agent.md", str(data_dir / "settings.yaml"),
                                       "../../../zdorove/agents/aptechka/agent.md")]
            await call_tool(req, "send_file", {"path": "photo.jpg"})
            inbox = req.read_dirs[-1]
            photo = inbox / "1.jpg"
            kept_photo = next((req.workdir / ".files").glob("фото *.jpg"))
            assert f"файл agents/beta/.files/{kept_photo.name}]" in req.prompt and photo.read_bytes() == b"LILY"
            shutil.copy(photo, req.workdir / "alpha.jpg")
            doc = inbox / "2" / "Отчёт.docx"
            assert "[Файл «Отчёт.docx» (1 КБ), путь agents/beta/.files/Отчёт.docx]" in req.prompt
            assert doc.read_bytes() == b"DOCX-IN"
            outbox = req.extra_dirs[-1]
            assert req.prompt.endswith(f"Временная папка для файлов этого ответа: {outbox}")
            assert str(outbox) not in req.system_prompt and "Сейчас:" not in req.system_prompt
            (outbox / "report.docx").write_bytes(b"DOCX")
            result_doc = (await call_tool(req, "send_file", {"path": str(outbox / "report.docx")}))[1]
            seen["doc"], seen["dirs"] = result_doc["result"]["isError"], (inbox, outbox)
            answer = ok["result"]["content"][0]["text"]
            result = await FakeAdapter([f"Спросила GAMMA: {answer}"]).invoke(req, run_key)
            result.images = [("exec-1.png", b"PNG")]
            result.changed_files = [str(outbox / "report.docx")]
            return result

    class Media:
        async def download(self, attachment, target):
            target.write_bytes(b"LILY" if attachment.is_image else b"DOCX-IN")

    (beta.agent_dir() / "photo.jpg").write_bytes(b"JPG")
    settings_obj.codex.timeout_sec = 900
    adapter = ToolCallingAdapter()
    runner = Runner(sender, adapter, settings_obj, tool_server=server, media=Media())
    run = await runner.run_items(beta, [
        Incoming("Узнай у GAMMA про съёмку и сохрани фото", [1], Attachment("f1")),
        Incoming("", [2], Attachment("f2", 7, ".docx", "Отчёт.docx"))])

    assert sender.texts() == ["Спросила GAMMA: У GAMMA съёмка в пятницу. 📝"]
    assert [c["file"] for c in run.memory_changes] == ["spheres/alpha/agents/beta/alpha.jpg"]
    assert seen["files"] == [False, False, True, True] and seen["doc"] is False
    assert [f[1:] for f in sender.files] == [("agent.md", (beta.agent_dir() / "agent.md").read_bytes()),
                                             ("agent.md", (gamma.agent_dir() / "agent.md").read_bytes()),
                                             ("photo.jpg", b"JPG"), ("report.docx", b"DOCX")]
    assert not any(d.exists() for d in seen["dirs"]) and not (beta.agent_dir() / "report.docx").exists()
    assert (beta.agent_dir() / "alpha.jpg").read_bytes() == b"LILY"
    kept = beta.agent_dir() / ".files"
    assert (kept / "Отчёт.docx").read_bytes() == b"DOCX-IN" and (kept / "report.docx").read_bytes() == b"DOCX"
    assert (kept / "agent (2).md").read_bytes() == (gamma.agent_dir() / "agent.md").read_bytes()
    reply = await SessionMessage.objects.filter(session__topic=beta, role="assistant").alast()
    assert reply.text.endswith("[Отправлено файлами: agents/beta/.files/agent.md, agents/beta/.files/agent (2).md, "
                               "agents/beta/.files/photo.jpg, agents/beta/.files/report.docx]")
    question = await SessionMessage.objects.filter(session__topic=beta, role="user").afirst()
    assert question.text.startswith(f"[Фото, agents/beta/.files/{next(kept.glob('фото *.jpg')).name}]")
    assert seen["req"].mcp_tools == ["send_file", "agents", "ask", "send"] and seen["req"].image_generation
    assert "ask(agent, question)" in seen["req"].system_prompt
    asked = await TaskRun.objects.aget(kind=TaskRun.Kind.ASK)
    assert asked.topic_id == gamma.pk and asked.parent_run_id == run.pk and asked.status == "completed"
    gamma_req = next(r for r in adapter.requests if not r.mcp_url)
    assert not gamma_req.image_generation and gamma_req.workdir == gamma.agent_dir() and '"от агента": "ALPHA / BETA"' in gamma_req.prompt
    assert seen["req"].timeout_sec == 900 and gamma_req.timeout_sec == MCP_TOOL_TIMEOUT_SEC - 60
    assert "не больше 15 минут" in seen["req"].system_prompt and "сразу присылай через send_file" in seen["req"].system_prompt
    assert "не больше 14 минут" in gamma_req.system_prompt and "send_file" not in gamma_req.system_prompt
    assert not await SessionMessage.objects.filter(session__topic=gamma).aexists()
    assert seen["other"]["isError"] and "других сфер" in seen["other"]["content"][0]["text"]
    status, _ = await call_tool(seen["req"], "agents", {})
    assert status == 401
    await server.stop()


async def test_send_file_sends_several_files_in_one_message(data_dir, settings_obj, sender):
    await hyperchat(-100, "ALPHA")
    beta = await agent(-100, 10, "BETA")
    for name in ("part1.docx", "part2.docx", "part3.pdf"):
        (beta.agent_dir() / name).write_bytes(name.encode())
    runner = Runner(sender, FakeAdapter([]), settings_obj)
    run = await TaskRun.objects.acreate(topic=beta)
    send_file = next(t for t in agent_tools.link_tools(runner, beta, run, 0) if t.name == "send_file")

    await send_file.call({"paths": ["part1.docx", "part2.docx", "part1.docx"], "path": "part3.pdf",
                          "caption": " Билеты 1–30 "})
    assert sender.albums == [(["part3.pdf", "part1.docx", "part2.docx"], "Билеты 1–30")]
    assert [f[1:] for f in sender.files] == [("part3.pdf", b"part3.pdf"), ("part1.docx", b"part1.docx"),
                                             ("part2.docx", b"part2.docx")]
    with pytest.raises(ToolError, match="Не больше 10"):
        await send_file.call({"paths": ["part1.docx"] * 11})


async def test_manager_sends_task_to_sphere_agent(data_dir, settings_obj, sender):
    await hyperchat(-1, "Менеджер", Sphere.Kind.MANAGER)
    await hyperchat(-300, "Работа")
    calendar = await agent(-1, 29, "Календарь")
    tracker = await agent(-300, 8, "Трекер")
    adapter = FakeAdapter(["Завела задачу."])
    runner = Runner(sender, adapter, settings_obj)
    parent = await TaskRun.objects.acreate(topic=calendar)

    tools = {t.name: t for t in agent_tools.link_tools(runner, calendar, parent, hop=0)}
    assert "rabota/treker" in await tools["agents"].call({})
    await tools["send"].call({"agent": "rabota/treker", "text": "Завтра утром завести задачу X"})
    await asyncio.gather(*runner._background)

    notice = texts.AGENT_MESSAGE.format(who="Менеджер / Календарь", text="Завтра утром завести задачу X")
    assert sender.sent[0] == (-300, 8, notice) and sender.sent[1] == (-300, 8, "Завела задачу.")
    assert '"от агента": "Менеджер / Календарь"' in adapter.requests[0].prompt
    history = [m async for m in SessionMessage.objects.filter(session__topic=tracker)]
    assert history[0].from_agent == "Менеджер / Календарь"

    assert "send" not in {t.name for t in agent_tools.link_tools(runner, tracker, parent, agent_tools.MAX_HOPS)}
    with pytest.raises(ToolError):
        await agent_tools.resolve(tracker, "manager/kalendar")


async def test_guest_sphere_is_isolated(data_dir, settings_obj, sender, monkeypatch, tmp_path):
    """Гостевая сфера: гость пишет только в ней, видит только её; менеджер внутрь не заглядывает."""
    from aiogram.types import Chat, Update, User

    from bot.handlers import GuardMiddleware
    from sistema_django import paths

    from .conftest import STRANGER

    shared = tmp_path / "sandbox"
    shared.mkdir()
    monkeypatch.setenv("SISTEMA_SHARED_DIRS", str(shared))
    await hyperchat(-1, "Менеджер", Sphere.Kind.MANAGER)
    await hyperchat(-500, "Маша")
    helper = await agent(-500, 3, "Помощница")
    (paths.owner_profile()).write_text("# Профиль\nЛичное владельца\n")
    sphere = await services.add_guest(-500, STRANGER, "Маша")
    assert sphere.folder() == paths.guests_dir() / "masha" and not (paths.spheres_dir() / "masha").exists()
    assert (paths.guests_dir() / "masha/agents/pomoschnitsa/agent.md").exists()

    mw, seen = GuardMiddleware(settings_obj), []

    async def handler(event, data):
        seen.append(event.update_id)

    for uid, chat_id in ((1, -500), (2, -100)):
        await mw(handler, Update(update_id=uid), {"event_from_user": User(id=STRANGER, is_bot=False, first_name="С"),
                                                  "event_chat": Chat(id=chat_id, type="supergroup")})
    assert seen == [1]

    helper = await services.find_topic(-500, 3)
    adapter = FakeAdapter(["Привет!"])
    await Runner(sender, adapter, settings_obj).run(helper, "Привет", [1])
    req = adapter.requests[0]
    assert "гость по имени Маша" in req.system_prompt and "Профиль пользователя" not in req.system_prompt
    assert "Личное владельца" not in req.system_prompt and req.extra_dirs == [paths.guests_dir() / "masha/.tools"]
    assert paths.memory_dir() in req.deny_dirs
    assert access.sendable_file(helper, "agent.md").is_file()
    with pytest.raises(ToolError):
        access.sendable_file(helper, str(paths.owner_profile()))

    sphere = await services.add_guest(-500, STRANGER + 1, "Петя")
    assert sphere.shared and sphere.guest_name == "Маша" and sphere.folder() == paths.guests_dir() / "masha"
    assert await services.message_author(sphere, STRANGER, "С", owner=False) == "Маша"
    assert await services.message_author(sphere, 0, "", owner=True) == services.OWNER_AUTHOR
    helper = await services.find_topic(-500, 3)
    await Runner(sender, adapter, settings_obj).run_items(helper, [
        Incoming("Я за пиццу", [3], author="Петя"), Incoming("А я за суши", [4], author=services.OWNER_AUTHOR)])
    req = adapter.requests[-1]
    assert "общая сфера" in req.system_prompt and "Маша, Петя" in req.system_prompt
    assert "Личное владельца" not in req.system_prompt
    assert '"от": "Петя"' in req.prompt and '"от": "Владелец"' in req.prompt
    history = [m.author async for m in SessionMessage.objects.filter(session__topic=helper, role="user")]
    assert history[-2:] == ["Петя", "Владелец"]

    mgr = await services.find_topic(-1, None)
    await Runner(sender, adapter, settings_obj).run(mgr, "Что в сферах?", [2])
    req = adapter.requests[-1]
    assert "«Маша»" in req.system_prompt and "masha/status.md" not in req.prompt
    assert req.deny_dirs == [paths.guests_dir()] and req.extra_dirs[-1] == paths.manager_dir() / ".tools"
    assert "masha" not in await agent_tools.list_agents(mgr)
    with pytest.raises(ToolError):
        await agent_tools.resolve(mgr, "masha/pomoschnitsa")
