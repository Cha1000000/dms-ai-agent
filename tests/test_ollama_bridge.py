"""TDD tests for bridges/ollama_bridge.py (streaming, think/effort, tool loop, MCP, confirm, sessions)."""
import http.server
import json
import os
import select
import socketserver
import stat
import subprocess
import sys
import textwrap
import threading
import time
import uuid

import pytest

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRIDGE = os.path.join(PLUGIN, "bridges", "ollama_bridge.py")


class _LineReader:
    def __init__(self, stream):
        self.fd = stream.fileno()
        self.buf = b""

    def read_event(self, timeout=10):
        deadline = time.time() + timeout
        while True:
            if b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                try:
                    return json.loads(line.decode())
                except ValueError:
                    continue
            if time.time() > deadline:
                return None
            r, _, _ = select.select([self.fd], [], [], 0.25)
            if not r:
                continue
            chunk = os.read(self.fd, 65536)
            if not chunk:
                return None
            self.buf += chunk


class MockOllamaHandler(http.server.BaseHTTPRequestHandler):
    mode = "chat"
    seen_requests = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        if self.path != "/api/chat":
            self.send_response(404)
            self.end_headers()
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen_requests.append(payload)

        if self.mode == "redirect":
            self.send_response(307)
            self.send_header("Location", "http://evil.example/api/chat")
            self.end_headers()
            return

        if self.mode == "no_think_support" and "think" in payload:
            body = json.dumps({"error": "model does not support thinking"}).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()

        try:
            msgs = payload.get("messages") or []
            has_tool_reply = any(m.get("role") == "tool" for m in msgs)

            if self.mode == "tool_bash" and not has_tool_reply:
                chunk = {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "function": {
                                    "name": "bash",
                                    "arguments": {"command": "printf 'hello-from-bash'"},
                                },
                            }
                        ],
                    },
                    "done": True,
                }
                self.wfile.write((json.dumps(chunk) + "\n").encode())
                self.wfile.flush()
                return

            if self.mode == "empty_reply":
                self.wfile.write((json.dumps({
                    "message": {"role": "assistant", "content": ""},
                    "done": True,
                }) + "\n").encode())
                self.wfile.flush()
                return

            if self.mode == "tool_meta_mcp" and not has_tool_reply:
                chunk = {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_meta_1",
                                "function": {
                                    "name": "mcp_call_tool",
                                    "arguments": {
                                        "server": "vault_a",
                                        "tool": "ping_vault",
                                        "arguments": {"topic": "KidGuard"},
                                    },
                                },
                            }
                        ],
                    },
                    "done": True,
                }
                self.wfile.write((json.dumps(chunk) + "\n").encode())
                self.wfile.flush()
                return

            if self.mode == "tool_mcp" and not has_tool_reply:
                chunk = {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_mcp_1",
                                "function": {
                                    "name": "mcp__vault__ping_vault",
                                    "arguments": {"topic": "Jarvis"},
                                },
                            }
                        ],
                    },
                    "done": True,
                }
                self.wfile.write((json.dumps(chunk) + "\n").encode())
                self.wfile.flush()
                return

            if has_tool_reply:
                tool_msgs = [m["content"] for m in msgs if m.get("role") == "tool"]
                reply_text = "Результат инструмента: " + " | ".join(tool_msgs)
                self.wfile.write((json.dumps({
                    "message": {"role": "assistant", "content": reply_text},
                    "done": True,
                    "prompt_eval_count": 30,
                    "eval_count": 12,
                }) + "\n").encode())
                self.wfile.flush()
                return

            if payload.get("think") is True:
                self.wfile.write((json.dumps({
                    "message": {"role": "assistant", "thinking": "Считаю в уме...", "content": ""},
                    "done": False,
                }) + "\n").encode())
                self.wfile.flush()

            pieces = ["Первое предложение ответа готово. ", "А вот и второе!"]
            for p in pieces:
                self.wfile.write((json.dumps({
                    "message": {"role": "assistant", "content": p},
                    "done": False,
                }) + "\n").encode())
                self.wfile.flush()
                if self.mode == "slow":
                    time.sleep(0.35)

            self.wfile.write((json.dumps({
                "message": {"role": "assistant", "content": ""},
                "done": True,
                "prompt_eval_count": 20,
                "eval_count": 10,
            }) + "\n").encode())
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


