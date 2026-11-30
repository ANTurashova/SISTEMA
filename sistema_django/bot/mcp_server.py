"""Минимальный MCP-сервер (Streamable HTTP, ответы JSON) внутри процесса бота.

Через него модель вызывает инструменты SISTEMA. Каждый запуск модели получает свой токен
и свой набор инструментов; права проверяет бот, а не модель. Сервер слушает только 127.0.0.1.

Поддерживается ровно то, что нужно клиентам Codex CLI и Claude Code: initialize, ping,
tools/list, tools/call и уведомления. Поток событий (GET, SSE) не нужен — 405.
"""
from __future__ import annotations

import json
import logging
import secrets
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from aiohttp import web

log = logging.getLogger(__name__)

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_BODY = 1_000_000


class ToolError(Exception):
    """Ошибка инструмента: текст уходит модели как результат с isError."""


@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    call: Callable[[dict], Awaitable[str]]


@dataclass
class Grant:
    tools: dict[str, Tool] = field(default_factory=dict)


class McpServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host, self.port = host, port
        self._grants: dict[str, Grant] = {}
        self._runner: web.AppRunner | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/mcp"

    async def start(self) -> None:
        app = web.Application(client_max_size=MAX_BODY)
        app.router.add_route("*", "/mcp", self._handle)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.port)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()

    def grant(self, tools: list[Tool]) -> str:
        token = secrets.token_urlsafe(32)
        self._grants[token] = Grant({t.name: t for t in tools})
        return token

    def revoke(self, token: str) -> None:
        self._grants.pop(token, None)

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        auth = request.headers.get("Authorization", "")
        grant = self._grants.get(auth.removeprefix("Bearer ").strip()) if auth.startswith("Bearer ") else None
        if grant is None:
            return web.json_response({"error": "unauthorized"}, status=401)
        if request.method == "DELETE":
            return web.Response(status=200)
        if request.method != "POST":
            return web.Response(status=405, headers={"Allow": "POST"})
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return web.json_response(_error(None, -32700, "parse error"), status=400)
        batch = body if isinstance(body, list) else [body]
        replies = [r for r in [await self._message(grant, m) for m in batch] if r is not None]
        if not replies:
            return web.Response(status=202)
        return web.json_response(replies if isinstance(body, list) else replies[0])

    async def _message(self, grant: Grant, msg: Any) -> dict | None:
        if not isinstance(msg, dict) or "method" not in msg:
            return None
        mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
        if mid is None:
            return None
        if method == "initialize":
            asked = params.get("protocolVersion")
            return _result(mid, {
                "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "sistema", "version": "1"},
            })
        if method == "ping":
            return _result(mid, {})
        if method == "tools/list":
            return _result(mid, {"tools": [
                {"name": t.name, "description": t.description, "inputSchema": t.schema}
                for t in grant.tools.values()]})
        if method == "tools/call":
            tool = grant.tools.get(params.get("name"))
            if tool is None:
                return _error(mid, -32602, f"нет инструмента {params.get('name')!r}")
            args = params.get("arguments") or {}
            try:
                text, is_error = await tool.call(args if isinstance(args, dict) else {}), False
            except ToolError as exc:
                text, is_error = str(exc), True
            except Exception:
                log.exception("tool %s failed", tool.name)
                text, is_error = "Внутренняя ошибка SISTEMA при вызове инструмента.", True
            return _result(mid, {"content": [{"type": "text", "text": text}], "isError": is_error})
        return _error(mid, -32601, f"метод {method} не поддерживается")


def _result(mid: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}
