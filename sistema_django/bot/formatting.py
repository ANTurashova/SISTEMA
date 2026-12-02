"""Форматирование Telegram ⇄ Markdown — один формат в обе стороны.

Агент видит сообщения пользователя и пишет ответы в одном и том же Markdown:
  **жирный**  *курсив*  __подчёркнутый__  ~~зачёркнутый~~  ||спойлер||  `код`  ```блок```
  [текст](https://…)  > цитата  >! сворачиваемая цитата  ![🎃](tg://emoji?id=…) премиум-смайл
- markdown_to_html — ответ агента → HTML Telegram (parse_mode=HTML);
- entities_to_markdown — сообщение пользователя (текст + entities Telegram) → этот Markdown;
- split_message — длинный ответ на части по размеру сообщения Telegram.
"""
import re
from urllib.parse import urlsplit

import mistune
from mistune.plugins.formatting import _parse_to_end

from .texts import MEMORY_SUFFIX

EXPANDABLE = "⁣"
_CUSTOM_EMOJI_URL = re.compile(r"tg://emoji\?id=(\d{1,20})")
_CUSTOM_EMOJI_MD = re.compile(r"!\[([^\]\n]{1,16})\]\(tg://emoji\?id=\d{1,20}\)")
_CUSTOM_EMOJI_HTML = re.compile(r'<tg-emoji emoji-id="\d+">(.*?)</tg-emoji>', re.S)


MAX_CUSTOM_EMOJI = 100


def cap_emoji(text: str, limit: int = MAX_CUSTOM_EMOJI) -> str:
    """Премиум-смайлы сверх предела Telegram на сообщение → обычные эмодзи."""
    seen = 0

    def keep(match: re.Match) -> str:
        nonlocal seen
        seen += 1
        return match.group(0) if seen <= limit else match.group(1)
    return _CUSTOM_EMOJI_MD.sub(keep, text)


def plain_emoji(text: str) -> str:
    """Премиум-смайлы → обычные эмодзи (Markdown и HTML): если Telegram их не принял."""
    return _CUSTOM_EMOJI_HTML.sub(r"\1", _CUSTOM_EMOJI_MD.sub(r"\1", text))


_ITEM = "\x00I"


def _indent(text: str, pad: str) -> str:
    """Строки пункта после первой — под его текст; строки блока кода не трогаем: это код."""
    out, in_code = [], False
    for n, line in enumerate(text.split("\n")):
        if n and line and not in_code:
            line = pad + line
        out.append(line)
        if "<pre>" in line:
            in_code = True
        if "</pre>" in line:
            in_code = False
    return "\n".join(out)


class TelegramHTML(mistune.HTMLRenderer):
    def paragraph(self, text):
        return text + "\n\n"

    def heading(self, text, level, **attrs):
        return f"<b>{text}</b>\n\n"

    def list(self, text, ordered, **attrs):
        start, nested = attrs.get("start") or 1, attrs.get("depth", 0) > 0
        items = [item for item in text.split(_ITEM) if item.strip()]
        lines = []
        for idx, item in enumerate(items):
            marker = f"{start + idx}. " if ordered else ("◦ " if nested else "• ")
            lines.append(marker + _indent(item.strip(), " " * len(marker)))
        return ("\n" if nested else "") + "\n".join(lines) + "\n\n"

    def list_item(self, text):
        return _ITEM + text.strip() + "\n"

    def link(self, text, url, title=None):
        try:
            if urlsplit(url).scheme.lower() in {"http", "https", "mailto", "tg"}:
                return super().link(text, url)
        except ValueError:
            pass
        return text

    def image(self, text, url, title=None):
        match = _CUSTOM_EMOJI_URL.fullmatch(url.strip())
        if match:
            return f'<tg-emoji emoji-id="{match.group(1)}">{text}</tg-emoji>'
        return mistune.escape(text)

    def linebreak(self):
        return "\n"

    def thematic_break(self):
        return "—\n\n"

    def block_quote(self, text):
        text = text.strip()
        if EXPANDABLE in text:
            return f"<blockquote expandable>{text.replace(EXPANDABLE, '')}</blockquote>\n\n"
        return f"<blockquote>{text}</blockquote>\n\n"


