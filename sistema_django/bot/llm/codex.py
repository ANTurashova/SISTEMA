"""Адаптер Codex CLI: ChatGPT по подписке."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from pathlib import Path

from . import errors, steps
from .base import MCP_SERVER_NAME, MCP_TOOL_TIMEOUT_SEC, ModelError, ModelRequest, ModelResult, Usage
from .cli import CliAdapter

MCP_TOKEN_ENV = "SISTEMA_MCP_TOKEN"

DISABLED_FEATURES = (
    "multi_agent", "apps", "plugins", "skill_search", "image_generation",
    "browser_use", "computer_use", "goals", "hooks", "sleep_tool",
    "remote_plugin", "in_app_browser",
)

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_THREAD_RE = re.compile(r"^[\w-]{8,80}$")


def generated_images_dir() -> Path:
    """Куда Codex кладёт сгенерированные картинки: $CODEX_HOME/generated_images/<id разговора>/."""
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "generated_images"


def take_images(thread_id: str) -> list[tuple[str, bytes]]:
    """Картинки разговора: прочитать в память и удалить папку с диска."""
    if not _THREAD_RE.match(thread_id):
        return []
    folder = generated_images_dir() / thread_id
    if not folder.is_dir():
        return []
    images = []
    try:
        for path in sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime):
            if path.is_file() and not path.is_symlink() and path.suffix.lower() in IMAGE_SUFFIXES:
                images.append((path.name, path.read_bytes()))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return images


def clear_generated_images() -> None:
    """При старте бота: убрать картинки, оставшиеся от прерванных запусков."""
    folder = generated_images_dir()
    if folder.is_dir():
        for child in folder.iterdir():
            shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)


class CodexAdapter(CliAdapter):
    errors = errors.CODEX

    def command(self, req: ModelRequest) -> list[str]:
        args = [
            self.binary, "exec", "--json", "--ephemeral", "--ignore-user-config",
            "--ignore-rules", "--skip-git-repo-check",
            "-s", "workspace-write" if req.write else "read-only", "-C", str(req.workdir),
            "-m", req.model,
            "-c", f'model_reasoning_effort="{req.reasoning_effort}"',
            "-c", f"model_instructions_file={json.dumps(str(req.tmp_dir / 'system.md'))}",
            "-c", "project_doc_max_bytes=0",
            "-c", "include_permissions_instructions=false",
            "-c", "include_apps_instructions=false",
            "-c", "include_collaboration_mode_instructions=false",
            "-c", f'web_search="{"live" if req.web_search else "disabled"}"',
        ]
        if req.write:
            for folder in req.extra_dirs:
                args += ["--add-dir", str(folder)]
            args += ["-c", f"sandbox_workspace_write.network_access={'true' if req.network else 'false'}"]
        if req.mcp_url:
            key = f"mcp_servers.{MCP_SERVER_NAME}"
            args += ["-c", f"{key}.url={json.dumps(req.mcp_url)}",
                     "-c", f'{key}.bearer_token_env_var="{MCP_TOKEN_ENV}"',
                     "-c", f"{key}.startup_timeout_sec=20",
                     "-c", f'{key}.default_tools_approval_mode="approve"',
                     "-c", f"{key}.tool_timeout_sec={MCP_TOOL_TIMEOUT_SEC}"]
        for feature in DISABLED_FEATURES:
            if feature == "image_generation" and req.image_generation:
                continue
            args += ["--disable", feature]
        for image in req.images:
            args += ["-i", str(image)]
        args.append("-")
        return args

    def env(self, req: ModelRequest) -> dict[str, str]:
        return {MCP_TOKEN_ENV: req.mcp_token} if req.mcp_url else {}

    async def consume(self, proc: asyncio.subprocess.Process, result: ModelResult, req: ModelRequest) -> None:
        async for event in self.events(proc):
            etype = event.get("type")
            item = event.get("item") or {}
            if etype == "thread.started":
                result.thread_id = str(event.get("thread_id") or "")
            if etype in ("item.started", "item.completed") and item.get("type") in steps.CODEX_ACTIONS:
                step = steps.codex_item(item, started=etype == "item.started")
                if result.text:
                    req.step(steps.commentary(result.text))
                    result.text = ""
                req.step(step)
            if etype == "item.completed" and item.get("type") == "agent_message":
                result.text = item.get("text", "")
            elif etype == "item.completed" and item.get("type") == "file_change":
                for change in item.get("changes") or []:
                    path = change.get("path") if isinstance(change, dict) else None
                    if path and path not in result.changed_files:
                        result.changed_files.append(path)
            elif etype == "turn.completed":
                u = event.get("usage") or {}
                result.usage = Usage(
                    input_tokens=u.get("input_tokens", 0),
                    cached_input_tokens=u.get("cached_input_tokens", 0),
                    output_tokens=u.get("output_tokens", 0),
                    reasoning_tokens=u.get("reasoning_output_tokens", 0),
                )
                result.usage_source = "reported"
            elif etype in ("error", "turn.failed"):
                message = event.get("message") or (event.get("error") or {}).get("message", "")
                kind = self.classify(message)
                if kind == "auth":
                    self.kill(proc)
                    result.error = ModelError("auth", message[:300])
                    return
                if etype == "turn.failed" or kind == "rate_limit":
                    result.error = ModelError(kind, message[:300])

    async def finish(self, result: ModelResult) -> None:
        if result.thread_id:
            result.images = await asyncio.to_thread(take_images, result.thread_id)
