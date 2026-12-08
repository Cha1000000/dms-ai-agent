"""TDD tests for memory_store.py (local shared MEMORY.md with 0600 perms and line/byte caps)."""
import json
import os
import stat
import subprocess
import sys

import pytest

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PLUGIN)


@pytest.fixture
def isolated_memory(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.delenv("DMS_AGENT_MEMORY_PATH", raising=False)
    return state / "dms-agent" / "MEMORY.md"


def test_empty_memory_returns_empty_prompt_and_status(isolated_memory):
    import memory_store

    assert memory_store.memory_path() == str(isolated_memory)
    assert memory_store.load_for_prompt() == ""
    st = memory_store.status()
    assert st["exists"] is False
    assert st["lines"] == 0
    assert st["entries"] == []


def test_remember_creates_0600_file_deduplicates_and_preserves_order(isolated_memory):
    import memory_store

    r1 = memory_store.remember("Obsidian Vault находится в /home/racer/work/Obsidian/Vault")
    assert r1["added"] is True
    assert stat.S_IMODE(os.stat(isolated_memory).st_mode) == 0o600

    # Duplicate (different case/extra spaces) must not create a second bullet.
    r_dup = memory_store.remember("  obsidian vault   находится в /home/racer/work/Obsidian/Vault  ")
    assert r_dup["added"] is False
    assert r_dup["duplicate"] is True

    r2 = memory_store.remember("Основной телефон для тестов KidGuard — Tecno")
    assert r2["added"] is True

    prompt = memory_store.load_for_prompt()
    assert "Obsidian Vault" in prompt
    assert "Tecno" in prompt
    st = memory_store.status()
    assert len(st["entries"]) == 2


def test_forget_removes_by_substring_and_by_index(isolated_memory):
    import memory_store

    memory_store.remember("Факт первый про Kotlin")
    memory_store.remember("Факт второй про RuStore")
    memory_store.remember("Факт третий про niri")

    res_sub = memory_store.forget("rustore")
    assert len(res_sub["removed"]) == 1
    assert "RuStore" in res_sub["removed"][0]

    # Remaining entries: #1 Kotlin, #2 niri
    res_idx = memory_store.forget("#1")
    assert len(res_idx["removed"]) == 1
    assert "Kotlin" in res_idx["removed"][0]

    prompt = memory_store.load_for_prompt()
    assert "RuStore" not in prompt
    assert "Kotlin" not in prompt
    assert "niri" in prompt


def test_line_cap_trims_oldest_bullets_and_keeps_manual_header(isolated_memory, monkeypatch):
    import memory_store

    monkeypatch.setattr(memory_store, "MAX_LINES", 8)
    isolated_memory.parent.mkdir(parents=True, exist_ok=True)
    isolated_memory.write_text("# Local Memory\n\nManual note that should stay.\n", encoding="utf-8")

    for i in range(10):
        memory_store.remember(f"Факт номер {i}")

    text = isolated_memory.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) <= 8
    assert "Manual note that should stay." in text
    assert "Факт номер 9" in text
    assert "Факт номер 0" not in text


def test_prompt_loader_caps_large_hand_edited_file(isolated_memory, monkeypatch):
    import memory_store

    monkeypatch.setattr(memory_store, "MAX_LINES", 5)
    monkeypatch.setattr(memory_store, "MAX_BYTES", 200)
    isolated_memory.parent.mkdir(parents=True, exist_ok=True)
    isolated_memory.write_text("\n".join(f"- line {i} " + ("x" * 60) for i in range(20)), encoding="utf-8")

    loaded = memory_store.load_for_prompt()
    assert len(loaded.splitlines()) <= 5
    assert len(loaded.encode("utf-8")) <= 200


def test_cli_roundtrip(tmp_path):
    env = dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state"))
    script = os.path.join(PLUGIN, "memory_store.py")

    out_add = json.loads(subprocess.run(
        [sys.executable, script, "remember", "Любимый редактор — Android Studio"],
        capture_output=True, text=True, env=env, check=True,
    ).stdout)
    assert out_add["added"] is True

    out_read = subprocess.run(
        [sys.executable, script, "read"],
        capture_output=True, text=True, env=env, check=True,
    ).stdout
    assert "Android Studio" in out_read

    out_del = json.loads(subprocess.run(
        [sys.executable, script, "forget", "Android Studio"],
        capture_output=True, text=True, env=env, check=True,
    ).stdout)
    assert len(out_del["removed"]) == 1
