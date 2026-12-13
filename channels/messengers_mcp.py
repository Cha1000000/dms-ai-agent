#!/usr/bin/env python3
"""Unified stdio MCP server for Telegram, MAX, and WhatsApp personal chats.

Read/search operations run directly against the local SQLite index populated by
dms-agent-channels.service. Sending a message to another person ALWAYS goes
through a two-step safety gate:
  1. prepare_send_message -> writes a 'pending' row + notifies user; never sends.
  2. confirm_send_message -> marks 'approved' ONLY after explicit user confirmation;
     daemon.py dispatches approved rows through the matching messenger adapter.
"""
from __future__ import annotations

import datetime
import json
import os
import sys
from typing import Any

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_DIR not in sys.path:
    sys.path.insert(0, PLUGIN_DIR)

from channels.base import send_desktop_notification
from channels.store import MessageStore

SERVER_INFO = {"name": "jarvis-messengers", "version": "1.0.0"}

TOOLS = [
    {
        "name": "list_unread_chats",
        "description": (
            "List unread chats across connected messengers (telegram, max, whatsapp). "
            "Read-only, safe to call without confirmation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {
                    "type": "string",
                    "enum": ["telegram", "max", "whatsapp"],
                    "description": "Optional filter by messenger platform.",
                },
                "limit": {
                    "type": "integer",
                    "default": 25,
                    "description": "Maximum number of chats to return.",
                },
            },
        },
    },
    {
        "name": "search_contacts",
        "description": (
            "Search contacts and chats by name or chat_id across Telegram, MAX, and WhatsApp."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Name or part of name/ID to search."},
                "platform": {
                    "type": "string",
                    "enum": ["telegram", "max", "whatsapp"],
                },
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["query"],
        },
    },
    {
        "name": "read_chat_history",
        "description": "Read recent messages from a specific chat in Telegram, MAX, or WhatsApp.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {
                    "type": "string",
                    "enum": ["telegram", "max", "whatsapp"],
                },
                "chat_id": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["platform", "chat_id"],
        },
    },
    {
        "name": "prepare_send_message",
        "description": (
            "Queue an outbound message to a contact or group for explicit user confirmation. "
            "Does NOT send the message immediately! Always show the returned recipient, "
            "platform, and exact message text to the user and ask for explicit approval "
            "before calling confirm_send_message."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {
                    "type": "string",
                    "enum": ["telegram", "max", "whatsapp"],
                },
                "chat_id": {"type": "string"},
                "chat_title": {
                    "type": "string",
                    "description": "Human-readable recipient name (optional if chat is indexed).",
                },
                "text": {"type": "string", "description": "Exact message text to send."},
            },
            "required": ["platform", "chat_id", "text"],
        },
    },
    {
        "name": "confirm_send_message",
        "description": (
            "Approve a previously prepared outbound message (request_id) ONLY AFTER the user "
            "explicitly confirmed the platform, recipient, and exact text."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "request_id": {"type": "string"},
            },
            "required": ["request_id"],
        },
    },
    {
        "name": "cancel_send_message",
        "description": "Cancel a pending outbound message request.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "request_id": {"type": "string"},
            },
            "required": ["request_id"],
        },
    },
    {
        "name": "list_pending_sends",
        "description": "List queued outbound messages awaiting confirmation or recently processed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["pending", "approved", "sent", "cancelled", "failed"],
                    "default": "pending",
                },
            },
        },
    },
]


def _fmt_ts(ts: float) -> str:
    if not ts:
        return ""
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime("%d.%m.%Y %H:%M")
    except Exception:
        return ""


