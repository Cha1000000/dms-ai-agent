"""TDD tests for Ollama model catalog, provider descriptor, secrets check, and history."""
import http.server
import json
import os
import re
import socketserver
import subprocess
import sys
import threading
import uuid

import pytest

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = os.path.join(PLUGIN, "tests", "run_provider.js")
sys.path.insert(0, PLUGIN)


def run_js(fn, arg=None):
    return json.loads(subprocess.run(
        ["node", NODE, fn, json.dumps(arg or {})],
        capture_output=True, text=True, check=True, cwd=PLUGIN,
    ).stdout)


def test_map_ollama_models_extracts_quant_and_thinking_efforts():
    import models

    payload = {
        "models": [
            {
                "name": "qwen3:8b",
                "details": {"parameter_size": "8.2B", "quantization_level": "Q4_K_M", "family": "qwen3"},
                "capabilities": ["completion", "tools", "thinking"],
            },
            {
                "name": "llama3.2:3b",
                "details": {"parameter_size": "3.2B", "quantization_level": "Q4_K_M", "family": "llama"},
                "capabilities": ["completion", "tools"],
            },
            {
                "name": "nomic-embed-text:latest",
                "details": {"family": "nomic-bert"},
                "capabilities": ["embedding"],
            },
        ]
    }
    mapped = models.map_ollama_models(payload)
    assert [m["id"] for m in mapped] == ["qwen3:8b", "llama3.2:3b"]
    assert mapped[0]["desc"] == "8.2B · Q4_K_M"
    assert mapped[0]["efforts"] == ["low", "high"]
    assert mapped[1]["desc"] == "3.2B · Q4_K_M"
    assert mapped[1]["efforts"] == []


def test_ollama_provider_descriptor_and_i18n_hint():
    d = run_js("ollama_caps")
    assert d is not None
    assert d["id"] == "ollama"
    assert d["adapter"] == "ollama"
    assert d["bridge"] is True
    assert d["liveSignIn"] is True
    assert d["requiresKey"] is False
    assert d["aliasModels"] is False
    assert d["caps"] == {
        "askFirst": True,
        "cost": False,
        "stdinEnabled": True,
        "cancelViaStdin": True,
        "perSessionRestore": True,
        "registryHistory": True,
    }
    cmd_ask = run_js("ollama_buildCommand", {
        "bridgeScript": "/opt/dms/bridges/ollama_bridge.py",
        "confirm": True,
    })
    assert "exec python3 '/opt/dms/bridges/ollama_bridge.py' --confirm" in cmd_ask
    cmd_auto = run_js("ollama_buildCommand", {
        "bridgeScript": "/opt/dms/bridges/ollama_bridge.py",
        "confirm": False,
    })
    assert "--confirm" not in cmd_auto
    assert run_js("cancelMessage", {"id": "ollama", "requestId": 3}) == {"type": "cancel"}
    assert run_js("hintKey", {"id": "ollama"}) == "loginHint.ollama"

    src = open(os.path.join(PLUGIN, "i18n.js"), encoding="utf-8").read()
    assert len(re.findall(r'"loginHint\.ollama"\s*:', src)) == 2


def test_ollama_is_signed_in_checks_daemon_without_proxy(monkeypatch):
    import provider_secrets

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b'{"models":[]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    # Even with a broken HTTP_PROXY pointing to port 1, loopback must bypass it.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as srv:
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        monkeypatch.setenv("OLLAMA_HOST", f"http://127.0.0.1:{port}")
        assert provider_secrets.is_signed_in("ollama") is True
        srv.shutdown()

    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:1")
    assert provider_secrets.is_signed_in("ollama") is False


def test_history_restore_and_delete_for_ollama_sessions(tmp_path):
    state = tmp_path / "state"
    work = tmp_path / "work"
    work.mkdir(parents=True)
    sess_dir = state / "dms-agent" / "ollama-sessions"
    sess_dir.mkdir(parents=True)
    sid = str(uuid.uuid4())
    sess_file = sess_dir / f"{sid}.json"
    sess_file.write_text(json.dumps({
        "version": 1,
        "id": sid,
        "provider": "ollama",
        "workDir": str(work),
        "model": "qwen3:8b",
        "effort": "low",
        "messages": [
            {"role": "user", "content": "Привет, локальный Джарвис"},
            {"role": "assistant", "content": "На связи!"},
        ],
    }, ensure_ascii=False))

    env = dict(os.environ, HOME=str(tmp_path), XDG_STATE_HOME=str(state))
    subprocess.run(
        [sys.executable, os.path.join(PLUGIN, "history.py"), "--provider", "ollama", "register", sid, "Привет"],
        cwd=str(work), env=env, check=True, capture_output=True, text=True,
    )

    listed = json.loads(subprocess.run(
        [sys.executable, os.path.join(PLUGIN, "history.py"), "--provider", "ollama", "list"],
        cwd=str(work), env=env, check=True, capture_output=True, text=True,
    ).stdout)
    assert len(listed) == 1 and listed[0]["id"] == sid

    restored = json.loads(subprocess.run(
        [sys.executable, os.path.join(PLUGIN, "history.py"), "--provider", "ollama", "restore", sid],
        cwd=str(work), env=env, check=True, capture_output=True, text=True,
    ).stdout)
    assert restored["model"] == "qwen3:8b"
    assert restored["effort"] == "low"
    assert len(restored["messages"]) == 2

    deleted = json.loads(subprocess.run(
        [sys.executable, os.path.join(PLUGIN, "history.py"), "--provider", "ollama", "delete", sid],
        cwd=str(work), env=env, check=True, capture_output=True, text=True,
    ).stdout)
    assert deleted["removed"] == 1
    assert not sess_file.exists()
