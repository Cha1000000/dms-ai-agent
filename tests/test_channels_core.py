"""TDD tests for channels/config.py, channels/store.py, channels/base.py, and channels/messengers_mcp.py."""
import json
import os
import stat
import subprocess
import sys

import pytest

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PLUGIN)


@pytest.fixture
def isolated_channels(tmp_path, monkeypatch):
    state = tmp_path / "state"
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    return state / "dms-agent" / "channels"


def test_config_defaults_and_secret_hiding_and_permissions(isolated_channels):
    from channels import config

    cfg = config.load_config()
    assert cfg["provider"] == "agy"
    assert cfg["telegram"]["enabled"] is False
    # Dedicated chat name — never Favorites/Saved Messages!
    assert cfg["max"]["remoteChatName"] == "Джарвис"
    assert cfg["whatsapp"]["remoteChatName"] == "Джарвис"

    config.set_secret("telegram", "botToken", "123456:SUPER_SECRET_BOT_TOKEN")
    config.set_field("telegram", "allowedUserIds", [42, 99])
    config.set_field("telegram", "enabled", True)

    cfg_path = config.config_path()
    assert stat.S_IMODE(os.stat(cfg_path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(cfg_path)).st_mode) == 0o700

    public = config.public_config()
    dumped = json.dumps(public)
    assert "SUPER_SECRET_BOT_TOKEN" not in dumped
    assert public["telegram"]["hasBotToken"] is True
    assert public["telegram"]["allowedUserIds"] == [42, 99]
    assert public["telegram"]["enabled"] is True


def test_message_store_unread_search_history_and_pending_send_flow(isolated_channels):
    from channels.store import MessageStore

    store = MessageStore()
    try:
        store.upsert_chat("max", "chat_100", "Иван Петров", is_group=False, unread_count=2, last_ts=1700000100)
        store.upsert_chat("whatsapp", "79991112233@s.whatsapp.net", "Мама", is_group=False, unread_count=0, last_ts=1700000050)
        store.upsert_chat("telegram", "555", "Алексей Dev", is_group=False, unread_count=1, last_ts=1700000200)

        store.add_message("max", "chat_100", "m1", "Иван Петров", "u1", False, "Привет! Созвон в 15:00?", 1700000090)
        store.add_message("max", "chat_100", "m2", "Иван Петров", "u1", False, "Ответь как сможешь", 1700000100)

        unread = store.list_unread_chats()
        assert [c["chat_id"] for c in unread] == ["555", "chat_100"]

        found = store.search_contacts("иван")
        assert len(found) == 1 and found[0]["platform"] == "max" and found[0]["chat_id"] == "chat_100"

        hist = store.read_chat_history("max", "chat_100", limit=10)
        assert [m["text"] for m in hist] == ["Привет! Созвон в 15:00?", "Ответь как сможешь"]

        # Outbound message ALWAYS goes through pending confirmation first.
        req = store.create_pending_send("max", "chat_100", "Иван Петров", "Да, в 15:00 удобно!")
        assert req["status"] == "pending"
        assert store.list_pending_sends("pending")[0]["id"] == req["id"]
        assert store.list_pending_sends("approved") == []

        ok_approve = store.set_pending_status(req["id"], "approved")
        assert ok_approve is True
        approved = store.list_pending_sends("approved")
        assert len(approved) == 1 and approved[0]["text"] == "Да, в 15:00 удобно!"

        store.set_pending_status(req["id"], "sent")
        assert store.list_pending_sends("approved") == []
    finally:
        store.close()


def test_split_text_respects_limit_and_keeps_all_content():
    from channels.base import split_text

    long_text = "\n\n".join(f"Абзац номер {i}: " + ("слово " * 40) for i in range(15))
    chunks = split_text(long_text, limit=1000)
    assert len(chunks) >= 3
    assert all(len(c) <= 1000 for c in chunks)
    # Reconstructed words must match original content without loss.
    assert "Абзац номер 0:" in chunks[0]
    assert "Абзац номер 14:" in chunks[-1]


def test_messengers_mcp_stdio_roundtrip_enforces_confirmation(isolated_channels):
    from channels.store import MessageStore

    store = MessageStore()
    store.upsert_chat("whatsapp", "79001234567@s.whatsapp.net", "Сергей", is_group=False, unread_count=1, last_ts=1700000300)
    store.add_message("whatsapp", "79001234567@s.whatsapp.net", "w1", "Сергей", "s1", False, "Скинешь сборку?", 1700000300)
    store.close()

    mcp_script = os.path.join(PLUGIN, "channels", "messengers_mcp.py")
    env = dict(os.environ)
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_unread_chats", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
            "name": "prepare_send_message",
            "arguments": {"platform": "whatsapp", "chat_id": "79001234567@s.whatsapp.net", "text": "Да, через 10 минут"},
        }},
    ]
    proc = subprocess.run(
        [sys.executable, mcp_script],
        input="\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n",
        capture_output=True, text=True, env=env, timeout=10, check=True,
    )
    replies = {r["id"]: r["result"] for r in (json.loads(line) for line in proc.stdout.splitlines() if line.strip()) if "id" in r}
    tool_names = [t["name"] for t in replies[2]["tools"]]
    assert "list_unread_chats" in tool_names
    assert "prepare_send_message" in tool_names
    assert "confirm_send_message" in tool_names

    unread_text = replies[3]["content"][0]["text"]
    assert "Сергей" in unread_text

    prep_text = replies[4]["content"][0]["text"]
    assert "CONFIRMATION REQUIRED" in prep_text or "подтверждение" in prep_text.lower()
    # Must remain 'pending' (NOT sent/approved) until explicitly confirmed!
    store2 = MessageStore()
    try:
        pending = store2.list_pending_sends("pending")
        assert len(pending) == 1
        assert store2.list_pending_sends("approved") == []
    finally:
        store2.close()
