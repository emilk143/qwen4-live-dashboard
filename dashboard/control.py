"""Controls for the Qwen Live dashboard: system stats, loop start / stop-after-this-task, server launchers, TODO editing.

Safety rules:
- Nothing here touches the game's source code.
- "Stop after this task" never interrupts an item. The loop script checks a flag file between items. A loop that was
  started before that check existed is stopped by the dashboard right after the next round begins (while Qwen is
  only planning, or at most a second into a retry), never while an item is being coded or checked.
- Server launcher switches only happen while no loop is running; otherwise they wait for "stop after this task".
- TODO.md is backed up before every edit, an edit is refused if the file changed since it was loaded, and while the
  loop runs an edit may not change which item is current.
"""
import hashlib
import os
import re
import subprocess
import threading
import time
import urllib.request

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

import json

import settings
import backend
import comfy
import engine_relay

HERE = os.path.dirname(os.path.abspath(__file__))
LOOP_SCRIPT = settings.LOOP_SCRIPT
STOP_FLAG = settings.STOP_FLAG
BACKUPS = settings.BACKUPS
NO_WINDOW = 0x08000000
NEW_CONSOLE = 0x00000010

ctl = {"stop_requested": False, "stop_target_round": None, "pending_mode": None, "resume_after": False,
       "resume_project": None, "busy": None, "events": [], "launcher": None}


def ps_script(name, *args):
    """Command line for one of the bundled PowerShell scripts (always with -ExecutionPolicy Bypass)."""
    return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(settings.SCRIPTS, name),
            "-Config", settings.CFG_PATH, *args]
_lock = threading.RLock()
GET_PROJECT = None  # set by server.py
_cache = {}


def note(msg):
    with _lock:
        ctl["events"].append({"t": time.strftime("%H:%M:%S"), "text": msg})
        ctl["events"] = ctl["events"][-30:]


def cached(key, ttl, fn):
    now = time.time()
    c = _cache.get(key)
    if c and now - c[0] < ttl:
        return c[1]
    v = fn()
    _cache[key] = (now, v)
    return v


# ------------------------------------------------------------------ system stats
_cpu = {"v": None}


def cpu_sampler():
    while psutil:
        try:
            _cpu["v"] = psutil.cpu_percent(interval=3)
        except Exception:  # noqa: BLE001
            time.sleep(3)


threading.Thread(target=cpu_sampler, daemon=True).start()

def gpus():
    def q():
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=index,name,memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw",
                                  "--format=csv,noheader,nounits"], capture_output=True, timeout=5,
                                 creationflags=NO_WINDOW).stdout.decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return []
        res = []
        for line in out.strip().splitlines():
            p = [x.strip() for x in line.split(",")]
            if len(p) >= 6:
                def num(x):
                    try:
                        return float(x)
                    except ValueError:
                        return None
                res.append({"index": p[0], "name": p[1].replace("NVIDIA GeForce ", ""), "mem_used": num(p[2]),
                            "mem_total": num(p[3]), "util": num(p[4]), "temp": num(p[5]),
                            "power": num(p[6]) if len(p) > 6 else None})
        return res
    return cached("gpus", 3, q)


def server_pid():
    """The process listening on the model server's port on this PC (None for a remote server)."""
    if not psutil:
        return None
    import urllib.parse
    host = urllib.parse.urlparse(settings.server_url()).hostname or ""
    if host not in ("127.0.0.1", "localhost", "0.0.0.0", "::1"):
        return None
    port = settings.server_port()
    try:
        for cn in psutil.net_connections(kind="tcp"):
            if cn.status == psutil.CONN_LISTEN and cn.laddr and cn.laddr.port == port and cn.pid:
                return cn.pid
    except Exception:  # noqa: BLE001
        pass
    return None


def procs():
    """The TODO loop and the model server process (cached)."""
    def q():
        res = {"loop": None, "llama": None}
        if not psutil:
            return res
        for p in psutil.process_iter(["pid", "name", "create_time"]):
            n = (p.info["name"] or "").lower()
            if n not in ("powershell.exe", "pwsh.exe", "pwsh"):
                continue
            try:
                cmd = " ".join(p.cmdline())
            except Exception:  # noqa: BLE001
                continue
            # only loops started from this copy's script (another copy of Qwen Live, or a loop of your own, is left alone)
            if os.path.normcase(LOOP_SCRIPT) in os.path.normcase(cmd):
                m = re.search(r'-Project\s+"?([^"]+?)"?(\s+-|$)', cmd)
                res["loop"] = {"pid": p.info["pid"], "started": p.info["create_time"],
                               "project": os.path.normpath(m.group(1)) if m else os.path.normpath(settings.CFG.get("project") or "")}
        pid = server_pid()
        if pid:
            try:
                sp = psutil.Process(pid)
                res["llama"] = {"pid": pid, "name": sp.name(), "rss": sp.memory_info().rss}
            except Exception:  # noqa: BLE001
                res["llama"] = {"pid": pid}
        return res
    return cached("procs", 3, q)


def loop_knows_flag():
    try:
        with open(LOOP_SCRIPT, encoding="utf-8", errors="replace") as fh:
            return "stop-after-item.flag" in fh.read()
    except OSError:
        return False