def _telegram_syntax(md: mistune.Markdown) -> None:
    """__подчёркнутый__ и ||спойлер|| — разметка Telegram, которой нет в обычном Markdown."""
    md.inline.specification["emphasis"] = r"\*+|_+"
    md.inline.register("underline", r"__(?=[^\s_])",
                       lambda inline, m, state: _parse_to_end(inline, m, state, "underline", "__"),
                       before="emphasis")
    md.inline.register("spoiler", r"\|\|(?=[^\s|])",
                       lambda inline, m, state: _parse_to_end(inline, m, state, "spoiler", "||"),
                       before="link")
    md.renderer.register("underline", lambda renderer, text: f"<u>{text}</u>")
    md.renderer.register("spoiler", lambda renderer, text: f"<tg-spoiler>{text}</tg-spoiler>")


_render = mistune.create_markdown(renderer=TelegramHTML(escape=True),
                                  plugins=["strikethrough", _telegram_syntax])
_FENCE = re.compile(r"^\s*(```|~~~)")


def _prepare_quotes(text: str) -> str:
    """Цитаты как в Telegram (вне блоков кода):
    - «>! …» — обычная цитата Markdown с невидимой меткой «сворачиваемая»;
    - цитата кончается там, где кончаются строки с «>»: в Markdown строка сразу после цитаты
      считалась бы её продолжением, поэтому перед ней — пустая строка."""
    out, in_code, in_quote, in_expandable = [], False, False, False
    for line in text.split("\n"):
        if _FENCE.match(line):
            in_code = not in_code
        if not in_code and line.startswith(">"):
            if in_quote and line.startswith(">!") != in_expandable:
                out.append("")
            if line.startswith(">!"):
                body = line[2:].removeprefix(" ")
                line = "> " + ("" if in_expandable else EXPANDABLE) + body
                in_expandable = True
            else:
                in_expandable = False
            in_quote = True
            out.append(line)
            continue
        if in_quote and line.strip():
            out.append("")
        in_quote = in_expandable = False
        out.append(line)
    return "\n".join(out)


def markdown_to_html(text: str) -> str:
    body = text.removesuffix(MEMORY_SUFFIX)
    return _render(_prepare_quotes(body)).strip() + (MEMORY_SUFFIX if body != text else "")


_MD_SPECIAL = re.compile(r"([\\`*_\[\]{}()<>#+\-.!|~=&])")


def quote_markdown(text: str) -> str:
    """Текст целиком в цитате (Markdown для markdown_to_html); символы разметки внутри — как есть."""
    return "\n".join("> " + _MD_SPECIAL.sub(r"\\\1", line) for line in text.split("\n"))


_INLINE = {"bold": ("**", "**"), "italic": ("*", "*"), "underline": ("__", "__"),
           "strikethrough": ("~~", "~~"), "spoiler": ("||", "||"), "code": ("`", "`")}
_QUOTE_OPEN = {"blockquote": "\x00Q", "expandable_blockquote": "\x00X"}
_QUOTE_CLOSE = "\x00E"


def _markers(entity, text: str) -> tuple[str, str] | None:
    kind = entity.type
    if kind in _INLINE:
        return _INLINE[kind]
    if kind == "pre":
        return f"```{entity.language or ''}\n", "\n```"
    if kind == "text_link" and entity.url and entity.url not in text:
        return "[", f"]({entity.url})"
    if kind == "text_mention" and entity.user is not None:
        return "[", f"](tg://user?id={entity.user.id})"
    if kind in _QUOTE_OPEN:
        return _QUOTE_OPEN[kind], _QUOTE_CLOSE
    if kind == "custom_emoji" and entity.custom_emoji_id:
        return "![", f"](tg://emoji?id={entity.custom_emoji_id})"
    return None


