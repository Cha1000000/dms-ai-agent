#!/usr/bin/env python3
"""Text-to-speech daemon and client for DMS AI Agent (Silero v5 + Edge + Piper).

    tts.py speak [options] <text | ->   enqueue speech (JSON reply on stdout)
    tts.py stop                         interrupt playback and clear the queue
    tts.py status                       report {"running", "speaking", "queued", ...}
    tts.py voices                       list available Silero, Piper and Edge voices
    tts.py serve                        run the background UNIX-socket server
    tts.py quit                         ask the running server to exit

The client uses only the Python standard library; the background server runs
inside the isolated speech venv (`~/.local/share/dms-ai-agent/speech-venv`)
so Silero v5 / Piper models stay warm in RAM on CPU (0 MB VRAM) and exit after
IDLE_SECONDS of inactivity.

Environment defaults (overridable via CLI flags or socket payload):
    DMS_AGENT_SPEECH_VENV             venv with torch (CPU), piper-tts and edge-tts
    DMS_AGENT_VOICES_DIR              directory with voices (silero/v5_6_ru.pt, piper *.onnx)
    DMS_AGENT_TTS_BACKEND             "silero" (default), "edge", or "piper"
    DMS_AGENT_TTS_VOICE               voice id for the selected backend
    DMS_AGENT_TTS_FALLBACK_VOICE      local Silero voice used if Edge fails/times out
    DMS_AGENT_TTS_FALLBACK_PIPER      local Piper voice used if Silero is unavailable
    DMS_AGENT_TTS_SPEED               speech rate multiplier (0.5..2.0, default 1.00)
    DMS_AGENT_TTS_LANG                "ru" (default) or "en" for spoken code notices
    DMS_AGENT_TTS_EDGE_TIMEOUT        seconds before Edge falls back to Silero (default 3.0)
    DMS_AGENT_TTS_IDLE                idle exit timeout in seconds (default 600)
"""

from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
import fcntl
import io
import json
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import warnings
import wave
from xml.sax.saxutils import escape as xml_escape
from typing import Callable, Optional

DEFAULT_VENV = "~/.local/share/dms-ai-agent/speech-venv"
DEFAULT_VOICES_DIR = "~/.local/share/dms-ai-agent/voices"
DEFAULT_BACKEND = "silero"
DEFAULT_SILERO_VOICE = "eugene"
DEFAULT_SILERO_MODEL = "v5_6_ru.pt"
DEFAULT_EDGE_VOICE = "ru-RU-DmitryNeural"
DEFAULT_PIPER_VOICE = "ru_RU-ruslan-medium"
DEFAULT_SPEED = 1.00
DEFAULT_EDGE_TIMEOUT = 3.0
EDGE_COOLDOWN_SECONDS = 300.0
IDLE_SECONDS = int(os.environ.get("DMS_AGENT_TTS_IDLE", "600"))
STARTUP_TIMEOUT = 35

SILERO_VOICES = [
    {"id": "eugene", "label": "Eugene (RU, male, 48 kHz)", "lang": "ru"},
    {"id": "xenia", "label": "Xenia (RU, female, 48 kHz)", "lang": "ru"},
    {"id": "aidar", "label": "Aidar (RU, male, 48 kHz)", "lang": "ru"},
    {"id": "baya", "label": "Baya (RU, female, 48 kHz)", "lang": "ru"},
    {"id": "kseniya", "label": "Kseniya (RU, female, 48 kHz)", "lang": "ru"},
]

SILERO_VOICE_IDS = {v["id"] for v in SILERO_VOICES}

EDGE_VOICES = [
    {"id": "ru-RU-DmitryNeural", "label": "Dmitry (RU, male, neural)", "lang": "ru"},
    {"id": "ru-RU-SvetlanaNeural", "label": "Svetlana (RU, female, neural)", "lang": "ru"},
    {"id": "en-US-AndrewNeural", "label": "Andrew (EN, male, neural)", "lang": "en"},
    {"id": "en-US-JennyNeural", "label": "Jenny (EN, female, neural)", "lang": "en"},
]

RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/dms-agent-{os.getuid()}"
SOCKET_PATH = os.path.join(RUNTIME, "dms-agent-tts.sock")
LOCK_PATH = os.path.join(RUNTIME, "dms-agent-tts.lock")
LOG_PATH = os.path.join(RUNTIME, "dms-agent-tts.log")
SPEAKING_FILE = os.path.join(RUNTIME, "dms-agent-tts.speaking")

_FENCED_CODE_RE = re.compile(r"(`{3,}|~{3,})[^\n]*\n(.*?)\1", re.DOTALL)
_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_BARE_URL_RE = re.compile(r"(?:https?|ftp|file)://\S+")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_HR_LINE_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]\s+)(.*)$")
_QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")
_BOLD_STAR_RE = re.compile(r"\*\*(.+?)\*\*")
_BOLD_UNDER_RE = re.compile(r"(?<!\w)__(.+?)__(?!\w)")
_ITALIC_STAR_RE = re.compile(r"\*([^*\n]+)\*")
_ITALIC_UNDER_RE = re.compile(r"(?<!\w)_([^_\n]+)_(?!\w)")
_STRIKE_RE = re.compile(r"~~(.+?)~~")
# Residual symbols that espeak-ng/Piper reads aloud literally ("звёздочка", "слеш", "решётка", etc.).
_SPOKEN_NOISE_RE = re.compile(r"[*#`~|\\^/\[\]{}<>_•▪◦→←⇒➜✓✔✗✘★☆]+")
_SENTENCE_BREAK_RE = re.compile(r"(?<=[.!?…])\s+(?=[A-ZА-ЯЁ0-9\"«(\[])")


