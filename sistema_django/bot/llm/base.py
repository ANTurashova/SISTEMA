"""Общий контракт адаптера модели."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal, Protocol

ErrorKind = Literal["auth", "rate_limit", "model_limit", "plan", "timeout", "bad_output", "crashed",
                    "cancelled", "unavailable"]


@dataclass
class ModelRequest:
    system_prompt: str
    prompt: str
    workdir: Path
    tmp_dir: Path
    model: str
    reasoning_effort: str = "medium"
    web_search: bool = True
    images: list[Path] = field(default_factory=list)
    timeout_sec: int = 300
    write: bool = False
    extra_dirs: list[Path] = field(default_factory=list)
    read_dirs: list[Path] = field(default_factory=list)
    deny_dirs: list[Path] = field(default_factory=list)
    network: bool = False
    env: dict[str, str] = field(default_factory=dict)
    mcp_url: str = ""
    mcp_token: str = ""
    mcp_tools: list[str] = field(default_factory=list)
    image_generation: bool = False
    on_step: Callable[[str], None] | None = field(default=None, repr=False, compare=False)

    def step(self, text: str | None) -> None:
        if text and self.on_step is not None:
            self.on_step(text)


MCP_SERVER_NAME = "sistema"
MCP_TOOL_TIMEOUT_SEC = 900
SEND_FILE_DESCRIPTION = (
    "Прислать файл в эту тему Telegram. Всё, и картинки тоже, приходит файлом (документом) в "
    "исходном качестве, без сжатия. Собеседник видит только Telegram, а не твою папку: когда просят "
    "прислать, скинуть или показать файл, вызывай send_file, а не давай ссылку или путь. Можно "
    "отправить файл из своей папки, из временной папки для файлов этого ответа и из папок, которые "
    "тебе можно читать. Путь — как в промпте "
    "(agents/имя/agent.md) или абсолютный. Несколько файлов передавай списком paths (до 10 за вызов): "
    "они придут одним сообщением. Число файлов в одном ответе не ограничено: большую работу можно "
    "разбить на несколько файлов и прислать их в этом же ответе.")
SEND_FILES_MAX = 10
SEND_FILE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "путь к файлу (если файл один)"},
        "paths": {"type": "array", "items": {"type": "string"}, "maxItems": SEND_FILES_MAX,
                  "description": "пути к нескольким файлам: придут одним сообщением"},
        "caption": {"type": "string", "description": "подпись (необязательно)"}},
}


@dataclass
class Usage:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0


@dataclass
class ModelError:
    kind: ErrorKind
    detail: str = ""


@dataclass
class ModelResult:
    text: str = ""
    usage: Usage | None = None
    usage_source: Literal["reported", "estimated"] = "estimated"
    duration_ms: int = 0
    error: ModelError | None = None
    changed_files: list[str] = field(default_factory=list)
    model: str = ""
    provider: str = ""
    images: list[tuple[str, bytes]] = field(default_factory=list)
    thread_id: str = ""

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.text.strip())


class ModelAdapter(Protocol):
    capabilities: set[str]

    async def invoke(self, req: ModelRequest, run_key: str) -> ModelResult: ...

    async def cancel(self, run_key: str) -> bool: ...
