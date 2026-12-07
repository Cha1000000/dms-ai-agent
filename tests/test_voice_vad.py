"""Contract tests for silence-based utterance recording in voice.py (Step 1.2 — TDD)."""

from __future__ import annotations

import io
import math
import struct
import sys
import threading
import wave
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import voice  # noqa: E402


SAMPLE_RATE = 16000


def make_tone(duration_ms: int, amplitude: int, freq: float = 440.0) -> bytes:
    """Generate 16 kHz mono s16le sine wave PCM bytes."""
    n_samples = int(SAMPLE_RATE * duration_ms / 1000)
    samples = [
        int(max(-32767, min(32767, amplitude * math.sin(2.0 * math.pi * freq * i / SAMPLE_RATE))))
        for i in range(n_samples)
    ]
    return struct.pack(f"<{n_samples}h", *samples)


def make_silence(duration_ms: int, amplitude: int = 0) -> bytes:
    if amplitude <= 0:
        n_samples = int(SAMPLE_RATE * duration_ms / 1000)
        return b"\x00\x00" * n_samples
    return make_tone(duration_ms, amplitude=amplitude, freq=120.0)


def read_wav_info(path: Path) -> tuple[int, int, int, int]:
    with wave.open(str(path), "rb") as wf:
        return wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()


class TestPcmRms:
    def test_empty_and_zero_silence(self):
        assert voice.pcm_rms(b"") == 0.0
        assert voice.pcm_rms(make_silence(50)) == 0.0

    def test_sine_wave_rms(self):
        pcm = make_tone(100, amplitude=4000, freq=400.0)
        expected = 4000.0 / math.sqrt(2.0)
        assert voice.pcm_rms(pcm) == pytest.approx(expected, rel=0.02)