def _speech_venv() -> str:
    return os.path.expanduser(os.environ.get("DMS_AGENT_SPEECH_VENV") or DEFAULT_VENV)


def _voices_dir() -> str:
    return os.path.expanduser(os.environ.get("DMS_AGENT_VOICES_DIR") or DEFAULT_VOICES_DIR)


def _clamp_speed(speed: float) -> float:
    try:
        val = float(speed)
    except (TypeError, ValueError):
        val = DEFAULT_SPEED
    return max(0.5, min(2.0, val))


def speed_to_edge_rate(speed: float) -> str:
    pct = round((_clamp_speed(speed) - 1.0) * 100)
    return f"{pct:+d}%"


def speed_to_silero_rate(speed: float) -> str:
    pct = round(_clamp_speed(speed) * 100)
    return f"{pct}%"


def speed_to_piper_length_scale(speed: float) -> float:
    return 1.0 / _clamp_speed(speed)


def list_piper_voices(voices_dir: Optional[str] = None) -> list[str]:
    directory = os.path.expanduser(voices_dir or _voices_dir())
    if not os.path.isdir(directory):
        return []
    found = []
    for entry in os.listdir(directory):
        if not entry.endswith(".onnx"):
            continue
        onnx_path = os.path.join(directory, entry)
        json_path = onnx_path + ".json"
        if os.path.isfile(onnx_path) and os.path.isfile(json_path):
            found.append(entry[:-5])
    return sorted(found)


# --- Markdown cleanup & sentence splitting -----------------------------------


def clean_for_speech(markdown_text: str, lang: str = "ru") -> str:
    """Strip Markdown noise so TTS reads natural prose instead of syntax."""
    if not markdown_text or not markdown_text.strip():
        return ""

    code_notice = "Code is in the chat." if str(lang).lower().startswith("en") else "Код показан в чате."

    def _replace_fence(match: re.Match) -> str:
        body = match.group(2)
        if not body or not body.strip():
            return " "
        return f"\n{code_notice}\n"

    text = _FENCED_CODE_RE.sub(_replace_fence, markdown_text)
    text = _IMAGE_RE.sub(" ", text)
    text = _LINK_RE.sub(r"\1", text)
    text = _BARE_URL_RE.sub(" ", text)
    text = _INLINE_CODE_RE.sub(r"\1", text)
    text = _HTML_TAG_RE.sub(" ", text)

    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _HR_LINE_RE.match(line) or _TABLE_SEP_RE.match(line):
            continue
        if "|" in line and line.count("|") >= 2:
            cells = [c.strip() for c in line.strip("|").split("|") if c.strip()]
            line = ", ".join(cells)
        else:
            heading = _HEADING_RE.match(line)
            if heading:
                line = heading.group(1).strip()
                if line and line[-1] not in ".!?…:":
                    line += "."
            else:
                line = _QUOTE_RE.sub(r"\1", line)
                line = _LIST_ITEM_RE.sub(r"\1", line)

        line = _STRIKE_RE.sub(r"\1", line)
        line = _BOLD_STAR_RE.sub(r"\1", line)
        line = _BOLD_UNDER_RE.sub(r"\1", line)
        line = _ITALIC_STAR_RE.sub(r"\1", line)
        line = _ITALIC_UNDER_RE.sub(r"\1", line)
        # Strip any leftover unpaired markup or path symbols so Piper/espeak
        # never reads "asterisk", "slash", "hash", or "underscore" aloud.
        line = _SPOKEN_NOISE_RE.sub(" ", line)
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            cleaned_lines.append(line)

    result = "\n".join(cleaned_lines)
    result = re.sub(r"[ \t]+", " ", result)
    result = re.sub(r"\s+([,.;!?])", r"\1", result)
    return result.strip()


def split_sentences(text: str, min_len: int = 25) -> list[str]:
    """Split text into speakable sentence chunks, merging short fragments."""
    if not text or not text.strip():
        return []

    raw_parts: list[str] = []
    for line in text.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        pieces = _SENTENCE_BREAK_RE.split(line)
        for piece in pieces:
            p = piece.strip()
            if p:
                raw_parts.append(p)

    if not raw_parts:
        return []

    merged: list[str] = []
    buf = ""
    for part in raw_parts:
        candidate = f"{buf} {part}".strip() if buf else part
        if len(candidate) < min_len:
            buf = candidate
        else:
            merged.append(candidate)
            buf = ""
    if buf:
        if merged:
            merged[-1] = f"{merged[-1]} {buf}".strip()
        else:
            merged.append(buf)
    return merged


# --- Russian normalization for Silero v5 (numbers & Latin IT terms) ----------

