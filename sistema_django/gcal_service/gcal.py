"""Google Календарь через сервисный аккаунт (REST API v3). Работает в контейнере integrations.

Django здесь не используется: модуль живёт в отдельном контейнере, где есть только ключ Google.
Календарь владелец расшаривает сервисному аккаунту («Вносить изменения в мероприятия»).
"""
from __future__ import annotations

import re
from urllib.parse import quote

API = "https://www.googleapis.com/calendar/v3"
SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
MAX_EVENTS = 250
EVENT_FIELDS = {"summary", "description", "location", "start", "end", "reminders", "recurrence",
                "colorId", "transparency"}
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?([+-]\d{2}:\d{2}|Z)?$")
_EVENT_ID = re.compile(r"^[A-Za-z0-9_-]{1,1024}$")


class CalendarError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _check_time(value, field: str) -> None:
    if not isinstance(value, dict):
        raise CalendarError(f"{field}: нужен объект с date или dateTime")
    if "date" in value:
        if not _DATE.match(str(value["date"])):
            raise CalendarError(f"{field}.date: формат ГГГГ-ММ-ДД")
    elif "dateTime" in value:
        if not _DATETIME.match(str(value["dateTime"])):
            raise CalendarError(f"{field}.dateTime: формат ГГГГ-ММ-ДДTЧЧ:ММ")
    else:
        raise CalendarError(f"{field}: нужен date или dateTime")


def clean_event(event, *, partial: bool = False) -> dict:
    """Только разрешённые поля; для нового события обязательны название, начало и конец."""
    if not isinstance(event, dict):
        raise CalendarError("событие — объект JSON")
    extra = set(event) - EVENT_FIELDS
    if extra:
        raise CalendarError(f"нельзя задавать поля: {', '.join(sorted(extra))}")
    if not partial and not all(event.get(k) for k in ("summary", "start", "end")):
        raise CalendarError("нужны summary, start и end")
    for field in ("start", "end"):
        if field in event:
            _check_time(event[field], field)
    return dict(event)


def short_event(event: dict, calendar: str) -> dict:
    """calendar — имя календаря («Работа») или его id, если имя не задано."""
    """То, что нужно агенту и боту, без служебных полей Google."""
    keys = ("id", "summary", "description", "location", "start", "end", "recurrence", "colorId",
            "recurringEventId", "reminders", "htmlLink", "status")
    out = {k: event[k] for k in keys if k in event}
    out["calendar"] = calendar
    return out


class GoogleCalendar:
    def __init__(self, session, calendars: list[str]) -> None:
        """session — google.auth.transport.requests.AuthorizedSession (в тестах — подделка).
        calendars — «id» или «Имя=id» (GOOGLE_CALENDAR_IDS), первый — основной."""
        if not calendars:
            raise ValueError("не задан ни один календарь (GOOGLE_CALENDAR_IDS)")
        self.session = session
        self.calendars: list[str] = []
        self.names: dict[str, str] = {}
        for entry in calendars:
            name, _, cal_id = entry.rpartition("=")
            self.calendars.append(cal_id.strip())
            self.names[cal_id.strip()] = name.strip() or cal_id.strip()

    @classmethod
    def from_key_file(cls, key_file: str, calendars: list[str]) -> "GoogleCalendar":
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_file(key_file, scopes=SCOPES)
        return cls(AuthorizedSession(creds), calendars)

    def _calendar(self, calendar) -> str:
        """id календаря по имени («Работа») или id; пусто — основной."""
        if calendar in (None, ""):
            return self.calendars[0]
        for cal_id, name in self.names.items():
            if calendar == cal_id or str(calendar).strip().lower() == name.lower():
                return cal_id
        raise CalendarError(f"календарь {calendar!r} не подключён; есть: {', '.join(self.names.values())}", 403)

    def _call(self, method: str, url: str, **kwargs) -> dict:
        resp = self.session.request(method, url, timeout=30, **kwargs)
        if resp.status_code == 204:
            return {}
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code >= 400:
            message = (data.get("error") or {}).get("message") or resp.text[:300]
            if resp.status_code in (403, 404) and "calendar" in url and "/events/" not in url:
                message += (" — проверь, что календарь расшарен сервисному аккаунту с правом "
                            "«Вносить изменения в мероприятия»")
            raise CalendarError(f"Google: {message}", resp.status_code)
        return data

    def _url(self, calendar: str, event_id: str = "") -> str:
        url = f"{API}/calendars/{quote(calendar, safe='')}/events"
        if event_id:
            if not _EVENT_ID.match(event_id):
                raise CalendarError("неверный id события")
            url += "/" + event_id
        return url

    def calendars_info(self) -> list[dict]:
        return [{"id": c, "name": self.names[c]} for c in self.calendars]

    def list_events(self, time_min: str, time_max: str, *, query: str = "", calendar=None,
                    time_zone: str = "") -> list[dict]:
        calendars = self.calendars if calendar == "*" else [self._calendar(calendar)]
        events = []
        for cal in calendars:
            params = {"timeMin": time_min, "timeMax": time_max, "singleEvents": "true",
                      "orderBy": "startTime", "maxResults": MAX_EVENTS}
            if query:
                params["q"] = query
            if time_zone:
                params["timeZone"] = time_zone
            data = self._call("GET", self._url(cal), params=params)
            events += [short_event(e, self.names[cal]) for e in data.get("items", [])]
        return events

    def get(self, event_id: str, calendar=None) -> dict:
        cal = self._calendar(calendar)
        return short_event(self._call("GET", self._url(cal, event_id)), self.names[cal])

    def create(self, event: dict, calendar=None) -> dict:
        cal = self._calendar(calendar)
        return short_event(self._call("POST", self._url(cal), json=clean_event(event)), self.names[cal])

    def update(self, event_id: str, patch: dict, calendar=None) -> dict:
        cal = self._calendar(calendar)
        patch = clean_event(patch, partial=True)
        return short_event(self._call("PATCH", self._url(cal, event_id), json=patch), self.names[cal])

    def delete(self, event_id: str, calendar=None) -> dict:
        cal = self._calendar(calendar)
        self._call("DELETE", self._url(cal, event_id))
        return {"id": event_id, "calendar": self.names[cal], "deleted": True}
