"""Shared primitives for messenger channel adapters (types, text chunking, QR, voice)."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass
class ChannelMessage:
    platform: str
    chat_id: str
    chat_title: str
    sender_id: str
    sender_name: str
    text: str
    is_voice: bool = False
    voice_path: str = ""
    message_id: str = ""
    timestamp: float = field(default_factory=time.time)
    is_group: bool = False


class ChannelAdapter:
    """Base interface implemented by each messenger channel adapter."""

    platform: str = "generic"

    def send_text(self, chat_id: str, text: str) -> bool:
        raise NotImplementedError

    def stop(self) -> None:
        pass


def split_text(text: str, limit: int = 4000) -> list[str]:
    """Split text into chunks <= limit without losing content.

    Prefers paragraph breaks, then newlines, then whitespace, and falls back to
    hard slicing only for tokens longer than limit.
    """
    raw = str(text or "").strip()
    if not raw:
        return []
    if limit < 1:
        limit = 1
    if len(raw) <= limit:
        return [raw]

    chunks: list[str] = []
    remaining = raw
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = -1
        for sep in ("\n\n", "\n", " "):
            pos = window.rfind(sep)
            if pos >= limit // 3:
                cut = pos + len(sep)
                break
        if cut <= 0:
            cut = limit
        piece = remaining[:cut].strip()
        if piece:
            chunks.append(piece)
        remaining = remaining[cut:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


def runtime_dir() -> str:
    base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    os.makedirs(base, exist_ok=True)
    return base


def qr_png_path(platform: str) -> str:
    safe = "".join(c for c in str(platform).lower() if c.isalnum() or c in "-_")
    return os.path.join(runtime_dir(), f"dms-agent-qr-{safe}.png")


def save_qr_png(payload: str, platform: str) -> str:
    """Render a QR payload string into a private PNG file in XDG_RUNTIME_DIR."""
    path = qr_png_path(platform)
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=f".qr-{platform}-", suffix=".png")
    os.close(fd)
    try:
        try:
            import qrcode  # type: ignore

            img = qrcode.make(payload)
            img.save(tmp)
        except Exception:
            qrencode = shutil.which("qrencode")
            if not qrencode:
                raise RuntimeError("Neither python qrcode nor qrencode binary is available")
            subprocess.run([qrencode, "-s", "8", "-o", tmp, payload], check=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def remove_qr_png(platform: str) -> None:
    try:
        os.unlink(qr_png_path(platform))
    except OSError:
        pass


def send_desktop_notification(title: str, body: str) -> None:
    """Best-effort desktop notification (never raises)."""
    notifier = shutil.which("notify-send")
    if not notifier:
        return
    try:
        subprocess.Popen(
            [notifier, "-a", "Jarvis", "-u", "normal", str(title)[:120], str(body)[:400]],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def transcribe_audio(audio_path: str, language: str = "ru", timeout: int = 90) -> str:
    """Convert audio to 16 kHz mono WAV via ffmpeg and transcribe with voice.py."""
    if not audio_path or not os.path.isfile(audio_path):
        return ""
    ffmpeg = shutil.which("ffmpeg")
    voice_script = os.path.join(PLUGIN_DIR, "voice.py")
    if not os.path.isfile(voice_script):
        return ""

    wav_path = ""
    src = audio_path
    try:
        if ffmpeg and not audio_path.lower().endswith(".wav"):
            fd, wav_path = tempfile.mkstemp(prefix="dms-ch-stt-", suffix=".wav")
            os.close(fd)
            subprocess.run(
                [ffmpeg, "-y", "-i", audio_path, "-ar", "16000", "-ac", "1", wav_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                check=True,
            )
            src = wav_path

        whisper_py = os.path.expanduser("~/.local/share/dms-ai-agent/whisper-venv/bin/python")
        py = whisper_py if os.path.isfile(whisper_py) else "python3"
        proc = subprocess.run(
            [py, voice_script, "transcribe", src, "--lang", language],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return (proc.stdout or "").strip()
    except Exception:
        return ""
    finally:
        if wav_path:
            try:
                os.unlink(wav_path)
            except OSError:
                pass


def synthesize_voice_ogg(text: str, timeout: int = 45) -> Optional[str]:
    """Synthesize speech using tts.py (Silero v5 / Edge) and convert to OGG Opus."""
    if not text or not text.strip():
        return None
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    speech_py = os.path.expanduser("~/.local/share/dms-ai-agent/speech-venv/bin/python")
    if not os.path.isfile(speech_py):
        return None

    wav_fd, wav_path = tempfile.mkstemp(prefix="dms-ch-tts-", suffix=".wav")
    os.close(wav_fd)
    ogg_fd, ogg_path = tempfile.mkstemp(prefix="dms-ch-tts-", suffix=".ogg")
    os.close(ogg_fd)
    try:
        code = (
            "import sys, os; "
            f"sys.path.insert(0, {PLUGIN_DIR!r}); "
            "import tts; "
            "cleaned = tts.clean_for_tts(sys.argv[1]); "
            "wav = tts._silero_synth(cleaned, 'eugene', 1.0) if cleaned else b''; "
            "open(sys.argv[2], 'wb').write(wav)"
        )
        subprocess.run(
            [speech_py, "-c", code, text[:1500], wav_path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=True,
        )
        if not os.path.getsize(wav_path):
            raise RuntimeError("Empty TTS output")
        subprocess.run(
            [ffmpeg, "-y", "-i", wav_path, "-c:a", "libopus", "-b:a", "32k", ogg_path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )
        os.chmod(ogg_path, 0o600)
        return ogg_path
    except Exception:
        try:
            os.unlink(ogg_path)
        except OSError:
            pass
        return None
    finally:
        try:
            os.unlink(wav_path)
        except OSError:
            pass


MessageCallback = Callable[[ChannelMessage], str]
