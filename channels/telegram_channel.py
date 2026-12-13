"""Telegram channels:
1. TelegramBotAdapter — stdlib HTTPS Long Polling bot for private remote chat with Jarvis
   (strict allowed_user_ids whitelist, voice message STT/TTS, inline approval buttons).
2. TelegramUserAdapter — optional Telethon personal-account client (in channels-venv)
   that indexes personal dialogs/messages into MessageStore for MCP and delivers
   explicitly approved outbound messages.
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

from channels.base import (
    ChannelAdapter,
    ChannelMessage,
    split_text,
    synthesize_voice_ogg,
    transcribe_audio,
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"Redirect blocked ({code})", headers, fp)


def _is_loopback(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def _build_opener(url: str) -> urllib.request.OpenerDirector:
    handlers: list[Any] = [_NoRedirect()]
    if _is_loopback(url):
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


class TelegramBotAdapter(ChannelAdapter):
    platform = "telegram"

    def __init__(
        self,
        token: str,
        allowed_user_ids: list[Any],
        on_message: Callable[[ChannelMessage], str],
        on_callback: Optional[Callable[[str, str], str]] = None,
        api_base: str = "https://api.telegram.org",
        voice_reply: bool = False,
    ) -> None:
        self.token = str(token or "").strip()
        self.allowed_user_ids = {str(u).strip() for u in (allowed_user_ids or []) if str(u).strip()}
        self.on_message = on_message
        self.on_callback = on_callback
        self.api_base = api_base.rstrip("/")
        self.voice_reply = bool(voice_reply)
        self.offset = 0
        self._stop_event = threading.Event()
        self._opener = _build_opener(self.api_base)

    def _endpoint(self, method: str) -> str:
        return f"{self.api_base}/bot{self.token}/{method}"

    def api_call(self, method: str, payload: dict[str, Any], timeout: int = 35) -> dict[str, Any]:
        url = self._endpoint(method)
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=raw,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self._opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        if not isinstance(data, dict) or not data.get("ok"):
            raise RuntimeError(f"Telegram API {method} failed: {data}")
        return data

    def _download_file(self, file_id: str) -> Optional[str]:
        info = self.api_call("getFile", {"file_id": file_id}, timeout=15)
        file_path = (info.get("result") or {}).get("file_path")
        if not file_path:
            return None
        url = f"{self.api_base}/file/bot{self.token}/{file_path}"
        req = urllib.request.Request(url, method="GET")
        fd, tmp = tempfile.mkstemp(prefix="dms-tg-voice-", suffix=".ogg")
        os.close(fd)
        try:
            with self._opener.open(req, timeout=30) as resp, open(tmp, "wb") as out_fh:
                out_fh.write(resp.read())
            os.chmod(tmp, 0o600)
            return tmp
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return None

    def send_text(self, chat_id: str, text: str, reply_markup: Optional[dict[str, Any]] = None) -> bool:
        chunks = split_text(text, limit=4000)
        if not chunks:
            return False
        target: Any = int(chat_id) if str(chat_id).lstrip("-").isdigit() else str(chat_id)
        for idx, chunk in enumerate(chunks):
            payload: dict[str, Any] = {"chat_id": target, "text": chunk}
            if reply_markup and idx == len(chunks) - 1:
                payload["reply_markup"] = reply_markup
            self.api_call("sendMessage", payload, timeout=20)
        return True

    def send_voice_ogg(self, chat_id: str, ogg_path: str) -> bool:
        """Upload an OGG Opus voice note via multipart/form-data."""
        if not ogg_path or not os.path.isfile(ogg_path):
            return False
        boundary = f"----JarvisTgBoundary{int(time.time() * 1000)}"
        with open(ogg_path, "rb") as fh:
            audio_bytes = fh.read()
        parts = [
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="chat_id"\r\n\r\n'
            f"{chat_id}\r\n".encode("utf-8"),
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="voice"; filename="reply.ogg"\r\n'
            f"Content-Type: audio/ogg\r\n\r\n".encode("utf-8")
            + audio_bytes
            + b"\r\n",
            f"--{boundary}--\r\n".encode("utf-8"),
        ]
        body = b"".join(parts)
        req = urllib.request.Request(
            self._endpoint("sendVoice"),
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with self._opener.open(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        return bool(data.get("ok"))

    def send_approval_prompt(self, chat_id: str, req: dict[str, Any]) -> bool:
        who = req.get("chat_title") or req.get("chat_id")
        body = (
            f"Подтвердить отправку сообщения?\n"
            f"Мессенджер: {req.get('platform')}\n"
            f"Кому: {who}\n"
            f"Текст:\n{req.get('text', '')}"
        )
        markup = {
            "inline_keyboard": [
                [
                    {"text": "✅ Отправить", "callback_data": f"send:approve:{req['id']}"},
                    {"text": "❌ Отмена", "callback_data": f"send:cancel:{req['id']}"},
                ]
            ]
        }
        return self.send_text(chat_id, body, reply_markup=markup)

    def _is_allowed(self, user_id: Any) -> bool:
        if not self.allowed_user_ids:
            return False
        return str(user_id).strip() in self.allowed_user_ids

    def _handle_update(self, upd: dict[str, Any]) -> bool:
        cb = upd.get("callback_query")
        if isinstance(cb, dict):
            sender = cb.get("from") or {}
            uid = str(sender.get("id", ""))
            if not self._is_allowed(uid):
                return False
            data = str(cb.get("data") or "")
            answer_text = ""
            if self.on_callback:
                try:
                    answer_text = str(self.on_callback(uid, data) or "")
                except Exception as exc:
                    answer_text = f"Ошибка: {exc}"
            self.api_call(
                "answerCallbackQuery",
                {"callback_query_id": str(cb.get("id") or ""), "text": answer_text[:180]},
                timeout=15,
            )
            return True

        msg = upd.get("message")
        if not isinstance(msg, dict):
            return False
        sender = msg.get("from") or {}
        uid = str(sender.get("id", ""))
        if not self._is_allowed(uid):
            return False

        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id", uid))
        chat_title = str(chat.get("title") or sender.get("first_name") or uid)
        sender_name = " ".join(
            p for p in (sender.get("first_name"), sender.get("last_name")) if p
        ) or str(sender.get("username") or uid)

        text = str(msg.get("text") or msg.get("caption") or "").strip()
        is_voice = False
        voice_path = ""

        voice = msg.get("voice") or msg.get("audio")
        if isinstance(voice, dict) and voice.get("file_id"):
            is_voice = True
            downloaded = self._download_file(str(voice["file_id"]))
            if downloaded:
                voice_path = downloaded
                try:
                    transcript = transcribe_audio(downloaded)
                    if transcript:
                        text = transcript
                finally:
                    try:
                        os.unlink(downloaded)
                    except OSError:
                        pass

        if not text:
            return False

        ch_msg = ChannelMessage(
            platform="telegram",
            chat_id=chat_id,
            chat_title=chat_title,
            sender_id=uid,
            sender_name=sender_name,
            text=text,
            is_voice=is_voice,
            voice_path=voice_path,
            message_id=str(msg.get("message_id") or ""),
            timestamp=float(msg.get("date") or time.time()),
            is_group=str(chat.get("type") or "") in ("group", "supergroup"),
        )
        reply = self.on_message(ch_msg)
        if reply:
            self.send_text(chat_id, reply)
            if self.voice_reply or is_voice:
                ogg = synthesize_voice_ogg(reply)
                if ogg:
                    try:
                        self.send_voice_ogg(chat_id, ogg)
                    finally:
                        try:
                            os.unlink(ogg)
                        except OSError:
                            pass
        return True

    def poll_once(self, timeout: int = 25) -> int:
        payload: dict[str, Any] = {
            "timeout": int(timeout),
            "allowed_updates": ["message", "callback_query"],
        }
        if self.offset:
            payload["offset"] = self.offset
        data = self.api_call("getUpdates", payload, timeout=int(timeout) + 10)
        updates = data.get("result") or []
        processed = 0
        for upd in updates:
            uid = int(upd.get("update_id") or 0)
            if uid >= self.offset:
                self.offset = uid + 1
            if self._handle_update(upd):
                processed += 1
        return processed

    def run_forever(self, on_status: Optional[Callable[[str, str], None]] = None) -> None:
        backoff = 2
        while not self._stop_event.is_set():
            try:
                if on_status:
                    on_status("connected", "")
                self.poll_once(timeout=25)
                backoff = 2
            except Exception as exc:
                if on_status:
                    on_status("error", str(exc)[:200])
                self._stop_event.wait(backoff)
                backoff = min(backoff * 2, 30)

    def stop(self) -> None:
        self._stop_event.set()


class TelegramUserAdapter:
    """Telethon personal-account client for reading personal Telegram chats & sending approved replies."""

    platform = "telegram"

    def __init__(self, api_id: int, api_hash: str, session_path: str, store: Any) -> None:
        self.api_id = int(api_id)
        self.api_hash = str(api_hash)
        self.session_path = session_path
        self.store = store
        self._client: Any = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    async def start(self) -> None:
        from telethon import TelegramClient, events  # type: ignore

        os.makedirs(os.path.dirname(self.session_path), mode=0o700, exist_ok=True)
        self._loop = asyncio.get_running_loop()
        self._client = TelegramClient(self.session_path, self.api_id, self.api_hash)
        await self._client.connect()
        if not await self._client.is_user_authorized():
            raise RuntimeError("Telethon session is not authorized yet — run telegram-login")

        await self.sync_dialogs()

        @self._client.on(events.NewMessage())
        async def _on_new(event: Any) -> None:
            try:
                chat = await event.get_chat()
                chat_id = str(event.chat_id)
                title = (
                    getattr(chat, "title", None)
                    or " ".join(
                        p for p in (getattr(chat, "first_name", ""), getattr(chat, "last_name", "")) if p
                    )
                    or getattr(chat, "username", None)
                    or chat_id
                )
                sender = await event.get_sender()
                sender_name = (
                    " ".join(
                        p for p in (getattr(sender, "first_name", ""), getattr(sender, "last_name", "")) if p
                    )
                    or getattr(sender, "username", None)
                    or str(event.sender_id or "")
                )
                ts = event.message.date.timestamp() if getattr(event.message, "date", None) else time.time()
                self.store.upsert_chat(
                    "telegram",
                    chat_id,
                    title,
                    is_group=bool(event.is_group or event.is_channel),
                    unread_count=0 if event.out else 1,
                    last_ts=ts,
                )
                self.store.add_message(
                    "telegram",
                    chat_id,
                    str(event.id),
                    sender_name,
                    str(event.sender_id or ""),
                    bool(event.out),
                    str(event.raw_text or ""),
                    ts,
                )
            except Exception:
                pass

    async def sync_dialogs(self, limit: int = 40) -> None:
        if not self._client:
            return
        async for dialog in self._client.iter_dialogs(limit=limit):
            chat_id = str(dialog.id)
            title = str(dialog.name or chat_id)
            ts = dialog.date.timestamp() if getattr(dialog, "date", None) else time.time()
            self.store.upsert_chat(
                "telegram",
                chat_id,
                title,
                is_group=bool(dialog.is_group or dialog.is_channel),
                unread_count=int(getattr(dialog, "unread_count", 0) or 0),
                last_ts=ts,
            )
            msg = getattr(dialog, "message", None)
            if msg and getattr(msg, "message", None):
                self.store.add_message(
                    "telegram",
                    chat_id,
                    str(msg.id),
                    title,
                    str(getattr(msg, "sender_id", "") or ""),
                    bool(getattr(msg, "out", False)),
                    str(msg.message),
                    ts,
                )

    async def send_outbound(self, chat_id: str, text: str) -> None:
        if not self._client:
            raise RuntimeError("Telethon client is not connected")
        target: Any = int(chat_id) if str(chat_id).lstrip("-").isdigit() else str(chat_id)
        for chunk in split_text(text, limit=4000):
            await self._client.send_message(target, chunk)

    async def stop(self) -> None:
        if self._client:
            await self._client.disconnect()
