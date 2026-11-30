"""Запуск модели через её CLI: один запуск — один процесс, ответ — поток JSON-событий в stdout.

Общее для Codex и Claude: промпт через stdin, окружение без секретов бота, таймаут, /stop
(отмена), убийство всей группы процессов и хвост stderr для текста ошибки. Разбор событий,
флаги и признаки ошибок — у каждого адаптера свои.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import time

from core.process_env import clean_env
from core.tokens import estimate_tokens

from .base import ModelError, ModelRequest, ModelResult, Usage
from .errors import Table, classify

STREAM_LIMIT = 16 * 1024 * 1024
STDERR_LINES = 5


class CliAdapter:
    capabilities = {"vision", "web_search", "reasoning_effort"}
    errors: Table = ()

    def __init__(self, binary: str) -> None:
        self.binary = binary
        self._procs: dict[str, asyncio.subprocess.Process] = {}
        self._cancelled: set[str] = set()

    def command(self, req: ModelRequest) -> list[str]:
        raise NotImplementedError

    def stdin(self, req: ModelRequest) -> bytes:
        return req.prompt.encode("utf-8")

    def env(self, req: ModelRequest) -> dict[str, str]:
        """Окружение процесса поверх clean_env() и req.env."""
        return {}

    async def consume(self, proc: asyncio.subprocess.Process, result: ModelResult, req: ModelRequest) -> None:
        """Разобрать поток событий: ответ, шаги, изменённые файлы, расход, ошибки."""
        raise NotImplementedError

    def exit_error(self, code: int, stderr: str) -> ModelError:
        return ModelError("crashed", f"exit={code} {stderr}".strip())

    async def finish(self, result: ModelResult) -> None:
        """После процесса — и при ошибке, и при /stop."""

    def classify(self, message: str):
        return classify(self.errors, message)

    async def invoke(self, req: ModelRequest, run_key: str) -> ModelResult:
        await asyncio.to_thread(req.tmp_dir.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread((req.tmp_dir / "system.md").write_text, req.system_prompt, encoding="utf-8")
        args, payload = self.command(req), await asyncio.to_thread(self.stdin, req)
        start = time.monotonic()
        result, stderr = ModelResult(), []
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=str(req.workdir),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True, env={**clean_env(), **req.env, **self.env(req)}, limit=STREAM_LIMIT,
        )
        self._procs[run_key] = proc
        try:
            assert proc.stdin is not None
            proc.stdin.write(payload)
            await proc.stdin.drain()
            proc.stdin.close()
            try:
                await asyncio.wait_for(asyncio.gather(self.consume(proc, result, req), self._stderr(proc, stderr)),
                                       timeout=req.timeout_sec)
            except asyncio.TimeoutError:
                self.kill(proc)
                result.error = ModelError("timeout", f"нет ответа за {req.timeout_sec} с")
            await proc.wait()
        finally:
            if proc.returncode is None:
                self.kill(proc)
                await proc.wait()
            self._procs.pop(run_key, None)
            await self.finish(result)

        if run_key in self._cancelled:
            self._cancelled.discard(run_key)
            result.error = ModelError("cancelled")
        elif result.error is None and proc.returncode != 0:
            result.error = self.exit_error(proc.returncode, " ".join(stderr)[-300:])
        elif result.error is None and not result.text.strip():
            result.error = ModelError("bad_output", "пустой ответ")

        result.duration_ms = int((time.monotonic() - start) * 1000)
        if result.usage is None:
            result.usage = Usage(input_tokens=estimate_tokens(req.system_prompt + req.prompt),
                                 output_tokens=estimate_tokens(result.text))
            result.usage_source = "estimated"
        return result

    async def cancel(self, run_key: str) -> bool:
        proc = self._procs.get(run_key)
        if proc is None:
            return False
        self._cancelled.add(run_key)
        self.kill(proc)
        return True

    @staticmethod
    def kill(proc: asyncio.subprocess.Process) -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    @staticmethod
    async def _stderr(proc: asyncio.subprocess.Process, tail: list[str]) -> None:
        assert proc.stderr is not None
        async for line in proc.stderr:
            tail.append(line.decode("utf-8", "replace").strip())
            del tail[:-STDERR_LINES]

    @staticmethod
    async def events(proc: asyncio.subprocess.Process):
        """События потока stdout (строки JSON; остальное пропускается)."""
        assert proc.stdout is not None
        while line := await proc.stdout.readline():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                yield event
