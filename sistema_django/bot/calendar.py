"""Google Календарь для агента темы «Календарь» (settings.yaml: integrations.calendar.topic).

- Читать события агент может сразу (calendar_events), в том числе когда его спрашивают через ask.
- Создаёт и меняет события агент сразу, без подтверждения; они остаются в журнале
  PendingAction со статусом «сделано».
- Удалить событие агент только предлагает: бот показывает пользователю сообщение с кнопками, и в сервис
  integrations запрос уходит лишь после его нажатия (decide).
- Остальные агенты (кроме гостевых сфер) спрашивают агента Календаря через ask или send.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Awaitable, Callable
from zoneinfo import ZoneInfo

from asgiref.sync import sync_to_async
from django.utils import timezone as dj_tz

from bot.mcp_server import Tool, ToolError
from core.runs.models import SessionMessage, TopicSession
from core.spheres.models import Sphere, Topic

from .integrations.client import IntegrationError, IntegrationsClient
from .integrations.models import PendingAction

if TYPE_CHECKING:
    from sistema_django.config import Settings

MAX_RANGE_DAYS = 400
EXPIRE = timedelta(days=3)
MAX_FIELD = 4000
WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября",
          "октября", "ноября", "декабря"]
COLORS = {"лаванда": "1", "шалфей": "2", "виноград": "3", "фламинго": "4", "банан": "5", "мандарин": "6",
          "павлин": "7", "графит": "8", "черника": "9", "базилик": "10", "томат": "11"}
COLOR_NAMES = {v: k.capitalize() for k, v in COLORS.items()}
DEFAULT_COLOR = "по умолчанию"
VERB = {"create": "Создать", "update": "Изменить", "delete": "Удалить"}
DONE = {"create": "✅ Создано в календаре", "update": "✅ Изменено в календаре", "delete": "🗑 Удалено из календаря"}


def is_calendar_topic(settings: Settings, topic: Topic) -> bool:
    where, slug = settings.integrations.calendar.topic.split("/")
    if topic.slug != slug or topic.sphere.is_guest:
        return False
    if where == "manager":
        return topic.sphere.kind == Sphere.Kind.MANAGER
    return topic.sphere.kind == Sphere.Kind.SPHERE and topic.sphere.slug == where


async def find_calendar_topic(settings: Settings) -> Topic | None:
    where, slug = settings.integrations.calendar.topic.split("/")
    topics = Topic.objects.select_related("sphere").filter(slug=slug, sphere__guest_name="")
    if where == "manager":
        topics = topics.filter(sphere__kind=Sphere.Kind.MANAGER)
    else:
        topics = topics.filter(sphere__kind=Sphere.Kind.SPHERE, sphere__slug=where)
    return await topics.afirst()


def _parse(value, field: str, tz: ZoneInfo) -> date | datetime:
    raw = value.strip().replace(" ", "T", 1) if isinstance(value, str) else ""
    if not raw:
        raise ToolError(f"Не указано {field}.")
    try:
        if len(raw) == 10:
            return date.fromisoformat(raw)
        moment = datetime.fromisoformat(raw)
    except ValueError:
        raise ToolError(f"{field}: формат ГГГГ-ММ-ДД ЧЧ:ММ или ГГГГ-ММ-ДД, получено {value!r}.") from None
    if moment.tzinfo is not None:
        moment = moment.astimezone(tz).replace(tzinfo=None)
    return moment.replace(second=0, microsecond=0)


def event_times(start, end, all_day: bool, tz_name: str) -> tuple[dict, dict]:
    """Начало и конец для Google. Весь день: конец — последний день включительно (Google — исключая)."""
    tz = ZoneInfo(tz_name)
    begin = _parse(start, "начало", tz)
    finish = _parse(end, "конец", tz) if end else None
    if all_day or not isinstance(begin, datetime):
        first = begin.date() if isinstance(begin, datetime) else begin
        last = finish.date() if isinstance(finish, datetime) else (finish or first)
        if last < first:
            raise ToolError("Конец раньше начала.")
        return {"date": first.isoformat()}, {"date": (last + timedelta(days=1)).isoformat()}
    if finish is None:
        finish = begin + timedelta(hours=1)
    elif not isinstance(finish, datetime):
        raise ToolError("У события со временем конец тоже нужен со временем.")
    if finish <= begin:
        raise ToolError("Конец должен быть позже начала.")
    fmt = "%Y-%m-%dT%H:%M:00"
    return ({"dateTime": begin.strftime(fmt), "timeZone": tz_name},
            {"dateTime": finish.strftime(fmt), "timeZone": tz_name})


def _moment(value: dict, tz: ZoneInfo) -> tuple[date, datetime | None]:
    if "dateTime" in value:
        moment = datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00"))
        moment = moment.astimezone(tz) if moment.tzinfo else moment
        return moment.date(), moment
    return date.fromisoformat(value["date"]), None


def _day(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]}, {d.day} {MONTHS[d.month - 1]} {d.year}"


def format_when(event: dict, tz_name: str) -> str:
    tz = ZoneInfo(tz_name)
    try:
        start_day, start = _moment(event["start"], tz)
        end_day, end = _moment(event["end"], tz)
    except (KeyError, ValueError, TypeError):
        return "время не указано"
    if start is None:
        last = end_day - timedelta(days=1)
        return f"{_day(start_day)}, весь день" if last <= start_day else f"{_day(start_day)} — {_day(last)}, весь день"
    if end is None or end.date() == start.date():
        return f"{_day(start_day)}, {start:%H:%M}–{end:%H:%M}" if end else f"{_day(start_day)}, {start:%H:%M}"
    return f"{_day(start_day)}, {start:%H:%M} — {_day(end.date())}, {end:%H:%M}"


def _reminders(event: dict) -> str:
    rem = event.get("reminders") or {}
    if rem.get("useDefault", True):
        return ""
    parts = []
    for item in rem.get("overrides") or []:
        minutes = int(item.get("minutes", 0))
        if minutes % 1440 == 0 and minutes:
            parts.append(f"за {minutes // 1440} дн.")
        elif minutes % 60 == 0 and minutes:
            parts.append(f"за {minutes // 60} ч")
        else:
            parts.append(f"за {minutes} мин")
    return ", ".join(parts) or "без напоминаний"


def describe(event: dict, tz_name: str) -> list[str]:
    """Строки события для пользователя: название, когда, где, описание, напоминания, повтор."""
    lines = [f"«{event.get('summary') or 'без названия'}»", f"Когда: {format_when(event, tz_name)}"]
    if event.get("calendar"):
        lines.append(f"Календарь: {event['calendar']}")
    if event.get("location"):
        lines.append(f"Где: {event['location']}")
    if event.get("description"):
        text = event["description"]
        lines.append(f"Описание: {text[:500]}{'…' if len(text) > 500 else ''}")
    if "colorId" in event:
        lines.append(f"Цвет: {COLOR_NAMES.get(event['colorId'] or '', 'как у календаря')}")
    if _reminders(event):
        lines.append(f"Напоминания: {_reminders(event)}")
    if event.get("recurrence"):
        lines.append(f"Повтор: {'; '.join(event['recurrence'])}")
    if event.get("recurringEventId"):
        lines.append("(это одно повторение регулярного события)")
    return lines


def event_line(event: dict, tz_name: str) -> str:
    """Строка для агента: когда, что, где, id."""
    line = f"- {format_when(event, tz_name)} — {event.get('summary') or 'без названия'}"
    if event.get("location"):
        line += f" (где: {event['location']})"
    if event.get("description"):
        line += f"; описание: {event['description'][:200]}"
    if event.get("recurringEventId"):
        line += "; повторяющееся"
    if event.get("colorId"):
        line += f"; цвет: {COLOR_NAMES.get(event['colorId'], event['colorId'])}"
    return line + f" [календарь: {event.get('calendar')}, id: {event.get('id')}]"


def _opt_text(args: dict, key: str) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > MAX_FIELD:
        raise ToolError(f"{key}: строка не длиннее {MAX_FIELD} символов.")
    return value.strip()


def _reminder_patch(args: dict) -> dict | None:
    value = args.get("reminders_minutes")
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > 5 or not all(
            isinstance(m, int) and 0 <= m <= 40320 for m in value):
        raise ToolError("reminders_minutes: список до 5 чисел — за сколько минут напомнить (до 4 недель).")
    return {"useDefault": False, "overrides": [{"method": "popup", "minutes": m} for m in value]}


def _color(args: dict) -> str | None:
    """colorId из названия цвета; "" — вернуть цвет календаря; None — не трогать."""
    value = args.get("color")
    if value is None:
        return None
    name = str(value).strip().lower()
    if name == DEFAULT_COLOR:
        return ""
    if name not in COLORS:
        raise ToolError(f"Нет цвета {value!r}. Есть: {', '.join(COLORS)}, {DEFAULT_COLOR}.")
    return COLORS[name]


_WHEN = {"type": "string", "description": "местное время пользователя: ГГГГ-ММ-ДД ЧЧ:ММ, для всего дня — ГГГГ-ММ-ДД"}
_EVENT_PROPS = {
    "title": {"type": "string", "description": "название события"},
    "start": _WHEN,
    "end": {**_WHEN, "description": "конец (необязательно: по умолчанию час; для всего дня — последний день)"},
    "all_day": {"type": "boolean", "description": "событие на весь день"},
    "description": {"type": "string", "description": "описание"},
    "location": {"type": "string", "description": "место"},
    "reminders_minutes": {"type": "array", "items": {"type": "integer"},
                          "description": "напоминания: за сколько минут (1440 — за день); [] — без напоминаний"},
    "color": {"type": "string", "enum": [*COLORS, DEFAULT_COLOR],
              "description": "цвет события: оранжевый — мандарин, красный — томат, жёлтый — банан, "
                             "зелёный — базилик, светло-зелёный — шалфей, синий — черника, голубой — "
                             "павлин, фиолетовый — виноград, сиреневый — лаванда, розовый — фламинго, "
                             "серый — графит; по умолчанию — цвет календаря"},
}
_CALENDAR_PROP = {"type": "string", "description": "имя календаря из calendar_events («Работа»); "
                  "для calendar_events без него — все календари"}
def _link(event: dict) -> str:
    return f"\nСсылка: {event['htmlLink']}" if event.get("htmlLink") else ""


async def _log(topic: Topic, kind: str, payload: dict, result: dict) -> None:
    """Создание и изменение идут без кнопки, но остаются в журнале действий."""
    summary = result.get("summary") or payload.get("event", {}).get("summary") or ""
    await PendingAction.objects.acreate(
        topic=topic, kind=kind, payload=payload, preview=f"{VERB[kind]} без подтверждения: «{summary}»",
        status=PendingAction.Status.DONE, result=result, decided_at=dj_tz.now())


_ASK_BUTTON = ("Пользователь увидит в теме предложение с кнопкой «{verb}». В календаре изменение появится "
               "только после его нажатия: не пиши, что уже сделано, — скажи, что ждёшь подтверждения кнопкой.")


def tools_for(client: IntegrationsClient, settings: Settings, caller: Topic,
              step: Callable[[str], None], propose: Callable[[Topic, str, str, dict], Awaitable[None]],
              *, write: bool) -> list[Tool]:
    """Инструменты календаря для агента темы Календарь. write=False — только чтение (вопрос через ask)."""
    tz_name = settings.owner.timezone
    tz = ZoneInfo(tz_name)

    async def call(action: str, **body):
        try:
            return await client.calendar(action, **body)
        except IntegrationError as exc:
            raise ToolError(f"Календарь: {exc}") from None

    async def events(args: dict) -> str:
        begin = _parse(args.get("start"), "start", tz)
        finish = _parse(args["end"], "end", tz) if args.get("end") else None
        if not isinstance(begin, datetime):
            begin = datetime.combine(begin, datetime.min.time())
        if finish is None:
            finish = begin + timedelta(days=1)
        elif not isinstance(finish, datetime):
            finish = datetime.combine(finish + timedelta(days=1), datetime.min.time())
        if finish <= begin or finish - begin > timedelta(days=MAX_RANGE_DAYS):
            raise ToolError(f"Период: конец позже начала, не больше {MAX_RANGE_DAYS} дней.")
        query = _opt_text(args, "query") or ""
        step(f"📅 смотрю календарь{' («' + query + '»)' if query else ''}")
        found = await call("events", time_min=begin.replace(tzinfo=tz).isoformat(),
                           time_max=finish.replace(tzinfo=tz).isoformat(), query=query, time_zone=tz_name,
                           calendar=_opt_text(args, "calendar") or "*")
        found.sort(key=lambda e: _sort_key(e, tz))
        head = f"События с {begin:%Y-%m-%d %H:%M} по {finish:%Y-%m-%d %H:%M} ({tz_name})"
        if not found:
            return head + ": нет событий."
        return head + ":\n" + "\n".join(event_line(e, tz_name) for e in found)

    async def create(args: dict) -> str:
        title = _opt_text(args, "title")
        if not title:
            raise ToolError("Не указано название события.")
        start, end = event_times(args.get("start"), args.get("end"), bool(args.get("all_day")), tz_name)
        event = {"summary": title, "start": start, "end": end}
        for key, field in (("description", "description"), ("location", "location")):
            if _opt_text(args, key):
                event[field] = _opt_text(args, key)
        if _reminder_patch(args) is not None:
            event["reminders"] = _reminder_patch(args)
        if _color(args):
            event["colorId"] = _color(args)
        rule = _opt_text(args, "recurrence")
        if rule:
            if not rule.upper().startswith("RRULE:"):
                rule = "RRULE:" + rule
            event["recurrence"] = [rule]
        calendars = await call("calendars")
        wanted = (_opt_text(args, "calendar") or "").lower()
        chosen = next((c for c in calendars if wanted in (c["name"].lower(), c["id"].lower())),
                      None) if wanted else calendars[0]
        if chosen is None:
            raise ToolError(f"Нет календаря {args.get('calendar')!r}; есть: {', '.join(c['name'] for c in calendars)}.")
        step(f"📅 создаю «{title}»")
        payload = {"event": event, "calendar": chosen["id"]}
        created = await call("create", **payload)
        await _log(caller, PendingAction.Kind.CREATE, payload, created)
        return "Создано:\n" + "\n".join(describe(created, tz_name)) + _link(created)

    async def _event(args: dict) -> dict:
        event_id = _opt_text(args, "event_id")
        if not event_id:
            raise ToolError("Не указан event_id: найди событие через calendar_events.")
        return await call("get", event_id=event_id, calendar=_opt_text(args, "calendar"))

    async def update(args: dict) -> str:
        old = await _event(args)
        patch: dict = {}
        title = _opt_text(args, "title")
        if title:
            patch["summary"] = title
        for key in ("description", "location"):
            value = _opt_text(args, key)
            if value is not None:
                patch[key] = value
        if args.get("start") or args.get("end") or args.get("all_day") is not None:
            all_day = args.get("all_day")
            if all_day is None:
                all_day = "date" in (old.get("start") or {})
            start = args.get("start") or _local(old["start"], tz, all_day)
            end = args.get("end")
            if not end and not args.get("start"):
                end = _local(old["end"], tz, all_day, end=True)
            elif not end and not all_day and "dateTime" in old.get("start", {}):
                old_start, old_end = _moment(old["start"], tz)[1], _moment(old["end"], tz)[1]
                new_start = _parse(start, "start", tz)
                if isinstance(new_start, datetime) and old_start and old_end:
                    end = (new_start + (old_end - old_start)).strftime("%Y-%m-%d %H:%M")
            patch["start"], patch["end"] = event_times(start, end, bool(all_day), tz_name)
        if _reminder_patch(args) is not None:
            patch["reminders"] = _reminder_patch(args)
        if _color(args) is not None:
            patch["colorId"] = _color(args) or None
        if not patch:
            raise ToolError("Нечего менять: укажи, что изменить.")
        step(f"📅 меняю «{old.get('summary', '')}»")
        payload = {"event_id": old["id"], "calendar": old.get("calendar"), "patch": patch}
        updated = await call("update", **payload)
        await _log(caller, PendingAction.Kind.UPDATE, payload, updated)
        return ("Изменено. Было:\n" + "\n".join(describe(old, tz_name)) + "\n\nСтало:\n"
                + "\n".join(describe(updated, tz_name)) + _link(updated))

    async def delete(args: dict) -> str:
        old = await _event(args)
        step(f"📅 предлагаю удалить «{old.get('summary', '')}»")
        text = "🗑 Удалить событие из календаря?\n\n" + "\n".join(describe(old, tz_name))
        await propose(caller, PendingAction.Kind.DELETE, text,
                      {"event_id": old["id"], "calendar": old.get("calendar")})
        return "Предложение удалить событие показано. " + _ASK_BUTTON.format(verb="Удалить")

    tools = [Tool(
        "calendar_events", "События Google Календарей пользователя за период (по умолчанию — всех календарей, "
        "повторяющиеся развёрнуты). Возвращает время, название, место, календарь и id события "
        "(календарь и id нужны, чтобы изменить или удалить).",
        {"type": "object", "properties": {
            "start": {**_WHEN, "description": "начало периода: ГГГГ-ММ-ДД или ГГГГ-ММ-ДД ЧЧ:ММ"},
            "end": {**_WHEN, "description": "конец периода (день включительно); по умолчанию — сутки"},
            "query": {"type": "string", "description": "поиск по тексту событий (необязательно)"},
            "calendar": _CALENDAR_PROP},
         "required": ["start"]}, events)]
    if write:
        tools += [
            Tool("calendar_create", "Создать событие (сразу, без подтверждения).",
                 {"type": "object", "properties": {
                     **_EVENT_PROPS, "calendar": {**_CALENDAR_PROP, "description": "в какой календарь "
                                                  "(имя; по умолчанию — основной)"},
                     "recurrence": {"type": "string", "description": "повтор, правило RRULE: "
                                    "FREQ=WEEKLY;BYDAY=MO,WE (необязательно)"}},
                  "required": ["title", "start"]}, create),
            Tool("calendar_update", "Изменить событие (перенести, переименовать, перекрасить…) — "
                 "сразу, без подтверждения. "
                 "Укажи только то, что меняется.",
                 {"type": "object", "properties": {
                     "event_id": {"type": "string", "description": "id из calendar_events"},
                     "calendar": _CALENDAR_PROP, **_EVENT_PROPS},
                  "required": ["event_id"]}, update),
            Tool("calendar_delete", "Предложить пользователю удалить событие. Удалится после его кнопки.",
                 {"type": "object", "properties": {
                     "event_id": {"type": "string", "description": "id из calendar_events"},
                     "calendar": _CALENDAR_PROP},
                  "required": ["event_id"]}, delete),
        ]
    return tools


def _sort_key(event: dict, tz: ZoneInfo) -> datetime:
    try:
        day, moment = _moment(event["start"], tz)
    except (KeyError, ValueError, TypeError):
        return datetime.max
    return moment.replace(tzinfo=None) if moment else datetime.combine(day, datetime.min.time())


def _local(value: dict, tz: ZoneInfo, all_day: bool, *, end: bool = False) -> str:
    """Время события Google обратно в формат инструментов (для частичного изменения)."""
    day, moment = _moment(value, tz)
    if moment is None:
        return (day - timedelta(days=1) if end else day).isoformat()
    return moment.date().isoformat() if all_day else moment.strftime("%Y-%m-%d %H:%M")


async def decide(client: IntegrationsClient | None, action_id: int, approve: bool) -> tuple[PendingAction | None, str]:
    """Нажатие кнопки. Возвращает действие и новый текст сообщения ("" — уже решено раньше)."""
    action = await PendingAction.objects.select_related("topic__sphere").filter(
        pk=action_id, service="calendar").afirst()
    if action is None:
        return None, ""
    now = dj_tz.now()
    new_status = PendingAction.Status.RUNNING if approve else PendingAction.Status.CANCELLED
    claimed = await PendingAction.objects.filter(pk=action_id, status=PendingAction.Status.PENDING).aupdate(
        status=new_status, decided_at=now)
    if not claimed:
        return action, ""
    body = action.preview.split("\n\n", 1)[-1]
    if not approve:
        await _note(action.topic, f"[Бот] Нажата кнопка «Не надо»: {_what(action)} не выполнено.")
        return action, f"✖️ Не стала: {VERB[action.kind].lower()}\n\n{body}"
    if now - action.created_at > EXPIRE or client is None:
        error = ("кнопка устарела — попроси агента предложить заново" if client is not None
                 else "календарь не подключён (нет INTEGRATIONS_TOKEN)")
        await _finish(action, PendingAction.Status.FAILED, error=error)
        return action, f"⚠️ Не сделала: {error}.\n\n{body}"
    try:
        result = await client.calendar(action.kind, **action.payload)
    except IntegrationError as exc:
        await _finish(action, PendingAction.Status.FAILED, error=str(exc))
        await _note(action.topic, f"[Бот] Подтверждено кнопкой, но {_what(action)} не получилось: {exc}")
        return action, f"⚠️ Не получилось: {exc}\n\n{body}"
    await _finish(action, PendingAction.Status.DONE, result=result or {})
    event_id = (result or {}).get("id") or action.payload.get("event_id", "")
    await _note(action.topic, f"[Бот] Подтверждено кнопкой: {_what(action)} — сделано (id: {event_id}).")
    link = (result or {}).get("htmlLink")
    return action, f"{DONE[action.kind]}\n\n{body}" + (f"\n\n{link}" if link else "")


def _what(action: PendingAction) -> str:
    first = action.preview.split("\n\n", 1)[-1].split("\n", 1)[0]
    return f"{VERB[action.kind].lower()} событие {first}"


async def _finish(action: PendingAction, status: str, *, result: dict | None = None, error: str = "") -> None:
    action.status, action.result, action.error = status, result or {}, error[:2000]
    await action.asave(update_fields=["status", "result", "error"])


@sync_to_async
def _note(topic: Topic, text: str) -> None:
    """Итог кнопки — в историю темы: в следующем ответе агент знает, что сделано."""
    session, _ = TopicSession.objects.get_or_create(topic=topic, is_active=True)
    SessionMessage.objects.create(session=session, role=SessionMessage.Role.ASSISTANT, text=text,
                                  sent_at=dj_tz.now())
