import numpy as np
import pytest

from bot import speech, speech_worker
from sistema_django.config import SpeechCfg

CFG = {"model": "large-v3-turbo", "device": "cuda", "compute_type": "int8", "cpu_threads": 4}


@pytest.fixture
def worker(monkeypatch):
    calls = []
    monkeypatch.setattr("faster_whisper.audio.decode_audio", lambda path, sampling_rate: np.zeros(16000 * 5))
    monkeypatch.setattr(speech_worker, "model_path", lambda name, model_dir: "/models/turbo")
    return calls


def test_worker_falls_back_to_cpu(worker, monkeypatch):
    def transcribe(audio, path, device, cfg):
        worker.append(device)
        if device == "cuda":
            raise RuntimeError("CUDA failed with error no CUDA-capable device is detected")
        return "привет"
    monkeypatch.setattr(speech_worker, "transcribe", transcribe)
    result = speech_worker.main("voice.ogg", CFG, "/data/whisper")
    assert worker == ["cuda", "cpu"]
    assert result["text"] == "привет" and result["device"] == "cpu"


def test_worker_skips_too_short_audio(worker, monkeypatch):
    monkeypatch.setattr("faster_whisper.audio.decode_audio", lambda path, sampling_rate: np.zeros(100))
    monkeypatch.setattr(speech_worker, "transcribe", lambda *a: pytest.fail("model must not load"))
    assert speech_worker.main("voice.ogg", CFG, "/data/whisper")["text"] == ""


def test_worker_env_has_no_bot_secrets(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "secret")
    env = speech.worker_env()
    assert "TELEGRAM_BOT_TOKEN" not in env
    assert "nvidia/cublas/lib" in env.get("LD_LIBRARY_PATH", "")


async def test_worker_failure_is_reported(tmp_path):
    bad = tmp_path / "voice.ogg"
    bad.write_bytes(b"not audio")
    with pytest.raises(speech.TranscriptionError):
        await speech.Transcriber(SpeechCfg(), tmp_path).transcribe(bad)
