"""Запрос к модели: какая модель отвечает и что ей можно (папки, интернет, инструменты, промпт).

build() ничего не создаёт и не запускает — права запуска видны без модели; папки создаёт make_dirs().
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from bot import access
from bot.llm import catalog, prompts
from bot.llm.base import MCP_TOOL_TIMEOUT_SEC, ModelRequest
from core.runs.models import TaskRun
from core.spheres.models import Sphere, Topic
from sistema_django import paths
from sistema_django.config import Settings

ASK_MARGIN_SEC = 60
DEEP_WORDS = re.compile(r"подумай как следует|подробнее|серь[её]зно", re.I)


@dataclass
class Mode:
    model: str
    effort: str
    name: str
    provider: str = "codex"


def choose_mode(settings: Settings, topic: Topic, text: str, *, media: bool = False) -> Mode:
    c = settings.codex
    choice, effort = catalog.resolve(topic.model_key), topic.reasoning_effort
    if choice is None:
        choice, effort = catalog.resolve(settings.models.default), settings.models.default_effort
        if choice is not None and choice.provider == "claude" and not catalog.claude_logged_in():
            choice = None
    if choice is not None:
        effort = "high" if DEEP_WORDS.search(text) else (effort or "medium")
        return Mode(choice.model, effort, "chosen", choice.provider)
    if DEEP_WORDS.search(text):
        return Mode(c.model, c.deep_reasoning_effort, "deep")
    if topic.sphere.kind == Sphere.Kind.MANAGER and len(text) <= c.light.max_chars and not media:
        return Mode(c.light.model, c.light.reasoning_effort, "light")
    return Mode(c.model, c.reasoning_effort, "normal")


def web_search_allowed(settings: Settings, topic: Topic) -> bool:
    policy = settings.codex.web_search
    return policy == "all" or (policy == "manager" and topic.sphere.kind == Sphere.Kind.MANAGER)


def timeout_sec(settings: Settings, run: TaskRun, tools: list[str]) -> int:
    """Предел на весь запуск (модель при этом может работать без перерыва: читать файлы, искать).
    С инструментами агент может ждать ответа другого агента — даём ему ещё один срок. Спрошенный
    агент должен уложиться раньше, чем спросивший перестанет ждать ответ инструмента."""
    limit = settings.codex.timeout_sec * 2 if tools else settings.codex.timeout_sec
    if run.kind == TaskRun.Kind.ASK:
        limit = min(limit, MCP_TOOL_TIMEOUT_SEC - ASK_MARGIN_SEC)
    return limit


def build(settings: Settings, topic: Topic, run: TaskRun, mode: Mode, prompt: str, *,
          tools: list[str] = (), images: list[Path] = (), calendar_agent: str = "",
          emoji_library: str = "") -> ModelRequest:
    """tools — имена инструментов SISTEMA этого запуска; calendar_agent — адрес агента Календаря
    для тех, кто его спрашивает; emoji_library — библиотека смайлов сферы (если есть emoji_pack)."""
    codex = settings.codex
    compact = run.kind == TaskRun.Kind.COMPACT
    write = codex.files_write and not compact
    shared = access.shared_dirs(topic) if write else []
    network = write and codex.network
    outbox = paths.run_outbox(run.id) if write and "send_file" in tools else None
    if outbox is not None:
        prompt += "\n\n" + prompts.OUTBOX_FOLDER.format(outbox=outbox)
    inbox = paths.run_inbox(run.id)
    tools_dir = access.tools_dir(topic) if write else None
    image_generation = run.kind == TaskRun.Kind.ANSWER
    system = prompts.build_system_prompt(
        topic, compact=compact, write=write, shared_dirs=shared, network=network, tools=list(tools),
        images=image_generation and mode.provider == "codex", calendar_agent=calendar_agent,
        outbox=outbox, tools_dir=tools_dir, emoji_library=emoji_library)
    return ModelRequest(
        system_prompt=system,
        prompt=prompt,
        workdir=access.workdir(topic),
        tmp_dir=paths.tmp_dir() / str(run.id),
        model=mode.model,
        reasoning_effort=mode.effort,
        web_search=not compact and web_search_allowed(settings, topic),
        timeout_sec=timeout_sec(settings, run, tools),
        images=list(images),
        write=write,
        extra_dirs=shared + [d for d in (tools_dir, outbox) if d],
        read_dirs=access.read_dirs(topic) + ([inbox] if inbox.is_dir() else []),
        deny_dirs=access.deny_dirs(topic),
        network=network,
        env=access.tools_env(tools_dir) if tools_dir else {},
        image_generation=image_generation,
    )


def make_dirs(req: ModelRequest, topic: Topic, run: TaskRun) -> None:
    """Папки запуска: рабочая, инструментов сферы, временная для файлов на отправку."""
    req.workdir.mkdir(parents=True, exist_ok=True)
    if req.write:
        access.tools_dir(topic).mkdir(parents=True, exist_ok=True)
    outbox = paths.run_outbox(run.id)
    if outbox in req.extra_dirs:
        outbox.mkdir(mode=0o700, parents=True, exist_ok=True)


def snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    """Состояние файлов папки (время изменения и размер) — чтобы увидеть, что поменяла модель."""
    state: dict[str, tuple[int, int]] = {}
    if not folder.is_dir():
        return state
    for path in folder.rglob("*"):
        if any(part.startswith(".") for part in path.relative_to(folder).parts):
            continue
        try:
            if path.is_file() and not path.is_symlink():
                st = path.stat()
                state[str(path)] = (st.st_mtime_ns, st.st_size)
        except OSError:
            continue
    return state


def changed(before: dict, after: dict) -> set[str]:
    return {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
