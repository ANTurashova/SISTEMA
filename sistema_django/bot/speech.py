"""Расшифровка голосовых на этом компьютере: faster-whisper (по умолчанию Whisper large-v3-turbo).

Каждое голосовое — в отдельном процессе (bot/speech_worker.py): модель загружается только на время
расшифровки, в остальное время не занимает ни память, ни видеопамять. Голосовые идут по одному.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import sysconfig
from pathlib import Path

from core.process_env import clean_env
from sistema_django import paths
from sistema_django.config import SpeechCfg

log = logging.getLogger(__name__)

TIMEOUT_SEC = 600
ERROR_TAIL = 2000


class TranscriptionError(Exception):
    pass


def worker_env() -> dict[str, str]:
    """Окружение процесса расшифровки: без секретов бота, с библиотеками CUDA из pip-пакетов nvidia-*."""
    env = clean_env()
    cuda = [str(d) for d in sorted(Path(sysconfig.get_paths()["purelib"]).glob("nvidia/*/lib"))]
    if cuda:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, [*cuda, env.get("LD_LIBRARY_PATH")]))
    return env


class Transcriber:
    def __init__(self, cfg: SpeechCfg, model_dir: Path) -> None:
        self.cfg = cfg
        self.model_dir = model_dir
        self._busy = asyncio.Lock()

    async def transcribe(self, path: Path) -> str:
        async with self._busy:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "bot.speech_worker", str(path), self.cfg.model_dump_json(),
                str(self.model_dir), cwd=paths.DJANGO_DIR, env=worker_env(),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                async with asyncio.timeout(TIMEOUT_SEC):
                    out, err = await proc.communicate()
            except BaseException:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
                raise
        stderr = err.decode(errors="replace").strip()[-ERROR_TAIL:]
        if proc.returncode != 0:
            raise TranscriptionError(f"speech worker exited with {proc.returncode}: {stderr}")
        if stderr:
            log.warning("speech worker: %s", stderr)
        result = json.loads(out.decode().strip().splitlines()[-1])
        log.info("voice transcribed on %s in %ss", result["device"] or "-", result["seconds"])
        return result["text"]