def entities_to_markdown(text: str, entities, preview_url: str | None = None) -> str:
    """Текст с разметкой Telegram (entities, смещения в UTF-16) → Markdown из шапки модуля."""
    if not text:
        return text
    raw = text.encode("utf-16-le")

    def piece(start: int, end: int) -> str:
        return raw[start * 2:end * 2].decode("utf-16-le", errors="replace")

    events = []
    for idx, entity in enumerate(entities or []):
        markers = _markers(entity, text)
        if markers is None:
            continue
        start, end = entity.offset, entity.offset + entity.length
        if entity.type in _INLINE or entity.type in ("text_link", "text_mention"):
            inner = piece(start, end)
            start += len(inner[:len(inner) - len(inner.lstrip())].encode("utf-16-le")) // 2
            end -= len(inner[len(inner.rstrip()):].encode("utf-16-le")) // 2
            if end <= start:
                continue
        events.append((start, 1, (-(end - start), idx), markers[0]))
        events.append((end, 0, (-start, end - start, -idx), markers[1]))
    events.sort(key=lambda e: (e[0], e[1], e[2]))
    out, pos = [], 0
    for at, _, _, marker in events:
        out.append(piece(pos, at))
        out.append(marker)
        pos = at
    out.append(piece(pos, len(raw) // 2))
    result = _quote_lines("".join(out))
    if preview_url and preview_url not in result:
        result += f"\n(превью ссылки: {preview_url})"
    return result


def _quote_lines(text: str) -> str:
    """Метки цитат → «> » / «>! » в начале каждой строки цитаты."""
    if "\x00" not in text:
        return text
    out, prefix, line_start, i = [], "", True, 0
    while i < len(text):
        tag = text[i:i + 2]
        if tag in ("\x00Q", "\x00X"):
            if not line_start:
                out.append("\n")
                line_start = True
            prefix = "> " if tag == "\x00Q" else ">! "
            i += 2
            continue
        if tag == _QUOTE_CLOSE:
            prefix = ""
            i += 2
            if i < len(text) and text[i] != "\n":
                out.append("\n")
                line_start = True
            continue
        if line_start and prefix:
            out.append(prefix)
        out.append(text[i])
        line_start = text[i] == "\n"
        i += 1
    return "".join(out)


TG_LIMIT = 4096
_FENCE_RE = re.compile(r"^\s*(```|~~~)(\S*)")
FENCE_RESERVE = 40


def split_message(text: str, limit: int = TG_LIMIT) -> list[str]:
    """Режет по абзацам, затем по строкам, затем по словам, затем жёстко — части не длиннее limit.
    Блок кода, разрезанный границей, закрывается в конце части и открывается снова в следующей."""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    if "```" not in text and "~~~" not in text:
        return _split(text, limit)
    parts, opened = [], ""
    for part in _split(text, limit - FENCE_RESERVE):
        part = f"{opened}\n{part}" if opened else part
        opened = ""
        for line in part.split("\n"):
            match = _FENCE_RE.match(line)
            if match is None:
                continue
            if not opened:
                opened = match[1] + match[2]
            elif match[1] == opened[:3] and not match[2]:
                opened = ""
        parts.append(f"{part}\n{opened[:3]}" if opened else part)
    return parts


def _split(text: str, limit: int) -> list[str]:
    parts: list[str] = []
    current = ""
    for block in re.split(r"(\n\n)", text):
        if len(current) + len(block) <= limit:
            current += block
            continue
        if current.strip():
            parts.append(current.strip())
        current = ""
        while len(block) > limit:
            cut = block.rfind("\n", 0, limit)
            if cut <= limit // 2:
                cut = block.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            parts.append(block[:cut].strip())
            block = block[cut:]
        current = block
    if current.strip():
        parts.append(current.strip())
    return [p for p in parts if p]