_cpu_name = {"v": None}


def _load_cpu_name():
    try:
        if os.name == "nt":
            out = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor | Select-Object -First 1).Name"],
                                 capture_output=True, timeout=20, creationflags=NO_WINDOW).stdout.decode("utf-8", "replace").strip()
        else:
            import platform
            out = platform.processor()
        _cpu_name["v"] = re.sub(r"\s+(\d+-Core )?Processor\s*$|\s+with Radeon Graphics", "", out or "").replace("AMD ", "").replace("Intel(R) Core(TM) ", "")[:40]
    except Exception:  # noqa: BLE001
        _cpu_name["v"] = ""


threading.Thread(target=_load_cpu_name, daemon=True).start()


def system():
    s = {"gpus": gpus(), "cpu_name": _cpu_name["v"] or ""}
    if psutil:
        vm = psutil.virtual_memory()
        s.update(cpu=_cpu["v"], ram_used=vm.used, ram_total=vm.total, ram_pct=vm.percent)
    pr = procs()
    loop = pr["loop"]
    if loop:
        # A loop started before the flag check was added to run-todo.ps1 cannot see the flag.
        loop["sees_flag"] = loop_knows_flag()   # every loop checks the flag (and reloads itself when the script is updated)
    up = backend.status().get("up")
    engines = engines_view(loop)
    live = (engines or {}).get("live")
    mode = live["label"] if live else (ctl["launcher"] or (last_launcher() or {}).get("label") or "running") if up else "off"
    s.update(loop=loop, llama=pr["llama"], mode=mode, launchers=launchers_view(), engines=engines,
             model=cached("model", 10, model_view), comfy=cached("comfy", 5, comfy.status),
             stop_requested=ctl["stop_requested"], pending_mode=ctl["pending_mode"], pending_split=(ctl.get("pending_split") or {}).get("text"), resume_after=ctl["resume_after"],
             busy=ctl["busy"], events=ctl["events"][-8:], flag_file=os.path.exists(STOP_FLAG))
    return s


# ------------------------------------------------------------------ paid engines (engine_relay.py)
_alert_seen = [None]
_relay_gone = {"on": None, "since": None}


def relay_live():
    """The paid engine that is answering on the model server's port right now, or None (your own model, or nothing)."""
    if engine_relay.no_place():
        return None
    return cached("relay", 3, engine_relay.relay_health)


def engines_view(loop=None):
    try:
        return cached("engines", 5, lambda: engine_relay.view(loop["project"] if loop else settings.CFG.get("project"), relay_live()))
    except Exception as e:  # noqa: BLE001
        from errlog import errlog
        errlog("paid engines", e)
        return None


def engine_alert():
    """A paid engine switched itself off (limit reached, key refused...): shown once in the events and the problems badge."""
    a = engine_relay.read_json(engine_relay.ALERT, None)
    if isinstance(a, dict) and not a.get("seen") and a.get("t") != _alert_seen[0]:
        _alert_seen[0] = a.get("t")
        note(a.get("text", ""))
        from errlog import errlog
        errlog("engine", str(a.get("text", "")))
        _cache.pop("engines", None)


def relay_watch(now=None):
    """If the relay dies without going back by itself (a crash, closed by hand), your own model starts after a minute.
    Only for a relay this dashboard has seen working, so nothing starts by itself after a PC restart."""
    want = engine_relay.remote()
    if ctl["busy"] or not (want or _relay_gone["on"]):
        return
    now = now or time.time()
    live = relay_live()
    if live:
        _relay_gone.update(on=live["engine"], since=None)
    elif not want or port_open(settings.server_port()):
        _relay_gone.update(on=None, since=None)
    elif _relay_gone["on"] == want:
        _relay_gone["since"] = _relay_gone["since"] or now
        if now - _relay_gone["since"] >= 60:
            _relay_gone.update(on=None, since=None)
            msg = "The relay for %s stopped working, so your own model starts again." % engine_relay.DEFAULTS[want]["label"]
            note(msg)
            from errlog import errlog
            errlog("engine", msg)
            engine_relay.set_remote(None)
            ctl["busy"] = "starting your own model"
            threading.Thread(target=start_default_server, daemon=True).start()


def switch_remote(engine):
    """Puts a paid engine on the model server's port. If it does not come up, your own model starts again."""
    name = engine_relay.settings()[engine]["label"]
    ctl["busy"] = "switching to " + name
    failed = False
    try:
        note("Switching to %s..." % name)
        stop_llama()
        wait_for(lambda: not port_open(settings.server_port()), 20)
        engine_relay.spawn(engine)
        if wait_for(lambda: (engine_relay.relay_health() or {}).get("engine") == engine, 30):
            ctl["launcher"] = None
            note("%s is on. Everything done now costs money, up to your limits." % name)
        else:
            failed = True
            note("%s did not start (see data\\logs\\engine-relay.log). Starting your own model again." % name)
    except Exception as e:  # noqa: BLE001
        failed = not llama_up()
        note("Could not switch to %s: %s" % (name, str(e)[:200]))
    finally:
        ctl["busy"] = None
        for k in ("procs", "relay", "engines"):
            _cache.pop(k, None)
    if failed:
        start_default_server()


