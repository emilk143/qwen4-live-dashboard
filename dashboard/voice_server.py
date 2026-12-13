"""Offline voice for the Qwen dashboard: speech-to-text (faster-whisper base.en) and text-to-speech (Piper).

Runs in data/voice-venv (created by setup-voice.ps1), on the CPU only, at below-normal priority, on 127.0.0.1:8766.
The dashboard starts it on the first voice request. Models load on first use and are unloaded after
a few idle minutes to give the RAM back.

  POST /stt   body: recorded audio (webm/ogg/wav)  ->  {"text": "..."}
  POST /tts   body: {"text": "...", "voice": "en_US-ryan-medium", "speed": 1.0}  ->  audio/wav
  GET  /voices                                     ->  {"voices": [...]}
  GET  /health
"""
import io
import json
import os
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
MODELS = os.path.join(os.path.dirname(HERE), "data", "voice-models")
WHISPER = "base.en"
PIPER_DIR = os.path.join(MODELS, "piper")
DEFAULT_VOICE = "en_US-ryan-medium"
PIPER_VOICE = os.path.join(PIPER_DIR, DEFAULT_VOICE + ".onnx")
IDLE_UNLOAD = 300
os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")  # never touch the GPUs

try:
    import psutil
    psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
except Exception:  # noqa: BLE001
    pass

state = {"whisper": None, "piper": None, "piper_name": None, "used": time.time()}
lock = threading.Lock()


def whisper():
    if state["whisper"] is None:
        from faster_whisper import WhisperModel
        state["whisper"] = WhisperModel(WHISPER, device="cpu", compute_type="int8", cpu_threads=2,
                                        download_root=os.path.join(MODELS, "whisper"))
    return state["whisper"]


def voices():
    try:
        return sorted(f[:-5] for f in os.listdir(PIPER_DIR)
                      if f.endswith(".onnx") and os.path.exists(os.path.join(PIPER_DIR, f + ".json")))
    except OSError:
        return []


def piper(name=None):
    name = name if name in voices() else DEFAULT_VOICE
    if state["piper"] is None or state["piper_name"] != name:
        from piper import PiperVoice
        state["piper"] = None  # only one voice in memory at a time
        state["piper"] = PiperVoice.load(os.path.join(PIPER_DIR, name + ".onnx"))
        state["piper_name"] = name
    return state["piper"]


def stt(data, name="Qwen"):
    name = "".join(c for c in (name or "Qwen") if c.isalnum() or c in " -'")[:24] or "Qwen"
    model = whisper()
    segs, _ = model.transcribe(io.BytesIO(data), language="en", beam_size=1, vad_filter=True,
                               initial_prompt="Hey " + name + ". " + name + ", TODO, loop, pygame, commit, item, task.")
    return " ".join(s.text.strip() for s in segs).strip()


def tts(text, name=None, speed=1.0):
    v = piper(name)
    try:
        speed = min(2.0, max(0.5, float(speed or 1.0)))
    except (TypeError, ValueError):
        speed = 1.0
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        if hasattr(v, "synthesize_wav"):
            cfg = None
            if abs(speed - 1.0) > 0.01:
                from piper import SynthesisConfig
                cfg = SynthesisConfig(length_scale=1.0 / speed)
            v.synthesize_wav(text, wf, syn_config=cfg)
        else:  # piper-tts 1.2
            v.synthesize(text, wf)
    return buf.getvalue()


def unloader():
    while True:
        time.sleep(30)
        if time.time() - state["used"] > IDLE_UNLOAD and (state["whisper"] or state["piper"]):
            with lock:
                state["whisper"] = None
                state["piper"] = None
                state["piper_name"] = None
            import gc
            gc.collect()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        if isinstance(body, dict):
            body = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self.send(200, {"ok": True, "whisper_loaded": state["whisper"] is not None,
                                   "piper_loaded": state["piper"] is not None,
                                   "piper_voice": os.path.exists(PIPER_VOICE)})
        if self.path == "/voices":
            return self.send(200, {"voices": voices(), "default": DEFAULT_VOICE})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(n) if n else b""
        state["used"] = time.time()
        try:
            with lock:
                path, _, query = self.path.partition("?")
                if path == "/stt":
                    from urllib.parse import parse_qs
                    return self.send(200, {"text": stt(data, (parse_qs(query).get("name") or ["Qwen"])[0])})
                if path == "/tts":
                    req = json.loads(data or b"{}")
                    text = (req.get("text") or "").strip()[:1500]
                    if not text:
                        return self.send(400, {"error": "no text"})
                    return self.send(200, tts(text, req.get("voice"), req.get("speed", 1.0)), "audio/wav")
        except Exception as e:  # noqa: BLE001
            return self.send(500, {"error": str(e)})
        finally:
            state["used"] = time.time()
        self.send(404, {"error": "not found"})


if __name__ == "__main__":
    threading.Thread(target=unloader, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", 8766), H)
    print("voice server on 127.0.0.1:8766", flush=True)
    srv.serve_forever()
