"""Setup tab: checks this PC, recommends a Qwen 4 build, downloads it (with your OK) and tunes llama.cpp for it.

1. scan()       - OS, CPU, RAM, GPUs (VRAM, PCIe link), disk space, installed tools (Node, git, Cline, Python).
2. plan()       - which Qwen 4 quant fits, which llama.cpp build to use, context size and a first guess at the flags.
3. download()   - files come only from official places: llama.cpp builds from github.com/ggml-org/llama.cpp releases,
                  GGUF files from huggingface.co/unsloth/Qwen4-35B-A3B-GGUF. Every model file is checked against
                  its SHA-256 from Hugging Face. Downloads resume if they are interrupted.
4. autotune()   - starts llama-server with a few flag sets on a spare port, measures reading and writing speed on a
                  coding-sized prompt, keeps the fastest set that fits in graphics memory, and checks it stays
                  stable on a long prompt. Writes start-qwen4.ps1 and the dashboard's launcher buttons.

Rules of thumb behind the recommendation (measured on Qwen4-35B-A3B, llama.cpp b13132, Windows):
- Qwen 4 is a mixture-of-experts model (35B total, 3B active per token), so experts that do not fit on the graphics
  card can stay in system RAM (--n-cpu-moe) and a GPU expert cache (--moe-cache-mib) brings most of the speed back.
- Each quant ships as two files: the weights and an 11.5 GB n-gram ("engram") table that is shared by most quants.
  The table is memory-mapped from disk, so it needs disk space but little RAM.
- UD-Q4_K_XL is the one clear quality step above UD-Q3_K_XL, but it needs more than 32 GB of RAM unless the
  weights fit on the GPU. UD-IQ2_M is the fast, lower-quality option.
- 8-bit KV cache (-ctk/-ctv q8_0) gives long contexts in little VRAM (about 12 KB per token for this model).
- A larger -ub helps prompt speed on PCIe 3.0 and slower links. Two GPUs: split by layers (-sm layer), never by
  tensor over a narrow (x1/x4) link. MTP draft decoding is left off (an expert cache measured faster).
- Flash attention is on; the stability test falls back to -fa off if a long prompt crashes the server.
"""
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
import zipfile

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

import settings

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
HF_REPO = "unsloth/Qwen4-35B-A3B-GGUF"
HF_API = "https://huggingface.co/api/models/%s/tree/main" % HF_REPO
HF_FILE = "https://huggingface.co/%s/resolve/main/" % HF_REPO
LLAMA_REPO = "ggml-org/llama.cpp"
TESTED_BUILD = "b13132"          # the build these defaults were measured with
MODEL_LAYERS = 40
DENSE_GB = 2.0                   # attention, shared expert, embeddings (rough)
ENGRAM_GB = 11.52
QUANTS = [                       # best first; "note" shows in the Setup tab
    ("UD-Q8_K_XL", "Near-lossless. Only worth it when it fits on your graphics card(s)."),
    ("UD-Q6_K_XL", "Very high quality. Only worth it when it fits on your graphics card(s)."),
    ("UD-Q5_K_XL", "High quality. Only worth it when it fits on your graphics card(s)."),
    ("UD-Q4_K_XL", "The clear quality step up from Q3. Needs about 48 GB+ of RAM, or a big graphics card."),
    ("UD-Q3_K_XL", "Best balance on 12-16 GB graphics cards with 32 GB RAM. Recommended default."),
    ("UD-IQ2_M", "Fast and light, lower quality. Good second profile for quick jobs."),
    ("UD-IQ1_M", "Last resort for small PCs. Noticeably worse code."),
]
UA = {"User-Agent": "qwen-live-dashboard"}
INSTALL_DEFAULT = os.path.join(settings.DATA, "qwen4")
STATE = {"scan": None, "plan": None, "extras": None, "dl": {"running": False, "files": [], "log": [], "error": None, "done": False},
         "tune": {"running": False, "results": [], "log": [], "best": None, "error": None, "done": False},
         "tools": {"running": False, "log": []}}
_lock = threading.Lock()


def _run(args, timeout=10, both=False):
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
        return (p.stdout + (p.stderr if both else b"")).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""


def _log(kind, msg):
    with _lock:
        STATE[kind]["log"].append({"t": time.strftime("%H:%M:%S"), "text": msg})
        STATE[kind]["log"] = STATE[kind]["log"][-200:]


# ------------------------------------------------------------------ 1. system scan
def nvidia_gpus():
    q = "index,name,memory.total,memory.used,driver_version,pcie.link.gen.max,pcie.link.gen.gpucurrent,pcie.link.width.max,pcie.link.width.current,compute_cap"
    out = _run(["nvidia-smi", "--query-gpu=" + q, "--format=csv,noheader,nounits"])
    gpus = []
    for line in out.strip().splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) < 10:
            continue

        def num(x):
            try:
                return float(x)
            except ValueError:
                return None
        gpus.append({"index": int(p[0]), "name": p[1], "vendor": "nvidia", "vram_gb": round((num(p[2]) or 0) / 1024, 1),
                     "used_gb": round((num(p[3]) or 0) / 1024, 1), "driver": p[4], "pcie_gen_max": num(p[5]),
                     "pcie_gen": num(p[6]), "pcie_width_max": num(p[7]), "pcie_width": num(p[8]), "compute": p[9]})
    return gpus


def other_gpus():
    """AMD / Intel cards on Windows (for the Vulkan build). VRAM from the registry when Windows reports it."""
    if os.name != "nt":
        return []
    ps = ("Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name + '|' + $_.AdapterRAM + '|' + $_.PNPDeviceID }")
    out = _run(["powershell", "-NoProfile", "-Command", ps], 20)
    res = []
    for line in out.strip().splitlines():
        name, ram, pnp = (line.split("|") + ["", "", ""])[:3]
        if re.search(r"nvidia|microsoft|virtual|remote|parsec|meta", name, re.I):
            continue
        vendor = "amd" if re.search(r"amd|radeon", name, re.I) else ("intel" if re.search(r"intel|arc", name, re.I) else "other")
        try:
            gb = int(ram) / 1073741824
        except ValueError:
            gb = 0
        # AdapterRAM is capped at 4 GB; integrated graphics share system RAM and do not count
        integrated = vendor == "intel" and "arc" not in name.lower() or bool(re.search(r"radeon\(tm\) graphics|vega \d+ graphics", name, re.I))
        res.append({"name": name.strip(), "vendor": vendor, "vram_gb": round(gb, 1), "integrated": integrated,
                    "vram_note": "Windows reports at most 4 GB here; the real amount may be higher." if gb >= 3.9 else ""})
    return res


def tools():
    def ver(args):
        out = _run(args, 15).strip().splitlines()
        return out[0][:60] if out else None
    cline = shutil.which("cline") or shutil.which("cline.cmd")
    if not cline and os.name == "nt" and os.path.exists(os.path.join(os.environ.get("APPDATA", ""), "npm", "cline.cmd")):
        cline = os.path.join(os.environ["APPDATA"], "npm", "cline.cmd")
    return {"python": platform.python_version(), "node": ver(["node", "--version"]) if shutil.which("node") else None,
            "npm": bool(shutil.which("npm") or shutil.which("npm.cmd")), "git": ver(["git", "--version"]) if shutil.which("git") else None,
            "cline": ver([cline, "--version"]) if cline else None, "winget": bool(shutil.which("winget")),
            "voice": os.path.exists(os.path.join(settings.DATA, "voice-venv"))}


def scan(install_dir=None):
    install_dir = install_dir or (STATE["plan"] or {}).get("install_dir") or INSTALL_DEFAULT
    s = {"os": "%s %s" % (platform.system(), platform.release()), "os_build": platform.version(),
         "arch": platform.machine(), "cpu": platform.processor() or "", "cores": None, "threads": os.cpu_count(),
         "ram_gb": None, "ram_free_gb": None, "gpus": nvidia_gpus(), "other_gpus": other_gpus(), "tools": tools()}
    if os.name == "nt":
        name = _run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor | Select-Object -First 1).Name"], 15).strip()
        s["cpu"] = name or s["cpu"]
    if psutil:
        vm = psutil.virtual_memory()
        s.update(ram_gb=round(vm.total / 1073741824, 1), ram_free_gb=round(vm.available / 1073741824, 1),
                 cores=psutil.cpu_count(logical=False))
    d = install_dir
    while d and not os.path.exists(d):
        d = os.path.dirname(d)
    try:
        s["disk_free_gb"] = round(shutil.disk_usage(d or settings.ROOT).free / 1e9, 1)
    except OSError:
        s["disk_free_gb"] = None
    s["install_dir"] = install_dir
    s["installed"] = installed(install_dir)
    s["existing"] = existing(install_dir)
    s["advice"] = advice(s, s["existing"], backend_for(s))
    STATE["scan"] = s
    return s