# ------------------------------------------------------------------ loop control
def request_stop(on, project_obj):
    with _lock:
        ctl["stop_requested"] = bool(on)
        if on:
            ctl["stop_target_round"] = project_obj.rounds[-1]["round"] if project_obj.rounds else 0
            with open(STOP_FLAG, "w", encoding="utf-8") as fh:
                fh.write("Written by the Qwen dashboard: stop the TODO loop before the next item.\n")
            note("Stop after this task: on. The loop finishes the current item, then stops.")
        else:
            ctl["pending_mode"] = None
            ctl["resume_after"] = False
            ctl["pending_split"] = None
            try:
                os.remove(STOP_FLAG)
            except OSError:
                pass
            note("Stop after this task: cancelled.")


def kill_tree(pid):
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)


def start_loop(project):
    lp = procs()["loop"]
    if lp:
        return False, "%s is already working on %s. Press Restart to move it to the project you picked." % (
            settings.assistant_name(), os.path.basename(lp["project"]))
    if not os.path.exists(os.path.join(project, "TODO.md")):
        return False, "That project has no TODO.md yet. Add an item first."
    if not llama_up():
        return False, "The model server is not answering at %s. Start it first." % settings.server_url()
    try:
        os.remove(STOP_FLAG)
    except OSError:
        pass
    ctl["stop_requested"] = False
    subprocess.Popen(["cmd", "/c", os.path.join(settings.SCRIPTS, "run-loop.bat"), project, settings.CFG_PATH],
                     creationflags=NEW_CONSOLE, cwd=settings.SCRIPTS)
    _cache.pop("procs", None)
    note("Started the TODO loop for %s in a new window." % os.path.basename(project))
    return True, "started"


def llama_up():
    return backend.is_up()


def port_open(port):
    import socket
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def watcher(get_project, append_log):
    """Runs every 2 s: handles stop-after-task for old loops, then pending mode switches and resumes."""
    while True:
        time.sleep(2)
        try:
            engine_alert()
            relay_watch()
            pr = procs()
            loop = pr["loop"]
            if ctl["stop_requested"] and loop:
                if not loop_knows_flag() or loop["started"] < os.path.getmtime(LOOP_SCRIPT) - 1:
                    p = get_project(loop["project"])
                    p.update_log()
                    last = p.rounds[-1] if p.rounds else None
                    if last and last["round"] > (ctl["stop_target_round"] or 0) and last["result"] == "running" and \
                            last["phase"] in ("starting", "planning"):
                        kill_tree(loop["pid"])
                        append_log(p, "STOPPED: dashboard 'Stop after this task' (round %d had only started; its item is still unchecked)" % last["round"])
                        note("The loop finished its task and was stopped before the next one began.")
                        _cache.pop("procs", None)
                        try:
                            os.remove(STOP_FLAG)
                        except OSError:
                            pass
                        ctl["stop_requested"] = False
                continue
            if not loop and ctl["stop_requested"]:
                ctl["stop_requested"] = False
                note("The TODO loop has stopped.")
            if not loop and ctl.get("pending_split") and not ctl["busy"]:
                sp = ctl["pending_split"]
                ctl["pending_split"] = None
                if split_item(sp["project"], sp["text"], sp["parts"]):
                    note("Split done after the try ended.")
                else:
                    note("The item was finished (or changed) before the split, so nothing was split.")
                if not ctl["pending_mode"]:
                    ok, msg = start_loop(sp["project"])
                    note("Qwen carries on with the TODO list." if ok else "Could not restart the loop: " + msg)
                else:
                    ctl["resume_after"] = True
                    ctl["resume_project"] = sp["project"]
            if not loop and ctl["pending_mode"] and not ctl["busy"]:
                mode = ctl["pending_mode"]
                ctl["pending_mode"] = None
                switch_mode(mode)
                if ctl["resume_after"]:
                    ctl["resume_after"] = False
                    ok, msg = start_loop(ctl["resume_project"])
                    if not ok:
                        note("Could not restart the loop: " + msg)
        except Exception as e:  # noqa: BLE001
            note("watcher error: %s" % e)
            try:
                from errlog import errlog
                errlog("control watcher", e)
            except Exception:  # noqa: BLE001
                pass


# ------------------------------------------------------------------ server launchers
def launchers():
    """config.json "launchers": [{"id": "fast", "label": "Fast (IQ2_M)", "command": "C:\\llama\\start.bat"}, ...]
    Optional per launcher: "comfyui": "start" (start ComfyUI after the server) or "stop" (close ComfyUI first, e.g. a
    mode that uses every graphics card). Launchers that need ComfyUI are hidden when no ComfyUI is set up."""
    out = []
    has_comfy = bool(comfy.path())
    for k, l in enumerate(settings.CFG.get("launchers") or []):
        if isinstance(l, dict) and l.get("command"):
            cm = l.get("comfyui") or ""
            if cm == "start" and not has_comfy:
                continue
            out.append({"id": str(l.get("id") or k), "label": l.get("label") or l.get("id") or "Server %d" % (k + 1),
                        "command": l["command"], "note": l.get("note", ""), "comfyui": cm if has_comfy else "",
                        "profile": l.get("profile") or ""})
    return out


