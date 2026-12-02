"""Общие настройки SISTEMA из sistema_data/settings.yaml (пример — settings.example.yaml)."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from . import paths

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class ConfigError(Exception):
    """Понятная ошибка конфига: какое поле и что не так."""


class OwnerCfg(BaseModel):
    telegram_user_ids: list[int] = Field(min_length=1)
    timezone: str = "Europe/Moscow"

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"неизвестный часовой пояс {v!r}") from exc
        return v


class ModeCfg(BaseModel):
    model: str
    reasoning_effort: Effort = "medium"


class LightCfg(ModeCfg):
    max_chars: int = Field(default=300, ge=0)


class CodexCfg(BaseModel):
    binary: str | None = None
    max_concurrency: int = Field(default=2, ge=1, le=10)
    timeout_sec: int = Field(default=900, ge=10, le=3600)
    model: str = "gpt-6.1-terra"
    reasoning_effort: Effort = "medium"
    deep_reasoning_effort: Effort = "medium"
    web_search: Literal["all", "manager", "none"] = "all"
    files_write: bool = True
    network: bool = True
    light: LightCfg = LightCfg(model="gpt-6.1-terra")

    @model_validator(mode="after")
    def _no_astra(self) -> "CodexCfg":
        for name in (self.model, self.light.model):
            if "astra" in name.lower():
                raise ValueError(f"модель {name!r} запрещена (Astra не используется)")
        return self

    def resolved_binary(self) -> str:
        for cand in (self.binary, shutil.which("codex"), str(Path.home() / ".npm-global/bin/codex")):
            if cand and Path(cand).expanduser().exists():
                return str(Path(cand).expanduser())
        raise ConfigError("Codex CLI не найден: укажите codex.binary в settings.yaml")


class ModelEntry(BaseModel):
    """Модель для выбора в теме (/model). Список ведётся вручную, с точными версиями."""
    id: str = Field(pattern=r"^[a-z0-9._-]{1,30}$")
    provider: Literal["codex", "claude"]
    model: str
    label: str
    free: bool = False


DEFAULT_MODELS = [
    ModelEntry(id="gpt-sol", provider="codex", model="gpt-6.2-sol", label="GPT-6.2 Sol"),
    ModelEntry(id="gpt-terra", provider="codex", model="gpt-6.1-terra", label="GPT-6.1 Terra"),
    ModelEntry(id="claude-opus", provider="claude", model="claude-opus-5-5", label="Claude Opus 5.5"),
    ModelEntry(id="claude-sonnet", provider="claude", model="claude-sonnet-5-5", label="Claude Sonnet 5.5"),
    ModelEntry(id="gpt-free", provider="codex", model="gpt-5.6-terra", label="GPT-5.6 Terra (бесплатная)", free=True),
]


class ModelsCfg(BaseModel):
    default: str = ""
    default_effort: Literal["low", "medium", "high"] = "medium"
    entries: list[ModelEntry] = Field(default_factory=lambda: list(DEFAULT_MODELS), alias="list")

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def _check(self) -> "ModelsCfg":
        ids = [m.id for m in self.entries]
        if len(ids) != len(set(ids)):
            raise ValueError("в models.list повторяются id")
        for m in self.entries:
            if any(word in m.model.lower() for word in ("astra", "fable")):
                raise ValueError(f"модель {m.model!r} запрещена (Astra и Fable не используются)")
        if self.default and self.default not in ids:
            raise ValueError(f"models.default {self.default!r} нет в models.list")
        return self


class CompactCfg(BaseModel):
    trigger_tokens: int = Field(default=10000, ge=1000)


class FilesCfg(BaseModel):
    """Файлы тем (присланные агенту и отправленные им): срок с последнего упоминания и лимит на агента."""
    retention_days: int = Field(default=7, ge=1, le=365)
    max_mb: int = Field(default=5120, ge=10)


class CalendarCfg(BaseModel):
    topic: str = Field(default="manager/kalendar", pattern=r"^[a-z0-9_-]+/[a-z0-9_-]+$")


class TrackerCfg(BaseModel):
    enabled: bool = False
    topic: str = Field(default="rabota/treker", pattern=r"^[a-z0-9_-]+/[a-z0-9_-]+$")


class IntegrationsCfg(BaseModel):
    url: str = "http://integrations:8780"
    calendar: CalendarCfg = CalendarCfg()
    tracker: TrackerCfg = TrackerCfg()


class SpeechCfg(BaseModel):
    """Расшифровка голосовых на этом компьютере (faster-whisper), без внешних сервисов."""
    enabled: bool = True
    model: str = "large-v3-turbo"
    device: Literal["cpu", "cuda", "auto"] = "cpu"
    compute_type: str = "int8"
    cpu_threads: int = Field(default=4, ge=1, le=64)


class Settings(BaseModel):
    owner: OwnerCfg
    codex: CodexCfg = CodexCfg()
    models: ModelsCfg = ModelsCfg()
    compact: CompactCfg = CompactCfg()
    files: FilesCfg = FilesCfg()
    integrations: IntegrationsCfg = IntegrationsCfg()
    speech: SpeechCfg = SpeechCfg()

    def is_owner(self, user_id: int | None) -> bool:
        return user_id is not None and user_id in self.owner.telegram_user_ids


def parse_settings(data: dict) -> Settings:
    try:
        return Settings.model_validate(data or {})
    except ValidationError as exc:
        lines = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in err["loc"]) or "(корень)"
            lines.append(f"{loc}: {err['msg']}")
        raise ConfigError("Ошибка в settings.yaml:\n" + "\n".join(lines)) from None


def load_settings(path: Path | None = None) -> Settings:
    path = path or paths.settings_file()
    if not path.exists():
        raise ConfigError(f"Нет файла настроек {path}.")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"settings.yaml не читается как YAML: {exc}") from None
    return parse_settings(data)
