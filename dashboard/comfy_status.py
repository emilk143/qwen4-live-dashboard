"""Live ComfyUI status for the dashboard: is it up, the queue, the running job's progress, the latest picture.

Progress comes from ComfyUI's websocket (a tiny stdlib client in a background thread); the queue and the
finished pictures come from its /queue and /history endpoints. Nothing here changes ComfyUI: it only reads.
"""
import base64
import json
import os
import socket
import struct
import threading
import time
import urllib.parse
import urllib.request

URL = os.environ.get("COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")
_host = urllib.parse.urlparse(URL)
HOST, PORT = _host.hostname or "127.0.0.1", _host.port or 8188


def configure(url):
    """Uses the ComfyUI address from config.json (comfyui.url); COMFYUI_URL in the environment wins."""
    global URL, HOST, PORT
    if os.environ.get("COMFYUI_URL") or not url:
        return
    URL = url.rstrip("/")
    h = urllib.parse.urlparse(URL)
    HOST, PORT = h.hostname or "127.0.0.1", h.port or 8188

_lock = threading.Lock()
_live = {"connected": False, "prompt_id": None, "node": None, "value": 0, "max": 0, "updated": 0.0,
         "preview": None, "preview_t": 0.0, "finished": {}}
_cache = {"t": 0.0, "data": None}
_thread = {"t": None, "used": 0.0}
_started = {}   # prompt id -> when this dashboard first saw it running (ComfyUI only sends progress to the app that queued it)
_durs = {}      # (kind, size) -> recent run times in seconds, from /history


def _get(path, timeout=2.0):
    with urllib.request.urlopen(URL + path, timeout=timeout) as r:
        return r.read()


# ------------------------------------------------------------------ websocket (read-only)
def _recv_exact(s, n):
    buf = b""
    while len(buf) < n:
        part = s.recv(n - len(buf))
        if not part:
            raise ConnectionError("closed")
        buf += part
    return buf


def _send_frame(s, opcode, payload=b""):
    mask = os.urandom(4)
    head = bytes([0x80 | opcode])
    n = len(payload)
    head += bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n)
    s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))


def _on_text(msg):
    t, d = msg.get("type"), msg.get("data") or {}
    with _lock:
        _live["updated"] = time.time()
        if t == "progress":
            _live.update(prompt_id=d.get("prompt_id"), value=int(d.get("value") or 0), max=int(d.get("max") or 0))
            if d.get("node"):
                _live["node"] = d.get("node")
        elif t == "executing":
            if d.get("node") is None:   # the prompt finished
                _live.update(node=None, value=0, max=0)
            else:
                _live.update(prompt_id=d.get("prompt_id"), node=d.get("node"))
        elif t == "execution_start":
            _live.update(prompt_id=d.get("prompt_id"), value=0, max=0, node=None)
        elif t in ("execution_success", "execution_error", "execution_interrupted"):
            _live.update(node=None, value=0, max=0)
            _live["finished"][d.get("prompt_id")] = t.split("_", 1)[1]


