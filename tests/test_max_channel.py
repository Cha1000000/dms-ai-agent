"""TDD tests for channels/max_channel.py (dedicated remote chat filter, indexing, QR, outbound)."""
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


def test_max_adapter_never_auto_replies_to_favorites_only_dedicated_group(isolated_env):
    from channels.max_channel import MaxChannelAdapter
    from channels.store import MessageStore

    store = MessageStore()
    sent = []
    handled = []

    def on_msg(msg):
        handled.append(msg)
        return f"Jarvis reply: {msg.text}"

    adapter = MaxChannelAdapter(
        store=store,
        on_message=on_msg,
        remote_enabled=True,
        remote_chat_name="Джарвис",
        send_fn=lambda cid, txt: sent.append((cid, txt)),
    )
    try:
        # 1) "Избранное" (Favorites) must NEVER get an auto-reply!
        adapter.handle_incoming_event(
            chat_id="fav_0",
            chat_title="Избранное",
            message_id="m_fav",
            sender_id="me",
            sender_name="Алексей",
            text="Важная ссылка на статью",
            is_outgoing=True,
            is_group=False,
        )
        # 2) Another person's chat must be indexed for MCP, NOT auto-replied to.
        adapter.handle_incoming_event(
            chat_id="chat_ivan",
            chat_title="Иван",
            message_id="m_ivan",
            sender_id="u_ivan",
            sender_name="Иван",
            text="Привет, как дела?",
            is_outgoing=False,
            is_group=False,
        )
        # 3) Dedicated 1-person group "Джарвис" MUST trigger reply.
        adapter.handle_incoming_event(
            chat_id="grp_jarvis",
            chat_title="Джарвис",
            message_id="m_j1",
            sender_id="me",
            sender_name="Алексей",
            text="Проверь почту",
            is_outgoing=True,
            is_group=True,
        )
        # 4) Echo of Jarvis's own reply in "Джарвис" must NOT loop!
        adapter.handle_incoming_event(
            chat_id="grp_jarvis",
            chat_title="Джарвис",
            message_id="m_j2",
            sender_id="me",
            sender_name="Алексей",
            text="Jarvis reply: Проверь почту",
            is_outgoing=True,
            is_group=True,
        )

        assert len(handled) == 1
        assert handled[0].chat_id == "grp_jarvis"
        assert handled[0].text == "Проверь почту"
        assert sent == [("grp_jarvis", "Jarvis reply: Проверь почту")]

        # All chats were indexed in MessageStore for MCP.
        ivan_hist = store.read_chat_history("max", "chat_ivan")
        assert len(ivan_hist) == 1 and ivan_hist[0]["text"] == "Привет, как дела?"
    finally:
        store.close()


def test_max_adapter_does_not_reply_when_remote_disabled(isolated_env):
    from channels.max_channel import MaxChannelAdapter
    from channels.store import MessageStore

    store = MessageStore()
    sent = []
    adapter = MaxChannelAdapter(
        store=store,
        on_message=lambda m: "should not send",
        remote_enabled=False,
        remote_chat_name="Джарвис",
        send_fn=lambda cid, txt: sent.append((cid, txt)),
    )
    try:
        adapter.handle_incoming_event(
            chat_id="grp_jarvis",
            chat_title="Джарвис",
            message_id="m1",
            sender_id="me",
            sender_name="Алексей",
            text="Привет",
            is_outgoing=True,
            is_group=True,
        )
        assert sent == []
    finally:
        store.close()


def test_max_qr_handler_writes_private_png(isolated_env):
    from channels.max_channel import FileQrHandler
    from channels.base import qr_png_path

    handler = FileQrHandler("max")
    handler.show_qr("https://max.ru/qr/test-token-123")
    png = qr_png_path("max")
    assert os.path.isfile(png)
    assert os.path.getsize(png) > 100
    assert stat.S_IMODE(os.stat(png).st_mode) == 0o600
