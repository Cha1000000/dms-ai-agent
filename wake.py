#!/usr/bin/env python3
"""Hands-free wake-word daemon for DMS AI Agent (Vosk CPU + Whisper).

    wake.py run [options]   listen on the PipeWire mic and trigger Jarvis on wake phrases
    wake.py status          check whether Vosk and the Russian small model are installed

Architecture:
  - Reads 16 kHz mono s16le PCM from `pw-record --raw ... -`.
  - Keeps the last 2 seconds in a ring buffer (captures commands spoken in one breath
    right after the wake phrase, e.g. "Слыш, Джарвис, сколько сейчас времени?").
  - Uses an adaptive RMS gate so Vosk is skipped during silence (~0% CPU in silence,
    ~6-7% of 1 CPU core during speech, 0 MB VRAM).
  - Pauses and resets Vosk while `dms-agent-tts.speaking` or `dms-agent-voice.busy`
    exists (+ 350 ms acoustic tail) so Jarvis never triggers on its own TTS voice.
  - Emits NDJSON status events on stdout for AgentService.qml and invokes
    `dms ipc call dmsAgent wakeListening|wakeSubmit|wakeCancel`.
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import wave
from typing import Callable, Optional

import voice as voice_mod

DEFAULT_VENV = "~/.local/share/dms-ai-agent/speech-venv"
DEFAULT_MODEL_DIR = "~/.local/share/dms-ai-agent/models/vosk-model-small-ru-0.22"
DEFAULT_PHRASES = "привет джарвис, эй джарвис, слыш джарвис"

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2
BYTES_PER_SEC = SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH  # 32000 B/s
CHUNK_MS = 100
CHUNK_BYTES = int(SAMPLE_RATE * CHUNK_MS / 1000) * SAMPLE_WIDTH  # 3200 B
PREROLL_SECONDS = 2.0

RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/dms-agent-{os.getuid()}"
TTS_SPEAKING_MARKER = os.path.join(RUNTIME, "dms-agent-tts.speaking")
VOICE_BUSY_MARKER = os.path.join(RUNTIME, "dms-agent-voice.busy")


def _normalize_text(text: str) -> str:
    low = str(text or "").lower().replace("ё", "е")
    low = re.sub(r"[^\w\s]", " ", low, flags=re.UNICODE)
    return re.sub(r"\s+", " ", low).strip()


def parse_phrases(raw: str, *, allow_empty: bool = False) -> list[str]:
    """Parse comma/newline-separated wake phrases and expand Russian phonetic variants."""
    source = raw if (raw and str(raw).strip()) else ("" if allow_empty else DEFAULT_PHRASES)
    seen: set[str] = set()
    result: list[str] = []

    def _add(p: str) -> None:
        norm = _normalize_text(p)
        if norm and norm not in seen:
            seen.add(norm)
            result.append(norm)

    # Keep commas that sit inside greetings ("Привет, Джарвис" / "Эй, Джарвис").
    cleaned_source = re.sub(
        r"\b(привет|эй|слыш|слышь|слушай|окей|ок|hey|hi|ok|okay)\s*,\s*",
        r"\1 ",
        str(source),
        flags=re.IGNORECASE | re.UNICODE,
    )
    for part in re.split(r"[,;\n]+", cleaned_source):
        norm = _normalize_text(part)
        if not norm:
            continue
        _add(norm)
        # Vosk often decodes colloquial "слыш" as "слышь" or "слышу".
        tokens = norm.split()
        if tokens and tokens[0] in ("слыш", "слышь", "слышу"):
            rest = " ".join(tokens[1:])
            if rest:
                for variant in ("слыш", "слышь", "слышу"):
                    _add(f"{variant} {rest}")

    if not result and not allow_empty:
        return parse_phrases(DEFAULT_PHRASES, allow_empty=True)
    return result


def match_wake_phrase(text: str, phrases: list[str]) -> Optional[str]:
    """Return the matched wake phrase if present on word boundaries, else None."""
    norm = _normalize_text(text)
    if not norm or not phrases:
        return None
    padded = f" {norm} "
    # Prefer longer phrases first so more specific triggers win.
    for phrase in sorted(phrases, key=len, reverse=True):
        if f" {phrase} " in padded:
            return phrase
    return None


def _phrase_to_prefix_regex(phrase: str) -> re.Pattern:
    words = phrase.split()
    # Allow punctuation / pauses between words and trailing separators after the phrase.
    word_patterns = []
    for w in words:
        esc = re.escape(w).replace("е", "[её]")
        word_patterns.append(esc)
    joined = r"[\s,;:\-—…!?.]+".join(word_patterns)
    return re.compile(
        r"^\s*" + joined + r"(?:[\s,;:\-—…!?.]+|$)",
        re.IGNORECASE | re.UNICODE,
    )


def strip_wake_prefix(text: str, phrases: list[str]) -> str:
    """Remove a leading wake phrase (plus punctuation) from a Whisper transcript."""
    if not text or not text.strip():
        return ""
    s = text.strip()
    for phrase in sorted(phrases, key=len, reverse=True):
        pat = _phrase_to_prefix_regex(phrase)
        m = pat.match(s)
        if m:
            rest = s[m.end():].strip()
            # If only stray punctuation remains, treat as greeting-only.
            if not re.search(r"[\w]", rest, flags=re.UNICODE):
                return ""
            return rest
    return s


class RingBuffer:
    """Fixed-capacity byte ring buffer for keeping the recent PCM preroll window."""

    def __init__(self, max_bytes: int = int(BYTES_PER_SEC * PREROLL_SECONDS)) -> None:
        self._max_bytes = max(1, int(max_bytes))
        self._chunks: deque[bytes] = deque()
        self._total = 0

    def append(self, chunk: bytes) -> None:
        if not chunk:
            return
        self._chunks.append(chunk)
        self._total += len(chunk)
        while self._total > self._max_bytes and self._chunks:
            oldest = self._chunks[0]
            if self._total - len(oldest) >= self._max_bytes:
                self._chunks.popleft()
                self._total -= len(oldest)
            else:
                overflow = self._total - self._max_bytes
                self._chunks[0] = oldest[overflow:]
                self._total -= overflow
                break

    def snapshot(self) -> bytes:
        return b"".join(self._chunks)

    def clear(self) -> None:
        self._chunks.clear()
        self._total = 0


class EchoGuard:
    """Blocks wake detection while TTS or manual mic recording is active (+ tail)."""

    def __init__(
        self,
        *,
        marker_paths: Optional[list[str]] = None,
        tail_seconds: float = 0.35,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._markers = list(marker_paths) if marker_paths is not None else [TTS_SPEAKING_MARKER, VOICE_BUSY_MARKER]
        self._tail_seconds = max(0.0, float(tail_seconds))
        self._clock = clock
        self._blocked_until = 0.0

    def is_blocked(self) -> bool:
        now = self._clock()
        for path in self._markers:
            if path and os.path.exists(path):
                self._blocked_until = now + self._tail_seconds
                return True
        return now < self._blocked_until


@dataclass
class WakeHit:
    phrase: str
    preroll: bytes
    partial_text: str = ""


class WakeDetector:
    """Two-stage CPU-saving wake detector: adaptive RMS gate -> Vosk free-mode."""

    def __init__(
        self,
        *,
        recognizer: object,
        phrases: list[str],
        echo_guard: Optional[EchoGuard] = None,
        preroll_bytes: int = int(BYTES_PER_SEC * PREROLL_SECONDS),
        min_threshold: float = 280.0,
        noise_multiplier: float = 1.9,
        hangover_chunks: int = 5,
        calib_chunks: int = 3,
    ) -> None:
        self.recognizer = recognizer
        self.phrases = list(phrases)
        self.echo_guard = echo_guard or EchoGuard()
        self.ring = RingBuffer(max_bytes=preroll_bytes)
        self._min_threshold = float(min_threshold)
        self._noise_multiplier = float(noise_multiplier)
        self._hangover_chunks = max(1, int(hangover_chunks))
        self._calib_chunks = max(1, int(calib_chunks))

        self._calib_values: list[float] = []
        self._ambient = 0.0
        self._threshold = self._min_threshold
        self._calibrated = False
        self._active_hangover = 0
        self._was_blocked = False
        self._vosk_dirty = False

    def reset_decoder(self) -> None:
        if self._vosk_dirty or self._was_blocked:
            try:
                self.recognizer.Reset()
            except Exception:
                pass
            self._vosk_dirty = False
        self._active_hangover = 0

    def feed(self, chunk: bytes) -> Optional[WakeHit]:
        if not chunk:
            return None

        if self.echo_guard.is_blocked():
            if not self._was_blocked:
                self._was_blocked = True
                try:
                    self.recognizer.Reset()
                except Exception:
                    pass
                self._vosk_dirty = False
                self._active_hangover = 0
                self.ring.clear()
            return None

        if self._was_blocked:
            self._was_blocked = False

        self.ring.append(chunk)
        rms = voice_mod.pcm_rms(chunk)

        if not self._calibrated:
            self._calib_values.append(rms)
            if len(self._calib_values) >= self._calib_chunks:
                sorted_c = sorted(self._calib_values)
                self._ambient = sorted_c[len(sorted_c) // 2]
                calib_high = sorted_c[-1]
                self._threshold = max(
                    self._min_threshold,
                    self._ambient * self._noise_multiplier,
                    calib_high * 1.35,
                )
                self._calibrated = True
            return None

        if self._ambient > 0.0 and rms < self._ambient * 0.55:
            self._ambient = self._ambient * 0.35 + rms * 0.65
            self._threshold = max(self._min_threshold, self._ambient * self._noise_multiplier)
        elif rms < self._threshold and self._active_hangover == 0:
            self._ambient = self._ambient * 0.90 + rms * 0.10
            self._threshold = max(self._min_threshold, self._ambient * self._noise_multiplier)

        if rms >= self._threshold:
            self._active_hangover = self._hangover_chunks
        elif self._active_hangover > 0:
            self._active_hangover -= 1
        else:
            if self._vosk_dirty:
                try:
                    self.recognizer.Reset()
                except Exception:
                    pass
                self._vosk_dirty = False
            return None

        self._vosk_dirty = True
        is_final = self.recognizer.AcceptWaveform(chunk)
        try:
            if is_final:
                txt = json.loads(self.recognizer.Result()).get("text", "")
            else:
                txt = json.loads(self.recognizer.PartialResult()).get("partial", "")
        except Exception:
            txt = ""

        matched = match_wake_phrase(txt, self.phrases)
        if matched:
            preroll = self.ring.snapshot()
            try:
                self.recognizer.Reset()
            except Exception:
                pass
            self._vosk_dirty = False
            self._active_hangover = 0
            self.ring.clear()
            return WakeHit(phrase=matched, preroll=preroll, partial_text=txt)

        return None


def write_payload_file(text: str, wake_phrase: str, *, runtime_dir: str = RUNTIME) -> str:
    """Atomically write wake command JSON with mode 0600 for AgentService IPC."""
    os.makedirs(runtime_dir, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix="dms-agent-wake-", suffix=".json", dir=runtime_dir)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"text": text, "wake_phrase": wake_phrase}, f, ensure_ascii=False)
    except Exception:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path


def _emit(event: dict) -> None:
    print(json.dumps(event, ensure_ascii=False), flush=True)


def _write_wav(path: str, pcm_bytes: bytes) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm_bytes)


def _call_ipc(method: str, *args: str) -> None:
    try:
        subprocess.run(
            ["dms", "ipc", "call", "dmsAgent", method, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except Exception as err:
        print(f"wake: ipc {method} failed: {err}", file=sys.stderr, flush=True)


def _play_chime(chime_path: str) -> None:
    if not chime_path or not os.path.isfile(chime_path):
        return
    try:
        proc = subprocess.Popen(
            ["pw-play", chime_path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        threading.Thread(target=proc.wait, daemon=True).start()
    except Exception:
        pass


def _transcribe_wav(wav_path: str) -> str:
    try:
        res = voice_mod.transcribe(wav_path)
        return str(res.get("text", "")).strip()
    except Exception as err:
        print(f"wake: transcribe failed: {err}", file=sys.stderr, flush=True)
        return ""


def _capture_post_trigger_tail(
    stream,
    *,
    silence_ms: int,
    max_ms: int = 12000,
    ambient_threshold: float,
    cancel_event: threading.Event,
) -> bytes:
    """Continue reading live PCM right after wake hit until trailing silence."""
    step_ms = 50
    step_bytes = int(SAMPLE_RATE * step_ms / 1000) * SAMPLE_WIDTH
    frames = bytearray()
    trailing_silence = 0
    total_ms = 0
    while total_ms < max_ms and not cancel_event.is_set():
        chunk = voice_mod._read_exact(stream, step_bytes)
        if not chunk:
            break
        frames.extend(chunk)
        total_ms += step_ms
        if voice_mod.pcm_rms(chunk) >= ambient_threshold:
            trailing_silence = 0
        else:
            trailing_silence += step_ms
            if trailing_silence >= silence_ms:
                break
    return bytes(frames)


def run_daemon(
    *,
    model_dir: str,
    phrases_raw: str,
    target: str = "",
    chime_path: str = "",
    silence_ms: int = 1500,
    startup_ms: int = 5000,
) -> int:
    model_path = os.path.expanduser(model_dir)
    if not os.path.isdir(model_path):
        _emit({"event": "error", "message": f"Vosk model not found: {model_path}"})
        return 1

    try:
        import vosk
    except ImportError as err:
        _emit({"event": "error", "message": f"vosk not installed in speech-venv: {err}"})
        return 1

    vosk.SetLogLevel(-1)
    phrases = parse_phrases(phrases_raw)
    model = vosk.Model(model_path)
    recognizer = vosk.KaldiRecognizer(model, SAMPLE_RATE)

    guard = EchoGuard()
    detector = WakeDetector(recognizer=recognizer, phrases=phrases, echo_guard=guard)

    cmd = [
        "pw-record",
        "--raw",
        "--format", "s16",
        "--rate", str(SAMPLE_RATE),
        "--channels", str(CHANNELS),
    ]
    if target:
        cmd.extend(["--target", target])
    cmd.append("-")

    stop_event = threading.Event()
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )

    def _on_signal(_signum, _frame):
        stop_event.set()
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    _emit({"event": "ready", "model": model_path, "phrases": phrases})
    last_paused = False
    cooldown_until = 0.0

    try:
        assert proc.stdout is not None
        while not stop_event.is_set():
            chunk = voice_mod._read_exact(proc.stdout, CHUNK_BYTES)
            if not chunk:
                break

            now = time.monotonic()
            paused = guard.is_blocked()
            if paused != last_paused:
                last_paused = paused
                _emit({"event": "paused", "paused": paused})

            if now < cooldown_until:
                detector.ring.append(chunk)
                continue

            hit = detector.feed(chunk)
            if hit is None:
                continue

            _emit({"event": "triggered", "phrase": hit.phrase})
            _play_chime(chime_path)
            _call_ipc("wakeListening")

            # Capture any inline command spoken in the same breath as the wake phrase.
            tail = _capture_post_trigger_tail(
                proc.stdout,
                silence_ms=min(silence_ms, 1300),
                ambient_threshold=detector._threshold,
                cancel_event=stop_event,
            )
            if stop_event.is_set():
                break

            wav1 = os.path.join(RUNTIME, f"dms-agent-wake-{os.getpid()}-1.wav")
            try:
                _write_wav(wav1, hit.preroll + tail)
                transcript1 = _transcribe_wav(wav1)
            finally:
                if os.path.exists(wav1):
                    try:
                        os.unlink(wav1)
                    except OSError:
                        pass

            command_text = strip_wake_prefix(transcript1, phrases)

            # Greeting-only ("Привет, Джарвис" + pause): wait up to startup_ms for the command.
            if not command_text and not stop_event.is_set():
                wav2 = os.path.join(RUNTIME, f"dms-agent-wake-{os.getpid()}-2.wav")
                try:
                    rec_res = voice_mod.record_pcm_until_silence(
                        proc.stdout,
                        wav2,
                        silence_ms=silence_ms,
                        startup_ms=startup_ms,
                        max_ms=30000,
                        cancel_event=stop_event,
                    )
                    if rec_res.get("speech_detected") and not stop_event.is_set():
                        transcript2 = _transcribe_wav(wav2)
                        command_text = strip_wake_prefix(transcript2, phrases)
                finally:
                    if os.path.exists(wav2):
                        try:
                            os.unlink(wav2)
                        except OSError:
                            pass

            if command_text and not stop_event.is_set():
                payload_path = write_payload_file(command_text, hit.phrase)
                _emit({"event": "submitted", "text": command_text, "phrase": hit.phrase})
                _call_ipc("wakeSubmit", payload_path)
            elif not stop_event.is_set():
                _emit({"event": "cancelled"})
                _call_ipc("wakeCancel")

            detector.reset_decoder()
            detector.ring.clear()
            cooldown_until = time.monotonic() + 1.0
    finally:
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
    return 0


def check_status(model_dir: str, speech_venv: str) -> dict:
    model_path = os.path.expanduser(model_dir)
    venv_path = os.path.expanduser(speech_venv or DEFAULT_VENV)
    py = os.path.join(venv_path, "bin", "python")
    venv_ok = os.path.isfile(py)
    vosk_ok = False
    if venv_ok:
        try:
            res = subprocess.run(
                [py, "-c", "import vosk"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            vosk_ok = res.returncode == 0
        except Exception:
            vosk_ok = False
    return {
        "model_installed": os.path.isdir(model_path),
        "model_dir": model_path,
        "venv_ok": venv_ok,
        "vosk_installed": vosk_ok,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="wake.py", description="DMS AI Agent wake-word daemon")
    sub = parser.add_subparsers(dest="cmd")

    p_run = sub.add_parser("run", help="Run background wake-word listener")
    p_run.add_argument("--model", default=os.environ.get("DMS_AGENT_WAKE_MODEL") or DEFAULT_MODEL_DIR)
    p_run.add_argument("--phrases", default=os.environ.get("DMS_AGENT_WAKE_PHRASES") or DEFAULT_PHRASES)
    p_run.add_argument("--target", default=os.environ.get("DMS_AGENT_VOICE_DEVICE") or "")
    p_run.add_argument("--chime", default="")
    p_run.add_argument("--silence-ms", type=int, default=1500)
    p_run.add_argument("--startup-ms", type=int, default=5000)

    p_status = sub.add_parser("status", help="Check Vosk and model availability")
    p_status.add_argument("--model", default=os.environ.get("DMS_AGENT_WAKE_MODEL") or DEFAULT_MODEL_DIR)
    p_status.add_argument("--venv", default=os.environ.get("DMS_AGENT_SPEECH_VENV") or DEFAULT_VENV)

    args = parser.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(check_status(args.model, args.venv), ensure_ascii=False))
        return 0
    if args.cmd == "run":
        return run_daemon(
            model_dir=args.model,
            phrases_raw=args.phrases,
            target=args.target,
            chime_path=args.chime,
            silence_ms=args.silence_ms,
            startup_ms=args.startup_ms,
        )

    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
