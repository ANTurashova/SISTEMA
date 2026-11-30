"""Адаптер Codex на фейковом бинарнике: флаги, ошибка входа, лимит, таймаут."""
from __future__ import annotations

import json
import sys

import pytest

from bot.llm.base import ModelRequest
from bot.llm.codex import CodexAdapter

FAKE = r'''
import json, os, sys, time
mode = os.environ.get("FAKE_CODEX_MODE", "ok")
prompt = sys.stdin.read()
open(os.environ["FAKE_CODEX_ARGS"], "w").write(json.dumps(sys.argv[1:]))
def ev(**e): print(json.dumps(e), flush=True)
ev(type="thread.started", thread_id="t")
if mode == "ok":
    ev(type="item.completed", item={"type": "agent_message", "text": "черновик"})
    ev(type="item.completed", item={"type": "file_change", "status": "completed",
       "changes": [{"path": "/sandbox/app.py", "kind": "update"}]})
    ev(type="item.completed", item={"type": "agent_message", "text": "Ответ: " + prompt})
    ev(type="turn.completed", usage={"input_tokens": 7500, "cached_input_tokens": 100,
       "output_tokens": 7, "reasoning_output_tokens": 2})
elif mode == "auth":
    for i in range(10):
        ev(type="error", message="Reconnecting... (unexpected status 401 Unauthorized: Missing bearer)")
        time.sleep(1)
    sys.exit(1)
elif mode == "limit":
    ev(type="turn.failed", error={"message": "You've hit your usage limit (429)"})
    sys.exit(1)
elif mode == "sleep":
    time.sleep(60)
elif mode == "crash":
    sys.exit(3)
'''


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    script = tmp_path / "codex"
    script.write_text(f"#!{sys.executable}\n{FAKE}")
    script.chmod(0o755)
    monkeypatch.setenv("FAKE_CODEX_ARGS", str(tmp_path / "args.json"))
    return CodexAdapter(str(script))


def req(tmp_path, timeout=20, **kw) -> ModelRequest:
    return ModelRequest(system_prompt="SYS", prompt="привет", workdir=tmp_path,
                        tmp_dir=tmp_path / "run", model="gpt-6.1-terra", timeout_sec=timeout, **kw)


def args(tmp_path) -> list[str]:
    return json.loads((tmp_path / "args.json").read_text())


async def test_success_reads_last_message_and_usage(adapter, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_MODE", "ok")
    r = await adapter.invoke(req(tmp_path), "1")
    assert r.ok and r.text == "Ответ: привет"
    assert r.usage_source == "reported" and r.usage.input_tokens == 7500
    a = args(tmp_path)
    assert a[:2] == ["exec", "--json"]
    assert a[a.index("-s") + 1] == "read-only"
    assert a[a.index("-m") + 1] == "gpt-6.1-terra"
    assert a[-1] == "-" and "--ephemeral" in a and "--ignore-user-config" in a
    assert not any("astra" in x or "cyber" in x for x in a)
    assert (tmp_path / "run" / "system.md").read_text() == "SYS"


async def test_write_mode_extra_dirs_network_and_file_changes(adapter, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_MODE", "ok")
    shared = tmp_path / "sandbox"
    r = await adapter.invoke(req(tmp_path, write=True, extra_dirs=[shared], network=True), "1")
    a = args(tmp_path)
    assert a[a.index("-s") + 1] == "workspace-write"
    assert a[a.index("--add-dir") + 1] == str(shared)
    assert "sandbox_workspace_write.network_access=true" in a
    assert r.changed_files == ["/sandbox/app.py"]
    await adapter.invoke(req(tmp_path, write=True), "2")
    assert "sandbox_workspace_write.network_access=false" in args(tmp_path)


async def test_timeout_kills(adapter, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_MODE", "sleep")
    r = await adapter.invoke(req(tmp_path, timeout=1), "1")
    assert r.error.kind == "timeout"
    assert r.usage_source == "estimated"
