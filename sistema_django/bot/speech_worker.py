"""Расшифровка одного голосового в отдельном процессе:

    python -m bot.speech_worker <файл> <настройки speech в JSON> <папка модели>

Загружает модель, расшифровывает, печатает {"text", "device", "seconds"} и завершается — память
и видеопамять освобождаются вместе с процессом. Если видеокарта не сработала, считает на процессоре.

Языки — русский и английский, в том числе вперемешку. Язык выбираем сами из двух: автоопределение
Whisper иногда выбирает похожий третий язык, а с русской подсказкой — переводит английскую речь
на русский. Подсказка (initial_prompt) оставляет английские слова в русской речи латиницей.
"""
from __future__ import annotations

import json
import logging
import sys
import time

LANGUAGES = ("ru", "en")
PROMPTS = {"ru": "Привет! Обсудим deploy, pull request и встречу в Zoom.", "en": None}
SAMPLE_RATE = 16000
MIN_SECONDS = 0.3

log = logging.getLogger("speech_worker")


def model_path(name: str, model_dir: str) -> str:
    """Модель с диска; при первом запуске — скачать (~1,6 ГБ)."""
    from faster_whisper.utils import download_model
    try:
        return download_model(name, cache_dir=model_dir, local_files_only=True)
    except Exception:
        log.warning("speech model %s not found locally, downloading", name)
        return download_model(name, cache_dir=model_dir)


def transcribe(audio, path: str, device: str, cfg: dict) -> str:
    from faster_whisper import WhisperModel
    model = WhisperModel(path, device=device, compute_type=cfg["compute_type"], cpu_threads=cfg["cpu_threads"])
    _, _, probs = model.detect_language(audio, vad_filter=True)
    language = max((p, lang) for lang, p in probs if lang in LANGUAGES)[1]
    segments, _ = model.transcribe(audio, language=language, beam_size=5, vad_filter=True,
                                   initial_prompt=PROMPTS[language])
    return " ".join(s.text.strip() for s in segments).strip()


def main(audio_file: str, cfg: dict, model_dir: str) -> dict:
    from faster_whisper.audio import decode_audio
    started = time.monotonic()
    audio = decode_audio(audio_file, sampling_rate=SAMPLE_RATE)
    if len(audio) < MIN_SECONDS * SAMPLE_RATE:
        return {"text": "", "device": "", "seconds": 0}
    path = model_path(cfg["model"], model_dir)
    device = cfg["device"]
    try:
        text = transcribe(audio, path, device, cfg)
    except Exception as exc:
        if device == "cpu":
            raise
        log.warning("speech on %s failed, using cpu: %s", device, exc)
        device = "cpu"
        text = transcribe(audio, path, device, cfg)
    return {"text": text, "device": device, "seconds": round(time.monotonic() - started, 1)}


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(name)s: %(message)s")
    print(json.dumps(main(sys.argv[1], json.loads(sys.argv[2]), sys.argv[3]), ensure_ascii=False))
