"""Шаги работы модели для статусного сообщения: «📖 читаю aptechka.md», «🌐 ищу в интернете…».

Адаптеры разбирают поток событий Codex и Claude и сообщают шаги через ModelRequest.on_step.
Вопросы и поручения другим агентам (инструменты SISTEMA) описывает сам бот — он знает,
к какому агенту обращаются (bot/agent_tools.py), поэтому здесь они пропускаются.
"""
from __future__ import annotations

import re
import shlex
from pathlib import PurePosixPath
from urllib.parse import urlparse

from .base import MCP_SERVER_NAME

MAX_STEP = 90
COMMON_NAMES = {"agent.md", "sphere.md", "status.md", "profile.md"}

_READ = {"cat", "head", "tail", "sed", "nl", "less", "more", "wc", "jq", "awk", "column", "file", "stat"}
_SEARCH = {"ls", "find", "rg", "grep", "tree", "fd", "du"}
_WRITE = {"cp", "mv", "mkdir", "rm", "touch", "tee", "rmdir", "ln", "chmod"}
_NET = {"curl", "wget"}
_CODE = {"python", "python3", "node", "bash", "sh"}
_WRAPPER = re.compile(r"^\S*(ba)?sh\s+-l?c\s+(?P<q>['\"])(?P<cmd>.*)(?P=q)\s*$", re.S)


def short(text: str, limit: int = MAX_STEP) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def file_label(path: str) -> str:
    p = PurePosixPath(path)
    if p.name in COMMON_NAMES and p.parent.name:
        return f"{p.parent.name}/{p.name}"
    return p.name or path


def commentary(text: str) -> str | None:
    """Промежуточная реплика модели («Сначала посмотрю аптечку»): первая строка без разметки."""
    line = next((s.strip() for s in text.splitlines() if s.strip()), "")
    line = line.replace("**", "").replace("`", "").lstrip("#>-* ").strip()
    if not line or line.startswith("```"):
        return None
    return "💭 " + short(line)


def command(cmd: str) -> str:
    """Команда терминала — по смыслу: читаю файл, ищу в файлах, считаю, скачиваю…"""
    match = _WRAPPER.match(cmd.strip())
    if match:
        cmd = match.group("cmd")
    words: list[str] = []
    for part in re.split(r"\s*(?:&&|\|\||;|\||\n)\s*", cmd.strip()):
        try:
            words = shlex.split(part)
        except ValueError:
            words = part.split()
        while words and (words[0] in ("sudo", "env") or "=" in words[0]):
            words = words[1:]
        if words and words[0] not in ("cd", "set", "export"):
            break
        words = []
    if not words:
        return "⚙️ выполняю команду"
    prog = PurePosixPath(words[0]).name
    files = [w for w in words[1:] if not w.startswith("-") and "." in PurePosixPath(w).name]
    if prog in _READ:
        return "📖 читаю " + ", ".join(file_label(f) for f in files[:3]) if files else "📖 читаю файлы"
    if prog in _SEARCH:
        return "🔍 ищу в файлах"
    if prog in _WRITE or re.search(r"(?<![<>&\d])>{1,2}\s*[\w./~-]", cmd):
        return "✏️ меняю файлы"
    if prog in _NET:
        host = next((urlparse(w).hostname for w in words[1:] if w.startswith("http")), None)
        return f"🌐 скачиваю с {host}" if host else "🌐 скачиваю"
    if prog in _CODE:
        return "⚙️ считаю и обрабатываю данные"
    return "⚙️ выполняю команду " + short(prog, 30)


def claude_tool(name: str, args: dict) -> str | None:
    """Вызов инструмента Claude Code -> шаг (None — не показывать)."""
    path = str(args.get("file_path") or args.get("notebook_path") or "")
    if name == "Read":
        return "📖 читаю " + file_label(path) if path else "📖 читаю файл"
    if name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        return "✏️ записываю " + file_label(path) if path else "✏️ записываю файл"
    if name == "Bash":
        return command(str(args.get("command") or ""))
    if name in ("Grep", "Glob", "LS"):
        return "🔍 ищу в файлах"
    if name == "WebSearch":
        query = str(args.get("query") or "")
        return "🌐 ищу в интернете: " + short(query, 60) if query else "🌐 ищу в интернете"
    if name == "WebFetch":
        host = urlparse(str(args.get("url") or "")).hostname
        return f"🌐 открываю {host}" if host else "🌐 открываю страницу"
    if name.startswith(f"mcp__{MCP_SERVER_NAME}__") or name in ("TodoWrite", "ToolSearch"):
        return None
    return "🛠 " + short(name.removeprefix("mcp__"), 40)


CODEX_ACTIONS = {"command_execution", "file_change", "web_search", "mcp_tool_call"}


def codex_item(item: dict, started: bool) -> str | None:
    """Элемент потока Codex (item.started / item.completed) -> шаг (None — не показывать)."""
    kind = item.get("type")
    if kind == "command_execution" and started:
        return command(str(item.get("command") or ""))
    if kind == "file_change" and started:
        names = [file_label(c.get("path", "")) for c in item.get("changes") or [] if isinstance(c, dict)]
        return "✏️ записываю " + ", ".join(names[:3]) if names else "✏️ записываю файлы"
    if kind == "web_search":
        query = str(item.get("query") or (item.get("action") or {}).get("query") or "")
        if started:
            return None
        return "🌐 ищу в интернете: " + short(query, 60) if query else "🌐 ищу в интернете"
    if kind == "mcp_tool_call" and started and item.get("server") != MCP_SERVER_NAME:
        return "🛠 " + short(str(item.get("tool") or "инструмент"), 40)
    return None
