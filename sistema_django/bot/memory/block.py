"""Блок ```sistema-memory``` в конце ответа модели (раздел 5.3)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

BLOCK_RE = re.compile(
    r"^[ \t]*```[ \t]*sistema-memory[ \t]*(?:\r?\n|\Z)(?P<body>.*?)(?:^[ \t]*```[ \t]*\r?$|\Z)",
    re.S | re.M,
)


@dataclass
class Extracted:
    text: str
    entries: list[dict]
    error: str | None = None


def extract(answer: str) -> Extracted:
    blocks = list(BLOCK_RE.finditer(answer))
    if not blocks:
        return Extracted(answer.strip(), [])
    clean = BLOCK_RE.sub("", answer).strip()
    entries: list[dict] = []
    for m in blocks:
        body = m.group("body").strip()
        if not body:
            continue
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            return Extracted(clean, [], f"битый JSON: {exc.msg}")
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
            return Extracted(clean, [], "ожидался список объектов")
        entries.extend(data)
    return Extracted(clean, entries)