LAST = os.path.join(settings.DATA, "last-launcher.json")


def last_launcher():
    try:
        with open(LAST, encoding="utf-8") as fh:
            d = json.load(fh)
        pid = server_pid()
        if d.get("pid") is None and pid and not engine_relay.remote() and llama_up():
            d["pid"] = pid              # a paid engine handed back to this mode (engine_relay.start_local)
            with open(LAST, "w", encoding="utf-8") as fh:
                json.dump(d, fh)
        return d if d.get("pid") == pid else None   # only while that same server is still running
    except (OSError, ValueError):
        return None


def start_default_server():
    """For the Models tab's "Back to default": starts the mode that ran last (else the first launcher) and waits."""
    ids = [x["id"] for x in launchers()]
    try:
        with open(LAST, encoding="utf-8") as fh:
            last = json.load(fh).get("id")
    except (OSError, ValueError):
        last = None
    mode = last if last in ids else (ids[0] if ids else None)
    if not mode:
        note("No mode buttons yet (Setup tab): start your usual model server yourself.")
        return
    switch_mode(mode)


def launchers_view():
    cur = last_launcher()
    return [{"id": l["id"], "label": l["label"], "note": l["note"], "comfyui": l["comfyui"],
             "active": bool(cur and cur.get("id") == l["id"])} for l in launchers()]


def server_cmdline():
    pid = server_pid()
    if not pid or not psutil:
        return []
    try:
        return psutil.Process(pid).cmdline()
    except Exception:  # noqa: BLE001
        return []


def model_view():
    """What is loaded right now, for the top bar and the Control tab."""
    v = dict(backend.info() or {})
    live = relay_live()
    if live:
        return dict(v, model=live["label"], family=None, quant=None, server="paid engine", build=None, mode="Paid engine")
    cmd = server_cmdline()
    def flag(name):
        return cmd[cmd.index(name) + 1] if name in cmd and cmd.index(name) + 1 < len(cmd) else None
    cur = last_launcher()
    if cur:
        v["mode"] = cur.get("label")
    elif cmd:
        dev = flag("-dev") or flag("--device") or ""
        ncm = flag("--n-cpu-moe")
        v["mode"] = "All GPUs" if "," in dev else ("Light" if ncm and int(ncm) >= 40 else "Normal")
    if cmd:
        v["devices"] = flag("-dev") or flag("--device")
        v["n_cpu_moe"] = flag("--n-cpu-moe")
        mm = flag("--mmproj-device")
        if v.get("vision"):
            v["vision_on"] = mm or ("CPU" if "--no-mmproj-offload" in cmd else "GPU")
    if not v.get("build") and cmd:
        exe = cmd[0]
        m = re.search(r"[\\/](b\d{4,6})[\\/]", exe)
        v["build"] = m.group(1) if m else None
    return v


def stop_llama():
    """Stops the model server that listens on the configured port, and the console window that started it."""
    pid = server_pid()
    if not pid or not psutil:
        return
    top = psutil.Process(pid)
    try:
        for anc in top.parents():
            if (anc.name() or "").lower() in ("cmd.exe", "powershell.exe", "pwsh.exe"):
                top = anc
            else:
                break
    except Exception:  # noqa: BLE001
        pass
    kill_tree(top.pid)
    engine_relay.set_remote(None)       # a paid engine that was on this port is off now too
    _cache.pop("relay", None)
    _cache.pop("engines", None)


def wait_for(fn, secs):
    end = time.time() + secs
    while time.time() < end:
        if fn():
            return True
        time.sleep(2)
    return False


def switch_mode(mode):
    """mode: a launcher id from config.json, or "paid:<engine>". Stops the running model server, then starts that one."""
    if str(mode).startswith("paid:"):
        return switch_remote(mode[5:])
    l = next((x for x in launchers() if x["id"] == mode), None)
    if not l:
        note("No launcher called %s in config.json." % mode)
        return
    ctl["busy"] = "starting %s" % l["label"]
    try:
        note("Starting the model server: %s..." % l["label"])
        if l.get("comfyui") == "stop" and comfy.status().get("up"):
            note("Closing ComfyUI first: %s uses its graphics card." % l["label"])
            comfy.stop()
        stop_llama()
        wait_for(lambda: not port_open(settings.server_port()), 20)
        time.sleep(2)
        cmd = os.path.expandvars(l["command"])
        subprocess.Popen('cmd /s /c "%s"' % cmd if os.name == "nt" else ["sh", "-c", cmd],
                         creationflags=NEW_CONSOLE if os.name == "nt" else 0, cwd=settings.ROOT)
        ctl["launcher"] = l["label"]
        _cache.pop("procs", None)
        if wait_for(llama_up, 300):
            note("The model server is up (%s)." % l["label"])
            try:
                with open(LAST, "w", encoding="utf-8") as fh:
                    json.dump({"id": l["id"], "label": l["label"], "pid": server_pid(), "t": time.time()}, fh)
            except OSError:
                pass
            if l.get("comfyui") == "start":
                ok, msg = comfy.start()
                note(msg)
                if ok and not comfy.status()["up"]:
                    note("ComfyUI is up." if comfy.wait_up(180) else "ComfyUI did not answer yet. Check its window.")
        else:
            note("The model server did not answer within 5 minutes. Check its window.")
    finally:
        ctl["busy"] = None
        _cache.pop("procs", None)


