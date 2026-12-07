"""Contract tests for tts_stream.js (streaming sentence extraction for QML)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

TTS_STREAM = Path(__file__).resolve().parents[1] / "tts_stream.js"


def run_js(snippet: str):
    src = TTS_STREAM.read_text(encoding="utf-8")
    # Strip QML pragma so Node can evaluate it directly.
    src = src.replace(".pragma library", "")
    script = src + "\n" + snippet
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def test_streams_completed_sentences_and_flushes_tail():
    out = run_js("""
const buf = createBuffer(25);
const a = buf.push("Сборка проекта завершилась успешно без ошибок. Вторая ");
const b = buf.push("часть ответа ещё дописывается.");
const c = buf.flush("Сборка проекта завершилась успешно без ошибок. Вторая часть ответа ещё дописывается.");
console.log(JSON.stringify({ a, b, c }));
""")
    assert out["a"] == ["Сборка проекта завершилась успешно без ошибок."]
    assert out["b"] == []
    assert out["c"] == ["Вторая часть ответа ещё дописывается."]


def test_holds_open_code_fence_until_closed():
    out = run_js("""
const buf = createBuffer(25);
const a = buf.push("Вот пример кода:\\n```python\\nprint('Привет. Мир!')\\n");
const b = buf.push("x = 1\\n```\\nГотово, всё работает отлично.");
const c = buf.flush("");
console.log(JSON.stringify({ a, b, c }));
""")
    assert out["a"] == []
    assert len(out["b"]) >= 1 or len(out["c"]) >= 1
    combined = " ".join(out["a"] + out["b"] + out["c"])
    assert "```python" in combined and "Готово, всё работает отлично." in combined


def test_non_streaming_provider_flushes_final_text_once():
    out = run_js("""
const buf = createBuffer(25);
const c = buf.flush("Ответ пришёл целиком только в финальном событии.");
const d = buf.flush("Ответ пришёл целиком только в финальном событии.");
console.log(JSON.stringify({ c, d }));
""")
    assert out["c"] == ["Ответ пришёл целиком только в финальном событии."]
    assert out["d"] == []


def test_flush_does_not_repeat_already_spoken_stream():
    out = run_js("""
const buf = createBuffer(25);
const a = buf.push("Первое длинное предложение уже ушло на озвучку. Второе длинное предложение тоже ушло. ");
const c = buf.flush("Первое длинное предложение уже ушло на озвучку. Второе длинное предложение тоже ушло.");
console.log(JSON.stringify({ a, c }));
""")
    assert len(out["a"]) >= 1
    assert out["c"] == []
