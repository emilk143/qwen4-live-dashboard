"""Qwen Live Dashboard: a small local web server that shows (and controls) what a local Qwen 4 coding loop is doing.

  python server.py                       (project from config.json)
  python server.py --project "D:\\Projects\\My Game" --port 8765

Only Python's standard library. Read-only toward the project: git runs with --no-optional-locks (never writes
the index), files are read in one go and closed at once, and game snapshots run in a COPY of the project
(in this folder's _work) at idle priority. Binds to 127.0.0.1 only.
"""
import argparse
import hashlib
import json
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import settings  # noqa: E402
import backend  # noqa: E402
import control  # noqa: E402
import extras  # noqa: E402
import remote  # noqa: E402  (access from anywhere, through Tailscale)
import play  # noqa: E402
import port  # noqa: E402
import packs  # noqa: E402
import updates  # noqa: E402
import setup_wizard  # noqa: E402
import comfy  # noqa: E402
import inbox  # noqa: E402
import github  # noqa: E402
import progress  # noqa: E402
import projectbin  # noqa: E402  (Projects tab: delete a project, bring it back)
import comfy_status  # noqa: E402
import modelwork  # noqa: E402  (Progress tab: which model did what on this project)
import modellab  # noqa: E402  (Models tab: find, install, benchmark and switch local models)
from errlog import errlog  # noqa: E402
import errlog as errlog_mod  # noqa: E402
_LEARN = {"mod": None, "mtime": 0}


def mentor_mod():
    """scripts/mentor.py (the loop runs it too)."""
    if settings.SCRIPTS not in sys.path:
        sys.path.insert(1, settings.SCRIPTS)
    import mentor
    return mentor


def mentor_watcher():
    """Lets the mentor look at waiting lesson proposals every 5 minutes, only when you switched that on."""
    while True:
        time.sleep(300)
        try:
            m = mentor_mod()
            c = m.load()
            if c["enabled"] and c["review"]:
                done = m.review().get("done")
                if done:
                    control.note("Mentor: decided %d lesson proposal(s). See the Learning tab." % done)
        except Exception as e:  # noqa: BLE001
            errlog("mentor", e)


def learn_mod():
    """scripts/learn.py (next to the loop). Reloaded when it changes, so edits need no restart."""
    import importlib
    path = os.path.join(settings.SCRIPTS, "learn.py")
    mt = os.path.getmtime(path)
    if _LEARN["mod"] is None:
        sys.path.insert(1, settings.SCRIPTS)
        _LEARN["mod"] = importlib.import_module("learn")
    elif mt != _LEARN["mtime"]:
        _LEARN["mod"] = importlib.reload(_LEARN["mod"])
    _LEARN["mtime"] = mt
    _LEARN["mod"].set_data(settings.DATA)
    return _LEARN["mod"]
import goal  # noqa: E402
CFG = settings.CFG
SNAP_ROOT = settings.SNAP_ROOT
WORK_ROOT = settings.WORK_ROOT
NO_WINDOW = 0x08000000
IDLE = 0x00000040
BELOW_NORMAL = 0x00004000

IMG = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
AUD = {".wav", ".ogg", ".mp3", ".flac", ".m4a"}
VID = {".mp4", ".webm"}
SKIP_DIRS = {".git", "__pycache__", "node_modules", "build", ".venv", "venv", "_inbox"}
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
TS = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)$")

lock = threading.RLock()
STARTED = time.time()


def set_low_priority():
    if os.name == "nt":
        try:
            import psutil
            psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        except Exception:  # noqa: BLE001
            pass


def read_bytes(path, limit=40 * 1024 * 1024):
    with open(path, "rb") as fh:  # read in one go, close at once (never hold project files open)
        return fh.read(limit)


def read_text(path, limit=2 * 1024 * 1024):
    try:
        return read_bytes(path, limit).decode("utf-8", "replace")
    except OSError:
        return None


def slug(p):
    return re.sub(r"[^\w.-]+", "_", os.path.basename(os.path.normpath(p))) or "project"


# Learning and Models take most of a second to build; their answers are reused for a few seconds .
_slow_cache = {}


def slow_cached(key, ttl, fn):
    hit = _slow_cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    _slow_cache[key] = (time.time(), val)
    return val


