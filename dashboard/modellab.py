"""Model Lab for Qwen Live: find free open models that fit this PC, download one, benchmark it against the
current model, and switch to it (with the default model as a one-click fallback).

Generic by design (meant for a public release): nothing here assumes a user, a drive or a folder layout.
Everything machine-specific is detected at run time or read from config.json -> "modellab":
    models_dir          where downloads go (default: next to the model the running llama-server uses)
    llama_server_exe    llama-server.exe to use (default: the running one, else the last one seen)
    bench_port          port for the test server (default 8091)
    gpus                "largest" (default: the biggest card only) or "all"
    trusted_authors     Hugging Face accounts to list GGUF builds from
    main_port           port of the normal model server (default 8080)
    extra_models        model files you already have elsewhere: [{"file", "name", "ctx", "args", "llama_server_exe", "gpus", "needs_gb"}], see add_model

Internet data is only read from huggingface.co (model list, file sizes + sha256, published eval results),
and files are only downloaded from huggingface.co repos that were in that list. Text from the internet is
shown as data, never acted on.

The host app passes hooks (see init) so this module never decides by itself to stop the user's loop:
    loop_running()  -> bool      the benchmark/switch refuse while the work loop runs
    stop_main()                  stop the running model server
    start_default()              start the user's normal model again (blocking until it answers)
    main_port()  -> int          the port the normal model answers on
    has_default() -> bool        whether start_default can start anything (leave out when it always can)
"""
import concurrent.futures as cf
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import fullbench

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "modellab")   # the host app moves this with init(..., data_dir=...)
STATE_FILE = os.path.join(DATA, "state.json")
CATALOG_FILE = os.path.join(DATA, "catalog.json")
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
NEW_CONSOLE = 0x00000010 if os.name == "nt" else 0
HF = "https://huggingface.co"
UA = "qwen-live-modellab/1.0"
CATALOG_TTL = 6 * 3600
DEFAULT_AUTHORS = ["unsloth", "bartowski", "lmstudio-community", "ggml-org"]
TEXT_PIPELINES = {"text-generation", "image-text-to-text", "conversational", "any-to-any", "audio-text-to-text", None}
OPEN_LICENSES = re.compile(r"^(apache|mit|bsd|gemma|llama|qwen|deepseek|openrail|cc-by|mpl|gpl|lgpl|afl|artistic|other|nvidia-open|lfm|unlicense)", re.I)

# Memory bandwidth (GB/s) of common NVIDIA cards, from their published specs. Used only for the speed estimate.
GPU_BW = [("5090", 1792), ("5080", 960), ("5070 ti", 896), ("5070", 672), ("5060 ti", 448), ("5060", 448),
          ("4090", 1008), ("4080 super", 736), ("4080", 717), ("4070 ti super", 672), ("4070 ti", 504),
          ("4070 super", 504), ("4070", 504), ("4060 ti", 288), ("4060", 272), ("3090 ti", 1008), ("3090", 936),
          ("3080 ti", 912), ("3080", 760), ("3070 ti", 608), ("3070", 448), ("3060 ti", 448), ("3060", 360),
          ("2080 ti", 616), ("2080 super", 496), ("2080", 448), ("2070", 448), ("2060", 336),
          ("a6000", 768), ("a5000", 768), ("a4000", 448), ("l40", 864), ("a100", 1555), ("h100", 2000)]

# Published benchmarks we show, matched on the Hugging Face dataset id of each eval result.
BENCHES = [
    ("swe_verified", "SWE-bench Verified", re.compile(r"swe-?bench_?verified", re.I)),
    ("swe_pro", "SWE-bench Pro", re.compile(r"swe-?bench_?pro", re.I)),
    ("swe_multi", "SWE-bench Multilingual", re.compile(r"swe-?bench_?multilingual", re.I)),
    ("terminal", "Terminal-Bench", re.compile(r"/terminal-bench$", re.I)),
    ("livecode", "LiveCodeBench", re.compile(r"livecodebench", re.I)),
    ("aider", "Aider Polyglot", re.compile(r"aider", re.I)),
    ("deepswe", "Deep-SWE", re.compile(r"deep-?swe", re.I)),
    ("bfcl", "BFCL (tool calls)", re.compile(r"bfcl|gorilla", re.I)),
    ("tau2", "tau2-bench (agent)", re.compile(r"tau2|tau-bench|tau_bench", re.I)),
]

_lock = threading.RLock()
CFG = {}
HOOKS = {}
JOB = {"kind": None, "status": "idle", "log": [], "progress": None, "started": None, "cancel": False}
_catalog_job = {"running": False, "error": None}


# ------------------------------------------------------------------ setup / persistence
def init(cfg, hooks, data_dir=None):
    global DATA, STATE_FILE, CATALOG_FILE
    if data_dir:
        DATA = data_dir
        STATE_FILE = os.path.join(DATA, "state.json")
        CATALOG_FILE = os.path.join(DATA, "catalog.json")
    CFG.clear()
    CFG.update(cfg.get("modellab") or {})
    HOOKS.update(hooks or {})
    os.makedirs(DATA, exist_ok=True)
    for m in CFG.get("extra_models") or []:
        try:
            ok, msg = add_model(m.get("file"), m.get("name"), m.get("ctx"), m.get("args"), m.get("llama_server_exe"), m.get("gpus"), m.get("needs_gb"))
        except Exception as e:  # noqa: BLE001  a wrong line in config.json must not keep the dashboard from starting
            ok, msg = False, str(e)
        if not ok:
            print("modellab.extra_models: %s" % msg)
    if hooks and not CFG.get("no_auto_refresh"):
        threading.Thread(target=auto_refresher, daemon=True).start()


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, path)


def state():
    s = _load(STATE_FILE, {})
    s.setdefault("downloads", {})   # id -> {repo, quant, files, dir, path, size, sha_ok, done_at, base}
    s.setdefault("bench", {})       # model key -> result
    s.setdefault("active", None)    # id of a downloaded model currently serving, or None (= default)
    s.setdefault("seen_exe", None)
    return s


def save_state(s):
    with _lock:
        _save(STATE_FILE, s)


def log(msg):
    with _lock:
        JOB["log"].append("[%s] %s" % (time.strftime("%H:%M:%S"), msg))
        JOB["log"] = JOB["log"][-200:]


# ------------------------------------------------------------------ system specs
def _run(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NO_WINDOW).stdout.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""


def gpu_bw(name):
    n = (name or "").lower()
    for key, bw in GPU_BW:
        if key in n:
            return bw
    return None


def gpus():
    out = _run(["nvidia-smi", "--query-gpu=index,name,memory.total,memory.used,uuid", "--format=csv,noheader,nounits"])
    res = []
    for line in out.strip().splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) >= 5:
            try:
                res.append({"index": int(p[0]), "name": p[1].replace("NVIDIA GeForce ", ""), "vram_total": float(p[2]) * 2**20,
                            "vram_used": float(p[3]) * 2**20, "uuid": p[4], "bw": gpu_bw(p[1])})
            except ValueError:
                pass
    return res


_ram_speed = []


def ram_speed():
    """(MT/s, sticks) of the system memory, read once (Windows WMI; None elsewhere)."""
    if not _ram_speed:
        mts, n = None, 0
        if os.name == "nt":
            out = _run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_PhysicalMemory | ForEach-Object { $_.ConfiguredClockSpeed }"], 20)
            vals = [int(x) for x in out.split() if x.isdigit() and int(x) > 0]
            if vals:
                mts, n = min(vals), len(vals)
        _ram_speed.append((mts, n))
    return _ram_speed[0]


def llama_proc():
    """The running llama-server: {pid, exe, model, port, args}. With several, the one on the main port."""
    if not psutil:
        return None
    found = None
    for p in psutil.process_iter(["pid", "name"]):
        if (p.info["name"] or "").lower() not in ("llama-server.exe", "llama-server"):
            continue
        try:
            args = p.cmdline()
            exe = p.exe()
        except Exception:  # noqa: BLE001
            continue
        def arg(flag, default=None):
            for i, a in enumerate(args):
                if a == flag and i + 1 < len(args):
                    return args[i + 1]
            return default
        one = {"pid": p.info["pid"], "exe": exe, "model": arg("-m") or arg("--model"), "port": int(arg("--port", 8080)), "args": args[1:]}
        if one["port"] == main_port():
            return one
        found = found or one
    return found


def models_dir(lp=None):
    d = CFG.get("models_dir")
    if d:
        return d
    lp = lp or llama_proc()
    if lp and lp.get("model"):
        # <models>\<family>\<quant>\file.gguf or <models>\<family>\file.gguf -> <models>
        m = os.path.dirname(lp["model"])
        parent = os.path.dirname(m)
        return os.path.dirname(parent) if re.search(r"Q\d|IQ\d|GSQ|F16|BF16", os.path.basename(m), re.I) else parent
    s = state()
    if s.get("models_dir"):
        return s["models_dir"]
    return os.path.join(os.path.expanduser("~"), "models")


def llama_exe(lp=None):
    if CFG.get("llama_server_exe") and os.path.isfile(CFG["llama_server_exe"]):
        return CFG["llama_server_exe"]
    lp = lp or llama_proc()
    s = state()
    if lp and lp.get("exe"):
        if s.get("seen_exe") != lp["exe"] or s.get("models_dir") != models_dir(lp):
            s["seen_exe"] = lp["exe"]
            s["models_dir"] = models_dir(lp)
            save_state(s)
        return lp["exe"]
    if s.get("seen_exe") and os.path.isfile(s["seen_exe"]):
        return s["seen_exe"]
    return shutil.which("llama-server")


def specs():
    lp = llama_proc()
    g = gpus()
    s = {"gpus": g, "cpu": {}, "ram_total": None, "ram_avail": None}
    if psutil:
        vm = psutil.virtual_memory()
        s["ram_total"], s["ram_avail"] = vm.total, vm.available
        s["cpu"] = {"cores": psutil.cpu_count(logical=False), "threads": psutil.cpu_count()}
    try:
        import platform
        s["cpu"]["name"] = platform.processor()
        if os.name == "nt":
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                s["cpu"]["name"] = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
    except Exception:  # noqa: BLE001
        pass
    mts, n = ram_speed()
    s["ram_mts"], s["ram_sticks"] = mts, n
    s["ram_bw"] = round(mts * 8 * min(max(n, 1), 2) / 1000, 1) if mts else None
    md = models_dir(lp)
    s["models_dir"] = md
    try:
        anchor = md if os.path.exists(md) else os.path.splitdrive(md)[0] + os.sep
        du = shutil.disk_usage(anchor)
        s["disk_free"], s["disk_total"] = du.free, du.total
    except OSError:
        s["disk_free"] = s["disk_total"] = None
    s["llama_exe"] = llama_exe(lp)
    s["current"] = current_model(lp)
    pick = CFG.get("gpus", "largest")
    s["gpu_mode"] = pick
    s["budget"] = budget(s)
    return s


def budget(s):
    """Memory a model may use once the current model is stopped (bytes)."""
    g = s["gpus"]
    if not g:
        vram, bw = 0, None
    elif s.get("gpu_mode") == "all":
        vram = sum(x["vram_total"] for x in g)
        bw = min((x["bw"] or 400) for x in g)
    else:
        big = max(g, key=lambda x: x["vram_total"])
        vram, bw = big["vram_total"], big["bw"]
    reserve = 1.4 * 2**30 if g else 0         # desktop, driver and compute buffers
    ram = (s.get("ram_total") or 0) * 0.80 - 3 * 2**30   # leave the OS and apps room
    return {"vram": max(vram - reserve, 0), "ram": max(ram, 0), "gpu_bw": bw or (400 if g else None),
            "ram_bw": s.get("ram_bw") or 40.0}


