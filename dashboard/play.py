"""Play whatever Qwen is building, from the dashboard.

Finds the ways a project can be played or run, and serves browser builds so they play inside the dashboard:
  - a pygbag browser build (build/web/index.html), plus a fresh one the dashboard can build from a copy
  - a static web page or app (index.html in the project, dist/, public/, www/, web/, docs/, site/, out/)
  - an npm app with a dev/start script (started in its own window)
  - a Python program (main.py, game.py, app.py, run.py), played in a normal window
  - a Windows .exe the project made, or a Godot project (when Godot is installed)
The game's own folder is only read. Fresh browser builds are made in a copy, in dashboard/play-builds.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
import settings
BUILDS = settings.PLAY_BUILDS
NO_WINDOW = 0x08000000
NEW_CONSOLE = 0x00000010
IDLE = 0x00000040
WEB_DIRS = ["", "dist", "public", "www", "web", "docs", "site", "out"]
ENTRIES = ["main.py", "game.py", "app.py", "run.py", "__main__.py"]
SKIP = {"build", "__pycache__", ".git", "node_modules", "_scratch", ".venv", "venv", "dist"}
MIME = {".wasm": "application/wasm", ".apk": "application/octet-stream", ".gz": "application/gzip", ".js": "text/javascript",
        ".mjs": "text/javascript", ".html": "text/html; charset=utf-8", ".css": "text/css", ".json": "application/json",
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".svg": "image/svg+xml",
        ".ogg": "audio/ogg", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ico": "image/x-icon", ".data": "application/octet-stream",
        ".pck": "application/octet-stream", ".ttf": "font/ttf", ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8"}

builds = {}  # slug -> {"state": "building"/"done"/"failed", "started", "ended", "log"}


def slug(p):
    return re.sub(r"[^\w.-]+", "_", os.path.basename(os.path.normpath(p))) or "project"


def fresh_root(project):
    return os.path.join(BUILDS, slug(project), os.path.basename(os.path.normpath(project)), "build", "web")


def last_commit(project):
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-C", project, "log", "-1", "--format=%ct"], capture_output=True,
                           timeout=10, creationflags=NO_WINDOW, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
        return int(r.stdout.strip() or 0)
    except Exception:  # noqa: BLE001
        return 0


def uses_pygame(project, entry):
    try:
        with open(os.path.join(project, entry), "r", encoding="utf-8", errors="replace") as fh:
            if re.search(r"^\s*(import|from)\s+pygame", fh.read(), re.M):
                return True
    except OSError:
        pass
    try:
        for fn in os.listdir(project):
            if fn.endswith(".py"):
                with open(os.path.join(project, fn), "r", encoding="utf-8", errors="replace") as fh:
                    if re.search(r"^\s*(import|from)\s+pygame", fh.read(200000), re.M):
                        return True
    except OSError:
        pass
    return False


def find_entry(project):
    """(file, module): a start file in the project folder, else a package's main.py / __main__.py / game.py that uses
    pygame (run as 'python -m package.main' so its 'from package import ...' lines work)."""
    for e in ENTRIES:
        if os.path.isfile(os.path.join(project, e)):
            return e, None
    try:
        for d in sorted(os.scandir(project), key=lambda e: e.name):
            if not d.is_dir() or d.name.startswith((".", "_")) or d.name in ("build", "dist", "node_modules", "venv", ".venv"):
                continue
            for f in ("main.py", "__main__.py", "game.py"):
                fp = os.path.join(d.path, f)
                if os.path.isfile(fp):
                    with open(fp, encoding="utf-8", errors="replace") as fh:
                        if re.search(r"^\s*(import|from)\s+pygame", fh.read(200000), re.M):
                            pkg = os.path.isfile(os.path.join(d.path, "__init__.py"))
                            mod = (d.name if f == "__main__.py" else d.name + "." + f[:-3]) if pkg else None
                            return d.name + "/" + f, mod
    except OSError:
        pass
    return None, None


def is_async(project, entry):
    """pygbag needs the game loop to hand control back to the browser (async def main ... await asyncio.sleep(0))."""
    try:
        with open(os.path.join(project, entry), encoding="utf-8", errors="replace") as fh:
            t = fh.read(400000)
        return bool(re.search(r"async\s+def\s+main\b", t) and "await asyncio.sleep" in t)
    except OSError:
        return False


def pygbag_args(project):
    """Reads the pygbag options (size, title, template) from a run_pygbag .cmd/.bat in the project, if there is one."""
    for fn in ("run_pygbag.cmd", "run_pygbag.bat", "build_web.cmd", "build_web.bat"):
        try:
            with open(os.path.join(project, fn), "r", encoding="utf-8", errors="replace") as fh:
                txt = fh.read()
        except OSError:
            continue
        m = re.search(r"pygbag\s+(.*)$", txt, re.M)
        if not m:
            continue
        toks = [a or b for a, b in re.findall(r'"([^"]*)"|(\S+)', m.group(1))]
        if toks and os.path.normcase(os.path.normpath(toks[-1])) == os.path.normcase(os.path.normpath(project)):
            toks = toks[:-1]
        return [t for t in toks if t not in ("--build",)]
    return []


def godot_exe(cfg):
    import port
    return port.godot_exe(cfg)


def unity_exe(cfg):
    import port
    return port.unity_exe(cfg)


def options(project, cfg):
    """Every way this project can be played, best first."""
    out = []
    lc = last_commit(project)
    entry, module = find_entry(project)
    pg = bool(entry) and uses_pygame(project, entry)
    web_ok = pg and (module is None and entry in ENTRIES or is_async(project, entry))
    b = builds.get(slug(project), {})
    fr = fresh_root(project)
    if os.path.isfile(os.path.join(fr, "index.html")):
        t = os.path.getmtime(os.path.join(fr, "index.html"))
        wip = b.get("wip") if b else None
        out.append({"id": "fresh", "kind": "web", "label": "Browser version (latest build)", "built": t, "stale": lc > t + 5,
                    "note": "Built by the dashboard from a copy of the project" +
                            (", including Qwen's unsaved work in progress." if wip else ".")})
    bw = os.path.join(project, "build", "web")
    if os.path.isfile(os.path.join(bw, "index.html")):
        t = os.path.getmtime(os.path.join(bw, "index.html"))
        out.append({"id": "build", "kind": "web", "label": "Browser version (Qwen's own build)", "built": t, "stale": lc > t + 5,
                    "note": "The build in the project's build/web folder."})
    for d in WEB_DIRS:
        idx = os.path.join(project, d, "index.html")
        if os.path.isfile(idx) and not (d == "" and os.path.isfile(os.path.join(project, "package.json")) and
                                        os.path.isdir(os.path.join(project, "src"))):
            out.append({"id": "web-" + (d or "root"), "kind": "web", "label": "Web page" + (" (%s/)" % d if d else ""),
                        "built": os.path.getmtime(idx), "stale": False, "note": "index.html in " + (d + "/" if d else "the project folder")})
    pj = os.path.join(project, "package.json")
    if os.path.isfile(pj):
        try:
            with open(pj, "r", encoding="utf-8") as fh:
                pkg = json.load(fh)
            scripts = pkg.get("scripts", {})
            deps = dict(pkg.get("dependencies", {}), **pkg.get("devDependencies", {}))
            for sc in ("dev", "start", "serve", "preview"):
                if sc in scripts:
                    port = 5173 if "vite" in deps else 3000 if ("next" in deps or "react-scripts" in deps) else 8080 if "webpack-dev-server" in deps else None
                    out.append({"id": "npm-" + sc, "kind": "npm", "label": "Run the app (npm run %s)" % sc, "script": sc,
                                "url": "http://localhost:%d/" % port if port else None,
                                "note": "Starts in its own window" + (", then opens on port %d" % port if port else "") + "."})
                    break
        except Exception:  # noqa: BLE001
            pass
    if entry:
        out.append({"id": "desktop", "kind": "desktop", "label": "Play on the desktop (python %s)" % ("-m " + module if module else entry),
                    "entry": entry, "module": module, "note": "Opens in its own window, like a normal game."})
        if pg and not web_ok:
            out.append({"id": "pygbag-need", "kind": "needasync", "label": "Browser version: not possible yet",
                        "todo": "Make the game playable in the browser with pygbag: add a main.py in the project folder that "
                                "starts the game, and turn the game loop into 'async def main()' with 'await asyncio.sleep(0)' "
                                "once per frame (keep the desktop version working). Check: python main.py still opens the game, "
                                "and all tests pass.",
                        "note": "To play inside the dashboard, the game loop has to hand control back to the browser every frame "
                                "(async, the way pygbag needs it). This game doesn't do that yet. Play it on the desktop, or ask Qwen "
                                "to make it browser-ready."})
        if pg and web_ok:
            out.append({"id": "pygbag", "kind": "buildweb", "label": "Make a fresh browser version",
                        "building": b.get("state") == "building",
                        "note": "Packs the game for the browser in a few seconds, from a copy, without touching the project. "
                                "“Last saved version” is what Qwen has committed; “Work in progress” also has his half-done edits (may be broken)."})
    if os.path.isfile(os.path.join(project, "project.godot")):
        gx = godot_exe(cfg)
        out.append({"id": "godot", "kind": "godot", "label": "Play the Godot project", "ok": bool(gx),
                    "note": "Runs the game with Godot." if gx else "Godot was not found. Set it under Game engines below."})
    if os.path.isfile(os.path.join(project, "ProjectSettings", "ProjectVersion.txt")) and os.path.isdir(os.path.join(project, "Assets")):
        ux = unity_exe(cfg)
        out.append({"id": "unity", "kind": "unity", "label": "Open the Unity project", "ok": bool(ux),
                    "note": "Opens it in the Unity editor; press Play there." if ux else "Unity was not found. Set it under Game engines below."})
    for d in ("dist", "build", "bin", ""):
        try:
            exes = [f for f in os.listdir(os.path.join(project, d)) if f.lower().endswith(".exe")]
        except OSError:
            exes = []
        for f in exes[:3]:
            out.append({"id": "exe-" + (d or "root") + "-" + f, "kind": "exe", "label": "Run %s" % f, "path": os.path.join(project, d, f),
                        "note": "A Windows program in " + (d + "/" if d else "the project folder") + "."})
    return {"options": out, "last_commit": lc, "build": b, "pygame": pg}


def web_root(project, oid):
    if oid == "fresh":
        return fresh_root(project)
    if oid == "build":
        return os.path.join(project, "build", "web")
    if oid.startswith("web-"):
        d = oid[4:]
        return os.path.join(project, "" if d == "root" else d)
    return None


def resolve(project, oid, rel):
    root = web_root(project, oid)
    if not root:
        return None
    root = os.path.realpath(root)
    rel = (rel or "").lstrip("/") or "index.html"
    path = os.path.realpath(os.path.join(root, rel))
    if os.path.isdir(path):
        path = os.path.join(path, "index.html")
    nc, nr = os.path.normcase(path), os.path.normcase(root)
    if not (nc == nr or nc.startswith(nr + os.sep)) or not os.path.isfile(path):
        return None
    return path


def mime(path):
    p = path.lower()
    if p.endswith(".tar.gz"):
        return "application/gzip"
    return MIME.get(os.path.splitext(p)[1], "application/octet-stream")


def _copy(src, dst):
    if os.path.isdir(dst):
        shutil.rmtree(dst, ignore_errors=True)
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in SKIP and not d.startswith(".")]
        rel = os.path.relpath(root, src)
        out = os.path.join(dst, rel) if rel != "." else dst
        os.makedirs(out, exist_ok=True)
        for fn in files:
            if fn.endswith((".log", ".pyc")) or ".bak" in fn:
                continue
            s = os.path.join(root, fn)
            try:
                if os.path.getsize(s) > 50 * 1024 * 1024:
                    continue
                with open(s, "rb") as fh:
                    data = fh.read()
                with open(os.path.join(out, fn), "wb") as fh:
                    fh.write(data)
            except OSError:
                pass


def _git(project, *args):
    r = subprocess.run(["git", "--no-optional-locks", "-C", project] + list(args), capture_output=True, timeout=30,
                       creationflags=NO_WINDOW, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    return r.stdout


def _to_saved(project, dst):
    """Turns the copy back into the last saved (committed) version: Qwen's half-done edits are left out."""
    if not os.path.isdir(os.path.join(project, ".git")):
        return
    for f in _git(project, "diff", "--name-only", "HEAD").decode("utf-8", "replace").splitlines():
        f = f.strip()
        if not f:
            continue
        data = subprocess.run(["git", "--no-optional-locks", "-C", project, "show", "HEAD:" + f], capture_output=True, timeout=30,
                              creationflags=NO_WINDOW, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
        out = os.path.join(dst, f)
        if data.returncode == 0:
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, "wb") as fh:
                fh.write(data.stdout)
        elif os.path.exists(out):
            os.remove(out)
    for f in _git(project, "ls-files", "--others", "--exclude-standard").decode("utf-8", "replace").splitlines():
        out = os.path.join(dst, f.strip())
        if f.strip() and os.path.isfile(out):
            os.remove(out)


