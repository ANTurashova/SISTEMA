"""Адаптер Claude Code CLI: Claude по подписке claude.ai (вход — scripts/claude_login.sh).

Как и у Codex, один запуск = один процесс `claude -p`, без сохранения сессии: историю, память и
системный промпт собирает SISTEMA. Ограничения те же, что у Codex:
- встроенные файловые инструменты пишут только в рабочую папку и разрешённые папки (sandbox);
- команды модели выполняются в «коробке» (bubblewrap): запись — только туда же, секреты SISTEMA
  (.env, settings.yaml, входы Codex/Claude, база) не читаются; интернет — по настройке network;
- вопросы «разрешить?» некому задать, поэтому всё, что не разрешено заранее, запрещается.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path

from sistema_django import paths

from . import errors, steps
from .base import MCP_SERVER_NAME, MCP_TOOL_TIMEOUT_SEC, ModelError, ModelRequest, ModelResult, Usage
from .cli import CliAdapter

CLEAN_ENV = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
             "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1"}
CLAUDE_BIN_DIR = "/opt/claude-bin"
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
               ".webp": "image/webp", ".gif": "image/gif"}


def secret_paths() -> list[str]:
    data = paths.data_dir()
    return [str(data / name) for name in (".env", "settings.yaml", "codex", "claude", "postgres")]


def build_settings(req: ModelRequest) -> dict:
    """Настройки Claude Code на один запуск (передаются через --settings)."""
    closed = secret_paths() + [str(d) for d in req.deny_dirs]
    deny = [f"Read(/{p})" for p in closed] + [f"Read(/{p}/**)" for p in closed]
    deny.append("Read(//proc/**)")
    allow = [f"Read(/{d}/**)" for d in req.read_dirs]
    settings: dict = {
        "permissions": {"allow": allow, "deny": deny, "denyInsteadOfPrompting": True},
        "includeCoAuthoredBy": False,
    }
    if req.write:
        if req.network:
            network: dict = {"allowedDomains": ["*"]}
        else:
            network = {"strictAllowlist": True}
        settings["sandbox"] = {
            "enabled": True,
            "failIfUnavailable": True,
            "enableWeakerNestedSandbox": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "filesystem": {"denyRead": closed},
            "network": network,
        }
    return settings


class ClaudeAdapter(CliAdapter):
    errors = errors.CLAUDE

    def command(self, req: ModelRequest) -> list[str]:
        settings_file = req.tmp_dir / "claude-settings.json"
        settings_file.write_text(json.dumps(build_settings(req)), encoding="utf-8")
        tools = ["Read", "Glob", "Grep"]
        allowed = []
        if req.write:
            tools = ["Bash", "Read", "Edit", "Write", "Glob", "Grep"]
            allowed = ["Bash"]
        if req.web_search:
            tools += ["WebSearch", "WebFetch"]
            allowed += ["WebSearch", "WebFetch"]
        args = [
            self.binary, "-p",
            "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--model", req.model, "--effort", req.reasoning_effort,
            "--system-prompt-file", str(req.tmp_dir / "system.md"),
            "--settings", str(settings_file),
            "--setting-sources", "",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--permission-mode", "acceptEdits" if req.write else "default",
            "--permission-prompts", "none",
            "--tools", ",".join(tools),
        ]
        if req.mcp_url:
            mcp_file = req.tmp_dir / "claude-mcp.json"
            mcp_file.write_text(json.dumps({"mcpServers": {MCP_SERVER_NAME: {
                "type": "http", "url": req.mcp_url,
                "headers": {"Authorization": f"Bearer {req.mcp_token}"}}}}), encoding="utf-8")
            mcp_file.chmod(0o600)
            args += ["--mcp-config", str(mcp_file)]
            allowed += [f"mcp__{MCP_SERVER_NAME}__{name}" for name in req.mcp_tools]
        if allowed:
            args += ["--allowedTools", *allowed]
        if req.write:
            for folder in req.extra_dirs:
                args += ["--add-dir", str(folder)]
        return args

    def stdin(self, req: ModelRequest) -> bytes:
        content: list[dict] = []
        for image in req.images:
            media_type = IMAGE_TYPES.get(Path(image).suffix.lower(), "image/jpeg")
            data = base64.b64encode(Path(image).read_bytes()).decode("ascii")
            content.append({"type": "image",
                            "source": {"type": "base64", "media_type": media_type, "data": data}})
        content.append({"type": "text", "text": req.prompt})
        message = {"type": "user", "message": {"role": "user", "content": content}}
        return (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")

    def env(self, req: ModelRequest) -> dict[str, str]:
        return {**CLEAN_ENV, "MCP_TOOL_TIMEOUT": str(MCP_TOOL_TIMEOUT_SEC * 1000),
                "PATH": f"{CLAUDE_BIN_DIR}:{req.env.get('PATH') or os.environ.get('PATH', '')}"}

    def exit_error(self, code: int, stderr: str) -> ModelError:
        return ModelError(self.classify(stderr), f"exit={code} {stderr}".strip())

    async def consume(self, proc: asyncio.subprocess.Process, result: ModelResult, req: ModelRequest) -> None:
        last_text = pending = ""
        async for event in self.events(proc):
            etype = event.get("type")
            if etype == "system" and event.get("subtype") == "init":
                result.model = event.get("model") or result.model
            elif etype == "system" and event.get("subtype") == "api_retry":
                kind = event.get("error") or ""
                if kind in ("authentication_failed", "oauth_org_not_allowed", "account_on_hold"):
                    self.kill(proc)
                    result.error = ModelError("auth" if kind == "authentication_failed" else "plan", kind)
                    return
            elif etype == "assistant":
                texts = []
                for block in (event.get("message") or {}).get("content") or []:
                    if block.get("type") == "text":
                        texts.append(block.get("text", ""))
                    elif block.get("type") == "tool_use":
                        args = block.get("input") if isinstance(block.get("input"), dict) else {}
                        if pending:
                            req.step(steps.commentary(pending))
                            pending = ""
                        req.step(steps.claude_tool(block.get("name", ""), args))
                        path = args.get("file_path")
                        if block.get("name") in ("Edit", "Write") and path and path not in result.changed_files:
                            result.changed_files.append(path)
                if texts:
                    last_text = pending = "\n".join(texts)
            elif etype == "result":
                text = event.get("result") or ""
                if event.get("is_error"):
                    result.error = ModelError(self.classify(text), text[:300])
                else:
                    result.text = text or last_text
                u = event.get("usage") or {}
                if u:
                    result.usage = Usage(
                        input_tokens=(u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
                                      + u.get("cache_creation_input_tokens", 0)),
                        cached_input_tokens=u.get("cache_read_input_tokens", 0),
                        output_tokens=u.get("output_tokens", 0),
                    )
                    result.usage_source = "reported"
                models = list((event.get("modelUsage") or {}).keys())
                if models and not result.model:
                    result.model = models[0]
        if not result.text and result.error is None:
            result.text = last_text