def current_model(lp=None):
    lp = lp or llama_proc()
    if not lp or not lp.get("model"):
        return None
    m = lp["model"]
    size = 0
    shard = re.match(r"(.*-)(\d{5})-of-(\d{5})\.gguf$", m, re.I)
    if shard:
        for i in range(1, int(shard.group(3)) + 1):
            f = "%s%05d-of-%s.gguf" % (shard.group(1), i, shard.group(3))
            size += os.path.getsize(f) if os.path.isfile(f) else 0
    elif os.path.isfile(m):
        size = os.path.getsize(m)
    s = state()
    active = s.get("active")
    name = os.path.basename(m)
    return {"path": m, "name": re.sub(r"(-\d{5}-of-\d{5})?\.gguf$", "", name, flags=re.I), "size": size, "port": lp["port"],
            "key": model_key(m), "lab_model": active if active and s["downloads"].get(active, {}).get("path") == m else None}


def main_port():
    return int(CFG.get("main_port") or (HOOKS["main_port"]() if HOOKS.get("main_port") else 0) or 8080)


def serving():
    """The model that answers on the main port, whichever server runs it: {name, port, key}, or None."""
    port = main_port()
    lp = llama_proc()
    if lp and lp["port"] == port:
        cur = current_model(lp)
        if cur:
            return {"name": cur["name"], "port": port, "key": cur["key"], "size": cur["size"]}
    if not _port_open(port):
        return None
    try:
        data = _http("http://127.0.0.1:%d/v1/models" % port, timeout=3).get("data") or []
        name = str((data[0] if data else {}).get("id") or "Your model")
    except Exception:  # noqa: BLE001
        return None
    name = re.sub(r"\.gguf$", "", re.split(r"[\\/]", name)[-1], flags=re.I)[:80]
    return {"name": name, "port": port, "key": "server:" + name.lower(), "size": None}


# ------------------------------------------------------------------ model files you already have
def _is_main_gguf(name):
    """True for a file llama-server can load by itself: not a vision part, draft model or later piece of a split file."""
    n = name.lower()
    shard = re.search(r"-(\d{5})-of-\d{5}\.gguf$", n)
    return n.endswith(".gguf") and not re.search(r"mmproj|imatrix|dflash|draft", n) and (not shard or shard.group(1) == "00001")


def _file_size(path):
    m = re.match(r"(.*-)\d{5}-of-(\d{5})\.gguf$", path, re.I)
    parts = ["%s%05d-of-%s.gguf" % (m.group(1), i, m.group(2)) for i in range(1, int(m.group(2)) + 1)] if m else [path]
    missing = [os.path.basename(x) for x in parts if not os.path.isfile(x)]
    return (0, missing) if missing else (sum(os.path.getsize(x) for x in parts), [])


def engine_of(d):
    """The llama-server for one model: its own one from config.json, or the usual one."""
    return d["exe"] if d.get("exe") and os.path.isfile(d["exe"]) else llama_exe()


def add_model(path, name=None, ctx=None, args=None, exe=None, gpus=None, needs_gb=None):
    """Puts a GGUF file that is already on this PC in the list of models to pick from. The file is never moved or
    deleted. `args` (server settings) and `exe` (its own llama-server), `gpus` ("all" shows it every card, the biggest first)
    and `needs_gb` (free memory it needs per card, in that order) can only come from config.json, not from the page."""
    path = os.path.abspath(str(path or "").strip().strip('"'))
    if not path.lower().endswith(".gguf"):
        return False, "Give the full path of a .gguf file."
    if not os.path.isfile(path):
        return False, "There is no such file: %s" % path
    if not _is_main_gguf(os.path.basename(path)):
        return False, "That file is only a part of a model. Pick the main .gguf file (for a split model the one ending in 00001-of-...)."
    size, missing = _file_size(path)
    if missing:
        return False, "Some pieces of this model are missing: %s" % ", ".join(missing[:3])
    with _lock:
        s = state()
        mid = next((i for i, d in s["downloads"].items() if os.path.normcase(os.path.abspath(d.get("path") or "")) == os.path.normcase(path)), None)
        old = s["downloads"].get(mid) or {}
        if mid and not old.get("own"):
            return True, "%s is already in the list." % old["name"]
        q = QUANT_RE.search(os.path.basename(path))
        quant = q.group(1) if q else ""
        base = re.sub(r"(-\d{5}-of-\d{5})?\.gguf$", "", os.path.basename(path), flags=re.I)
        label = (str(name or "").strip() or old.get("name") or (base[:-len(quant)].rstrip("-_.") if quant and base.endswith(quant) else base))[:60]
        mid = mid or "own-" + hashlib.sha256(os.path.normcase(path).encode()).hexdigest()[:12]
        new = {"name": label, "quant": quant, "path": path, "dir": os.path.dirname(path), "size": size, "own": True}
        if ctx or old.get("ctx"):
            new["ctx"] = max(2048, int(ctx or old["ctx"]))
        if old.get("vision"):
            new["vision"] = old["vision"]
        if args:
            new["args"] = [str(a) for a in args]
        if exe and os.path.isfile(exe):
            new["exe"] = exe
        if gpus == "all":
            new["gpus"] = "all"
        if needs_gb:
            new["needs_gb"] = [float(x) for x in needs_gb]
        if new != old:
            s["downloads"][mid] = new
            save_state(s)
    return True, "%s can now be picked." % label


def forget_model(mid):
    """Takes an added file off the list. The file itself stays."""
    with _lock:
        s = state()
        d = s["downloads"].get(mid)
        if not d or not d.get("own"):
            return False, "That model is not in your own list."
        if s.get("active") == mid:
            return False, "This model is picked right now. Press Back to default first."
        s["downloads"].pop(mid)
        save_state(s)
    return True, "%s is off the list. Its file was not touched." % d["name"]


def label_of(d):
    return ("%s %s" % (d["name"], d.get("quant") or "")).strip()


def model_key(path):
    return re.sub(r"(-\d{5}-of-\d{5})?\.gguf$", "", os.path.basename(path or ""), flags=re.I).lower()


# ------------------------------------------------------------------ Hugging Face catalog
def hf_json(path, timeout=25):
    req = urllib.request.Request(HF + path, headers={"User-Agent": UA, "Accept": "application/json"})
    tok = os.environ.get("HF_TOKEN")
    if tok:
        req.add_header("Authorization", "Bearer " + tok)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


QUANT_RE = re.compile(r"[-_.]((?:UD-)?(?:I?Q\d(?:_[A-Z0-9]+)*|BF16|F16|F32|MXFP4(?:_MOE)?|TQ\d_\d))(?:-\d{5}-of-\d{5})?\.gguf$", re.I)


def quant_groups(tree):
    """Group a repo's GGUF files into downloadable quants: {quant: {files:[{path,size,sha256}], size}}."""
    groups = {}
    for f in tree:
        p = f.get("path", "")
        if f.get("type") != "file" or not p.lower().endswith(".gguf"):
            continue
        base = os.path.basename(p).lower()
        if base.startswith(("mmproj", "imatrix")) or "mmproj" in base:
            continue
        if re.search(r"(^|/)(mtp|dspark|dflash|draft|eagle|spec|assistant)[^/]*/|(^|/)dflash[^/]*$", p, re.I):
            continue   # speculative-decoding heads, not a model you can run alone
        m = QUANT_RE.search(os.path.basename(p))
        q = m.group(1).upper().replace("UD-", "UD-") if m else re.sub(r"\.gguf$", "", os.path.basename(p))
        folder = os.path.dirname(p)
        if folder and folder.upper() != q.upper():
            q = folder.split("/")[0] + "/" + q
        lfs = f.get("lfs") or {}
        size = f.get("size") or lfs.get("size") or 0
        g = groups.setdefault(q, {"quant": q, "files": [], "size": 0})
        g["files"].append({"path": p, "size": size, "sha256": lfs.get("oid")})
        g["size"] += size
    for g in groups.values():
        g["files"].sort(key=lambda x: x["path"])
        g["bits"] = bits_of(g["quant"])
    return groups


def bits_of(q):
    q = q.upper()
    for pat, b in (("F32", 32), ("BF16", 16), ("F16", 16), ("Q8", 8.5), ("Q6", 6.6), ("Q5", 5.5), ("Q4", 4.6),
                   ("MXFP4", 4.3), ("IQ4", 4.3), ("Q3", 3.6), ("IQ3", 3.3), ("Q2", 2.8), ("IQ2", 2.4), ("IQ1", 1.8), ("TQ", 2)):
        if pat in q:
            return b
    return None


def parse_params(*names):
    """(total_b, active_b) from names like 'Qwen4-35B-A3B' or 'gemma-4-26B-A4B'."""
    for n in names:
        if not n:
            continue
        m = re.search(r"(\d+(?:\.\d+)?)[Bb]-A(\d+(?:\.\d+)?)[Bb]", n)
        if m:
            return float(m.group(1)), float(m.group(2))
    for n in names:
        m = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)[Bb](?![a-z])", n or "")
        if m:
            return float(m.group(1)), None
    return None, None