def installed(install_dir):
    res = {"llama": None, "quants": [], "mmproj": os.path.exists(os.path.join(install_dir, "models", "mmproj-F16.gguf"))}
    exe = find_server(install_dir)
    if exe:
        res["llama"] = exe
    md = os.path.join(install_dir, "models")
    for q, _ in QUANTS:
        f = os.path.join(md, q)
        if os.path.isdir(f) and any(x.endswith("00002-of-00002.gguf") for x in os.listdir(f)) and \
                any(x.endswith("00001-of-00002.gguf") for x in os.listdir(f)):
            res["quants"].append(q)
    return res


def find_server(install_dir):
    """llama-server: our own download first, else a current build found elsewhere on this PC."""
    for root, _, files in os.walk(os.path.join(install_dir, "llama.cpp")):
        for f in files:
            if f.lower() in ("llama-server.exe", "llama-server"):
                return os.path.join(root, f)
    ex = (STATE["scan"] or {}).get("existing") or {}
    good = [l for l in ex.get("llama", []) if l["build"] and l["build"] >= int(TESTED_BUILD[1:])]
    return max(good, key=lambda x: x["build"])["path"] if good else None


def model_path(install_dir, quant):
    """Where a quant's first file is: our own models folder, else a complete copy found elsewhere."""
    own = os.path.join(install_dir, "models", quant, "Qwen4-35B-A3B-%s-00001-of-00002.gguf" % quant)
    if os.path.exists(own):
        return own
    ex = (STATE["scan"] or {}).get("existing") or {}
    for m in ex.get("models", []):
        if m["complete"] and m["quant"].upper() == quant.upper():
            return m["path"]
    return own


# ------------------------------------------------------------------ 1b. what is already on this PC
QFILE = re.compile(r"^Qwen4-35B-A3B-(UD-[A-Z0-9_]+|Q\d_[A-Z0-9_]+|BF16)-00001-of-0000(\d)\.gguf$", re.I)
CUDA124_MIN_DRIVER = 551.61      # NVIDIA's minimum Windows driver for CUDA 12.4


def _search_roots(install_dir):
    home = os.path.expanduser("~")
    roots = [install_dir, os.path.join(home, ".cache", "huggingface", "hub"), os.path.join(home, ".lmstudio", "models"),
             os.path.join(home, ".cache", "lm-studio", "models"), os.path.join(home, "Downloads"), os.path.join(home, "models")]
    roots += [x for x in (settings.CFG.get("setup") or {}).get("search_dirs", []) if x]
    if os.name == "nt" and psutil:
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in (part.opts or ""):
                continue
            d = part.mountpoint
            roots += [os.path.join(d, x) for x in ("AI", "llama.cpp", "LLM", "LLMs", "models", "Models")]
    out, seen = [], set()
    for r in roots:
        k = os.path.normcase(os.path.abspath(r))
        if k not in seen and os.path.isdir(r):
            seen.add(k)
            out.append(r)
    return out


def _walk(root, depth=5, limit=40000):
    """Yields (dir, files) below root, at most depth levels deep, skipping big irrelevant folders."""
    stack, n = [(root, 0)], 0
    while stack and n < limit:
        d, lv = stack.pop()
        try:
            ents = list(os.scandir(d))
        except OSError:
            continue
        files = []
        for e in ents:
            n += 1
            try:
                if e.is_dir(follow_symlinks=False):
                    if lv < depth and e.name not in ("node_modules", ".git", "__pycache__", "site-packages", "Windows", "$Recycle.Bin"):
                        stack.append((e.path, lv + 1))
                else:
                    files.append(e.name)
            except OSError:
                continue
        yield d, files


def llama_version(exe):
    out = _run([exe, "--version"], 20, both=True)
    m = re.search(r"build (\d+)", out)
    return int(m.group(1)) if m else None


def existing(install_dir):
    """Finds llama.cpp builds, Qwen 4 GGUF files and other model servers already on this PC. Read-only."""
    found = {"llama": [], "models": [], "mmproj": [], "servers": [], "comfyui": []}
    comfy_dirs = set()
    exes = set()
    for name in ("llama-server", "llama-server.exe"):
        w = shutil.which(name)
        if w:
            exes.add(os.path.normcase(w))
    for root in _search_roots(install_dir):
        for d, files in _walk(root):
            low = {f.lower(): f for f in files}
            if "main.py" in low and "comfy" in os.path.basename(d).lower() and os.path.isdir(os.path.join(d, "comfy")):
                comfy_dirs.add(os.path.normpath(d))
            if "llama-server.exe" in low or "llama-server" in low:
                exes.add(os.path.normcase(os.path.join(d, low.get("llama-server.exe") or low["llama-server"])))
            for f in files:
                m = QFILE.match(f)
                if m:
                    parts = int(m.group(2))
                    complete = len({x for x in files if re.search(r"-0000\d-of-0000%d\.gguf$" % parts, x) and x.startswith(f[:f.index("-00001")])}) == parts
                    fp = os.path.join(d, f)
                    found["models"].append({"quant": m.group(1).upper().replace("UD-", "UD-"), "path": fp, "complete": complete,
                                            "size_gb": round(sum(os.path.getsize(os.path.join(d, x)) for x in files
                                                                 if x.startswith(f[:f.index("-00001")])) / 1e9, 1)})
                elif f.lower().startswith("mmproj") and f.lower().endswith(".gguf") and "qwen4" in (d + f).lower():
                    found["mmproj"].append(os.path.join(d, f))
            if "mmproj-f16.gguf" in low and any(QFILE.match(x) for x in files):
                found["mmproj"].append(os.path.join(d, low["mmproj-f16.gguf"]))
    for e in sorted(exes):
        b = llama_version(e)
        cuda = any("cuda" in x.lower() for x in os.listdir(os.path.dirname(e)))
        vk = any("vulkan" in x.lower() for x in os.listdir(os.path.dirname(e)))
        found["llama"].append({"path": e, "build": b, "backend": "cuda" if cuda else ("vulkan" if vk else "cpu")})
    found["mmproj"] = sorted(set(found["mmproj"]))
    home = os.path.expanduser("~")
    for c in [(settings.CFG.get("comfyui") or {}).get("path"), os.path.join(home, "comfy", "ComfyUI"), os.path.join(home, "ComfyUI"),
              os.path.join(home, "comfy")] + [os.path.join(settings.DATA, "comfyui", *x) for x in ((), ("ComfyUI",))]:
        if c and os.path.exists(os.path.join(c, "main.py")) and os.path.isdir(os.path.join(c, "comfy")):
            comfy_dirs.add(os.path.normpath(c))
    for d in sorted(comfy_dirs):
        found["comfyui"].append(comfy_info(d))
    # other model servers that already answer on their usual ports
    for port, name in ((8080, "llama.cpp / OpenAI-compatible"), (1234, "LM Studio"), (11434, "Ollama"), (8000, "vLLM / SGLang")):
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/v1/models" % port, timeout=1.5) as r:
                ids = [m.get("id") for m in json.loads(r.read().decode("utf-8")).get("data", [])]
            found["servers"].append({"port": port, "name": name, "models": ids[:6],
                                     "qwen4": any("qwen4" in (x or "").lower().replace(" ", "").replace("-", "") or "qwen4" in (x or "").lower() for x in ids)})
        except Exception:  # noqa: BLE001
            pass
    found["ollama"] = bool(shutil.which("ollama"))
    found["lmstudio"] = bool(shutil.which("lms")) or os.path.isdir(os.path.join(os.path.expanduser("~"), ".lmstudio"))
    return found


def comfy_info(d):
    import comfy
    md = os.path.join(d, "models")
    have = {}
    for kind, (_, fl) in MEDIA.items():
        have[kind] = all(os.path.exists(os.path.join(md, sub, os.path.basename(f))) for f, sub in fl)
    return {"path": d, "python": comfy.find_python(d), "media": have,
            "own": os.path.normcase(d).startswith(os.path.normcase(os.path.abspath(settings.DATA)))}


