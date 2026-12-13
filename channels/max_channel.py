"""MAX messenger channel adapter (via PyMax WebClient personal account).

Design rules:
- NEVER auto-reply in "Избранное" (Favorites) or personal chats with other people.
- Remote Jarvis replies happen ONLY when remote_enabled=True AND the chat is a
  group whose title matches remote_chat_name (default: "Джарвис"), with echo
  suppression so Jarvis never loops on its own messages.
- All synced/incoming chats and messages are indexed in MessageStore for MCP.
- Outbound messages to contacts are sent ONLY through send_outbound() after explicit
  user approval in pending_sends.
"""
from __future__ import annotations

import asyncio
import collections
import os
import threading
import time
from typing import Any, Callable, Optional

from channels.base import ChannelMessage, remove_qr_png, save_qr_png, split_text
from channels.config import channels_dir


class _DoneAwaitable:
    """Returned by FileQrHandler.show_qr so both sync callers and `await` work cleanly."""

    def __init__(self, value: str) -> None:
        self.value = value

    def __await__(self):
        if False:
            yield None
        return self.value

    def __str__(self) -> str:
        return self.value


class FileQrHandler:
    """PyMax QrHandler implementation that renders QR codes to XDG_RUNTIME_DIR PNG."""

    def __init__(self, platform: str = "max") -> None:
        self.platform = platform

    def show_qr(self, qr_url: str) -> _DoneAwaitable:
        path = save_qr_png(str(qr_url), self.platform)
        return _DoneAwaitable(path)


def _normalize_title(title: str) -> str:
    return " ".join(str(title or "").strip().split()).casefold()