def kv_from_config(cfg):
    """Bytes of q8_0 KV cache per token, estimated from a transformers config.json. None if unknown."""
    if not isinstance(cfg, dict):
        return None, None
    c = cfg.get("text_config") if isinstance(cfg.get("text_config"), dict) else cfg
    try:
        L = int(c.get("num_hidden_layers") or 0)
        heads = int(c.get("num_attention_heads") or 0)
        kvh = int(c.get("num_key_value_heads") or heads or 0)
        hd = int(c.get("head_dim") or (int(c.get("hidden_size") or 0) // heads if heads else 0))
    except (TypeError, ValueError):
        return None, None
    if not (L and kvh and hd):
        return None, None
    attn = L
    lt = c.get("layer_types")
    if isinstance(lt, list) and lt:
        full = sum(1 for x in lt if "full" in str(x) or str(x) == "attention")
        attn = full or L
    elif c.get("full_attention_interval"):
        attn = max(1, L // int(c["full_attention_interval"]))
    if c.get("kv_lora_rank"):   # MLA (DeepSeek style): compressed cache
        per = (int(c["kv_lora_rank"]) + int(c.get("qk_rope_head_dim") or 64)) * L * 1.0625
    else:
        per = 2 * kvh * hd * attn * 1.0625
    n_exp = c.get("num_experts") or c.get("num_local_experts") or c.get("n_routed_experts")
    k_exp = c.get("num_experts_per_tok") or c.get("moe_top_k") or c.get("num_experts_per_token")
    moe = (int(n_exp), int(k_exp)) if n_exp and k_exp else None
    return per, moe


def pick_bench(evals):
    out = {}
    for e in evals or []:
        d = e.get("data") or {}
        ds = (d.get("dataset") or {}).get("id") or ""
        val = d.get("value")
        if not isinstance(val, (int, float)):
            continue
        for key, label, rx in BENCHES:
            if rx.search(ds):
                src = (d.get("source") or {})
                item = {"label": label, "value": round(float(val), 1), "task": (d.get("dataset") or {}).get("task_id"),
                        "date": d.get("date"), "source": src.get("url") if str(src.get("url", "")).startswith("http") else None,
                        "source_name": str(src.get("name") or "")[:80], "verified": bool(e.get("verified")), "dataset": ds}
                old = out.get(key)
                if not old or (item["date"] or "") > (old["date"] or ""):
                    out[key] = item
                break
    return out


def _model_entry(m, author):
    card = m.get("cardData") or {}
    pipe = card.get("pipeline_tag") or m.get("pipeline_tag")
    gg = m.get("gguf") or {}
    if pipe not in TEXT_PIPELINES or not gg.get("context_length"):
        return None
    base = card.get("base_model")
    if isinstance(base, list):
        base = base[0] if base else None
    lic = card.get("license") or ""
    if isinstance(lic, list):
        lic = lic[0] if lic else ""
    return {"repo": m["id"], "author": author, "base": base, "license": lic, "downloads": m.get("downloads") or 0,
            "updated": (m.get("lastModified") or "")[:10], "arch": gg.get("architecture"), "params": gg.get("total"),
            "ctx_max": gg.get("context_length"), "gated": bool(m.get("gated")), "pipeline": pipe,
            "traits": traits(m["id"], base, pipe, gg.get("chat_template") or "", (card.get("tags") or []) + (m.get("tags") or []))}


TAG_TRAITS = [("coding", re.compile(r"cod(e|er|ing)|program|swe", re.I)), ("math", re.compile(r"math", re.I)),
              ("agents", re.compile(r"agent|tool|function", re.I)), ("creative writing", re.compile(r"roleplay|creative|story|writing", re.I)),
              ("multilingual", re.compile(r"multilingual", re.I)), ("long context", re.compile(r"long.?context|1m|256k", re.I))]


def traits(repo, base, pipe, tmpl, tags):
    """What the model is built for, from facts in its listing: (trait, where that came from)."""
    out = {}
    name = "%s %s" % (repo, base or "")
    if pipe == "image-text-to-text" or "vision" in " ".join(map(str, tags)).lower():
        out["vision"] = "accepts images (Hugging Face task: %s)" % pipe
    if pipe in ("any-to-any", "audio-text-to-text"):
        out["audio"] = "Hugging Face task: %s" % pipe
    if re.search(r"\btools\b|tool_call", tmpl):
        out["tool use"] = "chat template supports tool calls"
    if re.search(r"<think>|enable_thinking|reasoning", tmpl, re.I):
        out["reasoning"] = "chat template has a thinking mode"
    if re.search(r"coder|code|devstral|swe", name, re.I):
        out["coding"] = "model name"
    for t in tags:
        for tr, rx in TAG_TRAITS:
            if tr not in out and rx.search(str(t)):
                out[tr] = "card tag '%s'" % t
    return out


def build_catalog():
    authors = CFG.get("trusted_authors") or DEFAULT_AUTHORS
    q = "&".join("expand[]=" + x for x in ("gguf", "cardData", "downloads", "lastModified", "gated", "tags", "createdAt"))
    found = []
    for a in authors:
        try:
            lst = hf_json("/api/models?author=%s&filter=gguf&sort=downloads&direction=-1&limit=60&%s" % (urllib.parse.quote(a), q))
        except Exception as e:  # noqa: BLE001
            log("Could not read the %s model list: %s" % (a, e))
            continue
        try:
            lst += hf_json("/api/models?author=%s&filter=gguf&sort=createdAt&direction=-1&limit=25&%s" % (urllib.parse.quote(a), q))
        except Exception:  # noqa: BLE001
            pass
        for m in lst:
            ent = _model_entry(m, a)
            if ent and not ent["gated"]:
                ent["created"] = (m.get("createdAt") or "")[:10]
                found.append(ent)
    # one GGUF build per base model: first trusted author wins, then the most downloaded
    order = {a: i for i, a in enumerate(authors)}
    found.sort(key=lambda e: (order.get(e["author"], 99), -e["downloads"]))
    seen, picked = set(), []
    for e in found:
        k = (e["base"] or e["repo"].split("/")[1].replace("-GGUF", "")).lower()
        if k in seen:
            continue
        seen.add(k)
        picked.append(e)
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 45 * 86400))
    fresh = [e for e in picked if (e.get("created") or "") >= cutoff]      # released in the last 45 days
    picked.sort(key=lambda e: -e["downloads"])
    picked = picked[:int(CFG.get("catalog_size", 45))]
    picked += [e for e in fresh if e not in picked][:15]

    def detail(e):
        try:
            tree = hf_json("/api/models/%s/tree/main?recursive=true" % e["repo"])
            e["quants"] = quant_groups(tree)
        except Exception as ex:  # noqa: BLE001
            e["quants"], e["error"] = {}, "file list: %s" % ex
        e["scores"], e["kv_per_token"], e["moe"] = {}, None, None
        if e["base"] and re.match(r"^[\w.-]+/[\w.-]+$", e["base"]):
            try:
                bi = hf_json("/api/models/%s?expand[]=evalResults&expand[]=cardData" % e["base"])
                e["scores"] = pick_bench(bi.get("evalResults"))
                bl = (bi.get("cardData") or {}).get("license")
                if bl and not e["license"]:
                    e["license"] = bl
            except Exception:  # noqa: BLE001
                pass
            try:
                req = urllib.request.Request("%s/%s/raw/main/config.json" % (HF, e["base"]), headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=20) as r:
                    e["kv_per_token"], e["moe"] = kv_from_config(json.loads(r.read().decode("utf-8")))
            except Exception:  # noqa: BLE001
                pass
        tot, act = parse_params(e["base"], e["repo"])
        if e.get("params"):
            tot = e["params"] / 1e9
        e["total_b"] = round(tot, 1) if tot else None
        if act:
            e["active_b"] = act
        elif e["moe"] and tot:
            n, k = e["moe"]
            e["active_b"] = round(tot * (0.12 + 0.88 * k / n), 1)   # rough: shared layers + k of n experts
            e["active_est"] = True
        else:
            e["active_b"] = None
        for key, why in (("swe_verified", "coding"), ("swe_pro", "coding"), ("livecode", "coding"), ("aider", "coding"),
                         ("terminal", "agents"), ("deepswe", "agents"), ("bfcl", "tool use"), ("tau2", "agents")):
            if key in e["scores"]:
                e["traits"].setdefault(why, "published %s score" % e["scores"][key]["label"])
        e["name"] = e["repo"].split("/")[1].replace("-GGUF", "").replace("-gguf", "")
        e["open_license"] = bool(OPEN_LICENSES.match(e["license"] or ""))
        return e

    with cf.ThreadPoolExecutor(8) as ex:
        picked = list(ex.map(detail, picked))
    for e in picked:
        if e.get("total_b"):
            exp = e["total_b"] * 1e9 / 8
            e["quants"] = {k: g for k, g in e["quants"].items() if not g.get("bits") or g["size"] >= 0.5 * exp * g["bits"]}
    picked = [e for e in picked if e["quants"] and not re.search(r"embed|rerank|moved|-test\b|tokenizer", e["repo"], re.I)]
    # remember when each model first appeared here and when its files last changed, for "new"/"updated" badges
    st = state()
    seen = st.setdefault("seen", {})
    first_run = not seen
    for e in picked:
        old = seen.get(e["repo"])
        if not old:
            seen[e["repo"]] = {"first": 0 if first_run else time.time(), "updated": e["updated"]}
        elif old.get("updated") != e["updated"]:
            old["changed"] = time.time()
            old["updated"] = e["updated"]
    save_state(st)
    cat = {"fetched": time.time(), "authors": authors, "models": picked}
    _save(CATALOG_FILE, cat)
    return cat


def _catalog_worker():
    try:
        build_catalog()
        _catalog_job["error"] = None
    except Exception as e:  # noqa: BLE001
        _catalog_job["error"] = str(e)
    finally:
        _catalog_job["running"] = False


def auto_refresher():
    """Keeps the list current: rebuilds it when older than CATALOG_TTL (default 6 h), checked every 10 minutes.
    Nothing is fetched until the Models tab was opened once (view() makes the first list)."""
    while True:
        cat = _load(CATALOG_FILE, None)
        if cat and time.time() - cat.get("fetched", 0) > int(CFG.get("refresh_hours", 6)) * 3600:
            refresh_catalog()
        time.sleep(600)


def refresh_catalog():
    with _lock:
        if _catalog_job["running"]:
            return False
        _catalog_job["running"] = True
    threading.Thread(target=_catalog_worker, daemon=True).start()
    return True


# ------------------------------------------------------------------ fit, speed and ranking
def estimate(e, qg, b, calib=1.0):
    """How a quant would run here: fit class, est. generation tok/s and a context size that fits."""
    size = qg["size"]
    kvt = e.get("kv_per_token") or 96 * 1024          # unknown: assume ~96 KB/token at q8_0
    overhead = 0.7 * 2**30
    total, act = e.get("total_b"), e.get("active_b")
    frac = min(1.0, act / total) if (act and total) else 1.0
    moe = bool(act and total and act < total * 0.7)
    vram, ram = b["vram"], b["ram"]
    gpu_bw, ram_bw = (b["gpu_bw"] or 0) * 1e9, b["ram_bw"] * 1e9
    ctx_cap = min(int(e.get("ctx_max") or 32768), 262144)
    if vram and size + overhead + kvt * 8192 <= vram:
        where = "gpu"
        left = vram - size - overhead
        ctx = int(min(ctx_cap, left / kvt) // 4096 * 4096)
        gpu_share = 1.0
    elif size + overhead <= vram + ram:
        where = "split" if moe else "split-slow"
        kv_room = min(4 * 2**30, max(vram * 0.25, 0)) if vram else 2 * 2**30
        ctx = int(min(ctx_cap, kv_room / kvt) // 4096 * 4096)
        gpu_share = max(0.0, (vram - overhead - kvt * ctx) / size) if vram else 0.0
        if moe and vram:
            gpu_share = max(gpu_share, min(1.0, 0.25 + gpu_share))   # dense/shared parts go to the GPU first
    else:
        return {"fit": "no", "tok_s": None, "ctx": 0, "mem": size + overhead}
    per_tok = size * frac
    eff = 0.30 if moe else 0.55            # MoE expert routing reads memory less efficiently
    if gpu_bw:
        t = per_tok * gpu_share / (gpu_bw * eff) + per_tok * (1 - gpu_share) / (ram_bw * 0.65)
    else:
        t = per_tok / (ram_bw * 0.65)
    t += 0.002                             # fixed cost per token (kernel launches, sampling)
    tok = (1 / t) * calib if t > 0 else None
    return {"fit": where, "tok_s": round(tok, 1) if tok else None, "ctx": max(ctx, 0), "mem": size + overhead + kvt * max(ctx, 4096)}


def calibration(sp):
    """Measured / estimated speed of the current model, from its last benchmark here (clamped)."""
    cur = sp.get("current")
    if not cur:
        return 1.0, None
    r = state()["bench"].get(cur["key"])
    if not r or not r.get("gen_tok_s"):
        return 1.0, None
    tot, act = parse_params(cur["name"])
    fake = {"total_b": tot, "active_b": act, "ctx_max": 32768}
    est = estimate(fake, {"size": cur["size"]}, sp["budget"])
    if not est.get("tok_s"):
        return 1.0, None
    k = max(0.3, min(3.0, r["gen_tok_s"] / est["tok_s"]))
    return k, {"model": cur["name"], "measured": r["gen_tok_s"], "estimated": est["tok_s"], "factor": round(k, 2)}


def _or_index():
    """Optional: the host app's OpenRouter model list (model-catalog.json, refreshed by model_catalog.py), keyed by
    model name, for a one-line 'what it is for' and Artificial Analysis / Design Arena numbers on open-weight models."""
    d = _load(os.path.join(HERE, CFG.get("openrouter_catalog", "model-catalog.json")), None)
    out = {}
    for m in (d or {}).get("models", []):
        if m.get("open_weights") and m.get("or_id"):
            out[m["or_id"].split("/")[-1].lower()] = m
    return out


def ranked(sp=None):
    sp = sp or specs()
    cat = _load(CATALOG_FILE, None)
    if not cat:
        return {"models": [], "fetched": None, "benches": [[k, l] for k, l, _ in BENCHES]}
    b = sp["budget"]
    k, cal = calibration(sp)
    st = state()
    have = {(d["repo"], d["quant"]): i for i, d in st["downloads"].items() if d.get("done_at")}
    seen = st.get("seen", {})
    orx = _or_index()
    rows = []
    for e in cat["models"]:
        quants = []
        for qg in e["quants"].values():
            est = estimate(e, qg, b, k)
            quants.append({"quant": qg["quant"], "size": qg["size"], "bits": qg.get("bits"), "files": len(qg["files"]),
                           "downloaded": (e["repo"], qg["quant"]) in have, **est})
        quants.sort(key=lambda x: x["size"])
        best = pick_quant(quants)
        rows.append({k2: e.get(k2) for k2 in ("repo", "name", "author", "base", "license", "open_license", "downloads",
                                                "updated", "arch", "total_b", "active_b", "active_est", "ctx_max", "scores",
                                                "kv_per_token", "error", "traits", "created")} | {"quants": quants, "best": best,
                                                "first_seen": (seen.get(e["repo"]) or {}).get("first"), "changed": (seen.get(e["repo"]) or {}).get("changed"),
                                                "openrouter": _or_info(orx, e)})
    # quality: average percentile on each published coding/agent benchmark the model reports
    for key, _, _ in BENCHES:
        vals = sorted(r["scores"][key]["value"] for r in rows if key in r["scores"])
        for r in rows:
            if key in r["scores"] and len(vals) > 1:
                r.setdefault("_pct", []).append(vals.index(r["scores"][key]["value"]) / (len(vals) - 1))
    speeds = sorted(r["best"]["tok_s"] or 0 for r in rows if r["best"])
    for r in rows:
        p = r.pop("_pct", None)
        r["quality"] = round(100 * sum(p) / len(p)) if p else None
        bq = r["best"]
        fitrank = {"gpu": 0, "split": 1, "split-slow": 2, "no": 3}[bq["fit"]] if bq else 3
        sp_pct = (speeds.index(bq["tok_s"] or 0) / max(len(speeds) - 1, 1)) if bq else 0
        if r["quality"] is not None:
            q = r["quality"]
        else:   # no published coding/agent score: a size-based guess, capped so it never beats a known-good model
            import math
            tb, ab = r.get("total_b") or 1, r.get("active_b") or r.get("total_b") or 1
            q = max(0, min(40, 12 * math.log2(max(math.sqrt(tb * ab), 1))))
        usable = bq and bq["fit"] != "no" and (bq["tok_s"] or 0) >= 8
        r["score"] = round((0.65 * q + 35 * sp_pct) if usable else -1, 1)
        r["fit_rank"] = fitrank
        r["usable"] = bool(usable)
    rows.sort(key=lambda r: (not r["usable"], -r["score"]))
    return {"models": rows, "fetched": cat["fetched"], "calibration": cal, "refresh_hours": int(CFG.get("refresh_hours", 6)), "benches": [[k2, l] for k2, l, _ in BENCHES]}


def _or_info(orx, e):
    for k in ((e.get("base") or "").split("/")[-1].lower(), e["name"].lower()):
        m = orx.get(k)
        if m:
            b = m.get("bench") or {}
            return {"id": m["or_id"], "about": (m.get("good") or "")[:300], "intelligence_index": b.get("intelligence_index"),
                    "arena": sorted(b.get("arena") or [], key=lambda a: a.get("rank") or 999)[:3]}
    return None


def pick_quant(quants):
    """Best quant to suggest: the largest (highest quality) one that runs fully on the GPU at a usable context,
    else the largest that runs split at >= 10 tok/s, else the smallest."""
    if not quants:
        return None
    ok = [q for q in quants if q["fit"] == "gpu" and q["ctx"] >= 16384 and (q["bits"] or 0) >= 2.4]
    if ok:
        return max(ok, key=lambda q: q["size"])
    ok = [q for q in quants if q["fit"] in ("split", "split-slow") and (q["tok_s"] or 0) >= 10 and (q["bits"] or 0) >= 2.4]
    if ok:
        return max(ok, key=lambda q: q["size"])
    fits = [q for q in quants if q["fit"] != "no"]
    return max(fits, key=lambda q: q["tok_s"] or 0) if fits else quants[0]


# ------------------------------------------------------------------ jobs (download / benchmark / switch)
def busy():
    return JOB["status"] == "running"


def _start(kind, fn, *a):
    with _lock:
        if busy():
            return False, "Busy: %s. Wait for it or press Cancel." % JOB["kind"]
        JOB.update(kind=kind, status="running", log=[], progress=None, started=time.time(), cancel=False, result=None, error=None)
    def run():
        try:
            res = fn(*a)
            JOB["result"] = res
            JOB["status"] = "done"
        except Exception as e:  # noqa: BLE001
            log("Stopped: %s" % e)
            JOB["status"] = "failed"
            JOB["error"] = str(e)
    threading.Thread(target=run, daemon=True).start()
    return True, "started"


def cancel():
    JOB["cancel"] = True
    return True, "Cancelling..."


def _lookup(repo, quant):
    cat = _load(CATALOG_FILE, None) or {"models": []}
    for e in cat["models"]:
        if e["repo"] == repo and quant in e["quants"]:
            return e, e["quants"][quant]
    return None, None


def safe_name(s):
    return re.sub(r"[^\w.\-]+", "_", s)[:120]


def download_plan(repo, quant):
    e, qg = _lookup(repo, quant)
    if not e:
        return None
    sp = specs()
    dest = os.path.join(sp["models_dir"], safe_name(repo.split("/")[1]), safe_name(quant.replace("/", "_")))
    have = 0
    for f in qg["files"]:
        p = os.path.join(dest, os.path.basename(f["path"]))
        if os.path.isfile(p):
            have += os.path.getsize(p)
        elif os.path.isfile(p + ".part"):
            have += os.path.getsize(p + ".part")
    need = qg["size"] - have
    free = sp["disk_free"] or 0
    return {"repo": repo, "quant": quant, "size": qg["size"], "files": len(qg["files"]), "dest": dest,
            "already": have, "need": need, "disk_free": free, "ok": free - need > 2 * 2**30,
            "license": e["license"], "base": e["base"]}


def start_download(repo, quant, confirmed_size):
    plan = download_plan(repo, quant)
    if not plan:
        return False, "That model is not in the current list. Refresh the list first."
    if int(confirmed_size or 0) != plan["size"]:
        return False, "The size you confirmed does not match the file size. Reload and confirm again."
    if not plan["ok"]:
        return False, "Not enough disk space: %.1f GB needed, %.1f GB free (keeps 2 GB spare)." % (plan["need"] / 2**30, plan["disk_free"] / 2**30)
    return _start("download %s %s" % (repo.split("/")[1], quant), _download, repo, quant, plan)


def _sha256_file(path, h=None):
    h = h or hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 2**20), b""):
            h.update(chunk)
    return h


def _fetch(repo, files, dest, already=0):
    """Downloads files of a Hugging Face repository into `dest`, resuming and checking each one. Returns their paths."""
    os.makedirs(dest, exist_ok=True)
    done_bytes, total = 0, sum(f["size"] for f in files)
    t0 = time.time()
    paths = []
    for f in files:
        name = os.path.basename(f["path"])
        out = os.path.join(dest, name)
        paths.append(out)
        if os.path.isfile(out) and os.path.getsize(out) == f["size"]:
            log("%s is already here." % name)
            done_bytes += f["size"]
            continue
        part = out + ".part"
        have = os.path.getsize(part) if os.path.isfile(part) else 0
        h = hashlib.sha256()
        if have:
            log("Resuming %s at %.1f GB (checking the part already here)..." % (name, have / 2**30))
            _sha256_file(part, h)
        url = "%s/%s/resolve/main/%s" % (HF, repo, urllib.parse.quote(f["path"]))
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        if have:
            req.add_header("Range", "bytes=%d-" % have)
        log("Downloading %s (%.2f GB) from huggingface.co/%s" % (name, f["size"] / 2**30, repo))
        with urllib.request.urlopen(req, timeout=60) as r, open(part, "ab" if have else "wb") as fh:
            if have and r.status != 206:
                fh.seek(0)
                fh.truncate()
                h = hashlib.sha256()
                have = 0
            got = have
            while True:
                if JOB["cancel"]:
                    raise RuntimeError("cancelled (the part file is kept, so Download resumes where it stopped)")
                chunk = r.read(4 * 2**20)
                if not chunk:
                    break
                fh.write(chunk)
                h.update(chunk)
                got += len(chunk)
                el = max(time.time() - t0, 0.1)
                JOB["progress"] = {"done": done_bytes + got, "total": total, "rate": (done_bytes + got - already) / el, "file": name}
        if got != f["size"]:
            raise RuntimeError("%s is %d bytes, expected %d. Press Download again to resume." % (name, got, f["size"]))
        if f.get("sha256") and h.hexdigest() != f["sha256"]:
            os.remove(part)
            raise RuntimeError("%s failed its sha256 check and was deleted." % name)
        os.replace(part, out)
        log("%s done, sha256 matches Hugging Face." % name if f.get("sha256") else "%s done." % name)
        done_bytes += f["size"]
    return paths


def _download(repo, quant, plan):
    e, qg = _lookup(repo, quant)
    total = qg["size"]
    paths = _fetch(repo, qg["files"], plan["dest"], plan["already"])
    mid = safe_name("%s__%s" % (repo.replace("/", "__"), quant.replace("/", "_")))
    s = state()
    s["downloads"][mid] = {"repo": repo, "quant": quant, "dir": plan["dest"], "path": paths[0], "size": total,
                           "done_at": time.time(), "base": e.get("base"), "name": e["name"], "license": e["license"],
                           "total_b": e.get("total_b"), "active_b": e.get("active_b"), "ctx_max": e.get("ctx_max")}
    save_state(s)
    log("Ready: %s %s. Next: Benchmark it." % (e["name"], quant))
    return {"id": mid}


# ------------------------------------------------------------------ reading pictures (vision files)
def _repo_of(d):
    """The Hugging Face repository a model came from. For a file added by hand: the listed one that has the same file."""
    if d.get("repo"):
        return d["repo"]
    base = os.path.basename(d["path"]).lower()
    for e in (_load(CATALOG_FILE, None) or {"models": []})["models"]:
        if any(os.path.basename(f["path"]).lower() == base for g in e["quants"].values() for f in g["files"]):
            return e["repo"]
    return None


def pick_vision(tree):
    """The vision files worth offering from a repository's file list: a small one and the one in full quality."""
    fs = [{"path": f["path"], "size": f.get("size") or 0, "sha256": (f.get("lfs") or {}).get("oid")} for f in tree
          if f.get("type") == "file" and "mmproj" in os.path.basename(f.get("path", "")).lower() and f["path"].lower().endswith(".gguf")]
    if not fs:
        return []
    fs.sort(key=lambda f: f["size"])
    def named(q):
        return next((f for f in fs if re.search(r"[-_.]%s\.gguf$" % q, f["path"], re.I)), None)
    best = named("BF16") or named("F16") or fs[-1]
    out = [dict(best, label="Full quality")]
    if fs[0]["size"] < 0.8 * best["size"]:
        out.insert(0, dict(fs[0], label="Small"))
    return out


def _vision_type(repo, f, dest):
    """The kind of vision file (its projector type, from the first part of the file), or None when that cannot be read."""
    p = os.path.join(dest, os.path.basename(f["path"]))
    try:
        if os.path.isfile(p):
            with open(p, "rb") as fh:
                b = fh.read(65536)
        else:
            req = urllib.request.Request("%s/%s/resolve/main/%s" % (HF, repo, urllib.parse.quote(f["path"])),
                                         headers={"User-Agent": UA, "Range": "bytes=0-65535"})
            with urllib.request.urlopen(req, timeout=20) as r:
                b = r.read(65536)
    except Exception:  # noqa: BLE001
        return None
    m = re.search(rb"projector_type\x08\x00\x00\x00(.)\x00{7}", b, re.S)
    return b[m.end():m.end() + m.group(1)[0]].decode("utf-8", "replace") if m else None


def engine_knows(exe, kind):
    """Whether this llama.cpp has the reader for that kind of vision file. None when it cannot be told:
    compilers hide names shorter than 16 letters inside the code. Only a hint, so nothing is refused because of it."""
    d = os.path.dirname(exe or "")
    libs = [os.path.join(d, n) for n in _ls(d) if re.match(r"(lib)?mtmd.*\.(dll|so|dylib)", n, re.I)]
    if len(kind or "") < 16 or not libs:
        return None
    for p in libs:
        try:
            with open(p, "rb") as fh:
                if kind.encode() + b"\0" in fh.read():
                    return True
        except OSError:
            return None
    return False


def vision_options(mid):
    d = state()["downloads"].get(mid)
    if not d:
        return {"error": "That model is not in the list any more."}
    repo = _repo_of(d)
    if not repo:
        return {"error": "This file is not in the list of free models, so its vision file cannot be looked up."}
    try:
        opts = pick_vision(hf_json("/api/models/%s/tree/main?recursive=true" % repo))
    except Exception as e:  # noqa: BLE001
        return {"error": "Hugging Face did not answer: %s" % e}
    if not opts:
        return {"error": "This model cannot read pictures: its maker published no vision file."}
    for o in opts:
        p = os.path.join(d["dir"], os.path.basename(o["path"]))
        o["here"] = os.path.isfile(p) and os.path.getsize(p) == o["size"]
        o["on"] = o["here"] and os.path.normcase((d.get("vision") or {}).get("path") or "") == os.path.normcase(p)
    old = engine_knows(engine_of(d), _vision_type(repo, opts[0], d["dir"])) is False
    return {"repo": repo, "options": opts, "dest": d["dir"], "too_old": old}


def start_vision(mid, path):
    """Downloads one of the offered vision files (or takes the one already there) and switches it on for the model."""
    v = vision_options(mid)
    if v.get("error"):
        return False, v["error"]
    o = next((x for x in v["options"] if x["path"] == path), None)
    if not o:
        return False, "That file is not one of the choices."
    try:
        free = shutil.disk_usage(v["dest"]).free
    except OSError as e:
        return False, "The model's folder cannot be read: %s" % e
    if not o["here"] and free - o["size"] < 2 * 2**30:
        return False, "Not enough disk space: %.1f GB needed, %.1f GB free (keeps 2 GB spare)." % (o["size"] / 2**30, free / 2**30)
    return _start("add picture reading to " + label_of(state()["downloads"][mid]), _vision, mid, v["repo"], o, v["dest"])


def _vision(mid, repo, o, dest):
    part = os.path.join(dest, os.path.basename(o["path"]) + ".part")
    path = _fetch(repo, [o], dest, os.path.getsize(part) if os.path.isfile(part) else 0)[0]
    with _lock:
        s = state()
        d = s["downloads"][mid]
        d["vision"] = {"path": path, "size": o["size"], "label": o["label"]}
        save_state(s)
        running = s.get("active") == mid
    log("%s can read pictures now%s." % (label_of(d), ", from the next time you switch to it" if running else ""))
    return {"id": mid}


def vision_off(mid):
    with _lock:
        s = state()
        d = s["downloads"].get(mid)
        if not d or not d.pop("vision", None):
            return False, "Picture reading is not on for that model."
        save_state(s)
    return True, "Picture reading is off for %s from its next start. The file stays on disk." % label_of(d)


def _by_size():
    return sorted(gpus(), key=lambda x: -x["vram_total"])


def _comfy_holds():
    """{card name: bytes} that ComfyUI's image models take right now, as ComfyUI tells it. Empty when it is not open."""
    try:
        r = _http(str(CFG.get("comfy_url") or "http://127.0.0.1:8188").rstrip("/") + "/system_stats", timeout=3)
        return {str(d.get("name")): max(0, int(d.get("torch_vram_total") or 0)) for d in r.get("devices") or []}
    except Exception:  # noqa: BLE001
        return {}


def no_room(d, model_running):
    """Why a model that said what it needs (needs_gb) does not fit right now, or None. While another model still runs
    only ComfyUI's share is known; the rest is checked again when that model has stopped."""
    needs = d.get("needs_gb")
    if not needs:
        return None
    comfy = _comfy_holds()
    for g, need in zip(_by_size(), needs):
        held = next((b for n, b in comfy.items() if g["name"].lower() + " " in (n + " ").lower()), 0)
        free = g["vram_total"] - (held if model_running else g["vram_used"])
        if free < need * 2**30:
            why = "%s needs %.0f GB free on the %s, and only %.1f GB is." % (label_of(d), need, g["name"], free / 2**30)
            if held > 2**29 or comfy and not model_running:
                return why + " ComfyUI is open: free its memory or close it, then try again."
            return why + " Close the program that uses it, then try again."
    return None


def vision_setup(exe, vision, cards, spread=False):
    """(server settings, graphics cards to show it) for a model with a vision file. The vision part goes to a second
    card with room for it, so the biggest card stays free for the model; otherwise the processor does it (slower)."""
    if not vision or not os.path.isfile(vision["path"]):
        return [], None
    a = ["--mmproj", vision["path"], "--image-max-tokens", "1024"]
    g = _by_size()
    if spread:      # the model's own settings place it over the cards; pictures go to the last one
        return a + (["--mmproj-device", "CUDA%d" % (len(g) - 1)] if len(g) > 1 else []), None
    cuda = any(re.match(r"(lib)?ggml-cuda", f, re.I) for f in _ls(os.path.dirname(exe or "")))
    if cuda and (cards or CFG.get("gpus", "largest")) == "all":
        return a, None
    if cuda and len(g) > 1:
        second = max(g[1:], key=lambda x: x["vram_total"] - x["vram_used"])
        if second["vram_total"] - second["vram_used"] > vision["size"] + 1.5 * 2**30:
            return a + ["-dev", "CUDA0", "--mmproj-device", "CUDA1"], [g[0]["uuid"], second["uuid"]]
    return a + ["--no-mmproj-offload"], None


def delete_download(mid):
    s = state()
    d = s["downloads"].get(mid)
    if not d:
        return False, "Unknown model."
    if d.get("own"):
        return False, "That file was yours before Qwen Live. Take it off the list instead; the file stays."
    if s.get("active") == mid:
        return False, "That model is running now. Switch back to the default first."
    root = os.path.abspath(models_dir())
    target = os.path.abspath(d["dir"])
    if not target.startswith(root + os.sep):
        return False, "Refusing to delete outside the models folder."
    shutil.rmtree(target, ignore_errors=True)
    s["downloads"].pop(mid, None)
    save_state(s)
    return True, "Deleted %s (%.1f GB freed)." % (label_of(d), d["size"] / 2**30)


# ------------------------------------------------------------------ benchmark
def _port_open(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _http(url, body=None, timeout=900):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError("HTTP %d: %s" % (e.code, e.read().decode("utf-8", "replace")[:300])) from None


def _vram_used():
    return sum(g["vram_used"] for g in gpus())


SPEED_PROMPT = ("Here is a Python module. Summarise what it does in three sentences.\n\n```python\n" +
                "\n".join("def step_%d(state, dt):\n    \"\"\"Advance part %d of the simulation.\"\"\"\n    v = state.get('v%d', 0.0) + dt * %d.5\n"
                          "    state['v%d'] = v * 0.99\n    return state\n" % (i, i, i, i % 7, i) for i in range(70)) + "\n```")

ITEMS = [
    {"id": "write", "title": "Write a function from a spec",
     "prompt": "Write a Python function `parse_duration(text)` that turns strings like '1h30m', '45s', '2h 5s' or '90m' "
               "into a number of seconds (int). Allowed units: h, m, s, in any order, optional spaces. Raise ValueError "
               "for empty or invalid input such as 'abc', '5x' or '1h1h'. Reply with one ```python code block only.",
     "tests": "assert parse_duration('1h30m')==5400\nassert parse_duration('45s')==45\nassert parse_duration('2h 5s')==7205\n"
              "assert parse_duration('90m')==5400\nfor bad in ['', 'abc', '5x', '1h1h']:\n    try:\n        parse_duration(bad)\n"
              "    except ValueError:\n        pass\n    else:\n        raise AssertionError('no error for %r' % bad)\nprint('OK')"},
    {"id": "fix", "title": "Fix a bug from a failing test",
     "prompt": "This game code has a bug: the test below fails. Reply with the whole fixed file in one ```python code block.\n\n"
               "```python\ndef clamp(v, lo, hi):\n    return max(lo, min(v, hi))\n\n\nclass Player:\n    def __init__(self):\n"
               "        self.hp = 100\n        self.max_hp = 100\n\n    def heal(self, n):\n        self.hp = clamp(self.hp + n, 0, self.max_hp)\n\n"
               "    def damage(self, n, armor=0):\n        taken = n - armor\n        self.hp = clamp(self.hp - taken, 0, self.max_hp)\n        return taken\n```\n\n"
               "Failing test:\n```python\np = Player()\nassert p.damage(5, armor=10) == 0   # armor must never heal\nassert p.hp == 100\n```",
     "tests": "p = Player()\nassert p.damage(5, armor=10) == 0\nassert p.hp == 100\nassert p.damage(30, armor=10) == 20\nassert p.hp == 80\n"
              "p.heal(500)\nassert p.hp == 100\nassert p.damage(1000) == 1000 and p.hp == 0\nprint('OK')"},
    {"id": "edit", "title": "Edit a file with SEARCH/REPLACE blocks (agent style)",
     "file": "SCORES = []\n\n\ndef add_score(name, points):\n    SCORES.append((name, points))\n\n\ndef top(n=3):\n"
             "    return sorted(SCORES, key=lambda s: s[1], reverse=True)[:n]\n",
     "prompt": "Change this file so `add_score` ignores negative points (does not store them) and add a function "
               "`best_of(name)` that returns the highest score for that name, or None. Do not rewrite the file: reply only "
               "with one or more edit blocks in exactly this format:\n<<<<<<< SEARCH\n(exact lines from the file)\n=======\n"
               "(new lines)\n>>>>>>> REPLACE\n\nFile scores.py:\n```python\n{file}```",
     "tests": "add_score('a', 5); add_score('a', -3); add_score('b', 9); add_score('a', 7)\nassert len(SCORES) == 3\n"
              "assert best_of('a') == 7 and best_of('b') == 9 and best_of('zz') is None\nassert top(1) == [('b', 9)]\nprint('OK')"},
    {"id": "tool", "title": "Call a tool correctly",
     "prompt": "Open the project's settings file config/game.json and tell me which level the game starts on.",
     "tools": [{"type": "function", "function": {"name": "read_file", "description": "Read a text file from the project.",
                "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "Path relative to the project root"}},
                               "required": ["path"]}}},
               {"type": "function", "function": {"name": "list_files", "description": "List files in a folder.",
                "parameters": {"type": "object", "properties": {"folder": {"type": "string"}}, "required": ["folder"]}}}]},
]


def _code(text):
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text or "", re.S)
    return max(blocks, key=len) if blocks else (text or "")


