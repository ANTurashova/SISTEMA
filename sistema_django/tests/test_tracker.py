"""Яндекс Трекер: доступ только из нужной темы, комментарии читаются, изменения — только после кнопки."""
from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from bot import agent_tools, tracker as tracker_bot
from bot.integrations.client import IntegrationsClient, IntegrationError
from bot.integrations.models import PendingAction
from bot.mcp_server import McpServer
from bot.runner import Incoming, Runner
from core.runs.models import SessionMessage, TaskRun
from core.spheres.models import Sphere
from gcal_service import tracker as tracker_api
from gcal_service.server import make_handler

from .fakes import FakeAdapter
from .test_agent_tools import agent, call_tool, hyperchat

CARD = {"key": "WORK-123", "summary": "Рабочая задача", "status": "Открыт", "url": "https://tracker.yandex.ru/WORK-123",
        "version": 7, "transitions": [{"id": "start", "name": "Начать", "to": "В работе"}]}


@pytest.mark.django_db(transaction=True)
async def test_tracker_only_in_work_topic_and_changes_after_button(data_dir, settings_obj, sender):
    settings_obj.integrations.tracker.enabled = True
    await hyperchat(-300, "Работа")
    tracker, other = await agent(-300, 8, "Трекер"), await agent(-300, 9, "Другой агент")
    calls, seen = [], {}

    async def tracker_call(action, **body):
        calls.append((action, body))
        if action == "search":
            return {"issues": [{"key": "WORK-123", "summary": "Рабочая задача",
                                "updatedAt": "2026-11-20T10:00:00.000+0000"}]}
        return CARD if action == "get" else {"key": "WORK-123", "url": CARD["url"]}

    class TrackerAgent(FakeAdapter):
        async def invoke(self, req, run_key):
            self.requests.append(req)
            if len(self.requests) == 1:
                _, reply = await call_tool(req, "tracker_search", {})
                seen["result"] = reply["result"]
                await call_tool(req, "tracker_comment", {"key": "work-123", "text": "Готово к ревью"})
                _, bad = await call_tool(req, "tracker_transition", {"key": "WORK-123", "transition": "close"})
                seen["bad"] = bad["result"]
            return await FakeAdapter(["Ответ."]).invoke(req, run_key)

    server = McpServer()
    await server.start()
    adapter = TrackerAgent()
    client = SimpleNamespace(tracker=tracker_call)
    runner = Runner(sender, adapter, settings_obj, tool_server=server, integrations=client)
    try:
        await runner.run(tracker, "Покажи мои задачи и ответь в WORK-123", [1])
        assert {"tracker_search", "tracker_get", "tracker_comment", "tracker_transition", "ask"} <= set(
            adapter.requests[-1].mcp_tools)
        found = json.loads(seen["result"]["content"][0]["text"])["issues"][0]
        assert found["key"] == "WORK-123" and found["updatedAt"] == "2026-11-20 13:00 MSK"
        assert seen["bad"]["isError"] and "start" in seen["bad"]["content"][0]["text"]
        assert [a for a, _ in calls] == ["search", "get", "get"]
        action = await PendingAction.objects.aget(service="tracker")
        assert action.status == PendingAction.Status.PENDING and action.kind == "comment"
        assert "Готово к ревью" in sender.texts()[0]
        assert sender.markups[0].inline_keyboard[0][0].callback_data == f"act:yes:{action.pk}"

        _, text = await tracker_bot.decide(client, action.pk, True)
        assert text.startswith("✅ Комментарий отправлен")
        assert calls[-1] == ("comment", {"key": "WORK-123", "text": "Готово к ревью"})
        assert (await tracker_bot.decide(client, action.pk, True))[1] == ""
        notes = [m.text async for m in SessionMessage.objects.filter(session__topic=tracker)]
        assert any("сделано (WORK-123)" in n for n in notes)

        await runner.run(other, "Что по работе?", [2])
        assert not any(name.startswith("tracker_") for name in adapter.requests[-1].mcp_tools)
        parent = await TaskRun.objects.acreate(topic=other)
        tools = {t.name: t for t in agent_tools.link_tools(runner, other, parent, hop=0)}
        await tools["ask"].call({"agent": tracker.slug, "question": "Что в WORK-123?"})
        assert set(adapter.requests[-1].mcp_tools) == {"tracker_search", "tracker_get"}
        assert "Трекер можно только читать" in adapter.requests[-1].system_prompt
        await runner.run_items(tracker, [Incoming("Ответь в WORK-123", [3], from_agent=other.title, hop=1)])
        assert {"tracker_comment", "ask"} <= set(adapter.requests[-1].mcp_tools)
        await Sphere.objects.filter(pk=tracker.sphere_id).aupdate(guest_name="Гость")
        await tracker.sphere.arefresh_from_db()
        await runner.run(tracker, "Покажи задачи гостю", [4])
        assert not any(name.startswith("tracker_") for name in adapter.requests[-1].mcp_tools)
    finally:
        await server.stop()


