"""Runs Jarvis's configured LLM provider (default: agy) for incoming remote messenger messages.

Reuses local MEMORY.md and registers mobile sessions in sessions_registry.py with a
[TG] / [MAX] / [WA] prefix so remote conversations remain visible in desktop history.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from typing import Any, Optional

from channels.base import ChannelMessage, PLUGIN_DIR
from channels.config import load_config

_PLATFORM_TAGS = {
    "telegram": "[TG]",
    "max": "[MAX]",
    "whatsapp": "[WA]",
}


class AgentRunner:
    """Executes single turns against the configured provider with per-chat session reuse."""

    def __init__(self, timeout: int = 180) -> None:
        self.timeout = timeout
        self._lock = threading.Lock()
        self._sessions: dict[tuple[str, str], str] = {}

    def _build_system_prompt(self, msg: ChannelMessage) -> str:
        parts = [
            f"You are Jarvis responding to the user remotely via {msg.platform.upper()}.",
            "Keep replies clear, concise, and formatted cleanly for a mobile messenger screen.",
            "If you need to send a message to ANOTHER person via messengers MCP, ALWAYS call "
            "prepare_send_message first and wait for explicit user confirmation before calling "
            "confirm_send_message.",
        ]
        try:
            import memory_store

            mem = memory_store.load_for_prompt()
            if mem:
                parts.append(f"\nLocal persistent memory:\n{mem}")
        except Exception:
            pass
        return "\n".join(parts)

    def _state_dir(self) -> str:
        state_home = os.path.expanduser(os.environ.get("XDG_STATE_HOME") or "~/.local/state")
        return os.path.join(state_home, "dms-agent")

    def _record_session(self, provider: str, session_id: str, msg: ChannelMessage, work_dir: str) -> None:
        if not session_id:
            return
        try:
            import sessions_registry

            tag = _PLATFORM_TAGS.get(msg.platform, f"[{msg.platform.upper()}]")
            title = f"{tag} {msg.text[:80]}"
            sessions_registry.add_if_absent(provider, session_id, title, work_dir)
        except Exception:
            pass

    def _run_bridge_turn(
        self,
        cmd: list[str],
        cfg_line: dict[str, Any],
        text: str,
        work_dir: str,
        env: dict[str, str],
    ) -> tuple[str, str]:
        user_line = {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
        }
        stdin_payload = (
            json.dumps(cfg_line, ensure_ascii=False)
            + "\n"
            + json.dumps(user_line, ensure_ascii=False)
            + "\n"
        )
        proc = subprocess.Popen(
            cmd,
            cwd=work_dir,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        assert proc.stdin is not None and proc.stdout is not None
        try:
            proc.stdin.write(stdin_payload)
            proc.stdin.flush()
            proc.stdin.close()
        except OSError:
            pass

        collected_text: list[str] = []
        session_id = ""
        final_result = ""

        def _kill_on_timeout() -> None:
            try:
                proc.terminate()
            except OSError:
                pass

        timer = threading.Timer(self.timeout, _kill_on_timeout)
        timer.start()
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                ev_type = ev.get("type")
                if ev_type == "assistant":
                    for block in (ev.get("message") or {}).get("content") or []:
                        if block.get("type") == "text" and block.get("text"):
                            collected_text.append(str(block["text"]))
                elif ev_type == "result":
                    session_id = str(ev.get("session_id") or session_id)
                    if ev.get("result"):
                        final_result = str(ev["result"])
                    elif ev.get("is_error") and ev.get("errors"):
                        final_result = "Ошибка: " + "; ".join(str(e) for e in ev["errors"])
                    break
        finally:
            timer.cancel()
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

        reply = final_result.strip() or "".join(collected_text).strip()
        return reply, session_id

    def _run_claude_turn(
        self,
        text: str,
        system_prompt: str,
        resume_id: str,
        model: str,
        work_dir: str,
        env: dict[str, str],
    ) -> tuple[str, str]:
        cmd = [
            "claude",
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--dangerously-skip-permissions",
            "--append-system-prompt",
            system_prompt,
        ]
        if model:
            cmd += ["--model", model]
        if resume_id:
            cmd += ["--resume", resume_id]
        cmd.append(text)
        proc = subprocess.run(
            cmd,
            cwd=work_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=self.timeout,
        )
        chunks: list[str] = []
        session_id = resume_id
        final_result = ""
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") == "assistant":
                for block in (ev.get("message") or {}).get("content") or []:
                    if block.get("type") == "text" and block.get("text"):
                        chunks.append(str(block["text"]))
            elif ev.get("type") == "result":
                session_id = str(ev.get("session_id") or session_id)
                if ev.get("result"):
                    final_result = str(ev["result"])
        return (final_result.strip() or "".join(chunks).strip()), session_id

    def handle_message(self, msg: ChannelMessage) -> str:
        cfg = load_config()
        provider = str(cfg.get("provider") or "agy").strip().lower()
        model = str(cfg.get("model") or "").strip()
        effort = str(cfg.get("effort") or "").strip()
        work_dir = os.path.expanduser(str(cfg.get("workDir") or "~"))
        if not os.path.isdir(work_dir):
            work_dir = os.path.expanduser("~")

        key = (msg.platform, msg.chat_id)
        with self._lock:
            resume_id = self._sessions.get(key, "")

        # Special command to reset remote conversation context.
        if msg.text.strip().lower() in ("/new", "/reset", "новый чат"):
            with self._lock:
                self._sessions.pop(key, None)
            return "Контекст диалога сброшен. Начинаем новую сессию."

        system_prompt = self._build_system_prompt(msg)
        env = dict(os.environ)
        env["DMS_AGENT"] = "1"
        state_dir = self._state_dir()

        try:
            if provider == "agy":
                bridge = os.path.join(PLUGIN_DIR, "bridges", "acp_bridge.py")
                cmd = [
                    "python3",
                    bridge,
                    "agy",
                    "acp",
                    "--gemini-dir",
                    os.path.join(state_dir, "agy-gemini"),
                    "--app-data-dir",
                    "agy-app",
                    "--include-default-customizations=false",
                    "--dangerously-skip-permissions",
                ]
                cfg_line: dict[str, Any] = {
                    "type": "config",
                    "systemPrompt": system_prompt,
                }
                if model:
                    cfg_line["model"] = model
                if effort:
                    cfg_line["effort"] = effort
                if resume_id:
                    cfg_line["resumeId"] = resume_id
                reply, new_sid = self._run_bridge_turn(cmd, cfg_line, msg.text, work_dir, env)
            elif provider == "ollama":
                bridge = os.path.join(PLUGIN_DIR, "bridges", "ollama_bridge.py")
                cmd = ["python3", bridge]
                cfg_line = {"type": "config", "systemPrompt": system_prompt}
                if model:
                    cfg_line["model"] = model
                if effort:
                    cfg_line["effort"] = effort
                if resume_id:
                    cfg_line["resumeId"] = resume_id
                reply, new_sid = self._run_bridge_turn(cmd, cfg_line, msg.text, work_dir, env)
            elif provider == "claude":
                reply, new_sid = self._run_claude_turn(
                    msg.text, system_prompt, resume_id, model, work_dir, env
                )
            else:
                return f"Провайдер '{provider}' пока не поддерживается для удалённого чата."
        except Exception as exc:
            return f"Не удалось получить ответ от {provider}: {exc}"

        if new_sid:
            with self._lock:
                self._sessions[key] = new_sid
            self._record_session(provider, new_sid, msg, work_dir)
        return reply or "(пустой ответ)"