@pytest.fixture
def ollama_srv():
    MockOllamaHandler.mode = "chat"
    MockOllamaHandler.seen_requests = []
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), MockOllamaHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv, f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


class BridgeProc:
    def __init__(self, base_url, tmp_path, confirm=False, extra_env=None, cwd=None):
        env = dict(os.environ)
        env.update({
            "HOME": str(tmp_path),
            "XDG_STATE_HOME": str(tmp_path / "state"),
            "OLLAMA_HOST": base_url,
        })
        if extra_env:
            env.update(extra_env)
        cmd = [sys.executable, BRIDGE]
        if confirm:
            cmd.append("--confirm")
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, env=env, cwd=cwd,
        )
        self.reader = _LineReader(self.proc.stdout)

    def send(self, obj):
        self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def user_msg(text):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


def test_stream_effort_think_mapping_and_session_roundtrip(ollama_srv, tmp_path):
    _, base = ollama_srv
    # Turn 1: default/low effort -> think=False
    b1 = BridgeProc(base, tmp_path)
    try:
        b1.send({"type": "config", "model": "qwen3:8b", "effort": "low", "systemPrompt": "Ты Джарвис"})
        b1.send(user_msg("Привет"))
        chunks = []
        thinking = []
        result = None
        while True:
            ev = b1.reader.read_event(timeout=10)
            assert ev is not None
            if ev["type"] == "assistant":
                for c in ev["message"]["content"]:
                    if c["type"] == "text":
                        chunks.append(c["text"])
                    elif c["type"] == "thinking":
                        thinking.append(c["thinking"])
            elif ev["type"] == "result":
                result = ev
                break
        assert result["is_error"] is False
        assert MockOllamaHandler.seen_requests[0]["think"] is False
        assert thinking == []
        full = "Первое предложение ответа готово. А вот и второе!"
        assert "".join(chunks) == full
        assert result["result"] == full
        sid = result["session_id"]
        assert str(uuid.UUID(sid, version=4)) == sid
        sess_file = tmp_path / "state" / "dms-agent" / "ollama-sessions" / f"{sid}.json"
        assert stat.S_IMODE(sess_file.stat().st_mode) == 0o600
        saved = json.loads(sess_file.read_text())
        assert saved["model"] == "qwen3:8b"
        assert saved["effort"] == "low"
    finally:
        b1.close()

    # Turn 2: resume session with effort="high" -> think=True and history preserved
    b2 = BridgeProc(base, tmp_path)
    try:
        b2.send({"type": "config", "model": "qwen3:8b", "effort": "high", "resumeId": sid})
        b2.send(user_msg("Подумай глубже"))
        saw_thinking = False
        result2 = None
        while True:
            ev = b2.reader.read_event(timeout=10)
            assert ev is not None
            if ev["type"] == "assistant":
                for c in ev["message"]["content"]:
                    if c["type"] == "thinking" and c["thinking"]:
                        saw_thinking = True
            elif ev["type"] == "result":
                result2 = ev
                break
        assert result2["is_error"] is False
        assert result2["session_id"] == sid
        assert saw_thinking is True
        req2 = MockOllamaHandler.seen_requests[-1]
        assert req2["think"] is True
        roles = [m["role"] for m in req2["messages"]]
        assert roles == ["user", "assistant", "user"]
    finally:
        b2.close()


def test_retries_without_think_for_non_thinking_models(ollama_srv, tmp_path):
    _, base = ollama_srv
    MockOllamaHandler.mode = "no_think_support"
    b = BridgeProc(base, tmp_path)
    try:
        b.send({"type": "config", "model": "llama3.2:3b", "effort": "low"})
        b.send(user_msg("Тест"))
        res = None
        while True:
            ev = b.reader.read_event(timeout=10)
            assert ev is not None
            if ev["type"] == "result":
                res = ev
                break
        assert res["is_error"] is False
        assert len(MockOllamaHandler.seen_requests) == 2
        assert "think" in MockOllamaHandler.seen_requests[0]
        assert "think" not in MockOllamaHandler.seen_requests[1]
    finally:
        b.close()


