"""Contract tests for wake.py (Milestone 2, Step 2.1 — TDD)."""

from __future__ import annotations

import json
import math
import os
import stat
import struct
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import wake  # noqa: E402


SAMPLE_RATE = 16000


def make_tone(duration_ms: int, amplitude: int, freq: float = 440.0) -> bytes:
    n_samples = int(SAMPLE_RATE * duration_ms / 1000)
    samples = [
        int(max(-32767, min(32767, amplitude * math.sin(2.0 * math.pi * freq * i / SAMPLE_RATE))))
        for i in range(n_samples)
    ]
    return struct.pack(f"<{n_samples}h", *samples)


def make_silence(duration_ms: int, amplitude: int = 0) -> bytes:
    if amplitude <= 0:
        return b"\x00\x00" * int(SAMPLE_RATE * duration_ms / 1000)
    return make_tone(duration_ms, amplitude=amplitude, freq=120.0)


# ---------------------------------------------------------------------------
# 1. Phrase parsing, matching & prefix stripping
# ---------------------------------------------------------------------------


class TestPhraseMatching:
    def test_parse_phrases_expands_slysh_variants_and_normalizes(self):
        phrases = wake.parse_phrases("Привет, Джарвис!, Эй Джарвис, Слыш Джарвис")
        assert "привет джарвис" in phrases
        assert "эй джарвис" in phrases
        assert "слыш джарвис" in phrases
        assert "слышь джарвис" in phrases
        assert "слышу джарвис" in phrases

    def test_match_positive_phrases_isolated_and_inline(self):
        phrases = wake.parse_phrases(wake.DEFAULT_PHRASES)
        assert wake.match_wake_phrase("привет джарвис", phrases) == "привет джарвис"
        assert wake.match_wake_phrase("эй джарвис сколько сейчас времени", phrases) == "эй джарвис"
        assert wake.match_wake_phrase("слышу джарвис открой браузер", phrases) == "слышу джарвис"
        assert wake.match_wake_phrase("слышь джарвис проверь почту", phrases) == "слышь джарвис"

    def test_match_rejects_normal_speech_and_bare_jarvis(self):
        phrases = wake.parse_phrases(wake.DEFAULT_PHRASES)
        assert wake.match_wake_phrase("привет алексей все готово", phrases) is None
        assert wake.match_wake_phrase("эй посмотри какая погода", phrases) is None
        assert wake.match_wake_phrase("слышишь музыка играет громко", phrases) is None
        assert wake.match_wake_phrase("я тут доделываю джарвис сегодня", phrases) is None

    def test_strip_wake_prefix_with_punctuation_and_inline_command(self):
        phrases = wake.parse_phrases(wake.DEFAULT_PHRASES)
        assert (
            wake.strip_wake_prefix("Привет, Джарвис! Сколько сейчас времени?", phrases)
            == "Сколько сейчас времени?"
        )
        assert (
            wake.strip_wake_prefix("Эй, Джарвис, открой браузер.", phrases)
            == "открой браузер."
        )
        assert (
            wake.strip_wake_prefix("Слышь, Джарвис — проверь статус тестов", phrases)
            == "проверь статус тестов"
        )
        assert (
            wake.strip_wake_prefix("Слышу, Джарвис! Какая погода?", phrases)
            == "Какая погода?"
        )

    def test_strip_wake_prefix_returns_empty_when_only_greeting(self):
        phrases = wake.parse_phrases(wake.DEFAULT_PHRASES)
        assert wake.strip_wake_prefix("Привет, Джарвис!", phrases) == ""
        assert wake.strip_wake_prefix("Слыш, Джарвис...", phrases) == ""
        assert wake.strip_wake_prefix("Эй, Джарвис", phrases) == ""

    def test_strip_wake_prefix_leaves_non_wake_text_untouched(self):
        phrases = wake.parse_phrases(wake.DEFAULT_PHRASES)
        assert wake.strip_wake_prefix("Обычная команда без обращения.", phrases) == "Обычная команда без обращения."


# ---------------------------------------------------------------------------
# 2. Ring buffer
# ---------------------------------------------------------------------------


class TestRingBuffer:
    def test_keeps_only_recent_window_fifo(self):
        rb = wake.RingBuffer(max_bytes=10)
        rb.append(b"1234")
        rb.append(b"5678")
        assert rb.snapshot() == b"12345678"
        rb.append(b"90AB")
        # Oldest chunk dropped so total stays <= 10 bytes (or trimmed to exact tail)
        snap = rb.snapshot()
        assert len(snap) <= 10
        assert snap.endswith(b"90AB")
        rb.clear()
        assert rb.snapshot() == b""


# ---------------------------------------------------------------------------
# 3. EchoGuard (TTS + manual voice lock + 350ms tail)
# ---------------------------------------------------------------------------