def advice(s, ex, be):
    """Keep / replace / install advice for each part. Never deletes anything."""
    out = []
    tb = int(TESTED_BUILD[1:])
    good = [l for l in ex["llama"] if l["build"] and l["build"] >= tb and (l["backend"] == be or be == "cpu")]
    if good:
        l = max(good, key=lambda x: x["build"])
        out.append({"part": "llama.cpp", "action": "keep", "detail": "Build %d (%s) at %s is current and supports Qwen 4. It will be used; nothing is downloaded." % (l["build"], l["backend"].upper(), l["path"])})
    elif ex["llama"]:
        l = max(ex["llama"], key=lambda x: x["build"] or 0)
        why = ("build %s is older than %s, the first build tested with Qwen 4's engram table and expert cache" % (l["build"], TESTED_BUILD)) if (l["build"] or 0) < tb \
            else "it is a %s build, but this PC needs the %s build for its graphics card" % (l["backend"].upper(), be.upper())
        out.append({"part": "llama.cpp", "action": "replace", "detail": "Found %s, but %s. Setup downloads build %s next to it; your old copy is left alone." % (l["path"], why, TESTED_BUILD)})
    else:
        out.append({"part": "llama.cpp", "action": "install", "detail": "Not found. Setup downloads the official %s build %s from github.com/ggml-org/llama.cpp." % (be.upper(), TESTED_BUILD)})
    complete = [m for m in ex["models"] if m["complete"]]
    if complete:
        for m in complete:
            out.append({"part": "Qwen 4 " + m["quant"], "action": "keep", "detail": "Found at %s (%.1f GB). It is reused, not downloaded again." % (m["path"], m["size_gb"])})
    for m in ex["models"]:
        if not m["complete"]:
            out.append({"part": "Qwen 4 " + m["quant"], "action": "replace", "detail": "%s is missing its second file (the n-gram table), so it cannot load. Setup downloads a complete copy; the partial one is left alone." % m["path"]})
    if not ex["models"]:
        out.append({"part": "Qwen 4 model", "action": "install", "detail": "No Qwen 4 GGUF files found. Setup downloads the recommended quant from huggingface.co/%s." % HF_REPO})
    for g in s["gpus"]:
        try:
            drv = float(g["driver"])
        except (TypeError, ValueError):
            drv = None
        if drv and drv < CUDA124_MIN_DRIVER:
            out.append({"part": "NVIDIA driver", "action": "replace", "detail": "Driver %s is older than %s, which the CUDA 12.4 build needs. Update it from nvidia.com or the NVIDIA app first." % (g["driver"], CUDA124_MIN_DRIVER)})
        elif drv:
            out.append({"part": "NVIDIA driver", "action": "keep", "detail": "Driver %s works with the CUDA 12.4 build." % g["driver"]})
        break
    py = tuple(int(x) for x in platform.python_version().split(".")[:2])
    out.append({"part": "Python", "action": "keep" if py >= (3, 10) else "replace",
                "detail": "Python %s%s" % (platform.python_version(), " is fine." if py >= (3, 10) else " is too old; install 3.10 or newer from python.org.")})
    t = s["tools"]
    node_major = int(re.sub(r"\D", "", (t.get("node") or "v0").split(".")[0]) or 0)
    if not t.get("node"):
        out.append({"part": "Node.js", "action": "install", "detail": "Needed for the Cline coding agent. Install the LTS version (button below, or nodejs.org)."})
    else:
        out.append({"part": "Node.js", "action": "keep" if node_major >= 20 else "replace",
                    "detail": "%s%s" % (t["node"], " is fine." if node_major >= 20 else " is old; Cline needs Node.js 20 or newer.")})
    out.append({"part": "Cline CLI", "action": "keep" if t.get("cline") else "install",
                "detail": ("Version %s." % t["cline"]) if t.get("cline") else "Not installed (npm install -g cline)."})
    out.append({"part": "git", "action": "keep" if t.get("git") else "install",
                "detail": t.get("git") or "Not installed. The TODO loop uses git to keep good work and undo failed tries."})
    out.append({"part": "Offline voice", "action": "keep" if t.get("voice") else "optional",
                "detail": "Installed." if t.get("voice") else "Optional (faster-whisper + Piper, ~500 MB). The browser's own speech works without it."})
    for c in ex.get("comfyui", []):
        kinds = [k for k, v in c["media"].items() if v]
        out.append({"part": "ComfyUI", "action": "keep" if c["python"] else "info",
                    "detail": "Found at %s%s. %s" % (c["path"], (" with the %s models" % " and ".join(kinds)) if kinds else "",
                              "It is reused for audio and video; nothing is installed again." if c["python"]
                              else "Its Python was not found, so start it yourself (set comfyui.python in config.json to let the dashboard start it).")})
    for sv in ex["servers"]:
        out.append({"part": "%s on port %d" % (sv["name"], sv["port"]), "action": "keep" if sv["qwen4"] else "info",
                    "detail": ("It already serves Qwen 4 (%s). You can point the dashboard at it (server.url) instead of installing anything." % ", ".join(sv["models"][:2]))
                    if sv["qwen4"] else "Running, but none of its %d model(s) is Qwen 4." % len(sv["models"])})
    if ex.get("ollama") and not any(sv["port"] == 11434 for sv in ex["servers"]):
        out.append({"part": "Ollama", "action": "info", "detail": "Installed. It also works with the dashboard (server.url http://127.0.0.1:11434), but llama.cpp gives the expert-cache speed-ups this setup is tuned for."})
    return out


# ------------------------------------------------------------------ 2. recommendation
_hf = {"files": None, "t": 0}


