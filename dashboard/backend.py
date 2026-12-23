"""Talks to the model server. Works with any OpenAI-compatible server (llama.cpp llama-server, LM Studio, Ollama,
vLLM, SGLang...). llama.cpp's llama-server also has /slots, which gives live tokens per second and context fill;
other servers show up/down, the model name and the dashboard's own chat speed only.
"""
import json
import re
import time
import urllib.request

import settings
import thinking

_st = {"t": 0, "v": None, "prev": None, "models": None, "models_t": 0}


def _get(path, timeout=2):
    req = urllib.request.Request(settings.server_url() + path, headers=settings.server_headers())
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def models():
    now = time.time()
    if _st["models"] is not None and now - _st["models_t"] < 30:
        return _st["models"]
    try:
        _, body = _get("/v1/models", 3)
        d = json.loads(body.decode("utf-8"))
        ids = [m.get("id") for m in d.get("data", []) if m.get("id")]
    except Exception:  # noqa: BLE001
        ids = []
    _st.update(models=ids, models_t=now)
    return ids


def model():
    m = settings.CFG["server"].get("model")
    if m:
        return m
    ids = models()
    return ids[0] if ids else "local-model"


def model_label():
    """Short model name for display (llama.cpp reports the full .gguf path as the model id)."""
    m = model()
    m = re.split(r"[\\/]", m)[-1]
    return re.sub(r"(-0000\d-of-0000\d)?\.gguf$", "", m)


def is_up():
    for p in ("/health", "/v1/models"):
        try:
            code, _ = _get(p, 3)
            if code == 200:
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def status():
    """Live server status (cached 3 s)."""
    now = time.time()
    if now - _st["t"] < 3 and _st["v"] is not None:
        return _st["v"]
    kind = settings.CFG["server"].get("kind", "auto")
    v = {"up": False}
    slots = None
    if kind in ("auto", "llama.cpp"):
        try:
            _, body = _get("/slots")
            slots = json.loads(body.decode("utf-8"))
            if not isinstance(slots, list):
                slots = None
        except Exception:  # noqa: BLE001
            slots = None
    if slots is not None:
        s = slots[0] if slots else {}
        dec = (s.get("next_token") or [{}])[0].get("n_decoded", 0)
        v = {"up": True, "kind": "llama.cpp", "busy": any(x.get("is_processing") for x in slots), "n_ctx": s.get("n_ctx"),
             "prompt_tokens": s.get("n_prompt_tokens"), "prompt_done": s.get("n_prompt_tokens_processed"),
             "prompt_cached": s.get("n_prompt_tokens_cache"), "decoded": dec, "task": s.get("id_task")}
        prev = _st["prev"]
        pdone = s.get("n_prompt_tokens_processed") or 0
        if prev and prev["task"] == v["task"] and now > prev["t"]:
            if dec >= prev["decoded"]:
                v["tps"] = round((dec - prev["decoded"]) / (now - prev["t"]), 1)
            if pdone >= prev["pdone"]:
                v["read_tps"] = round((pdone - prev["pdone"]) / (now - prev["t"]), 1)
        if v["busy"] and v.get("tps"):
            _st["last_tps"] = v["tps"]
        if v["busy"] and v.get("read_tps"):
            _st["last_read_tps"] = v["read_tps"]
        _st["prev"] = {"task": v["task"], "decoded": dec, "pdone": pdone, "t": now}
    elif is_up():
        v = {"up": True, "kind": "openai", "busy": None}
    if v["up"]:
        v["model"] = model_label()
    v["last_tps"], v["last_read_tps"] = _st.get("last_tps"), _st.get("last_read_tps")
    _st.update(t=now, v=v)
    return v


QUANT_RE = re.compile(r"(UD-[A-Z0-9_]+|I?Q\d_[A-Z0-9_]+|BF16|F16|Q8_0)", re.I)
_info = {"t": 0, "v": None}


def info():
    """Which model is loaded: name, quant, size, context, vision and server build (cached 30 s).
    llama.cpp reports all of this in /props; other servers give the model name only."""
    now = time.time()
    if _info["v"] is not None and now - _info["t"] < 30:
        return _info["v"]
    v = {"model": None}
    try:
        _, body = _get("/props", 3)
        d = json.loads(body.decode("utf-8"))
        path = d.get("model_path") or ""
        name = re.sub(r"(-0000\d-of-0000\d)?\.gguf$", "", re.split(r"[\\/]", path)[-1])
        q = QUANT_RE.search(name.replace("Qwen4-35B-A3B", ""))
        v = {"model": name, "family": "Qwen4-35B-A3B" if "qwen4-35b-a3b" in name.lower() else None,
             "quant": q.group(1).upper() if q else d.get("model_ftype"), "ftype": d.get("model_ftype"),
             "n_ctx": (d.get("default_generation_settings") or {}).get("n_ctx"),
             "vision": bool((d.get("modalities") or {}).get("vision")), "build": d.get("build_info"), "server": "llama.cpp"}
        try:   # size on disk of every shard (the dashboard usually runs on the same PC as the server)
            import glob
            import os
            if path and os.path.exists(path):
                stem = re.sub(r"-0000\d-of-0000\d\.gguf$", "", path)
                files = glob.glob(stem + "-0000?-of-0000?.gguf") or [path]
                v["size_gb"] = round(sum(os.path.getsize(f) for f in files) / 1e9, 1)
                v["weights_gb"] = round(os.path.getsize(files[0] if "-00001-of-" in files[0] else path) / 1e9, 1)
        except OSError:
            pass
    except Exception:  # noqa: BLE001
        ids = models()
        if ids:
            q = QUANT_RE.search(ids[0])
            v = {"model": model_label(), "quant": q.group(1).upper() if q else None, "server": "openai",
                 "family": "Qwen4-35B-A3B" if "qwen4" in ids[0].lower().replace("-", "").replace(" ", "") else None}
    _info.update(t=now, v=v)
    return v


def note_chat_speed(tokens, secs):
    """Servers without /slots: remember the speed of the dashboard's own chats."""
    if tokens and secs > 0:
        _st["last_tps"] = round(tokens / secs, 1)


def chat_body(msgs, max_tokens, temperature, stream):
    b = {"model": model(), "messages": msgs, "max_tokens": max_tokens, "temperature": temperature, "top_p": 0.8,
         "stream": stream}
    if settings.CFG["server"].get("disable_thinking_for_chat", True):
        # Qwen chat templates read this (llama.cpp, vLLM, SGLang). Other servers ignore it.
        b["chat_template_kwargs"] = {"enable_thinking": False}
        b = thinking.quick(b, settings.server_url())
    return json.dumps(b).encode("utf-8")


def chat_request(msgs, max_tokens, temperature, stream=False):
    return urllib.request.Request(settings.server_url() + "/v1/chat/completions",
                                  data=chat_body(msgs, max_tokens, temperature, stream),
                                  headers=settings.server_headers(), method="POST")


def strip_think(text):
    text = re.sub(r"(?s)<think>.*?</think>", "", text or "")
    return re.sub(r"(?s)^.*?</think>", "", text).strip()