# ------------------------------------------------------------------ state per project
class Project:
    def __init__(self, path):
        self.path = os.path.normpath(path)
        self.name = os.path.basename(self.path)
        self.log = os.path.join(self.path, "todo-run.log")
        self.log_off = 0
        self.feed = []          # recent log lines: {t, kind, text}
        self.rounds = []        # parsed rounds
        self.run_state = "unknown"
        self.run_started = None
        self.goal = None        # goal mode: {cycle, max, checks, passing, added, phase: reviewing|planning|working|reached|limit|stopped, since}
        self.last_marker = ""
        self.last_marker_ts = None
        self.cache = {}
        self.snap = {"running": False, "last": None, "last_try": 0, "last_key": None, "error": None, "log": ""}

    # ---- log parsing (incremental)
    def update_log(self):
        try:
            size = os.path.getsize(self.log)
        except OSError:
            return
        if size < self.log_off:
            self.log_off, self.feed, self.rounds = 0, [], []
        if size == self.log_off:
            return
        start = self.log_off
        if start == 0 and size > 3 * 1024 * 1024:
            start = size - 3 * 1024 * 1024
        with open(self.log, "rb") as fh:
            fh.seek(start)
            data = fh.read(size - start)
        cut = data.rfind(b"\n")
        if cut < 0:
            return
        data = data[: cut + 1]
        self.log_off = start + len(data)
        for raw in data.decode("utf-8", "replace").replace("\x00", "").splitlines():
            self._line(raw)
        if start > 0 and self.log_off == size and self.run_state == "unknown":
            self._older_run_state(start)
        if self.run_state == "unknown":
            # The loop process for this project is alive: it is running, whatever the log's tail says.
            try:
                lp = control.procs()["loop"]
                if lp and os.path.normcase(os.path.normpath(lp["project"])) == os.path.normcase(self.path):
                    self.run_state = "running"
            except Exception as e:  # noqa: BLE001
                errlog("run state check", e)
        self.feed = self.feed[-600:]
        self.rounds = self.rounds[-200:]

    def _add(self, e):
        e["r"] = self.rounds[-1]["round"] if self.rounds else 0
        if self.goal and self.goal["phase"] in ("reviewing", "planning"):
            e["g"] = self.goal["cycle"]   # goal review output (no round of its own)
        e["n"] = len(self.rounds)
        self.feed.append(e)

    def _older_run_state(self, end):
        """The first read only takes the log's last 3 MB. If the run's start (or end) line is further back, look for the
        newest one there, so a dashboard restart mid-run still knows the loop is running ."""
        pat = re.compile(rb"\] (=== Run started|=== Log continued|=== Run ended|STOPPED|All TODO items)[^\n]*")
        step = 2 * 1024 * 1024
        try:
            with open(self.log, "rb") as fh:
                pos = end
                while pos > 0:
                    lo = max(0, pos - step)
                    fh.seek(lo)
                    chunk = fh.read(pos - lo + 200)
                    hits = list(pat.finditer(chunk))
                    if hits:
                        h = hits[-1]
                        self.run_state = "running" if h.group(1) in (b"=== Run started", b"=== Log continued") else "ended"
                        if self.run_state == "running":
                            m = re.search(rb"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]", chunk[max(0, h.start() - 30):h.start() + 2])
                            if m:
                                self.run_started = m.group(1).decode()
                        return
                    pos = lo
        except OSError:
            pass
        self.feed = self.feed[-600:]
        self.rounds = self.rounds[-200:]

    def _add(self, e):
        e["r"] = self.rounds[-1]["round"] if self.rounds else 0
        if self.goal and self.goal["phase"] in ("reviewing", "planning"):
            e["g"] = self.goal["cycle"]   # goal review output (no round of its own)
        e["n"] = len(self.rounds)
        self.feed.append(e)

    def _line(self, raw):
        raw = raw.lstrip("\ufeff")
        if "\u0393" in raw:  # UTF-8 that went through the console as code page 437 ("ΓÇö" for a dash)
            try:
                raw = raw.encode("cp437").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
        line = ANSI.sub("", raw).replace("\u0393\u00c4\u2510", "\u23bf").replace("\u0393\u00c7\u00f6", "-").replace("\u0393\u00c7\u00ff", "'").rstrip()
        if not line.strip():
            return
        m = TS.match(line)
        if m:
            ts, msg = m.group(1), m.group(2)
            kind = "loop"
            s = msg.strip()
            rm = re.match(r"Round (\d+) \(attempt (\d+)\): (.*)$", s)
            if rm:
                self.rounds.append({"round": int(rm.group(1)), "attempt": int(rm.group(2)),
                                    "item": rm.group(3).replace("  [no MCP]", ""), "start": ts,
                                    "result": "running", "phase": "starting", "checks": [], "commit": None,
                                    "why": "", "mins": None,
                                    "work_start": ts if int(rm.group(2)) > 1 else None})
                kind = "round"
            if rm and self.goal and self.goal["phase"] in ("planning", "working"):
                self.goal["phase"] = "working"
                self.rounds[-1]["goal_cycle"] = self.goal["cycle"]
            gm = re.match(r"Goal review (\d+) of up to (\d+).*?\((\d+) checks\)", s)
            if gm:
                old = self.goal or {}
                self.goal = {"cycle": int(gm.group(1)), "max": int(gm.group(2)), "checks": int(gm.group(3)),
                             "passing": old.get("passing"), "added": 0, "phase": "reviewing", "since": ts}
                kind = "goal"
            elif s.startswith("goal review:") and self.goal:
                kind = "goal"
                pm = re.match(r"goal review: (\d+) of (\d+) checks pass", s)
                am = re.match(r"goal review: added (\d+) new items", s)
                if pm:
                    self.goal.update(passing=int(pm.group(1)), checks=int(pm.group(2)), phase="planning")
                elif am:
                    self.goal.update(added=int(am.group(1)), phase="working")
            elif s.startswith("STOPPED: Goal reached") and self.goal:
                self.goal.update(phase="reached", passing=self.goal["checks"])
            elif s.startswith("STOPPED: goal mode") and self.goal:
                self.goal["phase"] = "limit" if "limit" in s else "stopped"
            r = self.rounds[-1] if self.rounds else None
            if s.startswith("=== Log continued"):     # the loop started a fresh log file mid-run
                self.run_state = "running"
                m2 = re.search(r"run started (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", s)
                self.run_started = m2.group(1) if m2 else (self.run_started or ts)
            if s.startswith("=== Run started"):
                self.run_state = "running"
                self.run_started = ts
                self.goal = None
            elif s.startswith("=== Run ended") or s.startswith("STOPPED") or s.startswith("All TODO items"):
                self.run_state = "ended"
                kind = "stop" if s.startswith("STOPPED") else "loop"
            if r is not None and r["result"] in ("running", "passed", "failed"):
                if s == "planning...":
                    r["phase"] = "planning"
                elif s.startswith("plan written") or s.startswith("no plan was written"):
                    r["phase"], r["work_start"] = "working", ts
                elif s.startswith("done in"):
                    r["result"], r["phase"] = "passed", "finishing"
                    r["mins"] = s.replace("done in", "").replace("min", "").strip()
                    kind = "pass"
                elif s.startswith("FAILED after"):
                    r["result"], r["phase"] = "failed", "finishing"
                    fm = re.match(r"FAILED after ([\d.]+) min: (.*)", s)
                    if fm:
                        r["mins"], r["why"] = fm.group(1), fm.group(2)
                    kind = "fail"
                elif s.startswith("learning:"):
                    r["phase"] = "learning"
                elif s.startswith("git: committed"):
                    cm = re.match(r"git: committed (\w+)", s)
                    r["commit"] = cm.group(1) if cm else None
                    kind = "git"
                elif s.startswith("git:"):
                    kind = "git"
                elif s.startswith("STOPPING this try"):
                    kind = "fail"
                elif s.startswith("steer:"):
                    kind = "steer"
                    r["steer"] = s[6:].strip()
            self.last_marker, self.last_marker_ts = s, ts
            self._add({"t": ts, "kind": kind, "text": s})
            return
        s = line.strip()
        if s.startswith("check:"):
            r = self.rounds[-1] if self.rounds else None
            c = s[6:].strip()
            if r is not None:
                r["phase"] = "checking"
                r["checks"].append(c)
            kind = "check-pass" if c.startswith(("PASS", "ALL CHECKS PASSED")) else ("check-fail" if c.startswith(("FAIL", "CHECKS FAILED")) else "check")
            self._add({"t": None, "kind": kind, "text": c})
            return
        am = re.match(r"^\[(\w+)\]\s*(.*)$", s)
        if am:
            tool = am.group(1)
            kind = {"editor": "edit", "write_to_file": "edit", "replace_in_file": "edit", "read_files": "read",
                    "run_commands": "cmd", "execute_command": "cmd", "search_files": "read", "list_files": "read",
                    "abort": "fail", "use_mcp_tool": "mcp", "error": "fail"}.get(tool, "tool")
            if tool.startswith("mcp") or "use_mcp" in tool:
                kind = "mcp"
            self._add({"t": None, "kind": kind, "tool": tool, "text": am.group(2)[:400]})
            return
        if s.startswith("\u23bf"):
            if self.feed and self.feed[-1].get("tool"):
                self.feed[-1]["result"] = s[1:].strip()[:300]
            return
        self._add({"t": None, "kind": "say", "text": s[:600]})

    # ---- TODO.md
    def todo(self):
        txt = read_text(os.path.join(self.path, "TODO.md")) or ""
        done = len(re.findall(r"(?m)^\s*- \[x\]", txt, re.I))
        lines = txt.splitlines()
        open_items, current, blocked = [], None, []
        for i, l in enumerate(lines):
            mm = re.match(r"^\s*- \[ \]\s*(.+)$", l)
            if mm:
                open_items.append(mm.group(1).strip())
                if current is None:
                    current = mm.group(1).strip()
                    for n in lines[i + 1:i + 6]:
                        if re.match(r"^\s*> (Blocked|Loop):", n):
                            blocked.append(n.strip()[2:])
                        elif re.match(r"^\s*- \[", n):
                            break
        return {"done": done, "open": len(open_items), "current": current, "next": [x[:220] for x in open_items[1:]], "notes": blocked}

    # ---- git (read only)
    def git(self, *args, timeout=15):
        try:
            p = subprocess.run(["git", "--no-optional-locks", "-C", self.path, *args], capture_output=True,
                               timeout=timeout, creationflags=NO_WINDOW if os.name == "nt" else 0,
                               env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat", "LC_ALL": "C"})
            return p.stdout.decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            return ""

    def cached(self, key, ttl, fn):
        now = time.time()
        c = self.cache.get(key)
        if c and now - c[0] < ttl:
            return c[1]
        v = fn()
        self.cache[key] = (now, v)
        return v

    def worktree(self):
        def build():
            if not os.path.isdir(os.path.join(self.path, ".git")):
                return {"git": False}
            head = self.git("rev-parse", "--short", "HEAD").strip()
            status = [l for l in self.git("status", "--porcelain", "-uall").splitlines() if l.strip()]
            diff = self.git("diff", "HEAD", "--", ".", ":(exclude)TODO.md")
            todo_diff = self.git("diff", "HEAD", "--", "TODO.md")
            untracked = []
            for l in status:
                if l.startswith("??"):
                    rel = l[3:].strip().strip('"')
                    full = os.path.join(self.path, rel)
                    ext = os.path.splitext(rel)[1].lower()
                    body = None
                    if ext in (".py", ".md", ".txt", ".json", ".ps1", ".cfg", ".toml", ".html", ".js", ".css") and os.path.getsize(full) < 60000:
                        body = read_text(full, 60000)
                    untracked.append({"path": rel, "text": body, "media": ext in IMG | AUD | VID,
                                      "file": full})
            if len(diff) > 400000:
                diff = diff[:400000] + "\n... (diff cut off)"
            key = hashlib.sha1((head + diff + "".join(status)).encode("utf-8", "replace")).hexdigest()
            return {"git": True, "head": head, "status": status, "diff": diff, "todo_diff": todo_diff[:30000],
                    "untracked": untracked, "key": key}
        return self.cached("worktree", 3, build)

    def commits(self):
        def build():
            out = self.git("log", "-n", "60", "--format=\x1e%h\x1f%ct\x1f%s", "--shortstat")
            res = []
            for block in out.split("\x1e"):
                block = block.strip()
                if not block:
                    continue
                head, _, stat = block.partition("\n")
                parts = head.split("\x1f")
                if len(parts) < 3:
                    continue
                res.append({"hash": parts[0], "time": int(parts[1]), "subject": parts[2], "stat": stat.strip()})
            return res
        return self.cached("commits", 8, build)

    def show(self, h):
        if not re.fullmatch(r"[0-9a-f]{4,40}", h):
            return "bad hash"
        return self.git("show", "--stat", "--patch", "--format=%h %an %ad%n%n%B", "--date=local", h)[:600000]

    def rejected(self):
        root = settings.REJECTED_ROOT
        if not root or not os.path.isdir(root):
            return []
        res = []
        try:
            for e in os.scandir(root):
                if e.is_dir():
                    res.append({"name": e.name, "time": e.stat().st_mtime, "path": e.path})
        except OSError:
            pass
        res.sort(key=lambda x: x["time"], reverse=True)
        return res[:30]


projects = {}


def proj(path=None):
    path = os.path.normpath(path or CFG.get("project") or os.path.join(settings.ROOT, "examples", "demo-project"))
    with lock:
        if path not in projects:
            projects[path] = Project(path)
        return projects[path]


_ATT_CACHE = {}


def attention():
    """Everything waiting for the user, across all projects: TODO items the model parked with "> Needs you:" or skipped
    with "> Blocked: skipped", and learning proposals waiting for an OK. Cached per file mtime, so it costs almost nothing."""
    out = []
    for path in list_projects():
        f = os.path.join(path, "TODO.md")
        try:
            mt = os.path.getmtime(f)
        except OSError:
            continue
        hit = _ATT_CACHE.get(f)
        if not hit or hit[0] != mt:
            items, last = [], None
            try:
                with open(f, encoding="utf-8", errors="replace") as fh:
                    text = fh.read(2_000_000)
            except OSError:
                text = ""
            for line in text.splitlines():
                m = re.match(r"\s*- \[( |x|X)\] (.*)", line)
                if m:
                    last = m.group(2).strip() if m.group(1) == " " else None
                    continue
                n = re.match(r"\s*>\s*(Needs you:|Blocked: skipped)(.*)", line)
                if n and last:
                    kind = "needs" if n.group(1).startswith("Needs") else "skipped"
                    items.append({"kind": kind, "project": path, "name": os.path.basename(path), "tab": "todo",
                                  "item": last[:160], "why": n.group(2).split("|")[0].strip(" :")[:200]})
                    last = None
            hit = _ATT_CACHE[f] = (mt, items)
        out += hit[1]
    try:
        with open(os.path.join(settings.DATA, "learn", "proposals.json"), encoding="utf-8") as fh:
            props = json.load(fh)
        for pr in props:
            if pr.get("status") == "pending":
                out.append({"kind": "proposal", "project": "", "name": "Learning", "tab": "lessons",
                            "item": str(pr.get("title", "A proposed change"))[:160],
                            "why": "%s proposes a change to how it works" % settings.assistant_name()})
    except (OSError, ValueError, TypeError):
        pass
    return out


def list_projects():
    root = settings.path(CFG.get("projects_root"))
    res = []
    if root and os.path.isdir(root):
        for e in os.scandir(root):
            if e.is_dir() and not e.name.startswith(("_", ".")) and (
                    os.path.exists(os.path.join(e.path, "TODO.md")) or os.path.isdir(os.path.join(e.path, ".git"))):
                res.append(e.path)
    cur = proj().path
    if cur not in [os.path.normpath(p) for p in res]:
        res.insert(0, cur)
    return res


# ------------------------------------------------------------------ model server
def llama_status():
    return backend.status()


# ------------------------------------------------------------------ media (art, sound, screenshots)
_media = {"t": 0, "key": None, "v": None}


def media_folders(p):
    def folders(key, default_label):
        out = []
        for f in CFG.get(key) or []:
            if isinstance(f, str):
                f = {"path": f}
            pth = settings.path((f.get("path") or "").replace("{project}", p.path))
            if pth:
                out.append((pth, f.get("label") or default_label))
        return out
    shots = [(os.path.join(SNAP_ROOT, slug(p.path)), "Game render")] + folders("screenshot_folders", "Screenshots")
    art = [(os.path.join(p.path, "assets"), "Project assets")] + folders("media_folders", "Media")
    return shots, art


def scan(folder, label, limit_files=20000):
    found = []
    if not os.path.isdir(folder):
        return found
    stack, n = [folder], 0
    while stack and n < limit_files:
        d = stack.pop()
        try:
            it = list(os.scandir(d))
        except OSError:
            continue
        for e in it:
            n += 1
            if e.is_dir(follow_symlinks=False):
                if e.name not in SKIP_DIRS and not e.name.startswith("."):
                    stack.append(e.path)
                continue
            ext = os.path.splitext(e.name)[1].lower()
            if ext in IMG or ext in AUD or ext in VID:
                try:
                    st = e.stat()
                except OSError:
                    continue
                found.append({"path": e.path, "name": e.name, "rel": os.path.relpath(e.path, folder), "mtime": st.st_mtime,
                              "size": st.st_size, "type": "image" if ext in IMG else ("audio" if ext in AUD else "video"),
                              "source": label})
    return found


def media(p):
    now = time.time()
    if _media["v"] is not None and _media["key"] == p.path and now - _media["t"] < 15:
        return _media["v"]
    shots_f, art_f = media_folders(p)
    shots, art = [], []
    for f, l in shots_f:
        shots += scan(f, l)
    for f, l in art_f:
        art += scan(f, l)
    shots.sort(key=lambda x: x["mtime"], reverse=True)
    art.sort(key=lambda x: x["mtime"], reverse=True)
    v = {"shots": shots[:60], "art": art[:90], "art_total": len(art)}
    _media.update(t=now, key=p.path, v=v)
    return v


def allowed_roots(p):
    shots_f, art_f = media_folders(p)
    roots = [p.path, SNAP_ROOT, progress.ROOT, settings.REJECTED_ROOT] + [f for f, _ in shots_f + art_f]
    return [os.path.normcase(os.path.realpath(r)) for r in roots if r]


# ------------------------------------------------------------------ game snapshots (copy + idle priority)
def copy_project(src, dst):
    if os.path.isdir(dst):
        shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(dst, exist_ok=True)
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith((".", "_scratch"))]
        rel = os.path.relpath(root, src)
        out = os.path.join(dst, rel) if rel != "." else dst
        os.makedirs(out, exist_ok=True)
        for fn in files:
            if fn.endswith((".log", ".pyc")) or ".bak" in fn:
                continue
            s = os.path.join(root, fn)
            try:
                if os.path.getsize(s) > 25 * 1024 * 1024:
                    continue
                data = read_bytes(s)
                with open(os.path.join(out, fn), "wb") as fh:
                    fh.write(data)
            except OSError:
                pass