def _ws_loop():
    while time.time() - _thread["used"] < 120:   # stops when nobody has looked for 2 minutes
        s = None
        try:
            s = socket.create_connection((HOST, PORT), timeout=5)
            key = base64.b64encode(os.urandom(16)).decode()
            s.sendall(("GET /ws?clientId=qwen-dashboard-%s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\n"
                       "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n"
                       % (os.getpid(), HOST, PORT, key)).encode())
            head = b""
            while b"\r\n\r\n" not in head:
                head += _recv_exact(s, 1)
            if b" 101 " not in head.split(b"\r\n", 1)[0]:
                raise ConnectionError("no upgrade")
            s.settimeout(30)
            with _lock:
                _live["connected"] = True
            while time.time() - _thread["used"] < 120:
                try:
                    b0, b1 = _recv_exact(s, 2)
                except socket.timeout:
                    _send_frame(s, 9)   # ping to keep it open
                    continue
                op, n = b0 & 0x0F, b1 & 0x7F
                if n == 126:
                    n = struct.unpack(">H", _recv_exact(s, 2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", _recv_exact(s, 8))[0]
                payload = _recv_exact(s, n) if n else b""
                if op == 1:
                    try:
                        _on_text(json.loads(payload.decode("utf-8", "replace")))
                    except ValueError:
                        pass
                elif op == 2 and len(payload) > 8 and struct.unpack(">I", payload[:4])[0] == 1:
                    kind = struct.unpack(">I", payload[4:8])[0]   # live preview: 1 = JPEG, 2 = PNG
                    with _lock:
                        _live["preview"] = ("image/png" if kind == 2 else "image/jpeg", payload[8:])
                        _live["preview_t"] = time.time()
                elif op == 9:
                    _send_frame(s, 10, payload)
                elif op == 8:
                    break
        except Exception:  # noqa: BLE001  (ComfyUI off or restarting: try again shortly)
            pass
        finally:
            with _lock:
                _live["connected"] = False
            if s:
                try:
                    s.close()
                except OSError:
                    pass
        time.sleep(5)
    _thread["t"] = None


def _ensure_thread():
    _thread["used"] = time.time()
    if _thread["t"] is None or not _thread["t"].is_alive():
        _thread["t"] = threading.Thread(target=_ws_loop, daemon=True, name="comfy-ws")
        _thread["t"].start()


# ------------------------------------------------------------------ describing a job
def _describe(graph):
    """What a workflow makes, in plain words: kind, size, the prompt text and the steps."""
    out = {"kind": "image", "prompt": "", "size": "", "steps": 0, "model": ""}
    if not isinstance(graph, dict):
        return out
    texts = []
    for node in graph.values():
        ct, inp = node.get("class_type", ""), node.get("inputs") or {}
        lc = ct.lower()
        if "audio" in lc or "stableaudio" in lc or "acestep" in lc:
            out["kind"] = "sound"
        if "video" in lc or "wan" in lc and "latent" in lc:
            out["kind"] = "video"
        if ct == "CLIPTextEncode" or "textencode" in lc:
            t = inp.get("text") or inp.get("tags") or inp.get("prompt")
            if isinstance(t, str):
                texts.append(t)
        if "EmptyLatent" in ct or "EmptySD3Latent" in ct:
            if inp.get("width") and inp.get("height"):
                out["size"] = "%sx%s" % (inp["width"], inp["height"])
        if isinstance(inp.get("seconds"), (int, float)):
            out["size"] = "%ss" % inp["seconds"]
        if isinstance(inp.get("steps"), int):
            out["steps"] = inp["steps"]
        if inp.get("ckpt_name") and not out["model"]:
            out["model"] = os.path.splitext(str(inp["ckpt_name"]))[0]
    if texts:
        out["prompt"] = texts[0][:400]
    return out


def _outputs(entry):
    pics = []
    for node_out in ((entry or {}).get("outputs") or {}).values():
        for key in ("images", "gifs", "audio"):
            for f in node_out.get(key) or []:
                if isinstance(f, dict) and f.get("filename"):
                    pics.append({"filename": f["filename"], "subfolder": f.get("subfolder", ""),
                                 "type": f.get("type", "output"), "media": "audio" if key == "audio" else "image"})
    return pics


def status():
    """Everything the Live screen shows, cached for 1.5 s so several open dashboards cost ComfyUI nothing extra."""
    _ensure_thread()
    now = time.time()
    if _cache["data"] and now - _cache["t"] < 1.5:
        d = dict(_cache["data"])
    else:
        d = {"up": False}
        try:
            q = json.loads(_get("/queue"))
            run, pend = q.get("queue_running") or [], q.get("queue_pending") or []
            d.update(up=True, running=len(run), pending=len(pend))
            if run:
                job = run[0]
                d["job"] = dict(_describe(job[2] if len(job) > 2 else {}), id=job[1], number=job[0])
            if pend:
                d["next"] = [_describe(p[2] if len(p) > 2 else {})["prompt"][:90] for p in sorted(pend)[:3]]
            hist = json.loads(_get("/history?max_items=6"))
            done = []
            for pid, e in hist.items():
                st = (e.get("status") or {})
                ts = t0 = 0
                for m in st.get("messages") or []:
                    if m and m[0] == "execution_start":
                        t0 = (m[1] or {}).get("timestamp", 0) / 1000.0
                    if m and m[0] == "execution_success":
                        ts = (m[1] or {}).get("timestamp", 0) / 1000.0
                files = _outputs(e)
                g = e.get("prompt") or []
                desc = _describe(g[2] if len(g) > 2 else {})
                if t0 and ts > t0:
                    _durs[(desc["kind"], desc["size"])] = ts - t0
                    _durs[desc["kind"]] = ts - t0
                done.append(dict(desc, id=pid, ok=st.get("status_str") == "success",
                                 t=ts, files=files[:4], number=g[0] if g else 0))
            done.sort(key=lambda x: x["number"], reverse=True)
            d["recent"] = done[:4]
        except Exception as e:  # noqa: BLE001
            d["error"] = str(e)[:120]
        _cache.update(t=now, data=dict(d))
    with _lock:
        lv = dict(_live)
    d["ws"] = lv["connected"]
    job = d.get("job")
    if job:
        job = d["job"] = dict(job)
        start = _started.setdefault(job["id"], now)
        for k in [k for k in _started if k != job["id"]]:
            _started.pop(k, None)
        job["elapsed"] = round(now - start)
        if lv["prompt_id"] == job.get("id") and lv["max"]:
            job.update(value=lv["value"], max=lv["max"], pct=round(100.0 * lv["value"] / lv["max"]))
        else:   # estimate from how long the last job of the same kind and size took
            est = _durs.get((job["kind"], job["size"])) or _durs.get(job["kind"])
            if est:
                job.update(estimate=round(est), pct=min(97, round(100.0 * (now - start) / est)))
    d["preview_t"] = lv["preview_t"] if lv["preview"] and now - lv["preview_t"] < 60 else 0
    return d


def preview():
    with _lock:
        return _live["preview"]


def view(q):
    """Proxies one finished file from ComfyUI's /view (so phones on the LAN can see it too)."""
    keep = {k: q.get(k, [""])[0] for k in ("filename", "subfolder", "type")}
    if not keep["filename"] or ".." in keep["filename"] or ".." in keep["subfolder"]:
        return None
    keep["type"] = keep["type"] if keep["type"] in ("output", "temp", "input") else "output"
    with urllib.request.urlopen(URL + "/view?" + urllib.parse.urlencode(keep), timeout=10) as r:
        return r.headers.get("Content-Type") or "application/octet-stream", r.read()
