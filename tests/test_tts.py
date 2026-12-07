"""Contract tests for tts.py (Milestone 1, Step 1.1 — TDD)."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import tts  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Markdown cleanup for speech
# ---------------------------------------------------------------------------


class TestCleanForSpeech:
    def test_empty_and_whitespace(self):
        assert tts.clean_for_speech("") == ""
        assert tts.clean_for_speech("   \n\t  ") == ""

    def test_fenced_code_block_replaced_with_localized_notice(self):
        md = "Вот решение:\n```python\nprint('hello')\n```\nГотово."
        ru = tts.clean_for_speech(md, lang="ru")
        assert "print" not in ru
        assert "```" not in ru
        assert "Код показан в чате." in ru
        assert "Вот решение:" in ru and "Готово." in ru

        en = tts.clean_for_speech("Here:\n```bash\nls -la\n```\nDone.", lang="en")
        assert "ls -la" not in en
        assert "Code is in the chat." in en

    def test_empty_fenced_code_block_omitted(self):
        md = "Начало.\n```\n   \n```\nКонец."
        res = tts.clean_for_speech(md, lang="ru")
        assert "Код показан в чате" not in res
        assert "Начало." in res and "Конец." in res

    def test_inline_code_keeps_content_without_backticks(self):
        res = tts.clean_for_speech("Запусти `pytest -q` и проверь `tts.py`.")
        assert "`" not in res
        assert "pytest -q" in res
        assert "tts.py" in res

    def test_links_images_and_bare_urls(self):
        md = (
            "Открой [документацию](https://example.com/docs?a=1) "
            "и посмотри ![скрин](file:///tmp/shot.png) на https://foo.bar/baz."
        )
        res = tts.clean_for_speech(md)
        assert "документацию" in res
        assert "https://" not in res
        assert "file://" not in res
        assert "скрин" not in res

    def test_headings_formatting_and_no_spoken_markup_symbols(self):
        md = (
            "## Итоги проверки\n"
            "- **Все тесты** прошли *успешно* для `my_func_name` и plain_snake_var.\n"
            "> _Важная_ ~~старая~~ заметка.\n"
            "---\n"
        )
        res = tts.clean_for_speech(md)
        for forbidden in ("#", "*", "~", "`", "_", "|", "/", "\\"):
            assert forbidden not in res
        assert "---" not in res
        assert "Итоги проверки." in res
        assert "Все тесты" in res
        assert "успешно" in res
        assert "my func name" in res
        assert "plain snake var" in res
        assert "Важная" in res
        assert "старая" in res

    def test_unpaired_markdown_and_paths_never_leak_symbols_to_tts(self):
        # Streaming chunks can split across **bold**, *italic*, paths or #tags;
        # Piper/espeak-ng reads raw symbols aloud as "звёздочка", "слеш", "решётка".
        chunk = (
            "Сначала **сделай шаг 1 в файле /home/racer/work/tts.py "
            "(#42, режим Allow / Deny) и проверь `unclosed_code *тест* [x] {ok} | pipe."
        )
        res = tts.clean_for_speech(chunk, lang="ru")
        for sym in ("*", "/", "\\", "#", "`", "~", "|", "_", "[", "]", "{", "}", "<", ">", "^"):
            assert sym not in res, f"Forbidden symbol {sym!r} leaked into: {res!r}"
        assert "сделай шаг 1" in res
        assert "Allow" in res and "Deny" in res

    def test_markdown_table_stripped_of_pipes_and_rules(self):
        md = "| Движок | Время |\n|---|---:|\n| Piper | 200 мс |\n| Edge | 1 с |"
        res = tts.clean_for_speech(md)
        assert "|" not in res
        assert "---" not in res
        assert "Piper" in res
        assert "200 мс" in res


# ---------------------------------------------------------------------------
# 2. Sentence splitting
# ---------------------------------------------------------------------------


class TestSplitSentences:
    def test_empty(self):
        assert tts.split_sentences("") == []
        assert tts.split_sentences("   ") == []

    def test_short_single_sentence_kept(self):
        assert tts.split_sentences("Готово.") == ["Готово."]

    def test_splits_long_sentences(self):
        text = (
            "Сборка проекта завершилась успешно без единого предупреждения. "
            "Все сорок два автотеста прошли за одну секунду! "
            "Переходим к следующему этапу?"
        )
        parts = tts.split_sentences(text, min_len=25)
        assert len(parts) == 3
        assert parts[0].startswith("Сборка проекта")
        assert parts[1].startswith("Все сорок два")
        assert parts[2].startswith("Переходим")

    def test_merges_short_chunks_with_neighbors(self):
        text = "Да. Сборка прошла успешно и все тесты зелёные. Ок."
        parts = tts.split_sentences(text, min_len=25)
        assert len(parts) == 1
        assert parts[0] == "Да. Сборка прошла успешно и все тесты зелёные. Ок."

    def test_does_not_split_decimals_versions_or_filenames(self):
        text = (
            "Версия v0.7.1 в файле tts.py ждёт 1.5 секунды тишины перед остановкой. "
            "Следующее предложение начинается здесь и достаточно длинное."
        )
        parts = tts.split_sentences(text, min_len=25)
        assert len(parts) == 2
        assert "v0.7.1" in parts[0]
        assert "tts.py" in parts[0]
        assert "1.5 секунды" in parts[0]


# ---------------------------------------------------------------------------
# 3. Speed helpers & voice discovery
# ---------------------------------------------------------------------------


class TestSpeedAndVoices:
    def test_speed_to_edge_rate(self):
        assert tts.speed_to_edge_rate(1.0) == "+0%"
        assert tts.speed_to_edge_rate(1.10) == "+10%"
        assert tts.speed_to_edge_rate(0.85) == "-15%"
        assert tts.speed_to_edge_rate(0.1) == "-50%"
        assert tts.speed_to_edge_rate(3.5) == "+100%"

    def test_speed_to_piper_length_scale(self):
        assert tts.speed_to_piper_length_scale(1.0) == pytest.approx(1.0)
        assert tts.speed_to_piper_length_scale(1.10) == pytest.approx(1.0 / 1.10, rel=1e-3)
        assert tts.speed_to_piper_length_scale(0.2) == pytest.approx(2.0)
        assert tts.speed_to_piper_length_scale(5.0) == pytest.approx(0.5)

    def test_list_piper_voices_requires_onnx_and_json(self, tmp_path):
        (tmp_path / "ru_RU-ruslan-medium.onnx").write_bytes(b"fake")
        (tmp_path / "ru_RU-ruslan-medium.onnx.json").write_text("{}")
        (tmp_path / "ru_RU-dmitri-medium.onnx").write_bytes(b"fake")
        (tmp_path / "ru_RU-dmitri-medium.onnx.json").write_text("{}")
        # Orphaned .onnx without .json must be ignored
        (tmp_path / "broken.onnx").write_bytes(b"fake")
        # Random file must be ignored
        (tmp_path / "readme.txt").write_text("hi")

        voices = tts.list_piper_voices(str(tmp_path))
        assert voices == ["ru_RU-dmitri-medium", "ru_RU-ruslan-medium"]


class TestSileroNormalization:
    def test_numbers_decimals_and_percents_converted_to_russian_words(self):
        res = tts.prepare_for_silero_ru("Все 42 теста прошли за 1.5 секунды на 100%, осталось 0 ошибок.")
        assert not any(ch.isdigit() for ch in res)
        assert "сорок два" in res
        assert "сто процентов" in res
        assert "ноль" in res
        assert "одна целая пять десятых" in res

    def test_negative_and_thousands_converted(self):
        res = tts.prepare_for_silero_ru("Пауза 1500 мс, температура -10 градусов.")
        assert not any(ch.isdigit() for ch in res)
        assert "одна тысяча пятьсот" in res
        assert "минус десять" in res

    def test_it_terms_and_unknown_latin_transliterated_to_cyrillic(self):
        res = tts.prepare_for_silero_ru("Провайдер Antigravity, Docker, Linux и Gemini работают через API.")
        assert not any("a" <= ch.lower() <= "z" for ch in res)
        assert "антигравити" in res
        assert "докер" in res
        assert "линукс" in res
        assert "джемини" in res
        assert "апи" in res

    def test_unknown_english_word_and_acronym_transliterated(self):
        res = tts.prepare_for_silero_ru("Запустил CheckShop через OS.")
        assert not any("a" <= ch.lower() <= "z" for ch in res)
        assert "чекшоп" in res

    def test_speed_to_silero_rate(self):
        assert tts.speed_to_silero_rate(1.0) == "100%"
        assert tts.speed_to_silero_rate(1.15) == "115%"
        assert tts.speed_to_silero_rate(0.85) == "85%"
        assert tts.speed_to_silero_rate(0.2) == "50%"
        assert tts.speed_to_silero_rate(3.0) == "200%"


# ---------------------------------------------------------------------------
# 4. Edge -> Silero -> Piper auto-fallback
# ---------------------------------------------------------------------------


class TestFallbackSynthesis:
    def test_edge_success_does_not_call_piper(self):
        calls = []

        def fake_edge(text, voice, speed, timeout):
            calls.append(("edge", text, voice, speed))
            return tts.AudioPayload(fmt="mp3", data=b"MP3BYTES", backend="edge")

        def fake_piper(text, voice, speed):
            calls.append(("piper", text, voice, speed))
            return tts.AudioPayload(fmt="pcm", data=b"PCMBYTES", sample_rate=22050, backend="piper")

        payload = tts.synthesize_with_fallback(
            "Привет",
            backend="edge",
            voice="ru-RU-DmitryNeural",
            fallback_voice="ru_RU-ruslan-medium",
            speed=1.10,
            edge_timeout=1.0,
            edge_fn=fake_edge,
            piper_fn=fake_piper,
        )
        assert payload.backend == "edge"
        assert payload.data == b"MP3BYTES"
        assert len(calls) == 1 and calls[0][0] == "edge"

    def test_edge_error_falls_back_to_silero_then_piper(self):
        calls = []

        def failing_edge(text, voice, speed, timeout):
            calls.append(("edge", voice))
            raise RuntimeError("ConnectionClosedBeforeAudio 1006")

        def fake_silero(text, voice, speed):
            calls.append(("silero", voice, speed))
            return tts.AudioPayload(fmt="pcm", data=b"SILERO_OK", sample_rate=48000, backend="silero")

        def fake_piper(text, voice, speed):
            calls.append(("piper", voice, speed))
            return tts.AudioPayload(fmt="pcm", data=b"PIPER_OK", sample_rate=22050, backend="piper")

        payload = tts.synthesize_with_fallback(
            "Привет",
            backend="edge",
            voice="ru-RU-DmitryNeural",
            fallback_voice="eugene",
            fallback_piper_voice="ru_RU-ruslan-medium",
            speed=1.00,
            edge_timeout=1.0,
            edge_fn=failing_edge,
            silero_fn=fake_silero,
            piper_fn=fake_piper,
        )
        assert payload.backend == "silero"
        assert payload.data == b"SILERO_OK"
        assert calls == [("edge", "ru-RU-DmitryNeural"), ("silero", "eugene", 1.00)]

    def test_edge_and_silero_errors_fall_back_to_piper(self):
        calls = []

        def failing_edge(text, voice, speed, timeout):
            calls.append(("edge", voice))
            raise RuntimeError("network down")

        def failing_silero(text, voice, speed):
            calls.append(("silero", voice))
            raise FileNotFoundError("v5_6_ru.pt missing")

        def fake_piper(text, voice, speed):
            calls.append(("piper", voice, speed))
            return tts.AudioPayload(fmt="pcm", data=b"PIPER_OK", sample_rate=22050, backend="piper")

        payload = tts.synthesize_with_fallback(
            "Привет",
            backend="edge",
            voice="ru-RU-DmitryNeural",
            fallback_voice="eugene",
            fallback_piper_voice="ru_RU-ruslan-medium",
            speed=1.00,
            edge_timeout=1.0,
            edge_fn=failing_edge,
            silero_fn=failing_silero,
            piper_fn=fake_piper,
        )
        assert payload.backend == "piper"
        assert payload.data == b"PIPER_OK"
        assert calls == [
            ("edge", "ru-RU-DmitryNeural"),
            ("silero", "eugene"),
            ("piper", "ru_RU-ruslan-medium", 1.00),
        ]

    def test_silero_backend_falls_back_to_piper_if_missing(self):
        def failing_silero(text, voice, speed):
            raise FileNotFoundError("no silero model")

        def fake_piper(text, voice, speed):
            return tts.AudioPayload(fmt="pcm", data=b"PIPER_BACKUP", sample_rate=22050, backend="piper")

        payload = tts.synthesize_with_fallback(
            "Привет",
            backend="silero",
            voice="eugene",
            fallback_piper_voice="ru_RU-ruslan-medium",
            speed=1.00,
            silero_fn=failing_silero,
            piper_fn=fake_piper,
        )
        assert payload.backend == "piper"
        assert payload.data == b"PIPER_BACKUP"

    def test_silero_backend_never_calls_edge_or_piper_when_ok(self):
        def explode(*args, **kwargs):
            raise AssertionError("must not be called")

        def fake_silero(text, voice, speed):
            return tts.AudioPayload(fmt="pcm", data=b"SILERO_PRIMARY", sample_rate=48000, backend="silero")

        payload = tts.synthesize_with_fallback(
            "Тест",
            backend="silero",
            voice="xenia",
            speed=1.00,
            edge_fn=explode,
            silero_fn=fake_silero,
            piper_fn=explode,
        )
        assert payload.backend == "silero"
        assert payload.data == b"SILERO_PRIMARY"

    def test_edge_timeout_falls_back_to_silero(self):
        def slow_edge(text, voice, speed, timeout):
            raise TimeoutError("edge timed out")

        def fake_silero(text, voice, speed):
            return tts.AudioPayload(fmt="pcm", data=b"FALLBACK", sample_rate=48000, backend="silero")

        payload = tts.synthesize_with_fallback(
            "Привет",
            backend="edge",
            voice="ru-RU-DmitryNeural",
            fallback_voice="eugene",
            speed=1.00,
            edge_timeout=0.05,
            edge_fn=slow_edge,
            silero_fn=fake_silero,
        )
        assert payload.backend == "silero"
        assert payload.data == b"FALLBACK"

    def test_edge_empty_audio_falls_back_to_silero(self):
        def empty_edge(text, voice, speed, timeout):
            return tts.AudioPayload(fmt="mp3", data=b"", backend="edge")

        def fake_silero(text, voice, speed):
            return tts.AudioPayload(fmt="pcm", data=b"SILERO_AUDIO", sample_rate=48000, backend="silero")

        payload = tts.synthesize_with_fallback(
            "Привет",
            backend="edge",
            voice="ru-RU-DmitryNeural",
            fallback_voice="eugene",
            speed=1.00,
            edge_timeout=1.0,
            edge_fn=empty_edge,
            silero_fn=fake_silero,
        )
        assert payload.backend == "silero"
        assert payload.data == b"SILERO_AUDIO"

    def test_piper_backend_never_calls_edge(self):
        def explode_edge(*args, **kwargs):
            raise AssertionError("edge must not be called when backend=piper")

        def fake_piper(text, voice, speed):
            return tts.AudioPayload(fmt="pcm", data=b"LOCAL", sample_rate=22050, backend="piper")

        payload = tts.synthesize_with_fallback(
            "Тест",
            backend="piper",
            voice="ru_RU-ruslan-medium",
            fallback_voice="ru_RU-ruslan-medium",
            speed=1.10,
            edge_timeout=1.0,
            edge_fn=explode_edge,
            piper_fn=fake_piper,
        )
        assert payload.backend == "piper"
        assert payload.data == b"LOCAL"


# ---------------------------------------------------------------------------
# 5. Controller: pipelining, stop (barge-in), status
# ---------------------------------------------------------------------------


class FakePlayer:
    """Controllable in-memory audio player for deterministic concurrency tests."""

    def __init__(self, block_on_first: bool = False):
        self.played: list[bytes] = []
        self.stop_calls = 0
        self.first_started = threading.Event()
        self.release_first = threading.Event()
        self._block_on_first = block_on_first
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    def play(self, payload: tts.AudioPayload) -> None:
        self._cancel.clear()
        with self._lock:
            is_first = len(self.played) == 0
            self.played.append(payload.data)
        if is_first:
            self.first_started.set()
            if self._block_on_first:
                # Wait until released or stopped
                while not self.release_first.is_set() and not self._cancel.is_set():
                    time.sleep(0.01)

    def stop(self) -> None:
        self.stop_calls += 1
        self._cancel.set()
        self.release_first.set()


class TestTTSController:
    def test_pipelining_prefetches_next_chunk_during_playback(self):
        player = FakePlayer(block_on_first=True)
        second_synthed = threading.Event()
        synth_order: list[str] = []

        def fake_synth(text, backend, voice, fallback_voice, speed):
            synth_order.append(text)
            if len(synth_order) == 2:
                second_synthed.set()
            return tts.AudioPayload(fmt="pcm", data=text.encode("utf-8"), sample_rate=22050, backend="piper")

        ctrl = tts.TTSController(synth_fn=fake_synth, player=player)
        try:
            ctrl.enqueue(
                "Первое достаточно длинное предложение для озвучки. "
                "Второе достаточно длинное предложение для предзагрузки.",
                backend="piper",
                voice="ru_RU-ruslan-medium",
                fallback_voice="ru_RU-ruslan-medium",
                speed=1.10,
                lang="ru",
            )
            assert player.first_started.wait(timeout=2.0), "First chunk did not start playing"
            assert ctrl.status()["speaking"] is True
            # While chunk 1 is still playing, chunk 2 must already be synthesized!
            assert second_synthed.wait(timeout=2.0), "Second chunk was not prefetched during chunk 1 playback"

            player.release_first.set()
            assert ctrl.wait_idle(timeout=2.0)
            assert len(player.played) == 2
            assert ctrl.status()["speaking"] is False
            assert ctrl.status()["last_finished"] > 0
        finally:
            ctrl.shutdown()

    def test_stop_cancels_playback_and_clears_queue(self):
        player = FakePlayer(block_on_first=True)

        def fake_synth(text, backend, voice, fallback_voice, speed):
            return tts.AudioPayload(fmt="pcm", data=text.encode("utf-8"), sample_rate=22050, backend="piper")

        ctrl = tts.TTSController(synth_fn=fake_synth, player=player)
        try:
            ctrl.enqueue(
                "Первое предложение достаточно длинное для очереди. "
                "Второе предложение которое не должно проиграться. "
                "Третье предложение которое тоже не должно проиграться.",
                backend="piper",
                voice="ru_RU-ruslan-medium",
                fallback_voice="ru_RU-ruslan-medium",
                speed=1.10,
                lang="ru",
            )
            assert player.first_started.wait(timeout=2.0)
            ctrl.stop()
            assert ctrl.wait_idle(timeout=2.0)
            assert player.stop_calls >= 1
            assert len(player.played) == 1
            assert ctrl.status()["speaking"] is False
            assert ctrl.status()["queued"] == 0

            # Subsequent speech after stop must work normally
            player._block_on_first = False
            ctrl.enqueue("Новая фраза после отмены.", backend="piper", voice="ru_RU-ruslan-medium",
                         fallback_voice="ru_RU-ruslan-medium", speed=1.10, lang="ru")
            assert ctrl.wait_idle(timeout=2.0)
            assert len(player.played) == 2
            assert "Новая фраза".encode("utf-8") in player.played[1]
        finally:
            ctrl.shutdown()


# ---------------------------------------------------------------------------
# 6. UNIX socket server/client protocol
# ---------------------------------------------------------------------------


class TestSocketProtocol:
    def test_speak_status_stop_quit_over_unix_socket(self, tmp_path):
        sock_path = str(tmp_path / "test-tts.sock")
        player = FakePlayer(block_on_first=True)

        def fake_synth(text, backend, voice, fallback_voice, speed):
            return tts.AudioPayload(fmt="pcm", data=text.encode("utf-8"), sample_rate=22050, backend="piper")

        ctrl = tts.TTSController(synth_fn=fake_synth, player=player)
        ready = threading.Event()
        server_thread = threading.Thread(
            target=tts.serve_loop,
            kwargs={"socket_path": sock_path, "controller": ctrl, "idle_seconds": 10, "ready_event": ready},
            daemon=True,
        )
        server_thread.start()
        assert ready.wait(timeout=2.0)

        try:
            # 1. Initial status
            st = tts.send_request({"cmd": "status"}, socket_path=sock_path)
            assert st["running"] is True
            assert st["speaking"] is False

            # 2. Enqueue speech (non-blocking)
            res = tts.send_request(
                {
                    "cmd": "speak",
                    "text": "Первое длинное предложение на сокете. Второе длинное предложение на сокете.",
                    "backend": "piper",
                    "voice": "ru_RU-ruslan-medium",
                    "speed": 1.10,
                    "lang": "ru",
                },
                socket_path=sock_path,
            )
            assert res["ok"] is True
            assert res["queued"] == 2
            assert player.first_started.wait(timeout=2.0)

            st_busy = tts.send_request({"cmd": "status"}, socket_path=sock_path)
            assert st_busy["speaking"] is True

            # 3. Stop immediately via socket
            stop_res = tts.send_request({"cmd": "stop"}, socket_path=sock_path)
            assert stop_res["ok"] is True
            assert ctrl.wait_idle(timeout=2.0)
            assert len(player.played) == 1

            # 4. Quit cleanly
            quit_res = tts.send_request({"cmd": "quit"}, socket_path=sock_path)
            assert quit_res["ok"] is True
            server_thread.join(timeout=2.0)
            assert not server_thread.is_alive()
            assert not os.path.exists(sock_path)
        finally:
            ctrl.shutdown()