def request_mode(mode, resume, project):
    paid = mode[5:] if str(mode).startswith("paid:") and mode[5:] in engine_relay.IDS else None
    if paid:
        lp = procs()["loop"]
        why = engine_relay.not_ready(paid) or engine_relay.over_cap(paid, lp["project"] if lp else project)
        if why:
            return False, why[:1].upper() + why[1:]
    elif not any(x["id"] == mode for x in launchers()):
        return False, "unknown launcher (add it to \"launchers\" in config.json)"
    if ctl["busy"]:
        return False, "Already busy: " + ctl["busy"]
    ctl["resume_after"] = bool(resume)
    ctl["resume_project"] = project
    loop = procs()["loop"]
    label = engine_relay.settings()[paid]["label"] if paid else next(x["label"] for x in launchers() if x["id"] == mode)
    if loop:
        ctl["pending_mode"] = mode
        ctl["resume_project"] = loop["project"]
        if not ctl["stop_requested"]:
            request_stop(True, GET_PROJECT(loop["project"]))
        note("%s will start when the current task is finished%s." % (label, ", then the loop restarts" if resume else ""))
        return True, "queued"
    threading.Thread(target=switch_mode, args=(mode,), daemon=True).start()
    return True, "switching"


# ------------------------------------------------------------------ TODO editing
ITEM = re.compile(r"^(\s*)- \[( |x|X)\]\s?(.*)$")


def todo_path(project):
    return os.path.join(project, "TODO.md")


def read_todo(project):
    p = todo_path(project)
    try:
        with open(p, "rb") as fh:
            raw = fh.read()
    except OSError:
        raw = b""
    text = raw.decode("utf-8", "replace")
    nl = "\r\n" if "\r\n" in text else "\n"
    return raw, text.split(nl) if text else [], nl


def parse_items(lines):
    """Items = '- [ ]' / '- [x]' lines plus their indented continuation lines (notes like '  > Blocked:')."""
    items, i = [], 0
    section = ""
    while i < len(lines):
        l = lines[i]
        if l.startswith("#"):
            section = l.lstrip("#").strip()
        m = ITEM.match(l)
        if m and not m.group(1):
            j = i + 1
            while j < len(lines) and lines[j].strip() and (lines[j].startswith((" ", "\t"))) and not ITEM.match(lines[j].lstrip() if False else lines[j]):
                j += 1
            items.append({"start": i, "end": j, "done": m.group(2).lower() == "x", "text": m.group(3),
                          "notes": [x.strip() for x in lines[i + 1:j]], "section": section})
            i = j
            continue
        i += 1
    return items


def first_open(items):
    for it in items:
        if not it["done"]:
            return it["text"]
    return None


PARKED = re.compile(r"^\s*> (Needs you:|Blocked: skipped by the loop)")


def running_item(project):
    """The start of the item the loop is trying right now, read from the end of its run log (the 'Round N (attempt k): ...'
    line that has no 'done in' / 'FAILED after' / 'Run ended' after it). None when no try is running or the log is missing."""
    try:
        with open(os.path.join(project, "todo-run-console.log"), "rb") as fh:
            fh.seek(0, 2); fh.seek(max(0, fh.tell() - 200000))
            tail = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(tail):
        if re.search(r"\]\s+(done in |FAILED after|parked:)|=== Run (ended|started)|STOPPED:", line):
            return None
        m = re.search(r"\] Round \d+ \(attempt \d+\): (.*?)(?:\.\.\.)?\s*(?:\[[^\]]*\])?\s*$", line)
        if m:
            return m.group(1).strip()[:90] or None
    return None


def active_open(items):
    """The item the loop actually works on: the first unfinished one that is not parked ('> Needs you:' or
    '> Blocked: skipped by the loop' notes), the same rule run-todo.ps1 uses. Parked items stay editable."""
    for it in items:
        if not it["done"] and not any(PARKED.match(n) for n in it["notes"]):
            return it["text"]
    return None


def todo_view(project):
    raw, lines, _ = read_todo(project)
    items = parse_items(lines)
    return {"exists": bool(raw), "hash": hashlib.sha1(raw).hexdigest(), "current": first_open(items),
            "items": [{"i": k, "done": it["done"], "text": it["text"], "notes": it["notes"], "section": it["section"]}
                      for k, it in enumerate(items)]}


CMD_PREFIX = re.compile(r"^\s*(?:(?:please\s+)?(?:add|put|make|create)\s+(?:this\s+|that\s+)?(?:a\s+)?(?:new\s+)?(?:task|item|todo|to-do)s?"
                        r"(?:\s+(?:to|on)\s+(?:the|my)\s+(?:todo|to-do)?\s*list)?|new\s+(?:task|item|todo)|todo|to-do)\s*[:,.\-\u2013]\s*", re.I)