def _apply_edits(src, reply):
    n = 0
    for s, r in re.findall(r"<<<<<<< SEARCH\n(.*?)\n=======\n(.*?)\n?>>>>>>> REPLACE", reply or "", re.S):
        if s not in src:
            raise ValueError("SEARCH text not found in the file")
        src = src.replace(s, r, 1)
        n += 1
    if not n:
        raise ValueError("no edit blocks")
    return src


def _run_py(code):
    d = tempfile.mkdtemp(prefix="modellab-")
    try:
        p = os.path.join(d, "t.py")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(code)
        r = subprocess.run([sys.executable, "-I", p], capture_output=True, timeout=20, cwd=d, creationflags=NO_WINDOW)
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        return r.returncode == 0 and "OK" in out, out[-400:]
    except subprocess.TimeoutExpired:
        return False, "timed out"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def run_suite(base_url, label, quick=False):
    """Speed + four loop-style coding items against an OpenAI-compatible llama-server."""
    res = {"label": label, "when": time.time(), "items": []}
    chat = base_url.rstrip("/") + "/v1/chat/completions"
    log("Speed test (about 3,000 prompt tokens, 200 written)...")
    sp = None
    for i in range(2):   # first run warms caches; keep the second
        r = _http(chat, {"messages": [{"role": "user", "content": SPEED_PROMPT}], "max_tokens": 200, "temperature": 0,
                         "chat_template_kwargs": {"enable_thinking": False}, "cache_prompt": False})
        sp = r.get("timings") or {}
        if JOB["cancel"]:
            raise RuntimeError("cancelled")
    res["prompt_tok_s"] = round(sp.get("prompt_per_second") or 0, 1)
    res["gen_tok_s"] = round(sp.get("predicted_per_second") or 0, 1)
    res["prompt_tokens"] = sp.get("prompt_n")
    log("Read %.0f tok/s, write %.1f tok/s." % (res["prompt_tok_s"], res["gen_tok_s"]))
    for it in ITEMS:
        if JOB["cancel"]:
            raise RuntimeError("cancelled")
        log("Item: %s..." % it["title"])
        t0 = time.time()
        prompt = it["prompt"].replace("{file}", it.get("file", ""))
        body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": 1500 if quick else 8192, "temperature": 0.6, "top_p": 0.95, "seed": 7}
        if quick:   # CPU test mode: no thinking, short answers, so it ends in minutes
            body["chat_template_kwargs"] = {"enable_thinking": False}
        if it.get("tools"):
            body["tools"] = it["tools"]
        ok, note, toks = False, "", 0
        try:
            r = _http(chat, body, timeout=900)
            msg = (r.get("choices") or [{}])[0].get("message") or {}
            toks = (r.get("usage") or {}).get("completion_tokens") or 0
            text = msg.get("content") or ""
            if it["id"] == "tool":
                calls = msg.get("tool_calls") or []
                c = calls[0]["function"] if calls else {}
                args = json.loads(c.get("arguments") or "{}") if isinstance(c.get("arguments"), str) else (c.get("arguments") or {})
                ok = c.get("name") == "read_file" and str(args.get("path", "")).replace("\\", "/").lstrip("./") == "config/game.json"
                note = "called %s(%s)" % (c.get("name"), json.dumps(args)[:80]) if calls else "no tool call: " + text[:120]
            elif it["id"] == "edit":
                try:
                    new = _apply_edits(it["file"], text)
                    ok, note = _run_py(new + "\n" + it["tests"])
                except ValueError as ex:
                    note = str(ex)
            else:
                ok, note = _run_py(_code(text) + "\n\n" + it["tests"])
        except Exception as ex:  # noqa: BLE001
            note = "error: %s" % ex
        secs = round(time.time() - t0, 1)
        res["items"].append({"id": it["id"], "title": it["title"], "pass": bool(ok), "secs": secs, "tokens": toks, "note": note.strip()[-200:]})
        log("  %s in %.0f s" % ("PASS" if ok else "FAIL", secs))
    res["passed"] = sum(1 for x in res["items"] if x["pass"])
    res["total"] = len(res["items"])
    res["item_secs"] = round(sum(x["secs"] for x in res["items"]), 1)
    return res


