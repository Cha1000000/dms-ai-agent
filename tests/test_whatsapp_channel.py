"""TDD tests for channels/whatsapp_channel.py (dedicated group filter, indexing, QR, daemon dispatch)."""
import os
import stat
import sys

import pytest

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PLUGIN)


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    state = tmp_path / "state"
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    return tmp_path


def test_whatsapp_adapter_ignores_self_chat_and_replies_only_in_dedicated_group(isolated_env):
    from channels.whatsapp_channel import WhatsAppChannelAdapter
    from channels.store import MessageStore

    store = MessageStore()
    sent = []
    handled = []

    def on_msg(msg):
        handled.append(msg)
        return f"WA reply: {msg.text}"

    adapter = WhatsAppChannelAdapter(
        store=store,
        on_message=on_msg,
        remote_enabled=True,
        remote_chat_name="Джарвис",
        send_fn=lambda cid, txt: sent.append((cid, txt)),
    )
    try:
        # 1) Personal self-chat / "Вы" / "Избранное" must NEVER trigger auto-reply.
        adapter.handle_incoming_event(
            chat_id="79990001122@s.whatsapp.net",
            chat_title="Вы",
            message_id="w_self",
            sender_id="79990001122@s.whatsapp.net",
            sender_name="Алексей",
            text="Купить молоко",
            is_outgoing=True,
            is_group=False,
        )
        # 2) Contact DM indexed for MCP only.
        adapter.handle_incoming_event(
            chat_id="79995556677@s.whatsapp.net",
            chat_title="Мама",
            message_id="w_mom",
            sender_id="79995556677@s.whatsapp.net",
            sender_name="Мама",
            text="Позвони вечером",
            is_outgoing=False,
            is_group=False,
        )
        # 3) Dedicated 1-person group "Джарвис" triggers remote Jarvis reply.
        adapter.handle_incoming_event(
            chat_id="120363000001@g.us",
            chat_title="Джарвис",
            message_id="w_j1",
            sender_id="79990001122@s.whatsapp.net",
            sender_name="Алексей",
            text="Что нового в DemoApp?",
            is_outgoing=True,
            is_group=True,
        )
        # 4) Echo of Jarvis's own reply must NOT trigger another loop.
        adapter.handle_incoming_event(
            chat_id="120363000001@g.us",
            chat_title="Джарвис",
            message_id="w_j2",
            sender_id="79990001122@s.whatsapp.net",
            sender_name="Алексей",
            text="WA reply: Что нового в DemoApp?",
            is_outgoing=True,
            is_group=True,
        )

        assert len(handled) == 1
        assert handled[0].chat_id == "120363000001@g.us"
        assert sent == [("120363000001@g.us", "WA reply: Что нового в DemoApp?")]

        mom_unread = store.list_unread_chats(platform="whatsapp")
        assert any(c["title"] == "Мама" for c in mom_unread)
    finally:
        store.close()


def test_whatsapp_qr_callback_writes_private_png(isolated_env):
    from channels.whatsapp_channel import handle_whatsapp_qr_bytes
    from channels.base import qr_png_path

    handle_whatsapp_qr_bytes(b"2@fake-whatsapp-qr-payload-bytes")
    png = qr_png_path("whatsapp")
    assert os.path.isfile(png)
    assert os.path.getsize(png) > 100
    assert stat.S_IMODE(os.stat(png).st_mode) == 0o600


def test_daemon_dispatches_only_approved_pending_sends(isolated_env):
    from channels.daemon import dispatch_approved_sends
    from channels.store import MessageStore

    store = MessageStore()
    dispatched = []
    try:
        r_pending = store.create_pending_send("whatsapp", "79995556677@s.whatsapp.net", "Мама", "Не подтверждено")
        r_approved = store.create_pending_send("max", "chat_100", "Иван", "Буду в 15:00")
        store.set_pending_status(r_approved["id"], "approved")

        adapters = {
            "whatsapp": lambda cid, txt: dispatched.append(("whatsapp", cid, txt)),
            "max": lambda cid, txt: dispatched.append(("max", cid, txt)),
        }
        count = dispatch_approved_sends(store, adapters)
        assert count == 1
        assert dispatched == [("max", "chat_100", "Буду в 15:00")]
        # Pending row MUST remain untouched!
        assert store.get_pending_send(r_pending["id"])["status"] == "pending"
        assert store.get_pending_send(r_approved["id"])["status"] == "sent"
    finally:
        store.close()
