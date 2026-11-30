"""Google Календарь: только тема Календаря, удаление — только после кнопки, ключ — за токеном."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from bot import agent_tools
from bot.mcp_server import McpServer, ToolError
from bot.runner import Runner
from bot import calendar
from gcal_service.gcal import GoogleCalendar
from bot.integrations.models import PendingAction
from gcal_service.server import make_handler
from .fakes import FakeAdapter
from core.runs.models import SessionMessage
from core.spheres.models import Sphere

from .test_agent_tools import agent, call_tool, hyperchat

pytestmark = pytest.mark.django_db(transaction=True)

EVENT = {"id": "ev1", "summary": "Ветеринар", "start": {"dateTime": "2027-02-15T12:00:00+03:00"},
         "end": {"dateTime": "2027-02-15T13:00:00+03:00"}, "calendar": "Личный"}


class FakeIntegrations:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def calendar(self, action: str, **body):
        self.calls.append((action, body))
        if action == "events":
            return [EVENT]
        if action == "get":
            return EVENT
        if action == "calendars":
            return [{"id": "personal@example.com", "name": "Личный"}, {"id": "work@example.com", "name": "Работа"}]
        return {"id": "new1", "htmlLink": "https://calendar.google.com/e/new1"}


async def test_calendar_creates_at_once_deletes_after_button(data_dir, settings_obj, sender):
    await hyperchat(-1, "Менеджер", Sphere.Kind.MANAGER)
    await hyperchat(-200, "Здоровье")
    cal_topic, other = await agent(-1, 29, "Календарь"), await agent(-1, 6, "Прочее")
    pills = await agent(-200, 21, "Аптечка")
    assert cal_topic.slug == "kalendar"
    server, client = McpServer(), FakeIntegrations()
    await server.start()
    seen = {}

    class CalendarAgent(FakeAdapter):
        async def invoke(self, req, run_key):
            self.requests.append(req)
            if "calendar_create" in req.mcp_tools:
                _, listed = await call_tool(req, "calendar_events", {"start": "2027-02-15"})
                _, bad = await call_tool(req, "calendar_create", {"title": "X", "start": "15.02.2027"})
                await call_tool(req, "calendar_create", {"title": "Обработка Ники", "start": "2027-02-15 12:00",
                                                         "reminders_minutes": [1440], "calendar": "работа",
                                                         "color": "мандарин"})
                await call_tool(req, "calendar_delete", {"event_id": "ev1"})
                seen["listed"], seen["bad"] = listed["result"], bad["result"]
            return await FakeAdapter(["Предложила, жду кнопку."]).invoke(req, run_key)

    adapter = CalendarAgent()
    runner = Runner(sender, adapter, settings_obj, tool_server=server, integrations=client)
    await runner.run(cal_topic, "Внеси обработку Ники и убери ветеринара", [1])

    assert "[календарь: Личный, id: ev1]" in seen["listed"]["content"][0]["text"] and seen["bad"]["isError"]
    assert [a for a, _ in client.calls] == ["events", "calendars", "create", "get"]
    assert client.calls[0][1]["calendar"] == "*"
    created = client.calls[2][1]
    assert created["calendar"] == "work@example.com" and created["event"]["colorId"] == "6"
    assert created["event"]["start"] == {"dateTime": "2027-02-15T12:00:00", "timeZone": "Europe/Moscow"}
    assert created["event"]["reminders"]["overrides"] == [{"method": "popup", "minutes": 1440}]
    logged, delete = [a async for a in PendingAction.objects.order_by("id")]
    assert logged.status == PendingAction.Status.DONE and delete.status == PendingAction.Status.PENDING
    assert sender.markups[0].inline_keyboard[0][0].callback_data == f"act:yes:{delete.pk}"
    assert "Тебе подключён Google Календарь" in adapter.requests[0].system_prompt

    _, text = await calendar.decide(client, delete.pk, True)
    assert text.startswith("🗑 Удалено")
    assert (await calendar.decide(client, delete.pk, False))[1] == ""
    assert [a for a, _ in client.calls] == ["events", "calendars", "create", "get", "delete"]
    notes = [m.text async for m in SessionMessage.objects.filter(session__topic=cal_topic).order_by("id")]
    assert any("удалить событие «Ветеринар» — сделано" in n for n in notes)

    plain = FakeAdapter(["Спрошу Календарь."])
    runner.adapters["codex"] = runner.adapter = plain
    await runner.run(other, "Что у меня завтра?", [2])
    await runner.run(pills, "Когда ветеринар?", [3])
    assert not any(n.startswith("calendar") for r in plain.requests for n in r.mcp_tools)
    assert "агенту kalendar" in plain.requests[0].system_prompt
    assert "агенту manager/kalendar" in plain.requests[1].system_prompt
    assert (await agent_tools.resolve(pills, "manager/kalendar", await agent_tools.open_topic_ids(runner))).pk == cal_topic.pk
    with pytest.raises(ToolError):
        await agent_tools.resolve(pills, "manager/prochee", await agent_tools.open_topic_ids(runner))
    asked = agent_tools.calendar_tools(runner, cal_topic, await cal_topic.runs.afirst(), write=False)
    assert [t.name for t in asked] == ["calendar_events"]
    await server.stop()


class FakeGoogle:
    def __init__(self) -> None:
        self.requests = []

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs.get("json")))

        class Resp:
            status_code = 200
            text = ""

            def json(self):
                return {"id": "new1", "summary": "X", "items": []}
        return Resp()


def test_integrations_service_needs_token_and_limits_calendar():
    google = FakeGoogle()
    cal = GoogleCalendar(google, ["Личный=personal@example.com", "Работа=work@example.com"])
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler("t" * 32, cal))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def post(action, body, token="t" * 32):
        req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_port}/v1/calendar/{action}",
                                     data=json.dumps(body).encode(), headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    event = {"summary": "X", "start": {"date": "2027-02-15"}, "end": {"date": "2027-02-16"}}
    try:
        assert post("create", {"event": event}, token="wrong")[0] == 401
        assert post("create", {"event": event, "calendar": "boss@example.com"})[0] == 403
        assert post("create", {"event": {**event, "attendees": [{"email": "x@y.z"}]}})[0] == 400
        status, body = post("create", {"event": event})
        assert status == 200 and body["data"]["id"] == "new1" and body["data"]["calendar"] == "Личный"
        assert google.requests == [("POST", "https://www.googleapis.com/calendar/v3/calendars/"
                                    "personal%40example.com/events", event)]
    finally:
        httpd.shutdown()