def _gpu_env(cards=None):
    env = dict(os.environ)
    g = gpus()
    if g and (cards or CFG.get("gpus", "largest")) != "all":
        env["CUDA_VISIBLE_DEVICES"] = max(g, key=lambda x: x["vram_total"])["uuid"]
    return env


def server_args(path, port, ctx, cpu=False, extra=None):
    if extra and not cpu:    # settings the user wrote for this model in config.json
        return ["-m", path, "--port", str(port), "--host", "127.0.0.1", "-c", str(ctx)] + list(extra)
    a = ["-m", path, "--port", str(port), "--host", "127.0.0.1", "-c", str(ctx), "-np", "1", "--jinja",
         "-ctk", "q8_0", "-ctv", "q8_0", "--no-webui"]
    if cpu:
        return a + ["-ngl", "0", "--fit", "off", "-t", "2"]
    return a + ["-fa", "on", "--fit", "on", "-fitt", "1024"]


def _launch(exe, path, port, ctx, logname, console=False, extra=None, cards=None, vision=None, spread=False):
    more, show = vision_setup(exe, vision, cards, spread)
    args = [exe] + server_args(path, port, ctx, extra=extra) + more
    env = _gpu_env(cards)
    if spread:
        show = [x["uuid"] for x in _by_size()]
    if show:
        env["CUDA_VISIBLE_DEVICES"] = ",".join(show)
    logf = os.path.join(DATA, logname)
    if console:
        bat = os.path.join(DATA, "run-model.bat")
        with open(bat, "w", encoding="utf-8", newline="") as fh:
            fh.write("@echo off\r\nchcp 65001 >nul\r\ntitle Model Lab: %s\r\n" % os.path.basename(path))
            if "CUDA_VISIBLE_DEVICES" in env:
                fh.write("set CUDA_VISIBLE_DEVICES=%s\r\n" % env["CUDA_VISIBLE_DEVICES"])
            fh.write(subprocess.list2cmdline(args).replace("%", "%%") + "\r\n")
        return subprocess.Popen(["cmd", "/c", bat], creationflags=NEW_CONSOLE)
    fh = open(logf, "w", encoding="utf-8", errors="replace")
    return subprocess.Popen(args, stdout=fh, stderr=subprocess.STDOUT, env=env, creationflags=NO_WINDOW)


