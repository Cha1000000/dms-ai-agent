#!/usr/bin/env python3
"""Interactive / QR linking CLI for Jarvis messenger channels.

Run with ~/.local/share/dms-ai-agent/channels-venv/bin/python:
  auth_cli.py max-qr          generate QR PNG in XDG_RUNTIME_DIR and wait for scan
  auth_cli.py whatsapp-qr     generate QR PNG in XDG_RUNTIME_DIR and wait for scan
  auth_cli.py telegram-login  interactive Telethon personal-account login (terminal)
  auth_cli.py clear-qr        remove temporary QR PNG files
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_DIR not in sys.path:
    sys.path.insert(0, PLUGIN_DIR)

from channels.base import remove_qr_png, save_qr_png
from channels.config import channels_dir, load_config


async def _run_max_qr(timeout: int = 180) -> int:
    from pymax import QrAuthFlow, WebClient  # type: ignore
    from channels.max_channel import FileQrHandler

    work_dir = os.path.join(channels_dir(), "max")
    os.makedirs(work_dir, mode=0o700, exist_ok=True)
    done = asyncio.Event()
    flow = QrAuthFlow(FileQrHandler("max"))
    client = WebClient(session_name="session.db", work_dir=work_dir, auth_flow=flow)

    @client.on_start()
    async def _on_start(*_args) -> None:
        remove_qr_png("max")
        done.set()

    task = asyncio.create_task(client.start())
    try:
        await asyncio.wait_for(done.wait(), timeout=timeout)
        print(json.dumps({"ok": True, "platform": "max"}, ensure_ascii=False))
        return 0
    except asyncio.TimeoutError:
        remove_qr_png("max")
        print(json.dumps({"ok": False, "error": "QR timeout"}, ensure_ascii=False))
        return 1
    finally:
        try:
            await client.close()
        except Exception:
            pass
        task.cancel()


def _run_whatsapp_qr(timeout: int = 180) -> int:
    from neonize.client import NewClient  # type: ignore
    from neonize.events import ConnectedEv  # type: ignore
    from channels.whatsapp_channel import handle_whatsapp_qr_bytes

    wa_dir = os.path.join(channels_dir(), "whatsapp")
    os.makedirs(wa_dir, mode=0o700, exist_ok=True)
    session_db = os.path.join(wa_dir, "session.sqlite3")
    done = threading.Event()
    client = NewClient(session_db)

    @client.event.qr
    def _on_qr(_client, qr_bytes: bytes) -> None:
        handle_whatsapp_qr_bytes(qr_bytes)

    @client.event(ConnectedEv)
    def _on_connected(_client, _ev) -> None:
        remove_qr_png("whatsapp")
        done.set()
        try:
            _client.disconnect()
        except Exception:
            pass

    thread = threading.Thread(target=client.connect, daemon=True)
    thread.start()
    ok = done.wait(timeout=timeout)
    if not ok:
        remove_qr_png("whatsapp")
        try:
            client.disconnect()
        except Exception:
            pass
        print(json.dumps({"ok": False, "error": "QR timeout"}, ensure_ascii=False), flush=True)
        os._exit(1)
    print(json.dumps({"ok": True, "platform": "whatsapp"}, ensure_ascii=False), flush=True)
    os._exit(0)


async def _run_telegram_qr(timeout: int = 180) -> int:
    from telethon import TelegramClient  # type: ignore
    from telethon.errors import SessionPasswordNeededError  # type: ignore

    cfg = load_config().get("telegram") or {}
    api_id_raw = str(cfg.get("apiId") or "").strip()
    api_hash = str(cfg.get("apiHash") or "").strip()
    if not api_id_raw.isdigit() or not api_hash:
        print(json.dumps({"ok": False, "error": "Set telegram apiId and apiHash first"}, ensure_ascii=False))
        return 1
    tg_dir = os.path.join(channels_dir(), "telegram")
    os.makedirs(tg_dir, mode=0o700, exist_ok=True)
    session_path = os.path.join(tg_dir, "user")
    client = TelegramClient(session_path, int(api_id_raw), api_hash)
    await client.connect()
    try:
        if await client.is_user_authorized():
            remove_qr_png("telegram")
            print(json.dumps({"ok": True, "platform": "telegram", "alreadyAuthorized": True}, ensure_ascii=False))
            return 0
        deadline = asyncio.get_running_loop().time() + timeout
        qr = await client.qr_login()
        while True:
            save_qr_png(qr.url, "telegram")
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                print(json.dumps({"ok": False, "error": "QR timeout"}, ensure_ascii=False))
                return 1
            try:
                await qr.wait(timeout=min(25.0, remaining))
                break
            except asyncio.TimeoutError:
                await qr.recreate()
            except SessionPasswordNeededError:
                print(json.dumps({
                    "ok": False,
                    "need2fa": True,
                    "error": "2FA cloud password enabled — finish via terminal: auth_cli.py telegram-login",
                }, ensure_ascii=False))
                return 2
        if os.path.isfile(session_path + ".session"):
            os.chmod(session_path + ".session", 0o600)
        me = await client.get_me()
        print(json.dumps({
            "ok": True,
            "platform": "telegram",
            "user": getattr(me, "first_name", ""),
            "id": getattr(me, "id", ""),
        }, ensure_ascii=False))
        return 0
    finally:
        remove_qr_png("telegram")
        await client.disconnect()


async def _run_telegram_login() -> int:
    from telethon import TelegramClient  # type: ignore

    cfg = load_config().get("telegram") or {}
    api_id_raw = str(cfg.get("apiId") or "").strip()
    api_hash = str(cfg.get("apiHash") or "").strip()
    if not api_id_raw.isdigit() or not api_hash:
        print("Error: set telegram apiId and apiHash in Settings first.", file=sys.stderr)
        return 1
    tg_dir = os.path.join(channels_dir(), "telegram")
    os.makedirs(tg_dir, mode=0o700, exist_ok=True)
    session_path = os.path.join(tg_dir, "user")
    client = TelegramClient(session_path, int(api_id_raw), api_hash)
    await client.start()
    if os.path.isfile(session_path + ".session"):
        os.chmod(session_path + ".session", 0o600)
    me = await client.get_me()
    print(f"Authorized Telegram personal account: {getattr(me, 'first_name', '')} (id={getattr(me, 'id', '')})")
    await client.disconnect()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Link MAX / WhatsApp / Telegram personal accounts")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_max = sub.add_parser("max-qr")
    p_max.add_argument("--timeout", type=int, default=180)
    p_wa = sub.add_parser("whatsapp-qr")
    p_wa.add_argument("--timeout", type=int, default=180)
    p_tg = sub.add_parser("telegram-qr")
    p_tg.add_argument("--timeout", type=int, default=180)
    sub.add_parser("telegram-login")
    sub.add_parser("clear-qr")

    args = parser.parse_args(argv)
    if args.cmd == "max-qr":
        return asyncio.run(_run_max_qr(timeout=args.timeout))
    if args.cmd == "whatsapp-qr":
        return _run_whatsapp_qr(timeout=args.timeout)
    if args.cmd == "telegram-qr":
        return asyncio.run(_run_telegram_qr(timeout=args.timeout))
    if args.cmd == "telegram-login":
        return asyncio.run(_run_telegram_login())
    if args.cmd == "clear-qr":
        remove_qr_png("telegram")
        remove_qr_png("max")
        remove_qr_png("whatsapp")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
