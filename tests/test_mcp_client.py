"""TDD tests for mcp_client.py (stdio MCP hub, 0600 config, VRAM unload helper)."""
import http.server
import json
import os
import socketserver
import stat
import sys
import textwrap
import threading

import pytest

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PLUGIN)


@pytest.fixture
def mock_mcp_script(tmp_path):
    script = tmp_path / "mock_mcp_server.py"
    script.write_text(textwrap.dedent("""\
        #!/usr/bin/env python3
        import json, os, sys

        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            msg = json.loads(raw)
            method = msg.get("method")
            rid = msg.get("id")
            if method == "initialize":
                resp = {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "mock-vault", "version": "1.0"},
                    },
                }
                sys.stdout.write(json.dumps(resp) + "\\n")
                sys.stdout.flush()
            elif method == "notifications/initialized":
                continue
            elif method == "tools/list":
                resp = {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "tools": [
                            {
                                "name": "search_notes",
                                "description": "Search notes in vault",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {"query": {"type": "string"}},
                                    "required": ["query"],
                                },
                            },
                            {
                                "name": "fail_tool",
                                "description": "Always returns an MCP tool error",
                                "inputSchema": {"type": "object", "properties": {}},
                            },
                        ]
                    },
                }
                sys.stdout.write(json.dumps(resp) + "\\n")
                sys.stdout.flush()
            elif method == "tools/call":
                params = msg.get("params") or {}
                tname = params.get("name")
                args = params.get("arguments") or {}
                if tname == "search_notes":
                    secret_echo = os.environ.get("MOCK_TOKEN", "")
                    text = f"Found note for {args.get('query')} (auth={bool(secret_echo)})"
                    resp = {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {"content": [{"type": "text", "text": text}], "isError": False},
                    }
                else:
                    resp = {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {"content": [{"type": "text", "text": "boom"}], "isError": True},
                    }
                sys.stdout.write(json.dumps(resp) + "\\n")
                sys.stdout.flush()
    """))
    script.chmod(0o755)
    return str(script)


def test_config_save_permissions_and_public_list_hides_secrets(tmp_path, monkeypatch):
    import mcp_client

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("DMS_AGENT_MCP_CONFIG", raising=False)
    cfg = {
        "mcpServers": {
            "github": {
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-github"],
                "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_SUPER_SECRET_TOKEN"},
                "enabled": True,
            },
            "obsidian": {
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-filesystem", "/vault"],
                "enabled": False,
            },
        }
    }
    path = mcp_client.save_mcp_config(cfg)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

    public = mcp_client.list_servers_public()
    serialized = json.dumps(public)
    assert "ghp_SUPER_SECRET_TOKEN" not in serialized
    by_id = {row["id"]: row for row in public}
    assert by_id["github"]["enabled"] is True
    assert by_id["github"]["has_env"] is True
    assert by_id["obsidian"]["enabled"] is False
    assert by_id["obsidian"]["has_env"] is False

    mcp_client.set_server_enabled("github", False)
    mcp_client.set_server_enabled("obsidian", True)
    after = {row["id"]: row for row in mcp_client.list_servers_public()}
    assert after["github"]["enabled"] is False
    assert after["obsidian"]["enabled"] is True
    # Toggling enabled must preserve existing env secrets untouched.
    raw_saved = mcp_client.load_mcp_config()
    assert raw_saved["mcpServers"]["github"]["env"]["GITHUB_PERSONAL_ACCESS_TOKEN"] == "ghp_SUPER_SECRET_TOKEN"


def test_mcp_hub_discovers_and_calls_stdio_tools_and_skips_disabled(tmp_path, monkeypatch, mock_mcp_script):
    import mcp_client

    cfg_path = tmp_path / "mcp.json"
    monkeypatch.setenv("DMS_AGENT_MCP_CONFIG", str(cfg_path))
    mcp_client.save_mcp_config({
        "mcpServers": {
            "obsidian-vault": {
                "command": sys.executable,
                "args": [mock_mcp_script],
                "env": {"MOCK_TOKEN": "tok123"},
                "enabled": True,
            },
            "disabled-srv": {
                "command": sys.executable,
                "args": [mock_mcp_script],
                "enabled": False,
            },
            "broken-srv": {
                "command": "/nonexistent/binary/that/does/not/exist",
                "args": [],
                "enabled": True,
            },
        }
    })

    hub = mcp_client.McpHub()
    try:
        tools = hub.ollama_tools()
        names = [t["function"]["name"] for t in tools]
        assert "mcp__obsidian-vault__search_notes" in names
        assert "mcp__obsidian-vault__fail_tool" in names
        assert not any("disabled-srv" in n for n in names)

        out, is_err = hub.call_tool("mcp__obsidian-vault__search_notes", {"query": "KidGuard"})
        assert is_err is False
        assert "Found note for KidGuard (auth=True)" in out

        err_out, is_err2 = hub.call_tool("mcp__obsidian-vault__fail_tool", {})
        assert is_err2 is True
        assert "boom" in err_out
    finally:
        hub.close()


def test_free_vram_unloads_running_ollama_models(tmp_path, monkeypatch):
    import mcp_client

    unloaded = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/api/ps":
                body = json.dumps({"models": [{"name": "qwen3:8b"}, {"name": "nomic-embed-text:latest"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def do_POST(self):
            if self.path == "/api/generate":
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if payload.get("keep_alive") == 0:
                    unloaded.append(payload.get("model"))
                body = b'{"done":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as srv:
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        res = mcp_client.free_vram(ollama_host=f"http://127.0.0.1:{port}", stop_whisper=False)
        srv.shutdown()

    assert res["ok"] is True
    assert res["stopped_models"] == ["qwen3:8b", "nomic-embed-text:latest"]
    assert unloaded == ["qwen3:8b", "nomic-embed-text:latest"]
