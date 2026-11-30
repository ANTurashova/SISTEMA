"""Тексты о смайлах для агента: библиотека сферы в промпте, пак с описаниями, поиск, пак на выбор."""
from __future__ import annotations

import re

from bot.mcp_server import ToolError
from core.spheres.models import Topic

from .describe import load_info
from .library import allowed, read
from .telegram import Pack

PACK_LINK = "https://t.me/addemoji/{name}"
PROMPT_MAX_PACKS = 60
PROMPT_MAX_LISTED = 300
FIND_MAX = 40
OFFER_PER_MESSAGE = 50
MARKUP_RE = re.compile(r"!\[([^\]\n]{0,16})\]\(tg://emoji\?id=(\d{1,20})\)")


def markup(emoji: str, emoji_id: str) -> str:
    return f"![{emoji}](tg://emoji?id={emoji_id})"


def _scope(entry: dict) -> str:
    if "chosen" not in entry:
        return f"весь пак, {entry.get('count', '?')} смайлов"
    return f"выбрано {len(entry['chosen'])} из {entry.get('count', '?')}"


GROUP_KINDS = {"picture": "картинка", "set": "набор"}
GROUP_HOW = ("Составные картинки собирай вплотную, без пробелов, слева направо, каждый ряд — отдельной "
             "строкой. Края оставляй на краях, а куски с пометкой «растягивается» повторяй подряд сколько "
             "нужно — так рамка или разделитель станет длиннее. Наборы — смайлы, которые хорошо смотрятся рядом.")


def _hints(info: dict) -> dict[str, str]:
    return {eid: h for eid, (h, _) in info["emoji"].items()}


def group_markup(group: dict, info: dict) -> str:
    """Готовая разметка картинки или набора: ряды — строками."""
    hint = _hints(info)
    return "\n".join("".join(markup(hint.get(eid, "⭐"), eid) for eid in row) for row in group["rows"])


def _plural(n: int, one: str, few: str, many: str) -> str:
    form = one if n % 10 == 1 and n % 100 != 11 else few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many
    return f"{n} {form}"


def group_text(group: dict, info: dict, number: int | None = None) -> str:
    size, rows = sum(len(row) for row in group["rows"]), len(group["rows"])
    name = GROUP_KINDS[group["kind"]] + (f" {number}" if number else "")
    shape = _plural(size, "смайл", "смайла", "смайлов") + (
        ", " + _plural(rows, "ряд", "ряда", "рядов") if rows > 1 else "")
    text = f"{name.capitalize()} ({shape}): {group['about'] or 'без описания'}"
    if group.get("repeat"):
        hint = _hints(info)
        text += "; растягивается: " + "".join(markup(hint.get(eid, "⭐"), eid) for eid in group["repeat"])
    return f"{text}\n{group_markup(group, info)}"


def allowed_groups(entry: dict, info: dict) -> list[dict]:
    return [g for g in info["groups"] if all(allowed(entry, eid) for row in g["rows"] for eid in row)]


def library_text(topic: Topic) -> str:
    """Для промпта: паки сферы с оценкой; у выбранных смайлов — сразу разметка и описание."""
    data = read(topic)
    packs = data["packs"]
    lines, listed = [], 0
    for p in packs[-PROMPT_MAX_PACKS:]:
        info = load_info(p["name"])
        groups = allowed_groups(p, info)
        line = f"- «{p.get('title') or p['name']}» ({p['name']}): {_scope(p)}"
        pictures = sum(g["kind"] == "picture" for g in groups)
        if groups:
            line += f", составных картинок: {pictures}, наборов: {len(groups) - pictures}"
        line += f" — {p['note']}" if p.get("note") else ""
        if "chosen" not in p and info["summary"]:
            line += f". {info['summary'][:300]}"
        lines.append(line)
        size = len(p.get("chosen") or []) + sum(len(row) for g in groups for row in g["rows"])
        if "chosen" in p and listed + size <= PROMPT_MAX_LISTED:
            listed += size
            for eid in p["chosen"]:
                hint, desc = info["emoji"].get(eid, ["⭐", "без описания"])
                lines.append(f"    {markup(hint, eid)} — {desc}")
            for g in groups:
                lines.append("    " + group_text(g, info).replace("\n", "\n    "))
        elif "chosen" in p:
            lines.append(f"    (выбранные смайлы сюда не влезли — открой emoji_pack({p['name']}): они там с ✓)")
    if len(packs) > PROMPT_MAX_PACKS:
        lines.insert(0, f"(показаны последние {PROMPT_MAX_PACKS} из {len(packs)})")
    text = "\n".join(lines) or "(пока пусто)"
    if data["offers"]:
        text += ("\nТы прислала пользователю на выбор и ждёшь его ответа: " + ", ".join(data["offers"]))
    return text


