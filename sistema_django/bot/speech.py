"""Расшифровка голосовых на этом компьютере: faster-whisper (по умолчанию Whisper large-v3-turbo).

Языки — русский и английский, в том числе вперемешку в одном голосовом. Язык выбираем сами из двух:
автоопределение Whisper иногда выбирает похожий третий язык, а с русской подсказкой — переводит
английскую речь на русский. Подсказка (initial_prompt) нужна, чтобы английские слова в русской речи
оставались латиницей («deploy», а не «деплой»).
"""
from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path

from sistema_django.config import SpeechCfg

log = logging.getLogger(__name__)

LANGUAGES = ("ru", "en")
PROMPTS = {"ru": "Привет! Обсудим deploy, pull request и встречу в Zoom.", "en": None}
SAMPLE_RATE = 16000
MIN_SECONDS = 0.3


class Transcriber:
    """Одна модель на процесс; голосовые расшифровываются по одному (модель занимает все свои потоки)."""

    def __init__(self, cfg: SpeechCfg, model_dir: Path) -> None:
        self.cfg = cfg
        self.model_dir = model_dir
        self._model = None
        self._load_lock = threading.Lock()
        self._busy = asyncio.Lock()

    def _load(self):
        with self._load_lock:
            if self._model is None:
                from faster_whisper import WhisperModel
                kwargs = dict(device=self.cfg.device, compute_type=self.cfg.compute_type,
                              cpu_threads=self.cfg.cpu_threads, download_root=str(self.model_dir))
                try:
                    self._model = WhisperModel(self.cfg.model, local_files_only=True, **kwargs)
                except Exception:
                    log.info("speech model %s not found locally, downloading", self.cfg.model)
                    self._model = WhisperModel(self.cfg.model, **kwargs)
                log.info("speech model %s loaded", self.cfg.model)
            return self._model

    async def preload(self) -> None:
        """Загрузить модель заранее (при запуске бота), чтобы первое голосовое не ждало загрузки."""
        try:
            await asyncio.to_thread(self._load)
        except Exception:
            log.exception("speech model %s failed to load", self.cfg.model)

    async def transcribe(self, path: Path) -> str:
        async with self._busy:
            return await asyncio.to_thread(self._transcribe, path)

    def _transcribe(self, path: Path) -> str:
        from faster_whisper.audio import decode_audio
        model = self._load()
        audio = decode_audio(str(path), sampling_rate=SAMPLE_RATE)
        if len(audio) < MIN_SECONDS * SAMPLE_RATE:
            return ""
        _, _, probs = model.detect_language(audio, vad_filter=True)
        language = max((p, lang) for lang, p in probs if lang in LANGUAGES)[1]
        segments, _ = model.transcribe(audio, language=language, beam_size=5, vad_filter=True,
                                       initial_prompt=PROMPTS[language])
        return " ".join(s.text.strip() for s in segments).strip()
