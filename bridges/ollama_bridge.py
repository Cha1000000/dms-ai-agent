#!/usr/bin/env python3
"""Native Ollama agentic bridge -> canonical claude stream-json for DMS Agent.

Usage: ollama_bridge.py [--confirm] [base-url]

Features:
  - Streams NDJSON from Ollama POST /api/chat (loopback bypasses HTTP_PROXY;
    30x redirects and non-loopback plain HTTP are rejected).
  - Maps Effort chip to Qwen3/DeepSeek thinking (`high`/`xhigh`/`max` -> think=True,
    default/low -> think=False for ~0.5 s voice answers; auto-retries without
    `think` if the selected model does not support thinking).
  - Built-in desktop tools (`bash`, `read_file`, `write_file`, `list_dir`) plus
    stdio MCP servers from `$XDG_STATE_HOME/dms-agent/mcp.json` via `mcp_client.py`.
  - Supports `--confirm` (`Ask first`) via `control_request` / `can_use_tool`.
  - Persists local sessions in `$XDG_STATE_HOME/dms-agent/ollama-sessions/<uuid>.json` (0600).
"""
from __future__ import annotations

import json
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Optional

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_DIR not in sys.path:
    sys.path.insert(0, PLUGIN_DIR)

import mcp_client  # noqa: E402

MAX_TOOL_STEPS = 14
MAX_TOOL_OUTPUT_CHARS = 8000
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…\n])\s+")

_state_lock = threading.Lock()
_state: dict[str, Any] = {
    "turn_done": True,
    "cancel": False,
    "response": None,
    "active_proc": None,
    "req_seq": 0,
}
_permission_waiters: dict[str, queue.Queue] = {}

CONFIG: dict[str, Any] = {
    "model": os.environ.get("DMS_AGENT_OLLAMA_MODEL", "qwen3:8b"),
    "effort": "",
    "resumeId": "",
    "systemPrompt": "",
    "contextFile": "",
}


def out(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def emit_assistant(blocks: list[dict[str, Any]]) -> None:
    if blocks:
        out({"type": "assistant", "message": {"role": "assistant", "content": blocks}})


def emit_result(
    session_id: str,
    is_error: bool,
    text: str,
    errors: Optional[list[str]] = None,
    usage: Optional[dict[str, Any]] = None,
) -> None:
    with _state_lock:
        if _state["turn_done"]:
            return
        _state["turn_done"] = True
    out({
        "type": "result",
        "session_id": session_id or "",
        "is_error": is_error,
        "result": text,
        "errors": errors or [],
        "total_cost_usd": None,
        "usage": usage,
    })


def _next_req_id() -> str:
    with _state_lock:
        _state["req_seq"] += 1
        return f"ollama_perm_{_state['req_seq']}"


def _is_cancelled() -> bool:
    with _state_lock:
        return bool(_state["cancel"])


def session_path(sid: str) -> str:
    parsed = uuid.UUID(sid)
    if parsed.version != 4 or str(parsed) != sid:
        raise ValueError("invalid session ID")
    state = os.path.expanduser(os.environ.get("XDG_STATE_HOME") or "~/.local/state")
    return os.path.join(state, "dms-agent", "ollama-sessions", sid + ".json")


def load_session(sid: str) -> dict[str, Any]:
    with open(session_path(sid), encoding="utf-8") as fh:
        session = json.load(fh)
    if (
        not isinstance(session, dict)
        or session.get("version") != 1
        or session.get("id") != sid
        or session.get("provider") != "ollama"
        or not isinstance(session.get("workDir"), str)
        or not isinstance(session.get("messages"), list)
    ):
        raise ValueError("invalid session")
    for m in session["messages"]:
        if (
            not isinstance(m, dict)
            or m.get("role") not in ("user", "assistant")
            or not isinstance(m.get("content"), str)
        ):
            raise ValueError("invalid session message")
    return session


def save_session(session: dict[str, Any]) -> None:
    path = session_path(session["id"])
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".session-", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(session, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_context_messages(context_file: str) -> list[dict[str, str]]:
    if not context_file:
        return []
    msgs: list[dict[str, str]] = []
    with open(context_file, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            if (
                isinstance(d, dict)
                and d.get("role") in ("user", "assistant")
                and isinstance(d.get("content"), str)
            ):
                msgs.append({"role": d["role"], "content": d["content"]})
    return msgs


BUILTIN_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": "Execute a bash command on the user's Linux desktop (e.g. niri msg, system info, scripts).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command to execute."},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a local UTF-8 text file (~ expanded).",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Path to the file."},
                    "start_line": {"type": "integer", "description": "Optional 1-based start line."},
                    "end_line": {"type": "integer", "description": "Optional 1-based inclusive end line."},
                },
                "required": ["file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write UTF-8 text content to a local file (~ expanded).",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Path to write."},
                    "content": {"type": "string", "description": "Full text content."},
                },
                "required": ["file_path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List files and directories inside a local folder (~ expanded).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path (defaults to current working dir)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": "Search filenames and text content recursively inside a directory (~ expanded). Use this first to locate notes or code.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Case-insensitive text or filename substring to search for."},
                    "path": {"type": "string", "description": "Root directory to search (defaults to current working dir)."},
                },
                "required": ["query"],
            },
        },
    },
]