LIST_MARK = re.compile(r"^\s*(?:- \[[ xX]\]\s*|[-*\u2022]\s+|\(?\d{1,2}[.)]\s+)")
# a line that continues the task above it: its check, or a sentence that wrapped onto a new line
CONT = re.compile(r"^(?:(?i:check|checks|verify|test|tests|done when|expected|acceptance)\s*:|[a-z(])")


def strip_cmd(t):
    """'add a task: Add X' -> 'Add X' (also 'todo:', 'new task -' ...)."""
    prev = None
    t = str(t or "").strip()
    while prev != t:
        prev, t = t, CMD_PREFIX.sub("", t).strip()
    return t


def clean_parts(parts):
    """One TODO item per part. Lines that continue the previous one (a 'Check:' line, a wrapped sentence, or any
    unnumbered line inside a numbered list) are joined back on, and command words like 'add a task:' are removed."""
    raw = []
    for x in parts or []:
        raw += str(x).replace("\r", "").split("\n")
    any_marked = any(LIST_MARK.match(l) for l in raw)
    out = []
    for l0 in raw:
        marked = bool(LIST_MARK.match(l0))
        l = LIST_MARK.sub("", l0, count=1).strip()
        cmd = bool(CMD_PREFIX.match(l))
        l = strip_cmd(l)
        if not l:
            continue
        if out and not marked and not cmd and (any_marked or CONT.match(l)):
            out[-1] += " " + l
        else:
            out.append(l)
    return [y for y in (strip_cmd(x) for x in out) if y]


def split_item(project, text, parts):
    """Splits the unfinished item with this text into several items, in place (backup saved). Used by Split + restart."""
    parts = clean_parts(parts)
    raw, lines, nl = read_todo(project)
    it = next((x for x in parse_items(lines) if not x["done"] and x["text"] == text), None)
    if not it or len(parts) < 2:
        note("Split skipped: the item was not found (or fewer than two parts).")
        return False
    os.makedirs(BACKUPS, exist_ok=True)
    name = re.sub(r"[^\w.-]+", "_", os.path.basename(project)) + "-" + time.strftime("%Y%m%d-%H%M%S") + "-before-split.md"
    with open(os.path.join(BACKUPS, name), "wb") as fh:
        fh.write(raw)
    lines[it["start"]:it["end"]] = ["- [ ] " + x for x in parts]
    with open(todo_path(project), "wb") as fh:
        fh.write(nl.join(lines).encode("utf-8"))
    note("TODO.md: split \u201c%s\u201d into %d items (backup saved)" % (text[:60], len(parts)))
    return True


def undo_todo(project):
    """Puts TODO.md back the way it was before the last dashboard change (the newest backup). Each undo goes one step further back."""
    pre = re.sub(r"[^\w.-]+", "_", os.path.basename(project)) + "-"
    pat = re.compile(re.escape(pre) + r"\d{8}-\d{6}(-before-[\w-]+)?\.md$")
    try:
        cands = sorted((f for f in os.listdir(BACKUPS) if pat.match(f) and not f.endswith(("-used.md", "-undone.md"))), key=lambda f: (os.path.getmtime(os.path.join(BACKUPS, f)), f))
    except OSError:
        cands = []
    if not cands:
        return False, "There is no earlier version of TODO.md to go back to."
    newest = cands[-1]
    with open(os.path.join(BACKUPS, newest), "rb") as fh:
        old = fh.read()
    raw, lines, nl = read_todo(project)
    loop = procs()["loop"]
    if loop and os.path.normcase(loop["project"]) == os.path.normcase(project):
        before = active_open(parse_items(lines))
        after = active_open(parse_items(old.decode("utf-8", "replace").split(nl)))
        if before != after:
            return False, ("The loop is working on \u201c%s\u201d right now, and undoing would change that item. "
                           "Use Stop after this task first." % (before or "")[:80])
    with open(os.path.join(BACKUPS, pre + time.strftime("%Y%m%d-%H%M%S") + "-undone.md"), "wb") as fh:
        fh.write(raw)
    os.replace(os.path.join(BACKUPS, newest), os.path.join(BACKUPS, newest[:-3] + "-used.md"))
    with open(todo_path(project), "wb") as fh:
        fh.write(old)
    note("TODO.md: undid the last change (restored %s)" % newest)
    return True, "ok"


