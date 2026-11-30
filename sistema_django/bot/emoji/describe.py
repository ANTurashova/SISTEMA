"""Описания смайлов: бот скачивает только нужные превью, собирает листы с номерами
и показывает их модели. Описания общие для всей системы
(sistema_data/emoji/): они зависят только от пака.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import shutil
import uuid
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from core.spheres.models import Topic
from sistema_django import paths

from .library import write_json
from .telegram import Pack

if TYPE_CHECKING:
    from bot.runner import Runner
    from core.runs.models import TaskRun

log = logging.getLogger(__name__)

_pack_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
DESCRIBE_VERSION = 3

CELL, COLS, PER_SHEET, PAD, LABEL = 100, 8, 40, 8, 22
SHEET_BG, LABEL_COLOR = (112, 112, 112), (255, 225, 0)
SEAM_COVER, SEAM_DIFF = 0.5, 30
SEAM_ROWS, SEAM_SHEETS = 10, 4

LOOK_RULES = """\
Ты описываешь премиум-смайлы Telegram, чтобы по описаниям их можно было подбирать для оформления
постов. На картинках — листы со смайлами одного пака, возможно, только с частью пака. Номера —
позиции в паке; пропуски означают, что этих смайлов нет на листах. В ряду смайлы стоят вплотную, как
в сообщении; над каждым жёлтым — его номер, риски в полосе с номерами — границы смайлов. Серый фон —
не часть смайла. Многие смайлы анимированные, здесь один кадр — описывай то, что видно.

Описание каждого смайла — по-русски, 10–30 слов, чтобы по одному тексту можно было представить смайл
и понять, куда его поставить:
- что изображено: персонаж или предмет, поза, выражение лица, действие;
- цвета и детали: волосы, одежда, предметы в руках, фон, обводка, блёстки, свечение;
- настроение и к чему подходит: приветствие, радость, грусть, любовь, праздник, заголовок,
  разделитель, маркер списка…
Надпись на смайле — дословно, в кавычках. Буква, цифра или знак (такими собирают слова) — начни с
этого: «буква "А", красная с блёстками…», «цифра "7"…», «знак "!"…». Подсказка Telegram (похожий
обычный эмодзи) бывает неточной — верь картинке. Не выдумывай: что не разобрать — так и напиши.

Составные картинки. Часто несколько смайлов вместе — одна картинка: панорама из 2–5 смайлов подряд,
иногда сетка в несколько рядов (обычно по порядку рядами: 1-2-3 / 4-5-6). Признаки: изображение
обрывается на краю смайла и продолжается в соседнем, общий фон. Описание такого куска начни с
«часть картинки: …» и скажи, какая часть (левый край, середина, правый край, верх…) и что на ней.
Каждый кусок — отдельный смайл, и картинку можно растягивать: у рамки, бордюра, разделителя,
гирлянды средний кусок часто повторяется без шва ([=] → [====]). Такие куски перечисли в "repeat"
картинки — только если повтор подряд выглядит цельно (узор на правом краю куска продолжается в его
левом крае). Края и неповторяемые середины (центральный крест, луна, персонаж) в repeat не пиши.
Ещё бывают наборы: смайлы задуманы стоять рядом, но и по отдельности цельные — глаза и рот, слово
по частям, уголки рамки, сердечки разных цветов в ряд, персонаж с репликой.
Бот сравнил края соседних смайлов и показывает кандидатов на последних листах «стыки» — там
каждая цепочка подряд идущих смайлов стоит отдельным рядом, вплотную. Проверь их глазами: совпасть может и просто одинаковый тёмный
фон. Ищи и сам — по основным листам. Собирай только картинки, все части которых видно; не угадывай
пропущенные части и не соединяй фрагменты через пропуски.

Если показан весь пак, оцени его в 2–3 фразах: стиль, цвета, к каким темам и постам подходит,
есть ли составные картинки и буквы. Если показана часть, оставь summary пустым.

Ответ — только JSON, без пояснений:
{"summary": "…", "emoji": {"1": "…", "2": "…"},
 "groups": [{"kind": "picture", "rows": [[17, 18, 19]], "repeat": [18], "about": "что на картинке целиком"},
            {"kind": "set", "rows": [[40, 41]], "about": "что это за набор"}]}