async def test_tracker_service_reads_comments_and_limits_changes(monkeypatch):
    token, calls = "t" * 32, []
    issue = {"key": "WORK-123", "summary": "Работа", "description": "Подробности", "privateField": "скрыто",
             "version": 7, "followers": [{"id": "1", "display": "Коллега"}]}
    comments = [{"id": i, "text": f"комментарий {i}", "createdBy": {"display": "Коллега"},
                 "createdAt": "2026-11-20T10:00:00.000+0000"} for i in range(1, 131)]

    def api(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if url.endswith("/comments") and method == "GET":
            after = kwargs["params"].get("id", 0)
            data = [c for c in comments if c["id"] > after][:100]
        elif url.endswith("/transitions"):
            data = [{"id": "start", "display": "Начать", "to": {"display": "В работе"}}]
        elif url.endswith("_search") and "Nonsense" in kwargs["json"]["query"]:
            return SimpleNamespace(status_code=422, headers={}, json=lambda: {
                "errorMessages": ["Неизвестное поле «Nonsense»"], "errors": {}, "statusCode": 422})
        elif url.endswith("_search"):
            data = [issue]
        else:
            data = issue
        return SimpleNamespace(status_code=200, headers={"X-Total-Pages": "2"}, json=lambda: data)

    monkeypatch.setattr(tracker_api.requests, "request", api)
    tracker = tracker_api.YandexTracker("oauth-example", "X-Org-ID", "1234")
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(token, None, tracker=tracker)) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{httpd.server_port}"
            client = IntegrationsClient(url, token)
            with pytest.raises(IntegrationError, match="нет доступа"):
                await IntegrationsClient(url, "wrong").tracker("search")
            with pytest.raises(IntegrationError, match="нет такого адреса"):
                await client.tracker("delete", key="WORK-123")
            with pytest.raises(IntegrationError, match="ключ задачи"):
                await client.tracker("get", key="../_search")
            with pytest.raises(IntegrationError, match="Недопустимые поля"):
                await client.tracker("update", key="WORK-123", fields={"queue": "OTHER"})
            assert not calls

            found = await client.tracker("search", page=2, limit=5)
            assert found["issues"] == [{"key": "WORK-123", "summary": "Работа", "url": "https://tracker.yandex.ru/WORK-123"}]
            sent = calls[0][2]
            assert sent["headers"] == {"Authorization": "OAuth oauth-example", "X-Org-ID": "1234"}
            assert sent["json"] == {"query": tracker_api.MY_OPEN} and not sent["allow_redirects"]
            with pytest.raises(IntegrationError, match="Ответ Трекера: Неизвестное поле «Nonsense»"):
                await client.tracker("search", query="Nonsense: 1")

            card = await client.tracker("get", key="work-123")
            assert card["description"] == "Подробности" and "privateField" not in card and card["version"] == 7
            assert card["followers"] == ["Коллега"]
            assert card["comments_total"] == 130 and len(card["comments"]) == 50
            assert card["comments"][-1] == {"author": "Коллега", "createdAt": "2026-11-20T10:00:00.000+0000",
                                            "text": "комментарий 130"}
            assert card["transitions"] == [{"id": "start", "name": "Начать", "to": "В работе"}]

            calls.clear()
            await client.tracker("comment", key="WORK-123", text="Готово")
            await client.tracker("update", key="WORK-123", version=7, fields={
                "assignee": "", "summary": "Новое", "followers": {"add": ["d.gumenniy", "d.gumenniy"]}})
            await client.tracker("transition", key="WORK-123", transition="start")
            await client.tracker("create", queue="WORK", summary="Новая", assignee="me", followers=["d.gumenniy"])
            assert [(m, u, k.get("json"), k.get("params")) for m, u, k in calls if m != "GET"] == [
                ("POST", "https://api.tracker.yandex.net/v3/issues/WORK-123/comments", {"text": "Готово"}, None),
                ("PATCH", "https://api.tracker.yandex.net/v3/issues/WORK-123",
                 {"summary": "Новое", "assignee": None, "followers": {"add": ["d.gumenniy"]}}, {"version": 7}),
                ("POST", "https://api.tracker.yandex.net/v3/issues/WORK-123/transitions/start/_execute", {}, None),
                ("POST", "https://api.tracker.yandex.net/v3/issues",
                 {"queue": "WORK", "summary": "Новая", "assignee": "me", "followers": ["d.gumenniy"]}, None)]
        finally:
            httpd.shutdown()
            thread.join()