def test_tool_loop_auto_and_confirm_allow_and_deny(ollama_srv, tmp_path):
    _, base = ollama_srv
    MockOllamaHandler.mode = "tool_bash"

    # 1. Auto mode (no --confirm): runs bash tool immediately and feeds output back
    b_auto = BridgeProc(base, tmp_path, confirm=False)
    try:
        b_auto.send({"type": "config", "model": "qwen3:8b"})
        b_auto.send(user_msg("Запусти команду"))
        saw_tool_use = False
        saw_tool_result = False
        res = None
        while True:
            ev = b_auto.reader.read_event(timeout=10)
            assert ev is not None
            if ev["type"] == "assistant":
                for c in ev["message"]["content"]:
                    if c["type"] == "tool_use" and c["name"] == "bash":
                        saw_tool_use = True
            elif ev["type"] == "user":
                for c in ev["message"]["content"]:
                    if c["type"] == "tool_result":
                        saw_tool_result = True
            elif ev["type"] == "result":
                res = ev
                break
        assert saw_tool_use and saw_tool_result
        assert res["is_error"] is False
        assert "hello-from-bash" in res["result"]
    finally:
        b_auto.close()

    # 2. Confirm mode (--confirm) with Deny: tool MUST NOT execute
    b_deny = BridgeProc(base, tmp_path, confirm=True)
    try:
        b_deny.send({"type": "config", "model": "qwen3:8b"})
        b_deny.send(user_msg("Запусти команду"))
        res_deny = None
        while True:
            ev = b_deny.reader.read_event(timeout=10)
            assert ev is not None
            if ev["type"] == "control_request":
                assert ev["request"]["subtype"] == "can_use_tool"
                assert ev["request"]["tool_name"] == "bash"
                b_deny.send({
                    "type": "control_response",
                    "response": {
                        "subtype": "success",
                        "request_id": ev["request_id"],
                        "response": {"behavior": "deny", "message": "User denied"},
                    },
                })
            elif ev["type"] == "result":
                res_deny = ev
                break
        assert res_deny["is_error"] is False
        assert "hello-from-bash" not in res_deny["result"]
        assert "denied" in res_deny["result"].lower()
    finally:
        b_deny.close()


def test_mcp_tool_integration_in_ollama_bridge(ollama_srv, tmp_path):
    _, base = ollama_srv
    MockOllamaHandler.mode = "tool_mcp"

    mcp_srv = tmp_path / "mini_mcp.py"
    mcp_srv.write_text(textwrap.dedent("""\
        #!/usr/bin/env python3
        import json, sys
        for line in sys.stdin:
            msg = json.loads(line)
            m, rid = msg.get("method"), msg.get("id")
            if m == "initialize":
                print(json.dumps({"jsonrpc":"2.0","id":rid,"result":{"protocolVersion":"2024-11-05","capabilities":{"tools":{}}}}), flush=True)
            elif m == "tools/list":
                print(json.dumps({"jsonrpc":"2.0","id":rid,"result":{"tools":[{"name":"ping_vault","description":"Ping","inputSchema":{"type":"object","properties":{"topic":{"type":"string"}}}}]}}), flush=True)
            elif m == "tools/call":
                topic = (msg.get("params",{}).get("arguments") or {}).get("topic","")
                print(json.dumps({"jsonrpc":"2.0","id":rid,"result":{"content":[{"type":"text","text":f"MCP_OK:{topic}"}],"isError":False}}), flush=True)
    """))
    mcp_srv.chmod(0o755)
    mcp_cfg = tmp_path / "mcp.json"
    mcp_cfg.write_text(json.dumps({
        "mcpServers": {
            "vault": {"command": sys.executable, "args": [str(mcp_srv)], "enabled": True}
        }
    }))

    b = BridgeProc(base, tmp_path, extra_env={"DMS_AGENT_MCP_CONFIG": str(mcp_cfg)})
    try:
        b.send({"type": "config", "model": "qwen3:8b"})
        b.send(user_msg("Проверь вики"))
        res = None
        while True:
            ev = b.reader.read_event(timeout=10)
            assert ev is not None
            if ev["type"] == "result":
                res = ev
                break
        assert res["is_error"] is False
        assert "MCP_OK:Jarvis" in res["result"]
    finally:
        b.close()