def _wait_health(port, secs, proc=None):
    end = time.time() + secs
    while time.time() < end:
        if JOB["cancel"]:
            return False
        if proc is not None and proc.poll() is not None:
            return False
        try:
            if _http("http://127.0.0.1:%d/health" % port, timeout=3).get("status") == "ok":
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
    return False


def start_bench(mid, cpu_only=False):
    s = state()
    d = s["downloads"].get(mid)
    if not d:
        return False, "Download the model first."
    if HOOKS.get("loop_running") and HOOKS["loop_running"]():
        return False, "The work loop is running. Use 'Stop after this task' first: the benchmark needs the graphics card for a few minutes."
    if not cpu_only and _no_way_back():
        return False, _no_way_back()
    return _start("benchmark " + label_of(d), _bench, mid, cpu_only)


def start_bench_current():
    if not serving():
        return False, "No model is running."
    if HOOKS.get("loop_running") and HOOKS["loop_running"]():
        return False, "The work loop is running; a benchmark now would slow it and skew the numbers. Stop after this task first."
    return _start("benchmark the running model", _bench_current)


def _bench_current():
    cur = serving()
    res = run_suite("http://127.0.0.1:%d" % cur["port"], cur["name"])
    res.update(model=cur["name"], size=cur["size"])
    s = state()
    s["bench"][cur["key"]] = res
    save_state(s)
    log("Done: %d/%d items passed, write %.1f tok/s." % (res["passed"], res["total"], res["gen_tok_s"]))
    return {"key": cur["key"]}


def _bench(mid, cpu_only):
    s = state()
    d = s["downloads"][mid]
    lp = llama_proc()
    exe = d["exe"] if d.get("exe") and os.path.isfile(d["exe"]) else llama_exe(lp)
    if not exe:
        raise RuntimeError("No llama-server found. Set modellab.llama_server_exe in config.json.")
    out = {"candidate": None, "baseline": None}
    restart = False
    now = serving()
    if now and not cpu_only:
        cur = dict(now, path=None)
        if cur["key"] != model_key(d["path"]):
            log("Measuring the current model first (%s) for a fair comparison..." % cur["name"])
            base = run_suite("http://127.0.0.1:%d" % now["port"], cur["name"])
            base.update(model=cur["name"], path=cur["path"], size=cur["size"], ctx=None)
            s = state()
            s["bench"][cur["key"]] = base
            save_state(s)
            out["baseline"] = cur["key"]
        log("Stopping the current model so the test model gets the graphics card...")
        restart = True
        _stop_main()
    port = int(CFG.get("bench_port", 8091))
    proc = None
    try:
        log("Starting %s on port %d (auto-fit to this PC)..." % (label_of(d), port))
        v0 = _vram_used()
        if cpu_only:
            args = [exe] + server_args(d["path"], port, 8192, cpu=True)
            env = dict(os.environ, CUDA_VISIBLE_DEVICES="")
            proc = subprocess.Popen(args, stdout=open(os.path.join(DATA, "bench-server.log"), "w"), stderr=subprocess.STDOUT,
                                    env=env, creationflags=NO_WINDOW | 0x4000)   # below-normal priority
        else:
            proc = _launch(exe, d["path"], port, 16384, "bench-server.log", extra=d.get("args"), spread=d.get("gpus") == "all")
        t0 = time.time()
        if not _wait_health(port, 900, proc):
            tail = ""
            try:
                with open(os.path.join(DATA, "bench-server.log"), encoding="utf-8", errors="replace") as fh:
                    tail = fh.read()[-600:]
            except OSError:
                pass
            raise RuntimeError("the test model did not start. Server log end: " + tail)
        load = round(time.time() - t0, 1)
        log("Loaded in %.0f s." % load)
        res = run_suite("http://127.0.0.1:%d" % port, label_of(d), quick=cpu_only)
        res.update(model=label_of(d), path=d["path"], size=d["size"], load_s=load, ctx=8192 if cpu_only else 16384,
                   vram_added=round(max(_vram_used() - v0, 0) / 2**30, 2), cpu_only=cpu_only, id=mid)
        s = state()
        s["bench"][model_key(d["path"])] = res
        save_state(s)
        out["candidate"] = model_key(d["path"])
        log("Done: %d/%d items passed, write %.1f tok/s." % (res["passed"], res["total"], res["gen_tok_s"]))
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(20)
            except Exception:  # noqa: BLE001
                proc.kill()
        if restart:
            log("Starting your default model again...")
            HOOKS["start_default"]()
            log("Default model is back." if _port_open(main_port()) else "The default model did not come back by itself. Start it from Control.")
    return out


# ------------------------------------------------------------------ the full benchmark (fullbench.py)
def hardware():
    """What a result was measured on (kept with the result)."""
    sp = specs()
    return {"gpus": ["%s %.0f GB" % (g["name"], g["vram_total"] / 2**30) for g in sp["gpus"]], "cpu": sp["cpu"].get("name"),
            "ram": round((sp["ram_total"] or 0) / 2**30), "ram_mts": sp.get("ram_mts")}


def start_full(ids, full, repeat, limit_min, cards):
    """ids: "default" (your usual model) and/or ids from the list of picks, tested one after the other."""
    s = state()
    ids = [i for i in dict.fromkeys(ids if isinstance(ids, list) else []) if i == "default" or i in s["downloads"]]
    if not ids:
        return False, "Tick at least one model."
    if HOOKS.get("loop_running") and HOOKS["loop_running"]():
        return False, "The work loop is running. Use 'Stop after this task' first: the benchmark needs the graphics card."
    n = fullbench.node()
    if n.get("error"):
        return False, n["error"]
    if any(i != "default" for i in ids) and not all(engine_of(state()["downloads"].get(i) or {}) for i in ids if i != "default"):
        return False, "No llama-server found. Set modellab.llama_server_exe in config.json."
    if any(i != "default" for i in ids) and _no_way_back():
        return False, _no_way_back()
    try:
        repeat, limit_min = int(repeat or 1), int(limit_min or 8)
    except (TypeError, ValueError):
        return False, "Those settings are not numbers."
    if repeat not in (1, 2, 3) or limit_min not in fullbench.LIMITS:
        return False, "Those settings are not possible."
    ids.sort(key=lambda i: i != "default")      # the usual model first, while it is still loaded
    return _start("benchmark %d model%s" % (len(ids), "" if len(ids) == 1 else "s"), _full, ids, bool(full), repeat, limit_min, "all" if cards == "all" else "largest")


def _server_ctx(port):
    """The context size of a llama.cpp server, or None when it does not say."""
    try:
        r = _http("http://127.0.0.1:%d/props" % port, timeout=5)
        return int((r.get("default_generation_settings") or {}).get("n_ctx") or r.get("n_ctx") or 0) or None
    except Exception:  # noqa: BLE001
        return None