_RU_UNITS_M = ["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
_RU_UNITS_F = ["", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
_RU_TEENS = [
    "десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
    "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать",
]
_RU_TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]
_RU_HUNDREDS = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот"]


def _ru_plural(n: int, form1: str, form2: str, form5: str) -> str:
    n = abs(n) % 100
    if 11 <= n <= 19:
        return form5
    rem = n % 10
    if rem == 1:
        return form1
    if 2 <= rem <= 4:
        return form2
    return form5


def _ru_under_1000(n: int, feminine: bool = False) -> str:
    parts: list[str] = []
    h = n // 100
    if h:
        parts.append(_RU_HUNDREDS[h])
    rem = n % 100
    if 10 <= rem <= 19:
        parts.append(_RU_TEENS[rem - 10])
    else:
        t = rem // 10
        u = rem % 10
        if t:
            parts.append(_RU_TENS[t])
        if u:
            parts.append((_RU_UNITS_F if feminine else _RU_UNITS_M)[u])
    return " ".join(parts)


def _int_to_ru(n: int, feminine: bool = False) -> str:
    if n == 0:
        return "ноль"
    parts: list[str] = []
    if n < 0:
        parts.append("минус")
        n = -n
    if n >= 1_000_000_000:
        return " ".join(parts + [_int_to_ru(int(ch)) for ch in str(n)])
    millions = n // 1_000_000
    thousands = (n // 1_000) % 1_000
    rest = n % 1_000
    if millions:
        parts.append(_ru_under_1000(millions, feminine=False))
        parts.append(_ru_plural(millions, "миллион", "миллиона", "миллионов"))
    if thousands:
        parts.append(_ru_under_1000(thousands, feminine=True))
        parts.append(_ru_plural(thousands, "тысяча", "тысячи", "тысяч"))
    if rest:
        parts.append(_ru_under_1000(rest, feminine=feminine))
    return " ".join(p for p in parts if p)


_IT_DICT = {
    "jarvis": "джарвис", "claude": "клод", "gemini": "джемини",
    "antigravity": "антигравити", "gpt": "джи пи ти", "openai": "опен эй ай",
    "python": "пайтон", "kotlin": "котлин", "android": "андроид",
    "linux": "линукс", "windows": "виндоус", "macos": "мак ос",
    "docker": "докер", "git": "гит", "github": "гитхаб",
    "niri": "нири", "lniri": "элнири", "wayland": "вэйланд",
    "pipewire": "пайпвайр", "whisper": "виспер", "silero": "силеро",
    "piper": "пайпер", "edge": "эдж", "tts": "ти ти эс",
    "stt": "эс ти ти", "vad": "вад", "api": "апи", "cli": "си эл ай",
    "ui": "юай", "ux": "юикс", "json": "джейсон", "yaml": "ямл",
    "html": "эйч ти эм эл", "css": "си эс эс", "qml": "кью эм эл",
    "sql": "эс кью эл", "mcp": "эм си пи", "gpu": "джи пи ю",
    "cpu": "си пи ю", "ram": "рам", "vram": "вирам", "ssh": "эс эс эйч",
    "vpn": "ви пи эн", "url": "ю эр эл", "http": "эйч ти ти пи",
    "https": "эйч ти ти пи эс", "obsidian": "обсидиан",
    "telegram": "телеграм", "whatsapp": "вотсап", "ollama": "оллама",
    "qwen": "квен", "ok": "окей", "error": "эррор", "warning": "ворнинг",
    "true": "тру", "false": "фолс", "null": "налл", "none": "нон",
    "test": "тест", "tests": "тесты", "pytest": "пайтест",
    "build": "билд", "commit": "коммит", "push": "пуш", "pull": "пулл",
    "merge": "мёрдж", "branch": "бранч", "main": "мэйн", "fix": "фикс",
    "bug": "баг", "feature": "фича", "plugin": "плагин",
    "settings": "настройки", "code": "код", "file": "файл",
    "folder": "папка", "service": "сервис", "server": "сервер",
    "client": "клиент", "model": "модель", "voice": "войс",
    "audio": "аудио", "speech": "спич", "screen": "скрин",
    "window": "окно", "chat": "чат", "prompt": "промпт",
    "token": "токен", "tokens": "токены", "cache": "кэш",
    "log": "лог", "logs": "логи", "script": "скрипт", "bash": "баш",
    "shell": "шелл", "sudo": "судо", "dms": "ди эм эс",
    "agy": "эй джи вай", "cvc": "си ви си", "kimi": "кими",
    "qoder": "кодер", "codex": "кодекс", "opencode": "опенкод",
    "eugene": "евгений", "xenia": "ксения", "aidar": "айдар",
    "baya": "бая", "kseniya": "ксения", "liquid": "ликвид", "glass": "гласс",
    "allow": "эллоу", "deny": "денай", "auto": "авто", "medium": "медиум",
    "fast": "фаст", "high": "хай", "low": "лоу", "default": "дефолт",
    "cachyos": "кэчи ос", "arch": "арч", "ubuntu": "убунту",
    "nvidia": "энвидия", "cuda": "куда", "torch": "торч", "onnx": "онникс",
}

_LATIN_LETTER_NAMES = {
    "a": "эй", "b": "би", "c": "си", "d": "ди", "e": "и", "f": "эф",
    "g": "джи", "h": "эйч", "i": "ай", "j": "джей", "k": "кей", "l": "эл",
    "m": "эм", "n": "эн", "o": "оу", "p": "пи", "q": "кью", "r": "ар",
    "s": "эс", "t": "ти", "u": "ю", "v": "ви", "w": "дабл ю", "x": "икс",
    "y": "вай", "z": "зет",
}

_LATIN_DIGRAPHS = [
    ("tion", "шн"), ("sion", "жн"), ("tch", "ч"), ("sch", "ш"),
    ("sh", "ш"), ("ch", "ч"), ("th", "з"), ("ph", "ф"), ("wh", "в"),
    ("ck", "к"), ("qu", "кв"), ("ee", "и"), ("oo", "у"), ("ea", "и"),
    ("ai", "эй"), ("ay", "эй"), ("ey", "эй"), ("ou", "ау"), ("ow", "оу"),
    ("ng", "нг"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"), ("ya", "я"),
    ("yo", "ё"), ("yu", "ю"),
]

_LATIN_CHAR_MAP = {
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф",
    "g": "г", "h": "х", "i": "и", "j": "дж", "k": "к", "l": "л",
    "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р",
    "s": "с", "t": "т", "u": "у", "v": "в", "w": "в", "x": "кс",
    "y": "и", "z": "з",
}


def _transliterate_latin_word(word: str) -> str:
    low = word.lower()
    if low in _IT_DICT:
        return _IT_DICT[low]
    if word.isupper() and 2 <= len(word) <= 4:
        return " ".join(_LATIN_LETTER_NAMES.get(c, c) for c in low)
    out: list[str] = []
    i = 0
    n = len(low)
    while i < n:
        matched = False
        for dg, rep in _LATIN_DIGRAPHS:
            if low.startswith(dg, i):
                out.append(rep)
                i += len(dg)
                matched = True
                break
        if matched:
            continue
        ch = low[i]
        if ch == "c" and i + 1 < n and low[i + 1] in "eiy":
            out.append("с")
        else:
            out.append(_LATIN_CHAR_MAP.get(ch, ""))
        i += 1
    return "".join(out)


_NUM_PCT_RE = re.compile(r"(?<!\w)(-?\d+)(?:[.,](\d+))?%")
_NUM_DEC_RE = re.compile(r"(?<!\w)(-?\d+)[.,](\d+)(?!\w)")
_NUM_INT_RE = re.compile(r"(?<!\w)(-?\d+)(?!\w)")
_TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]+")
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")


def _decimal_to_ru(int_part: int, frac_str: str) -> str:
    whole = _int_to_ru(int_part, feminine=True)
    whole_unit = _ru_plural(abs(int_part), "целая", "целых", "целых")
    frac_val = int(frac_str)
    frac_words = _int_to_ru(frac_val, feminine=True)
    if len(frac_str) == 1:
        frac_unit = _ru_plural(frac_val, "десятая", "десятых", "десятых")
    elif len(frac_str) == 2:
        frac_unit = _ru_plural(frac_val, "сотая", "сотых", "сотых")
    else:
        frac_unit = _ru_plural(frac_val, "тысячная", "тысячных", "тысячных")
    return f"{whole} {whole_unit} {frac_words} {frac_unit}"


def prepare_for_silero_ru(text: str) -> str:
    """Convert numbers and Latin terms to Russian words so Silero v5 never drops them."""
    if not text:
        return ""

    def _repl_time(m: re.Match) -> str:
        return f"{_int_to_ru(int(m.group(1)))} {_int_to_ru(int(m.group(2)))}"

    def _repl_pct(m: re.Match) -> str:
        n = int(m.group(1))
        frac = m.group(2)
        if frac:
            return f"{_decimal_to_ru(n, frac)} процента"
        return f"{_int_to_ru(n)} {_ru_plural(n, 'процент', 'процента', 'процентов')}"

    def _repl_dec(m: re.Match) -> str:
        return _decimal_to_ru(int(m.group(1)), m.group(2)[:3])

    def _repl_int(m: re.Match) -> str:
        return _int_to_ru(int(m.group(1)))

    out = _TIME_RE.sub(_repl_time, text)
    out = _NUM_PCT_RE.sub(_repl_pct, out)
    out = _NUM_DEC_RE.sub(_repl_dec, out)
    out = _NUM_INT_RE.sub(_repl_int, out)
    out = _LATIN_WORD_RE.sub(lambda m: _transliterate_latin_word(m.group(0)), out)
    out = re.sub(r"\s+", " ", out).strip()
    return out


# --- Audio synthesis & playback ----------------------------------------------


@dataclass
class AudioPayload:
    fmt: str  # "pcm" or "mp3"
    data: bytes
    sample_rate: int = 22050
    channels: int = 1
    sample_width: int = 2
    backend: str = "piper"


def pcm_to_wav_bytes(payload: AudioPayload) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(payload.channels)
        wf.setsampwidth(payload.sample_width)
        wf.setframerate(payload.sample_rate)
        wf.writeframes(payload.data)
    return buf.getvalue()


_PIPER_CACHE: dict[str, object] = {}
_PIPER_LOCK = threading.Lock()
_SILERO_CACHE: dict[str, object] = {}
_SILERO_LOCK = threading.Lock()
_EDGE_SSL_CONFIGURED = False


def _silero_model_path(voices_dir: Optional[str] = None) -> str:
    directory = os.path.expanduser(voices_dir or _voices_dir())
    return os.path.join(directory, "silero", DEFAULT_SILERO_MODEL)


def silero_available(voices_dir: Optional[str] = None) -> bool:
    return os.path.isfile(_silero_model_path(voices_dir))


def synthesize_silero(
    text: str,
    voice: str = DEFAULT_SILERO_VOICE,
    speed: float = DEFAULT_SPEED,
    voices_dir: Optional[str] = None,
) -> AudioPayload:
    model_path = _silero_model_path(voices_dir)
    if not os.path.isfile(model_path):
        raise FileNotFoundError(f"Silero v5 model not found: {model_path}")

    normalized = prepare_for_silero_ru(text)
    if not normalized or not _CYRILLIC_RE.search(normalized):
        return AudioPayload(fmt="pcm", data=b"", sample_rate=48000, channels=1, sample_width=2, backend="silero")

    import numpy as np
    import torch

    with _SILERO_LOCK:
        model = _SILERO_CACHE.get(model_path)
        if model is None:
            torch.set_num_threads(min(4, os.cpu_count() or 2))
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                model = torch.package.PackageImporter(model_path).load_pickle("tts_models", "model")
                model.to(torch.device("cpu"))
            _SILERO_CACHE[model_path] = model

    speaker = voice if voice in SILERO_VOICE_IDS else DEFAULT_SILERO_VOICE
    rate = speed_to_silero_rate(speed)
    ssml = f'<speak><prosody rate="{rate}">{xml_escape(normalized)}</prosody><break time="160ms"/></speak>'
    with _SILERO_LOCK:
        audio = model.apply_tts(
            ssml_text=ssml,
            speaker=speaker,
            sample_rate=48000,
            put_accent=True,
            put_yo=True,
            put_stress_homo=True,
            put_yo_homo=True,
        )
    arr = np.clip(audio.cpu().numpy(), -1.0, 1.0)
    pcm = (arr * 32767.0).astype("<i2").tobytes()
    return AudioPayload(
        fmt="pcm",
        data=pcm,
        sample_rate=48000,
        channels=1,
        sample_width=2,
        backend="silero",
    )


def _resolve_piper_model(voice: str, voices_dir: Optional[str] = None) -> str:
    directory = os.path.expanduser(voices_dir or _voices_dir())
    if voice:
        candidate = voice if voice.endswith(".onnx") else os.path.join(directory, f"{voice}.onnx")
        if os.path.isfile(candidate) and os.path.isfile(candidate + ".json"):
            return candidate
    available = list_piper_voices(directory)
    if DEFAULT_PIPER_VOICE in available:
        return os.path.join(directory, f"{DEFAULT_PIPER_VOICE}.onnx")
    if available:
        return os.path.join(directory, f"{available[0]}.onnx")
    raise FileNotFoundError(f"No Piper voice models found in {directory}")


def synthesize_piper(text: str, voice: str, speed: float, voices_dir: Optional[str] = None) -> AudioPayload:
    from piper_tts import PiperVoice, SynthesisConfig

    model_path = _resolve_piper_model(voice, voices_dir=voices_dir)
    with _PIPER_LOCK:
        piper_voice = _PIPER_CACHE.get(model_path)
        if piper_voice is None:
            piper_voice = PiperVoice.load(model_path)
            _PIPER_CACHE[model_path] = piper_voice

    syn_cfg = SynthesisConfig(
        length_scale=speed_to_piper_length_scale(speed),
        sentence_silence=0.25,
    )
    pcm_chunks: list[bytes] = []
    sample_rate = 22050
    channels = 1
    sample_width = 2
    for chunk in piper_voice.synthesize(text, syn_config=syn_cfg):
        sample_rate = chunk.sample_rate
        channels = chunk.sample_channels
        sample_width = chunk.sample_width
        pcm_chunks.append(chunk.audio_int16_bytes)

    return AudioPayload(
        fmt="pcm",
        data=b"".join(pcm_chunks),
        sample_rate=sample_rate,
        channels=channels,
        sample_width=sample_width,
        backend="piper",
    )


def _configure_edge_ssl() -> None:
    global _EDGE_SSL_CONFIGURED
    if _EDGE_SSL_CONFIGURED:
        return
    _EDGE_SSL_CONFIGURED = True
    cert_file = os.environ.get("SSL_CERT_FILE")
    if cert_file and os.path.isfile(cert_file):
        try:
            import edge_tts.network as edge_net

            edge_net.SSL_CTX.load_verify_locations(cafile=cert_file)
        except Exception as err:
            print(f"tts: failed to load SSL_CERT_FILE into edge_tts: {err}", file=sys.stderr, flush=True)


async def _fetch_edge_mp3(text: str, voice: str, speed: float, timeout: float) -> bytes:
    import edge_tts

    _configure_edge_ssl()
    rate = speed_to_edge_rate(speed)
    comm = edge_tts.Communicate(
        text,
        voice=voice or DEFAULT_EDGE_VOICE,
        rate=rate,
        connect_timeout=max(1, int(timeout)),
        receive_timeout=max(2, int(timeout * 2)),
        max_retries=0,
    )
    audio_parts: list[bytes] = []

    async def _collect() -> None:
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                audio_parts.append(chunk["data"])

    await asyncio.wait_for(_collect(), timeout=timeout)
    return b"".join(audio_parts)


def synthesize_edge(text: str, voice: str, speed: float, timeout: float = DEFAULT_EDGE_TIMEOUT) -> AudioPayload:
    data = asyncio.run(_fetch_edge_mp3(text, voice, speed, timeout))
    return AudioPayload(fmt="mp3", data=data, backend="edge")


def synthesize_with_fallback(
    text: str,
    *,
    backend: str = DEFAULT_BACKEND,
    voice: str = "",
    fallback_voice: str = DEFAULT_SILERO_VOICE,
    fallback_piper_voice: str = DEFAULT_PIPER_VOICE,
    speed: float = DEFAULT_SPEED,
    edge_timeout: float = DEFAULT_EDGE_TIMEOUT,
    edge_fn: Callable[[str, str, float, float], AudioPayload] = synthesize_edge,
    silero_fn: Callable[[str, str, float], AudioPayload] = synthesize_silero,
    piper_fn: Callable[[str, str, float], AudioPayload] = synthesize_piper,
) -> AudioPayload:
    """Synthesize text using requested backend with automatic offline fallback.

    Fallback order:
      - edge   -> silero -> piper
      - silero -> piper
      - piper  -> piper
    """
    selected = (backend or DEFAULT_BACKEND).lower()

    if selected == "edge":
        edge_voice = voice or DEFAULT_EDGE_VOICE
        try:
            payload = edge_fn(text, edge_voice, speed, edge_timeout)
            if payload and payload.data:
                return payload
            print("tts: edge returned empty audio, falling back to silero", file=sys.stderr, flush=True)
        except Exception as err:
            print(f"tts: edge failed ({type(err).__name__}: {err}), falling back to silero", file=sys.stderr, flush=True)
        try:
            sil_voice = fallback_voice if fallback_voice in SILERO_VOICE_IDS else DEFAULT_SILERO_VOICE
            return silero_fn(text, sil_voice, speed)
        except Exception as err:
            print(f"tts: silero fallback failed ({type(err).__name__}: {err}), falling back to piper", file=sys.stderr, flush=True)
            return piper_fn(text, fallback_piper_voice or DEFAULT_PIPER_VOICE, speed)

    if selected == "silero":
        sil_voice = voice if voice in SILERO_VOICE_IDS else (fallback_voice if fallback_voice in SILERO_VOICE_IDS else DEFAULT_SILERO_VOICE)
        try:
            return silero_fn(text, sil_voice, speed)
        except Exception as err:
            print(f"tts: silero failed ({type(err).__name__}: {err}), falling back to piper", file=sys.stderr, flush=True)
            return piper_fn(text, fallback_piper_voice or DEFAULT_PIPER_VOICE, speed)

    piper_voice = voice or fallback_piper_voice or DEFAULT_PIPER_VOICE
    return piper_fn(text, piper_voice, speed)


class PwPlayer:
    """PipeWire playback via pw-play (with ffmpeg MP3 decoding when needed)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: list[subprocess.Popen] = []

    def play(self, payload: AudioPayload) -> None:
        if not payload or not payload.data:
            return
        if payload.fmt == "pcm":
            wav_bytes = pcm_to_wav_bytes(payload)
            proc = subprocess.Popen(
                ["pw-play", "-"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with self._lock:
                self._procs = [proc]
            try:
                assert proc.stdin is not None
                try:
                    proc.stdin.write(wav_bytes)
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
                proc.wait()
            finally:
                with self._lock:
                    self._procs = []
        elif payload.fmt == "mp3":
            ff = subprocess.Popen(
                ["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "wav", "pipe:1"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            pw = subprocess.Popen(
                ["pw-play", "-"],
                stdin=ff.stdout,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            assert ff.stdout is not None
            ff.stdout.close()
            with self._lock:
                self._procs = [pw, ff]
            try:
                assert ff.stdin is not None
                try:
                    ff.stdin.write(payload.data)
                    ff.stdin.close()
                except BrokenPipeError:
                    pass
                pw.wait()
                ff.wait()
            finally:
                with self._lock:
                    self._procs = []
        else:
            raise ValueError(f"Unsupported audio format: {payload.fmt}")

    def stop(self) -> None:
        with self._lock:
            procs = list(self._procs)
        for proc in procs:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
        deadline = time.monotonic() + 0.3
        for proc in procs:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass


# --- Pipelined speech queue controller ---------------------------------------


@dataclass
class _QueueItem:
    gen: int
    future: Future


class TTSController:
    """Manages pipelined synthesis + playback with instant barge-in cancellation."""

    def __init__(
        self,
        *,
        synth_fn: Optional[Callable[[str, str, str, str, float], AudioPayload]] = None,
        player: Optional[object] = None,
        speaking_file: Optional[str] = None,
        edge_timeout: float = DEFAULT_EDGE_TIMEOUT,
    ) -> None:
        self._edge_timeout = edge_timeout
        self._synth_fn = synth_fn or self._default_synth
        self._player = player or PwPlayer()
        self._speaking_file = speaking_file

        self._state_lock = threading.Lock()
        self._gen = 0
        self._speaking = False
        self._pending = 0
        self._last_finished = 0.0
        self._last_backend = ""
        self._edge_failures = 0
        self._edge_cooldown_until = 0.0
        self._idle_cond = threading.Condition(self._state_lock)

        self._queue: queue.Queue[Optional[_QueueItem]] = queue.Queue()
        self._synth_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tts-synth")
        self._stop_worker = threading.Event()
        self._worker = threading.Thread(target=self._play_loop, name="tts-play", daemon=True)
        self._worker.start()

    def _default_synth(
        self, text: str, backend: str, voice: str, fallback_voice: str, speed: float
    ) -> AudioPayload:
        effective_backend = backend
        if (backend or "").lower() == "edge" and time.monotonic() < self._edge_cooldown_until:
            effective_backend = "silero"
            voice = fallback_voice if fallback_voice in SILERO_VOICE_IDS else DEFAULT_SILERO_VOICE
        payload = synthesize_with_fallback(
            text,
            backend=effective_backend,
            voice=voice,
            fallback_voice=fallback_voice,
            fallback_piper_voice=os.environ.get("DMS_AGENT_TTS_FALLBACK_PIPER") or DEFAULT_PIPER_VOICE,
            speed=speed,
            edge_timeout=self._edge_timeout,
        )
        if (backend or "").lower() == "edge" and effective_backend == "edge":
            if payload.backend == "edge":
                self._edge_failures = 0
            else:
                self._edge_failures += 1
                if self._edge_failures >= 2:
                    self._edge_cooldown_until = time.monotonic() + EDGE_COOLDOWN_SECONDS
                    print(
                        f"tts: edge unavailable ({self._edge_failures} consecutive errors), "
                        f"using local silero for {int(EDGE_COOLDOWN_SECONDS)}s",
                        file=sys.stderr,
                        flush=True,
                    )
        return payload

    def _write_speaking_marker(self, active: bool) -> None:
        if not self._speaking_file:
            return
        try:
            if active:
                os.makedirs(os.path.dirname(self._speaking_file), exist_ok=True)
                with open(self._speaking_file, "w", encoding="utf-8") as f:
                    f.write(f"{time.time():.3f}\n")
            elif os.path.exists(self._speaking_file):
                os.unlink(self._speaking_file)
        except OSError:
            pass

    def _synth_task(
        self, gen: int, text: str, backend: str, voice: str, fallback_voice: str, speed: float
    ) -> Optional[AudioPayload]:
        with self._state_lock:
            if gen != self._gen:
                return None
        return self._synth_fn(text, backend, voice, fallback_voice, speed)

    def enqueue(
        self,
        text: str,
        *,
        backend: str = DEFAULT_BACKEND,
        voice: str = "",
        fallback_voice: str = DEFAULT_SILERO_VOICE,
        speed: float = DEFAULT_SPEED,
        lang: str = "ru",
        raw: bool = False,
    ) -> int:
        cleaned = text.strip() if raw else clean_for_speech(text, lang=lang)
        chunks = split_sentences(cleaned)
        if not chunks:
            return 0

        with self._state_lock:
            gen = self._gen
            self._pending += len(chunks)
            for chunk in chunks:
                fut = self._synth_pool.submit(
                    self._synth_task, gen, chunk, backend, voice, fallback_voice, speed
                )
                self._queue.put(_QueueItem(gen=gen, future=fut))
        return len(chunks)

    def stop(self) -> None:
        with self._state_lock:
            self._gen += 1
            while True:
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
                if item is not None:
                    item.future.cancel()
                    self._pending = max(0, self._pending - 1)
            self._idle_cond.notify_all()
        self._player.stop()

    def status(self) -> dict:
        with self._state_lock:
            return {
                "running": True,
                "speaking": self._speaking,
                "queued": self._pending,
                "last_finished": self._last_finished,
                "backend": self._last_backend,
            }

    def wait_idle(self, timeout: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._idle_cond:
            while self._speaking or self._pending > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._idle_cond.wait(timeout=remaining)
            return True

    def shutdown(self) -> None:
        self._stop_worker.set()
        self.stop()
        self._queue.put(None)
        self._worker.join(timeout=2.0)
        self._synth_pool.shutdown(wait=False, cancel_futures=True)
        self._write_speaking_marker(False)

    def _play_loop(self) -> None:
        while not self._stop_worker.is_set():
            item = self._queue.get()
            if item is None:
                return
            try:
                with self._state_lock:
                    stale = item.gen != self._gen
                if stale:
                    item.future.cancel()
                    continue

                try:
                    payload = item.future.result()
                except Exception as err:
                    print(f"tts: synthesis error: {err}", file=sys.stderr, flush=True)
                    continue

                with self._state_lock:
                    if item.gen != self._gen or payload is None or not payload.data:
                        continue
                    self._speaking = True
                    self._last_backend = payload.backend
                    self._write_speaking_marker(True)

                try:
                    self._player.play(payload)
                except Exception as err:
                    print(f"tts: playback error: {err}", file=sys.stderr, flush=True)
                finally:
                    with self._state_lock:
                        self._speaking = False
                        self._last_finished = time.time()
                        self._write_speaking_marker(False)
            finally:
                with self._state_lock:
                    self._pending = max(0, self._pending - 1)
                    if self._pending == 0 and not self._speaking:
                        self._idle_cond.notify_all()


# --- UNIX socket server ------------------------------------------------------


def serve_loop(
    *,
    socket_path: str = SOCKET_PATH,
    controller: Optional[TTSController] = None,
    idle_seconds: int = IDLE_SECONDS,
    ready_event: Optional[threading.Event] = None,
) -> None:
    os.makedirs(os.path.dirname(socket_path), exist_ok=True)
    if os.path.exists(socket_path):
        os.unlink(socket_path)

    owns_controller = controller is None
    ctrl = controller or TTSController(
        speaking_file=SPEAKING_FILE,
        edge_timeout=float(os.environ.get("DMS_AGENT_TTS_EDGE_TIMEOUT", str(DEFAULT_EDGE_TIMEOUT))),
    )

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(socket_path)
    os.chmod(socket_path, 0o600)
    server.listen(8)
    server.settimeout(max(1.0, float(idle_seconds)))

    if ready_event is not None:
        ready_event.set()
    print(f"tts server ready on {socket_path}", file=sys.stderr, flush=True)

    try:
        while True:
            try:
                conn, _ = server.accept()
            except socket.timeout:
                st = ctrl.status()
                if st["speaking"] or st["queued"] > 0:
                    continue
                print("tts idle timeout, exiting", file=sys.stderr, flush=True)
                return

            with conn:
                conn.settimeout(15)
                try:
                    raw = conn.makefile("r", encoding="utf-8").readline()
                    req = json.loads(raw) if raw else {}
                except ValueError:
                    req = {}

                cmd = req.get("cmd", "")
                if cmd == "quit":
                    conn.sendall(b'{"ok": true}\n')
                    return
                elif cmd == "status":
                    reply = ctrl.status()
                elif cmd == "stop":
                    ctrl.stop()
                    reply = {"ok": True}
                elif cmd == "speak":
                    queued = ctrl.enqueue(
                        str(req.get("text", "")),
                        backend=str(req.get("backend") or os.environ.get("DMS_AGENT_TTS_BACKEND") or DEFAULT_BACKEND),
                        voice=str(req.get("voice") or os.environ.get("DMS_AGENT_TTS_VOICE") or ""),
                        fallback_voice=str(
                            req.get("fallback_voice")
                            or os.environ.get("DMS_AGENT_TTS_FALLBACK_VOICE")
                            or DEFAULT_SILERO_VOICE
                        ),
                        speed=float(req.get("speed") or os.environ.get("DMS_AGENT_TTS_SPEED") or DEFAULT_SPEED),
                        lang=str(req.get("lang") or os.environ.get("DMS_AGENT_TTS_LANG") or "ru"),
                        raw=bool(req.get("raw", False)),
                    )
                    if req.get("wait"):
                        ctrl.wait_idle(timeout=120.0)
                    reply = {"ok": True, "queued": queued}
                else:
                    reply = {"ok": False, "error": f"unknown command: {cmd}"}

                conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
    finally:
        server.close()
        if owns_controller:
            ctrl.shutdown()
        if os.path.exists(socket_path):
            try:
                os.unlink(socket_path)
            except OSError:
                pass


# --- stdlib client -----------------------------------------------------------


def send_request(payload: dict, *, socket_path: str = SOCKET_PATH, timeout: float = 15.0) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(socket_path)
        conn.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        line = conn.makefile("r", encoding="utf-8").readline()
        return json.loads(line) if line else {"ok": False, "error": "empty reply"}


def start_server() -> None:
    venv = _speech_venv()
    python = os.path.join(venv, "bin", "python")
    if not os.path.exists(python):
        raise RuntimeError(
            f"speech venv not found: {venv} (run install.sh or set Speech venv in plugin settings)"
        )
    os.makedirs(RUNTIME, exist_ok=True)
    log = open(LOG_PATH, "a", encoding="utf-8")
    subprocess.Popen(
        [python, os.path.abspath(__file__), "serve"],
        env=dict(os.environ),
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=log,
        start_new_session=True,
    )


def ensure_and_send(payload: dict, *, timeout: float = 15.0) -> dict:
    try:
        return send_request(payload, timeout=timeout)
    except (FileNotFoundError, ConnectionRefusedError):
        pass

    os.makedirs(RUNTIME, exist_ok=True)
    with open(LOCK_PATH, "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            return send_request(payload, timeout=timeout)
        except (FileNotFoundError, ConnectionRefusedError):
            pass
        start_server()
        deadline = time.time() + STARTUP_TIMEOUT
        while time.time() < deadline:
            time.sleep(0.2)
            try:
                return send_request(payload, timeout=timeout)
            except (FileNotFoundError, ConnectionRefusedError):
                continue
    return {"ok": False, "error": f"tts server did not start, see {LOG_PATH}"}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="tts.py", description="DMS AI Agent TTS client/server")
    sub = parser.add_subparsers(dest="cmd")

    p_speak = sub.add_parser("speak", help="Enqueue text for speech synthesis")
    p_speak.add_argument("--backend", default=os.environ.get("DMS_AGENT_TTS_BACKEND") or DEFAULT_BACKEND)
    p_speak.add_argument("--voice", default=os.environ.get("DMS_AGENT_TTS_VOICE") or "")
    p_speak.add_argument(
        "--fallback-voice", default=os.environ.get("DMS_AGENT_TTS_FALLBACK_VOICE") or DEFAULT_SILERO_VOICE
    )
    p_speak.add_argument("--speed", type=float, default=float(os.environ.get("DMS_AGENT_TTS_SPEED") or DEFAULT_SPEED))
    p_speak.add_argument("--lang", default=os.environ.get("DMS_AGENT_TTS_LANG") or "ru")
    p_speak.add_argument("--raw", action="store_true", help="Skip Markdown cleanup")
    p_speak.add_argument("--wait", action="store_true", help="Wait until playback finishes")
    p_speak.add_argument("text", nargs="*", help="Text to speak, or '-' to read from stdin")

    sub.add_parser("stop", help="Interrupt current speech and clear queue")
    sub.add_parser("status", help="Query server speaking state")
    sub.add_parser("voices", help="List available Piper and Edge voices")
    sub.add_parser("serve", help="Run the background UNIX-socket TTS daemon")
    sub.add_parser("quit", help="Stop the background daemon")

    args = parser.parse_args(argv)
    if args.cmd == "serve":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        serve_loop()
        return 0

    if args.cmd == "voices":
        out = {
            "silero": SILERO_VOICES,
            "silero_installed": silero_available(),
            "piper": list_piper_voices(),
            "edge": EDGE_VOICES,
            "voices_dir": _voices_dir(),
        }
        print(json.dumps(out, ensure_ascii=False))
        return 0

    if args.cmd == "status":
        try:
            res = send_request({"cmd": "status"}, timeout=3.0)
        except OSError:
            res = {"running": False, "speaking": False, "queued": 0, "last_finished": 0.0}
        print(json.dumps(res, ensure_ascii=False))
        return 0

    if args.cmd == "stop":
        try:
            res = send_request({"cmd": "stop"}, timeout=3.0)
        except OSError:
            res = {"ok": True, "running": False}
        print(json.dumps(res, ensure_ascii=False))
        return 0

    if args.cmd == "quit":
        try:
            res = send_request({"cmd": "quit"}, timeout=3.0)
        except OSError:
            res = {"ok": True, "running": False}
        print(json.dumps(res, ensure_ascii=False))
        return 0

    if args.cmd == "speak":
        if args.text == ["-"] or (not args.text and not sys.stdin.isatty()):
            text = sys.stdin.read()
        else:
            text = " ".join(args.text)
        if not text.strip():
            print(json.dumps({"ok": True, "queued": 0}))
            return 0
        payload = {
            "cmd": "speak",
            "text": text,
            "backend": args.backend,
            "voice": args.voice,
            "fallback_voice": args.fallback_voice,
            "speed": args.speed,
            "lang": args.lang,
            "raw": args.raw,
            "wait": args.wait,
        }
        try:
            res = ensure_and_send(payload, timeout=130.0 if args.wait else 15.0)
        except Exception as err:
            res = {"ok": False, "error": str(err)}
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
