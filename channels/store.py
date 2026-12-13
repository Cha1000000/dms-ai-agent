"""Local SQLite index for messenger chats, messages, and pending outbound approvals.

Stored at $XDG_STATE_HOME/dms-agent/channels/messages.db with private permissions.
"""
from __future__ import annotations

import os
import sqlite3
import time
import uuid
from typing import Any, Optional

from channels.config import channels_dir


def db_path() -> str:
    return os.path.join(channels_dir(), "messages.db")


class MessageStore:
    def __init__(self, path: Optional[str] = None) -> None:
        self.path = path or db_path()
        directory = os.path.dirname(self.path)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
        self._conn = sqlite3.connect(self.path, timeout=5.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chats (
                platform TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                is_group INTEGER NOT NULL DEFAULT 0,
                unread_count INTEGER NOT NULL DEFAULT 0,
                last_ts REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (platform, chat_id)
            );

            CREATE TABLE IF NOT EXISTS messages (
                platform TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                message_id TEXT NOT NULL,
                sender_name TEXT NOT NULL DEFAULT '',
                sender_id TEXT NOT NULL DEFAULT '',
                is_outgoing INTEGER NOT NULL DEFAULT 0,
                text TEXT NOT NULL DEFAULT '',
                ts REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (platform, chat_id, message_id)
            );

            CREATE INDEX IF NOT EXISTS idx_messages_chat_ts
                ON messages (platform, chat_id, ts DESC);

            CREATE TABLE IF NOT EXISTS pending_sends (
                id TEXT PRIMARY KEY,
                platform TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                chat_title TEXT NOT NULL DEFAULT '',
                text TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                error TEXT NOT NULL DEFAULT '',
                created_ts REAL NOT NULL,
                updated_ts REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_pending_status
                ON pending_sends (status, created_ts ASC);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    def upsert_chat(
        self,
        platform: str,
        chat_id: str,
        title: str,
        is_group: bool = False,
        unread_count: int = 0,
        last_ts: Optional[float] = None,
    ) -> None:
        ts = float(last_ts if last_ts is not None else time.time())
        self._conn.execute(
            """
            INSERT INTO chats (platform, chat_id, title, is_group, unread_count, last_ts)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(platform, chat_id) DO UPDATE SET
                title = CASE WHEN excluded.title != '' THEN excluded.title ELSE chats.title END,
                is_group = excluded.is_group,
                unread_count = excluded.unread_count,
                last_ts = MAX(chats.last_ts, excluded.last_ts)
            """,
            (str(platform), str(chat_id), str(title or ""), int(bool(is_group)), int(unread_count), ts),
        )
        self._conn.commit()

    def get_chat(self, platform: str, chat_id: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM chats WHERE platform = ? AND chat_id = ?",
            (str(platform), str(chat_id)),
        ).fetchone()
        return dict(row) if row else None

    def count_chats_by_platform(self) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT platform, COUNT(*) AS cnt FROM chats GROUP BY platform"
        ).fetchall()
        return {str(r["platform"]): int(r["cnt"]) for r in rows}

    def add_message(
        self,
        platform: str,
        chat_id: str,
        message_id: str,
        sender_name: str,
        sender_id: str,
        is_outgoing: bool,
        text: str,
        ts: Optional[float] = None,
    ) -> None:
        msg_ts = float(ts if ts is not None else time.time())
        self._conn.execute(
            """
            INSERT INTO messages (platform, chat_id, message_id, sender_name, sender_id, is_outgoing, text, ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(platform, chat_id, message_id) DO UPDATE SET
                sender_name = excluded.sender_name,
                text = excluded.text,
                ts = excluded.ts
            """,
            (
                str(platform),
                str(chat_id),
                str(message_id),
                str(sender_name or ""),
                str(sender_id or ""),
                int(bool(is_outgoing)),
                str(text or ""),
                msg_ts,
            ),
        )
        self._conn.commit()

    def list_unread_chats(self, platform: Optional[str] = None, limit: int = 30) -> list[dict[str, Any]]:
        if platform:
            rows = self._conn.execute(
                """
                SELECT * FROM chats
                WHERE unread_count > 0 AND platform = ?
                ORDER BY last_ts DESC
                LIMIT ?
                """,
                (str(platform), int(limit)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM chats
                WHERE unread_count > 0
                ORDER BY last_ts DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def search_contacts(
        self, query: str, platform: Optional[str] = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        # Filter in Python with casefold() so Cyrillic case-insensitive search works
        # identically regardless of SQLite ICU availability.
        needle = str(query or "").strip().casefold()
        if not needle:
            return []
        if platform:
            rows = self._conn.execute(
                "SELECT * FROM chats WHERE platform = ? ORDER BY last_ts DESC LIMIT 2000",
                (str(platform),),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM chats ORDER BY last_ts DESC LIMIT 2000"
            ).fetchall()
        matches: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            haystack = f"{item.get('title', '')} {item.get('chat_id', '')}".casefold()
            if needle in haystack:
                matches.append(item)
                if len(matches) >= int(limit):
                    break
        return matches

    def read_chat_history(
        self, platform: str, chat_id: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT * FROM messages
            WHERE platform = ? AND chat_id = ?
            ORDER BY ts DESC
            LIMIT ?
            """,
            (str(platform), str(chat_id), int(limit)),
        ).fetchall()
        out = [dict(r) for r in reversed(rows)]
        return out

    def create_pending_send(
        self, platform: str, chat_id: str, chat_title: str, text: str
    ) -> dict[str, Any]:
        req_id = uuid.uuid4().hex[:10]
        now = time.time()
        title = str(chat_title or "").strip()
        if not title:
            chat = self.get_chat(platform, chat_id)
            if chat:
                title = str(chat.get("title") or "")
        self._conn.execute(
            """
            INSERT INTO pending_sends (id, platform, chat_id, chat_title, text, status, error, created_ts, updated_ts)
            VALUES (?, ?, ?, ?, ?, 'pending', '', ?, ?)
            """,
            (req_id, str(platform), str(chat_id), title, str(text), now, now),
        )
        self._conn.commit()
        return {
            "id": req_id,
            "platform": str(platform),
            "chat_id": str(chat_id),
            "chat_title": title,
            "text": str(text),
            "status": "pending",
            "error": "",
            "created_ts": now,
            "updated_ts": now,
        }

    def get_pending_send(self, req_id: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM pending_sends WHERE id = ?",
            (str(req_id),),
        ).fetchone()
        return dict(row) if row else None

    def list_pending_sends(
        self, status: Optional[str] = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        if status:
            rows = self._conn.execute(
                """
                SELECT * FROM pending_sends
                WHERE status = ?
                ORDER BY created_ts ASC
                LIMIT ?
                """,
                (str(status), int(limit)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM pending_sends
                ORDER BY created_ts DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_pending_status(self, req_id: str, status: str, error: str = "") -> bool:
        allowed = {"pending", "approved", "sent", "cancelled", "failed"}
        if status not in allowed:
            raise ValueError(f"Invalid pending_send status: {status}")
        cur = self._conn.execute(
            """
            UPDATE pending_sends
            SET status = ?, error = ?, updated_ts = ?
            WHERE id = ?
            """,
            (status, str(error or ""), time.time(), str(req_id)),
        )
        self._conn.commit()
        return cur.rowcount > 0