def snap_entry(path):
    """Which file starts the project: config snapshot.entries[project] or snapshot.entry, else the usual names,
    else a <package>/main.py or __main__.py that uses pygame."""
    sc = CFG.get("snapshot", {})
    own = (sc.get("entries") or {}).get(os.path.basename(path)) or (sc.get("entries") or {}).get(path)
    for c in [own, sc.get("entry"), "main.py", "game.py", "run.py", "app.py", "src/main.py"]:
        if c and os.path.isfile(os.path.join(path, c)):
            return c
    try:
        for d in sorted(os.scandir(path), key=lambda e: e.name):
            if d.is_dir() and not d.name.startswith((".", "_")) and d.name not in SKIP_DIRS:
                for f in ("main.py", "__main__.py", "game.py"):
                    fp = os.path.join(d.path, f)
                    if os.path.isfile(fp):
                        with open(fp, encoding="utf-8", errors="replace") as fh:
                            if "pygame" in fh.read(20000):
                                return d.name + "/" + f
    except OSError:
        pass
    return None


def export_commit(src, head, dst):
    """Puts exactly the committed files of <head> in dst (what passed, without Qwen's next edits)."""
    import io
    import tarfile
    if os.path.isdir(dst):
        shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(dst, exist_ok=True)
    r = subprocess.run(["git", "-C", src, "archive", "--format=tar", head], capture_output=True, timeout=120,
                       creationflags=NO_WINDOW if os.name == "nt" else 0)
    if r.returncode != 0:
        raise RuntimeError("git archive failed: " + r.stderr.decode("utf-8", "replace")[-200:])
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tf:
        try:
            tf.extractall(dst, filter="data")
        except TypeError:  # Python without extraction filters: only plain files and folders, no absolute or .. paths
            safe = [m for m in tf.getmembers() if (m.isfile() or m.isdir()) and not m.name.startswith(("/", "\\")) and ".." not in m.name.split("/")]
            tf.extractall(dst, members=safe)


def commit_subject(path, head):
    try:
        r = subprocess.run(["git", "-C", path, "log", "-1", "--format=%s", head or "HEAD"], capture_output=True, timeout=20,
                           creationflags=NO_WINDOW if os.name == "nt" else 0)
        return r.stdout.decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        return ""


def run_snapshot(p, reason, item=None, head=None):
    sc = CFG.get("snapshot", {})
    with lock:
        if p.snap["running"]:
            return False
        p.snap["running"] = True
        p.snap["last_try"] = time.time()
    try:
        entry = snap_entry(p.path)
        if not entry:
            web = any(os.path.exists(os.path.join(p.path, x)) for x in ("index.html", os.path.join("build", "web", "index.html"), "package.json"))
            # A web game is pictured by the loop's browser test instead: Game view shows those.
            p.snap["error"] = None if web else "no main.py (or other start file) in the project, so there is nothing to render"
            p.snap["web"] = web
            return False
        work = os.path.join(WORK_ROOT, slug(p.path))
        if head:
            export_commit(p.path, head, work)
        else:
            copy_project(p.path, work)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out = os.path.join(SNAP_ROOT, slug(p.path), stamp)
        os.makedirs(out, exist_ok=True)
        plan = os.path.join(out, "plan.json")
        with open(plan, "w", encoding="utf-8") as fh:
            json.dump({"captures": sc.get("captures", [1, 3]), "keys": sc.get("keys", [])}, fh)
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy"}
        try:
            pr = subprocess.run([sys.executable, "-B", os.path.join(HERE, "snap_runner.py"), work, entry, out, plan],
                                capture_output=True, timeout=sc.get("timeout_s", 40), env=env, cwd=work,
                                creationflags=(NO_WINDOW | IDLE) if os.name == "nt" else 0)
            log = (pr.stdout + pr.stderr).decode("utf-8", "replace")
            code = pr.returncode
        except subprocess.TimeoutExpired as e:
            log, code = "timed out\n" + ((e.stdout or b"") + (e.stderr or b"")).decode("utf-8", "replace"), -1
        os.remove(plan)
        frames = sorted(f for f in os.listdir(out) if f.endswith(".png"))
        with open(os.path.join(out, "info.json"), "w", encoding="utf-8") as fh:
            json.dump({"reason": reason, "head": head or p.worktree().get("head"), "code": code, "log": log[-3000:],
                       "frames": frames, "item": item}, fh)
        if item is not None and frames:
            progress.record(slug(p.path), stamp, [os.path.join(out, f) for f in frames], item, head or p.worktree().get("head"))
        p.snap.update(last=stamp, error=None if frames else "the game did not draw a frame (see log)", log=log[-3000:])
        # keep the last 40 renders
        base = os.path.join(SNAP_ROOT, slug(p.path))
        runs = sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))
        for d in runs[:-40]:
            shutil.rmtree(os.path.join(base, d), ignore_errors=True)
        _media["t"] = 0
        return True
    except Exception as e:  # noqa: BLE001
        p.snap["error"] = str(e)
        return False
    finally:
        p.snap["running"] = False


def snapshots(p):
    base = os.path.join(SNAP_ROOT, slug(p.path))
    res = []
    if os.path.isdir(base):
        for d in sorted(os.listdir(base), reverse=True)[:12]:
            info = os.path.join(base, d, "info.json")
            try:
                with open(info, encoding="utf-8") as fh:
                    i = json.load(fh)
            except (OSError, ValueError):
                continue
            res.append({"id": d, "reason": i.get("reason"), "head": i.get("head"), "code": i.get("code"),
                        "frames": [os.path.join(base, d, f) for f in i.get("frames", [])], "log": i.get("log", "")[-1500:]})
    return res


def progress_watcher():
    """After every commit the loop makes for a passing item ("Done: ..."), render that exact commit for the Progress tab."""
    last = {}
    while True:
        time.sleep(15)
        try:
            if not CFG.get("snapshot", {}).get("enabled", False):
                continue
            loop = control.procs()["loop"]
            paths = {os.path.normpath(CFG["project"])} | ({os.path.normpath(loop["project"])} if loop else set())
            for path in paths:
                p = proj(path)
                if not os.path.isdir(os.path.join(path, ".git")):
                    continue
                r = subprocess.run(["git", "-C", path, "rev-parse", "--short", "HEAD"], capture_output=True, timeout=20,
                                   creationflags=NO_WINDOW if os.name == "nt" else 0)
                head = r.stdout.decode().strip()
                if not head:
                    continue
                if path not in last:
                    last[path] = head
                    progress.backfill(slug(path), SNAP_ROOT, lambda h, _p=path: re.sub(r"^Done:\s*", "", commit_subject(_p, h)))
                    continue
                if head == last[path] or p.snap["running"]:
                    continue
                subj = commit_subject(path, head)
                last[path] = head
                if subj.startswith("Done:") or subj.startswith("Already done:"):
                    run_snapshot(p, "passed item", item=re.sub(r"^(Already )?[Dd]one:\s*", "", subj), head=head)
        except Exception as _e:  # noqa: BLE001
            errlog("progress_watcher", _e)


def snapshot_watcher():
    while True:
        time.sleep(10)
        try:
            sc = CFG.get("snapshot", {})
            if not sc.get("enabled", True):
                continue
            p = proj()
            wt = p.worktree()
            key = wt.get("key")
            if not key:
                continue
            if p.snap["last_key"] is None:
                p.snap["last_key"] = key
                if not snapshots(p):
                    run_snapshot(p, "first render")
                continue
            if key != p.snap["last_key"] and time.time() - p.snap["last_try"] >= sc.get("min_interval_s", 180):
                p.snap["last_key"] = key
                run_snapshot(p, "code changed")
        except Exception as _e:  # noqa: BLE001
            errlog("snapshot_watcher", _e)


def log_watcher():
    while True:
        try:
            with lock:
                p = proj()
                p.update_log()
            nfin = sum(1 for r in p.rounds if r["result"] != "running")
            if getattr(p, "_nfin", None) != nfin:
                p._nfin = nfin
                extras.record_rounds(p)
            extras.check_events(p)
        except Exception as _e:  # noqa: BLE001
            errlog("log_watcher", _e)
        time.sleep(1.5)


# ------------------------------------------------------------------ state
_gcache = {}


def goal_status(p):
    """goal.status() for this project, cached until GOAL.md, TODO.md or the current item changes."""
    R = p.rounds[-1] if p.rounds else None
    cur = R["item"] if R and R["result"] == "running" and p.run_state == "running" else None
    try:
        key = (os.path.getmtime(os.path.join(p.path, "GOAL.md")), os.path.getmtime(os.path.join(p.path, "TODO.md")), cur)
    except OSError:
        return goal.read(p.path)
    c = _gcache.get(p.path)
    if c and c[0] == key:
        return c[1]
    st = goal.status(p.path, cur)
    _gcache[p.path] = (key, st)
    return st


def engines_view():
    t = port.tools(CFG)
    out = {}
    for e in port.ENGINES:
        out[e] = {"path": t[e]["path"], "set": bool(CFG.get(e + "_exe")), "need": t[e]["need"],
                  "version": port.version(e, t[e]["path"])}
    out["file"] = port.engines_file(CFG)
    return out


def goal_view(p):
    """Goal mode as the loop reports it, plus how many GOAL.md checks are ticked (before the first review result)."""
    g = dict(p.goal) if p.goal else None
    if g and g.get("passing") is None:
        try:
            n = sum(1 for c in goal.read(p.path)["checks"] if c.get("done"))
            g["passing"] = n or None   # 0 ticked before the first review just means "not reviewed yet"
        except Exception:  # noqa: BLE001
            pass
    return g


def goal_brief(p):
    """A short goal checklist for Live and Talk (only when the project has a goal)."""
    try:
        g = goal_status(p)
    except Exception:  # noqa: BLE001
        return None
    if not g.get("exists") or not g.get("checks"):
        return None
    return {"on": g["settings"].get("goal_mode") == "on", "goal": g["goal"][:300], "working": g.get("working"),
            "passing": g.get("passing"), "checks": [{"text": c["text"], "state": c.get("state"), "done": c["done"],
                                                     "items": len(c.get("items") or []), "items_done": sum(1 for x in c.get("items") or [] if x["done"])}
                                                    for c in g["checks"]]}


def state(p):
    with lock:
        p.update_log()
        rounds = p.rounds[-40:]
        feed = p.feed[-250:]
    cur = rounds[-1] if rounds else None
    log_age = None
    try:
        log_age = time.time() - os.path.getmtime(p.log)
    except OSError:
        pass
    plan = read_text(os.path.join(p.path, ".plan.md"), 20000)
    lessons_dir = settings.LESSONS_DIR
    retry = read_text(os.path.join(lessons_dir, "retry-note.txt"), 4000) if lessons_dir else None
    lessons = read_text(os.path.join(lessons_dir, "lessons.md"), 20000) if lessons_dir else None
    last_lesson = None
    if lessons:
        nums = re.findall(r"(?m)^\s*(\d+)\.\s+(.+)$", lessons)
        if nums:
            last_lesson = max(nums, key=lambda x: int(x[0]))
            last_lesson = "%s. %s" % last_lesson
    return {"project": p.path, "name": p.name, "projects": list_projects(), "todo": p.todo(), "rounds": rounds,
            "current": cur, "run_state": p.run_state, "goal": goal_view(p), "goalst": goal_brief(p), "log_age": log_age, "feed": feed, "plan": plan,
            "retry_note": retry, "last_lesson": last_lesson, "lesson_count": len(re.findall(r"(?m)^\s*\d+\.\s", lessons or "")),
            "llama": llama_status(), "model": control.cached("model", 10, control.model_view), "version": settings.version(), "assistant": settings.assistant_name(), "snap": {k: v for k, v in p.snap.items() if k != "log"}, "now": time.time(),
            "server_started": STARTED, "attention": attention(),
            "limits": {"try_s": CFG["loop"].get("round_timeout_s", 1800), "plan_s": CFG["loop"].get("plan_timeout_s", 420),
                       "max_attempts": CFG["loop"].get("max_attempts", 2)}}



