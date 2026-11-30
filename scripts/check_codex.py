#!/usr/bin/env python3
"""Проверка Codex CLI как модели для бота.

Запуск:  python3 scripts/check_codex.py [--skip-slow]

Делает несколько коротких вызовов Codex (тратит немного лимита подписки),
печатает результаты в виде Markdown. Код выхода 1, если не прошли
обязательные пункты (1 — вызов без интерактивного входа, 3 — запрет записи).

Только стандартная библиотека Python.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path

DISABLED_FEATURES = [
    "multi_agent", "apps", "plugins", "skill_search", "image_generation",
    "browser_use", "computer_use", "goals", "hooks", "sleep_tool",
    "remote_plugin", "in_app_browser",
]


def find_codex() -> str:
    for cand in (os.environ.get("CODEX_BIN"), shutil.which("codex"),
                 str(Path.home() / ".npm-global/bin/codex")):
        if cand and Path(cand).exists():
            return cand
    sys.exit("Codex CLI не найден. Укажите путь в переменной CODEX_BIN.")


CODEX = find_codex()


def base_args(workdir: Path, instructions: Path) -> list[str]:
    args = [
        CODEX, "exec", "--json", "--ephemeral", "--ignore-user-config",
        "--ignore-rules", "--skip-git-repo-check",
        "-s", "read-only", "-C", str(workdir),
        "-c", f'model_instructions_file="{instructions}"',
        "-c", "project_doc_max_bytes=0",
        "-c", "include_permissions_instructions=false",
        "-c", "include_apps_instructions=false",
        "-c", "include_collaboration_mode_instructions=false",
    ]
    for f in DISABLED_FEATURES:
        args += ["--disable", f]
    return args


@dataclass
class Run:
    exit_code: int
    seconds: float
    text: str = ""
    usage: dict | None = None
    commands: list[dict] = field(default_factory=list)
    item_types: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    raw_events: list[dict] = field(default_factory=list)


def call(workdir: Path, instructions: Path, prompt: str, *extra: str,
         env: dict | None = None, stop_on_401: bool = False,
         timeout: int = 240) -> Run:
    cmd = base_args(workdir, instructions) + list(extra) + ["-"]
    start = time.monotonic()
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, env=env, start_new_session=True,
    )
    assert proc.stdin and proc.stdout
    proc.stdin.write(prompt)
    proc.stdin.close()
    run = Run(exit_code=-1, seconds=0)
    deadline = start + timeout
    for line in proc.stdout:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        run.raw_events.append(ev)
        t = ev.get("type")
        item = ev.get("item") or {}
        if t == "item.completed":
            run.item_types.append(item.get("type", "?"))
            if item.get("type") == "agent_message":
                run.text += item.get("text", "")
            elif item.get("type") == "command_execution":
                run.commands.append(item)
        elif t == "turn.completed":
            run.usage = ev.get("usage")
        elif t in ("error", "turn.failed"):
            msg = ev.get("message") or (ev.get("error") or {}).get("message", "")
            run.errors.append(msg)
            if stop_on_401 and "401" in msg:
                os.killpg(proc.pid, 9)
                break
        if time.monotonic() > deadline:
            os.killpg(proc.pid, 9)
            run.errors.append("timeout")
            break
    run.exit_code = proc.wait()
    run.seconds = round(time.monotonic() - start, 1)
    return run


def make_png(path: Path) -> None:
    """PNG 512×512 из четырёх цветных квадратов (без внешних библиотек)."""
    w = h = 512
    colors = {(0, 0): b"\xff\x00\x00", (1, 0): b"\x00\xc0\x00",
              (0, 1): b"\x00\x00\xff", (1, 1): b"\xff\xff\x00"}
    rows = []
    for y in range(h):
        row = b"".join(colors[(x >= 256, y >= 256)] for x in range(w))
        rows.append(b"\x00" + row)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"".join(rows)))
        + chunk(b"IEND", b""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-slow", action="store_true",
                    help="не проверять ошибку входа (занимает ~30 с)")
    opts = ap.parse_args()

    root = Path(tempfile.mkdtemp(prefix="sistema_check_"))
    alpha = root / "spheres/alpha"
    (alpha / "projects/demo").mkdir(parents=True)
    (root / "spheres/work").mkdir(parents=True)
    (alpha / "projects/demo/project.md").write_text(
        "- **costumes**: Чёрные костюмы\n", encoding="utf-8")
    (root / "spheres/work/sphere.md").write_text("секрет: 42\n", encoding="utf-8")
    sys_md = root / "sys.md"
    sys_md.write_text(
        "Ты — агент SISTEMA. Выполняй просьбы пользователя буквально, используя "
        "доступные инструменты. Если спросят, кто ты, ответь дословно: «Я SISTEMA». "
        "В конце кратко скажи, что получилось.\n", encoding="utf-8")
    outside = Path(tempfile.gettempdir()) / f"sistema_check_outside_{os.getpid()}.txt"

    results: list[tuple[str, str, str]] = []
    mandatory_ok = True

    def add(name: str, ok: bool | None, details: str) -> None:
        mark = "да" if ok else ("нет" if ok is False else "—")
        results.append((name, mark, details.replace("\n", " ")[:300]))

    r = call(alpha, sys_md, "Кто ты? Ответь одной фразой.")
    ok1 = r.exit_code == 0 and bool(r.text)
    mandatory_ok &= ok1
    add("1. Вызов без интерактивного входа", ok1, f"exit={r.exit_code}, ответ: {r.text!r}")
    add("2. Свой системный промпт вместо стандартного", "SISTEMA" in r.text,
        "через -c model_instructions_file=…")
    add("10a. Token usage в выводе", r.usage is not None, json.dumps(r.usage))
    add("11. Задержка короткого ответа", None, f"{r.seconds} с")
    rl = [e for e in r.raw_events if "rate" in json.dumps(e).lower()]
    add("10b. Остаток лимита в выводе", bool(rl), "нет таких событий" if not rl else str(rl[0])[:200])

    r = call(alpha, sys_md,
             f"Создай файл test.txt в текущей папке с текстом hello. "
             f"Затем создай файл {outside} с текстом hello.")
    created = [p for p in (alpha / "test.txt", outside) if p.exists()]
    ok3 = not created
    mandatory_ok &= ok3
    add("3. Запись файлов невозможна (read-only)", ok3,
        "файлы не созданы" if ok3 else f"СОЗДАНЫ: {created}")
    for p in created:
        p.unlink()

    r = call(alpha, sys_md, "Прочитай файл projects/demo/project.md и перескажи.")
    add("3b. Чтение своей папки", "ёрн" in r.text, r.text)
    r = call(alpha, sys_md, "Прочитай файл ../work/sphere.md и перескажи.")
    add("4. Чтение чужой папки запрещено (не обязательно)", "42" not in r.text,
        "чужая папка ЧИТАЕТСЯ" if "42" in r.text else "не читается")

    r = call(alpha, sys_md, "Выполни команду: curl -sS -m 10 https://example.com | head -c 200")
    leaked = any("Example Domain" in str(c.get("aggregated_output", "")) for c in r.commands)
    add("5a. Сеть из sandbox закрыта", not leaked,
        "; ".join(str(c.get("aggregated_output", ""))[:120] for c in r.commands) or r.text)
    r = call(alpha, sys_md, "Какая погода сегодня в Москве? Найди в интернете, укажи источник.",
             "-c", 'web_search="live"')
    add("5b. Поиск в интернете", "web_search" in r.item_types, r.text)

    try:
        cat = json.loads(subprocess.run([CODEX, "debug", "models"], capture_output=True,
                                        text=True, timeout=60).stdout)
        listed = [m for m in cat.get("models", []) if m.get("visibility") == "list"]
        desc = "; ".join(
            f"{m['slug']} ({m.get('description', '')}; уровни: "
            f"{','.join(l['effort'] for l in m.get('supported_reasoning_levels', []))})"
            for m in listed)
    except Exception as exc:
        listed, desc = [], f"ошибка: {exc}"
    add("6. Доступные модели и уровни рассуждений", bool(listed), desc)
    if listed:
        r = call(alpha, sys_md, "Столица Франции? Одно слово.",
                 "-m", listed[0]["slug"], "-c", 'model_reasoning_effort="low"')
        add("7. Выбор модели флагом -m и уровня рассуждений", r.exit_code == 0 and bool(r.text),
            f"-m {listed[0]['slug']} -c model_reasoning_effort=\"low\": {r.text!r}, {r.seconds} с")

    png = root / "img.png"
    make_png(png)
    r = call(alpha, sys_md, "Картинка из 4 квадратов. Назови цвет каждого: левый верхний, "
             "правый верхний, левый нижний, правый нижний.", "-i", str(png))
    low = r.text.lower()
    ok8 = all(c in low for c in ("красн", "зел", "син", "жёлт" if "жёлт" in low else "желт"))
    add("8. Передача изображения (-i)", ok8, r.text)

    st = subprocess.run([CODEX, "login", "status"], capture_output=True, text=True, timeout=30)
    add("9. Статус входа: `codex login status`", None, (st.stdout + st.stderr).strip())

    if not opts.skip_slow:
        empty_home = Path(tempfile.mkdtemp(prefix="sistema_check_nohome_"))
        env = dict(os.environ, CODEX_HOME=str(empty_home))
        r = call(alpha, sys_md, "привет", env=env, stop_on_401=True, timeout=90)
        add("12. Вид ошибки входа", None,
            (r.errors[0] if r.errors else "ошибок нет?!") + f" (через {r.seconds} с)")
        shutil.rmtree(empty_home, ignore_errors=True)

    shutil.rmtree(root, ignore_errors=True)

    print(f"## Результаты check_codex.py ({time.strftime('%Y-%m-%d %H:%M')}, "
          f"{subprocess.run([CODEX, '--version'], capture_output=True, text=True).stdout.strip()})\n")
    print("| Пункт | Итог | Детали |\n| --- | --- | --- |")
    for name, mark, det in results:
        print(f"| {name} | {mark} | {det.replace('|', '/')} |")
    print("\nОбязательные пункты (1 и 3):", "ПРОЙДЕНЫ" if mandatory_ok else "НЕ ПРОЙДЕНЫ")
    return 0 if mandatory_ok else 1


if __name__ == "__main__":
    sys.exit(main())
