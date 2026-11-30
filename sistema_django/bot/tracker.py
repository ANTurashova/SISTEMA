"""Яндекс Трекер для одной негостевой темы (settings.yaml: integrations.tracker).

- Искать задачи и читать карточку с комментариями агент может сразу.
- Создать задачу, изменить поля, сменить статус, написать комментарий агент только предлагает:
  бот показывает пользователю, что именно уйдёт в Трекер, с кнопками, и запрос идёт лишь после
  его нажатия (decide).
- Другие агенты обращаются к агенту Трекера как к обычному агенту: на вопрос (ask) он только
  читает Трекер, поручение (send) выполняет в своей теме, как сообщение пользователя, —
  изменения и тогда только через кнопку.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

from django.utils import timezone as dj_tz

from core.spheres.models import Sphere, Topic
from sistema_django.config import Settings

from .calendar import EXPIRE, _finish, _note
from .integrations.client import IntegrationError, IntegrationsClient
from .integrations.models import PendingAction
from .mcp_server import Tool, ToolError

SERVICE = "tracker"
VERB = {"create": "Создать", "update": "Изменить", "transition": "Сменить статус", "comment": "Отправить"}
HEAD = {"create": "📋 Создать задачу в Трекере?", "update": "✏️ Изменить задачу в Трекере?",
        "transition": "🔀 Сменить статус задачи?", "comment": "💬 Написать комментарий в задаче?"}
DONE = {"create": "✅ Задача создана", "update": "✅ Задача изменена", "transition": "✅ Статус изменён",
        "comment": "✅ Комментарий отправлен"}
MAX_TEXT = 3000
MAX_SUMMARY = 255
MAX_FOLLOWERS = 20
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

Propose = Callable[[Topic, str, str, dict], Awaitable[None]]


def is_tracker_topic(settings: Settings, topic: Topic) -> bool:
    cfg = settings.integrations.tracker
    return (cfg.enabled and topic.sphere.kind == Sphere.Kind.SPHERE
            and f"{topic.sphere.slug}/{topic.slug}" == cfg.topic)


def _str(args: dict, name: str, limit: int, *, required: bool = False) -> str | None:
    value = args.get(name)
    if value is None or (isinstance(value, str) and not value.strip() and not required):
        if required:
            raise ToolError(f"Не указано {name}.")
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ToolError(f"{name}: строка до {limit} символов.")
    return value.strip()


def _logins(args: dict, name: str) -> list[str]:
    """Список логинов без повторов; не указан или пустой — []."""
    value = args.get(name)
    if value is None:
        return []
    if (not isinstance(value, list) or len(value) > MAX_FOLLOWERS
            or not all(isinstance(v, str) and v.strip() and len(v) <= 100 for v in value)):
        raise ToolError(f"{name}: список логинов (до {MAX_FOLLOWERS}).")
    return list(dict.fromkeys(v.strip() for v in value))


_TIME_KEYS = {"createdAt", "updatedAt"}


def local_times(value, tz: ZoneInfo):
    """Время Трекера (UTC, «2026-11-20T10:00:00.000+0000») — в местное время пользователя: «2026-11-20 13:00 MSK»."""
    if isinstance(value, list):
        return [local_times(v, tz) for v in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for k, v in value.items():
        if k in _TIME_KEYS and isinstance(v, str):
            try:
                moment = datetime.fromisoformat(v).astimezone(tz)
                v = f"{moment:%Y-%m-%d %H:%M} {moment:%Z}"
            except ValueError:
                pass
        result[k] = local_times(v, tz)
    return result


def _issue_line(issue: dict) -> str:
    return f"{issue.get('key')} «{issue.get('summary') or 'без названия'}»"


def tools_for(client: IntegrationsClient, topic: Topic, step: Callable[[str], None],
              propose: Propose, *, write: bool, tz_name: str) -> list[Tool]:
    """write=False — только поиск и чтение (агента Трекера спросил другой агент через ask)."""
    tz = ZoneInfo(tz_name)

    async def call(action: str, args: dict):
        if not await Topic.objects.filter(pk=topic.pk, sphere__guest_name="").aexists():
            raise ToolError("В этой теме больше нет доступа к Яндекс Трекеру.")
        try:
            return await client.tracker(action, **args)
        except IntegrationError as exc:
            raise ToolError(f"Трекер: {exc}") from None

    async def offer(kind: str, lines: list[str], payload: dict) -> str:
        await propose(topic, kind, HEAD[kind] + "\n\n" + "\n".join(lines), payload)
        return (f"Предложение показано пользователю с кнопкой «{VERB[kind]}». В Трекере изменение появится "
                "только после его нажатия: не пиши, что уже сделано, — скажи, что ждёшь подтверждения.")

    async def search(args: dict) -> str:
        step("📋 ищу задачи в Трекере")
        found = await call("search", {k: args[k] for k in ("query", "page", "limit") if k in args})
        return json.dumps(local_times(found, tz), ensure_ascii=False)

    async def get(args: dict) -> str:
        step(f"📋 читаю {str(args.get('key', ''))[:30]}")
        return json.dumps(local_times(await call("get", {"key": args.get("key")}), tz), ensure_ascii=False)

    async def create(args: dict) -> str:
        queue = _str(args, "queue", 50, required=True).upper()
        payload = {"queue": queue, "summary": _str(args, "summary", MAX_SUMMARY, required=True)}
        lines = [f"Очередь: {queue}", f"Название: {payload['summary']}"]
        for name, label in (("type", "Тип"), ("priority", "Приоритет"), ("assignee", "Исполнитель"),
                            ("deadline", "Срок"), ("parent", "Родительская задача")):
            value = _str(args, name, 100)
            if value:
                payload[name] = value.upper() if name == "parent" else value
                lines.append(f"{label}: {payload[name]}")
        if payload.get("deadline") and not _DATE.fullmatch(payload["deadline"]):
            raise ToolError("deadline: ГГГГ-ММ-ДД.")
        followers = _logins(args, "followers")
        if followers:
            payload["followers"] = followers
            lines.append(f"Наблюдатели: {', '.join(followers)}")
        description = _str(args, "description", MAX_TEXT)
        if description:
            payload["description"] = description
            lines += ["", "Описание:", description]
        step(f"📋 предлагаю задачу в {queue}")
        return await offer("create", lines, payload)

    async def update(args: dict) -> str:
        old = await call("get", {"key": args.get("key")})
        fields, lines = {}, [_issue_line(old), old["url"], ""]
        for name, label in (("summary", "Название"), ("priority", "Приоритет"), ("assignee", "Исполнитель"),
                            ("deadline", "Срок")):
            value = args.get(name)
            if value is None:
                continue
            if not isinstance(value, str) or len(value) > (MAX_SUMMARY if name == "summary" else 100):
                raise ToolError(f"{name}: строка.")
            value = value.strip()
            if name in ("summary", "priority") and not value:
                raise ToolError(f"{name}: не может быть пустым.")
            if name == "deadline" and value and not _DATE.fullmatch(value):
                raise ToolError("deadline: ГГГГ-ММ-ДД или пустая строка, чтобы убрать срок.")
            fields[name] = value
            lines.append(f"{label}: {old.get(name) or '—'} → {value or '— (убрать)'}")
        followers = {op: _logins(args, f"followers_{op}") for op in ("add", "remove")}
        followers = {op: logins for op, logins in followers.items() if logins}
        if followers:
            fields["followers"] = followers
            lines.append(f"Наблюдатели сейчас: {', '.join(old.get('followers') or []) or '—'}")
            if followers.get("add"):
                lines.append(f"Добавить наблюдателей: {', '.join(followers['add'])}")
            if followers.get("remove"):
                lines.append(f"Убрать наблюдателей: {', '.join(followers['remove'])}")
        description = args.get("description")
        if description is not None:
            if not isinstance(description, str) or len(description) > MAX_TEXT:
                raise ToolError(f"description: строка до {MAX_TEXT} символов.")
            fields["description"] = description
            lines += ["", "Новое описание (заменит текущее целиком):", description or "— (пусто)"]
        if not fields:
            raise ToolError("Нечего менять: укажи, что изменить.")
        payload = {"key": old["key"], "fields": fields}
        if "version" in old:
            payload["version"] = old["version"]
        step(f"📋 предлагаю изменить {old['key']}")
        return await offer("update", lines, payload)

    async def transition(args: dict) -> str:
        old = await call("get", {"key": args.get("key")})
        wanted = _str(args, "transition", 100, required=True)
        chosen = next((t for t in old.get("transitions", []) if wanted in (t["id"], t["name"])), None)
        if chosen is None:
            names = ", ".join(f"{t['id']} («{t['name']}» → {t['to']})" for t in old.get("transitions", []))
            raise ToolError(f"Нет такого перехода. Доступные: {names or 'никаких'}.")
        payload = {"key": old["key"], "transition": chosen["id"]}
        lines = [_issue_line(old), old["url"], "", f"Статус: {old.get('status') or '?'} → {chosen['to'] or chosen['name']}"]
        resolution = _str(args, "resolution", 64)
        if resolution:
            payload["resolution"] = resolution
            lines.append(f"Резолюция: {resolution}")
        comment = _str(args, "comment", MAX_TEXT)
        if comment:
            payload["comment"] = comment
            lines += ["", "Комментарий:", comment]
        step(f"📋 предлагаю сменить статус {old['key']}")
        return await offer("transition", lines, payload)

    async def comment(args: dict) -> str:
        old = await call("get", {"key": args.get("key")})
        text = _str(args, "text", MAX_TEXT, required=True)
        step(f"📋 предлагаю комментарий в {old['key']}")
        return await offer("comment", [_issue_line(old), old["url"], "", text], {"key": old["key"], "text": text})

    key_prop = {"type": "string", "description": "ключ задачи, например WORK-123"}
    text_prop = {"type": "string", "maxLength": MAX_TEXT}
    logins_prop = {"type": "array", "items": {"type": "string"}, "maxItems": MAX_FOLLOWERS}
    tools = [
        Tool("tracker_search", "Найти задачи. Без фильтра — незакрытые задачи пользователя, сначала недавно "
             "изменённые. Для других подборок (в том числе закрытых) используй язык запросов Яндекс Трекера.",
             {"type": "object", "properties": {
                 "query": {"type": "string", "maxLength": 2000,
                           "description": "фильтр Трекера, например: Assignee: me() Queue: WORK Resolution: empty()"},
                 "page": {"type": "integer", "minimum": 1, "maximum": 1000},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 25}}}, search),
        Tool("tracker_get", "Карточка задачи: поля, описание, комментарии (от старых к новым, последние 50) "
             "и доступные переходы статуса.",
             {"type": "object", "properties": {"key": key_prop}, "required": ["key"]}, get),
    ]
    if not write:
        return tools
    return tools + [
        Tool("tracker_create", "Предложить пользователю создать задачу. Создастся после его кнопки.",
             {"type": "object", "properties": {
                 "queue": {"type": "string", "description": "ключ очереди, например WORK"},
                 "summary": {"type": "string", "maxLength": MAX_SUMMARY},
                 "description": text_prop,
                 "type": {"type": "string", "description": "ключ типа: task, bug…"},
                 "priority": {"type": "string", "description": "ключ приоритета: normal, critical…"},
                 "assignee": {"type": "string", "description": "логин исполнителя"},
                 "followers": {**logins_prop, "description": "логины наблюдателей"},
                 "deadline": {"type": "string", "description": "ГГГГ-ММ-ДД"},
                 "parent": {"type": "string", "description": "ключ родительской задачи"}},
              "required": ["queue", "summary"]}, create),
        Tool("tracker_update", "Предложить пользователю изменить поля задачи (только то, что меняется). "
             "Изменится после её кнопки. Статус так не меняется — для него tracker_transition.",
             {"type": "object", "properties": {
                 "key": key_prop, "summary": {"type": "string", "maxLength": MAX_SUMMARY},
                 "description": {**text_prop, "description": "новое описание целиком"},
                 "priority": {"type": "string"},
                 "assignee": {"type": "string", "description": "логин; пустая строка — снять исполнителя"},
                 "followers_add": {**logins_prop, "description": "логины, которых добавить в наблюдатели"},
                 "followers_remove": {**logins_prop, "description": "логины, которых убрать из наблюдателей"},
                 "deadline": {"type": "string", "description": "ГГГГ-ММ-ДД; пустая строка — убрать срок"}},
              "required": ["key"]}, update),
        Tool("tracker_transition", "Предложить пользователю сменить статус задачи по одному из переходов из "
             "tracker_get. Сменится после её кнопки.",
             {"type": "object", "properties": {
                 "key": key_prop,
                 "transition": {"type": "string", "description": "id перехода из tracker_get"},
                 "resolution": {"type": "string", "description": "резолюция, если переход её требует: fixed…"},
                 "comment": {**text_prop, "description": "комментарий к переходу (необязательно)"}},
              "required": ["key", "transition"]}, transition),
        Tool("tracker_comment", "Предложить пользователю комментарий в задаче. Отправится после его кнопки.",
             {"type": "object", "properties": {"key": key_prop, "text": text_prop},
              "required": ["key", "text"]}, comment),
    ]


async def decide(client: IntegrationsClient | None, action_id: int, approve: bool) -> tuple[PendingAction | None, str]:
    """Нажатие кнопки под предложением. Возвращает действие и новый текст ("" — уже решено раньше)."""
    action = await PendingAction.objects.select_related("topic__sphere").filter(pk=action_id, service=SERVICE).afirst()
    if action is None:
        return None, ""
    now = dj_tz.now()
    new_status = PendingAction.Status.RUNNING if approve else PendingAction.Status.CANCELLED
    claimed = await PendingAction.objects.filter(pk=action_id, status=PendingAction.Status.PENDING).aupdate(
        status=new_status, decided_at=now)
    if not claimed:
        return action, ""
    body = action.preview.split("\n\n", 1)[-1]
    what = f"{VERB[action.kind].lower()} — {body.splitlines()[0] if body else ''}"
    if not approve:
        await _note(action.topic, f"[Бот] Нажата кнопка «Не надо» в Трекере: {what} — не выполнено.")
        return action, f"✖️ Не стала: {VERB[action.kind].lower()}\n\n{body}"
    if now - action.created_at > EXPIRE or client is None:
        error = ("кнопка устарела — попроси агента предложить заново" if client is not None
                 else "Трекер не подключён (нет INTEGRATIONS_TOKEN)")
        await _finish(action, PendingAction.Status.FAILED, error=error)
        return action, f"⚠️ Не сделала: {error}.\n\n{body}"
    payload = dict(action.payload)
    if action.kind == PendingAction.Kind.CREATE:
        payload["unique"] = f"sistema-{action.pk}"
    try:
        result = await client.tracker(action.kind, **payload)
    except IntegrationError as exc:
        await _finish(action, PendingAction.Status.FAILED, error=str(exc))
        await _note(action.topic, f"[Бот] В Трекере подтверждено «{what}», но не получилось: {exc}")
        return action, f"⚠️ Не получилось: {exc}\n\n{body}"
    result = result if isinstance(result, dict) else {}
    await _finish(action, PendingAction.Status.DONE, result=result)
    key = result.get("key") or payload.get("key", "")
    await _note(action.topic, f"[Бот] Подтверждено кнопкой в Трекере: {what} — сделано ({key}).")
    link = result.get("url")
    return action, f"{DONE[action.kind]}{' ' + key if key else ''}\n\n{body}" + (f"\n\n{link}" if link and link not in body else "")
