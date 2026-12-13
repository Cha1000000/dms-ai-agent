#!/usr/bin/env python3
"""Private configuration & systemd helper for Jarvis messenger channels.

Stores configuration and tokens strictly in:
  $XDG_STATE_HOME/dms-agent/channels/config.json  (dir 0700, file 0600)

Secrets (Telegram bot token, Telethon apiHash) are never printed by public_config()
and are accepted by CLI strictly via stdin (never command-line argv).
"""
from __future__ import annotations

import argparse
import copy
import fcntl
import json
import os
import subprocess
import sys
import tempfile
from typing import Any

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVICE_NAME = "dms-agent-channels.service"

DEFAULT_CONFIG: dict[str, Any] = {
    "provider": "agy",
    "model": "",
    "effort": "",
    "workDir": "~",
    "voiceReply": False,
    "telegram": {
        "enabled": False,
        "botToken": "",
        "allowedUserIds": [],
        "mcpEnabled": True,
        "apiId": "",
        "apiHash": "",
    },
    "max": {
        "enabled": False,
        "remoteEnabled": False,
        "remoteChatName": "Джарвис",
        "mcpEnabled": True,
    },
    "whatsapp": {
        "enabled": False,
        "remoteEnabled": False,
        "remoteChatName": "Джарвис",
        "mcpEnabled": True,
    },
}

_SECRET_FIELDS = {
    ("telegram", "botToken"): "hasBotToken",
    ("telegram", "apiHash"): "hasApiHash",
}


def channels_dir() -> str:
    state_home = os.path.expanduser(os.environ.get("XDG_STATE_HOME") or "~/.local/state")
    return os.path.join(state_home, "dms-agent", "channels")


def config_path() -> str:
    return os.path.join(channels_dir(), "config.json")


def status_file_path() -> str:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    return os.path.join(runtime, "dms-agent-channels-status.json")


def channels_venv_python() -> str:
    return os.path.expanduser("~/.local/share/dms-ai-agent/channels-venv/bin/python")


def _ensure_private_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    if not isinstance(override, dict):
        return out
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class _LockedConfig:
    def __enter__(self) -> "_LockedConfig":
        directory = channels_dir()
        _ensure_private_dir(directory)
        lock_path = config_path() + ".lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        os.fchmod(fd, 0o600)
        self._fh = os.fdopen(fd, "r+")
        fcntl.flock(self._fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc: Any) -> bool:
        try:
            fcntl.flock(self._fh, fcntl.LOCK_UN)
        finally:
            self._fh.close()
        return False


def _read_raw() -> dict[str, Any]:
    path = config_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_atomic(data: dict[str, Any]) -> None:
    directory = channels_dir()
    _ensure_private_dir(directory)
    path = config_path()
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".config-", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_config() -> dict[str, Any]:
    return _deep_merge(DEFAULT_CONFIG, _read_raw())


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    merged = _deep_merge(DEFAULT_CONFIG, cfg)
    with _LockedConfig():
        _write_atomic(merged)
    return merged


def set_field(section: str, key: str, value: Any) -> dict[str, Any]:
    with _LockedConfig():
        cfg = _deep_merge(DEFAULT_CONFIG, _read_raw())
        if section in ("", "_", "root"):
            cfg[key] = value
        else:
            sec = cfg.setdefault(section, {})
            if not isinstance(sec, dict):
                sec = {}
                cfg[section] = sec
            sec[key] = value
        _write_atomic(cfg)
    return cfg


def set_secret(section: str, key: str, value: str) -> dict[str, Any]:
    if (section, key) not in _SECRET_FIELDS:
        raise ValueError(f"Unknown secret field: {section}.{key}")
    return set_field(section, key, str(value or "").strip())


