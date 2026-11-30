"""API Яндекс Трекера: поиск, карточка с комментариями и переходами, изменения задач.

Изменения (create, update, transition, comment) сюда приходят только после кнопки пользователя:
её проверяет бот. Сервис сам пропускает лишь разрешённые поля, чтобы токен нельзя было использовать
для чего-то ещё (удаление, настройки очередей, доступы).
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping

import requests

API = "https://api.tracker.yandex.net/v3/issues"
ISSUE_KEY = re.compile(r"[A-Z][A-Z0-9_]*-[0-9]+", re.ASCII)
QUEUE_KEY = re.compile(r"[A-Z][A-Z0-9_]*", re.ASCII)
SLUG = re.compile(r"[A-Za-z0-9_.-]{1,64}", re.ASCII)
LOGIN = re.compile(r"[A-Za-z0-9_.@+-]{1,100}", re.ASCII)
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
UNIQUE = re.compile(r"sistema-[0-9]{1,20}", re.ASCII)
FIELDS = "key,summary,status,assignee,priority,deadline,updatedAt"
DETAIL_FIELDS = FIELDS + ",description,queue,type,createdBy,createdAt,tags,followers,version"
MAX_FOLLOWERS = 20
MY_OPEN = 'Assignee: me() Resolution: empty() "Sort by": Updated DESC'
MAX_SUMMARY, MAX_TEXT = 255, 20000
MAX_COMMENTS, COMMENT_PAGES, MAX_COMMENT = 50, 10, 3000


class TrackerError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _display(value) -> str | None:
    if isinstance(value, dict):
        value = value.get("display") or value.get("key")
    return value[:500] if isinstance(value, str) else None


def _issue(data, *, detail: bool = False) -> dict:
    key = data.get("key") if isinstance(data, dict) else None
    if not isinstance(key, str) or not ISSUE_KEY.fullmatch(key):
        raise TrackerError("Трекер вернул задачу без корректного ключа.", 502)
    result = {"key": key, "url": f"https://tracker.yandex.ru/{key}"}
    names = ("summary", "status", "assignee", "priority", "deadline", "updatedAt")
    if detail:
        names += ("queue", "type", "createdBy", "createdAt")
    for field in names:
        value = _display(data.get(field))
        if value:
            result[field] = value
    if detail:
        if isinstance(data.get("description"), str):
            result["description"] = data["description"][:MAX_TEXT]
        if isinstance(data.get("tags"), list):
            result["tags"] = [t for t in data["tags"] if isinstance(t, str)][:50]
        if isinstance(data.get("followers"), list):
            result["followers"] = [n for n in map(_display, data["followers"]) if n][:50]
        if type(data.get("version")) is int:
            result["version"] = data["version"]
    return result


def _error_detail(resp) -> str:
    """Причина отказа от самого Трекера: {"errorMessages": [...], "errors": {"поле": "текст"}}."""
    try:
        data = resp.json()
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    parts = [m for m in data.get("errorMessages") or [] if isinstance(m, str)]
    errors = data.get("errors")
    if isinstance(errors, dict):
        parts += [f"{k}: {v}" for k, v in errors.items() if isinstance(k, str) and isinstance(v, str)]
    return "; ".join(parts)[:1000]


def _key(value) -> str:
    key = value.strip().upper() if isinstance(value, str) else ""
    if len(key) > 100 or not ISSUE_KEY.fullmatch(key):
        raise TrackerError("Укажи ключ задачи, например WORK-123.")
    return key


def _text(body: dict, name: str, limit: int, *, required: bool = False) -> str | None:
    value = body.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise TrackerError(f"{name}: непустая строка не длиннее {limit} символов.")
    return value.strip()


def _match(body: dict, name: str, pattern: re.Pattern, *, clearable: bool = False):
    """Значение поля по шаблону; None — не трогать; "" (если clearable) — очистить поле."""
    value = body.get(name)
    if value is None:
        return None
    if clearable and value == "":
        return ""
    if not isinstance(value, str) or not pattern.fullmatch(value.strip()):
        raise TrackerError(f"{name}: недопустимое значение.")
    return value.strip()


def _logins(value, name: str) -> list[str]:
    """Непустой список логинов без повторов."""
    if (not isinstance(value, list) or not 1 <= len(value) <= MAX_FOLLOWERS
            or not all(isinstance(v, str) and LOGIN.fullmatch(v.strip()) for v in value)):
        raise TrackerError(f"{name}: список логинов (от 1 до {MAX_FOLLOWERS}).")
    return list(dict.fromkeys(v.strip() for v in value))


def _only(body: dict, allowed: set[str]) -> None:
    extra = set(body) - allowed
    if extra:
        raise TrackerError(f"Недопустимые поля: {', '.join(sorted(extra))}.")


class YandexTracker:
    def __init__(self, token: str, org_header: str, org_id: str) -> None:
        self.headers = {"Authorization": f"OAuth {token}", org_header: org_id}

    def _request(self, method: str, path: str, **kwargs) -> tuple[object, Mapping[str, str]]:
        url = f"{API}/{path}" if path else API
        try:
            resp = requests.request(method, url, headers=self.headers,
                                    timeout=(5, 20), allow_redirects=False, **kwargs)
        except requests.RequestException:
            raise TrackerError("Не удалось связаться с Яндекс Трекером.", 502) from None
        if resp.status_code not in (200, 201):
            errors = {
                400: "Трекер отклонил запрос.",
                401: "Трекер не принял OAuth-токен. Проверь, что он действителен.",
                403: "Трекер не дал доступ. Проверь организацию, разрешения tracker:read и "
                     "tracker:write у токена и права аккаунта в очереди.",
                404: "Задача, очередь или переход не найдены, или к ним нет доступа.",
                409: "Задача изменилась с момента предложения. Попроси агента предложить заново.",
                422: "Трекер не принял фильтр или значения полей.",
                429: "Трекер ограничил частоту запросов. Попробуй позже.",
            }
            status = resp.status_code
            message = errors.get(status, f"Трекер ответил HTTP {status}.")
            detail = _error_detail(resp)
            raise TrackerError(f"{message} Ответ Трекера: {detail}" if detail else message,
                               status if status in errors else 502)
        try:
            return resp.json(), resp.headers
        except ValueError:
            raise TrackerError("Трекер вернул не JSON.", 502) from None

    def search(self, body: dict) -> dict:
        query, page, limit = body.get("query", ""), body.get("page", 1), body.get("limit", 10)
        if not isinstance(query, str) or len(query) > 2000:
            raise TrackerError("Фильтр должен быть строкой не длиннее 2000 символов.")
        if type(page) is not int or not 1 <= page <= 1000 or type(limit) is not int or not 1 <= limit <= 25:
            raise TrackerError("Номер страницы — от 1 до 1000, размер страницы — от 1 до 25.")
        criteria = {"query": query.strip() or MY_OPEN}
        data, headers = self._request("POST", "_search", json=criteria,
                                      params={"page": page, "perPage": limit, "fields": FIELDS})
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise TrackerError("Неожиданный ответ поиска Трекера.", 502)
        result = {"page": page, "issues": [_issue(row) for row in data[:limit]]}
        for header, field in (("X-Total-Pages", "total_pages"), ("X-Total-Count", "total_count")):
            value = headers.get(header, "")
            if value.isascii() and value.isdigit() and len(value) <= 10:
                result[field] = int(value)
        return result

    def get(self, body: dict) -> dict:
        """Карточка задачи: поля, описание, последние комментарии и доступные переходы статуса."""
        key = _key(body.get("key"))
        data, _ = self._request("GET", key, params={"fields": DETAIL_FIELDS})
        issue = _issue(data, detail=True)
        comments = self._comments(key)
        issue["comments_total"] = len(comments)
        if len(comments) > MAX_COMMENTS:
            issue["comments_note"] = f"показаны последние {MAX_COMMENTS} комментариев из {len(comments)}"
        issue["comments"] = comments[-MAX_COMMENTS:]
        issue["transitions"] = self._transitions(key)
        return issue

    def _comments(self, key: str) -> list[dict]:
        """Все комментарии (до COMMENT_PAGES страниц по 100), от старых к новым."""
        result, after = [], None
        for _ in range(COMMENT_PAGES):
            params = {"perPage": 100, **({"id": after} if after is not None else {})}
            data, _ = self._request("GET", f"{key}/comments", params=params)
            if not isinstance(data, list):
                raise TrackerError("Неожиданный ответ Трекера при чтении комментариев.", 502)
            for row in data:
                if not isinstance(row, dict):
                    continue
                text = row.get("text") if isinstance(row.get("text"), str) else ""
                item = {"author": _display(row.get("createdBy")) or "?",
                        "createdAt": _display(row.get("createdAt")) or "",
                        "text": text[:MAX_COMMENT]}
                if len(text) > MAX_COMMENT:
                    item["text_truncated"] = True
                if row.get("updatedAt") and row.get("updatedAt") != row.get("createdAt"):
                    item["edited"] = True
                result.append(item)
            last = data[-1].get("id") if data and isinstance(data[-1], dict) else None
            if len(data) < 100 or type(last) is not int:
                break
            after = last
        return result

    def _transitions(self, key: str) -> list[dict]:
        data, _ = self._request("GET", f"{key}/transitions")
        if not isinstance(data, list):
            return []
        return [{"id": row["id"], "name": _display(row.get("display")) or row["id"],
                 "to": _display(row.get("to")) or ""}
                for row in data if isinstance(row, dict) and isinstance(row.get("id"), str)]

    def create(self, body: dict) -> dict:
        _only(body, {"queue", "summary", "description", "type", "priority", "assignee", "deadline",
                     "followers", "parent", "unique"})
        issue = {"queue": _match(body, "queue", QUEUE_KEY),
                 "summary": _text(body, "summary", MAX_SUMMARY, required=True)}
        if not issue["queue"]:
            raise TrackerError("Не указана очередь (ключ, например WORK).")
        if _text(body, "description", MAX_TEXT):
            issue["description"] = _text(body, "description", MAX_TEXT)
        for name, pattern in (("type", SLUG), ("priority", SLUG), ("assignee", LOGIN), ("deadline", DATE),
                              ("parent", ISSUE_KEY), ("unique", UNIQUE)):
            value = _match(body, name, pattern)
            if value:
                issue[name] = value
        if body.get("followers") is not None:
            issue["followers"] = _logins(body["followers"], "followers")
        data, _ = self._request("POST", "", json=issue)
        return _issue(data)

    def update(self, body: dict) -> dict:
        _only(body, {"key", "fields", "version"})
        key, fields, version = _key(body.get("key")), body.get("fields"), body.get("version")
        if not isinstance(fields, dict) or not fields:
            raise TrackerError("Нечего менять.")
        _only(fields, {"summary", "description", "priority", "assignee", "deadline", "followers"})
        patch = {}
        if "summary" in fields:
            patch["summary"] = _text(fields, "summary", MAX_SUMMARY, required=True)
        if "description" in fields:
            value = fields["description"]
            if not isinstance(value, str) or len(value) > MAX_TEXT:
                raise TrackerError(f"description: строка не длиннее {MAX_TEXT} символов.")
            patch["description"] = value
        if "priority" in fields:
            patch["priority"] = _match(fields, "priority", SLUG)
        for name, pattern in (("assignee", LOGIN), ("deadline", DATE)):
            if name in fields:
                patch[name] = _match(fields, name, pattern, clearable=True) or None
        if "followers" in fields:
            ops = fields["followers"]
            if not isinstance(ops, dict) or not ops:
                raise TrackerError("followers: {\"add\": [логины], \"remove\": [логины]}.")
            _only(ops, {"add", "remove"})
            patch["followers"] = {op: _logins(value, f"followers.{op}") for op, value in ops.items()}
        params = {"version": version} if type(version) is int else {}
        data, _ = self._request("PATCH", key, json=patch, params=params)
        return _issue(data)

    def transition(self, body: dict) -> dict:
        _only(body, {"key", "transition", "comment", "resolution"})
        key, transition = _key(body.get("key")), _match(body, "transition", SLUG)
        if not transition:
            raise TrackerError("Не указан переход.")
        extra = {"comment": _text(body, "comment", MAX_TEXT), "resolution": _match(body, "resolution", SLUG)}
        self._request("POST", f"{key}/transitions/{transition}/_execute",
                      json={k: v for k, v in extra.items() if v})
        data, _ = self._request("GET", key, params={"fields": FIELDS})
        return _issue(data)

    def comment(self, body: dict) -> dict:
        _only(body, {"key", "text"})
        key = _key(body.get("key"))
        data, _ = self._request("POST", f"{key}/comments", json={"text": _text(body, "text", MAX_TEXT, required=True)})
        result = {"key": key, "url": f"https://tracker.yandex.ru/{key}"}
        if isinstance(data, dict) and type(data.get("id")) is int:
            result["comment_id"] = data["id"]
        return result

    ACTIONS = ("search", "get", "create", "update", "transition", "comment")

    def call(self, action: str, body: dict):
        if action not in self.ACTIONS:
            raise TrackerError("нет такого адреса", 404)
        return getattr(self, action)(body)


def load_tracker() -> tuple[YandexTracker | None, str]:
    token = os.environ.get("YANDEX_TRACKER_OAUTH_TOKEN", "").strip()
    org = os.environ.get("YANDEX_TRACKER_ORG_ID", "").strip()
    cloud_org = os.environ.get("YANDEX_TRACKER_CLOUD_ORG_ID", "").strip()
    if not token:
        return None, "не указан YANDEX_TRACKER_OAUTH_TOKEN в sistema_secrets/integrations.env"
    if bool(org) == bool(cloud_org):
        return None, "укажи ровно один из YANDEX_TRACKER_ORG_ID и YANDEX_TRACKER_CLOUD_ORG_ID"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", org or cloud_org) or not re.fullmatch(r"[!-~]+", token):
        return None, "проверь формат токена и идентификатора организации Трекера"
    return YandexTracker(token, "X-Org-ID" if org else "X-Cloud-Org-ID", org or cloud_org), ""