def edit_todo(project, op, body):
    raw, lines, nl = read_todo(project)
    if body.get("hash") and hashlib.sha1(raw).hexdigest() != body["hash"]:
        return False, "TODO.md changed since you opened it (Qwen may have checked an item off). Reloaded it: try again."
    items = parse_items(lines)
    before = active_open(items)
    k = body.get("i")
    text = (body.get("text") or "").replace("\r", " ").replace("\n", " ").strip()
    if op == "add":
        text = strip_cmd(text)
    if k is not None and not (0 <= k < len(items)):
        return False, "That item no longer exists."
    new = list(lines)
    if op == "edit":
        if not text:
            return False, "Empty text."
        it = items[k]
        new[it["start"]] = "- [%s] %s" % ("x" if it["done"] else " ", text)
    elif op == "resolve_needs":
        # The user answered a "> Needs you:" note: use a suggested wording (or keep the text) and drop the note.
        it = items[k]
        keep = [l for l in lines[it["start"] + 1:it["end"]] if not re.match(r"\s*> (Needs you:|Blocked: skipped by the loop)", l)]
        new[it["start"]:it["end"]] = ["- [%s] %s" % ("x" if it["done"] else " ", text or it["text"])] + keep
    elif op == "toggle":
        it = items[k]
        new[it["start"]] = "- [%s] %s" % (" " if it["done"] else "x", it["text"])
    elif op == "delete":
        it = items[k]
        del new[it["start"]:it["end"]]
    elif op == "add":
        if not text:
            return False, "Empty text."
        line = "- [ ] " + text
        if not new:
            new = ["# TODO", "", line, ""]
        elif body.get("after") is not None and 0 <= body["after"] < len(items):
            new.insert(items[body["after"]]["end"], line)
        else:
            last = items[-1]["end"] if items else len(new)
            new.insert(last, line)
    elif op == "addmany":
        parts = clean_parts(body.get("parts"))
        if not parts:
            return False, "Empty text."
        block = ["- [ ] " + x for x in parts]
        if not new:
            new = ["# TODO", ""] + block + [""]
        elif body.get("after") is not None and 0 <= body["after"] < len(items):
            pos = items[body["after"]]["end"]
            new[pos:pos] = block
        else:
            pos = items[-1]["end"] if items else len(new)
            new[pos:pos] = block
    elif op == "split":
        parts = clean_parts(body.get("parts"))
        if len(parts) < 2:
            return False, "Give at least two parts (one per line)."
        it = items[k]
        if it["done"]:
            return False, "That item is already done."
        new[it["start"]:it["end"]] = ["- [ ] " + x for x in parts]
    elif op == "move":
        d = body.get("dir")
        k2 = k + (-1 if d == "up" else 1)
        if not (0 <= k2 < len(items)):
            return False, "Can't move further."
        a, b = sorted([items[k], items[k2]], key=lambda x: x["start"])
        block_a, mid, block_b = new[a["start"]:a["end"]], new[a["end"]:b["start"]], new[b["start"]:b["end"]]
        new[a["start"]:b["end"]] = block_b + mid + block_a
    elif op == "moveto":
        # move item k (with its notes) before or after item "to"
        to, pos = body.get("to"), body.get("pos", "before")
        if not isinstance(k, int) or not isinstance(to, int) or not (0 <= k < len(items)) or not (0 <= to < len(items)):
            return False, "Can't move there."
        if to == k:
            return False, "It is already there."
        a, t = items[k], items[to]
        block = new[a["start"]:a["end"]]
        at = t["start"] if pos == "before" else t["end"]
        if a["start"] < at:
            at -= a["end"] - a["start"]
        del new[a["start"]:a["end"]]
        new[at:at] = block
    else:
        return False, "unknown edit"
    after = active_open(parse_items(new))
    looping = procs()["loop"] and os.path.normcase(procs()["loop"]["project"]) == os.path.normcase(project)
    run = (body.get("_running") or running_item(project)) if looping else None
    if run:
        # The run log says which item is being tried right now: only that item is locked. Everything else, including
        # answering a parked "Needs you" item, is fine; the loop reads TODO.md again before its next item.
        tgt = items[k] if k is not None else None
        if tgt and tgt["text"].startswith(run) and op in ("edit", "resolve_needs", "toggle", "delete", "split"):
            return False, ("The loop is working on \u201c%s\u201d right now. Use Stop after this task first, "
                           "or change it once this try ends." % tgt["text"][:80])
    elif looping and after != before and not (op == "resolve_needs" and k is not None and items[k]["text"] != before):
        return False, ("The loop is working on \u201c%s\u201d right now, and this edit would change the current item. "
                       "Edit items further down, or use Stop after this task first." % (before or "")[:80])
    os.makedirs(BACKUPS, exist_ok=True)
    if raw:
        name = re.sub(r"[^\w.-]+", "_", os.path.basename(project)) + "-" + time.strftime("%Y%m%d-%H%M%S") + ".md"
        with open(os.path.join(BACKUPS, name), "wb") as fh:
            fh.write(raw)
        old = sorted(os.listdir(BACKUPS))
        for f in old[:-200]:
            try:
                os.remove(os.path.join(BACKUPS, f))
            except OSError:
                pass
    # last-moment check: nothing changed while we worked
    raw2, _, _ = read_todo(project)
    if raw2 != raw:
        return False, "TODO.md changed a moment ago. Reloaded it: try again."
    with open(todo_path(project), "wb") as fh:
        fh.write(nl.join(new).encode("utf-8"))
    note("TODO.md: %s (backup saved)" % op)
    return True, "ok"


# ------------------------------------------------------------------ restart Qwen on the TODO list
BLOCKED_NOTE = re.compile(r"^\s+> (Blocked|Loop):")


