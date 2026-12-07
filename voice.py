#!/usr/bin/env python3
"""Speech-to-text for DMS Agent's mic button, via local faster-whisper.

    voice.py transcribe <file.wav>              print {"text": ...} or {"error": ...} as JSON
    voice.py record-utterance <file.wav> [opts] record mic until silence (auto-stop), print JSON
    voice.py serve                              run the model server (started on demand)
    voice.py stop                               ask a running server to exit (frees the model memory)

Loading the model takes seconds, so it is kept in a small background server
that listens on a UNIX socket and exits on its own after IDLE_SECONDS without
requests. `transcribe` is the client: it starts the server when it is not
running and waits until the model is loaded. The client needs only the
standard library; the server runs in the whisper venv (install.sh creates it).

Configuration comes from the plugin settings via environment variables:
    DMS_AGENT_WHISPER_VENV    venv with faster-whisper
    DMS_AGENT_WHISPER_MODEL   "auto" (GPU: large-v3-turbo, CPU: small) or a model name
    DMS_AGENT_WHISPER_LANG    "auto" or a language code such as "en", "ru"
"""

import argparse
import array
import fcntl
import json
import math
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import wave

DEFAULT_VENV = "~/.local/share/dms-ai-agent/whisper-venv"
VENV = os.path.expanduser(os.environ.get("DMS_AGENT_WHISPER_VENV") or DEFAULT_VENV)
MODEL = os.environ.get("DMS_AGENT_WHISPER_MODEL") or "auto"
LANGUAGE = os.environ.get("DMS_AGENT_WHISPER_LANG") or "auto"
# Model picked for "auto": the large one is only fast enough on a GPU.
AUTO_GPU_MODEL = "large-v3-turbo"
AUTO_CPU_MODEL = "small"
IDLE_SECONDS = int(os.environ.get("DMS_AGENT_WHISPER_IDLE", "600"))
STARTUP_TIMEOUT = 90

RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/dms-agent-{os.getuid()}"
SOCKET_PATH = os.path.join(RUNTIME, "dms-agent-voice.sock")
LOCK_PATH = os.path.join(RUNTIME, "dms-agent-voice.lock")
LOG_PATH = os.path.join(RUNTIME, "dms-agent-voice.log")


def cuda_env():
    """The venv carries cuBLAS/cuDNN as pip packages; the loader only reads
    LD_LIBRARY_PATH at process start, so it is set for the server process."""
    env = dict(os.environ)
    nvidia = os.path.join(VENV, "lib", f"python{sys.version_info.major}.{sys.version_info.minor}", "site-packages", "nvidia")
    if not os.path.isdir(nvidia):
        # The venv may use a different Python than the one running the client.
        lib = os.path.join(VENV, "lib")
        for name in sorted(os.listdir(lib)) if os.path.isdir(lib) else []:
            candidate = os.path.join(lib, name, "site-packages", "nvidia")
            if os.path.isdir(candidate):
                nvidia = candidate
                break
    paths = [os.path.join(nvidia, pkg, "lib") for pkg in ("cublas", "cudnn")]
    env["LD_LIBRARY_PATH"] = ":".join(paths + [env.get("LD_LIBRARY_PATH", "")]).rstrip(":")
    return env


# --- server -------------------------------------------------------------------

def load_model(spec):
    from faster_whisper import WhisperModel
    try:
        name = AUTO_GPU_MODEL if spec == "auto" else spec
        return WhisperModel(name, device="cuda", compute_type="float16"), name
    except Exception as error:  # no GPU / CUDA libs: slower, but still works
        print(f"CUDA unavailable ({error}), falling back to CPU", file=sys.stderr, flush=True)
        name = AUTO_CPU_MODEL if spec == "auto" else spec
        return WhisperModel(name, device="cpu", compute_type="int8"), name