class MaxChannelAdapter:
    platform = "max"

    def __init__(
        self,
        store: Any,
        on_message: Callable[[ChannelMessage], str],
        remote_enabled: bool = False,
        remote_chat_name: str = "Джарвис",
        send_fn: Optional[Callable[[str, str], Any]] = None,
    ) -> None:
        self.store = store
        self.on_message = on_message
        self.remote_enabled = bool(remote_enabled)
        self.remote_chat_name = str(remote_chat_name or "Джарвис").strip()
        self._send_fn = send_fn
        self._recent_bot_texts: collections.deque[str] = collections.deque(maxlen=40)
        self._client: Any = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._chat_titles: dict[str, tuple[str, bool]] = {}
        self._lock = threading.Lock()

    def _is_dedicated_remote_chat(self, chat_title: str, is_group: bool) -> bool:
        if not self.remote_enabled:
            return False
        if not is_group:
            # Never auto-reply in personal DMs or "Избранное" (Saved Messages).
            return False
        target = _normalize_title(self.remote_chat_name)
        if not target:
            return False
        return _normalize_title(chat_title) == target

    def _is_bot_echo(self, text: str) -> bool:
        norm = str(text or "").strip()
        with self._lock:
            return norm in self._recent_bot_texts

    def _remember_bot_text(self, text: str) -> None:
        norm = str(text or "").strip()
        if not norm:
            return
        with self._lock:
            self._recent_bot_texts.append(norm)

    def send_outbound(self, chat_id: str, text: str) -> None:
        chunks = split_text(text, limit=3800)
        if not chunks:
            return
        if self._send_fn is not None:
            for chunk in chunks:
                self._send_fn(str(chat_id), chunk)
            return
        if self._client is None or self._loop is None:
            raise RuntimeError("MAX client is not connected")
        cid: Any = int(chat_id) if str(chat_id).lstrip("-").isdigit() else str(chat_id)
        for chunk in chunks:
            fut = asyncio.run_coroutine_threadsafe(
                self._client.send_message(cid, chunk),
                self._loop,
            )
            fut.result(timeout=25)

    def handle_incoming_event(
        self,
        chat_id: str,
        chat_title: str,
        message_id: str,
        sender_id: str,
        sender_name: str,
        text: str,
        is_outgoing: bool,
        is_group: bool,
        timestamp: Optional[float] = None,
    ) -> Optional[str]:
        ts = float(timestamp if timestamp is not None else time.time())
        cid = str(chat_id)
        title = str(chat_title or cid)
        body = str(text or "").strip()

        # Index every chat/message for MCP search & unread summary.
        self.store.upsert_chat(
            "max",
            cid,
            title,
            is_group=bool(is_group),
            unread_count=0 if is_outgoing else 1,
            last_ts=ts,
        )
        if body:
            self.store.add_message(
                "max",
                cid,
                str(message_id or f"max-{int(ts * 1000)}"),
                str(sender_name or sender_id),
                str(sender_id or ""),
                bool(is_outgoing),
                body,
                ts,
            )

        if not body:
            return None
        if not self._is_dedicated_remote_chat(title, bool(is_group)):
            return None
        if self._is_bot_echo(body):
            return None

        ch_msg = ChannelMessage(
            platform="max",
            chat_id=cid,
            chat_title=title,
            sender_id=str(sender_id or ""),
            sender_name=str(sender_name or ""),
            text=body,
            message_id=str(message_id or ""),
            timestamp=ts,
            is_group=bool(is_group),
        )
        reply = str(self.on_message(ch_msg) or "").strip()
        if reply:
            for chunk in split_text(reply, limit=3800):
                self._remember_bot_text(chunk)
            self.send_outbound(cid, reply)
        return reply

    async def start_client(self, on_status: Optional[Callable[[str, str], None]] = None) -> None:
        from pymax import QrAuthFlow, WebClient  # type: ignore

        work_dir = os.path.join(channels_dir(), "max")
        os.makedirs(work_dir, mode=0o700, exist_ok=True)
        self._loop = asyncio.get_running_loop()
        flow = QrAuthFlow(FileQrHandler("max"))
        self._client = WebClient(session_name="session.db", work_dir=work_dir, auth_flow=flow)

        @self._client.on_start()
        async def _on_start(*_args) -> None:
            remove_qr_png("max")
            if on_status:
                on_status("connected", "")
            await self._sync_chats()

        @self._client.on_message()
        async def _on_message(message: Any, *_args) -> None:
            try:
                cid = str(getattr(message, "chat_id", ""))
                if not cid:
                    return
                title, is_group = self._chat_titles.get(cid, (cid, False))
                if title == cid:
                    try:
                        chat = await self._client.get_chat(int(cid))
                        if chat:
                            title = str(getattr(chat, "title", None) or cid)
                            ctype = str(getattr(chat, "type", "")).upper()
                            is_group = ctype not in ("DIALOG", "PRIVATE", "FAVORITES")
                            self._chat_titles[cid] = (title, is_group)
                    except Exception:
                        pass
                me = getattr(self._client, "me", None)
                my_id = str(getattr(me, "id", "") or "")
                sender_id = str(getattr(message, "sender", "") or "")
                is_out = bool(my_id and sender_id == my_id)
                text = str(getattr(message, "text", "") or "")
                mid = str(getattr(message, "id", "") or "")
                ts_raw = getattr(message, "time", None)
                ts = float(ts_raw) / 1000.0 if isinstance(ts_raw, (int, float)) and ts_raw > 1e12 else time.time()

                await asyncio.to_thread(
                    self.handle_incoming_event,
                    cid,
                    title,
                    mid,
                    sender_id,
                    sender_id,
                    text,
                    is_out,
                    is_group,
                    ts,
                )
            except Exception:
                pass

        if on_status:
            on_status("connecting", "")
        await self._client.start()

    def _format_user_name(self, user: Any) -> str:
        names = getattr(user, "names", None) or []
        for n in names:
            full = " ".join(
                p for p in (getattr(n, "first_name", ""), getattr(n, "last_name", "")) if p
            ).strip()
            if full:
                return full
            raw = str(getattr(n, "name", "") or "").strip()
            if raw:
                return raw
        return str(getattr(user, "phone", "") or getattr(user, "id", "") or "")

    async def _resolve_chat_meta(self, chat: Any, users_by_id: dict[str, str], my_id: str) -> tuple[str, bool]:
        cid = str(getattr(chat, "id", ""))
        ctype = str(getattr(chat, "type", "")).upper()
        is_group = ctype not in ("DIALOG", "PRIVATE", "FAVORITES")
        title = str(getattr(chat, "title", None) or "").strip()
        if not title and not is_group:
            participants = getattr(chat, "participants", None) or {}
            p_ids = list(participants.keys()) if isinstance(participants, dict) else list(participants)
            for pid in p_ids:
                s_pid = str(pid)
                if s_pid and s_pid != my_id:
                    if s_pid in users_by_id:
                        title = users_by_id[s_pid]
                    else:
                        try:
                            u = await self._client.get_user(int(s_pid))
                            if u:
                                title = self._format_user_name(u)
                                users_by_id[s_pid] = title
                        except Exception:
                            pass
                    if title:
                        break
        return (title or cid), is_group

    async def _sync_chats(self) -> None:
        if not self._client:
            return
        try:
            me = getattr(self._client, "me", None)
            my_id = str(getattr(me, "id", "") or "")
            users_by_id: dict[str, str] = {}
            for u in (getattr(self._client, "contacts", None) or []):
                if u is None:
                    continue
                uid = str(getattr(u, "id", "") or "")
                if uid:
                    users_by_id[uid] = self._format_user_name(u)

            chats_by_id: dict[str, Any] = {}
            for chat in (getattr(self._client, "chats", None) or []):
                cid = str(getattr(chat, "id", ""))
                if cid:
                    chats_by_id[cid] = chat
            try:
                fetched = await self._client.fetch_chats() or []
                for chat in fetched:
                    cid = str(getattr(chat, "id", ""))
                    if cid:
                        chats_by_id[cid] = chat
            except Exception:
                pass

            for cid, chat in chats_by_id.items():
                title, is_group = await self._resolve_chat_meta(chat, users_by_id, my_id)
                self._chat_titles[cid] = (title, is_group)
                unread = int(getattr(chat, "new_messages", 0) or 0)
                last_msg = getattr(chat, "last_message", None)
                ts_raw = getattr(last_msg, "time", None) if last_msg else getattr(chat, "last_event_time", None)
                ts = float(ts_raw) / 1000.0 if isinstance(ts_raw, (int, float)) and ts_raw > 1e12 else time.time()
                self.store.upsert_chat("max", cid, title, is_group=is_group, unread_count=unread, last_ts=ts)
                if last_msg and getattr(last_msg, "text", None):
                    sid = str(getattr(last_msg, "sender", "") or "")
                    self.store.add_message(
                        "max",
                        cid,
                        str(getattr(last_msg, "id", "") or f"max-{int(ts * 1000)}"),
                        users_by_id.get(sid, title),
                        sid,
                        bool(my_id and sid == my_id),
                        str(last_msg.text),
                        ts,
                    )
        except Exception:
            pass

    async def stop_client(self) -> None:
        if self._client:
            try:
                await self._client.close()
            except Exception:
                pass