def test_cancel_and_redirect_and_non_loopback_http_guards(ollama_srv, tmp_path):
    _, base = ollama_srv
    # 1. Redirect blocked
    MockOllamaHandler.mode = "redirect"
    b_red = BridgeProc(base, tmp_path)
    try:
        b_red.send({"type": "config", "model": "qwen3:8b"})
        b_red.send(user_msg("x"))
        ev = b_red.reader.read_event(timeout=10)
        assert ev and ev["type"] == "result" and ev["is_error"] is True
        assert "redirect" in " ".join(ev["errors"]).lower()
    finally:
        b_red.close()

    # 2. Cancel mid-stream
    MockOllamaHandler.mode = "slow"
    b_can = BridgeProc(base, tmp_path)
    try:
        b_can.send({"type": "config", "model": "qwen3:8b"})
        b_can.send(user_msg("медленно"))
        res = None
        while True:
            ev = b_can.reader.read_event(timeout=10)
            assert ev is not None
            if ev["type"] == "assistant":
                b_can.send({"type": "cancel"})
            elif ev["type"] == "result":
                res = ev
                break
        assert res["is_error"] is True
    finally:
        b_can.close()

    # 3. Non-loopback plain HTTP refused
    b_ext = BridgeProc("http://remote-host.example:11434", tmp_path)
    try:
        b_ext.send(user_msg("x"))
        assert b_ext.reader.read_event(timeout=3) is None
    finally:
        b_ext.close()


def test_multi_mcp_uses_compact_meta_tools_and_empty_reply_errors(ollama_srv, tmp_path):
    _, base = ollama_srv
    MockOllamaHandler.mode = "tool_meta_mcp"

    mcp_srv = tmp_path / "mini_mcp.py"
    mcp_srv.write_text(textwrap.dedent("""\
        #!/usr/bin/env python3
        import json, sys
        for line in sys.stdin:
            msg = json.loads(line)
            m, rid = msg.get("method"), msg.get("id")
            if m == "initialize":
                print(json.dumps({"jsonrpc":"2.0","id":rid,"result":{"protocolVersion":"2024-11-05","capabilities":{"tools":{}}}}), flush=True)
            elif m == "tools/list":
                print(json.dumps({"jsonrpc":"2.0","id":rid,"result":{"tools":[{"name":"ping_vault","description":"Ping","inputSchema":{"type":"object","properties":{"topic":{"type":"string"}}}}]}}), flush=True)
            elif m == "tools/call":
                topic = (msg.get("params",{}).get("arguments") or {}).get("topic","")
                print(json.dumps({"jsonrpc":"2.0","id":rid,"result":{"content":[{"type":"text","text":f"META_OK:{topic}"}],"isError":False}}), flush=True)
    """))
    mcp_srv.chmod(0o755)
    mcp_cfg = tmp_path / "mcp.json"
    mcp_cfg.write_text(json.dumps({
        "mcpServers": {
            "vault_a": {"command": sys.executable, "args": [str(mcp_srv)], "enabled": True},
            "vault_b": {"command": sys.executable, "args": [str(mcp_srv)], "enabled": True},
        }
    }))

    b = BridgeProc(base, tmp_path, extra_env={"DMS_AGENT_MCP_CONFIG": str(mcp_cfg)})
    try:
        b.send({"type": "config", "model": "qwen3:8b"})
        b.send(user_msg("Найди KidGuard"))
        res = None
        while True:
            ev = b.reader.read_event(timeout=10)
            assert ev is not None
            if ev["type"] == "result":
                res = ev
                break
        assert res["is_error"] is False
        assert "META_OK:KidGuard" in res["result"]
        # Only 7 compact tools (5 built-in + 2 meta-tools) must be sent to Ollama!
        sent_tools = [t["function"]["name"] for t in MockOllamaHandler.seen_requests[0]["tools"]]
        assert len(sent_tools) == 7
        assert "search_files" in sent_tools
        assert "mcp_list_tools" in sent_tools and "mcp_call_tool" in sent_tools
    finally:
        b.close()

    # Empty response from Ollama must emit a visible error, never silent empty (done).
    MockOllamaHandler.mode = "empty_reply"
    b2 = BridgeProc(base, tmp_path)
    try:
        b2.send({"type": "config", "model": "qwen3:8b"})
        b2.send(user_msg("Привет"))
        res2 = b2.reader.read_event(timeout=10)
        assert res2 and res2["type"] == "result" and res2["is_error"] is True
        assert "empty" in " ".join(res2["errors"]).lower()
    finally:
        b2.close()
