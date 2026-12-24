import re
"""Settings for Qwen Live: one config.json at the repository root, shared by the dashboard and the loop scripts.

On first start config.json is created from config.example.json. Missing keys fall back to DEFAULTS, so an old
config keeps working after an update. Relative paths are relative to the repository root.
"""
import copy
import json
import os
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CFG_PATH = os.path.join(ROOT, "config.json")
EXAMPLE_PATH = os.path.join(ROOT, "config.example.json")
VERSION_PATH = os.path.join(ROOT, "VERSION")

DEFAULTS = {
    "port": 8765,
    "user_name": "",
    "assistant_name": "Qwen",
    "server": {
        "url": "http://127.0.0.1:8080",
        "api_key": "",
        "model": "",
        "kind": "auto",
        "disable_thinking_for_chat": True,
    },
    "launchers": [],
    "projects_root": "",
    "project": "",
    "data_dir": "data",
    "loop": {
        "agent": "cline",
        "cline_path": "",
        "cline_data_dir": "",
        "check_command": "",
        "round_timeout_s": 1800,
        "plan_timeout_s": 420,
        "max_attempts": 2,
        "max_split_depth": 3,
        "max_skips": 8,
        "direct_plan": True,
        "lessons_chars": 6000,
        "rules_file": "rules/code-standards.md",
        "comfy_on_demand": True,
        "kill_guard": True,
        "scope_guard": True,
        "keep_work": True,
        "max_rounds": 100,
        "plan": True,
        "learn": True,
        "use_git": True,
        "repeat_limit": 3,
        "slow_minutes": 15,
    },
    "media_folders": [],
    "screenshot_folders": [],
    "snapshot": {
        "enabled": False,
        "entry": "main.py",
        "min_interval_s": 180,
        "timeout_s": 40,
        "keys": [],
        "captures": [1.0, 3.0, 6.0],
    },
    "lan": {"enabled": False},
    "remote": {"enabled": False, "port": 8767},
    "notify": True,
    "update_check": {"enabled": True, "repo": "emilk143/qwen4-live-dashboard"},
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load():
    if not os.path.exists(CFG_PATH) and os.path.exists(EXAMPLE_PATH):
        shutil.copyfile(EXAMPLE_PATH, CFG_PATH)
    raw = {}
    if os.path.exists(CFG_PATH):
        with open(CFG_PATH, encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    return raw, _merge(DEFAULTS, raw)


RAW, CFG = load()


def save(extra=()):
    """Writes back only what the user had plus keys the dashboard changed (lan, notify, project, and extra)."""
    for k in ("lan", "remote", "notify", "project") + tuple(extra):
        if k in CFG:
            RAW[k] = CFG[k]
    with open(CFG_PATH, "w", encoding="utf-8") as fh:
        json.dump(RAW, fh, indent=2)


def path(p):
    """Resolves a configured path: '' stays '', relative paths are relative to the repository root."""
    if not p:
        return ""
    p = os.path.expandvars(os.path.expanduser(p))
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(ROOT, p))


DATA = path(CFG.get("data_dir") or "data")
LESSONS_DIR = os.path.join(DATA, "lessons")
STEER_DIR = os.path.join(DATA, "steer")
STOP_FLAG = os.path.join(DATA, "stop-after-item.flag")
REJECTED_ROOT = os.path.join(DATA, "rejected")
BACKUPS = os.path.join(DATA, "todo-backups")
HISTORY = os.path.join(DATA, "history")
SNAP_ROOT = os.path.join(DATA, "snapshots")
WORK_ROOT = os.path.join(DATA, "_work")
PLAY_BUILDS = os.path.join(DATA, "play-builds")
SCRIPTS = os.path.join(ROOT, "scripts")
LOOP_SCRIPT = os.path.join(SCRIPTS, "run-todo.ps1")
for _d in (DATA, LESSONS_DIR, STEER_DIR):
    os.makedirs(_d, exist_ok=True)
_lessons = os.path.join(LESSONS_DIR, "lessons.md")
if not os.path.exists(_lessons):
    with open(_lessons, "w", encoding="utf-8") as fh:
        fh.write("# Lessons\n\nShort lessons the TODO loop writes after a failed or slow item. Qwen reads them.\n\n"
                 "Standing rule: when .plan.md exists, follow it step by step and mark each step DONE or FAILED in it.\n\n")


def version():
    try:
        with open(VERSION_PATH, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return "0.0.0"


def server_url():
    return (CFG["server"].get("url") or "http://127.0.0.1:8080").rstrip("/").removesuffix("/v1")


def server_port():
    import urllib.parse
    u = urllib.parse.urlparse(server_url())
    return u.port or (443 if u.scheme == "https" else 80)


def server_headers():
    h = {"Content-Type": "application/json"}
    if CFG["server"].get("api_key"):
        h["Authorization"] = "Bearer " + CFG["server"]["api_key"]
    return h


def user_name():
    return (CFG.get("user_name") or "").strip() or "the user"


def assistant_name():
    return (CFG.get("assistant_name") or "").strip() or "Qwen"


NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .'-]{0,23}$")


def save_names(body):
    """Saves the assistant's name ("ai_name" -> assistant_name) and/or your name (user_name) to config.json."""
    changed = {}
    for key, cfg_key in (("ai_name", "assistant_name"), ("user_name", "user_name")):
        if key in body:
            v = " ".join(str(body.get(key) or "").split())
            if v and not NAME_OK.match(v):
                return {"ok": False, "msg": "Use a short plain name (letters, numbers, spaces, - . ' and up to 24 characters)."}
            changed[cfg_key] = v
    if "face" in body:   # the face picked on the Talk tab, so every device shows the same one
        v = str(body.get("face") or "").strip()
        if not re.match(r"^[a-z0-9-]{1,20}$", v):
            return {"ok": False, "msg": "Unknown face."}
        changed["face"] = v
    if not changed:
        return {"ok": False, "msg": "Nothing to save."}
    for k, v in changed.items():
        if v:
            CFG[k] = v
        else:
            CFG.pop(k, None)
            RAW.pop(k, None)
    save(tuple(k for k, v in changed.items() if v))
    return {"ok": True, "ai": assistant_name(), "user": (CFG.get("user_name") or "").strip()}
