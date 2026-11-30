"""Сервис интеграций SISTEMA: отдельный контейнер с ключами внешних сервисов.

Ключи Google и Яндекса лежат только здесь, а не в /data бота, поэтому модели, которые
работают в контейнере бота, прочитать их не могут. Бот ходит сюда по HTTP с токеном
INTEGRATIONS_TOKEN; токена нет в окружении моделей (BOT_SECRETS). Подтверждение кнопкой
проверяет бот: сюда приходят только уже подтверждённые пользователем изменения.

Запуск: python -m gcal_service.server  (переменные — в sistema_secrets/integrations.env)
  INTEGRATIONS_TOKEN   — общий с ботом токен
  GOOGLE_CALENDAR_IDS  — календари через запятую: «Имя=id» или «id», первый — основной
  GOOGLE_KEY_FILE      — ключ сервисного аккаунта (по умолчанию /secrets/google-service-account.json)
  YANDEX_TRACKER_OAUTH_TOKEN и YANDEX_TRACKER_ORG_ID (или _CLOUD_ORG_ID) — Яндекс Трекер

POST /v1/calendar/<действие> и /v1/tracker/<действие>, тело — JSON, ответ — {"ok": true, "data": …} или {"ok": false, "error": …}.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .gcal import CalendarError, GoogleCalendar
from .tracker import TrackerError, YandexTracker, load_tracker

log = logging.getLogger("sistema.integrations")
MAX_BODY = 200_000
PORT = 8780


def calendar_action(cal: GoogleCalendar, action: str, body: dict):
    calendar = body.get("calendar")
    if action == "events":
        return cal.list_events(str(body.get("time_min", "")), str(body.get("time_max", "")),
                               query=str(body.get("query") or ""), calendar=calendar,
                               time_zone=str(body.get("time_zone") or ""))
    if action == "get":
        return cal.get(str(body.get("event_id", "")), calendar)
    if action == "create":
        return cal.create(body.get("event"), calendar)
    if action == "update":
        return cal.update(str(body.get("event_id", "")), body.get("patch"), calendar)
    if action == "delete":
        return cal.delete(str(body.get("event_id", "")), calendar)
    if action == "calendars":
        return cal.calendars_info()
    raise CalendarError(f"нет действия {action!r}", 404)


def make_handler(token: str, calendar: GoogleCalendar | None, calendar_problem: str = "", *,
                 tracker: YandexTracker | None = None, tracker_problem: str = ""):
    class Handler(BaseHTTPRequestHandler):
        server_version = "sistema-integrations"

        def log_message(self, fmt, *args):
            if self.path != "/health":
                log.info("%s %s", self.command, self.path.split("?")[0])

        def _reply(self, status: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            got = self.headers.get("Authorization", "")
            return bool(token) and hmac.compare_digest(got.encode(), f"Bearer {token}".encode())

        def do_GET(self):
            if self.path == "/health":
                self._reply(200, {"ok": True, "calendar": calendar is not None, "tracker": tracker is not None})
                return
            self._reply(405, {"ok": False, "error": "только POST"})

        def do_POST(self):
            if not self._authorized():
                self._reply(401, {"ok": False, "error": "нет доступа"})
                return
            calendar_prefix = "/v1/calendar/"
            is_calendar = self.path.startswith(calendar_prefix)
            tracker_prefix = "/v1/tracker/"
            tracker_action = self.path[len(tracker_prefix):] if self.path.startswith(tracker_prefix) else None
            if tracker_action not in (None, *YandexTracker.ACTIONS):
                tracker_action = None
            if not is_calendar and tracker_action is None:
                self._reply(404, {"ok": False, "error": "нет такого адреса"})
                return
            if is_calendar and calendar is None:
                self._reply(503, {"ok": False, "error": calendar_problem or "календарь не настроен"})
                return
            if tracker_action and tracker is None:
                self._reply(503, {"ok": False, "error": tracker_problem or "Трекер не настроен"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0:
                    raise ValueError
            except ValueError:
                self._reply(400, {"ok": False, "error": "некорректная длина запроса"})
                return
            if length > MAX_BODY:
                self._reply(413, {"ok": False, "error": "слишком большой запрос"})
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                self._reply(400, {"ok": False, "error": "тело — объект JSON"})
                return
            try:
                if is_calendar:
                    data = calendar_action(calendar, self.path[len(calendar_prefix):], body)
                else:
                    data = tracker.call(tracker_action, body)
            except (CalendarError, TrackerError) as exc:
                self._reply(exc.status if 400 <= exc.status < 600 else 502, {"ok": False, "error": str(exc)})
            except Exception as exc:
                service = "Google" if is_calendar else "Яндекс Трекер"
                log.error("%s request failed (%s)", service, type(exc).__name__)
                self._reply(502, {"ok": False, "error": f"сбой обращения к сервису {service}"})
            else:
                self._reply(200, {"ok": True, "data": data})

    return Handler


def load_calendar() -> tuple[GoogleCalendar | None, str]:
    key_file = os.environ.get("GOOGLE_KEY_FILE", "/secrets/google-service-account.json")
    calendars = [c.strip() for c in os.environ.get("GOOGLE_CALENDAR_IDS", "").split(",") if c.strip()]
    if not Path(key_file).is_file():
        return None, "нет ключа сервисного аккаунта Google (sistema_secrets/google-service-account.json)"
    if not calendars:
        return None, "не указан календарь (GOOGLE_CALENDAR_IDS в sistema_secrets/integrations.env)"
    try:
        return GoogleCalendar.from_key_file(key_file, calendars), ""
    except Exception as exc:
        return None, f"ключ Google не читается: {type(exc).__name__}"


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token = os.environ.get("INTEGRATIONS_TOKEN", "")
    if len(token) < 20:
        log.error("INTEGRATIONS_TOKEN не задан или короткий (sistema_secrets/token.env)")
        return 1
    calendar, problem = load_calendar()
    if calendar is None:
        log.warning("Google Календарь выключен: %s", problem)
    else:
        log.info("Google Календарь: %s", ", ".join(f"{n} ({c})" for c, n in calendar.names.items()))
    tracker, tracker_problem = load_tracker()
    if tracker is not None:
        log.info("Яндекс Трекер: настроен")
    else:
        log.info("Яндекс Трекер выключен: %s", tracker_problem)
    handler = make_handler(token, calendar, problem, tracker=tracker, tracker_problem=tracker_problem)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), handler)
    log.info("integrations listening on :%d", PORT)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