def serve():
    # MODEL is the setting this server was started with ("auto" or a name):
    # a request with another setting makes it step aside for a new server.
    model, loaded = load_model(MODEL)

    if os.path.exists(SOCKET_PATH):
        os.unlink(SOCKET_PATH)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(SOCKET_PATH)
    server.listen(4)
    server.settimeout(IDLE_SECONDS)
    print(f"ready: {loaded} (setting: {MODEL})", file=sys.stderr, flush=True)

    try:
        while True:
            try:
                conn, _ = server.accept()
            except socket.timeout:
                print("idle timeout, exiting", file=sys.stderr, flush=True)
                return
            with conn:
                conn.settimeout(10)
                try:
                    request = json.loads(conn.makefile("r", encoding="utf-8").readline())
                except ValueError:
                    request = {}
                if request.get("quit"):
                    conn.sendall(b'{"ok": true}\n')
                    print("stop requested, exiting", file=sys.stderr, flush=True)
                    return
                if request.get("model", MODEL) != MODEL:
                    conn.sendall(b'{"restart": true}\n')
                    print("model setting changed, exiting", file=sys.stderr, flush=True)
                    return
                result = transcribe_file(model, request.get("path", ""), request.get("language", "auto"))
                conn.sendall((json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))
    finally:
        server.close()
        if os.path.exists(SOCKET_PATH):
            os.unlink(SOCKET_PATH)


def transcribe_file(model, path, language):
    if not path or not os.path.isfile(path):
        return {"error": f"no audio file: {path}"}
    try:
        segments, _ = model.transcribe(
            path,
            language=None if language in ("", "auto") else language,
            vad_filter=True,
            beam_size=5,
            condition_on_previous_text=False,
        )
        text = " ".join(segment.text.strip() for segment in segments).strip()
        return {"text": text}
    except Exception as error:
        return {"error": str(error)}


# --- client -------------------------------------------------------------------

class ServerRestarting(Exception):
    """The running server was started with another model setting and quit."""


def ask_server(path, timeout):
    request = {"path": path, "model": MODEL, "language": LANGUAGE}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(SOCKET_PATH)
        conn.sendall((json.dumps(request) + "\n").encode("utf-8"))
        reply = json.loads(conn.makefile("r", encoding="utf-8").readline())
    if reply.get("restart"):
        raise ServerRestarting()
    return reply


def stop_server():
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(5)
            conn.connect(SOCKET_PATH)
            conn.sendall(b'{"quit": true}\n')
            conn.makefile("r", encoding="utf-8").readline()
    except OSError:
        pass  # not running


def start_server():
    python = os.path.join(VENV, "bin", "python")
    if not os.path.exists(python):
        raise RuntimeError(f"whisper venv not found: {VENV} (run install.sh or set the path in plugin settings)")
    log = open(LOG_PATH, "a")
    subprocess.Popen(
        [python, os.path.abspath(__file__), "serve"],
        env=cuda_env(), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
        start_new_session=True,
    )


