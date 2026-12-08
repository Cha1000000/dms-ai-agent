#!/usr/bin/env python3
"""Stdio MCP client hub, 0600 mcp.json config store, and VRAM unload helper.

Config path:
  $DMS_AGENT_MCP_CONFIG or $XDG_STATE_HOME/dms-agent/mcp.json (mode 0600)

CLI:
  mcp_client.py list              print public server list (never prints env secrets)
  mcp_client.py toggle <id> <0|1> enable or disable a server in mcp.json
  mcp_client.py free-vram         unload running Ollama models and stop voice.py
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Optional

SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]+")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def normalize_ollama_url(raw: Optional[str] = None) -> str:
    host = (raw or os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").strip()
    if not host:
        host = "http://127.0.0.1:11434"
    if "://" not in host:
        host = "http://" + host
    return host.rstrip("/")


def is_loopback_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    return (parsed.hostname or "").lower() in LOOPBACK_HOSTS


def build_http_opener(url: str) -> urllib.request.OpenerDirector:
    handlers: list[Any] = [_NoRedirect()]
    if is_loopback_url(url):
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def mcp_config_path() -> str:
    override = os.environ.get("DMS_AGENT_MCP_CONFIG")
    if override:
        return os.path.expanduser(override)
    state_home = os.path.expanduser(os.environ.get("XDG_STATE_HOME") or "~/.local/state")
    return os.path.join(state_home, "dms-agent", "mcp.json")


def load_mcp_config() -> dict[str, Any]:
    path = mcp_config_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {"mcpServers": {}}
    if not isinstance(data, dict):
        raise ValueError("mcp.json must be a JSON object")
    servers = data.get("mcpServers")
    if servers is None:
        return {"mcpServers": {}}
    if not isinstance(servers, dict):
        raise ValueError("mcp.json: mcpServers must be an object")
    return {"mcpServers": servers}


def save_mcp_config(data: dict[str, Any]) -> str:
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers"), dict):
        raise ValueError("mcp.json payload must contain an mcpServers object")
    path = mcp_config_path()
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    lock_path = path + ".lock"
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(lock_fd, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".mcp-", suffix=".tmp")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)
    return path


def list_servers_public() -> list[dict[str, Any]]:
    cfg = load_mcp_config()
    rows: list[dict[str, Any]] = []
    for sid, entry in cfg["mcpServers"].items():
        if not isinstance(entry, dict):
            continue
        args = entry.get("args") if isinstance(entry.get("args"), list) else []
        env_map = entry.get("env") if isinstance(entry.get("env"), dict) else {}
        rows.append({
            "id": str(sid),
            "enabled": entry.get("enabled", True) is not False,
            "command": str(entry.get("command") or ""),
            "args": [str(a) for a in args],
            "has_env": bool(env_map),
        })
    return rows


def set_server_enabled(server_id: str, enabled: bool) -> bool:
    cfg = load_mcp_config()
    servers = cfg["mcpServers"]
    if server_id not in servers or not isinstance(servers[server_id], dict):
        return False
    updated = dict(servers[server_id])
    updated["enabled"] = bool(enabled)
    next_servers = dict(servers)
    next_servers[server_id] = updated
    save_mcp_config({"mcpServers": next_servers})
    return True


def _safe_name(raw: str) -> str:
    return SAFE_NAME_RE.sub("_", str(raw)).strip("_") or "tool"


class _StdioMcpConnection:
    """Minimal JSON-RPC 2.0 stdio client for one MCP server."""

    def __init__(self, server_id: str, command: str, args: list[str], extra_env: dict[str, str]) -> None:
        self.server_id = server_id
        env = dict(os.environ)
        for k, v in (extra_env or {}).items():
            env[str(k)] = str(v)
        self.proc = subprocess.Popen(
            [command, *[str(a) for a in args]],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
            env=env,
        )
        self._lock = threading.Lock()
        self._rpc_id = 0
        self._pending: dict[int, queue.Queue] = {}
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict) or "id" not in msg:
                continue
            rid = msg.get("id")
            with self._lock:
                q = self._pending.get(rid)
            if q is not None:
                q.put(msg)

    def _send(self, payload: dict[str, Any]) -> None:
        if self.proc.poll() is not None or self.proc.stdin is None:
            raise RuntimeError(f"MCP server {self.server_id!r} exited")
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: Optional[dict[str, Any]] = None, timeout: float = 15.0) -> Any:
        with self._lock:
            self._rpc_id += 1
            rid = self._rpc_id
            q: queue.Queue = queue.Queue(maxsize=1)
            self._pending[rid] = q
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
            try:
                msg = q.get(timeout=timeout)
            except queue.Empty as exc:
                raise TimeoutError(f"MCP {self.server_id!r} timeout on {method}") from exc
            if "error" in msg:
                raise RuntimeError(f"MCP {self.server_id!r} {method} error: {msg['error']}")
            return msg.get("result") or {}
        finally:
            with self._lock:
                self._pending.pop(rid, None)

    def notify(self, method: str, params: Optional[dict[str, Any]] = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._send(payload)

    def initialize_and_list_tools(self, timeout: float = 15.0) -> list[dict[str, Any]]:
        self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "dms-ai-agent", "version": "0.8.0"},
            },
            timeout=timeout,
        )
        self.notify("notifications/initialized", {})
        res = self.request("tools/list", {}, timeout=timeout)
        tools = res.get("tools") if isinstance(res, dict) else []
        return [t for t in (tools or []) if isinstance(t, dict) and t.get("name")]

    def call_tool(self, tool_name: str, arguments: dict[str, Any], timeout: float = 45.0) -> tuple[str, bool]:
        res = self.request("tools/call", {"name": tool_name, "arguments": arguments or {}}, timeout=timeout)
        if not isinstance(res, dict):
            return str(res), False
        is_error = bool(res.get("isError"))
        parts: list[str] = []
        for item in res.get("content") or []:
            if isinstance(item, dict):
                if item.get("type") == "text" and item.get("text") is not None:
                    parts.append(str(item["text"]))
                else:
                    parts.append(json.dumps(item, ensure_ascii=False))
        text = "\n".join(parts).strip()
        if not text and "structuredContent" in res:
            text = json.dumps(res["structuredContent"], ensure_ascii=False)
        return text, is_error

    def close(self) -> None:
        if self.proc.stdin:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        if self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                except OSError:
                    pass


class McpHub:
    """Manages enabled stdio MCP servers for a bridge session."""

    def __init__(self, startup_timeout: float = 15.0) -> None:
        self._startup_timeout = startup_timeout
        self._conns: dict[str, _StdioMcpConnection] = {}
        self._server_tools: dict[str, list[dict[str, Any]]] = {}
        self._tool_map: dict[str, tuple[str, str]] = {}
        self._ollama_schemas: list[dict[str, Any]] = []
        self._loaded = False
        self._entries_cache: Optional[dict[str, dict[str, Any]]] = None

    def enabled_servers(self) -> dict[str, dict[str, Any]]:
        if self._entries_cache is not None:
            return self._entries_cache
        out_map: dict[str, dict[str, Any]] = {}
        try:
            cfg = load_mcp_config()
        except Exception as err:
            print(f"mcp: config error: {err}", file=sys.stderr)
            self._entries_cache = out_map
            return out_map
        for sid, entry in cfg["mcpServers"].items():
            if not isinstance(entry, dict) or entry.get("enabled", True) is False:
                continue
            if not str(entry.get("command") or "").strip():
                continue
            out_map[str(sid)] = entry
        self._entries_cache = out_map
        return out_map

    def enabled_servers_summary(self) -> list[str]:
        """Short one-line descriptions of enabled MCP servers for the system prompt."""
        lines: list[str] = []
        for sid, entry in self.enabled_servers().items():
            args = entry.get("args") if isinstance(entry.get("args"), list) else []
            path_hints = [str(a) for a in args if str(a).startswith("/") or str(a).startswith("~")]
            hint = f" ({', '.join(path_hints)})" if path_hints else ""
            lines.append(f"- {sid}{hint}")
        return lines

    def _connect_one(self, sid: str) -> Optional[_StdioMcpConnection]:
        if sid in self._conns:
            return self._conns[sid]
        entry = self.enabled_servers().get(sid)
        if not entry:
            return None
        cmd = str(entry.get("command") or "").strip()
        args = entry.get("args") if isinstance(entry.get("args"), list) else []
        env = entry.get("env") if isinstance(entry.get("env"), dict) else {}
        conn: Optional[_StdioMcpConnection] = None
        try:
            conn = _StdioMcpConnection(sid, cmd, args, env)
            raw_tools = conn.initialize_and_list_tools(timeout=self._startup_timeout)
            self._conns[sid] = conn
            self._server_tools[sid] = raw_tools
            return conn
        except Exception as err:
            print(f"mcp: skipping {sid!r}: {err}", file=sys.stderr)
            if conn is not None:
                conn.close()
            return None

    def list_server_tools(self, server_id: Optional[str] = None) -> tuple[str, bool]:
        """Lazily inspect tools of one server (or list enabled servers if omitted)."""
        enabled = self.enabled_servers()
        if not enabled:
            return "No MCP servers are enabled in mcp.json.", False
        if not server_id:
            return "Enabled MCP servers:\n" + "\n".join(self.enabled_servers_summary()), False
        sid = str(server_id).strip()
        if sid not in enabled:
            return f"Unknown or disabled MCP server: {sid}. Available: {', '.join(enabled)}", True
        if not self._connect_one(sid):
            return f"Failed to start MCP server: {sid}", True
        rows = []
        for t in self._server_tools.get(sid) or []:
            name = str(t.get("name") or "")
            desc = str(t.get("description") or "").split("\n")[0][:120]
            schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {}
            props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
            req = set(schema.get("required") or [])
            params = ", ".join(f"{k}{'*' if k in req else ''}" for k in list(props.keys())[:8])
            rows.append(f"- {name}({params}): {desc}")
        return f"Tools on MCP server '{sid}':\n" + ("\n".join(rows) or "(no tools)"), False

    def call_server_tool(
        self,
        server_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        timeout: float = 45.0,
    ) -> tuple[str, bool]:
        """Lazily connect to a single MCP server and invoke one of its tools."""
        sid = str(server_id or "").strip()
        tname = str(tool_name or "").strip()
        if not sid or not tname:
            return "Error: both 'server' and 'tool' are required.", True
        if sid not in self.enabled_servers():
            return f"Unknown or disabled MCP server: {sid}", True
        conn = self._connect_one(sid)
        if not conn:
            return f"Failed to start MCP server: {sid}", True
        try:
            return conn.call_tool(tname, arguments or {}, timeout=timeout)
        except Exception as err:
            return f"MCP error ({sid}.{tname}): {err}", True

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            cfg = load_mcp_config()
        except Exception as err:
            print(f"mcp: config error: {err}", file=sys.stderr)
            return

        candidates: list[tuple[str, str, list[str], dict[str, str]]] = []
        for sid, entry in cfg["mcpServers"].items():
            if not isinstance(entry, dict) or entry.get("enabled", True) is False:
                continue
            cmd = str(entry.get("command") or "").strip()
            if not cmd:
                continue
            args = entry.get("args") if isinstance(entry.get("args"), list) else []
            env = entry.get("env") if isinstance(entry.get("env"), dict) else {}
            candidates.append((str(sid), cmd, args, env))

        results: dict[str, tuple[_StdioMcpConnection, list[dict[str, Any]]]] = {}
        res_lock = threading.Lock()

        def _boot_one(sid: str, cmd: str, args: list[str], env: dict[str, str]) -> None:
            conn: Optional[_StdioMcpConnection] = None
            try:
                conn = _StdioMcpConnection(sid, cmd, args, env)
                raw_tools = conn.initialize_and_list_tools(timeout=self._startup_timeout)
                with res_lock:
                    results[sid] = (conn, raw_tools)
            except Exception as err:
                print(f"mcp: skipping {sid!r}: {err}", file=sys.stderr)
                if conn is not None:
                    conn.close()

        threads = [threading.Thread(target=_boot_one, args=c, daemon=True) for c in candidates]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=self._startup_timeout + 2.0)

        # Preserve config order deterministically.
        for sid, _cmd, _args, _env in candidates:
            if sid not in results:
                continue
            conn, raw_tools = results[sid]
            self._conns[sid] = conn
            safe_srv = _safe_name(sid)
            for tool in raw_tools:
                orig_name = str(tool["name"])
                ns_name = f"mcp__{safe_srv}__{_safe_name(orig_name)}"
                schema = tool.get("inputSchema")
                if not isinstance(schema, dict):
                    schema = {"type": "object", "properties": {}}
                desc = str(tool.get("description") or orig_name).strip()
                self._tool_map[ns_name] = (sid, orig_name)
                self._ollama_schemas.append({
                    "type": "function",
                    "function": {
                        "name": ns_name,
                        "description": f"[{sid}] {desc}",
                        "parameters": schema,
                    },
                })

    def ollama_tools(self) -> list[dict[str, Any]]:
        self._ensure_loaded()
        return list(self._ollama_schemas)

    def has_tool(self, namespaced_name: str) -> bool:
        self._ensure_loaded()
        return namespaced_name in self._tool_map

    def call_tool(self, namespaced_name: str, arguments: dict[str, Any], timeout: float = 45.0) -> tuple[str, bool]:
        self._ensure_loaded()
        target = self._tool_map.get(namespaced_name)
        if not target:
            return f"Unknown MCP tool: {namespaced_name}", True
        sid, orig_name = target
        conn = self._conns.get(sid)
        if not conn:
            return f"MCP server {sid!r} is not connected", True
        try:
            return conn.call_tool(orig_name, arguments, timeout=timeout)
        except Exception as err:
            return f"MCP error ({sid}.{orig_name}): {err}", True

    def close(self) -> None:
        for conn in list(self._conns.values()):
            conn.close()
        self._conns.clear()


def free_vram(*, ollama_host: Optional[str] = None, stop_whisper: bool = True) -> dict[str, Any]:
    """Unload all active models from Ollama VRAM and optionally stop Jarvis Whisper."""
    base = normalize_ollama_url(ollama_host)
    opener = build_http_opener(base)
    stopped: list[str] = []
    errors: list[str] = []
    try:
        req = urllib.request.Request(base + "/api/ps", method="GET")
        with opener.open(req, timeout=5) as resp:
            ps_data = json.load(resp)
        for m in (ps_data.get("models") or []) if isinstance(ps_data, dict) else []:
            if not isinstance(m, dict):
                continue
            name = m.get("name") or m.get("model")
            if not name:
                continue
            unload_req = urllib.request.Request(
                base + "/api/generate",
                data=json.dumps({"model": name, "keep_alive": 0}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(unload_req, timeout=10) as _:
                stopped.append(str(name))
    except Exception as err:
        errors.append(str(err))

    whisper_stopped = False
    if stop_whisper:
        voice_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice.py")
        if os.path.isfile(voice_script):
            try:
                res = subprocess.run(
                    [sys.executable, voice_script, "stop"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                whisper_stopped = res.returncode == 0
            except Exception:
                whisper_stopped = False

    return {
        "ok": len(errors) == 0,
        "stopped_models": stopped,
        "whisper_stopped": whisper_stopped,
        "errors": errors,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="mcp_client.py")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("list", help="List configured MCP servers (without secrets)")

    p_tog = sub.add_parser("toggle", help="Enable or disable an MCP server")
    p_tog.add_argument("server_id")
    p_tog.add_argument("state", choices=("0", "1", "off", "on", "false", "true"))

    sub.add_parser("free-vram", help="Unload running Ollama models and Whisper from VRAM")

    args = parser.parse_args(argv)
    if args.cmd == "list":
        try:
            print(json.dumps({"servers": list_servers_public()}, ensure_ascii=False))
            return 0
        except Exception as err:
            print(json.dumps({"servers": [], "error": str(err)}, ensure_ascii=False))
            return 1
    if args.cmd == "toggle":
        en = args.state in ("1", "on", "true")
        ok = set_server_enabled(args.server_id, en)
        print(json.dumps({"ok": ok, "id": args.server_id, "enabled": en}, ensure_ascii=False))
        return 0 if ok else 1
    if args.cmd == "free-vram":
        res = free_vram()
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["ok"] else 1

    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