# ------------------------------------------------------------------ voice, chat and steering (phase 2)
VOICE_PY = os.path.join(settings.DATA, "voice-venv", "Scripts" if os.name == "nt" else "bin", "python.exe" if os.name == "nt" else "python")
VOICE_URL = "http://127.0.0.1:8766"
STEER_DIR = settings.STEER_DIR
_voice = {"proc": None, "lock": threading.Lock()}


def voice_available():
    return os.path.exists(VOICE_PY)


def voice_call(path, data, ctype, timeout=120):
    """Starts the offline voice server on first use, then forwards the request to it."""
    def ping():
        try:
            with urllib.request.urlopen(VOICE_URL + "/health", timeout=1) as r:
                return r.status == 200
        except Exception:  # noqa: BLE001
            return False
    with _voice["lock"]:
        if not ping():
            if not voice_available():
                raise RuntimeError("offline voice is not installed")
            _voice["proc"] = subprocess.Popen([VOICE_PY, os.path.join(HERE, "voice_server.py")], cwd=HERE,
                                              creationflags=NO_WINDOW | BELOW_NORMAL,
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            end = time.time() + 30
            while time.time() < end and not ping():
                time.sleep(0.5)
    req = urllib.request.Request(VOICE_URL + path, data=data, headers={"Content-Type": ctype}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(), r.headers.get("Content-Type", "")


def state_summary(p):
    st = state(p)
    t, r = st["todo"], st["current"]
    lines = ["Project: %s. TODO list: %d done, %d left." % (p.name, t["done"], t["open"])]
    if t["current"]:
        lines.append("Current item: " + t["current"][:600])
    if r:
        lines.append("Round %d, try %d, phase: %s, started %s." % (r["round"], r["attempt"], r["phase"], r["start"]))
        if r.get("checks"):
            lines.append("Last check output: " + " | ".join(r["checks"][-4:]))
    if st["plan"]:
        lines.append("Plan for this item:\n" + st["plan"][:2500])
    done = [x for x in st["rounds"] if x["result"] != "running"][-6:]
    if done:
        lines.append("Recent results: " + "; ".join("%s %s (%s min)" % (x["result"], x["item"][:60], x["mins"]) for x in done))
    acts = [f for f in st["feed"] if f["kind"] in ("edit", "cmd", "read", "say", "check-pass", "check-fail", "fail", "loop", "mcp")][-40:]
    lines.append("Your most recent actions and notes (oldest first):\n" + "\n".join(
        "- %s: %s%s" % (f.get("tool") or f["kind"], f["text"][:200], (" -> " + f["result"][:120]) if f.get("result") else "") for f in acts))
    if st["last_lesson"]:
        lines.append("Newest lesson: " + st["last_lesson"][:300])
    return "\n".join(lines)


CODE_EXT = (".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".gd", ".cs", ".lua", ".c", ".cpp", ".h", ".rs", ".go", ".java", ".kt", ".html")
DUP_STOP = set("""a an the and or but for with without into onto from that this these those when then than so such it its is are be
was were will would should could can may might must have has had do does did not no yes all any each every some more most less very
just only also too add adds added make makes made use using used give gives show shows shown see seen let lets get gets set sets put
new old one two three four five game games player players screen screens main sure ensure verify confirm check test tests testing
works work working like e.g eg i.e ie etc way ways thing things item items there their them they you your his her him he she
simple simply brief briefly small little good better nice cool clear clearly always still once start starting started end ends
after before while during until upon over under about above below between instead which what where who how why
each gives give giving short quick quickly long brief element feature option able enable enabled disable disabled always player's""".split())
DUP_SYN = {"3-2-1-go": "countdown", "3-2-1": "countdown", "321": "countdown"}


def _dup_words(text):
    t = text.lower()
    words = set()
    for k, v in DUP_SYN.items():
        if k in t:
            words.add(v)
    for w in re.findall(r"[a-z][a-z0-9_]{2,}", t):
        if w not in DUP_STOP:
            words.add(w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w)
    return words


def dupcheck(p, parts):
    """Cheap local check (no model call): does a new item look like something the project already has?
    Compares it with finished TODO items and searches the project's code for its key words."""
    _raw, lines, _nl = control.read_todo(p.path)
    done = [it["text"] for it in control.parse_items(lines) if it["done"]]
    code = []
    for root, dirs, files in os.walk(p.path):
        dirs[:] = [d for d in dirs if d not in ("build", "dist", "__pycache__", ".git", "assets", "node_modules", "_scratch", "_inbox", ".venv", "venv")]
        for f in files:
            if f.endswith(CODE_EXT) and not re.search(r"(_test|\.test|\.spec)\.\w+$", f) and not f.startswith("test_"):
                fp = os.path.join(root, f)
                try:
                    with open(fp, encoding="utf-8", errors="replace") as fh:
                        for n, l in enumerate(fh, 1):
                            code.append((os.path.relpath(fp, p.path), n, l.lower()))
                except OSError:
                    pass
        if len(code) > 60000:
            break
    out = []
    for part in parts or []:
        kw = _dup_words(part)
        if not kw:
            continue
        reasons = []
        best = None
        for d in done:
            dw = _dup_words(d)
            shared = kw & dw
            score = len(shared) / max(1, len(kw))
            shared = {w for w in shared if len(w) >= 4}
            if len(shared) >= 2 and score >= 0.5 and (best is None or score > best[0]):
                best = (score, d, shared)
        if best:
            reasons.append("Looks like a finished item: \u201c%s\u201d" % (best[1][:110] + ("\u2026" if len(best[1]) > 110 else "")))
        # code: two of its rarer key words on the same or nearby lines (a comment, a string or a function about it)
        rare = {}
        for w in kw:
            if len(w) < 3:
                continue
            pat = re.compile(r"\b" + re.escape(w))
            found = [i for i, (_f, _n, l) in enumerate(code) if pat.search(l)]
            if 0 < len(found) <= 25:
                rare[w] = set(found)
        spot = None
        ws = sorted(rare)
        for i1, w1 in enumerate(ws):
            for w2 in ws[i1 + 1:]:
                for i in rare[w1]:
                    if any(j in rare[w2] for j in range(i - 2, i + 3)):
                        if spot is None or len(w1) + len(w2) > len(spot[0]) + len(spot[1]):
                            spot = (w1, w2, i)
                        break
        if spot:
            f, n, _l = code[spot[2]]
            reasons.append("Already in the code: \u2018%s\u2019 and \u2018%s\u2019 together at %s:%d" % (spot[0], spot[1], f, n))
        if reasons:
            out.append({"part": part, "reasons": reasons})
    return out


_speaker = {"id": None, "t": 0.0}


def speaker_lease(body):
    """Only one open dashboard (tab or device) talks: the last one used. Holders renew every 4 s; a lease is
    free after 12 s without renewal (a visible tab may take it) or 60 s (any tab may)."""
    tid, now = str(body.get("id") or "")[:40], time.time()
    if body.get("release"):
        if _speaker["id"] == tid:
            _speaker.update(id=None, t=0.0)
        return {"speaker": _speaker["id"]}
    age = now - _speaker["t"]
    if tid and (body.get("force") or _speaker["id"] in (None, tid) or (age > 12 and body.get("visible")) or age > 60):
        _speaker.update(id=tid, t=now)
    return {"speaker": _speaker["id"]}


def chat_messages(p, message, history):
    u, a = settings.user_name(), settings.assistant_name()
    sysmsg = ("You are %s, a local AI coder running on this PC. An automatic TODO loop gives you one item at a time from "
              "TODO.md, you plan it, edit the code, run the project's check, and the loop commits passing items. %s is talking "
              "to you from the dashboard and your reply may be read aloud, so answer in 1 to 4 short, friendly spoken sentences: "
              "plain words, no markdown, no lists, no code. Speak as yourself about your own work. If %s wants to change what you "
              "are doing, suggest Redirect in the Talk tab. Live state of your work right now:\n\n" % (a, u[:1].upper() + u[1:], u)
              + state_summary(p))
    msgs = [{"role": "system", "content": sysmsg}]
    for h in (history or [])[-6:]:
        if h.get("role") in ("user", "assistant") and h.get("content"):
            msgs.append({"role": h["role"], "content": str(h["content"])[:1500]})
    msgs.append({"role": "user", "content": message[:2000]})
    return msgs


def chat(p, message, history):
    msgs = chat_messages(p, message, history)
    req = backend.chat_request(msgs, 300, 0.7)
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=900) as r:
        d = json.loads(r.read().decode("utf-8"))
    text = backend.strip_think((d.get("choices") or [{}])[0].get("message", {}).get("content") or "")
    backend.note_chat_speed((d.get("usage") or {}).get("completion_tokens"), time.time() - t0)
    return {"reply": text, "secs": round(time.time() - t0, 1), "usage": d.get("usage")}


BREAKDOWN_PROMPT = (
    "You turn one request from {user} into TODO items for a local coding agent that works on the project '{name}'. "
    "The agent does one item per 30-minute try and must pass the project's checks, so each item must be ONE small, "
    "testable change that touches only a few files. Rules: 1 to 6 items, in the order they should be done; each item starts "
    "with a verb; name the screen, file or feature it is about when you can; end each item with how to tell it works "
    "(what should be visible or which test passes); keep exactly what {user} asked for, add nothing new; if the request is "
    "already small, return it as one item; if the request is already a numbered list, keep one item per number, "
    "each with its own check. Reply with the items only, one item per line with its check on that same line, "
    "no numbering, no headings, no other text.")


def breakdown(p, text):
    msgs = [{"role": "system", "content": BREAKDOWN_PROMPT.format(name=p.name, user=settings.user_name())},
            {"role": "user", "content": text[:4000]}]
    req = backend.chat_request(msgs, 700, 0.2)
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=240) as r:
        d = json.loads(r.read().decode("utf-8"))
    out = backend.strip_think((d.get("choices") or [{}])[0].get("message", {}).get("content") or "")
    parts = [x for x in control.clean_parts(out.splitlines()) if len(x) > 3][:8]
    return {"parts": parts, "secs": round(time.time() - t0, 1)}


def steer_view():
    def rd(n):
        return read_text(os.path.join(STEER_DIR, n), 8000) or ""
    used_dir = os.path.join(STEER_DIR, "used")
    used = []
    if os.path.isdir(used_dir):
        for f in sorted(os.listdir(used_dir), reverse=True)[:6]:
            used.append({"name": f, "text": (read_text(os.path.join(used_dir, f), 2000) or "").strip()})
    return {"once": rd("once.md"), "always": rd("always.md"), "used": used, "loop_reads_steer": True}


def steer_write(kind, text):
    if kind not in ("once", "always"):
        return False
    os.makedirs(STEER_DIR, exist_ok=True)
    path = os.path.join(STEER_DIR, kind + ".md")
    text = (text or "").strip()
    if not text:
        if os.path.exists(path):
            os.remove(path)
        return True
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text + "\n")
    return True