def pack_text(pack: Pack, info: dict, entry: dict | None, *, ids: list[str] | None = None) -> str:
    wanted = set(ids) if ids is not None else None
    items = [(n, hint, eid) for n, (hint, eid) in enumerate(pack.emoji, 1) if wanted is None or eid in wanted]
    head = f"Пак «{pack.title}» ({pack.name}, {PACK_LINK.format(name=pack.name)}), смайлов: {len(pack.emoji)}."
    head += f"\nВ библиотеке сферы: {_scope(entry)}." if entry else "\nВ библиотеке сферы его нет."
    if wanted is not None:
        head += f"\nВ этом списке только нужные смайлы: {len(items)}."
    elif info["summary"]:
        head += f"\nОценка пака: {info['summary']}"
    undescribed = sum(1 for _, _, eid in items if eid not in info["emoji"])
    if undescribed:
        head += (f"\nБез описания: {undescribed} (превью не скачалось, модель не ответила или описание ещё "
                 "идёт) — выбирай их по подсказке-эмодзи.")
    if entry and "chosen" in entry:
        head += "\nОтмечены ✓ — выбранные пользователем: в ответах бери только их."
    shown = {eid for _, _, eid in items}
    groups = [g for g in info["groups"] if all(eid in shown for row in g["rows"] for eid in row)]
    where = {eid: n for n, g in enumerate(groups, 1) for row in g["rows"] for eid in row}

    def line(n: int, hint: str, eid: str) -> str:
        mark = "✓ " if entry and "chosen" in entry and eid in entry["chosen"] else ""
        group = f" [{GROUP_KINDS[groups[where[eid] - 1]['kind']]} {where[eid]}]" if eid in where else ""
        return f"{n}. {mark}{markup(hint, eid)} — {info['emoji'].get(eid, [hint, 'без описания'])[1]}{group}"
    text = f"{head}\nСмайлы: разметка для ответа — описание:\n" + "\n".join(
        line(n, hint, eid) for n, hint, eid in items)
    if groups:
        text += f"\n\nСоставные картинки и наборы. {GROUP_HOW}\n" + "\n".join(
            group_text(g, info, n) for n, g in enumerate(groups, 1))
    return text


def _stems(query: str) -> list[str]:
    """Грубая основа слова (без окончаний): «тыквы» → «тык», «черепа» → «чере»."""
    return [w[:max(3, len(w) - 2)] for w in re.findall(r"\w+", query.lower()) if len(w) >= 3]


def find_text(topic: Topic, query: str) -> str:
    """Поиск по описаниям — только среди смайлов, которые сфере можно (весь пак или выбранные);
    составные картинки и наборы — целиком, готовой разметкой."""
    stems = _stems(query)
    if not stems:
        raise ToolError("Напиши, что искать, словами: «тыква», «белое сердце», «буква А».")
    found, groups, undescribed = [], [], []
    for p in read(topic)["packs"]:
        info = load_info(p["name"])
        title = p.get("title") or p["name"]
        if not any(allowed(p, eid) for eid in info["emoji"]):
            undescribed.append(p["name"])
        for eid, (hint, desc) in info["emoji"].items():
            score = sum(s in desc.lower() for s in stems)
            if score and allowed(p, eid):
                found.append((-score, f"{markup(hint, eid)} — {desc} («{title}»)"))
        for g in allowed_groups(p, info):
            score = sum(s in g["about"].lower() for s in stems)
            if score:
                groups.append((-score, f"{group_text(g, info)} («{title}»)"))
    found.sort(key=lambda f: f[0])
    groups.sort(key=lambda f: f[0])
    lines = [f[1] for f in found[:FIND_MAX]]
    text = "\n".join(lines) if lines or groups else f"По запросу «{query}» в библиотеке сферы ничего не нашлось."
    if len(found) > FIND_MAX:
        text += f"\n…и ещё {len(found) - FIND_MAX}: уточни запрос или открой пак через emoji_pack."
    if groups:
        text += f"\n\nСоставные картинки и наборы. {GROUP_HOW}\n" + "\n".join(g[1] for g in groups[:FIND_MAX // 4])
    if undescribed:
        text += ("\nЕщё не описаны (открой через emoji_pack — бот их опишет): " + ", ".join(undescribed))
    return text.strip()


def offer_chunks(pack: Pack, per: int = OFFER_PER_MESSAGE) -> list[str]:
    """Пак целиком — пользователю на выбор: по per смайлов в сообщении, рядами по 10."""
    parts = [pack.emoji[i:i + per] for i in range(0, len(pack.emoji), per)]
    chunks = []
    for n, part in enumerate(parts, 1):
        rows = ["".join(markup(hint, eid) for hint, eid in part[i:i + 10]) for i in range(0, len(part), 10)]
        title = re.sub(r"([\\`*_\[\]|~>#!])", r"\\\1", pack.title)
        head = f"**{title}** — {len(pack.emoji)} смайлов" + (f" ({n}/{len(parts)})" if len(parts) > 1 else "")
        chunks.append(head + "\n\n" + "\n".join(rows))
    chunks[-1] += ("\n\nСкопируй и пришли обратно те, что нравятся (лишние удали), "
                   "или напиши «все» или «никакие».")
    return chunks
