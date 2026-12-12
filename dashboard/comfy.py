"""ComfyUI next to Qwen: status, start and stop. Only shown when config.json has a ComfyUI ("comfyui.path"),
which the Setup tab fills in when it finds or installs one.

config.json:
  "comfyui": {"path": "D:\\ComfyUI", "url": "http://127.0.0.1:8188", "python": "", "cuda_device": 1, "extra_args": ""}

  path         the ComfyUI folder (the one with main.py)
  python       the Python that runs it; empty = found automatically (venv, .venv, portable python_embeded,
               or the Setup tab's data\\comfy-venv)
  cuda_device  which NVIDIA card ComfyUI uses (nvidia-smi numbering); empty = ComfyUI's own choice
Stopping only touches ComfyUI's own main.py processes from that folder: never Qwen or other Python programs.
"""
import json
import os
import subprocess
import time
import urllib.parse
import urllib.request

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

import settings

NEW_CONSOLE = 0x00000010


def cfg():
    c = settings.CFG.get("comfyui") or {}
    return c if isinstance(c, dict) else {}


def path():
    p = cfg().get("path") or ""
    return p if p and os.path.exists(os.path.join(p, "main.py")) else ""


def url():
    return (cfg().get("url") or "http://127.0.0.1:8188").rstrip("/")


def port():
    return urllib.parse.urlparse(url()).port or 8188


def find_python(folder):
    """The Python that belongs to a ComfyUI folder."""
    c = cfg().get("python")
    if c and os.path.exists(c):
        return c
    for rel in (("venv", "Scripts", "python.exe"), (".venv", "Scripts", "python.exe"), ("..", "python_embeded", "python.exe"),
                ("venv", "bin", "python"), (".venv", "bin", "python")):
        p = os.path.normpath(os.path.join(folder, *rel))
        if os.path.exists(p):
            return p
    own = os.path.join(settings.DATA, "comfy-venv", "Scripts", "python.exe")
    if os.path.normcase(os.path.abspath(folder)).startswith(os.path.normcase(os.path.abspath(settings.DATA))) and os.path.exists(own):
        return own
    return None


def status():
    v = {"configured": bool(path()), "path": path(), "url": url(), "up": False, "gpu": cfg().get("cuda_device")}
    if not v["configured"]:
        return v
    try:
        with urllib.request.urlopen(url() + "/system_stats", timeout=1.5) as r:
            d = json.loads(r.read().decode("utf-8"))
        v["up"] = True
        dev = (d.get("devices") or [{}])[0]
        v["device"] = (dev.get("name") or "").split(":")[-1].strip()[:60]
        v["vram_free_gb"] = round((dev.get("vram_free") or 0) / 1073741824, 1)
        v["version"] = (d.get("system") or {}).get("comfyui_version")
    except Exception:  # noqa: BLE001
        pass
    v["can_start"] = bool(find_python(path()))
    return v


def _procs():
    """ComfyUI's own main.py processes started from the configured folder."""
    folder = os.path.normcase(os.path.abspath(path() or "?"))
    out = []
    if not psutil:
        return out
    for p in psutil.process_iter(["pid", "name"]):
        if "python" not in (p.info["name"] or "").lower():
            continue
        try:
            cmd = p.cmdline()
            cwd = p.cwd()
        except Exception:  # noqa: BLE001
            continue
        if not any(os.path.basename(a).lower() == "main.py" for a in cmd):
            continue
        main = next(a for a in cmd if os.path.basename(a).lower() == "main.py")
        full = os.path.normcase(os.path.abspath(os.path.join(cwd, main)))
        if os.path.dirname(full) == folder:
            out.append(p)
    return out


def start():
    folder = path()
    if not folder:
        return False, "ComfyUI is not set up (Setup tab, or comfyui.path in config.json)."
    if status()["up"]:
        return True, "ComfyUI is already running."
    py = find_python(folder)
    if not py:
        return False, "Could not find the Python that runs ComfyUI. Set comfyui.python in config.json."
    args = [py, "main.py", "--listen", "127.0.0.1", "--port", str(port())]
    dev = cfg().get("cuda_device")
    if dev not in (None, ""):
        args += ["--cuda-device", str(dev)]
    args += [a for a in (cfg().get("extra_args") or "").split() if a]
    env = dict(os.environ, CUDA_DEVICE_ORDER="PCI_BUS_ID")   # --cuda-device N = the Nth card nvidia-smi lists
    subprocess.Popen(args, cwd=folder, env=env, creationflags=NEW_CONSOLE if os.name == "nt" else 0)
    return True, "ComfyUI is starting in its own window."


def stop():
    ps = _procs()
    if not ps:
        return True, "ComfyUI is not running."
    for p in ps:
        try:
            for c in p.children(recursive=True):
                c.kill()
            p.kill()
        except Exception:  # noqa: BLE001
            pass
    time.sleep(1)
    return True, "ComfyUI is stopped; its graphics memory is free again."


def wait_up(secs=120):
    end = time.time() + secs
    while time.time() < end:
        if status()["up"]:
            return True
        time.sleep(2)
    return False