MCP_META_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "mcp_list_tools",
            "description": "List available tools on a configured MCP server (or list enabled MCP servers if server is omitted).",
            "parameters": {
                "type": "object",
                "properties": {
                    "server": {"type": "string", "description": "MCP server name (e.g. github, obsidian-vault, youtube-transcript)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mcp_call_tool",
            "description": "Call a tool on a configured MCP server.",
            "parameters": {
                "type": "object",
                "properties": {
                    "server": {"type": "string", "description": "MCP server name."},
                    "tool": {"type": "string", "description": "Tool name from mcp_list_tools."},
                    "arguments": {"type": "object", "description": "JSON object of tool arguments."},
                },
                "required": ["server", "tool"],
            },
        },
    },
]


def _truncate(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars]"


def _is_obsidian_git_violation(cmd: str) -> bool:
    low = cmd.lower()
    if "obsidian" in low and re.search(r"\bgit\b", low):
        return True
    if "obsidian" in os.getcwd().lower() and re.search(r"\bgit\b", low):
        return True
    return False


def _exec_builtin_tool(name: str, args: dict[str, Any]) -> tuple[str, bool]:
    if name == "bash":
        cmd = str(args.get("command") or "").strip()
        if not cmd:
            return "Error: empty command", True
        if _is_obsidian_git_violation(cmd):
            return "Error: running git inside Obsidian Vault is forbidden by user rules.", True
        env = dict(os.environ, DMS_AGENT="1")
        try:
            proc = subprocess.Popen(
                ["bash", "-lc", cmd],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                env=env,
            )
            with _state_lock:
                _state["active_proc"] = proc
            try:
                stdout, _ = proc.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                proc.kill()
                stdout, _ = proc.communicate()
                return _truncate((stdout or "") + "\nError: command timed out after 60s"), True
            finally:
                with _state_lock:
                    _state["active_proc"] = None
            rc = proc.returncode
            output = (stdout or "").strip()
            if rc != 0:
                return _truncate(f"Exit code {rc}\n{output}".strip()), True
            return _truncate(output or "(exit 0, no output)"), False
        except Exception as err:
            return f"Error executing bash: {err}", True

    if name == "read_file":
        raw_path = os.path.expanduser(str(args.get("file_path") or "").strip())
        if not raw_path:
            return "Error: file_path is required", True
        try:
            with open(raw_path, encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
            start = max(1, int(args.get("start_line") or 1))
            end = int(args.get("end_line") or min(len(lines), start + 199))
            selected = "".join(lines[start - 1 : end])
            if end < len(lines):
                selected += f"\n... [lines {start}-{end} of {len(lines)}; pass start_line/end_line to read more]"
            return _truncate(selected), False
        except Exception as err:
            return f"Error reading {raw_path}: {err}", True

    if name == "write_file":
        raw_path = os.path.expanduser(str(args.get("file_path") or "").strip())
        if not raw_path:
            return "Error: file_path is required", True
        content = str(args.get("content") or "")
        try:
            parent = os.path.dirname(os.path.abspath(raw_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(raw_path, "w", encoding="utf-8") as fh:
                fh.write(content)
            return f"Wrote {len(content)} chars to {raw_path}", False
        except Exception as err:
            return f"Error writing {raw_path}: {err}", True

    if name == "list_dir":
        raw_path = os.path.expanduser(str(args.get("path") or os.getcwd()).strip() or os.getcwd())
        try:
            entries = sorted(os.listdir(raw_path))[:200]
            formatted = []
            for entry in entries:
                full = os.path.join(raw_path, entry)
                suffix = "/" if os.path.isdir(full) else ""
                formatted.append(entry + suffix)
            return "\n".join(formatted) or "(empty directory)", False
        except Exception as err:
            return f"Error listing {raw_path}: {err}", True

    if name == "search_files":
        query = str(args.get("query") or "").strip()
        if not query:
            return "Error: query is required", True
        root_dir = os.path.expanduser(str(args.get("path") or os.getcwd()).strip() or os.getcwd())
        if not os.path.isdir(root_dir):
            return f"Error: directory not found: {root_dir}", True
        q_low = query.lower()
        name_hits: list[str] = []
        text_hits: list[str] = []
        skip_dirs = {".git", ".obsidian", "node_modules", "__pycache__", ".venv", "venv"}
        try:
            for dirpath, dirnames, filenames in os.walk(root_dir):
                dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
                for fn in sorted(filenames):
                    full = os.path.join(dirpath, fn)
                    rel = os.path.relpath(full, root_dir)
                    if q_low in fn.lower() or q_low in rel.lower():
                        if len(name_hits) < 25:
                            name_hits.append(full)
                    if len(text_hits) < 25 and fn.lower().endswith((".md", ".txt", ".py", ".js", ".ts", ".kt", ".qml", ".json", ".yml", ".yaml", ".toml", ".sh")):
                        try:
                            if os.path.getsize(full) > 512 * 1024:
                                continue
                            with open(full, encoding="utf-8", errors="replace") as fh:
                                for lineno, line in enumerate(fh, 1):
                                    if q_low in line.lower():
                                        text_hits.append(f"{full}:{lineno}: {line.strip()[:140]}")
                                        break
                        except OSError:
                            continue
        except Exception as err:
            return f"Error searching {root_dir}: {err}", True
        sections = []
        if name_hits:
            sections.append("Matching files:\n" + "\n".join(name_hits))
        if text_hits:
            sections.append("Content matches:\n" + "\n".join(text_hits))
        return _truncate("\n\n".join(sections) or f"No matches for '{query}' in {root_dir}"), False

    return f"Unknown tool: {name}", True


def _ask_permission(tool_name: str, tool_input: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    req_id = _next_req_id()
    q: queue.Queue = queue.Queue(maxsize=1)
    with _state_lock:
        _permission_waiters[req_id] = q
    out({
        "type": "control_request",
        "request_id": req_id,
        "request": {
            "subtype": "can_use_tool",
            "tool_name": tool_name,
            "input": tool_input,
        },
    })
    try:
        while not _is_cancelled():
            try:
                decision = q.get(timeout=0.25)
                if not isinstance(decision, dict):
                    return False, tool_input
                allow = decision.get("behavior") == "allow"
                updated = decision.get("updatedInput")
                return allow, (updated if isinstance(updated, dict) else tool_input)
            except queue.Empty:
                continue
        out({"type": "control_cancel_request", "request_id": req_id})
        return False, tool_input
    finally:
        with _state_lock:
            _permission_waiters.pop(req_id, None)


def _effort_to_think(effort: str) -> bool:
    return str(effort or "").strip().lower() in ("high", "xhigh", "max")


def _open_chat_stream(
    opener: urllib.request.OpenerDirector,
    base_url: str,
    payload: dict[str, Any],
):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base_url + "/api/chat",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        return opener.open(req, timeout=600)
    except urllib.error.HTTPError as err:
        body = ""
        try:
            body = err.read(2000).decode("utf-8", errors="replace")
        except Exception:
            pass
        if err.code == 400 and "think" in payload and "think" in body.lower():
            retry_payload = dict(payload)
            retry_payload.pop("think", None)
            retry_req = urllib.request.Request(
                base_url + "/api/chat",
                data=json.dumps(retry_payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            return opener.open(retry_req, timeout=600)
        err._cached_body = body  # type: ignore[attr-defined]
        raise


def run_turn(msg: dict[str, Any], base_url: str, confirm: bool, hub: mcp_client.McpHub) -> None:
    with _state_lock:
        _state["turn_done"] = False
        _state["cancel"] = False
        _state["response"] = None

    resume_id = str(CONFIG.get("resumeId") or "").strip()
    model = str(CONFIG.get("model") or os.environ.get("DMS_AGENT_OLLAMA_MODEL") or "qwen3:8b").strip()
    effort = str(CONFIG.get("effort") or "").strip()
    sys_prompt = str(CONFIG.get("systemPrompt") or "").strip()
    context_file = str(CONFIG.get("contextFile") or "").strip()

    try:
        if resume_id:
            session = load_session(resume_id)
        else:
            carried = load_context_messages(context_file)
            session = {
                "version": 1,
                "id": str(uuid.uuid4()),
                "provider": "ollama",
                "workDir": os.getcwd(),
                "model": model,
                "effort": effort,
                "messages": carried[:],
            }
    except Exception as err:
        src = "local session" if resume_id else "context file"
        emit_result("", True, "", [f"cannot load {src}: {err}"])
        return

    content = (msg.get("message") or {}).get("content")
    if isinstance(content, str):
        user_text = content
    else:
        parts = [c.get("text", "") for c in (content or []) if isinstance(c, dict) and c.get("type") == "text"]
        user_text = "".join(parts)

    enabled_mcp = hub.enabled_servers()
    use_meta_mcp = len(enabled_mcp) > 1
    mcp_hint = ""
    if use_meta_mcp:
        all_tools = BUILTIN_TOOLS + MCP_META_TOOLS
        mcp_hint = (
            "\n\nMCP servers available (use mcp_list_tools and mcp_call_tool; for local folders you can also use bash/read_file/list_dir):\n"
            + "\n".join(hub.enabled_servers_summary())
        )
    elif len(enabled_mcp) == 1:
        direct_mcp = hub.ollama_tools()
        if len(direct_mcp) > 8:
            use_meta_mcp = True
            all_tools = BUILTIN_TOOLS + MCP_META_TOOLS
            mcp_hint = (
                "\n\nMCP server available (use mcp_list_tools and mcp_call_tool):\n"
                + "\n".join(hub.enabled_servers_summary())
            )
        else:
            all_tools = BUILTIN_TOOLS + direct_mcp
    else:
        all_tools = list(BUILTIN_TOOLS)

    working_msgs: list[dict[str, Any]] = []
    full_sys = (sys_prompt + mcp_hint).strip()
    if full_sys:
        working_msgs.append({"role": "system", "content": full_sys})
    working_msgs.extend(session["messages"])
    working_msgs.append({"role": "user", "content": user_text})

    opener = mcp_client.build_http_opener(base_url)
    keep_alive = os.environ.get("DMS_AGENT_OLLAMA_KEEP_ALIVE") or "10m"
    try:
        num_ctx = int(os.environ.get("DMS_AGENT_OLLAMA_NUM_CTX") or "8192")
    except ValueError:
        num_ctx = 8192

    accumulated_answer: list[str] = []
    total_in_tokens = 0
    total_out_tokens = 0

    for step in range(MAX_TOOL_STEPS):
        if _is_cancelled():
            emit_result("", True, "", ["cancelled"])
            return

        is_final_step = step == MAX_TOOL_STEPS - 1
        payload: dict[str, Any] = {
            "model": model,
            "stream": True,
            "think": _effort_to_think(effort),
            "keep_alive": keep_alive,
            "options": {"num_ctx": num_ctx},
            "messages": working_msgs,
        }
        # Omit tools on the final step so the model always synthesizes a final
        # answer from everything it already gathered instead of failing.
        if all_tools and not is_final_step:
            payload["tools"] = all_tools

        try:
            resp = _open_chat_stream(opener, base_url, payload)
        except urllib.error.HTTPError as err:
            body = getattr(err, "_cached_body", "") or ""
            if 300 <= err.code < 400:
                emit_result("", True, "", [f"Ollama redirected ({err.code}); refusing redirect"])
            else:
                emit_result("", True, "", [f"Ollama HTTP {err.code}: {body[:300]}"])
            return
        except Exception as err:
            emit_result("", True, "", [f"Ollama connection failed: {err}"])
            return

        with _state_lock:
            _state["response"] = resp

        step_text = ""
        emit_buf = ""
        tool_calls: list[dict[str, Any]] = []
        saw_done = False
        stream_err = ""

        try:
            for raw in resp:
                if _is_cancelled():
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except ValueError:
                    continue
                if chunk.get("error"):
                    stream_err = str(chunk["error"])
                    break
                m = chunk.get("message") or {}
                think_piece = m.get("thinking")
                if think_piece:
                    emit_assistant([{"type": "thinking", "thinking": str(think_piece)}])
                text_piece = m.get("content")
                if text_piece:
                    s_piece = str(text_piece)
                    step_text += s_piece
                    emit_buf += s_piece
                    # Emit whole sentences as they complete so TTS streams cleanly
                    # without inserting paragraph breaks mid-word.
                    while len(emit_buf) >= 28:
                        match = SENTENCE_SPLIT_RE.search(emit_buf)
                        if not match:
                            break
                        cut = match.end()
                        head, emit_buf = emit_buf[:cut], emit_buf[cut:]
                        emit_assistant([{"type": "text", "text": head}])
                if m.get("tool_calls"):
                    for tc in m["tool_calls"]:
                        if isinstance(tc, dict):
                            tool_calls.append(tc)
                if chunk.get("done"):
                    saw_done = True
                    total_in_tokens += int(chunk.get("prompt_eval_count") or 0)
                    total_out_tokens += int(chunk.get("eval_count") or 0)
                    break
        except Exception as err:
            stream_err = f"stream interrupted: {err}"
        finally:
            with _state_lock:
                _state["response"] = None
            try:
                resp.close()
            except Exception:
                pass

        if _is_cancelled():
            emit_result("", True, "", ["cancelled"])
            return
        if stream_err:
            emit_result("", True, "", [stream_err])
            return
        if not saw_done:
            emit_result("", True, "", ["Ollama closed stream before completion"])
            return

        if emit_buf:
            emit_assistant([{"type": "text", "text": emit_buf}])
            emit_buf = ""

        if step_text:
            accumulated_answer.append(step_text)

        if not tool_calls:
            final_text = "\n\n".join(p for p in accumulated_answer if p).strip()
            if not final_text:
                emit_result("", True, "", ["Ollama returned an empty response (try shortening the prompt or increasing num_ctx)"])
                return
            session["model"] = model
            session["effort"] = effort
            session["messages"].append({"role": "user", "content": user_text})
            session["messages"].append({"role": "assistant", "content": final_text})
            try:
                save_session(session)
            except Exception as err:
                emit_result("", True, "", [f"cannot save session: {err}"])
                return
            CONFIG["resumeId"] = session["id"]
            CONFIG["contextFile"] = ""
            usage = {
                "input_tokens": total_in_tokens,
                "output_tokens": total_out_tokens,
            }
            emit_result(session["id"], False, final_text, usage=usage)
            return

        # Append assistant tool_calls turn and execute each requested tool.
        working_msgs.append({
            "role": "assistant",
            "content": step_text,
            "tool_calls": tool_calls,
        })

        for idx, tc in enumerate(tool_calls):
            if _is_cancelled():
                emit_result("", True, "", ["cancelled"])
                return
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            tname = str(fn.get("name") or "tool")
            raw_args = fn.get("arguments")
            if isinstance(raw_args, str):
                try:
                    targs = json.loads(raw_args)
                except ValueError:
                    targs = {}
            elif isinstance(raw_args, dict):
                targs = raw_args
            else:
                targs = {}
            call_id = str(tc.get("id") or f"call_{step}_{idx}")

            if confirm:
                allowed, targs = _ask_permission(tname, targs)
                if _is_cancelled():
                    emit_result("", True, "", ["cancelled"])
                    return
                if not allowed:
                    emit_assistant([{"type": "tool_use", "id": call_id, "name": tname, "input": targs}])
                    deny_msg = "Action denied by the user."
                    out({
                        "type": "user",
                        "message": {
                            "role": "user",
                            "content": [{"type": "tool_result", "tool_use_id": call_id, "content": deny_msg, "is_error": True}],
                        },
                    })
                    working_msgs.append({"role": "tool", "tool_name": tname, "content": deny_msg})
                    continue

            emit_assistant([{"type": "tool_use", "id": call_id, "name": tname, "input": targs}])
            if tname == "mcp_list_tools":
                tool_out, tool_err = hub.list_server_tools(targs.get("server"))
            elif tname == "mcp_call_tool":
                srv_arg = str(targs.get("server") or "")
                tool_arg = str(targs.get("tool") or "")
                raw_sub = targs.get("arguments")
                sub_args = raw_sub if isinstance(raw_sub, dict) else {}
                tool_out, tool_err = hub.call_server_tool(srv_arg, tool_arg, sub_args)
            elif not use_meta_mcp and hub.has_tool(tname):
                tool_out, tool_err = hub.call_tool(tname, targs)
            else:
                tool_out, tool_err = _exec_builtin_tool(tname, targs)

            out({
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": call_id, "content": tool_out, "is_error": tool_err}],
                },
            })
            working_msgs.append({"role": "tool", "tool_name": tname, "content": tool_out})

    emit_result("", True, "", [f"exceeded maximum tool iterations ({MAX_TOOL_STEPS})"])


def _cancel_active() -> None:
    with _state_lock:
        _state["cancel"] = True
        resp = _state.get("response")
        proc = _state.get("active_proc")
    if resp is not None:
        try:
            resp.close()
        except Exception:
            pass
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass


def main() -> int:
    argv = sys.argv[1:]
    confirm = False
    if "--confirm" in argv:
        confirm = True
        argv = [a for a in argv if a != "--confirm"]

    base_url = mcp_client.normalize_ollama_url(argv[0] if argv else None)
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme == "http" and not mcp_client.is_loopback_url(base_url):
        sys.stderr.write("ollama_bridge: plain HTTP refused for non-loopback host\n")
        return 2
    if parsed.scheme not in ("http", "https"):
        sys.stderr.write("ollama_bridge: http or https URL required\n")
        return 2

    hub = mcp_client.McpHub()
    work_q: queue.Queue = queue.Queue()

    def worker() -> None:
        while True:
            item = work_q.get()
            if item is None:
                return
            run_turn(item, base_url, confirm, hub)

    t = threading.Thread(target=worker, daemon=True)
    t.start()

    def _on_sigterm(_signum, _frame):
        _cancel_active()
        hub.close()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _on_sigterm)

    try:
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            mtype = msg.get("type")
            if mtype == "config":
                for key in ("model", "effort", "resumeId", "systemPrompt", "contextFile"):
                    if key in msg and msg[key] is not None:
                        CONFIG[key] = str(msg[key])
            elif mtype == "control_response":
                resp_obj = msg.get("response") or {}
                rid = resp_obj.get("request_id")
                inner = resp_obj.get("response") if isinstance(resp_obj.get("response"), dict) else {}
                with _state_lock:
                    waiter = _permission_waiters.get(rid)
                if waiter is not None:
                    waiter.put(inner)
            elif mtype == "cancel":
                _cancel_active()
            elif mtype == "user":
                work_q.put(msg)
    finally:
        work_q.put(None)
        t.join()
        hub.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