def public_config(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    data = copy.deepcopy(cfg if cfg is not None else load_config())
    for (section, key), flag_name in _SECRET_FIELDS.items():
        sec = data.get(section)
        if isinstance(sec, dict):
            val = str(sec.pop(key, "") or "").strip()
            sec[flag_name] = bool(val)
    return data


def _systemd_unit_path() -> str:
    return os.path.expanduser(f"~/.config/systemd/user/{SERVICE_NAME}")


def _systemd_unit_content() -> str:
    py = channels_venv_python()
    if not os.path.isfile(py):
        py = sys.executable or "/usr/bin/python3"
    daemon_py = os.path.join(PLUGIN_DIR, "channels", "daemon.py")
    return (
        "[Unit]\n"
        "Description=Jarvis Messenger Channels Daemon (Telegram, MAX, WhatsApp)\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={PLUGIN_DIR}\n"
        f"ExecStart={py} {daemon_py}\n"
        "Restart=on-failure\n"
        "RestartSec=5\n"
        "Environment=PYTHONUNBUFFERED=1\n"
        "Environment=DMS_AGENT=1\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def service_action(action: str) -> dict[str, Any]:
    unit_path = _systemd_unit_path()
    if action == "install":
        os.makedirs(os.path.dirname(unit_path), exist_ok=True)
        with open(unit_path, "w", encoding="utf-8") as fh:
            fh.write(_systemd_unit_content())
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        subprocess.run(["systemctl", "--user", "enable", SERVICE_NAME], check=False)
        register_messengers_mcp()
        return {"ok": True, "unitPath": unit_path}
    if action == "uninstall":
        subprocess.run(["systemctl", "--user", "disable", "--now", SERVICE_NAME], check=False)
        try:
            os.unlink(unit_path)
        except OSError:
            pass
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        return {"ok": True}
    if action in ("start", "stop", "restart"):
        if action in ("start", "restart") and not os.path.isfile(unit_path):
            service_action("install")
        proc = subprocess.run(
            ["systemctl", "--user", action, SERVICE_NAME],
            capture_output=True,
            text=True,
        )
        return {
            "ok": proc.returncode == 0,
            "stderr": (proc.stderr or "").strip(),
        }
    raise ValueError(f"Unsupported service action: {action}")


def register_messengers_mcp() -> str:
    """Ensure the unified messengers MCP server is declared in ~/.local/state/dms-agent/mcp.json."""
    state_home = os.path.expanduser(os.environ.get("XDG_STATE_HOME") or "~/.local/state")
    mcp_path = os.path.join(state_home, "dms-agent", "mcp.json")
    os.makedirs(os.path.dirname(mcp_path), mode=0o700, exist_ok=True)
    data: dict[str, Any] = {}
    try:
        with open(mcp_path, encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        data = {}

    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers

    mcp_script = os.path.join(PLUGIN_DIR, "channels", "messengers_mcp.py")
    existing = servers.get("messengers")
    enabled_val = existing.get("enabled", True) if isinstance(existing, dict) else True
    servers["messengers"] = {
        "command": "python3",
        "args": [mcp_script],
        "enabled": enabled_val,
    }
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(mcp_path), prefix=".mcp-", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, mcp_path)
        os.chmod(mcp_path, 0o600)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return mcp_path


def has_max_session() -> bool:
    """Return True only when PyMax's session.db contains a real non-empty auth token."""
    import sqlite3

    db = os.path.join(channels_dir(), "max", "session.db")
    if not os.path.isfile(db):
        return False
    try:
        conn = sqlite3.connect(db, timeout=2.0)
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE token IS NOT NULL AND token != ''"
            ).fetchone()
            return bool(row and row[0] > 0)
        finally:
            conn.close()
    except Exception:
        return False


def build_status() -> dict[str, Any]:
    from channels.base import qr_png_path
    from channels.store import MessageStore

    svc_active = False
    try:
        r = subprocess.run(
            ["systemctl", "--user", "is-active", SERVICE_NAME],
            capture_output=True,
            text=True,
            timeout=3,
        )
        svc_active = r.stdout.strip() == "active"
    except Exception:
        svc_active = False

    runtime_status: dict[str, Any] = {}
    try:
        with open(status_file_path(), encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            runtime_status = loaded
    except (OSError, ValueError):
        pass

    qr_files: dict[str, Any] = {}
    for plat in ("telegram", "max", "whatsapp"):
        p = qr_png_path(plat)
        if os.path.isfile(p):
            try:
                st = os.stat(p)
                qr_files[plat] = {"path": p, "mtime": int(st.st_mtime * 1000)}
            except OSError:
                pass

    pending: list[dict[str, Any]] = []
    chat_counts: dict[str, int] = {}
    try:
        store = MessageStore()
        try:
            pending = store.list_pending_sends("pending", limit=20)
            chat_counts = store.count_chats_by_platform()
        finally:
            store.close()
    except Exception:
        pass

    return {
        "config": public_config(),
        "serviceActive": svc_active,
        "serviceInstalled": os.path.isfile(_systemd_unit_path()),
        "venvReady": os.path.isfile(channels_venv_python()),
        "runtime": runtime_status,
        "qrFiles": qr_files,
        "pendingSends": pending,
        "chatCounts": chat_counts,
        "sessionFiles": {
            "telegramUser": os.path.isfile(os.path.join(channels_dir(), "telegram", "user.session")),
            "max": has_max_session(),
            "whatsapp": os.path.isfile(os.path.join(channels_dir(), "whatsapp", "session.sqlite3")),
        },
    }


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Jarvis messenger channels configuration CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")
    sub.add_parser("register-mcp")

    p_set = sub.add_parser("set-field")
    p_set.add_argument("section")
    p_set.add_argument("key")
    p_set.add_argument("value_json")

    p_sec = sub.add_parser("set-secret")
    p_sec.add_argument("section")
    p_sec.add_argument("key")

    p_clr = sub.add_parser("clear-secret")
    p_clr.add_argument("section")
    p_clr.add_argument("key")

    p_svc = sub.add_parser("service")
    p_svc.add_argument("action", choices=["install", "start", "stop", "restart", "uninstall"])

    p_app = sub.add_parser("approve-send")
    p_app.add_argument("request_id")

    p_can = sub.add_parser("cancel-send")
    p_can.add_argument("request_id")

    args = parser.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(build_status(), ensure_ascii=False))
        return 0
    if args.cmd == "register-mcp":
        path = register_messengers_mcp()
        print(json.dumps({"ok": True, "path": path}, ensure_ascii=False))
        return 0
    if args.cmd == "set-field":
        try:
            val = json.loads(args.value_json)
        except ValueError:
            val = args.value_json
        cfg = set_field(args.section, args.key, val)
        print(json.dumps({"ok": True, "config": public_config(cfg)}, ensure_ascii=False))
        return 0
    if args.cmd == "set-secret":
        secret = sys.stdin.read().strip()
        cfg = set_secret(args.section, args.key, secret)
        print(json.dumps({"ok": True, "config": public_config(cfg)}, ensure_ascii=False))
        return 0
    if args.cmd == "clear-secret":
        cfg = set_secret(args.section, args.key, "")
        print(json.dumps({"ok": True, "config": public_config(cfg)}, ensure_ascii=False))
        return 0
    if args.cmd == "service":
        print(json.dumps(service_action(args.action), ensure_ascii=False))
        return 0
    if args.cmd in ("approve-send", "cancel-send"):
        from channels.store import MessageStore

        store = MessageStore()
        try:
            status = "approved" if args.cmd == "approve-send" else "cancelled"
            ok = store.set_pending_status(args.request_id, status)
        finally:
            store.close()
        print(json.dumps({"ok": ok, "id": args.request_id, "status": status}, ensure_ascii=False))
        return 0 if ok else 1
    return 1


if __name__ == "__main__":
    if PLUGIN_DIR not in sys.path:
        sys.path.insert(0, PLUGIN_DIR)
    raise SystemExit(_cli())