def _call_tool(name: str, args: dict[str, Any]) -> str:
    store = MessageStore()
    try:
        if name == "list_unread_chats":
            platform = args.get("platform") or None
            limit = int(args.get("limit") or 25)
            rows = store.list_unread_chats(platform=platform, limit=limit)
            if not rows:
                return "No unread chats found in the local messenger index."
            lines = []
            for c in rows:
                kind = "group" if c.get("is_group") else "dm"
                lines.append(
                    f"[{c['platform']}] {c['title'] or c['chat_id']} "
                    f"(chat_id={c['chat_id']}, {kind}, unread={c['unread_count']}, "
                    f"last={_fmt_ts(c.get('last_ts', 0))})"
                )
            return "\n".join(lines)

        if name == "search_contacts":
            query = str(args.get("query") or "").strip()
            platform = args.get("platform") or None
            limit = int(args.get("limit") or 20)
            rows = store.search_contacts(query, platform=platform, limit=limit)
            if not rows:
                return f"No contacts or chats matching '{query}'."
            lines = []
            for c in rows:
                lines.append(
                    f"[{c['platform']}] {c['title'] or c['chat_id']} "
                    f"(chat_id={c['chat_id']}, unread={c['unread_count']})"
                )
            return "\n".join(lines)

        if name == "read_chat_history":
            platform = str(args.get("platform") or "").strip()
            chat_id = str(args.get("chat_id") or "").strip()
            limit = int(args.get("limit") or 20)
            msgs = store.read_chat_history(platform, chat_id, limit=limit)
            if not msgs:
                return f"No indexed messages for [{platform}] {chat_id}."
            lines = []
            for m in msgs:
                who = "Me" if m.get("is_outgoing") else (m.get("sender_name") or m.get("sender_id") or "Contact")
                lines.append(f"[{_fmt_ts(m.get('ts', 0))}] {who}: {m.get('text', '')}")
            return "\n".join(lines)

        if name == "prepare_send_message":
            platform = str(args.get("platform") or "").strip()
            chat_id = str(args.get("chat_id") or "").strip()
            chat_title = str(args.get("chat_title") or "").strip()
            text = str(args.get("text") or "").strip()
            if not platform or not chat_id or not text:
                return "Error: platform, chat_id, and non-empty text are required."
            req = store.create_pending_send(platform, chat_id, chat_title, text)
            who = req["chat_title"] or req["chat_id"]
            send_desktop_notification(
                f"Jarvis: подтвердить отправку ({platform})",
                f"Кому: {who}\n{text[:180]}",
            )
            return (
                f"CONFIRMATION REQUIRED (request_id={req['id']})\n"
                f"Platform: {req['platform']}\n"
                f"Recipient: {who} (chat_id={req['chat_id']})\n"
                f"Text: {req['text']}\n\n"
                "Message has NOT been sent. Ask the user to explicitly confirm, then call "
                f"confirm_send_message(request_id='{req['id']}'), or let them click Send in Jarvis Settings."
            )

        if name == "confirm_send_message":
            req_id = str(args.get("request_id") or "").strip()
            req = store.get_pending_send(req_id)
            if not req:
                return f"Error: request_id '{req_id}' not found."
            if req["status"] != "pending":
                return f"Request '{req_id}' is already in status '{req['status']}'."
            store.set_pending_status(req_id, "approved")
            who = req["chat_title"] or req["chat_id"]
            return (
                f"Approved request '{req_id}' for [{req['platform']}] {who}. "
                "The background channels daemon will deliver it shortly."
            )

        if name == "cancel_send_message":
            req_id = str(args.get("request_id") or "").strip()
            req = store.get_pending_send(req_id)
            if not req:
                return f"Error: request_id '{req_id}' not found."
            store.set_pending_status(req_id, "cancelled")
            return f"Cancelled outbound message request '{req_id}'."

        if name == "list_pending_sends":
            status = str(args.get("status") or "pending")
            rows = store.list_pending_sends(status=status)
            if not rows:
                return f"No outbound requests with status '{status}'."
            lines = []
            for r in rows:
                who = r["chat_title"] or r["chat_id"]
                lines.append(
                    f"id={r['id']} [{r['platform']}] -> {who}: {r['text']} (status={r['status']})"
                )
            return "\n".join(lines)

        return f"Unknown tool: {name}"
    finally:
        store.close()


def _respond(req_id: Any, result: Any = None, error: dict[str, Any] | None = None) -> None:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> int:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        method = req.get("method", "")
        req_id = req.get("id")
        params = req.get("params") or {}

        if method == "initialize":
            _respond(
                req_id,
                {
                    "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                },
            )
        elif method in ("notifications/initialized", "initialized"):
            continue
        elif method == "ping":
            _respond(req_id, {})
        elif method == "tools/list":
            _respond(req_id, {"tools": TOOLS})
        elif method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") or {}
            try:
                text = _call_tool(tool_name, tool_args)
                _respond(req_id, {"content": [{"type": "text", "text": text}]})
            except Exception as exc:
                _respond(
                    req_id,
                    {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True},
                )
        elif req_id is not None:
            _respond(req_id, error={"code": -32601, "message": f"Method not found: {method}"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