def _build(project, note, wip=False):
    sl = slug(project)
    b = builds[sl]
    try:
        dst = os.path.join(BUILDS, sl, os.path.basename(os.path.normpath(project)))
        _copy(project, dst)
        if not wip:
            _to_saved(project, dst)
        args = ["python", "-m", "pygbag", "--build"] + pygbag_args(project) + [dst]
        r = subprocess.run(args, capture_output=True, timeout=600, cwd=os.path.dirname(dst), creationflags=NO_WINDOW | IDLE,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        log = (r.stdout + r.stderr).decode("utf-8", "replace")
        b["log"] = log[-4000:]
        ok = os.path.isfile(os.path.join(fresh_root(project), "index.html")) and \
            os.path.getmtime(os.path.join(fresh_root(project), "index.html")) >= b["started"] - 1
        b["state"] = "done" if ok else "failed"
        note("Browser version of %s %s." % (os.path.basename(project), "built" if ok else "failed to build (see the Play tab)"))
    except Exception as e:  # noqa: BLE001
        b["state"] = "failed"
        b["log"] = str(e)
        note("Browser build failed: %s" % e)
    finally:
        b["ended"] = time.time()


def build_web(project, note, wip=False):
    sl = slug(project)
    if builds.get(sl, {}).get("state") == "building":
        return False, "Already building."
    builds[sl] = {"state": "building", "started": time.time(), "ended": None, "log": "", "wip": bool(wip)}
    threading.Thread(target=_build, args=(project, note, bool(wip)), daemon=True).start()
    return True, "building"


def launch(project, opt, cfg):
    kind = opt.get("kind")
    if kind == "desktop":
        args = ["-m", opt["module"]] if opt.get("module") else [opt["entry"]]
        subprocess.Popen(["cmd", "/c", os.path.join(settings.SCRIPTS, "play-game.bat"), project] + args, creationflags=NEW_CONSOLE)
    elif kind == "npm":
        subprocess.Popen(["cmd", "/k", "npm run " + opt["script"]], cwd=project, creationflags=NEW_CONSOLE)
    elif kind == "exe":
        subprocess.Popen([opt["path"]], cwd=os.path.dirname(opt["path"]), creationflags=NEW_CONSOLE)
    elif kind == "godot":
        gx = godot_exe(cfg)
        if not gx:
            return False, "Godot was not found."
        subprocess.Popen([gx, "--path", project], creationflags=NEW_CONSOLE)
    elif kind == "unity":
        ux = unity_exe(cfg)
        if not ux:
            return False, "Unity was not found."
        subprocess.Popen([ux, "-projectPath", project], creationflags=NEW_CONSOLE)
    else:
        return False, "That one plays inside the dashboard."
    return True, "started"