# ------------------------------------------------------------------ http
class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if "json" in ctype or "html" in ctype else "max-age=3600")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    # ---- who may talk to Qwen Live: only its own pages. Other websites open in the same browser
    # could otherwise send commands to 127.0.0.1 (cross-site requests) or reach it through a look-alike host name
    # (DNS rebinding). Scripts on this PC (no Origin header) and the phone page (PIN) keep working.
    def _hosts_ok(self):
        if remote.is_remote(self):
            return remote.hosts()
        port = self.server.server_address[1]          # the port this copy really listens on
        ok = {"127.0.0.1", "localhost", "[::1]"}
        if extras.LAN.get("ip"):
            ok.add(extras.LAN["ip"])
        try:
            hn = socket.gethostname().lower()
            ok |= {hn, hn + ".local", hn + ".lan", hn + ".home"}
        except OSError:
            pass
        names = {h for h in ok} | {"%s:%d" % (h, port) for h in ok}
        return names

    def _request_ok(self, write):
        host = (self.headers.get("Host") or "").strip().lower()
        hosts = self._hosts_ok()
        if host and host not in hosts:
            return False, "unknown host name"
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin and origin != "null":
            o = urllib.parse.urlparse(origin)
            if o.scheme not in ("http", "https") or o.netloc not in hosts:
                return False, "request from another website"
        elif origin == "null" and write:
            return False, "request from a sandboxed page"
        site = (self.headers.get("Sec-Fetch-Site") or "").lower()
        if site == "cross-site" and (write or self.path.startswith(("/api/", "/file"))):
            return False, "request from another website"
        return True, ""

    def do_GET(self):
        ok, why = self._request_ok(False)
        if not ok:
            errlog("blocked GET", "%s (%s, Host %s, Origin %s)" % (why, self.path[:80], self.headers.get("Host"), self.headers.get("Origin")))
            return self.send(403, {"error": "Blocked: " + why})
        try:
            return self._do_get()
        except Exception as e:  # noqa: BLE001
            errlog("GET " + self.path[:80], e)
            try:
                return self.send(500, {"error": str(e)})
            except Exception:  # noqa: BLE001
                return None

    def do_POST(self):
        ok, why = self._request_ok(True)
        if not ok:
            errlog("blocked POST", "%s (%s, Host %s, Origin %s)" % (why, self.path[:80], self.headers.get("Host"), self.headers.get("Origin")))
            return self.send(403, {"ok": False, "error": "Blocked: " + why})
        try:
            return self._do_post()
        except Exception as e:  # noqa: BLE001
            errlog("POST " + self.path[:80], e)
            try:
                return self.send(500, {"ok": False, "error": str(e)})
            except Exception:  # noqa: BLE001
                return None

    def _do_get(self):
        u = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        if not extras.authorized(self):
            if u.path in ("/", "/index.html", "/login"):
                return self.send(200, remote.LOGIN_PAGE if remote.is_remote(self) else extras.LOGIN_PAGE, "text/html; charset=utf-8")
            return self.send(401, {"error": "PIN needed"})
        p = proj()
        try:
            if u.path == "/api/metrics":
                return self.send(200, {"points": extras.METRICS[-int(q.get("n", 720)):]})
            if u.path == "/api/history":
                return self.send(200, extras.history_view(p))
            if u.path == "/api/lan":
                return self.send(200, {**extras.lan_view(), "local": extras.is_local(self), "notify": CFG.get("notify", True)})
            if u.path == "/api/remote":
                return self.send(200, {**remote.view(), "local": extras.is_local(self), "remote": remote.is_remote(self)})
            if u.path == "/api/mentor":
                return self.send(200, mentor_mod().view())
            if u.path in ("/", "/index.html"):
                return self.send(200, read_bytes(os.path.join(HERE, "index.html")), "text/html; charset=utf-8")
            if u.path == "/api/state":
                st = state(p)
                q = urllib.parse.parse_qs(u.query, keep_blank_values=True)
                if "h" not in q:
                    return self.send(200, st)
                # Delta updates: the page sends the short hash of every part it already has, and only the parts that
                # changed come back (the feed and round list are most of the ~100 KB).
                have = dict(x.split(":", 1) for x in q["h"][0].split(",") if ":" in x)
                hs = {k: hashlib.md5(json.dumps(v, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:10] for k, v in st.items()}
                out = {k: v for k, v in st.items() if have.get(k) != hs[k]}
                # The feed is a sliding window whose last entries grow while the model writes: send only what follows
                # an entry the page already has (named by its anchor hash), not all of it.
                fa = (q.get("fa") or [""])[0]
                if "feed" in out and isinstance(st.get("feed"), list):
                    eh = [hashlib.md5(json.dumps(e, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:10] for e in st["feed"]]
                    out["_fh"] = eh
                    if fa and fa in eh:
                        i = len(eh) - 1 - eh[::-1].index(fa)
                        out.pop("feed")
                        out["_feed_after"] = fa
                        out["_feed_tail"] = st["feed"][i + 1:]
                        out["_feed_len"] = len(st["feed"])
                out["_h"] = hs
                out["_delta"] = True
                out["_gone"] = [k for k in have if k not in st]
                return self.send(200, out)
            if u.path == "/api/system":
                sysinfo = control.system()
                sysinfo["disks"] = disks()
                sysinfo["errors"] = errlog_mod.view()
                return self.send(200, sysinfo)
            if u.path == "/api/todo":
                return self.send(200, control.todo_view(p.path))
            if u.path == "/api/errors":
                return self.send(200, errlog_mod.view())
            if u.path == "/api/learn":
                try:
                    return self.send(200, slow_cached("learn", 15, lambda: dict(learn_mod().view(), ok=True, scope_guard=CFG["loop"].get("scope_guard") is not False)))
                except Exception as e:  # noqa: BLE001
                    return self.send(200, {"ok": False, "msg": "learn.py: %s" % e})
            if u.path == "/api/about":
                return self.send(200, {**updates.view(), "server": llama_status(), "launchers": control.launchers_view()})
            if u.path == "/api/setup":
                return self.send(200, setup_wizard.view())
            if u.path == "/api/lessons":
                d = settings.LESSONS_DIR
                return self.send(200, {"lessons": read_text(os.path.join(d, "lessons.md"), 100000) or "",
                                       "retry": read_text(os.path.join(d, "retry-note.txt"), 8000) or "",
                                       "last_task": (read_text(os.path.join(d, "last-task.txt"), 400000) or "")[-12000:]})
            if u.path == "/api/steer":
                return self.send(200, steer_view())
            if u.path == "/api/github":
                st = github.status()
                st["project"] = github.project_info(p.path)
                return self.send(200, st)
            if u.path == "/api/github/repos":
                try:
                    return self.send(200, {"ok": True, "repos": github.repos()})
                except Exception as e:  # noqa: BLE001
                    return self.send(200, {"ok": False, "msg": str(e)})
            if u.path == "/api/packs":
                return self.send(200, packs.view(p.path, [c["text"] for c in goal.read(p.path)["checks"]]))
            if u.path == "/api/port":
                eng = q.get("engine") or ""
                if eng not in port.ENGINES:
                    return self.send(200, {"tools": port.tools(CFG)})
                return self.send(200, port.plan(p.path, eng, play.find_entry(p.path)[0], CFG))
            if u.path == "/api/goal":
                return self.send(200, dict(goal_status(p), live=goal_view(p), run_started=p.run_started,
                                           loop_here=p.run_state == "running"))
            if u.path == "/api/modelwork":
                return self.send(200, modelwork.summary(os.path.join(settings.DATA, "history", "tries.jsonl"), p.path))
            if u.path == "/api/progress":
                sl = slug(p.path)
                d = os.path.join(progress.ROOT, sl)
                items = progress.entries(sl)
                for e in items:
                    e["path"] = os.path.join(d, e["file"])
                tl = {k: os.path.join(d, "timelapse." + k) for k in ("mp4", "gif") if os.path.exists(os.path.join(d, "timelapse." + k))}
                return self.send(200, {"items": items, "job": progress.job(sl), "timelapse": tl,
                                       "rendering": p.snap["running"], "entry": snap_entry(p.path), "ffmpeg": bool(progress.ffmpeg()),
                                       "auto": bool(CFG.get("snapshot", {}).get("enabled", False))})
            if u.path == "/api/inbox":
                return self.send(200, inbox.listing(p.path))
            if u.path == "/api/comfy":
                if not (comfy.path() or (CFG.get("comfyui") or {}).get("url") or os.environ.get("COMFYUI_URL")):
                    return self.send(200, {"up": False, "configured": False})
                comfy_status.configure(comfy.url())
                return self.send(200, dict(comfy_status.status(), configured=True))
            if u.path == "/api/comfy/preview":
                pv = comfy_status.preview()
                return self.send(200, pv[1], pv[0]) if pv else self.send(404, {"error": "no preview"})
            if u.path == "/api/comfy/view":
                try:
                    got = comfy_status.view(urllib.parse.parse_qs(u.query))
                except Exception as e:  # noqa: BLE001
                    return self.send(502, {"error": str(e)[:200]})
                return self.send(200, got[1], got[0]) if got else self.send(400, {"error": "bad file"})
            if u.path == "/api/voice":
                pd = os.path.join(settings.DATA, "voice-models", "piper")
                try:
                    pv = sorted(f[:-5] for f in os.listdir(pd) if f.endswith(".onnx") and os.path.exists(os.path.join(pd, f + ".json")))
                except OSError:
                    pv = []
                return self.send(200, {"offline": voice_available(), "piper_voices": pv, "default": "en_US-ryan-medium"})
            if u.path == "/api/projects":
                return self.send(200, {"projects": [project_info(x) for x in list_projects()], "deleted": projectbin.view(bin_cfg()),
                                       "loop": loop_path(), "root": bin_cfg()["projects_root"]})
            if u.path == "/api/worktree":
                return self.send(200, p.worktree())
            if u.path == "/api/commits":
                return self.send(200, {"commits": p.commits(), "rejected": p.rejected()})
            if u.path == "/api/show":
                return self.send(200, p.show(q.get("h", "")), "text/plain; charset=utf-8")
            if u.path == "/api/media":
                return self.send(200, {**media(p), "renders": snapshots(p)})
            if u.path == "/api/rejected":
                root = os.path.realpath(settings.REJECTED_ROOT)
                d = os.path.realpath(os.path.join(root, q.get("name", "")))
                if not d.startswith(root + os.sep):
                    return self.send(403, {"error": "no"})
                patch = read_text(os.path.join(d, "failed-try.patch"), 400000) or ""
                files = []
                for r, _, fs in os.walk(d):
                    files += [os.path.relpath(os.path.join(r, f), d) for f in fs]
                return self.send(200, {"patch": patch, "files": files})
            if u.path in ("/modellab.js", "/paid.js", "/modelwork.js"):
                return self.send(200, read_bytes(os.path.join(HERE, u.path[1:])), "text/javascript; charset=utf-8")
            if u.path == "/api/models" or u.path.startswith("/api/models/"):
                got = (slow_cached("models?" + u.query, 8, lambda: modellab.handle_get(u.path, dict(urllib.parse.parse_qsl(u.query))))
                       if u.path == "/api/models" else modellab.handle_get(u.path, dict(urllib.parse.parse_qsl(u.query))))
                return self.send(200, got) if got is not None else self.send(404, {"error": "not found"})
            if u.path == "/api/version":
                return self.send(200, {"v": int(os.path.getmtime(os.path.join(HERE, "index.html"))),
                                       "user": (CFG.get("user_name") or "").strip(), "ai": settings.assistant_name(),
                                       "face": CFG.get("face", "")})
            if u.path == "/api/play":
                return self.send(200, play.options(p.path, CFG))
            if u.path == "/api/engines":
                return self.send(200, engines_view())
            if u.path.startswith("/play/"):
                parts = urllib.parse.unquote(u.path[6:]).split("/", 1)
                path = play.resolve(p.path, parts[0], parts[1] if len(parts) > 1 else "")
                if not path:
                    return self.send(404, {"error": "not found"})
                body = read_bytes(path, 200 * 1024 * 1024)
                self.send_response(200)
                self.send_header("Content-Type", play.mime(path))
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass
                return
            if u.path == "/file":
                path = os.path.realpath(q.get("p", ""))
                nc = os.path.normcase(path)
                if not any(nc == r or nc.startswith(r + os.sep) for r in allowed_roots(p)) or not os.path.isfile(path):
                    return self.send(404, {"error": "not found"})
                ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
                if path.lower().endswith(".ogg"):
                    ctype = "audio/ogg"
                return self.send(200, read_bytes(path), ctype)
            return self.send(404, {"error": "not found"})
        except Exception as e:  # noqa: BLE001
            errlog("GET " + u.path, e)
            return self.send(500, {"error": str(e)})

    def _do_post(self):
        u = urllib.parse.urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        if remote.is_remote(self) and n > (200000000 if extras.authorized(self) else 4096):
            self.close_connection = True
            return self.send(413, {"ok": False, "msg": "Too large."})
        raw = self.rfile.read(n) if n else b""
        if remote.is_remote(self) and u.path == "/api/login":
            try:
                pw = json.loads(raw or b"{}").get("password", "")
            except (ValueError, AttributeError):
                pw = ""
            tok, msg = remote.login(self, str(pw))
            return self.send(200, {"ok": bool(tok), "msg": "" if tok else msg}, extra={"Set-Cookie": remote.cookie(tok)} if tok else None)
        if remote.is_remote(self) and u.path == "/api/logout":
            remote.logout(self)
            return self.send(200, {"ok": True}, extra={"Set-Cookie": remote.cookie(None)})
        if u.path == "/api/login":
            try:
                pin = json.loads(raw or b"{}").get("pin", "")
            except ValueError:
                pin = ""
            tok, msg = extras.login(self, str(pin))
            if not tok:
                return self.send(200, {"ok": False, "msg": msg})
            return self.send(200, {"ok": True}, extra={"Set-Cookie": "qd_session=%s; Path=/; Max-Age=2592000; HttpOnly; SameSite=Strict" % tok})
        if not extras.authorized(self):
            return self.send(401, {"error": "PIN needed"})
        if u.path in ("/api/lan", "/api/lan/firewall") and not extras.is_local(self):
            return self.send(403, {"ok": False, "msg": "Phone access can only be changed on the PC itself."})
        if u.path == "/api/remote":
            if not extras.is_local(self):
                return self.send(403, {"ok": False, "msg": "Access from anywhere can only be changed on the PC itself."})
            b, ok, msg = json.loads(raw or b"{}"), True, ""
            if b.get("sign_out_all"):
                remote.sign_out_all()
            if "host" in b:
                ok, msg = remote.set_host(b["host"])
            if ok and "password" in b:
                if not 10 <= len(str(b["password"])) <= 200:
                    return self.send(200, {"ok": False, "msg": "Use a password of at least 10 characters."})
                remote.set_password(str(b["password"]))
            if ok and "enabled" in b:
                c = remote.cfg()
                if b["enabled"]:
                    ok, msg = remote.start()
                else:
                    remote.stop()
                c["enabled"] = bool(b["enabled"]) and ok
                extras.save_cfg()
            return self.send(200, {**remote.view(), "ok": ok, "msg": msg})
        if u.path == "/api/lan":
            b = json.loads(raw or b"{}")
            c = extras.lan_cfg()
            if b.get("pin"):
                if not re.fullmatch(r"\d{6,12}", b["pin"]):
                    return self.send(200, {"ok": False, "msg": "Use a PIN of 6 to 12 digits."})
                extras.set_pin(b["pin"])
            if "enabled" in b:
                if b["enabled"] and not c.get("pin_hash"):
                    return self.send(200, {"ok": False, "msg": "Set a PIN first."})
                c["enabled"] = bool(b["enabled"])
                extras.save_cfg()
                if c["enabled"]:
                    ok, msg = extras.start_lan()
                    if not ok:
                        return self.send(200, {"ok": False, "msg": msg})
                else:
                    extras.stop_lan()
            return self.send(200, {"ok": True, **extras.lan_view()})
        if u.path == "/api/lan/firewall":
            extras.add_firewall_rule()
            return self.send(200, {"ok": True})
        if u.path == "/api/notify":
            CFG["notify"] = bool(json.loads(raw or b"{}").get("on", True))
            extras.save_cfg()
            if CFG["notify"]:
                extras.toast("Qwen dashboard", "Notifications are on.")
            return self.send(200, {"ok": True})
        if u.path == "/api/update":
            if not extras.is_local(self):
                return self.send(403, {"ok": False, "msg": "Update from the PC itself."})
            ok, msg = updates.run_update()
            return self.send(200, {"ok": ok, "msg": msg})
        if u.path == "/api/update/check":
            updates.check()
            return self.send(200, updates.view())
        if u.path.startswith("/api/setup/"):
            if not extras.is_local(self):
                return self.send(403, {"ok": False, "msg": "Setup only runs from the PC itself."})
            b = json.loads(raw or b"{}") if raw else {}
            act = u.path[len("/api/setup/"):]
            try:
                if act == "scan":
                    setup_wizard.scan(b.get("install_dir") or None)
                    return self.send(200, {"ok": True, **setup_wizard.view()})
                if act == "plan":
                    if not setup_wizard.STATE["scan"] or b.get("install_dir"):
                        setup_wizard.scan(b.get("install_dir") or None)
                    setup_wizard.plan(b.get("install_dir") or None, b.get("quant") or None, b.get("build") or None,
                                      b.get("vision"), b.get("fast", True))
                    return self.send(200, {"ok": True, **setup_wizard.view()})
                if act == "download":
                    ok, msg = setup_wizard.download()
                elif act == "cancel":
                    ok, msg = setup_wizard.cancel_download()
                elif act == "tool":
                    ok, msg = setup_wizard.install_tool(b.get("name"))
                elif act == "stopserver":
                    if control.procs()["loop"]:
                        ok, msg = False, "The TODO loop is running. Use Stop after this task first."
                    else:
                        control.stop_llama()
                        control._cache.clear()
                        ok, msg = True, "Stopped the model server."
                elif act == "tune":
                    if control.procs()["loop"]:
                        ok, msg = False, "The TODO loop is running. Tuning needs the graphics card to itself: stop the loop first."
                    else:
                        ok, msg = setup_wizard.autotune(b.get("profiles"), backend.is_up() and bool(control.server_pid()))
                elif act == "canceltune":
                    setup_wizard.STATE["tune"]["cancel"] = True
                    ok, msg = True, "Stopping after the current test."
                elif act == "save":
                    ok, msg = setup_wizard.save_launchers()
                    control._cache.clear()
                elif act == "extra":
                    ok, msg = setup_wizard.install_extra(b.get("name"))
                elif act == "usecomfy":
                    setup_wizard.use_comfy(b.get("path") or "")
                    control._cache.clear()
                    ok, msg = True, "The dashboard now uses the ComfyUI in %s." % b.get("path")
                elif act == "useserver":
                    CFG["server"]["url"] = (b.get("url") or "").rstrip("/")
                    settings.RAW.setdefault("server", {})["url"] = CFG["server"]["url"]
                    settings.save()
                    ok, msg = True, "The dashboard now uses %s." % CFG["server"]["url"]
                else:
                    return self.send(404, {"error": "not found"})
            except Exception as e:  # noqa: BLE001
                ok, msg = False, "Setup error: %s" % e
            return self.send(200, {"ok": ok, "msg": msg, **setup_wizard.view()})
        if u.path == "/api/chatstream":
            b = json.loads(raw or b"{}")
            if b.get("attach_batch"):
                pr = proj()
                content, _ = inbox.message_parts(pr.path, b["attach_batch"], b.get("message", ""))

                def with_files(p_, message, history):
                    msgs = chat_messages(p_, message, history)
                    msgs[0]["content"] += ("\n\n%s attached files for you to look at (pictures you can see, text you can read). "
                                           "Look at them carefully and answer what they ask about them. For this answer you may use up to "
                                           "8 sentences, still plain spoken words. You cannot change the project from this chat: if they want "
                                           "them used, suggest pressing 'Make TODO tasks' or 'Copy into the project' under your answer."
                                           % settings.user_name().capitalize())
                    msgs[-1]["content"] = content
                    return msgs
                return extras.chat_stream(self, pr, b.get("message", ""), b.get("history"), with_files, max_tokens=700)
            return extras.chat_stream(self, proj(), b.get("message", ""), b.get("history"), chat_messages)
        if u.path == "/api/inbox/upload":
            q = dict(urllib.parse.parse_qsl(u.query))
            try:
                rel, msg = inbox.save(proj().path, q.get("batch", ""), q.get("path", ""), raw)
            except OSError as e:
                rel, msg = None, str(e)
            return self.send(200, {"ok": bool(rel), "rel": rel, "msg": msg})
        if u.path == "/api/stt":
            try:
                out, _ = voice_call("/stt?name=" + urllib.parse.quote(settings.assistant_name()), raw, self.headers.get("Content-Type") or "application/octet-stream")
                return self.send(200, out, "application/json")
            except Exception as e:  # noqa: BLE001
                return self.send(503, {"error": str(e)})
        body = json.loads(raw or b"{}") if raw else {}
        if u.path == "/api/models":
            return self.send(200, modellab.handle_post(u.path, body))
        if u.path == "/api/speaker":
            return self.send(200, speaker_lease(body))
        if u.path == "/api/names":
            return self.send(200, settings.save_names(body))
        if u.path == "/api/tts":
            try:
                out, ct = voice_call("/tts", json.dumps({"text": body.get("text", ""), "voice": body.get("voice"),
                                                         "speed": body.get("speed", 1.0)}).encode("utf-8"), "application/json")
                return self.send(200, out, ct or "audio/wav")
            except Exception as e:  # noqa: BLE001
                return self.send(503, {"error": str(e)})
        if u.path == "/api/chat":
            try:
                return self.send(200, chat(proj(), body.get("message", ""), body.get("history")))
            except Exception as e:  # noqa: BLE001
                return self.send(200, {"reply": "", "error": str(e)})
        if u.path == "/api/steer":
            ok = steer_write(body.get("kind"), body.get("text"))
            control.note("Redirect note (%s) %s." % (body.get("kind"), "saved" if (body.get("text") or "").strip() else "cleared"))
            return self.send(200, {"ok": ok})
        if u.path == "/api/stoptry":
            if not control.procs()["loop"]:
                return self.send(200, {"ok": False, "msg": "No TODO loop is running."})
            loop_project = (control.procs()["loop"] or {}).get("project")
            # The dashboard restarts the loop itself: a loop started from inside stop-try.ps1 belonged to that short-lived
            # script and could be closed with it.
            args = control.ps_script("stop-try.ps1")
            r = subprocess.run(args, capture_output=True, timeout=120, creationflags=NO_WINDOW)
            control._cache.clear()
            proj().cache.clear()
            out = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
            restarted = None
            if r.returncode == 0 and body.get("restart", True) and loop_project:
                for _ in range(20):                       # wait until the old loop is really gone
                    control._cache.clear()
                    if not control.procs()["loop"]:
                        break
                    time.sleep(0.5)
                ok2, msg2 = control.start_loop(loop_project)
                restarted = ok2
                out += "\n" + ("Restarted the loop for %s. It retries the same item from the last good code." % loop_project
                               if ok2 else "Could not restart the loop: " + msg2)
            control.note("Redirect: stopped the try" + (" and restarted the loop." if restarted else
                                                        " (restart failed)." if restarted is False else "."))
            return self.send(200, {"ok": r.returncode == 0 and restarted is not False, "msg": out, "restarted": restarted})
        if u.path == "/api/render":
            p = proj()
            if p.snap["running"]:
                return self.send(200, {"ok": False, "msg": "a render is already running"})
            threading.Thread(target=run_snapshot, args=(p, "asked from the dashboard"), daemon=True).start()
            return self.send(200, {"ok": True})
        p = proj()
        if u.path == "/api/loop":
            a = body.get("action")
            if a == "stop_after":
                loop = control.procs()["loop"]
                control.request_stop(body.get("on", True), proj(loop["project"]) if loop else p)
                return self.send(200, {"ok": True})
            if a == "start":
                ok, msg = control.start_loop(p.path)
                return self.send(200, {"ok": ok, "msg": msg})
            if a == "split_after":
                loop = control.procs()["loop"]
                ok, msg = control.split_after_try(proj(loop["project"]) if loop else p, body.get("text", ""), body.get("parts"))
                return self.send(200, {"ok": ok, "msg": msg})
            if a == "restart":
                ok, msg = control.restart_loop(p.path, body.get("clear_blocked", False), mode=body.get("mode"),
                                                 start_from=body.get("start_from"), split=body.get("split"))
                return self.send(200, {"ok": ok, "msg": msg})
        if u.path == "/api/dupcheck":
            try:
                return self.send(200, {"ok": True, "dupes": dupcheck(p, body.get("parts") or [body.get("text", "")])})
            except Exception as e:  # noqa: BLE001
                return self.send(200, {"ok": False, "dupes": [], "msg": str(e)})
        if u.path in ("/api/learn", "/api/models") or u.path.startswith("/api/models/"):
            _slow_cache.clear()            # a change: the next view is fresh
        if u.path == "/api/learn":
            try:
                lm = learn_mod()
                act = body.get("action")
                if act == "scope_guard":
                    on = body.get("on") is True
                    CFG["loop"]["scope_guard"] = on
                    settings.RAW.setdefault("loop", {})["scope_guard"] = on
                    settings.save()
                    return self.send(200, {"ok": True, "msg": "Scope guard %s, from the next try." % ("on" if on else "off")})
                if act in ("approve", "reject"):
                    ok, msg = lm.decide(str(body.get("id", "")), act == "approve")
                    return self.send(200, {"ok": ok, "msg": msg})
                if act in ("consolidate", "selfreview"):
                    lm.request(act)
                    return self.send(200, {"ok": True, "msg": "Asked for it. The loop runs it between items (or at its next start)."})
                return self.send(200, {"ok": False, "msg": "Unknown action."})
            except Exception as e:  # noqa: BLE001
                return self.send(200, {"ok": False, "msg": "learn.py: %s" % e})
        if u.path == "/api/inbox/copy":
            loop = control.procs()["loop"]
            if loop and os.path.normcase(loop["project"]) == os.path.normcase(p.path):
                return self.send(200, {"ok": False, "msg": "Qwen is working on this project right now, and new files could get mixed into its try. "
                                                          "Stop the loop first, or press Make TODO tasks so Qwen copies them itself."})
            ok, msg = inbox.copy_into(p.path, body.get("batch", ""), body.get("dest", ""))
            if ok:
                control.note("Inbox: " + msg)
            return self.send(200, {"ok": ok, "msg": msg})
        if u.path == "/api/comfy":
            if not extras.is_local(self):
                return self.send(403, {"ok": False, "msg": "ComfyUI is only started and stopped from the PC itself."})
            act = body.get("action")
            if act == "start":
                ok, msg = comfy.start()
            elif act == "stop":
                ok, msg = comfy.stop()
            elif act == "solo":    # free the graphics card for ComfyUI: stop Qwen (only while no loop runs), start ComfyUI
                if control.procs()["loop"]:
                    ok, msg = False, "The TODO loop is running. Use Stop after this task first."
                else:
                    control.stop_llama()
                    ok, msg = comfy.start()
                    msg = "Qwen is stopped. " + msg
            else:
                ok, msg = False, "unknown action"
            control._cache.pop("comfy", None)
            return self.send(200, {"ok": ok, "msg": msg})
        if u.path == "/api/github":
            if not extras.is_local(self):
                return self.send(403, {"ok": False, "msg": "GitHub settings can only be changed on the PC itself."})
            a = body.get("action")
            try:
                if a == "login":
                    github.login()
                    return self.send(200, {"ok": True, "msg": "A window opened: sign in to GitHub in your browser, then come back."})
                if a == "logout":
                    ok, msg = github.logout(body.get("user", ""))
                elif a == "save":
                    cur = github.save_settings(p.path, body.get("settings") or {})
                    return self.send(200, {"ok": True, "msg": "Saved.", "settings": cur})
                elif a == "link":
                    ok, msg = github.link(p.path, body.get("repo", ""))
                elif a == "create":
                    ok, msg = github.create_repo(p.path, body.get("name", ""), body.get("private", True))
                elif a == "clone":
                    root = settings.path(CFG.get("projects_root"))
                    if not root:
                        return self.send(200, {"ok": False, "msg": "Set projects_root in config.json first (the folder where new projects go)."})
                    ok, msg, dest = github.clone(body.get("repo", ""), root)
                    return self.send(200, {"ok": ok, "msg": msg, "path": dest})
                elif a == "push":
                    ok, msg = github.push(p.path, "asked from the dashboard", make_pr=bool(body.get("pr")))
                else:
                    ok, msg = False, "unknown action"
            except Exception as e:  # noqa: BLE001
                ok, msg = False, str(e)
            if ok:
                control.note("GitHub: " + msg)
            return self.send(200, {"ok": ok, "msg": msg})
        if u.path == "/api/lessons/cleanup":
            os.makedirs(settings.LESSONS_DIR, exist_ok=True)
            with open(os.path.join(settings.LESSONS_DIR, "cleanup-now.flag"), "w", encoding="utf-8") as fh:
                fh.write(time.strftime("%Y-%m-%d %H:%M:%S"))
            return self.send(200, {"ok": True, "msg": "The lessons will be cleaned up before the TODO loop's next item (a backup is kept in lessons\\backups)."})
        if u.path == "/api/packs":
            if body.get("action") == "suggest":
                try:
                    return self.send(200, dict(packs.suggest(p.path, settings.user_name()), ok=True))
                except Exception as e:  # noqa: BLE001
                    return self.send(200, {"ok": False, "msg": "Qwen could not answer: %s" % e})
            n, existed = packs.add_to_goal(p.path, body.get("checks") or [], control.BACKUPS)
            if n:
                control.note("Goal: added %d Refine & Polish check%s" % (n, "" if n == 1 else "s"))
            return self.send(200, {"ok": True, "added": n, "msg": ("Added %d check%s to the goal." % (n, "" if n == 1 else "s") +
                                   ("" if existed else " A new goal was made for them, with goal mode on.")) if n else "Those checks are already in the goal."})
        if u.path == "/api/port":
            ok, msg = port.create(p.path, body.get("engine"), play.find_entry(p.path)[0], CFG)
            if ok:
                control.note("Made the %s port plan in %s (the original was not changed)" % (body.get("engine"), msg))
            return self.send(200, {"ok": ok, "msg": msg if not ok else "Made the new project “%s”. Its TODO list and goal are ready. "
                                   "Qwen starts on it when you pick it in the project list and press Start Qwen." % os.path.basename(msg), "folder": msg if ok else None})
        if u.path == "/api/goal_suggest":
            try:
                return self.send(200, dict(goal.suggest(p.path, settings.user_name()), ok=True))
            except Exception as e:  # noqa: BLE001
                return self.send(200, {"ok": False, "msg": "Qwen could not answer: %s" % e})
        if u.path == "/api/goal":
            try:
                if "mode" in body:   # the big on/off switch: saves at once, keeps the goal and checks
                    if not goal.set_mode(p.path, body["mode"] in (True, "on"), control.BACKUPS):
                        return self.send(200, {"ok": False, "msg": "Write a goal and at least one check first."})
                    on = body["mode"] in (True, "on")
                    return self.send(200, {"ok": True, "msg": "Goal mode is on. When the TODO list runs out, Qwen keeps going until every check passes." if on
                                           else "Goal mode is off. Qwen stops when the TODO list is done (a goal review that already started finishes first)."})
                goal.write(p.path, body.get("goal", ""), body.get("checks") or [], body.get("settings") or {}, control.BACKUPS)
                return self.send(200, {"ok": True, "msg": "Goal saved."})
            except Exception as e:  # noqa: BLE001
                return self.send(200, {"ok": False, "msg": "Could not save the goal: %s" % e})
        if u.path == "/api/progress":
            a = body.get("action")
            if a == "timelapse":
                ok, msg = progress.timelapse(slug(p.path), float(body.get("secs", 0.8)))
            elif a == "remove":
                ok = progress.remove(slug(p.path), str(body.get("id", "")))
                msg = "Removed from the timeline." if ok else "Not found."
            elif a == "snap":
                if p.snap["running"]:
                    ok, msg = False, "A picture is already being taken."
                else:
                    head = p.worktree().get("head")
                    item = "Picture taken by hand: " + re.sub(r"^(Already )?[Dd]one:\s*", "", commit_subject(p.path, head))
                    threading.Thread(target=run_snapshot, args=(p, "asked from the Progress tab"), kwargs={"item": item, "head": head},
                                     daemon=True).start()
                    ok, msg = True, "Taking a picture of the last saved version… (about 15 seconds)"
            else:
                ok, msg = False, "unknown action"
            return self.send(200, {"ok": ok, "msg": msg})
        if u.path == "/api/errors":
            errlog_mod.mark_seen()
            return self.send(200, {"ok": True})
        if u.path in ("/api/paid", "/api/mentor"):
            if not extras.is_local(self) and body.get("action") != "seen":
                return self.send(403, {"ok": False, "msg": "Keys, limits and the mentor can only be changed on the PC itself."})
            er, a = control.engine_relay, body.get("action")
            if u.path == "/api/mentor":
                if a == "review":
                    r = mentor_mod().review()
                    ok, msg = "why" not in r, r.get("why") or "%d proposal(s) decided." % r["done"]
                else:
                    ok, msg = mentor_mod().save(body)
            elif a == "caps":
                ok, msg = er.set_caps(body.get("engine"), body.get("day"), body.get("project"))
            elif a == "key" and body.get("engine") in er.API_IDS:
                ok, msg = er.keystore.put(er.KEY_NAME[body["engine"]], str(body.get("key") or ""))
            elif a == "forget" and body.get("engine") in er.API_IDS:
                ok = er.keystore.delete(er.KEY_NAME[body["engine"]])
                msg = "The key is removed from this PC." if ok else "There was no saved key."
            elif a == "seen":
                er.clear_alert()
                ok, msg = True, ""
            else:
                ok, msg = False, "unknown action"
            control._cache.pop("engines", None)
            return self.send(200, {"ok": ok, "msg": msg})
        if u.path == "/api/mode":
            if str(body.get("mode")).startswith("paid:") and not extras.is_local(self):
                return self.send(403, {"ok": False, "msg": "A paid engine can only be switched on at the PC itself."})
            ok, msg = control.request_mode(body.get("mode"), body.get("resume", False), p.path)
            return self.send(200, {"ok": ok, "msg": msg})
        if u.path == "/api/breakdown":
            try:
                return self.send(200, dict(breakdown(p, body.get("text", "")), ok=True))
            except Exception as e:  # noqa: BLE001
                return self.send(200, {"ok": False, "msg": "Qwen could not answer: %s" % e})
        if u.path == "/api/todo":
            if body.get("op") == "undo":
                ok, msg = control.undo_todo(p.path)
            else:
                body.pop("_running", None)
                # Tell the editor which item the loop is trying right now (from the parsed run log), so only that one is locked.
                with lock:
                    p.update_log(); cur = p.rounds[-1] if p.rounds else None
                if cur and cur.get("result") == "running" and p.run_state == "running":
                    body["_running"] = re.sub(r"\.\.\.$", "", str(cur.get("item") or "")).strip()[:90]
                ok, msg = control.edit_todo(p.path, body.get("op"), body)
            return self.send(200, {"ok": ok, "msg": msg})
        if u.path == "/api/stopall":
            if control.ctl["busy"]:
                return self.send(200, {"ok": False, "msg": "Busy: " + control.ctl["busy"]})
            control.ctl["busy"] = "stopping everything"
            try:
                control.ctl["pending_mode"] = None
                control.ctl["stop_requested"] = False
                r = subprocess.run(control.ps_script("stop-everything.ps1"), capture_output=True, timeout=180,
                                   creationflags=NO_WINDOW)
                out = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
                control.engine_relay.set_remote(None)
                control.note("Stop everything: done.")
            finally:
                control.ctl["busy"] = None
                control._cache.clear()
                p.cache.clear()
            return self.send(200, {"ok": True, "msg": out})
        if u.path == "/api/engines":
            eng = body.get("engine")
            if eng not in port.ENGINES:
                return self.send(200, {"ok": False, "msg": "Unknown engine."})
            key = eng + "_exe"
            if body.get("action") == "browse":
                if not extras.is_local(self):
                    return self.send(200, {"ok": False, "msg": "Browsing only works on the PC itself. Paste the path instead."})
                path = port.browse(eng)
                if not path:
                    return self.send(200, {"ok": False, "msg": "No file was picked."})
            elif body.get("action") == "clear":
                path = None
            else:
                path = (body.get("path") or "").strip().strip('"')
                if not (path.lower().endswith(".exe") and os.path.isfile(path)):
                    return self.send(200, {"ok": False, "msg": "That isn't an .exe file on this PC."})
            if path:
                CFG[key] = path
            else:
                CFG.pop(key, None)
                settings.RAW.pop(key, None)
            settings.save((key,))
            port.write_engines(CFG)
            v = engines_view()
            return self.send(200, dict(v, ok=True, msg="%s: %s" % ("Godot" if eng == "godot" else "Unity",
                                                                   (v[eng]["version"] or "saved") if v[eng]["path"] else "back to auto-detect")))
        if u.path == "/api/play" and body.get("id"):
            if body["id"] == "pygbag":
                ok, msg = play.build_web(p.path, control.note, bool(body.get("wip")))
                return self.send(200, {"ok": ok, "msg": msg})
            opt = next((o for o in play.options(p.path, CFG)["options"] if o["id"] == body["id"]), None)
            if not opt:
                return self.send(200, {"ok": False, "msg": "That way to play is no longer there. Reload the Play tab."})
            ok, msg = play.launch(p.path, opt, CFG)
            return self.send(200, {"ok": ok, "msg": msg})
        if u.path == "/api/play":
            if not os.path.exists(os.path.join(p.path, CFG.get("snapshot", {}).get("entry", "main.py"))):
                return self.send(200, {"ok": False, "msg": "This project has no main.py to play yet."})
            subprocess.Popen(["cmd", "/c", os.path.join(settings.SCRIPTS, "play-game.bat"), p.path], creationflags=0x10)
            return self.send(200, {"ok": True})
        if u.path == "/api/open":
            target = {"project": p.path, "dashboard": settings.ROOT, "snapshots": SNAP_ROOT,
                      "lessons": settings.LESSONS_DIR, "rejected": settings.REJECTED_ROOT,
                      "inbox": inbox.root(p.path), "dataset": os.path.join(settings.DATA, "dataset"),
                      "learn": os.path.join(settings.DATA, "learn")}.get(body.get("what"))
            if body.get("what") == "inbox":
                os.makedirs(target, exist_ok=True)
            if target and os.path.isdir(target):
                os.startfile(target)
            return self.send(200, {"ok": bool(target)})
        if u.path == "/api/newproject":
            name = re.sub(r'[<>:"/\\|?*]+', "", (body.get("name") or "")).strip()
            root = settings.path(CFG.get("projects_root"))
            if not root:
                return self.send(200, {"ok": False, "msg": "Set projects_root in config.json first (the folder where new projects go)."})
            if not name:
                return self.send(200, {"ok": False, "msg": "Give the project a name."})
            path = os.path.join(root, name)
            if os.path.exists(path):
                return self.send(200, {"ok": False, "msg": "A folder with that name already exists."})
            os.makedirs(path)
            first = (body.get("first") or "").strip()
            with open(os.path.join(path, "TODO.md"), "w", encoding="utf-8") as fh:
                fh.write("# %s - build plan\n\n**Notes for the coding agent**\n- Do ONE unchecked item per task, then stop.\n\n## Items\n\n" % name +
                         ("- [ ] %s\n" % first if first else ""))
            with open(os.path.join(path, ".gitignore"), "w", encoding="utf-8") as fh:
                fh.write("build/\n__pycache__/\n*.pyc\ntodo-run*.log\n*.bak*\n.plan.md\nsave.json\n.vscode/\n")
            with lock:
                CFG["project"] = path
            settings.save()
            _media["t"] = 0
            return self.send(200, {"ok": True, "path": path})
        if u.path == "/api/deleteproject":
            return self.send(200, delete_project(body))
        if u.path == "/api/project":
            path = os.path.normpath(body.get("path", ""))
            if path not in [os.path.normpath(x) for x in list_projects()]:
                return self.send(400, {"ok": False})
            with lock:
                CFG["project"] = path
            settings.save()
            _media["t"] = 0
            return self.send(200, {"ok": True})
        return self.send(404, {"error": "not found"})


def bin_cfg():
    return {"projects_root": settings.path(CFG.get("projects_root")) or ""}


def loop_path():
    """The project the loop works on, spelled the way the project list has it."""
    lp = os.path.normcase(os.path.normpath((control.procs()["loop"] or {}).get("project") or "?"))
    return next((x for x in list_projects() if os.path.normcase(os.path.normpath(x)) == lp), None)


def delete_project(body):
    """Projects tab: move a project to the deleted ones, bring one back, or remove a deleted one for good."""
    a = body.get("action")
    if a == "restore":
        ok, msg, _path = projectbin.restore(bin_cfg(), body.get("id"))
        return {"ok": ok, "msg": msg}
    if a == "purge":
        ok, msg = projectbin.purge(bin_cfg(), body.get("id"), body.get("name"))
        return {"ok": ok, "msg": msg}
    if a != "delete":
        return {"ok": False, "msg": "Unknown action"}
    path = os.path.normpath(body.get("path") or "")
    known = list_projects()
    others = [x for x in known if os.path.normcase(os.path.normpath(x)) != os.path.normcase(path) and os.path.isdir(x)]
    if not others:
        return {"ok": False, "msg": "This is your only project. Make another one first, then delete this one."}
    control._cache.pop("procs", None)      # look now, not at the answer of a few seconds ago
    loop = (control.procs()["loop"] or {}).get("project")
    if control.ctl["busy"]:
        return {"ok": False, "msg": "The model is being started or switched right now. Try again in a minute."}
    ctl = control.ctl
    waiting = [(ctl.get("pending_split") or {}).get("project"), ctl.get("resume_project") if ctl.get("resume_after") else None]
    ok, msg, bid = projectbin.delete(bin_cfg(), path, known, loop, waiting)
    if ok:
        with lock:
            projects.pop(path, None)
            if os.path.normcase(os.path.normpath(CFG["project"] or ".")) == os.path.normcase(path):
                CFG["project"] = os.path.normpath(loop or others[0])
        settings.save()
        _media["t"] = 0
        control.note(msg)
    return {"ok": ok, "msg": msg, "id": bid}


def disks():
    res = []
    try:
        import psutil
        parts = [x.mountpoint for x in psutil.disk_partitions(all=False) if "cdrom" not in (x.opts or "")]
    except Exception:  # noqa: BLE001
        parts = [os.path.abspath(os.sep)]
    for d in parts[:4]:
        try:
            u = shutil.disk_usage(d)
            res.append({"drive": d.rstrip(":\\/") or "/", "free": u.free, "total": u.total})
        except OSError:
            pass
    return res


def project_info(path):
    p = proj(path)
    t = p.todo()
    try:
        last = os.path.getmtime(p.log)
    except OSError:
        last = None
    return {"path": path, "name": os.path.basename(path), "done": t["done"], "open": t["open"], "last_run": last,
            "git": os.path.isdir(os.path.join(path, ".git")), "current": t["current"]}


def append_log(p, msg):
    try:
        with open(p.log, "a", encoding="utf-8") as fh:
            fh.write("[%s] %s\r\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project")
    ap.add_argument("--port", type=int)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    errlog_mod.install_hooks()
    if a.project:
        CFG["project"] = os.path.normpath(a.project)
    else:
        # Start on the project the TODO loop is working on right now (else the one picked last time, from config.json).
        try:
            loop = control.procs()["loop"]
        except Exception:  # noqa: BLE001
            loop = None
        if loop and loop.get("project") and os.path.isdir(loop["project"]):
            CFG["project"] = os.path.normpath(loop["project"])
    if not CFG.get("project"):
        CFG["project"] = proj().path
    port = a.port or CFG.get("port", 8765)
    try:  # already running? then just open it
        with urllib.request.urlopen("http://127.0.0.1:%d/api/version" % port, timeout=2):
            print("The dashboard is already running. Opening it in your browser...", flush=True)
            webbrowser.open("http://127.0.0.1:%d" % port)
            return
    except Exception:  # noqa: BLE001
        pass
    set_low_priority()
    os.makedirs(SNAP_ROOT, exist_ok=True)
    threading.Thread(target=log_watcher, daemon=True).start()
    threading.Thread(target=snapshot_watcher, daemon=True).start()
    try:
        port.write_engines(CFG)   # so Qwen's tests find the same Godot / Unity editors
    except Exception:  # noqa: BLE001
        pass
    threading.Thread(target=progress_watcher, daemon=True).start()
    modellab.init(CFG, {"loop_running": lambda: bool(control.procs()["loop"]), "stop_main": control.stop_llama,
                        "start_default": control.start_default_server, "main_port": settings.server_port,
                        "has_default": lambda: bool(control.launchers())}, os.path.join(settings.DATA, "modellab"))
    control.GET_PROJECT = proj
    threading.Thread(target=control.watcher, args=(proj, append_log), daemon=True).start()
    extras.init(CFG=CFG, proj=proj, llama_status=llama_status, control=control, slug=slug, H=H)
    updates.start()
    threading.Thread(target=extras.metrics_sampler, daemon=True).start()

    def github_watcher():
        """Pushes new passing commits for projects that are set to push (off by default)."""
        while True:
            time.sleep(20)
            try:
                loop = control.procs()["loop"]
                for path in {os.path.normpath(CFG["project"])} | ({os.path.normpath(loop["project"])} if loop else set()):
                    github.auto_push_check(path, control.note)
            except Exception as _e:  # noqa: BLE001
                errlog("github_watcher", _e)
    threading.Thread(target=github_watcher, daemon=True).start()
    threading.Thread(target=mentor_watcher, daemon=True).start()
    ThreadingHTTPServer.allow_reuse_address = False   # a second copy fails to bind instead of sharing the port
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    lc = CFG.get("lan", {})
    if lc.get("enabled") and lc.get("pin_hash"):
        ok, msg = extras.start_lan()
        print("Phone access: %s" % msg, flush=True)
    if CFG.get("remote", {}).get("enabled"):
        ok, msg = remote.start()
        print("Access from anywhere: %s" % ("on, " + msg if ok else msg), flush=True)
    srv.daemon_threads = True
    print("Qwen Live %s: http://127.0.0.1:%d   (project: %s)" % (settings.version(), port, CFG["project"]), flush=True)
    print("Model server: %s   Close this window to stop the dashboard (the TODO loop keeps running)." % settings.server_url(), flush=True)
    if not a.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open("http://127.0.0.1:%d" % port)).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