class TestRecordPcmUntilSilence:
    def test_silence_only_exits_early_with_no_speech(self, tmp_path):
        pcm = make_silence(4000, amplitude=20)
        out = tmp_path / "silent.wav"

        res = voice.record_pcm_until_silence(
            io.BytesIO(pcm),
            str(out),
            silence_ms=1000,
            startup_ms=1000,
            max_ms=10000,
            calib_ms=250,
        )
        assert res["ok"] is True
        assert res["speech_detected"] is False
        assert res["reason"] == "no_speech"
        assert 950 <= res["duration_ms"] <= 1150

    def test_speech_followed_by_silence_stops_precisely(self, tmp_path):
        pcm = (
            make_silence(300, amplitude=25)
            + make_tone(800, amplitude=5000)
            + make_silence(3000, amplitude=25)
        )
        out = tmp_path / "utterance.wav"

        res = voice.record_pcm_until_silence(
            io.BytesIO(pcm),
            str(out),
            silence_ms=1500,
            startup_ms=4000,
            max_ms=10000,
            calib_ms=250,
        )
        assert res["ok"] is True
        assert res["speech_detected"] is True
        assert res["reason"] == "silence"
        # Expected stop: 300ms + 800ms + 1500ms = 2600ms (must not consume all 4100ms)
        assert 2500 <= res["duration_ms"] <= 2750

        channels, width, rate, frames = read_wav_info(out)
        assert (channels, width, rate) == (1, 2, 16000)
        assert frames > 0

    def test_noisy_room_adapts_threshold_and_stops(self, tmp_path):
        # Room fan noise ~500 amp (RMS ~354), speech ~6000 amp (RMS ~4242)
        pcm = (
            make_silence(300, amplitude=500)
            + make_tone(700, amplitude=6000)
            + make_silence(2500, amplitude=500)
        )
        out = tmp_path / "noisy.wav"

        res = voice.record_pcm_until_silence(
            io.BytesIO(pcm),
            str(out),
            silence_ms=1000,
            startup_ms=3000,
            max_ms=10000,
            calib_ms=250,
        )
        assert res["ok"] is True
        assert res["speech_detected"] is True
        assert res["reason"] == "silence"
        assert res["threshold"] > 500.0
        assert 1900 <= res["duration_ms"] <= 2150

    def test_single_short_click_does_not_trigger_speech(self, tmp_path):
        pcm = (
            make_silence(300, amplitude=15)
            + make_tone(50, amplitude=7000)
            + make_silence(1500, amplitude=15)
        )
        out = tmp_path / "click.wav"

        res = voice.record_pcm_until_silence(
            io.BytesIO(pcm),
            str(out),
            silence_ms=800,
            startup_ms=1000,
            max_ms=5000,
            calib_ms=250,
            speech_confirm_ms=150,
        )
        assert res["ok"] is True
        assert res["speech_detected"] is False
        assert res["reason"] == "no_speech"

    def test_speech_starting_immediately_at_zero_ms(self, tmp_path):
        pcm = make_tone(800, amplitude=5000) + make_silence(2000, amplitude=20)
        out = tmp_path / "instant.wav"

        res = voice.record_pcm_until_silence(
            io.BytesIO(pcm),
            str(out),
            silence_ms=1000,
            startup_ms=3000,
            max_ms=10000,
            calib_ms=250,
        )
        assert res["ok"] is True
        assert res["speech_detected"] is True
        assert res["reason"] == "silence"
        assert 1700 <= res["duration_ms"] <= 1950

    def test_max_duration_cap(self, tmp_path):
        pcm = make_tone(3000, amplitude=5000)
        out = tmp_path / "capped.wav"

        res = voice.record_pcm_until_silence(
            io.BytesIO(pcm),
            str(out),
            silence_ms=1500,
            startup_ms=3000,
            max_ms=1200,
            calib_ms=250,
        )
        assert res["ok"] is True
        assert res["speech_detected"] is True
        assert res["reason"] == "max_duration"
        assert 1150 <= res["duration_ms"] <= 1250

    def test_cancel_event_stops_and_writes_valid_wav(self, tmp_path):
        cancel = threading.Event()
        chunks_read = 0

        class ControlledStream:
            def __init__(self, data: bytes):
                self._bio = io.BytesIO(data)

            def read(self, n: int) -> bytes:
                nonlocal chunks_read
                chunks_read += 1
                if chunks_read == 10:  # 500ms in
                    cancel.set()
                return self._bio.read(n)

        pcm = make_tone(3000, amplitude=4000)
        out = tmp_path / "cancelled.wav"

        res = voice.record_pcm_until_silence(
            ControlledStream(pcm),
            str(out),
            silence_ms=1500,
            startup_ms=3000,
            max_ms=10000,
            calib_ms=250,
            cancel_event=cancel,
        )
        assert res["ok"] is True
        assert res["reason"] == "cancelled"
        assert res["speech_detected"] is True
        assert res["duration_ms"] <= 600
        channels, width, rate, frames = read_wav_info(out)
        assert (channels, width, rate) == (1, 2, 16000)
        assert frames > 0

    def test_high_ambient_usb_mic_silence_exits_no_speech(self, tmp_path):
        # Regression test for USB webcam mics with steady ambient RMS ~1200..1600.
        pcm = (
            make_silence(400, amplitude=1800)   # RMS ~1273
            + make_silence(400, amplitude=2100) # RMS ~1485
            + make_silence(1500, amplitude=1900)
        )
        out = tmp_path / "usb_silence.wav"

        res = voice.record_pcm_until_silence(
            io.BytesIO(pcm),
            str(out),
            silence_ms=1000,
            startup_ms=1500,
            max_ms=10000,
            calib_ms=250,
        )
        assert res["ok"] is True
        assert res["speech_detected"] is False
        assert res["reason"] == "no_speech"
        assert res["threshold"] > 1800.0
        assert 1400 <= res["duration_ms"] <= 1650

    def test_high_ambient_usb_mic_speech_then_silence_stops(self, tmp_path):
        # USB mic with ambient RMS ~1300, speech RMS ~4500, then back to ambient.
        pcm = (
            make_silence(350, amplitude=1850)   # ambient RMS ~1308
            + make_tone(700, amplitude=6500)    # speech RMS ~4596
            + make_silence(2500, amplitude=1850)
        )
        out = tmp_path / "usb_speech.wav"

        res = voice.record_pcm_until_silence(
            io.BytesIO(pcm),
            str(out),
            silence_ms=1000,
            startup_ms=3000,
            max_ms=10000,
            calib_ms=250,
        )
        assert res["ok"] is True
        assert res["speech_detected"] is True
        assert res["reason"] == "silence"
        assert 1950 <= res["duration_ms"] <= 2200

    def test_eof_closes_cleanly(self, tmp_path):
        pcm = make_tone(400, amplitude=4000)
        out = tmp_path / "short.wav"

        res = voice.record_pcm_until_silence(
            io.BytesIO(pcm),
            str(out),
            silence_ms=1500,
            startup_ms=3000,
            max_ms=10000,
            calib_ms=250,
        )
        assert res["ok"] is True
        assert res["reason"] == "eof"
        assert res["speech_detected"] is True
        assert out.is_file()