def hf_files():
    """name -> {size_gb, sha256} for every file in the Unsloth repo (cached for an hour)."""
    if _hf["files"] and time.time() - _hf["t"] < 3600:
        return _hf["files"]
    req = urllib.request.Request(HF_API + "?recursive=true", headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.loads(r.read().decode("utf-8"))
    files = {f["path"]: {"size": f.get("size", 0), "sha256": (f.get("lfs") or {}).get("oid")} for f in d if f.get("type") == "file"}
    _hf.update(files=files, t=time.time())
    return files


def quant_files(q):
    files = hf_files()
    return [{"path": p, **v} for p, v in sorted(files.items()) if p.startswith(q + "/") and p.endswith(".gguf")]


def llama_assets(build):
    url = "https://api.github.com/repos/%s/releases/tags/%s" % (LLAMA_REPO, build)
    req = urllib.request.Request(url, headers={**UA, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.loads(r.read().decode("utf-8"))
    return {a["name"]: {"url": a["browser_download_url"], "size": a["size"], "sha256": (a.get("digest") or "").replace("sha256:", "") or None}
            for a in d.get("assets", [])}


def latest_build():
    req = urllib.request.Request("https://api.github.com/repos/%s/releases?per_page=5" % LLAMA_REPO,
                                 headers={**UA, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        for d in json.loads(r.read().decode("utf-8")):
            if re.fullmatch(r"b\d+", d.get("tag_name", "")) and any("win" in a["name"] for a in d.get("assets", [])):
                return d["tag_name"]
    return TESTED_BUILD


def backend_for(s):
    if s["gpus"]:
        return "cuda"
    if any(not g.get("integrated") for g in s["other_gpus"]):
        return "vulkan"
    return "cpu"


def usable_vram(s):
    """GB of graphics memory the model can use: all NVIDIA cards, minus ~1 GB for the desktop on the first one."""
    if s["gpus"]:
        return [max(0.0, g["vram_gb"] - (1.0 if i == 0 else 0.3)) for i, g in enumerate(s["gpus"])]
    dg = [g for g in s["other_gpus"] if not g.get("integrated")]
    return [max(0.0, dg[0]["vram_gb"] - 1.0)] if dg else []


def ctx_for(vram_main):
    return 131072 if vram_main >= 15 else (65536 if vram_main >= 11 else 32768)


def kv_gb(ctx):
    return ctx * 12 / 1048576  # ~12 KB per token with q8_0 K and V (10 full-attention layers x 2 KV heads x 256)


def fit(s, q_gb, vram):
    """How a quant would sit on this PC: on the GPU(s), split with RAM, or not at all."""
    ram = s["ram_gb"] or 0
    total_v = sum(vram)
    ctx = ctx_for(vram[0] if vram else 0)
    gpu_room = max(0.0, total_v - kv_gb(ctx) - 1.5)  # KV cache + compute buffers
    # Rules fitted to measurements on a 16 GB + 8 GB GPU / 32 GB RAM PC: loading goes through RAM (memory-mapped),
    # so the weights file must stay under ~70 % of RAM (Q3_K_XL 19.4 GB fine, Q4_K_XL 24.7 GB ran out of RAM even
    # with both GPUs), and the part that does not fit on the GPU must fit in ~35 % of RAM.
    if q_gb > 0.7 * ram:
        return None, ctx
    if q_gb <= gpu_room:
        return "gpu", ctx
    if q_gb <= gpu_room + 0.35 * ram:
        return "split", ctx
    return None, ctx


def plan(install_dir=None, quant=None, build=None, vision=None, fast_profile=True):
    s = STATE["scan"] or scan(install_dir)
    if vision is None:
        vision = bool(settings.CFG.get("vision")) or bool((s.get("existing") or {}).get("mmproj"))
    install_dir = install_dir or s["install_dir"]
    vram = usable_vram(s)
    be = backend_for(s)
    files = hf_files()
    options = []
    for q, note in QUANTS:
        fl = quant_files(q)
        if not fl:
            continue
        w = [f for f in fl if "00001-of" in f["path"]]
        q_gb = (w[0]["size"] if w else 0) / 1e9
        where, ctx = fit(s, q_gb, vram)
        options.append({"quant": q, "weights_gb": round(q_gb, 1), "total_gb": round(sum(f["size"] for f in fl) / 1e9, 1),
                        "fits": where, "note": note})
    # best quality that fits; Q5 and up only when they fit on the GPU(s), else stop at Q4_K_XL
    rec = None
    for o in options:
        if o["fits"] == "gpu" or (o["fits"] == "split" and o["quant"] in ("UD-Q4_K_XL", "UD-Q3_K_XL", "UD-IQ2_M", "UD-IQ1_M")):
            rec = o["quant"]
            break
    chosen = quant or rec
    profiles = []
    if chosen:
        main = build_profile(s, chosen, vram, be, "quality", vision)
        profiles.append(main)
        if fast_profile and chosen not in ("UD-IQ2_M", "UD-IQ1_M"):
            profiles.append(build_profile(s, "UD-IQ2_M", vram, be, "fast", vision))
        if be == "cuda" and len(s["gpus"]) >= 2:
            profiles.append(build_profile(s, chosen, vram, be, "multi", vision))
        if be == "cuda" and len(s["gpus"]) == 1 and comfy_wanted(s):
            profiles.append(build_profile(s, chosen, vram, be, "light", vision))
    build = build or TESTED_BUILD
    need = []
    if chosen:
        quants = [chosen] + (["UD-IQ2_M"] if any(p["id"] == "fast" for p in profiles) else [])
        seen = set()
        for q in quants:
            for f in quant_files(q):
                dup = f["sha256"] in seen
                seen.add(f["sha256"])
                need.append({"kind": "model", "path": f["path"], "url": HF_FILE + f["path"], "size": f["size"],
                             "sha256": f["sha256"], "dest": os.path.join(install_dir, "models", *f["path"].split("/")),
                             "shared": dup})
        if vision and "mmproj-F16.gguf" in files:
            f = files["mmproj-F16.gguf"]
            need.append({"kind": "model", "path": "mmproj-F16.gguf", "url": HF_FILE + "mmproj-F16.gguf", "size": f["size"],
                         "sha256": f["sha256"], "dest": os.path.join(install_dir, "models", "mmproj-F16.gguf"), "shared": False})
    want = {"cuda": ["llama-%s-bin-win-cuda-12.4-x64.zip" % build, "cudart-llama-bin-win-cuda-12.4-x64.zip"],
            "vulkan": ["llama-%s-bin-win-vulkan-x64.zip" % build], "cpu": ["llama-%s-bin-win-cpu-x64.zip" % build]}[be]
    try:
        assets = llama_assets(build) if os.name == "nt" else {}
    except Exception as e:  # noqa: BLE001
        assets, s["assets_error"] = {}, str(e)
    for a in want:
        if a in assets:
            need.append({"kind": "llama", "path": a, "url": assets[a]["url"], "size": assets[a]["size"],
                         "sha256": assets[a]["sha256"], "dest": os.path.join(install_dir, "downloads", a), "shared": False})
    have_llama = bool(find_server(install_dir))
    ex = s.get("existing") or {}
    for f in need:
        f["have"] = os.path.exists(f["dest"]) and os.path.getsize(f["dest"]) == f["size"]
        if f["kind"] == "llama" and have_llama:
            f["have"], f["reuse"] = True, find_server(install_dir)
        if f["kind"] == "model" and not f["have"]:
            q = f["path"].split("/")[0]
            mp = model_path(install_dir, q) if "/" in f["path"] else (ex.get("mmproj") or [None])[0]
            if mp and os.path.exists(mp) and (f["path"].endswith("mmproj-F16.gguf") or os.path.normcase(os.path.dirname(mp)) != os.path.normcase(os.path.dirname(f["dest"]))):
                f["have"], f["reuse"] = True, (mp.replace("-00001-of-", "-00002-of-") if "00002-of" in f["path"] else mp)
    need = [f for f in need if not (f["kind"] == "llama" and f.get("reuse"))] + \
        ([{"kind": "llama", "path": "llama.cpp (already installed)", "size": 0, "have": True, "reuse": find_server(install_dir), "shared": False, "dest": ""}] if have_llama else [])
    dl_gb = sum(f["size"] for f in need if not f["have"] and not f["shared"]) / 1e9
    p = {"install_dir": install_dir, "backend": be, "build": build, "tested_build": TESTED_BUILD, "options": options,
         "recommended": rec, "quant": chosen, "profiles": profiles, "files": need, "download_gb": round(dl_gb, 1),
         "disk_ok": s.get("disk_free_gb") is None or s["disk_free_gb"] > dl_gb + 2, "vision": vision,
         "verdict": verdict(s, rec, be, vram), "platform_ok": os.name == "nt"}
    STATE["plan"] = p
    return p


def verdict(s, rec, be, vram):
    if not rec:
        return ("This PC does not have enough memory for Qwen 4 (35B-A3B). The smallest version needs roughly "
                "8 GB of graphics memory plus 32 GB of RAM, or 48 GB of RAM on its own. You can still use the dashboard "
                "with Qwen 4 running on another PC: set server.url in config.json.")
    where = {"cuda": "your NVIDIA graphics card%s" % ("s" if len(s["gpus"]) > 1 else ""),
             "vulkan": "your graphics card (Vulkan)", "cpu": "the processor only (no supported graphics card found), so it will be slow"}[be]
    return "Recommended: Qwen4-35B-A3B %s on %s, with %dK context." % (rec, where, ctx_for(vram[0] if vram else 0) // 1024)


def est_moe(q_gb, vram_gb, ctx, cache_mib):
    """How many layers' experts must stay in RAM (--n-cpu-moe) for the given VRAM."""
    per_layer = max(0.05, (q_gb - DENSE_GB) / MODEL_LAYERS)
    room = vram_gb - DENSE_GB - kv_gb(ctx) - 1.5 - cache_mib / 1024
    on_gpu = int(max(0, room) / per_layer)
    return max(0, min(MODEL_LAYERS, MODEL_LAYERS - on_gpu))


def build_profile(s, quant, vram, be, kind, vision):
    fl = quant_files(quant)
    w = [f for f in fl if "00001-of" in f["path"]]
    q_gb = (w[0]["size"] if w else 0) / 1e9
    v0 = vram[0] if vram else 0
    ctx = ctx_for(v0)
    threads = s.get("cores") or max(1, (s.get("threads") or 2) // 2)
    slow_link = bool(s["gpus"]) and ((s["gpus"][0].get("pcie_gen_max") or 4) <= 3 or (s["gpus"][0].get("pcie_width_max") or 16) <= 8)
    p = {"id": kind, "quant": quant, "ctx": ctx, "threads": threads, "ub": 1024 if slow_link or be != "cpu" else 512,
         "fa": True, "devices": None, "ts": None, "cache_mib": 0, "ncmoe": None, "vision": vision, "backend": be}
    p["label"] = {"quality": "Qwen 4 %s" % quant.replace("UD-", ""), "fast": "Fast (%s)" % quant.replace("UD-", ""),
                  "multi": "All GPUs (%s)" % quant.replace("UD-", ""), "light": "Light + ComfyUI (%s)" % quant.replace("UD-", "")}[kind]
    if be == "cpu":
        p.update(ncmoe=None, ub=512, ctx=32768)
    elif kind == "light":
        # every expert in RAM and a small expert cache: Qwen needs ~5-7 GB of graphics memory, the rest is ComfyUI's.
        # Measured on a 16 GB card: ~710 read / 34 write tok/s (vs ~1,260 / 66 in Normal).
        p.update(ncmoe=MODEL_LAYERS, cache_mib=1024 if v0 >= 11 else 512, ctx=min(ctx, 65536) if v0 < 15 else ctx)
        if len(s["gpus"]) >= 2:
            p["devices"] = "CUDA0"
    elif kind == "multi":
        tv = sum(vram)
        p["devices"] = ",".join("CUDA%d" % i for i in range(len(vram)))
        p["ts"] = ",".join(str(int(round(v))) for v in vram)
        p["ncmoe"] = est_moe(q_gb, tv, ctx, 0)
    else:
        if fit(s, q_gb, vram[:1])[0] == "gpu":
            p["ncmoe"] = 0
        else:
            p["cache_mib"] = 3000 if v0 >= 15 else (2000 if v0 >= 11 else 1000) if be == "cuda" else 0
            p["ncmoe"] = est_moe(q_gb, v0, ctx, p["cache_mib"])
        if len(s["gpus"]) >= 2:
            p["devices"] = "CUDA0"
    return p


def server_args(p, install_dir, port=8080, host="127.0.0.1"):
    model = model_path(install_dir, p["quant"])
    a = ["-m", model, "-c", str(p["ctx"]), "-np", "1", "-fa", "on" if p["fa"] else "off", "--jinja",
         "-ctk", "q8_0", "-ctv", "q8_0" if p["fa"] else "f16", "--load-mode", "mmap", "--lazy-mode", "on",
         "-ot", "per_layer_token_embd=CPU", "-b", "2048", "-ub", str(p["ub"]), "-t", str(p["threads"]),
         "--timeout", "3600", "--host", host, "--port", str(port)]
    if p.get("devices"):
        a += ["-dev", p["devices"]]
        if p.get("ts"):
            a += ["-sm", "layer", "-ts", p["ts"]]
    if p.get("ncmoe") is not None and p["backend"] != "cpu":
        a += ["--n-cpu-moe", str(p["ncmoe"])]
    if p.get("cache_mib"):
        a += ["--moe-cache-mib", str(p["cache_mib"]), "--moe-cache-cpu-share", "0.3", "--cache-ram", "1024" if p["id"] == "light" else "2048"]
    if p["backend"] == "cpu":
        a += ["-ngl", "0"]
    mm = os.path.join(install_dir, "models", "mmproj-F16.gguf")
    if not os.path.exists(mm):
        mm = next(iter(((STATE["scan"] or {}).get("existing") or {}).get("mmproj", [])), mm)
    if p.get("vision") and os.path.exists(mm):
        a += ["--mmproj", mm, "--image-max-tokens", "1024"] + (["--mmproj-device", "CUDA1"] if p["id"] == "multi" else ["--no-mmproj-offload"])
    else:
        a += ["--no-mmproj"]
    # Qwen's non-thinking sampling as server defaults (the TODO loop runs Cline with thinking off)
    a += ["--temp", "0.7", "--top-p", "0.8", "--top-k", "20", "--min-p", "0", "--presence-penalty", "1.5", "--reasoning-budget", "8192"]
    return a


# ------------------------------------------------------------------ 3. downloads
def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _fetch(f, prog):
    os.makedirs(os.path.dirname(f["dest"]), exist_ok=True)
    part = f["dest"] + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    req = urllib.request.Request(f["url"], headers={**UA, **({"Range": "bytes=%d-" % have} if have else {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        if have and r.status != 206:
            have = 0
        with open(part, "ab" if have else "wb") as out:
            prog["done"] = have
            t0, d0 = time.time(), have
            while True:
                if STATE["dl"].get("cancel"):
                    raise RuntimeError("cancelled")
                chunk = r.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                prog["done"] += len(chunk)
                dt = time.time() - t0
                if dt > 2:
                    prog["mbps"] = round((prog["done"] - d0) / dt / 1e6, 1)
                    t0, d0 = time.time(), prog["done"]
    if os.path.getsize(part) != f["size"]:
        raise RuntimeError("%s: size does not match (got %d of %d bytes)" % (f["path"], os.path.getsize(part), f["size"]))
    if f.get("sha256"):
        prog["state"] = "checking"
        if _sha256(part) != f["sha256"]:
            os.remove(part)
            raise RuntimeError("%s: checksum does not match; the file was deleted, try again" % f["path"])
    os.replace(part, f["dest"])


def _download_worker(files):
    dl = STATE["dl"]
    try:
        by_sha = {}
        for f, prog in zip(files, dl["files"]):
            if dl.get("cancel"):
                raise RuntimeError("cancelled")
            if f.get("have") or (os.path.exists(f["dest"]) and os.path.getsize(f["dest"]) == f["size"]):
                prog.update(state="kept" if f.get("reuse") else "done", done=f["size"])
                src = f.get("reuse") if f.get("reuse") and not f["path"].endswith("00001-of-00002.gguf") else f["dest"]
                if src and os.path.exists(src):
                    by_sha[f.get("sha256")] = src
                continue
            if f.get("sha256") and f["sha256"] in by_sha:
                # the same file (the shared n-gram table) was already downloaded for another quant: link it
                os.makedirs(os.path.dirname(f["dest"]), exist_ok=True)
                try:
                    os.link(by_sha[f["sha256"]], f["dest"])
                except OSError:
                    shutil.copyfile(by_sha[f["sha256"]], f["dest"])
                prog.update(state="done", done=f["size"])
                _log("dl", "Linked %s (same file as another quant, no extra space)." % f["path"])
                continue
            prog["state"] = "downloading"
            _log("dl", "Downloading %s (%.1f GB)..." % (f["path"], f["size"] / 1e9))
            _fetch(f, prog)
            prog["state"] = "done"
            by_sha[f.get("sha256")] = f["dest"]
            if f["kind"] == "llama":
                dest = os.path.join(STATE["plan"]["install_dir"], "llama.cpp", STATE["plan"]["build"])
                os.makedirs(dest, exist_ok=True)
                with zipfile.ZipFile(f["dest"]) as z:
                    z.extractall(dest)
                _log("dl", "Unpacked %s." % f["path"])
        dl["done"] = True
        _log("dl", "All files are ready.")
    except Exception as e:  # noqa: BLE001
        dl["error"] = str(e)
        _log("dl", "Stopped: %s" % e)
    finally:
        dl["running"] = False


def download():
    p = STATE["plan"]
    if not p:
        return False, "Run the system check first."
    if STATE["dl"]["running"]:
        return False, "Already downloading."
    if not p["disk_ok"]:
        return False, "Not enough free disk space in %s for %.1f GB." % (p["install_dir"], p["download_gb"])
    files = [f for f in p["files"]]
    STATE["dl"] = {"running": True, "files": [{"path": f["path"], "size": f["size"], "done": 0, "state": "waiting",
                                               "shared": f["shared"]} for f in files], "log": [], "error": None, "done": False}
    threading.Thread(target=_download_worker, args=(files,), daemon=True).start()
    return True, "started"


def cancel_download():
    STATE["dl"]["cancel"] = True
    return True, "Stopping after the current chunk. Downloaded parts are kept and resume next time."


# ------------------------------------------------------------------ tools (Node.js, git, Cline, voice)
def install_tool(name):
    """Runs an installer in its own window (winget for Node.js and git, npm for Cline, setup-voice.ps1 for voice)."""
    cmds = {"node": "winget install -e --id OpenJS.NodeJS.LTS --accept-package-agreements",
            "git": "winget install -e --id Git.Git --accept-package-agreements",
            "cline": "npm install -g cline",
            "voice": 'powershell -NoProfile -ExecutionPolicy Bypass -File "%s"' % os.path.join(settings.ROOT, "setup-voice.ps1")}
    if name not in cmds:
        return False, "unknown tool"
    subprocess.Popen(["cmd", "/c", "title Installing %s && %s && echo. && echo Done. You can close this window. && pause" % (name, cmds[name])],
                     creationflags=0x00000010)
    return True, "The installer opened in a new window. Press Re-check when it is done."


# ------------------------------------------------------------------ 4. autotune
TUNE_PORT = 8091


def _port_free(port):
    with socket.socket() as so:
        so.settimeout(0.3)
        return so.connect_ex(("127.0.0.1", port)) != 0


def _bench_prompt(n_tokens):
    """Code-like text of roughly n_tokens tokens (no network, no files)."""
    lines, i = [], 0
    while len(lines) * 14 < n_tokens:
        lines.append("def handler_%d(event, ctx):  # route %d: validate, transform and store the payload" % (i, i * 7 % 97))
        lines.append("    data = ctx.store.get('item_%d') or {}; data['count'] = data.get('count', 0) + %d" % (i, i % 13))
        i += 1
    return "\n".join(lines) + "\n\nSummarise what these handlers do in five short bullet points."


def _vram_used():
    out = _run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"])
    res = []
    for line in out.strip().splitlines():
        try:
            u, t = [float(x) for x in line.split(",")]
            res.append((u / 1024, t / 1024))
        except ValueError:
            pass
    return res


def _try(exe, p, install_dir, prompt_tokens=8000, gen=128):
    """Starts llama-server with one flag set, runs one request, returns speeds and peak VRAM (or an error)."""
    args = [exe] + server_args(p, install_dir, TUNE_PORT)
    env = dict(os.environ, CUDA_DEVICE_ORDER="PCI_BUS_ID")  # CUDA0 = the first card nvidia-smi lists
    t0 = time.time()
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=NO_WINDOW, env=env)
    peak = [0.0] * len(_vram_used())
    ram_min = [None]
    res = {"flags": {k: p.get(k) for k in ("quant", "ctx", "ub", "ncmoe", "cache_mib", "fa", "devices", "ts")}}
    try:
        up = False
        while time.time() - t0 < 600:
            if proc.poll() is not None:
                err = proc.stderr.read().decode("utf-8", "replace")[-600:]
                res["error"] = "did not start: " + ("out of graphics memory" if re.search(r"out of memory|cudaMalloc|alloc", err, re.I) else err.strip()[-200:])
                return res
            try:
                with urllib.request.urlopen("http://127.0.0.1:%d/health" % TUNE_PORT, timeout=2) as r:
                    if r.status == 200:
                        up = True
                        break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(2)
        if not up:
            res["error"] = "did not start within 10 minutes"
            return res
        res["load_s"] = round(time.time() - t0)
        body = json.dumps({"messages": [{"role": "user", "content": _bench_prompt(prompt_tokens)}], "max_tokens": gen,
                           "temperature": 0, "cache_prompt": False, "chat_template_kwargs": {"enable_thinking": False}}).encode()
        stop = threading.Event()

        def sampler():
            while not stop.is_set():
                for i, (u, _) in enumerate(_vram_used()):
                    if i < len(peak):
                        peak[i] = max(peak[i], u)
                if psutil:
                    a = psutil.virtual_memory().available / 1073741824
                    ram_min[0] = a if ram_min[0] is None else min(ram_min[0], a)
                time.sleep(0.5)
        th = threading.Thread(target=sampler, daemon=True)
        th.start()
        try:
            req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % TUNE_PORT, data=body,
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=900) as r:
                d = json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            res["error"] = "crashed or failed during the test: %s" % str(e)[:150] if proc.poll() is not None else "request failed: %s" % str(e)[:150]
            return res
        finally:
            stop.set()
            th.join(2)
        tm = d.get("timings") or {}
        res.update(read_tps=round(tm.get("prompt_per_second") or 0, 1), write_tps=round(tm.get("predicted_per_second") or 0, 1),
                   prompt_tokens=tm.get("prompt_n"), peak_vram=[round(x, 1) for x in peak],
                   ram_free_gb=round(ram_min[0], 1) if ram_min[0] is not None else None)
        # time for a typical TODO-loop request: ~6K new prompt tokens + ~400 written tokens
        if res["read_tps"] and res["write_tps"]:
            res["loop_s"] = round(6000 / res["read_tps"] + 400 / res["write_tps"], 1)
        return res
    finally:
        try:
            if psutil:
                for c in psutil.Process(proc.pid).children(recursive=True):
                    c.kill()
            proc.kill()
            proc.wait(20)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3)


def candidates(p):
    """A handful of flag sets around the first guess: expert placement, expert cache, batch size."""
    out = [dict(p)]
    if p["backend"] == "cpu":
        out += [dict(p, threads=max(1, p["threads"] - 1)), dict(p, ub=1024)]
        return out
    n, c = p.get("ncmoe"), p.get("cache_mib") or 0
    if p["id"] == "light":
        return out + [dict(p, cache_mib=(c or 1024) + 1024), dict(p, ub=512)]
    if p["id"] == "multi":
        out += [dict(p, ncmoe=(n or 0) + 4), dict(p, ub=2048)]
        return out
    if n:
        out += [dict(p, ncmoe=max(0, n - 3)), dict(p, ncmoe=min(MODEL_LAYERS, n + 3))]
    if c:
        out += [dict(p, cache_mib=c + 1000), dict(p, cache_mib=max(500, c - 1000))]
    out += [dict(p, ub=2048), dict(p, ub=512)]
    return out


def _tune_worker(profile_ids):
    t = STATE["tune"]
    try:
        pl = STATE["plan"]
        exe = find_server(pl["install_dir"])
        if not exe:
            raise RuntimeError("llama-server was not found. Download the files first.")
        best_all = {}
        for pid in profile_ids:
            prof = next((x for x in pl["profiles"] if x["id"] == pid), None)
            if not prof or prof["quant"] not in installed(pl["install_dir"])["quants"]:
                _log("tune", "Skipping %s: its model is not downloaded." % pid)
                continue
            limit = [tot - 0.4 for _, tot in _vram_used()]
            best = None
            for k, cand in enumerate(candidates(prof)):
                if t.get("cancel"):
                    raise RuntimeError("cancelled")
                _log("tune", "%s: test %d - n-cpu-moe %s, expert cache %s MiB, -ub %s..." % (
                    prof["label"], k + 1, cand.get("ncmoe"), cand.get("cache_mib") or 0, cand["ub"]))
                r = _try(exe, cand, pl["install_dir"])
                r["profile"] = pid
                over = any(pk > lim for pk, lim in zip(r.get("peak_vram") or [], limit))
                if over and not r.get("error"):
                    r["error"] = "too close to the graphics memory limit (%s GB)" % r["peak_vram"]
                t["results"].append(r)
                _log("tune", "  -> " + (r.get("error") or "read %s tok/s, write %s tok/s, VRAM %s GB" % (r["read_tps"], r["write_tps"], r["peak_vram"])))
                if not r.get("error") and r.get("loop_s") and (best is None or r["loop_s"] < best[1]["loop_s"]):
                    best = (cand, r)
            if not best:
                _log("tune", "%s: no flag set worked. Keeping the first guess." % prof["label"])
                continue
            cand, r = best
            # stability: one long prompt, like a big coding task. Falls back to -fa off if it crashes.
            _log("tune", "%s: stability test with a ~20K-token prompt..." % prof["label"])
            s = _try(exe, cand, pl["install_dir"], prompt_tokens=20000, gen=32)
            if s.get("error"):
                _log("tune", "  -> failed (%s). Trying again with flash attention off..." % s["error"])
                cand = dict(cand, fa=False)
                s = _try(exe, cand, pl["install_dir"], prompt_tokens=20000, gen=32)
                _log("tune", "  -> " + (s.get("error") or "stable with flash attention off"))
            else:
                _log("tune", "  -> stable")
            best_all[pid] = {"profile": cand, "result": r, "stable": not s.get("error")}
        t["best"] = best_all
        t["done"] = True
        _log("tune", "Tuning finished. Press Save to write the launcher and the dashboard buttons.")
    except Exception as e:  # noqa: BLE001
        t["error"] = str(e)
        _log("tune", "Stopped: %s" % e)
    finally:
        t["running"] = False


def autotune(profile_ids, server_running):
    if STATE["tune"]["running"]:
        return False, "Already tuning."
    if not STATE["plan"]:
        return False, "Run the system check first."
    if server_running:
        return False, "Stop the model server first (it would share the graphics card with the test and skew the results)."
    if not _port_free(TUNE_PORT):
        return False, "Port %d is in use." % TUNE_PORT
    STATE["tune"] = {"running": True, "results": [], "log": [], "best": None, "error": None, "done": False}
    threading.Thread(target=_tune_worker, args=(profile_ids or [p["id"] for p in STATE["plan"]["profiles"]],), daemon=True).start()
    return True, "started"

# ------------------------------------------------------------------ 6. optional: Qwen vision, ComfyUI audio and video
# Models come only from the official Comfy-Org repositories on Hugging Face. VRAM/RAM needs are estimates from the
# ComfyUI docs (Wan 2.2 5B "fits well on 8GB with native offloading"); ComfyUI moves what does not fit to RAM.
MEDIA = {
    "audio": ("Comfy-Org/ACE-Step-1.5", [("checkpoints/ace_step_1.5_turbo_aio.safetensors", "checkpoints")]),
    "video": ("Comfy-Org/Wan-2.2", [("split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors", "diffusion_models"),
                                    ("split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors", "text_encoders"),
                                    ("split_files/vae/wan2.2_vae.safetensors", "vae")]),
}
MEDIA_NEEDS = {   # graphics memory for good speed, the least that still works, and free RAM next to Qwen
    "audio": {"gpu": 6.0, "min_gpu": 4.0, "ram": 10.0, "name": "Music and sound (ACE-Step 1.5 turbo)",
              "what": "Songs, music loops and sound effects from a text description. Fast: a song in well under a minute on a mid-range card."},
    "video": {"gpu": 8.0, "min_gpu": 6.0, "ram": 16.0, "name": "Video (Wan 2.2 5B, text or image to video)",
              "what": "Short 720p clips from a text prompt or a picture. Several minutes per clip on a mid-range card."},
}
_trees = {}


def hf_tree(repo):
    t = _trees.get(repo)
    if t and t[1] is not None and time.time() - t[0] < 3600:
        return t[1]
    if t and t[1] is None and time.time() - t[0] < 300:
        raise RuntimeError("Hugging Face did not answer a moment ago")
    req = urllib.request.Request("https://huggingface.co/api/models/%s/tree/main?recursive=true" % repo, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read().decode("utf-8"))
    except Exception:
        _trees[repo] = (time.time(), None)
        raise
    files = {f["path"]: {"size": f.get("size", 0), "sha256": (f.get("lfs") or {}).get("oid")} for f in d if f.get("type") == "file"}
    _trees[repo] = (time.time(), files)
    return files


def comfy_found(s=None):
    s = s or STATE["scan"] or {}
    cs = (s.get("existing") or {}).get("comfyui") or []
    cfgp = (settings.CFG.get("comfyui") or {}).get("path")
    for c in cs:
        if cfgp and os.path.normcase(c["path"]) == os.path.normcase(cfgp):
            return c
    return next((c for c in cs if c["python"]), cs[0] if cs else None)


def comfy_mcp():
    own = os.path.join(settings.DATA, "comfy-venv", "Scripts", "comfy-mcp.exe")
    return own if os.path.exists(own) else shutil.which("comfy-mcp")


def comfy_wanted(s):
    return bool(comfy_found(s))


def _tuned(pid):
    b = (STATE["tune"].get("best") or {}).get(pid) or {}
    return b.get("result") or {}


def placement(s):
    """Where ComfyUI would run next to Qwen, and how much graphics memory and RAM it would get.
    Uses the benchmark's measured VRAM and free RAM when the Setup autotune ran, estimates otherwise."""
    g = s["gpus"]
    ram = s.get("ram_gb") or 0
    pl = STATE["plan"] or {}
    q = pl.get("quant") or "UD-Q3_K_XL"
    qf = [f for f in (quant_files(q) if _hf["files"] else []) if "00001-of" in f["path"]]
    q_gb = qf[0]["size"] / 1e9 if qf else 19.4
    if not g:
        return {"gpu": None, "room_gb": 0, "alone_gb": 0, "ram_free_gb": round(max(0, ram - 4 - q_gb * 0.6), 1), "measured": False,
                "how": "No NVIDIA graphics card was found. ComfyUI's audio and video models need one (or an AMD card set up by hand)."}
    if len(g) >= 2:
        idx = max(range(1, len(g)), key=lambda i: g[i]["vram_gb"])
        r = _tuned("quality")
        room = g[idx]["vram_gb"] - 0.4
        ramf = r.get("ram_free_gb")
        return {"gpu": idx, "room_gb": round(room, 1), "alone_gb": round(room, 1), "measured": ramf is not None,
                "ram_free_gb": round(ramf if ramf is not None else max(0, ram - 4 - q_gb * 0.6), 1),
                "how": "ComfyUI gets the %s (card %d) to itself. Qwen keeps the %s in its normal mode; the All GPUs mode closes ComfyUI first."
                       % (g[idx]["name"], idx, g[0]["name"])}
    r = _tuned("light")
    peak = (r.get("peak_vram") or [None])[0]
    # measured peak already includes the desktop; the estimate adds ~1 GB for it
    used_by_qwen = peak if peak else 6.5
    room = g[0]["vram_gb"] - used_by_qwen - (0.3 if peak else 1.0)
    ramf = r.get("ram_free_gb")
    return {"gpu": 0, "room_gb": round(max(0, room), 1), "alone_gb": round(g[0]["vram_gb"] - 1.0, 1), "measured": peak is not None,
            "ram_free_gb": round(ramf if ramf is not None else max(0, ram - 4 - q_gb * 0.9), 1),
            "how": "One graphics card: Qwen switches to its Light mode (all experts in RAM, about %.1f GB of graphics memory in use%s) "
                   "so ComfyUI can share the %s. Light is about half as fast as Normal." % (used_by_qwen, " measured" if peak else ", estimate", g[0]["name"])}


def _rate(need, pc):
    """yes / limited / no, with the reason in plain words."""
    room, alone, ramf = pc["room_gb"], pc["alone_gb"], pc["ram_free_gb"]
    if pc["gpu"] is None:
        return "no", pc["how"]
    if room >= need["gpu"] and ramf >= need["ram"]:
        return "yes", "Runs next to Qwen: %.1f GB of graphics memory and %.0f GB of free RAM for it (needs about %.0f and %.0f)." % (room, ramf, need["gpu"], need["ram"])
    if room >= need["min_gpu"] and ramf >= need["ram"] * 0.7:
        return "limited", "Runs next to Qwen, but slowly: %.1f GB of graphics memory and %.0f GB of free RAM for it (it would like %.0f and %.0f)." % (room, ramf, need["gpu"], need["ram"])
    if alone >= need["min_gpu"]:
        return "limited", "Not next to Qwen on this PC (only %.1f GB of graphics memory and %.0f GB RAM left for it). It works with Qwen stopped: use the ComfyUI-only button on the Control tab." % (room, ramf)
    return "no", "The graphics card has too little memory (%.1f GB; it needs at least %.0f GB)." % (alone, need["min_gpu"])


def extras():
    """The optional parts, each with "can this PC run it" from the specs and the benchmark."""
    s = STATE["scan"]
    if not s:
        return None
    ex = s.get("existing") or {}
    pc = placement(s)
    c = comfy_found(s)
    out = {"placement": pc, "tuned": bool(STATE["tune"].get("best")), "items": []}
    # vision
    mm = ex.get("mmproj") or []
    own_mm = os.path.join(s["install_dir"], "models", "mmproj-F16.gguf")
    two = len(s["gpus"]) >= 2
    out["items"].append({"id": "vision", "name": "Qwen vision (see screenshots)", "size_gb": 0.9,
                         "installed": bool(mm) or os.path.exists(own_mm), "where": (mm or [own_mm])[0] if (mm or os.path.exists(own_mm)) else None,
                         "rating": "yes" if (s.get("ram_gb") or 0) >= 16 else "limited",
                         "what": "Lets Qwen look at pictures and screenshots of what it built (mmproj-F16.gguf from the same Unsloth repository).",
                         "reason": ("Runs on the processor in the normal modes (no graphics memory, roughly 5-20 s per screenshot)%s."
                                    % (" and on the second card in the All GPUs mode" if two else ""))})
    # ComfyUI itself
    nvidia = bool(s["gpus"])
    out["items"].append({"id": "comfyui", "name": "ComfyUI", "size_gb": 7.0,
                         "installed": bool(c), "where": c["path"] if c else None,
                         "rating": "yes" if nvidia and pc["alone_gb"] >= 6 else ("limited" if nvidia else "no"),
                         "what": "The engine for the audio and video models below. The one-click install also adds Comfy MCP.",
                         "reason": pc["how"] if nvidia else "Needs an NVIDIA card for the one-click install. AMD and Intel: install ComfyUI from comfy.org yourself, then press Re-check."})
    mcp = comfy_mcp()
    out["items"].append({"id": "mcp", "name": "Comfy MCP (lets Qwen use ComfyUI)", "size_gb": 0.1, "installed": bool(mcp), "where": mcp,
                         "needs_comfy": not c, "rating": "yes" if c else "limited",
                         "what": "Comfy-Org's official MCP server. The TODO loop gives it to Qwen only for items about images, sound, music or video, so code items keep a small prompt.",
                         "reason": "Runs on the processor; uses ComfyUI for the actual work." if c else "Needs ComfyUI first."})
    for kind, need in MEDIA_NEEDS.items():
        rating, why = _rate(need, pc)
        try:
            tree = hf_tree(MEDIA[kind][0])
            size = sum((tree.get(f) or {}).get("size", 0) for f, _ in MEDIA[kind][1]) / 1e9
        except Exception:  # noqa: BLE001
            size = None
        out["items"].append({"id": kind, "name": need["name"], "what": need["what"], "size_gb": round(size, 1) if size else None,
                             "installed": bool(c and c["media"].get(kind)), "where": c["path"] if c else None,
                             "needs_comfy": not c, "rating": rating, "reason": why})
    STATE["extras"] = out
    return out


def install_extra(name):
    s = STATE["scan"]
    if not s:
        return False, "Run the system check first."
    if name == "mcp":
        c = comfy_found(s)
        if not c:
            return False, "Install ComfyUI first."
        subprocess.Popen(["cmd", "/c", 'title Installing Comfy MCP && powershell -NoProfile -ExecutionPolicy Bypass -File "%s" -McpOnly -Workspace "%s" '
                          '&& echo. && echo Done. You can close this window. && pause' % (os.path.join(settings.ROOT, "setup-comfyui.ps1"), c["path"])],
                         creationflags=0x00000010)
        return True, "The Comfy MCP installer opened in a new window (a minute or two). Press Re-check when it is done."
    if name == "comfyui":
        if comfy_found(s):
            return False, "ComfyUI is already on this PC; it is reused."
        gpu = "nvidia" if s["gpus"] else ("amd" if any("amd" in (g["name"] or "").lower() or "radeon" in (g["name"] or "").lower()
                                                       for g in s["other_gpus"]) else "cpu")
        if gpu == "cpu":
            return False, "ComfyUI's audio and video models need a graphics card."
        subprocess.Popen(["cmd", "/c", 'title Installing ComfyUI && powershell -NoProfile -ExecutionPolicy Bypass -File "%s" -Gpu %s '
                          '&& echo. && echo Done. You can close this window. && pause' % (os.path.join(settings.ROOT, "setup-comfyui.ps1"), gpu)],
                         creationflags=0x00000010)
        return True, "The ComfyUI installer opened in a new window (10-20 minutes). Press Re-check when it is done."
    if STATE["dl"]["running"]:
        return False, "A download is already running."
    files = []
    if name == "vision":
        f = hf_files().get("mmproj-F16.gguf")
        if not f:
            return False, "mmproj-F16.gguf was not found in the Unsloth repository."
        files.append({"kind": "model", "path": "mmproj-F16.gguf", "url": HF_FILE + "mmproj-F16.gguf", "size": f["size"], "sha256": f["sha256"],
                      "dest": os.path.join(s["install_dir"], "models", "mmproj-F16.gguf"), "shared": False})
    elif name in MEDIA:
        c = comfy_found(s)
        if not c:
            return False, "Install ComfyUI first."
        repo, fl = MEDIA[name]
        tree = hf_tree(repo)
        for f, sub in fl:
            t = tree.get(f)
            if not t:
                return False, "%s is no longer in %s; this version of Qwen Live needs an update." % (f, repo)
            files.append({"kind": "media", "path": os.path.basename(f), "url": "https://huggingface.co/%s/resolve/main/%s" % (repo, f),
                          "size": t["size"], "sha256": t["sha256"], "dest": os.path.join(c["path"], "models", sub, os.path.basename(f)), "shared": False})
    else:
        return False, "unknown option"
    need = sum(f["size"] for f in files if not os.path.exists(f["dest"])) / 1e9
    try:
        free = shutil.disk_usage(os.path.dirname(os.path.dirname(files[0]["dest"])) if os.path.exists(os.path.dirname(os.path.dirname(files[0]["dest"]))) else settings.ROOT).free / 1e9
    except OSError:
        free = None
    if free is not None and free < need + 2:
        return False, "Not enough free disk space (%.1f GB needed, %.1f GB free)." % (need, free)
    STATE["dl"] = {"running": True, "files": [{"path": f["path"], "size": f["size"], "done": 0, "state": "waiting", "shared": False} for f in files],
                   "log": [], "error": None, "done": False}
    if name == "vision":
        settings.CFG["vision"] = True
        settings.save(extra=("vision",))
    threading.Thread(target=_download_worker, args=(files,), daemon=True).start()
    return True, "Downloading %.1f GB. Press Re-check when it is done, then Save launcher + buttons." % need


def use_comfy(path):
    """Remember a ComfyUI folder (and which card it runs on) in config.json."""
    s = STATE["scan"] or {}
    pc = placement(s) if s else {"gpu": None}
    c = dict(settings.CFG.get("comfyui") or {})
    c["path"] = path
    c.setdefault("url", "http://127.0.0.1:8188")
    if pc.get("gpu") is not None and len(s.get("gpus") or []) >= 2:
        c["cuda_device"] = pc["gpu"]
    c.setdefault("mcp", True)
    settings.CFG["comfyui"] = c
    settings.save(extra=("comfyui",))



# ------------------------------------------------------------------ 5. save launcher + dashboard buttons
def save_launchers():
    pl = STATE["plan"]
    if not pl:
        return False, "Run the system check first."
    exe = find_server(pl["install_dir"])
    if not exe:
        return False, "llama-server was not found. Download the files first."
    best = (STATE["tune"].get("best") or {})
    port = settings.server_port()
    out_dir = os.path.join(pl["install_dir"])
    launchers = []
    lines = ["# Qwen 4 launcher written by the Qwen Live Setup tab (%s)." % time.strftime("%Y-%m-%d"),
             "#   powershell -ExecutionPolicy Bypass -File start-qwen4.ps1 -Profile <name>   (profiles below)",
             "# Tuned flags come from the Setup tab's benchmark on this PC. Re-run Setup after a hardware change.",
             "param([string]$Profile = '%s', [switch]$Lan)" % (pl["profiles"][0]["id"] if pl["profiles"] else "quality"),
             "$exe = '%s'" % exe.replace("'", "''"), "$p = @{}"]
    c = comfy_found()
    if c and not comfy_cfg_path():
        use_comfy(c["path"])
    two = len((STATE["scan"] or {}).get("gpus") or []) >= 2
    skipped = []
    for prof in pl["profiles"]:
        if not os.path.exists(model_path(pl["install_dir"], prof["quant"])):
            skipped.append(prof["label"])     # only buttons for models that are really on this PC
            continue
        tuned = best.get(prof["id"], {}).get("profile") or prof
        args = server_args(tuned, pl["install_dir"], port)
        lines.append("$p['%s'] = @(%s)" % (prof["id"], ", ".join("'%s'" % a.replace("'", "''") for a in args)))
        cmd = 'powershell -NoProfile -ExecutionPolicy Bypass -File "%s" -Profile %s' % (os.path.join(out_dir, "start-qwen4.ps1"), prof["id"])
        r = best.get(prof["id"], {}).get("result") or {}
        speed = (", ~%d read / %d write tok/s" % (r["read_tps"], r["write_tps"])) if r.get("read_tps") else ""
        note = "%s, %dK context%s%s" % (prof["quant"], tuned["ctx"] // 1024, " + vision" if prof.get("vision") else "", speed)
        # ComfyUI next to Qwen: with two cards it has the second one (closed for All GPUs); with one card it shares it in Light
        cm = ""
        if c:
            cm = ("stop" if prof["id"] == "multi" else "") if two else ("start" if prof["id"] == "light" else "stop")
        launchers.append({"id": prof["id"], "label": prof["label"], "command": cmd, "note": note, "comfyui": cm,
                          "profile": prof["id"]})
        if c and two and prof["id"] == "quality":
            launchers.append({"id": "quality-comfy", "label": "%s + ComfyUI" % prof["label"], "command": cmd, "comfyui": "start",
                              "profile": prof["id"], "note": note + "; ComfyUI on the second card"})
    lines += ["if (-not $p.ContainsKey($Profile)) { Write-Host \"Unknown profile $Profile. Use one of: $($p.Keys -join ', ')\"; exit 1 }",
              "$a = $p[$Profile]",
              "$env:CUDA_DEVICE_ORDER = 'PCI_BUS_ID'   # CUDA0 = the first card nvidia-smi lists",
              "if ($Lan) { $i = [array]::IndexOf($a, '--host'); $a[$i + 1] = '0.0.0.0' }",
              "Write-Host \"Starting Qwen 4 ($Profile) on port %d ...\"" % port, "& $exe @a"]
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "start-qwen4.ps1"), "w", encoding="utf-8-sig") as fh:
        fh.write("\r\n".join(lines) + "\r\n")
    with open(os.path.join(out_dir, "tuning-results.json"), "w", encoding="utf-8") as fh:
        json.dump({"date": time.strftime("%Y-%m-%d %H:%M"), "scan": STATE["scan"], "plan": pl, "tune": STATE["tune"]}, fh, indent=1, default=str)
    settings.CFG["launchers"] = launchers
    settings.save(extra=("launchers",))
    return True, "Saved start-qwen4.ps1 and %d launcher button(s) (Control tab).%s" % (
        len(launchers), (" Skipped (model not downloaded): %s." % ", ".join(skipped)) if skipped else "")


def comfy_cfg_path():
    p = (settings.CFG.get("comfyui") or {}).get("path")
    return p if p and os.path.exists(os.path.join(p, "main.py")) else None


_ext_t = [0]


def view():
    if STATE["scan"] and (STATE["extras"] is None or time.time() - _ext_t[0] > 15):
        _ext_t[0] = time.time()
        try:
            extras()
        except Exception as e:  # noqa: BLE001
            STATE["extras"] = {"error": str(e), "items": []}
    return {"scan": STATE["scan"], "plan": STATE["plan"], "extras": STATE["extras"], "dl": {k: v for k, v in STATE["dl"].items() if k != "cancel"},
            "tune": {k: v for k, v in STATE["tune"].items() if k != "cancel"}, "install_default": INSTALL_DEFAULT,
            "tested_build": TESTED_BUILD}