picture — цельная картинка: rows — её ряды сверху вниз, в каждом номера слева направо; repeat —
куски, которые можно повторять, чтобы растянуть картинку (нет таких — "repeat": []). set — набор:
rows — как его красиво поставить. about — 10–30 слов: что изображено, цвета, настроение, к чему
подходит. Составных картинок и наборов нет — "groups": []."""


def info_file(name: str) -> Path:
    return paths.data_dir() / "emoji" / f"{name}.json"


def load_info(name: str) -> dict:
    """{"version", "emoji_versions"?: {id: версия}, "title", "summary",
    "emoji": {id: [похожий эмодзи, описание]},
    "groups": [{"kind": picture|set, "rows": [[id, …], …], "repeat"?: [id, …], "about"}]}."""
    try:
        data = json.loads(info_file(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    emoji = {k: v for k, v in (data.get("emoji") or {}).items() if isinstance(v, list) and len(v) == 2}
    groups = [g for g in data.get("groups") or [] if isinstance(g, dict) and g.get("kind") in ("picture", "set")
              and isinstance(g.get("rows"), list) and all(isinstance(r, list) for r in g["rows"])]
    version = data.get("version") if isinstance(data.get("version"), int) else 1
    versions = data.get("emoji_versions")
    versions = {k: v for k, v in versions.items() if k in emoji and type(v) is int} if isinstance(versions, dict) else {}
    return {"version": version, "emoji_versions": versions,
             "title": str(data.get("title", "")), "summary": str(data.get("summary", "")),
             "emoji": emoji, "groups": groups}


def _missing(pack: Pack, info: dict, ids: list[str] | None) -> list[tuple[int, str, str]]:
    wanted = set(ids) if ids is not None else None
    return [(n, hint, eid) for n, (hint, eid) in enumerate(pack.emoji, 1)
            if (wanted is None or eid in wanted) and
            (eid not in info["emoji"] or info["emoji_versions"].get(eid, info["version"]) < DESCRIBE_VERSION)]


def stale(pack: Pack, info: dict, ids: list[str] | None = None) -> bool:
    """Нужным смайлам не хватает актуальных описаний. None — весь пак."""
    return bool(_missing(pack, info, ids))


def _open(data: bytes):
    from PIL import Image
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        return None
    img = img.convert("RGBA")
    if img.size != (CELL, CELL):
        img = img.resize((CELL, CELL))
    return img


def seams(items: list[tuple[int, bytes]]) -> list[list[int]]:
    """Цепочки подряд идущих смайлов, у которых правый край одного продолжается в левом краю
    следующего (непрозрачны и одного цвета) — кандидаты в составную картинку."""
    imgs = [(num, _open(data)) for num, data in items]
    chains: list[list[int]] = []
    for (n1, a), (n2, b) in zip(imgs, imgs[1:]):
        if a is None or b is None or n2 != n1 + 1:
            continue
        both = diff = 0
        for y in range(CELL):
            pa, pb = a.getpixel((CELL - 1, y)), b.getpixel((0, y))
            if pa[3] > 128 and pb[3] > 128:
                both += 1
                diff += sum(abs(pa[i] - pb[i]) for i in range(3)) / 3
        if both >= CELL * SEAM_COVER and diff / both < SEAM_DIFF:
            if chains and chains[-1][-1] == n1:
                chains[-1].append(n2)
            else:
                chains.append([n1, n2])
    return chains


def _sheet(rows: list[list[tuple[int, bytes]]], path: Path) -> Path:
    """Лист: ряды смайлов вплотную, над каждым рядом — номера и риски на границах."""
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.load_default(size=18)
    width = 2 * PAD + COLS * CELL
    sheet = Image.new("RGB", (width, PAD + len(rows) * (LABEL + CELL + PAD)), SHEET_BG)
    draw = ImageDraw.Draw(sheet)
    for r, row in enumerate(rows):
        y = PAD + r * (LABEL + CELL + PAD)
        for c, (num, data) in enumerate(row):
            x = PAD + c * CELL
            draw.line([(x, y), (x, y + LABEL - 2)], fill=LABEL_COLOR, width=2)
            draw.text((x + 5, y), str(num), fill=LABEL_COLOR, font=font)
            img = _open(data)
            if img is not None:
                sheet.paste(img, (x, y + LABEL), img)
    sheet.save(path)
    return path


def make_sheets(items: list[tuple[int, bytes]], folder: Path,
                chains: list[list[int]] | None = None) -> list[Path]:
    """Листы с пронумерованными смайлами (по PER_SHEET на лист) и, если есть кандидаты в
    составные картинки, последние листы «стыки»: каждая цепочка — отдельным рядом."""
    folder.mkdir(parents=True, exist_ok=True)
    sheets = []
    rows: list[list[tuple[int, bytes]]] = []
    for item in items:
        if not rows or len(rows[-1]) == COLS or item[0] != rows[-1][-1][0] + 1:
            rows.append([])
        rows[-1].append(item)
    per_sheet = PER_SHEET // COLS
    for start in range(0, len(rows), per_sheet):
        sheets.append(_sheet(rows[start:start + per_sheet], folder / f"sheet-{len(sheets) + 1}.png"))
    by_num = dict(items)
    rows = [[(n, by_num[n]) for n in chain[i:i + COLS]] for chain in chains or [] for i in range(0, len(chain), COLS)]
    for start in range(0, min(len(rows), SEAM_ROWS * SEAM_SHEETS), SEAM_ROWS):
        sheets.append(_sheet(rows[start:start + SEAM_ROWS], folder / f"seams-{start // SEAM_ROWS + 1}.png"))
    return sheets


def _parse(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("нет JSON")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict) or not isinstance(data.get("emoji"), dict):
        raise ValueError("нет описаний")
    return data


def _groups(raw, ids: dict[int, str]) -> list[dict]:
    """Составные картинки и наборы из ответа модели: номера → id; кривые пропускаем."""
    groups = []
    for g in raw if isinstance(raw, list) else []:
        if not isinstance(g, dict) or g.get("kind") not in ("picture", "set") or not isinstance(g.get("rows"), list):
            continue
        if not all(isinstance(row, list) and row and all(type(n) is int and n in ids for n in row)
                   for row in g["rows"]) or sum(map(len, g["rows"])) < 2:
            continue
        rows = [[ids[n] for n in row] for row in g["rows"]]
        about = g.get("about").strip()[:300] if isinstance(g.get("about"), str) else ""
        group = {"kind": g["kind"], "rows": rows, "about": about}
        pieces = {eid for row in rows for eid in row}
        raw_repeat = g.get("repeat") if isinstance(g.get("repeat"), list) else []
        repeat = [ids[n] for n in raw_repeat if isinstance(n, int) and ids.get(n) in pieces]
        if g["kind"] == "picture" and repeat:
            group["repeat"] = list(dict.fromkeys(repeat))
        groups.append(group)
    return groups


async def describe(runner: Runner, topic: Topic, pack: Pack, parent: TaskRun | None = None, *,
                   ids: list[str] | None = None) -> dict:
    """Доописать только указанные смайлы (None — весь пак), не трогая прочие записи кэша."""
    async with _pack_locks[pack.name]:
        info = await asyncio.to_thread(load_info, pack.name)
        missing = _missing(pack, info, ids)
        if not missing or runner.packs is None:
            return info
        async with runner.emoji_slots:
            return await _describe_missing(runner, topic, pack, parent, info, missing)


async def _describe_missing(runner: Runner, topic: Topic, pack: Pack, parent: TaskRun | None,
                            info: dict, missing: list[tuple[int, str, str]]) -> dict:
    assert runner.packs is not None
    try:
        previews = await runner.packs.previews(pack.name, [eid for _, _, eid in missing])
    except Exception as exc:
        log.warning("emoji previews of %s failed: %s", pack.name, exc)
        return info
    items = [(n, hint, eid) for n, hint, eid in missing if eid in previews]
    if not items:
        return info
    numbered = [(n, previews[eid]) for n, _, eid in items]
    folder = paths.tmp_dir() / f"emoji-{uuid.uuid4().hex}"
    try:
        chains = await asyncio.to_thread(seams, numbered)
        sheets = await asyncio.to_thread(make_sheets, numbered, folder, chains)
        hints = ", ".join(f"{n} {hint}" for n, hint, _ in items)
        main = sum(sheet.name.startswith("sheet-") for sheet in sheets)
        prompt = (f"Пак «{pack.title}» ({pack.name}), показано {len(items)} из {len(pack.emoji)} "
                  f"смайлов на {main} лист(ах). Подсказки Telegram по номерам: {hints}")
        if chains:
            prompt += (f"\nКандидаты по стыкам краёв (листы «стыки» — последние {len(sheets) - main}): "
                       + "; ".join(f"{c[0]}–{c[-1]}" for c in chains))
        text = await runner.look(topic, sheets, LOOK_RULES, prompt, parent)
    finally:
        await asyncio.to_thread(shutil.rmtree, folder, ignore_errors=True)
    try:
        data = _parse(text or "")
    except ValueError as exc:
        log.warning("emoji descriptions of %s failed: %s", pack.name, exc)
        return info
    refreshed = set()
    for n, hint, eid in items:
        desc = data["emoji"].get(str(n))
        if isinstance(desc, str) and desc.strip():
            info["emoji"][eid] = [hint, desc.strip()[:300]]
            info["emoji_versions"][eid] = DESCRIBE_VERSION
            refreshed.add(eid)
    if refreshed:
        info["groups"] = [g for g in info["groups"]
                          if not all(eid in refreshed for row in g["rows"] for eid in row)]
        info["groups"] += _groups(data.get("groups"), {n: eid for n, _, eid in items if eid in refreshed})
    summary = data.get("summary")
    if isinstance(summary, str) and summary.strip() and len(items) == len(pack.emoji):
        info["summary"] = summary.strip()[:600]
    info["title"] = pack.title
    if all(info["emoji_versions"].get(eid, info["version"]) == DESCRIBE_VERSION for eid in info["emoji"]):
        info.update(version=DESCRIBE_VERSION, emoji_versions={})
    await asyncio.to_thread(write_json, info_file(pack.name), info)
    return info