def _keep_full(key, res, **info):
    res.update(info, hardware=hardware())
    with _lock:
        s = state()
        old = s.setdefault("full", {}).get(key) or {}
        old[res["set"]] = res             # the latest short and the latest full run of each model
        s["full"][key] = old
        save_state(s)
        with open(os.path.join(DATA, "benchmarks.jsonl"), "a", encoding="utf-8") as fh:   # every run ever, for comparing later
            fh.write(json.dumps(dict(res, key=key)) + "\n")


def _full(ids, full, repeat, limit_min, cards):
    n = len(fullbench.pick(full)) * repeat
    was, picked = serving(), state().get("active")
    stopped, tested, problems = False, [], []

    def one(i, base, name, **kw):
        def step(done, total):
            JOB["progress"] = {"tasks_done": i * n + done, "tasks_total": len(ids) * n, "model": name, "model_no": i + 1, "models": len(ids)}
        log("%s: %d tasks, at most %d minutes each." % (name, n, limit_min))
        res = fullbench.run(base, full, repeat, limit_min, log=log, cancelled=lambda: JOB["cancel"], step=step, **kw)
        tested.append(name)
        return res

    def free_main():
        nonlocal stopped
        if not stopped and _port_open(main_port()):
            log("Stopping the running model so the next one gets the graphics card...")
            stopped = True
            _stop_main()
    try:
        for i, mid in enumerate(ids):
            if JOB["cancel"]:
                raise RuntimeError("cancelled")
            try:
                if mid == "default":
                    if picked or not was:       # something else, or nothing, is running: start the usual model for its turn
                        if was:
                            free_main()
                        log("Starting your default model...")
                        stopped = True
                        HOOKS["start_default"]()
                    now = serving()
                    if not now:
                        raise RuntimeError("your default model did not start")
                    res = one(i, "http://127.0.0.1:%d" % now["port"], now["name"], ctx=_server_ctx(now["port"]))
                    _keep_full("default", res, model=now["name"], size=now.get("size"), cards="your own settings")
                    if picked or not was:
                        stopped = False         # it is running now, so the next model has to stop it
                    continue
                free_main()
                d = state()["downloads"][mid]
                if no_room(d, False):
                    raise RuntimeError(no_room(d, False))
                port = int(CFG.get("bench_port", 8091))
                if _port_open(port):
                    raise RuntimeError("port %d is in use by another program. Set modellab.bench_port in config.json" % port)
                want = fullbench.FULL_CTX if full else fullbench.SHORT_CTX
                sizes = [d["ctx"]] if d.get("ctx") else [want] if want == fullbench.SHORT_CTX else [want, fullbench.SHORT_CTX]
                proc = None
                try:
                    for ctx in sizes:
                        log("Starting %s with a context of %d..." % (label_of(d), ctx))
                        t0, v0 = time.time(), _vram_used()
                        proc = _launch(engine_of(d), d["path"], port, ctx, "bench-server.log", extra=d.get("args"), cards=cards, spread=d.get("gpus") == "all")
                        if _wait_health(port, 900, proc):
                            break
                        _end(proc)
                        if JOB["cancel"]:
                            raise fullbench.Cancelled()
                    else:
                        raise RuntimeError("it did not start. The end of its log: " + _tail("bench-server.log"))
                    load = round(time.time() - t0, 1)
                    vram = max(_vram_used() - v0, 0)
                    res = one(i, "http://127.0.0.1:%d" % port, label_of(d), ctx=ctx)
                finally:
                    _end(proc)
                _keep_full(mid, res, model=label_of(d), size=d["size"], load_s=load, vram=vram, cards="all cards" if cards == "all" else "one card")
            except fullbench.Cancelled:
                raise RuntimeError("cancelled") from None
            except Exception as e:  # noqa: BLE001  one model that fails must not cost the others their turn
                if JOB["cancel"]:
                    raise
                problems.append(str(e))
                log("This model could not be tested: %s" % e)
    finally:
        cancelled, JOB["cancel"] = JOB["cancel"], False      # so that starting the normal model again is not cancelled too
        try:
            if was and picked and (stopped or "default" in ids):
                d = state()["downloads"].get(picked)
                log("Starting %s again, as before the benchmark..." % (label_of(d) if d else "your default model"))
                if _port_open(main_port()):
                    _stop_main()
                _use(picked, state().get("active_ctx") or d.get("ctx") or 32768) if d else HOOKS["start_default"]()
            elif was and stopped:
                log("Starting your default model again...")
                HOOKS["start_default"]()
                log("Your default model is back." if _port_open(main_port()) else "Your default model did not come back by itself. Start it from Control.")
            elif not was and _port_open(main_port()):
                log("No model was running before the benchmark, so the default model is stopped again.")
                _stop_main()
        finally:
            JOB["cancel"] = cancelled
    if not tested:
        raise RuntimeError(problems[0] if problems else "nothing was tested")
    log("Benchmark finished: %s. The results are in the table." % ", ".join(tested))
    return {"tested": tested, "problems": problems}


def _tail(name):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8", errors="replace") as fh:
            return fh.read()[-600:]
    except OSError:
        return "(no log)"


def _end(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(20)
        except Exception:  # noqa: BLE001
            proc.kill()
            proc.wait(20)


# ------------------------------------------------------------------ switch / fallback
def _no_way_back():
    """A reason not to stop the running model: nothing here knows how to start it again (no mode button yet)."""
    if _port_open(main_port()) and HOOKS.get("has_default") and not HOOKS["has_default"]():
        return ("Qwen Live does not know how to start your current model again, so it will not stop it. Make a mode button on the Setup tab "
                "first, or stop that model yourself and try again.")
    return None


def _stop_main():
    HOOKS["stop_main"]()
    for _ in range(30):
        if not _port_open(main_port()):
            return
        time.sleep(1)
    raise RuntimeError("the current model did not stop. Close its window yourself, then try again.")


def start_use(mid, ctx=None):
    s = state()
    d = s["downloads"].get(mid)
    if not d:
        return False, "That model is not in the list any more."
    if not os.path.isfile(d["path"]):
        return False, "The model file is gone: %s" % d["path"]
    if not engine_of(d):
        return False, "No llama-server found. Set modellab.llama_server_exe in config.json."
    if HOOKS.get("loop_running") and HOOKS["loop_running"]():
        return False, "The work loop is running. Use 'Stop after this task' first, then switch."
    if _no_way_back():
        return False, _no_way_back()
    full = no_room(d, _port_open(main_port()))
    if full:
        return False, full
    return _start("switch to " + label_of(d), _use, mid, max(2048, int(ctx or d.get("ctx") or 32768)))


def _use(mid, ctx):
    s = state()
    d = s["downloads"][mid]
    exe = engine_of(d)
    port = main_port()
    log("Stopping the current model...")
    _stop_main()
    full = no_room(d, False)
    if full:
        time.sleep(3)       # graphics memory comes back a moment after a program ends
        full = no_room(d, False)
    if full:
        log(full + " Bringing the default model back...")
        HOOKS["start_default"]()
        raise RuntimeError(full)
    log("Starting %s on port %d with %d context. Big models take a minute or two..." % (label_of(d), port, ctx))
    proc = _launch(exe, d["path"], port, ctx, "main-server.log", console=True, extra=d.get("args"), vision=d.get("vision"), spread=d.get("gpus") == "all")
    ok = _wait_health(port, 900, proc)
    if not ok and d.get("vision") and not JOB["cancel"]:
        log("It did not start with its vision file. Trying without picture reading...")
        _stop_main()
        proc = _launch(exe, d["path"], port, ctx, "main-server.log", console=True, extra=d.get("args"), spread=d.get("gpus") == "all")
        ok = _wait_health(port, 900, proc)
        if ok:
            log("It runs, but cannot read pictures. A newer llama.cpp or the small vision file may help.")
    if not ok:
        log("It did not start. Bringing the default model back...")
        try:
            _stop_main()
        finally:
            HOOKS["start_default"]()
        raise RuntimeError("%s, so your default model was started again" % ("switching was cancelled" if JOB["cancel"] else "the model did not start"))
    s = state()
    s["active"] = mid
    s["active_ctx"] = ctx
    save_state(s)
    log("Now running %s. 'Back to default' switches back in one click." % label_of(d))
    return {"active": mid}


def start_restore():
    if HOOKS.get("loop_running") and HOOKS["loop_running"]():
        return False, "The work loop is running. Use 'Stop after this task' first, then switch."
    return _start("back to the default model", _restore)


def _restore():
    log("Stopping the picked model and starting your default model...")
    _stop_main()
    time.sleep(2)
    HOOKS["start_default"]()
    s = state()
    s["active"] = None
    save_state(s)
    log("Default model is running." if _port_open(main_port()) else "The default did not answer yet. Check its window.")
    return {"active": None}



# ------------------------------------------------------------------ real-user reports from the internet
REPORT_TTL = 24 * 3600
RATE_RX = re.compile(r"(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:tok(?:en)?s?\s*/\s*s(?:ec)?|t/s|tps\b|tokens?\s+per\s+sec)", re.I)
HW_RX = re.compile(r"\b(?:RTX\s?(?:PRO\s?)?\d{4}(?:\s?(?:Ti|SUPER|Super|Ada))*|GTX\s?\d{3,4}(?:\s?Ti)?|RX\s?\d{4}(?:\s?(?:XTX|XT|GRE))?|"
                    r"Radeon\s?(?:AI\s?)?PRO\s?\w+|Arc\s?[AB]\d{3}|M[1-5]\s?(?:Pro|Max|Ultra)|Strix\s?Halo|DGX\s?Spark|"
                    r"[AH]100|L40S?|A6000|P40|(?<!\d)[2-5]0[6-9]0(?:\s?Ti)?|Ryzen\s?\d\s?\w*\s?\d{3,4}\w*|i[3579]-\d{4,5}\w*|"
                    r"\d{1,3}\s?GB\s?(?:of\s)?(?:VRAM|RAM|DDR\d|unified))\b", re.I)
REPORT_TITLE_RX = re.compile(r"bench|t/s|tok|speed|perf|fast|slow|rtx|gpu|vram|\d{4}\b|mac|test|run", re.I)


def _family(name):
    """'Qwen3.8-27B-Instruct' -> 'Qwen3.8-27B' (what users write in posts)."""
    m = re.match(r"(.+?-\d+(?:\.\d+)?B(?:-A\d+(?:\.\d+)?B)?)", name or "", re.I)
    return m.group(1) if m else (name or "")


def _extract(text):
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text or "")       # drop images
    text = re.sub(r"```.*?```", " ", text, flags=re.S)                 # and code/log blocks
    text = re.sub(r"[*_#>]{1,3}", "", text)
    sents = re.split(r"(?<=[.!?\n])\s+", text)
    hits = []
    for sn in sents:
        if sn.count("|") > 3 or sn.count("`") > 4:
            continue   # table rows and logs read badly as quotes; their numbers still count below
        if RATE_RX.search(sn) and len(hits) < 2:
            hits.append(re.sub(r"\s+", " ", sn).strip()[:260])
    rates = [float(x.replace(",", ".")) for x in RATE_RX.findall(text)][:12]
    hw = []
    for h in HW_RX.findall(text):
        h = re.sub(r"\s+", " ", h).strip()
        if h.lower() not in (x.lower() for x in hw):
            hw.append(h)
    return hits, rates, hw[:8]


def _report(source, title, url, date, author, text, my_gpus):
    hits, rates, hw = _extract(text)
    if not rates:
        return None
    mine = [g for g in my_gpus if any(re.sub(r"\D", "", g) and re.sub(r"\D", "", g) in re.sub(r"\D", "", h) and
                                       g.split()[-1].lower() in h.lower() for h in hw)]
    return {"source": source, "title": (title or "")[:140], "url": url, "date": (date or "")[:10], "author": author,
            "quotes": hits, "rates": rates, "hardware": hw, "same_gpu": bool(mine)}


