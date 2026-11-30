"""Мягкий парсер Markdown-файлов памяти (раздел 5.1).

Понимает только заголовки «## Раздел» и строки записей «- **key**: текст. _(дата)_».
Всё остальное (свободный текст, ручные правки) сохраняется как есть.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

ARCHIVE = "Архив"
SECTION_RE = re.compile(r"^##\s+(?P<name>.+?)\s*$")
ENTRY_RE = re.compile(r"^- \*\*(?P<key>[A-Za-z0-9_-]+)\*\*:\s?(?P<rest>.*)$")
META_RE = re.compile(r"^(?P<value>.*?)\.?\s*_\((?P<meta>[^)]*)\)_\s*$")


def entry_value(rest: str) -> str:
    m = META_RE.match(rest)
    value = m.group("value") if m else rest
    return value.strip().rstrip(".").strip()


def entry_line(key: str, value: str, meta: str) -> str:
    return f"- **{key}**: {value.strip().rstrip('.')}. _({meta})_"


@dataclass
class Entry:
    index: int
    key: str
    value: str
    section: str | None


class MdDoc:
    def __init__(self, text: str) -> None:
        self.lines = text.split("\n")
        if self.lines and self.lines[-1] == "":
            self.lines.pop()

    def text(self) -> str:
        return "\n".join(self.lines).rstrip("\n") + "\n"

    def sections(self) -> list[tuple[str, int, int]]:
        """(имя, индекс заголовка, конец раздела — не включительно)."""
        heads = [(m.group("name"), i) for i, line in enumerate(self.lines)
                 if (m := SECTION_RE.match(line))]
        out = []
        for n, (name, start) in enumerate(heads):
            end = heads[n + 1][1] if n + 1 < len(heads) else len(self.lines)
            out.append((name, start, end))
        return out

    def section_of(self, index: int) -> str | None:
        current = None
        for name, start, end in self.sections():
            if start <= index < end:
                current = name
        return current

    def entries(self, key: str | None = None) -> list[Entry]:
        out = []
        for i, line in enumerate(self.lines):
            m = ENTRY_RE.match(line)
            if m and (key is None or m.group("key") == key):
                out.append(Entry(i, m.group("key"), entry_value(m.group("rest")), self.section_of(i)))
        return out

    def section_text(self, name: str) -> str:
        for sec, start, end in self.sections():
            if sec == name:
                return "\n".join(self.lines[start:end]).strip()
        return ""

    def _ensure_section(self, name: str) -> None:
        if any(sec == name for sec, _, _ in self.sections()):
            return
        archive = next((start for sec, start, _ in self.sections() if sec == ARCHIVE), None)
        block = [f"## {name}", ""]
        if archive is not None and name != ARCHIVE:
            self.lines[archive:archive] = block
        else:
            if self.lines and self.lines[-1].strip():
                self.lines.append("")
            self.lines.extend(block)

    def insert_into(self, section: str, line: str) -> None:
        self._ensure_section(section)
        _, start, end = next(s for s in self.sections() if s[0] == section)
        pos = start + 1
        for i in range(start + 1, end):
            if self.lines[i].strip():
                pos = i + 1
        self.lines.insert(pos, line)
        nxt = pos + 1
        if nxt < len(self.lines) and SECTION_RE.match(self.lines[nxt]):
            self.lines.insert(nxt, "")

    def remove_lines(self, indexes: list[int]) -> None:
        for i in sorted(indexes, reverse=True):
            del self.lines[i]


def upsert(text: str, section: str, key: str, value: str, today: str) -> tuple[str, str]:
    """Записать key в раздел. Возвращает (новый текст, действие: added|replaced|moved|same)."""
    doc = MdDoc(text)
    live = [e for e in doc.entries(key) if e.section != ARCHIVE]
    value = value.strip().rstrip(".").strip()
    if live:
        old = live[0]
        if old.section == section and old.value == value and len(live) == 1:
            return text, "same"
        doc.remove_lines([e.index for e in live])
        if old.section == "Решения" and old.value != value:
            doc.insert_into(ARCHIVE, entry_line(key, old.value, f"→ заменено {today}"))
        action = "replaced" if old.value != value else "moved"
    else:
        action = "added"
    doc.insert_into(section, entry_line(key, value, today))
    return doc.text(), action


def remove(text: str, key: str, today: str) -> tuple[str, bool]:
    """Перенести запись key в «Архив». Возвращает (новый текст, было ли что убирать)."""
    doc = MdDoc(text)
    live = [e for e in doc.entries(key) if e.section != ARCHIVE]
    if not live:
        return text, False
    doc.remove_lines([e.index for e in live])
    doc.insert_into(ARCHIVE, entry_line(key, live[0].value, f"убрано {today}"))
    return doc.text(), True
