"""TDD tests for channels/telegram_channel.py (Bot API Long Polling, whitelist, voice, approvals)."""
import http.server
import json
import os
import socketserver
import threading

import pytest

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import sys
sys.path.insert(0, PLUGIN)


class MockTelegramAPI(http.server.BaseHTTPRequestHandler):
    updates = []
    sent_messages = []
    answered_callbacks = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        if self.path.endswith("/getUpdates"):
            out = {"ok": True, "result": list(self.updates)}
            self.updates.clear()
        elif self.path.endswith("/sendMessage"):
            self.sent_messages.append(body)
            out = {"ok": True, "result": {"message_id": len(self.sent_messages)}}
        elif self.path.endswith("/answerCallbackQuery"):
            self.answered_callbacks.append(body)
            out = {"ok": True, "result": True}
        elif self.path.endswith("/getMe"):
            out = {"ok": True, "result": {"id": 999, "username": "jarvis_test_bot"}}
        else:
            out = {"ok": True, "result": {}}
        raw = json.dumps(out).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture
def mock_tg_server():
    MockTelegramAPI.updates = []
    MockTelegramAPI.sent_messages = []
    MockTelegramAPI.answered_callbacks = []
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), MockTelegramAPI)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


def test_telegram_bot_filters_unauthorized_users_and_replies_to_allowed(mock_tg_server):
    from channels.telegram_channel import TelegramBotAdapter

    received = []

    def handler(msg):
        received.append(msg)
        return f"Ответ Джарвиса на: {msg.text}"

    MockTelegramAPI.updates = [
        {
            "update_id": 100,
            "message": {
                "message_id": 1,
                "from": {"id": 777777, "first_name": "Stranger"},
                "chat": {"id": 777777, "type": "private"},
                "text": "Выполни rm -rf",
            },
        },
        {
            "update_id": 101,
            "message": {
                "message_id": 2,
                "from": {"id": 12345, "first_name": "Volodya"},
                "chat": {"id": 12345, "type": "private"},
                "text": "Сколько сейчас времени?",
            },
        },
    ]

    bot = TelegramBotAdapter(
        token="test-token",
        allowed_user_ids=[12345],
        on_message=handler,
        api_base=mock_tg_server,
    )
    processed = bot.poll_once(timeout=1)

    assert processed == 1
    assert len(received) == 1
    assert received[0].sender_id == "12345"
    assert received[0].text == "Сколько сейчас времени?"
    assert len(MockTelegramAPI.sent_messages) == 1
    assert MockTelegramAPI.sent_messages[0]["chat_id"] == 12345
    assert "Ответ Джарвиса на: Сколько сейчас времени?" in MockTelegramAPI.sent_messages[0]["text"]


def test_telegram_bot_handles_approval_callback_only_from_allowed_user(mock_tg_server):
    from channels.telegram_channel import TelegramBotAdapter

    decisions = []
    MockTelegramAPI.updates = [
        {
            "update_id": 200,
            "callback_query": {
                "id": "cb_stranger",
                "from": {"id": 99999},
                "data": "send:approve:req42",
            },
        },
        {
            "update_id": 201,
            "callback_query": {
                "id": "cb_owner",
                "from": {"id": 12345},
                "data": "send:approve:req42",
            },
        },
    ]

    bot = TelegramBotAdapter(
        token="test-token",
        allowed_user_ids=[12345],
        on_message=lambda m: "",
        on_callback=lambda uid, data: decisions.append((uid, data)) or "Отправлено",
        api_base=mock_tg_server,
    )
    bot.poll_once(timeout=1)

    assert decisions == [("12345", "send:approve:req42")]
    assert len(MockTelegramAPI.answered_callbacks) == 1
    assert MockTelegramAPI.answered_callbacks[0]["callback_query_id"] == "cb_owner"