def user_reports(repo, refresh=False):
    cat = _load(CATALOG_FILE, None) or {"models": []}
    e = next((m for m in cat["models"] if m["repo"] == repo), None)
    if not e:
        return {"error": "not in the list"}
    os.makedirs(os.path.join(DATA, "reports"), exist_ok=True)
    cache = os.path.join(DATA, "reports", safe_name(repo) + ".json")
    old = _load(cache, None)
    if old and not refresh and time.time() - old.get("fetched", 0) < REPORT_TTL:
        return old
    my_gpus = [g["name"] for g in gpus()]
    fam = _family(e["name"])
    out, notes = [], []
    # 1) Hugging Face community discussions on the GGUF repo and on the original model
    for r in [repo] + ([e["base"]] if e.get("base") else []):
        try:
            lst = hf_json("/api/models/%s/discussions?p=0" % r).get("discussions", [])
        except Exception as ex:  # noqa: BLE001
            notes.append("Hugging Face discussions for %s: %s" % (r, ex))
            continue
        cands = [d for d in lst if not d.get("isPullRequest") and REPORT_TITLE_RX.search(d.get("title", ""))][:8]
        for d in cands:
            try:
                full = hf_json("/api/models/%s/discussions/%d" % (r, d["num"]))
            except Exception:  # noqa: BLE001
                continue
            for ev in full.get("events", []):
                if ev.get("type") != "comment":
                    continue
                raw = ((ev.get("data") or {}).get("latest") or {}).get("raw") or ""
                rep = _report("Hugging Face discussion", full.get("title"), "%s/%s/discussions/%d" % (HF, r, d["num"]),
                              ev.get("createdAt"), (ev.get("author") or {}).get("name"), raw, my_gpus)
                if rep:
                    out.append(rep)
    # 2) llama.cpp GitHub issues and discussions that name the model and a speed
    try:
        qs = urllib.parse.quote('repo:ggml-org/llama.cpp "%s" in:title,body' % fam)
        req = urllib.request.Request("https://api.github.com/search/issues?q=%s&sort=created&order=desc&per_page=15" % qs,
                                     headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            items = json.loads(resp.read().decode("utf-8")).get("items", [])
        for it in items:
            body = it.get("body") or ""
            if fam.lower() not in (it.get("title", "") + body).lower():
                continue
            rep = _report("llama.cpp GitHub", it.get("title"), it.get("html_url"), it.get("created_at"),
                          (it.get("user") or {}).get("login"), body, my_gpus)
            if rep:
                out.append(rep)
    except Exception as ex:  # noqa: BLE001
        notes.append("GitHub search: %s" % ex)
    notes.append("Reddit (r/LocalLLaMA) refuses automated readers (HTTP 403), so it is not searched here.")
    out.sort(key=lambda r: (not r["same_gpu"], r["date"] and -int(r["date"].replace("-", "") or 0)))
    res = {"repo": repo, "family": fam, "fetched": time.time(), "reports": out[:20], "notes": notes, "my_gpus": my_gpus}
    _save(cache, res)
    return res



# ------------------------------------------------------------------ installed models (install / uninstall)
def _ls(d):
    try:
        return os.listdir(d)
    except OSError:
        return []


def _protected():
    """Folders the user marked as their default/fallback models (config modellab.protected), normalised."""
    return [os.path.normcase(os.path.abspath(x)) for x in (CFG.get("protected") or [])]


def installed():
    root = models_dir()
    cur = current_model()
    cur_dir = os.path.normcase(os.path.dirname(os.path.abspath(cur["path"]))) if cur else None
    prot = _protected()
    st = state()
    by_dir = {os.path.normcase(os.path.abspath(d["dir"])): i for i, d in st["downloads"].items()
              if not d.get("own") or len([f for f in _ls(d["dir"]) if _is_main_gguf(f)]) == 1}
    groups = {}
    if os.path.isdir(root):
        for dp, dns, fns in os.walk(root):
            if dp[len(root):].count(os.sep) >= 3:
                dns[:] = []
            for f in fns:
                if not f.lower().endswith((".gguf", ".gguf.part")):
                    continue
                full = os.path.join(dp, f)
                try:
                    stt = os.stat(full)
                except OSError:
                    continue
                g = groups.setdefault(dp, {"dir": dp, "files": [], "size": 0, "frees": 0, "shared": 0, "partial": False})
                g["files"].append(f)
                g["size"] += stt.st_size
                if stt.st_nlink > 1:
                    g["shared"] += stt.st_size     # hardlinked to another folder: deleting here frees nothing
                else:
                    g["frees"] += stt.st_size
                g["partial"] = g["partial"] or f.endswith(".part")
    out = []
    for dp, g in groups.items():
        key = os.path.normcase(os.path.abspath(dp))
        main = [f for f in g["files"] if "mmproj" not in f.lower() and f.lower().endswith(".gguf")]
        g["name"] = os.path.relpath(dp, root)
        g["only_projector"] = not main and bool(g["files"])
        g["running"] = bool(cur_dir and key == cur_dir)
        g["protected"] = any(key == p or key.startswith(p + os.sep) for p in prot)
        g["lab_id"] = by_dir.get(key)
        g["bench"] = st["bench"].get(model_key(main[0])) if main else None
        loadable = sorted(f for f in main if _is_main_gguf(f))
        g["file"] = os.path.join(dp, loadable[0]) if loadable else None
        g["name"] = "models folder" if g["name"] == "." else g["name"]
        out.append(g)
    for mid, d in st["downloads"].items():
        if d.get("own") and not any(g["lab_id"] == mid for g in out):   # added files outside the models folder
            there = os.path.isfile(d["path"])
            out.append({"dir": d["dir"], "files": [os.path.basename(d["path"])], "size": d["size"], "frees": 0, "shared": 0, "partial": False,
                        "name": label_of(d), "own": True, "missing": not there, "only_projector": False, "protected": False, "lab_id": mid,
                        "running": bool(cur and os.path.normcase(cur["path"]) == os.path.normcase(d["path"])),
                        "file": d["path"], "bench": st["bench"].get(model_key(d["path"]))})
    out.sort(key=lambda g: (not g["running"], not g["protected"], g["name"].lower()))
    du = None
    try:
        du = shutil.disk_usage(root)
    except OSError:
        pass
    return {"root": root, "models": out, "disk_free": du.free if du else None, "disk_total": du.total if du else None}


def uninstall(folder, confirm, force=False):
    inv = installed()
    key = os.path.normcase(os.path.abspath(folder or ""))
    g = next((m for m in inv["models"] if os.path.normcase(os.path.abspath(m["dir"])) == key), None)
    if not g or g.get("own"):
        return False, "That folder is not one of the installed models."
    if not confirm:
        return False, "Confirm first."
    if g["running"]:
        return False, "This model is running now. Switch to another model first."
    if g["protected"] and not force:
        return False, "This is your default or fallback model. Confirm the extra warning to delete it anyway."
    if busy() and JOB["kind"] and g["name"].split(os.sep)[0].lower() in JOB["kind"].lower():
        return False, "It is being downloaded or tested right now."
    freed = 0
    for f in g["files"]:
        p = os.path.join(g["dir"], f)
        try:
            n = os.stat(p).st_nlink
            sz = os.path.getsize(p)
            os.remove(p)
            freed += sz if n == 1 else 0
        except OSError as ex:
            return False, "Could not delete %s: %s" % (f, ex)
    try:
        if not os.listdir(g["dir"]):
            os.rmdir(g["dir"])
            parent = os.path.dirname(g["dir"])
            if os.path.normcase(parent) != os.path.normcase(inv["root"]) and not os.listdir(parent):
                os.rmdir(parent)
    except OSError:
        pass
    s = state()
    if g["lab_id"]:
        s["downloads"].pop(g["lab_id"], None)
        save_state(s)
    return True, "Uninstalled %s: %.1f GB freed." % (g["name"], freed / 2**30)


# ------------------------------------------------------------------ HTTP glue
def view(fetch=True):
    if fetch and not os.path.isfile(CATALOG_FILE) and not _catalog_job["running"] and not _catalog_job.get("error"):
        refresh_catalog()   # first time the Models tab is opened
    sp = specs()
    r = ranked(sp)
    st = state()
    cur = sp.get("current")
    if st.get("active") and not busy() and (not cur or cur.get("lab_model") != st["active"]):
        st["active"] = None   # the default (or something else) is running again
        save_state(st)
    return {"specs": sp, "catalog": r, "catalog_job": dict(_catalog_job), "downloads": st["downloads"], "bench": st["bench"],
            "active": st.get("active"), "job": {k: JOB.get(k) for k in ("kind", "status", "log", "progress", "started", "error")},
            "loop_running": bool(HOOKS.get("loop_running") and HOOKS["loop_running"]()), "installed": installed(), "serving": serving(),
            "full": st.get("full") or {}, "full_info": {"version": fullbench.VERSION, "short": len(fullbench.SHORT), "full": 20, "limits": fullbench.LIMITS,
                                                       "node": fullbench.node().get("error")}}


def handle_get(path, q):
    if path == "/api/models":
        return view(fetch=q.get("card") != "1")   # the Control tab card never starts the first download of the list
    if path == "/api/models/job":
        return {k: JOB.get(k) for k in ("kind", "status", "log", "progress", "started", "error")}
    if path == "/api/models/installed":
        return installed()
    if path == "/api/models/reports":
        return user_reports(q.get("repo", ""), q.get("refresh") == "1")
    if path == "/api/models/vision":
        return vision_options(q.get("id", ""))
    if path == "/api/models/plan":
        return download_plan(q.get("repo", ""), q.get("quant", "")) or {"error": "not in the list"}
    return None


def handle_post(path, body):
    a = body.get("action")
    if a == "refresh":
        return {"ok": refresh_catalog(), "msg": "Reading the latest models from Hugging Face (about a minute)..."}
    if a == "download":
        ok, msg = start_download(body.get("repo", ""), body.get("quant", ""), body.get("size"))
        return {"ok": ok, "msg": msg}
    if a == "bench":
        ok, msg = start_bench(body.get("id", ""), bool(body.get("cpu_only")))
        return {"ok": ok, "msg": msg}
    if a == "full":
        ok, msg = start_full(body.get("ids"), body.get("full"), body.get("repeat"), body.get("limit_min"), body.get("cards"))
        return {"ok": ok, "msg": msg}
    if a == "full_forget":
        with _lock:
            s = state()
            gone = (s.get("full") or {}).pop(str(body.get("key", "")), None)
            save_state(s)
        return {"ok": bool(gone), "msg": "Taken out of the table." if gone else "Not in the table."}
    if a == "bench_current":
        ok, msg = start_bench_current()
        return {"ok": ok, "msg": msg}
    if a == "use":
        ok, msg = start_use(body.get("id", ""), body.get("ctx"))
        return {"ok": ok, "msg": msg}
    if a == "add":
        ok, msg = add_model(body.get("file"), body.get("name"), body.get("ctx"))
        return {"ok": ok, "msg": msg}
    if a == "vision":
        ok, msg = start_vision(body.get("id", ""), body.get("path"))
        return {"ok": ok, "msg": msg}
    if a == "vision_off":
        ok, msg = vision_off(body.get("id", ""))
        return {"ok": ok, "msg": msg}
    if a == "forget":
        ok, msg = forget_model(body.get("id", ""))
        return {"ok": ok, "msg": msg}
    if a == "restore":
        ok, msg = start_restore()
        return {"ok": ok, "msg": msg}
    if a == "cancel":
        ok, msg = cancel()
        return {"ok": ok, "msg": msg}
    if a == "uninstall":
        ok, msg = uninstall(body.get("dir", ""), bool(body.get("confirm")), bool(body.get("force")))
        return {"ok": ok, "msg": msg}
    if a == "delete":
        ok, msg = delete_download(body.get("id", ""))
        return {"ok": ok, "msg": msg}
    return {"ok": False, "msg": "unknown action"}
