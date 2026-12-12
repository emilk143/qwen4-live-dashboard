"""Update check: compares VERSION with the latest GitHub release, at start-up and then twice a day.

Only one anonymous request to api.github.com is made (no data about you is sent). Turn it off with
"update_check": {"enabled": false} in config.json. Updating itself is done by update.ps1 (or the button in the
dashboard, which runs it in a new window).
"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.request

import settings

_st = {"latest": None, "url": None, "notes": "", "checked": None, "error": None}


def parse(v):
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", v or "")
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def repo():
    return (settings.CFG.get("update_check") or {}).get("repo") or ""


def check():
    uc = settings.CFG.get("update_check") or {}
    if not uc.get("enabled", True) or not repo():
        return
    try:
        req = urllib.request.Request("https://api.github.com/repos/%s/releases/latest" % repo(),
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "qwen-live-dashboard"})
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.loads(r.read().decode("utf-8"))
        _st.update(latest=(d.get("tag_name") or "").lstrip("v"), url=d.get("html_url"), notes=(d.get("body") or "")[:3000],
                   checked=time.time(), error=None)
    except Exception as e:  # noqa: BLE001
        _st.update(checked=time.time(), error=str(e)[:200])


def loop():
    while True:
        check()
        time.sleep(12 * 3600)


def start():
    threading.Thread(target=loop, daemon=True).start()


def view():
    cur = settings.version()
    latest = _st["latest"]
    return {"version": cur, "latest": latest, "update_available": bool(latest) and parse(latest) > parse(cur),
            "release_url": _st["url"], "notes": _st["notes"], "checked": _st["checked"], "error": _st["error"],
            "repo": repo(), "enabled": (settings.CFG.get("update_check") or {}).get("enabled", True)}


def run_update():
    """Opens update.ps1 in its own window. It waits for the dashboard to close, updates, then starts it again."""
    script = os.path.join(settings.ROOT, "update.ps1")
    if not os.path.exists(script):
        return False, "update.ps1 is missing."
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script, "-Restart",
                      "-DashboardPid", str(os.getpid())], creationflags=0x00000010, cwd=settings.ROOT)
    return True, "The updater opened in a new window. The dashboard restarts when it is done."
