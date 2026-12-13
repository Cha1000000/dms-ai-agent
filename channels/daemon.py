#!/usr/bin/env python3
"""Background daemon for Jarvis messenger channels (dms-agent-channels.service).

Runs all enabled adapters (Telegram Bot + optional Telethon, MAX PyMax, WhatsApp
Neonize), dispatches explicitly approved outbound messages from pending_sends,
and publishes live status JSON to $XDG_RUNTIME_DIR/dms-agent-channels-status.json.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import tempfile
import threading
import time
from typing import Any, Callable

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_DIR not in sys.path:
    sys.path.insert(0, PLUGIN_DIR)

from channels.agent_runner import AgentRunner
from channels.base import remove_qr_png
from channels.config import channels_dir, has_max_session, load_config, status_file_path
from channels.store import MessageStore


def dispatch_approved_sends(
    store: MessageStore,
    senders: dict[str, Callable[[str, str], Any]],
) -> int:
    """Deliver all pending_sends rows that have been explicitly marked 'approved'."""
    rows = store.list_pending_sends(status="approved", limit=50)
    sent_count = 0
    for row in rows:
        plat = str(row.get("platform") or "")
        sender = senders.get(plat)
        if sender is None:
            continue
        try:
            sender(str(row["chat_id"]), str(row["text"]))
            store.set_pending_status(row["id"], "sent")
            sent_count += 1
        except Exception as exc:
            store.set_pending_status(row["id"], "failed", error=str(exc)[:300])
    return sent_count


class ChannelsDaemon:
    def __init__(self) -> None:
        self.cfg = load_config()
        self.store = MessageStore()
        self.runner = AgentRunner()
        self._stop = threading.Event()
        self._status_lock = threading.Lock()
        self._status: dict[str, Any] = {
            "pid": os.getpid(),
            "startedAt": time.time(),
            "channels": {
                "telegram": {"state": "disabled", "detail": ""},
                "telegramUser": {"state": "disabled", "detail": ""},
                "max": {"state": "disabled", "detail": ""},
                "whatsapp": {"state": "disabled", "detail": ""},
            },
        }
        self._senders: dict[str, Callable[[str, str], Any]] = {}
        self._notified_pending: set[str] = set()
        self._tg_bot: Any = None
        self._tg_user: Any = None
        self._max_adapter: Any = None
        self._wa_adapter: Any = None
        self._async_loop: asyncio.AbstractEventLoop | None = None

    def _set_channel_status(self, name: str, state: str, detail: str = "") -> None:
        with self._status_lock:
            self._status["channels"][name] = {
                "state": state,
                "detail": str(detail or ""),
                "updatedAt": time.time(),
            }
            snapshot = json.dumps(self._status, ensure_ascii=False)
        path = status_file_path()
        directory = os.path.dirname(path)
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".ch-status-", suffix=".tmp")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(snapshot)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def _handle_tg_callback(self, _uid: str, data: str) -> str:
        parts = str(data or "").split(":", 2)
        if len(parts) == 3 and parts[0] == "send":
            action, req_id = parts[1], parts[2]
            if action == "approve":
                ok = self.store.set_pending_status(req_id, "approved")
                return "Отправка подтверждена" if ok else "Запрос не найден"
            if action == "cancel":
                ok = self.store.set_pending_status(req_id, "cancelled")
                return "Отправка отменена" if ok else "Запрос не найден"
        return "Неизвестное действие"

    def _start_telegram_bot(self) -> None:
        tg_cfg = self.cfg.get("telegram") or {}
        if not tg_cfg.get("enabled"):
            return
        token = str(tg_cfg.get("botToken") or "").strip()
        allowed = tg_cfg.get("allowedUserIds") or []
        if not token:
            self._set_channel_status("telegram", "error", "Bot token is not configured")
            return
        if not allowed:
            self._set_channel_status("telegram", "error", "allowedUserIds is empty")
            return
        from channels.telegram_channel import TelegramBotAdapter

        bot = TelegramBotAdapter(
            token=token,
            allowed_user_ids=allowed,
            on_message=self.runner.handle_message,
            on_callback=self._handle_tg_callback,
            voice_reply=bool(self.cfg.get("voiceReply")),
        )
        self._tg_bot = bot

        def _worker() -> None:
            bot.run_forever(on_status=lambda st, d: self._set_channel_status("telegram", st, d))

        threading.Thread(target=_worker, name="tg-bot", daemon=True).start()

    def _start_whatsapp(self) -> None:
        wa_cfg = self.cfg.get("whatsapp") or {}
        if not wa_cfg.get("enabled"):
            return
        from channels.whatsapp_channel import WhatsAppChannelAdapter

        adapter = WhatsAppChannelAdapter(
            store=self.store,
            on_message=self.runner.handle_message,
            remote_enabled=bool(wa_cfg.get("remoteEnabled")),
            remote_chat_name=str(wa_cfg.get("remoteChatName") or "Джарвис"),
        )
        self._wa_adapter = adapter
        self._senders["whatsapp"] = adapter.send_outbound

        def _worker() -> None:
            session_db = os.path.join(channels_dir(), "whatsapp", "session.sqlite3")
            while not self._stop.is_set():
                if not os.path.isfile(session_db):
                    self._set_channel_status("whatsapp", "awaiting_qr", "Link via QR in Settings")
                    self._stop.wait(3)
                    continue
                try:
                    adapter.run_blocking(
                        on_status=lambda st, d: self._set_channel_status("whatsapp", st, d)
                    )
                except Exception as exc:
                    self._set_channel_status("whatsapp", "error", str(exc)[:200])
                self._stop.wait(5)

        threading.Thread(target=_worker, name="whatsapp", daemon=True).start()

    async def _run_async_adapters(self) -> None:
        self._async_loop = asyncio.get_running_loop()
        tasks: list[asyncio.Task[Any]] = []

        # Optional Telethon personal account for Telegram MCP.
        tg_cfg = self.cfg.get("telegram") or {}
        api_id = str(tg_cfg.get("apiId") or "").strip()
        api_hash = str(tg_cfg.get("apiHash") or "").strip()
        tg_session = os.path.join(channels_dir(), "telegram", "user")
        if tg_cfg.get("enabled") and tg_cfg.get("mcpEnabled") and api_id.isdigit() and api_hash:
            if os.path.isfile(tg_session + ".session"):
                from channels.telegram_channel import TelegramUserAdapter

                tg_user = TelegramUserAdapter(int(api_id), api_hash, tg_session, self.store)
                self._tg_user = tg_user

                async def _tg_user_task() -> None:
                    try:
                        self._set_channel_status("telegramUser", "connecting", "")
                        await tg_user.start()
                        self._set_channel_status("telegramUser", "connected", "")
                        self._senders["telegram"] = lambda cid, txt: asyncio.run_coroutine_threadsafe(
                            tg_user.send_outbound(cid, txt), self._async_loop  # type: ignore[arg-type]
                        ).result(timeout=25)
                        while not self._stop.is_set():
                            await asyncio.sleep(2)
                    except Exception as exc:
                        self._set_channel_status("telegramUser", "error", str(exc)[:200])

                tasks.append(asyncio.create_task(_tg_user_task()))
            else:
                self._set_channel_status("telegramUser", "awaiting_login", "Run telegram-login")

        # MAX (PyMax WebClient).
        max_cfg = self.cfg.get("max") or {}
        if max_cfg.get("enabled"):
            from channels.max_channel import MaxChannelAdapter

            max_adapter = MaxChannelAdapter(
                store=self.store,
                on_message=self.runner.handle_message,
                remote_enabled=bool(max_cfg.get("remoteEnabled")),
                remote_chat_name=str(max_cfg.get("remoteChatName") or "Джарвис"),
            )
            self._max_adapter = max_adapter
            self._senders["max"] = max_adapter.send_outbound

            async def _max_task() -> None:
                while not self._stop.is_set():
                    if not has_max_session():
                        self._set_channel_status("max", "awaiting_qr", "Link via QR in Settings")
                        await asyncio.sleep(3)
                        continue
                    try:
                        await max_adapter.start_client(
                            on_status=lambda st, d: self._set_channel_status("max", st, d)
                        )
                    except Exception as exc:
                        self._set_channel_status("max", "error", str(exc)[:200])
                    await asyncio.sleep(5)

            tasks.append(asyncio.create_task(_max_task()))

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _notify_pending_in_telegram(self) -> None:
        """Forward newly created pending_sends to the owner in Telegram with inline Approve/Cancel."""
        if not self._tg_bot:
            return
        allowed = (self.cfg.get("telegram") or {}).get("allowedUserIds") or []
        if not allowed:
            return
        owner_chat = str(allowed[0])
        for req in self.store.list_pending_sends("pending", limit=20):
            rid = req["id"]
            if rid in self._notified_pending:
                continue
            self._notified_pending.add(rid)
            try:
                self._tg_bot.send_approval_prompt(owner_chat, req)
            except Exception:
                pass

    def run(self) -> int:
        def _sig_handler(_signum: int, _frame: Any) -> None:
            self.stop()

        signal.signal(signal.SIGTERM, _sig_handler)
        signal.signal(signal.SIGINT, _sig_handler)

        # Write initial status immediately.
        self._set_channel_status("telegram", "disabled")
        self._start_telegram_bot()
        self._start_whatsapp()

        async_thread = threading.Thread(
            target=lambda: asyncio.run(self._run_async_adapters()),
            name="async-channels",
            daemon=True,
        )
        async_thread.start()

        try:
            while not self._stop.is_set():
                dispatch_approved_sends(self.store, self._senders)
                self._notify_pending_in_telegram()
                self._stop.wait(1.0)
        finally:
            self.stop()
            self.store.close()
            remove_qr_png("max")
            remove_qr_png("whatsapp")
        return 0

    def stop(self) -> None:
        self._stop.set()
        if self._tg_bot:
            self._tg_bot.stop()
        if self._wa_adapter:
            self._wa_adapter.stop()


def main() -> int:
    return ChannelsDaemon().run()


if __name__ == "__main__":
    raise SystemExit(main())