class TestEchoGuard:
    def test_blocks_on_tts_and_voice_markers_plus_tail(self, tmp_path):
        tts_marker = tmp_path / "tts.speaking"
        voice_marker = tmp_path / "voice.busy"
        now = [100.0]

        guard = wake.EchoGuard(
            marker_paths=[str(tts_marker), str(voice_marker)],
            tail_seconds=0.35,
            clock=lambda: now[0],
        )
        assert guard.is_blocked() is False

        # TTS active -> blocked
        tts_marker.write_text("1\n")
        assert guard.is_blocked() is True

        # TTS finished -> still blocked for 350ms tail
        tts_marker.unlink()
        now[0] += 0.20
        assert guard.is_blocked() is True

        # After 350ms tail -> unblocked
        now[0] += 0.20
        assert guard.is_blocked() is False

        # Manual mic recording active -> blocked
        voice_marker.write_text("1\n")
        assert guard.is_blocked() is True
        voice_marker.unlink()
        now[0] += 0.40
        assert guard.is_blocked() is False


# ---------------------------------------------------------------------------
# 4. WakeDetector (RMS gate, echo pause, trigger with preroll)
# ---------------------------------------------------------------------------


class FakeRecognizer:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.accept_calls = 0
        self.reset_calls = 0
        self._last = ""

    def AcceptWaveform(self, data: bytes) -> bool:
        self.accept_calls += 1
        if self.responses:
            self._last = self.responses.pop(0)
        return False

    def PartialResult(self) -> str:
        return json.dumps({"partial": self._last}, ensure_ascii=False)

    def Result(self) -> str:
        return json.dumps({"text": self._last}, ensure_ascii=False)

    def Reset(self) -> None:
        self.reset_calls += 1
        self._last = ""


class TestWakeDetector:
    def test_silence_skips_vosk_to_save_cpu(self):
        rec = FakeRecognizer()
        det = wake.WakeDetector(
            recognizer=rec,
            phrases=wake.parse_phrases(wake.DEFAULT_PHRASES),
            echo_guard=wake.EchoGuard(marker_paths=[]),
        )
        # Feed 1.5s of quiet room noise (after 250ms calibration)
        for _ in range(15):
            hit = det.feed(make_silence(100, amplitude=25))
            assert hit is None
        assert rec.accept_calls == 0
        assert len(det.ring.snapshot()) > 0

    def test_noisy_usb_mic_silence_also_skips_vosk(self):
        rec = FakeRecognizer()
        det = wake.WakeDetector(
            recognizer=rec,
            phrases=wake.parse_phrases(wake.DEFAULT_PHRASES),
            echo_guard=wake.EchoGuard(marker_paths=[]),
        )
        # Steady ambient ~1300 RMS (like Logitech USB webcam)
        for _ in range(15):
            hit = det.feed(make_silence(100, amplitude=1850))
            assert hit is None
        assert rec.accept_calls == 0

    def test_echo_guard_blocks_trigger_and_resets_recognizer(self, tmp_path):
        marker = tmp_path / "tts.speaking"
        marker.write_text("1\n")
        rec = FakeRecognizer(responses=["привет джарвис"])
        det = wake.WakeDetector(
            recognizer=rec,
            phrases=wake.parse_phrases(wake.DEFAULT_PHRASES),
            echo_guard=wake.EchoGuard(marker_paths=[str(marker)], tail_seconds=0.35),
        )
        # Calibrate quiet room first
        marker.unlink()
        for _ in range(4):
            det.feed(make_silence(100, amplitude=20))
        # Now TTS starts speaking
        marker.write_text("1\n")
        hit = det.feed(make_tone(100, amplitude=6000))
        assert hit is None
        assert rec.accept_calls == 0
        assert rec.reset_calls >= 1

    def test_loud_wake_phrase_triggers_with_preroll(self):
        rec = FakeRecognizer(responses=["привет", "привет джарвис"])
        det = wake.WakeDetector(
            recognizer=rec,
            phrases=wake.parse_phrases(wake.DEFAULT_PHRASES),
            echo_guard=wake.EchoGuard(marker_paths=[]),
        )
        # 300ms calibration
        for _ in range(3):
            assert det.feed(make_silence(100, amplitude=20)) is None
        # First speech chunk -> "привет"
        assert det.feed(make_tone(100, amplitude=5000)) is None
        # Second speech chunk -> "привет джарвис" -> HIT!
        hit = det.feed(make_tone(100, amplitude=5000))
        assert hit is not None
        assert hit.phrase == "привет джарвис"
        assert len(hit.preroll) >= 5 * 3200  # includes calibration + speech chunks
        assert rec.reset_calls >= 1


# ---------------------------------------------------------------------------
# 5. Secure payload file permissions (0600)
# ---------------------------------------------------------------------------


def test_write_payload_file_mode_0600(tmp_path):
    path = wake.write_payload_file("открой браузер", "привет джарвис", runtime_dir=str(tmp_path))
    p = Path(path)
    assert p.is_file()
    mode = stat.S_IMODE(os.stat(p).st_mode)
    assert mode == 0o600
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data == {"text": "открой браузер", "wake_phrase": "привет джарвис"}