def transcribe(path):
    path = os.path.abspath(path)
    try:
        return ask_server(path, timeout=120)
    except (FileNotFoundError, ConnectionRefusedError):
        pass
    except ServerRestarting:
        # Old server is on its way out; give it a moment to remove the socket.
        for _ in range(20):
            if not os.path.exists(SOCKET_PATH):
                break
            time.sleep(0.1)

    # Server is not running. The lock keeps two clicks from starting two servers.
    os.makedirs(RUNTIME, exist_ok=True)
    with open(LOCK_PATH, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            return ask_server(path, timeout=120)
        except (FileNotFoundError, ConnectionRefusedError, ServerRestarting):
            pass
        start_server()
        deadline = time.time() + STARTUP_TIMEOUT
        while time.time() < deadline:
            time.sleep(0.3)
            try:
                return ask_server(path, timeout=120)
            except (FileNotFoundError, ConnectionRefusedError):
                continue
    return {"error": f"speech server did not start, see {LOG_PATH}"}


# --- silence-based utterance recorder (auto-stop) -----------------------------

VAD_SAMPLE_RATE = 16000
VAD_CHANNELS = 1
VAD_SAMPLE_WIDTH = 2  # s16le
VAD_CHUNK_MS = 50


def pcm_rms(chunk_bytes):
    """Compute AC root-mean-square amplitude (0..32768) with DC offset removed."""
    usable = len(chunk_bytes) - (len(chunk_bytes) % 2)
    if usable <= 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(chunk_bytes[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    n = len(samples)
    mean = sum(samples) / n
    total_sq = sum((s - mean) * (s - mean) for s in samples)
    return math.sqrt(total_sq / n)


def _read_exact(stream, size):
    buf = bytearray()
    while len(buf) < size:
        piece = stream.read(size - len(buf))
        if not piece:
            break
        buf.extend(piece)
    return bytes(buf)


def record_pcm_until_silence(
    stream,
    out_wav_path,
    *,
    silence_ms=1500,
    startup_ms=5000,
    max_ms=60000,
    calib_ms=250,
    min_threshold=280.0,
    noise_multiplier=2.0,
    speech_confirm_ms=150,
    fixed_threshold=0.0,
    cancel_event=None,
    sample_rate=VAD_SAMPLE_RATE,
    chunk_ms=VAD_CHUNK_MS,
):
    """Read raw 16 kHz mono s16le PCM from stream until speech ends with silence."""
    chunk_bytes = int(sample_rate * chunk_ms / 1000) * VAD_SAMPLE_WIDTH
    frames = bytearray()
    calib_values = []
    has_fixed = bool(fixed_threshold and fixed_threshold > 0)
    ambient = 0.0
    threshold = float(fixed_threshold) if has_fixed else float(min_threshold)
    calibrated = has_fixed

    total_ms = 0
    speech_detected = False
    active_speech_ms = 0
    trailing_silence_ms = 0
    peak_rms = 0.0
    loud_start_ms = 0
    reason = "eof"

    while total_ms < max_ms:
        if cancel_event is not None and cancel_event.is_set():
            reason = "cancelled"
            break

        chunk = _read_exact(stream, chunk_bytes)
        if not chunk:
            reason = "cancelled" if (cancel_event is not None and cancel_event.is_set()) else "eof"
            break

        frames.extend(chunk)
        actual_ms = int(round((len(chunk) / VAD_SAMPLE_WIDTH) * 1000.0 / sample_rate))
        total_ms += actual_ms
        rms = pcm_rms(chunk)
        if rms > peak_rms:
            peak_rms = rms

        if not calibrated:
            calib_values.append(rms)
            if rms >= min_threshold:
                loud_start_ms += actual_ms
            if total_ms >= calib_ms:
                sorted_c = sorted(calib_values)
                ambient = sorted_c[len(sorted_c) // 2] if sorted_c else 0.0
                calib_high = sorted_c[-1] if sorted_c else 0.0
                threshold = max(
                    float(min_threshold),
                    ambient * float(noise_multiplier),
                    calib_high * 1.35,
                )
                calibrated = True
            # Still calibrating: never count ambient room noise as speech yet.
            continue

        if not has_fixed:
            if ambient > 0.0 and rms < ambient * 0.55:
                # Sharp drop well below the initial floor means the user started
                # speaking immediately during calibration; drop ambient fast and
                # mark the loud start as confirmed speech.
                ambient = ambient * 0.35 + rms * 0.65
                threshold = max(float(min_threshold), ambient * float(noise_multiplier))
                if not speech_detected and loud_start_ms >= speech_confirm_ms and peak_rms >= threshold * 1.8:
                    speech_detected = True
            elif not speech_detected and rms < threshold:
                # Slowly track steady mic noise / AGC drift while waiting for speech.
                ambient = ambient * 0.88 + rms * 0.12
                threshold = max(float(min_threshold), ambient * float(noise_multiplier))

        if rms >= threshold:
            active_speech_ms += actual_ms
            trailing_silence_ms = 0
            if active_speech_ms >= speech_confirm_ms:
                speech_detected = True
        else:
            if not speech_detected:
                active_speech_ms = 0
            else:
                trailing_silence_ms += actual_ms

        if speech_detected and trailing_silence_ms >= silence_ms:
            reason = "silence"
            break
        if not speech_detected and total_ms >= startup_ms:
            reason = "no_speech"
            break
    else:
        reason = "max_duration"

    # Stream ended (EOF, max_duration, or manual Stop/cancel) while continuous
    # loud speech was active right from 0 ms without a trailing silence drop.
    if (
        reason in ("eof", "max_duration", "cancelled")
        and not speech_detected
        and loud_start_ms >= speech_confirm_ms
        and peak_rms >= max(min_threshold * 2.0, 2400.0)
    ):
        speech_detected = True

    out_abs = os.path.abspath(out_wav_path)
    parent = os.path.dirname(out_abs)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with wave.open(out_abs, "wb") as wf:
        wf.setnchannels(VAD_CHANNELS)
        wf.setsampwidth(VAD_SAMPLE_WIDTH)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))

    return {
        "ok": True,
        "path": out_abs,
        "speech_detected": speech_detected,
        "reason": reason,
        "duration_ms": total_ms,
        "threshold": round(threshold, 1),
    }


def record_utterance(
    out_wav_path,
    *,
    target="",
    silence_ms=1500,
    startup_ms=5000,
    max_ms=60000,
    threshold=0.0,
):
    """Capture microphone audio via pw-record --raw and auto-stop on silence."""
    cmd = [
        "pw-record",
        "--raw",
        "--format", "s16",
        "--rate", str(VAD_SAMPLE_RATE),
        "--channels", str(VAD_CHANNELS),
    ]
    if target:
        cmd.extend(["--target", target])
    cmd.append("-")

    cancel_event = threading.Event()
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )

    def _on_signal(_signum, _frame):
        cancel_event.set()
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    prev_term = signal.signal(signal.SIGTERM, _on_signal)
    prev_int = signal.signal(signal.SIGINT, _on_signal)
    try:
        assert proc.stdout is not None
        return record_pcm_until_silence(
            proc.stdout,
            out_wav_path,
            silence_ms=silence_ms,
            startup_ms=startup_ms,
            max_ms=max_ms,
            fixed_threshold=threshold,
            cancel_event=cancel_event,
        )
    finally:
        signal.signal(signal.SIGTERM, prev_term)
        signal.signal(signal.SIGINT, prev_int)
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


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "serve":
        serve()
    elif action == "stop":
        stop_server()
    elif action == "transcribe" and len(sys.argv) > 2:
        try:
            result = transcribe(sys.argv[2])
        except Exception as error:
            result = {"error": str(error)}
        print(json.dumps(result, ensure_ascii=False))
    elif action == "record-utterance":
        parser = argparse.ArgumentParser(prog="voice.py record-utterance")
        parser.add_argument("out_wav")
        parser.add_argument("--target", default="")
        parser.add_argument("--silence-ms", type=int, default=1500)
        parser.add_argument("--startup-ms", type=int, default=5000)
        parser.add_argument("--max-ms", type=int, default=60000)
        parser.add_argument("--threshold", type=float, default=0.0)
        opts = parser.parse_args(sys.argv[2:])
        try:
            result = record_utterance(
                opts.out_wav,
                target=opts.target,
                silence_ms=opts.silence_ms,
                startup_ms=opts.startup_ms,
                max_ms=opts.max_ms,
                threshold=opts.threshold,
            )
        except Exception as error:
            result = {"ok": False, "error": str(error)}
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(__doc__.strip(), file=sys.stderr)
        sys.exit(2)
