"""WhatsApp channel adapter (via Neonize / Go whatsmeow wheel in channels-venv).

Design rules:
- NEVER auto-reply in self-chat ("Вы" / Saved Messages) or DMs with other contacts.
- Remote Jarvis replies happen ONLY when remote_enabled=True AND the chat is a
  group whose title matches remote_chat_name (default: "Джарвис"), with echo
  suppression so Jarvis never replies to its own messages.
- All incoming messages & chats are indexed into MessageStore for MCP.
- Outbound messages are sent ONLY via send_outbound() after explicit user approval.
"""
from __future__ import annotations

import collections
import os
import threading
import time
from typing import Any, Callable, Optional

from channels.base import ChannelMessage, remove_qr_png, save_qr_png, split_text
from channels.config import channels_dir


def _normalize_title(title: str) -> str:
    return " ".join(str(title or "").strip().split()).casefold()


def handle_whatsapp_qr_bytes(qr_bytes: bytes) -> str:
    """Save Neonize QR payload bytes into a private PNG in XDG_RUNTIME_DIR."""
    payload = qr_bytes.decode("utf-8", errors="replace") if isinstance(qr_bytes, (bytes, bytearray)) else str(qr_bytes)
    return save_qr_png(payload, "whatsapp")


class WhatsAppChannelAdapter:
    platform = "whatsapp"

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
        self._lock = threading.Lock()
        self._client: Any = None
        self._group_names: dict[str, str] = {}

    def _is_dedicated_remote_chat(self, chat_title: str, is_group: bool) -> bool:
        if not self.remote_enabled:
            return False
        if not is_group:
            # Never auto-reply in personal DMs or self-chat ("Вы" / "Избранное").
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
        if self._client is None:
            raise RuntimeError("WhatsApp client is not connected")
        from neonize.utils import build_jid  # type: ignore

        raw = str(chat_id).strip()
        if "@" in raw:
            user, server = raw.split("@", 1)
            jid = build_jid(user, server=server)
        else:
            jid = build_jid(raw)
        for chunk in chunks:
            self._client.send_message(jid, chunk)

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

        self.store.upsert_chat(
            "whatsapp",
            cid,
            title,
            is_group=bool(is_group),
            unread_count=0 if is_outgoing else 1,
            last_ts=ts,
        )
        if body:
            self.store.add_message(
                "whatsapp",
                cid,
                str(message_id or f"wa-{int(ts * 1000)}"),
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
            platform="whatsapp",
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

    def _extract_text(self, message_proto: Any) -> str:
        if message_proto is None:
            return ""
        conv = getattr(message_proto, "conversation", "") or ""
        if conv:
            return str(conv)
        ext = getattr(message_proto, "extendedTextMessage", None)
        if ext and getattr(ext, "text", ""):
            return str(ext.text)
        for field_name in ("imageMessage", "videoMessage", "documentMessage"):
            media = getattr(message_proto, field_name, None)
            if media and getattr(media, "caption", ""):
                return str(media.caption)
        return ""

    def run_blocking(self, on_status: Optional[Callable[[str, str], None]] = None) -> None:
        from neonize.client import NewClient  # type: ignore
        from neonize.events import ConnectedEv, DisconnectedEv, LoggedOutEv, MessageEv  # type: ignore

        wa_dir = os.path.join(channels_dir(), "whatsapp")
        os.makedirs(wa_dir, mode=0o700, exist_ok=True)
        session_db = os.path.join(wa_dir, "session.sqlite3")
        client = NewClient(session_db)
        self._client = client

        @client.event.qr
        def _on_qr(_client: Any, qr_bytes: bytes) -> None:
            handle_whatsapp_qr_bytes(qr_bytes)
            if on_status:
                on_status("awaiting_qr", "Отсканируйте QR в WhatsApp → Связанные устройства")

        @client.event(ConnectedEv)
        def _on_connected(_client: Any, _ev: Any) -> None:
            remove_qr_png("whatsapp")
            if on_status:
                on_status("connected", "")
            try:
                groups = _client.get_joined_groups() or []
                for g in groups:
                    jid = getattr(g, "JID", None)
                    name = getattr(getattr(g, "GroupName", None), "Name", "") or ""
                    if jid and name:
                        jid_str = f"{jid.User}@{jid.Server}"
                        self._group_names[jid_str] = name
                        self.store.upsert_chat("whatsapp", jid_str, name, is_group=True, unread_count=0)
            except Exception:
                pass

        @client.event(DisconnectedEv)
        def _on_disconnected(_client: Any, _ev: Any) -> None:
            if on_status:
                on_status("disconnected", "")

        @client.event(LoggedOutEv)
        def _on_logged_out(_client: Any, _ev: Any) -> None:
            if on_status:
                on_status("logged_out", "Требуется повторная привязка по QR")

        @client.event(MessageEv)
        def _on_message(_client: Any, ev: Any) -> None:
            try:
                info = ev.Info
                src = info.MessageSource
                chat_jid = src.Chat
                sender_jid = src.Sender
                chat_id = f"{chat_jid.User}@{chat_jid.Server}"
                sender_id = f"{sender_jid.User}@{sender_jid.Server}"
                is_group = bool(src.IsGroup)
                is_out = bool(src.IsFromMe)
                push_name = str(getattr(info, "Pushname", "") or sender_jid.User)
                if is_group:
                    title = self._group_names.get(chat_id, "")
                    if not title:
                        try:
                            ginfo = _client.get_group_info(chat_jid)
                            title = str(getattr(getattr(ginfo, "GroupName", None), "Name", "") or chat_id)
                            self._group_names[chat_id] = title
                        except Exception:
                            title = chat_id
                else:
                    title = push_name or chat_jid.User

                text = self._extract_text(ev.Message)
                mid = str(getattr(info, "ID", "") or "")
                ts_val = getattr(info, "Timestamp", 0)
                ts = float(ts_val) / 1000.0 if ts_val and ts_val > 1e12 else (float(ts_val) if ts_val else time.time())

                self.handle_incoming_event(
                    chat_id=chat_id,
                    chat_title=title,
                    message_id=mid,
                    sender_id=sender_id,
                    sender_name=push_name,
                    text=text,
                    is_outgoing=is_out,
                    is_group=is_group,
                    timestamp=ts,
                )
            except Exception:
                pass

        if on_status:
            on_status("connecting", "")
        client.connect()

    def stop(self) -> None:
        if self._client is not None:
            try:
                self._client.disconnect()
            except Exception:
                pass