def clear_blocked(project):
    """Removes old '  > Blocked:' / '  > Loop:' notes under unfinished items (backup saved), so they get a fresh start."""
    raw, lines, nl = read_todo(project)
    if not raw:
        return 0
    items = parse_items(lines)
    drop = set()
    for it in items:
        if not it["done"]:
            for j in range(it["start"] + 1, it["end"]):
                if BLOCKED_NOTE.match(lines[j]):
                    drop.add(j)
    if not drop:
        return 0
    os.makedirs(BACKUPS, exist_ok=True)
    name = re.sub(r"[^\w.-]+", "_", os.path.basename(project)) + "-" + time.strftime("%Y%m%d-%H%M%S") + "-before-restart.md"
    with open(os.path.join(BACKUPS, name), "wb") as fh:
        fh.write(raw)
    new = [l for j, l in enumerate(lines) if j not in drop]
    with open(todo_path(project), "wb") as fh:
        fh.write(nl.join(new).encode("utf-8"))
    note("TODO.md: cleared %d old Blocked note(s) (backup saved)" % len(drop))
    return len(drop)


def move_first(project, text):
    """Moves the unfinished item with this text up to be the next one the loop does (backup saved)."""
    raw, lines, nl = read_todo(project)
    items = parse_items(lines)
    it = next((x for x in items if not x["done"] and x["text"] == text), None)
    cur = next((x for x in items if not x["done"]), None)
    if not it or not cur or it is cur:
        return bool(it)
    block = lines[it["start"]:it["end"]]
    new = lines[:it["start"]] + lines[it["end"]:]
    new[cur["start"]:cur["start"]] = block
    os.makedirs(BACKUPS, exist_ok=True)
    name = re.sub(r"[^\w.-]+", "_", os.path.basename(project)) + "-" + time.strftime("%Y%m%d-%H%M%S") + "-before-start-here.md"
    with open(os.path.join(BACKUPS, name), "wb") as fh:
        fh.write(raw)
    with open(todo_path(project), "wb") as fh:
        fh.write(nl.join(new).encode("utf-8"))
    note("TODO.md: moved \u201c%s\u201d up to be done next (backup saved)" % text[:70])
    return True


def _restart_worker(project, clear, append_log, mode, start_from=None, split=None):
    ctl["busy"] = "restarting the TODO loop"
    try:
        loop = procs()["loop"]
        if loop:
            note("Restart: stopping the current try and undoing its half-done changes...")
            r = subprocess.run(ps_script("stop-try.ps1"),
                               capture_output=True, timeout=120, creationflags=NO_WINDOW)
            out = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
            if out:
                note(out.replace("\r", "").replace("\n", " · ")[:400])
            _cache.pop("procs", None)
            # Restart works on the project picked in the dashboard, also when the loop was on another one.
            if not same_path(project, loop["project"]):
                note("Switching %s from %s to %s." % (settings.assistant_name(), os.path.basename(loop["project"]), os.path.basename(project)))
            wait_for(lambda: not procs()["loop"], 20)
        ctl["stop_requested"] = False
        if clear:
            clear_blocked(project)
        if split:
            split_item(project, split.get("text", ""), split.get("parts"))
        if start_from:
            move_first(project, start_from)
        need_qwen = not llama_up()
    finally:
        ctl["busy"] = None
        _cache.pop("procs", None)
    if need_qwen:
        ls = launchers()
        l = next((x for x in ls if x["id"] == mode), None) or (ls[0] if ls else None)
        if not l:
            note("Could not restart the loop: the model server is not running and no launcher is set in config.json.")
            return
        switch_mode(l["id"])
        if not llama_up():
            note("Could not restart the loop: the model server did not come up.")
            return
    ok, msg = start_loop(project)
    note("Qwen restarted on the TODO list." if ok else "Could not restart the loop: " + msg)


def same_path(a, b):
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def goal_pending(project):
    """Goal mode is on and some checks don't pass yet: the loop goes straight to a goal review."""
    try:
        import goal
        g = goal.read(project)
        return g["exists"] and str(g["settings"].get("goal_mode", "on")).lower() in ("on", "yes", "true", "1") \
            and any(not x.get("done") for x in g["checks"])
    except Exception:  # noqa: BLE001
        return False


def restart_loop(project, clear, append_log=None, mode=None, start_from=None, split=None):
    if ctl["busy"]:
        return False, "Busy right now: " + ctl["busy"]
    if not os.path.exists(os.path.join(project, "TODO.md")):
        return False, "That project has no TODO.md yet. Add an item first."
    _, lines, _ = read_todo(project)
    lp = procs()["loop"]
    if not (lp and same_path(lp["project"], project)) and first_open(parse_items(lines)) is None and not goal_pending(project):
        return False, "Every item in this TODO list is already checked off. Add an item first."
    threading.Thread(target=_restart_worker, args=(project, bool(clear), append_log, mode, start_from, split), daemon=True).start()
    return True, "restarting"


def split_after_try(project_obj, text, parts):
    """Lets the current try finish, then splits the item and restarts the loop."""
    loop = procs()["loop"]
    if not loop:
        return False, "The loop is not running: split the item directly."
    if len(clean_parts(parts)) < 2:
        return False, "Give at least two parts (one per line)."
    ctl["pending_split"] = {"project": loop["project"], "text": text, "parts": parts}
    if not ctl["stop_requested"]:
        request_stop(True, project_obj)
        ctl["pending_split"] = {"project": loop["project"], "text": text, "parts": parts}
    note("When the current try ends, the item will be split into %d and the loop restarts." % len(clean_parts(parts)))
    return True, "queued"
