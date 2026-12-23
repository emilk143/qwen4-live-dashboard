"""The model benchmark of the Models tab: up to 20 coding tasks with hidden tests, plus reading and writing speed.

It works with any OpenAI-compatible model server and needs no graphics card itself. The tasks (bench/tasks.mjs) use a
small JavaScript game that was written for this benchmark (bench/harbour). Answers are checked by running them in
Node.js with its permission switch on: the tested code can read the benchmark's own files and nothing else, and it
cannot write files or start programs.

  python fullbench.py selftest               known-good answers must pass, unsolved tasks must fail, and a pretend
                                             server drives the whole runner (no model needed)
  python fullbench.py run --url URL [--full] benchmark whatever model answers at URL
"""
import http.client
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.join(HERE, "bench")
SRC = os.path.join(BENCH, "harbour", "src")
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
VERSION = 1            # results of different versions are not compared
SHORT = ["w1-departures", "w6-factory", "w8-pavement", "f2-lost-days", "f3-teleport", "f5-wrong-crowd", "t1-tool-choice", "t2-plan-json"]
MAX_TOKENS = 16384
TURNS = 14
LIMITS = [4, 8, 15, 30, 60]   # minutes per task a user can pick
FULL_CTX, SHORT_CTX = 65536, 32768
NODE_HELP = "The benchmark needs Node.js 20 or newer to check the answers (free, from nodejs.org). Install it, then restart Qwen Live."


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------ Node.js
_node = {}


def node():
    """{exe, flag} of a usable Node.js, or {error}."""
    if _node.get("exe"):
        return _node
    exe = shutil.which("node")
    if not exe:
        return {"error": NODE_HELP}
    try:
        v = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW).stdout.strip()
        major, minor = (int(x) for x in re.match(r"v(\d+)\.(\d+)", v).groups())
    except Exception:  # noqa: BLE001
        return {"error": NODE_HELP}
    if major < 20:
        return {"error": NODE_HELP + " Found: " + v + "."}
    stable = major >= 24 or (major == 23 and minor >= 5) or (major == 22 and minor >= 13)
    _node.update(exe=exe, version=v, flag="--permission" if stable else "--experimental-permission")
    return _node


_tasks = {}


def load():
    """The tasks and the extra files of the long ones (read once from bench/tasks.mjs)."""
    if not _tasks:
        n = node()
        if n.get("error"):
            raise RuntimeError(n["error"])
        p = subprocess.run([n["exe"], os.path.join(BENCH, "tasks.mjs")], capture_output=True, timeout=60, creationflags=NO_WINDOW)
        if p.returncode:
            raise RuntimeError("the benchmark tasks could not be read: " + p.stderr.decode("utf-8", "replace")[-300:])
        _tasks.update(json.loads(p.stdout.decode("utf-8")))
    return _tasks


def pick(full):
    return [t for t in load()["tasks"] if full or t["id"] in SHORT]


# ------------------------------------------------------------------ talking to the model
def call(base, body, secs, cancelled=lambda: False):
    """POST /v1/chat/completions. Gives up after `secs` in total, and within a second when `cancelled()` turns true.
    Closing the connection makes the server stop writing."""
    u = urllib.parse.urlparse(base)
    conn = (http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection)(u.hostname, u.port, timeout=max(1, secs))
    box = {}

    def work():
        try:
            conn.request("POST", u.path.rstrip("/") + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
            r = conn.getresponse()
            data = r.read().decode("utf-8", "replace")
            if r.status != 200:
                box["error"] = RuntimeError("server error %d: %s" % (r.status, data[:200]))
            else:
                box["value"] = json.loads(data)
        except Exception as e:  # noqa: BLE001
            box["error"] = e
    th = threading.Thread(target=work, daemon=True)
    end = time.time() + secs
    th.start()
    while th.is_alive():
        th.join(0.25)
        stop, late = cancelled(), time.time() > end
        if th.is_alive() and (stop or late):
            try:
                if conn.sock:
                    conn.sock.shutdown(2)
            except OSError:
                pass
            conn.close()
            if stop:
                raise Cancelled()
            raise TimeoutError()
    conn.close()
    if "error" in box:
        raise box["error"]
    return box["value"]


def _tool(name, desc, props, req):
    return {"type": "function", "function": {"name": name, "description": desc,
                                             "parameters": {"type": "object", "properties": props, "required": req}}}


_S = {"type": "string"}
FILE_TOOLS = [
    _tool("list_files", "Lists the project files you may use.", {}, []),
    _tool("read_file", "Returns the full text of one file.", {"path": _S}, ["path"]),
    _tool("search", "Finds a plain text in all project files. Returns file:line: text.", {"text": _S}, ["text"]),
    _tool("edit_file", "Replaces old_text with new_text in one file. old_text must match the file exactly and occur exactly once.",
          {"path": _S, "old_text": _S, "new_text": _S}, ["path", "old_text", "new_text"])]


# ------------------------------------------------------------------ files of one task
def _read(d, p):
    with open(os.path.join(d, p), encoding="utf-8", newline="") as fh:
        return fh.read()


def _write(d, p, text):
    f = os.path.join(d, p)
    os.makedirs(os.path.dirname(f), exist_ok=True)
    with open(f, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _norm(p):
    p = str(p).replace("\\", "/")
    return p[2:] if p.startswith("./") else p


def edit(d, files, p, old, new):
    p = _norm(p)
    if p not in files:
        return "ERROR: unknown file. Files: " + ", ".join(files)
    t = _read(d, p)
    n = t.count(old) if old else 0
    if n != 1:
        return "ERROR: old_text was found %d times, it must occur exactly once. Nothing changed." % n
    _write(d, p, t.replace(old, new))
    return "OK, edited."


def run_tool(d, files, name, a):
    try:
        if name == "list_files":
            return "\n".join(files)
        if name == "read_file":
            p = _norm(a["path"])
            return _read(d, p) if p in files else "ERROR: unknown file. Files: " + ", ".join(files)
        if name == "search":
            hits = ["%s:%d: %s" % (p, i, l.strip()[:160]) for p in files for i, l in enumerate(_read(d, p).splitlines(), 1) if a["text"] in l]
            return "\n".join(hits[:40]) or "No matches."
        if name == "edit_file":
            return edit(d, files, a["path"], a["old_text"], a["new_text"])
        return "ERROR: unknown tool " + str(name)
    except (KeyError, TypeError, AttributeError) as e:
        return "ERROR: bad arguments: %r" % e


def files_of(t):
    return t.get("files", []) + (sorted(load()["filler"]) if t.get("long") else [])


def prepare(t, d):
    os.makedirs(d, exist_ok=True)
    if not t.get("files"):
        return
    for f in os.listdir(SRC):
        with open(os.path.join(SRC, f), encoding="utf-8") as fh:   # line endings may differ after a git checkout
            _write(d, "src/" + f, fh.read())
    _write(d, "package.json", '{"type":"module"}')
    if t.get("long"):
        for p, text in load()["filler"].items():
            _write(d, p, text)
    if t.get("plant"):
        for old, new in t["plant"][1]:
            r = edit(d, [t["plant"][0]], t["plant"][0], old, new)
            if not r.startswith("OK"):
                raise RuntimeError("task %s could not be prepared: %s" % (t["id"], r))


def save_answer(t, d, text):
    if t["kind"] == "json":
        m = re.search(r"\{.*\}", text, re.S)
        text = m.group(0) if m else text
    _write(d, "answer.txt", text)
    if t["kind"] == "write":
        blocks = re.findall(r"```(?:js|javascript|mjs)?[ \t]*\r?\n(.*?)```", text, re.S)
        _write(d, "answer.mjs", max(blocks, key=len) if blocks else text)


def grade(t, d):
    n = node()
    bench, d = os.path.realpath(BENCH), os.path.realpath(d)
    env = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "LANG")}   # no keys or tokens
    err = ""
    try:
        p = subprocess.run([n["exe"], n["flag"], "--no-warnings", "--allow-fs-read=" + os.path.join(bench, "*"), "--allow-fs-read=" + os.path.join(d, "*"),
                            os.path.join(bench, "grade.mjs"), t["id"], d], capture_output=True, timeout=60, env=env, cwd=d, creationflags=NO_WINDOW)
        err = p.stderr.decode("utf-8", "replace")[-300:]
        return json.loads(p.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        return {"pass": False, "good": 0, "total": 0, "failed": ["the code did not finish within 60 seconds"]}
    except (ValueError, IndexError):
        return {"pass": False, "good": 0, "total": 0, "failed": ["the code could not be checked: " + err]}


# ------------------------------------------------------------------ one task
def run_task(base, t, d, limit=480, cancelled=lambda: False):
    prepare(t, d)
    files, prompt = files_of(t), t["prompt"]
    if t.get("long"):
        prompt += "\n\n" + "\n\n".join("===== %s =====\n%s" % (p, _read(d, p)) for p in files)
    elif t["kind"] == "fix":
        prompt += "\n\nFiles: " + ", ".join(files)
    tools = FILE_TOOLS if t["kind"] == "fix" else [_tool(*x) for x in t["tools"]] if t["kind"] == "tools" else None
    msgs, calls = [{"role": "user", "content": prompt}], []
    t0, out, turns, late, note, text = time.time(), 0, 0, False, "", ""
    try:
        while turns < TURNS:
            body = {"model": "local", "messages": msgs, "max_tokens": MAX_TOKENS, "stream": False, "reasoning_effort": "high"}
            if tools:
                body["tools"] = tools
            left = limit - (time.time() - t0)
            if left <= 0:
                raise TimeoutError()
            r = call(base, body, left, cancelled)
            turns += 1
            out += (r.get("usage") or {}).get("completion_tokens") or 0
            m = r["choices"][0]["message"]
            text = m.get("content") or ""
            tc = m.get("tool_calls") or []
            if r["choices"][0].get("finish_reason") == "length":
                note = "its answer was cut off at %d tokens" % MAX_TOKENS
            if not tc:
                break
            msgs.append(m)
            for c in tc:
                fn = c.get("function") or {}
                try:
                    a = json.loads(fn.get("arguments") or "{}") if not isinstance(fn.get("arguments"), dict) else fn["arguments"]
                except ValueError:
                    a = None
                calls.append({"name": fn.get("name"), "args": a})
                res = "OK, scheduled." if t["kind"] == "tools" else "ERROR: arguments are not valid JSON" if a is None else run_tool(d, files, fn.get("name"), a)
                msgs.append({"role": "tool", "tool_call_id": c.get("id", ""), "content": res})
        else:
            note = "not finished after %d steps" % TURNS
    except TimeoutError:
        late = True
    except Cancelled:
        raise
    except Exception as e:  # noqa: BLE001  one bad reply must not end the whole benchmark
        note = str(e)[:240] or type(e).__name__
    secs = time.time() - t0
    unfinished = late or (bool(note) and not note.startswith("its answer"))
    save_answer(t, d, json.dumps(calls) if t["kind"] == "tools" else text)
    g = grade(t, d)
    right = g["pass"]
    if late:
        note = "ran out of time (%g min)" % (limit / 60) + (", but the code was already right" if right and t["kind"] == "fix" and not t.get("noChange") else "")
    if unfinished:      # an unfinished try is a miss, even when the files happen to be right
        g["pass"] = False
    return {"id": t["id"], "title": t["title"], "secs": round(secs, 1), "tokens": out, "late": late,
            "note": note or "; ".join(g["failed"])[:240], "pass": bool(g["pass"]), "good": g["good"], "checks": g["total"]}


# ------------------------------------------------------------------ speed
def speed(base, ctx, cancelled=lambda: False, limit=900):
    """Reading and writing speed at about 7,000 and 30,000 tokens. Sizes that do not fit the context are left out."""
    code = "".join(_read(SRC, f) for f in sorted(os.listdir(SRC))) + "".join(load()["filler"][k] for k in sorted(load()["filler"]))

    def go(text, n):
        t = time.time()
        r = call(base, {"model": "local", "messages": [{"role": "user", "content": uuid.uuid4().hex + "\n" + text}], "max_tokens": n, "stream": False}, limit, cancelled)
        return time.time() - t, r.get("usage") or {}, r.get("timings") or {}
    go("Count to 30.", 100)
    rows = []
    for size, chars, need in SPEEDS:
        if ctx and ctx < need:
            continue
        s, u, tm = go(code[:chars] + "\nWrite a long, complete test file for the code above.", 400)
        rd, wr = tm.get("prompt_per_second"), tm.get("predicted_per_second")
        if not (rd and wr):    # servers without timings: measure the reading alone, then subtract it
            s1, u1, _ = go(code[:chars] + "\nName one function above.", 1)
            rd = (u1.get("prompt_tokens") or 0) / max(s1, 0.01)
            wr = (u.get("completion_tokens") or 0) / max(s - (u.get("prompt_tokens") or 0) / max(rd, 0.01), 0.01)
        rows.append({"size": size, "prompt": u.get("prompt_tokens"), "read": round(rd), "write": round(wr, 1)})
    return rows


SPEEDS = [("7K", 17500, 12288), ("30K", 66000, 40960)]     # name, characters of code, smallest context


# ------------------------------------------------------------------ a whole run
def summary(tasks, runs):
    return {"total": len(tasks), "passed": [sum(r["pass"] for r in x) for x in runs], "late": [sum(r["late"] for r in x) for x in runs],
            "secs": [round(sum(r["secs"] for r in x)) for x in runs], "tokens": [sum(r["tokens"] for r in x) for x in runs]}


def run(base, full=False, repeat=1, limit_min=8, ctx=None, log=print, cancelled=lambda: False, step=lambda done, total: None):
    """Benchmarks the model that answers at `base`. Returns the result (JSON-ready)."""
    tasks = pick(full)
    total, done = len(tasks) * repeat, 0
    res = {"version": VERSION, "set": "full" if full else "short", "repeat": repeat, "limit_min": limit_min, "ctx": ctx, "started": time.time()}
    step(0, total)
    try:
        res["speed"] = speed(base, ctx, cancelled)
        for s in res["speed"]:
            log("Speed at %s tokens: reads %s tok/s, writes %s tok/s." % (s["size"], s["read"], s["write"]))
    except Cancelled:
        raise
    except Exception as e:  # noqa: BLE001
        res["speed"] = []
        log("The speed test did not work: " + (str(e)[:200] or type(e).__name__))
    runs, errors = [], 0
    root = tempfile.mkdtemp(prefix="qwenlive-bench-")
    try:
        for rep in range(repeat):
            rows = []
            for t in tasks:
                if cancelled():
                    raise Cancelled()
                r = run_task(base, t, os.path.join(root, str(rep), t["id"]), limit_min * 60, cancelled)
                rows.append(r)
                done += 1
                step(done, total)
                log("%s %s, %d s%s" % ("PASS" if r["pass"] else "MISS", r["title"], round(r["secs"]), " (" + r["note"][:120] + ")" if r["note"] else ""))
                errors = errors + 1 if not r["tokens"] and not r["late"] else 0
                if errors >= 3:
                    raise RuntimeError("the model server stopped giving answers: " + r["note"])
            runs.append(rows)
            log("Run %d: %d of %d tasks solved in %.1f min." % (rep + 1, sum(x["pass"] for x in rows), len(rows), sum(x["secs"] for x in rows) / 60))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    res.update(summary(tasks, runs), runs=runs, when=time.time())
    return res


# ------------------------------------------------------------------ self-test
def _good_edits(t):
    if t.get("refEdits"):
        return t["refEdits"]
    return (t["plant"][0], [(n, o) for o, n in t["plant"][1]]) if t.get("plant") else ("", [])


def fake_server(broken=()):
    """A pretend model that solves every task through the real tools (tasks in `broken` get a useless answer)."""
    import http.server
    tasks = load()["tasks"]

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.reply({"status": "ok", "data": [{"id": "pretend-model"}]})

        def reply(self, o):
            b = json.dumps(o).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_POST(self):
            q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            u = q["messages"][0]["content"]
            done = sum(m["role"] == "tool" for m in q["messages"])
            t = next((x for x in tasks if u.startswith(x["prompt"])), None)
            m = {"role": "assistant", "content": ""}

            def tc(l):
                m["tool_calls"] = [{"id": "c%d%d" % (done, i), "type": "function", "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(l)]
            if t is None or t["id"] in broken:
                m["content"] = "I am not sure."
            elif t["kind"] == "write":
                m["content"] = "Here:\n```js\n" + t["ref"] + "\n```\nDone."
            elif t["kind"] == "json":
                m["content"] = "```json\n" + t["ref"] + "\n```"
            elif t["kind"] == "tools":
                if done:
                    m["content"] = "Scheduled."
                else:
                    tc([(c["name"], c["args"]) for c in json.loads(t["ref"])])
            elif t.get("noChange"):
                if done:
                    m["content"] = "NO CHANGE: already right."
                else:
                    tc([("read_file", {"path": t["files"][0]})])
            elif done == 0:
                tc([("read_file", {"path": "src/nope.js"}), ("search", {"text": "export"})])
            elif done == 2:
                p, pairs = _good_edits(t)
                tc([("edit_file", {"path": p, "old_text": o, "new_text": n}) for o, n in pairs])
            else:
                m["content"] = "Fixed."
            self.reply({"choices": [{"message": m, "finish_reason": "stop"}], "usage": {"prompt_tokens": len(u) // 3, "completion_tokens": 5}})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def selftest():
    bad = []

    def check(name, ok, info=""):
        print("ok  " if ok else "FAIL", name, "" if ok else info)
        if not ok:
            bad.append(name)
    root = tempfile.mkdtemp(prefix="qwenlive-bench-test-")
    try:
        for t in load()["tasks"]:
            for good in (True, False):
                d = os.path.join(root, "good" if good else "bad", t["id"])
                prepare(t, d)
                text = ""
                if t["kind"] == "write":
                    names = re.findall(r"export (function|class) (\w+)", t["ref"])
                    text = "```js\n" + (t["ref"] if good else "\n".join("export %s %s %s" % (k, n, "{}" if k == "class" else "() { return null; }") for k, n in names)) + "\n```"
                elif t["kind"] in ("json", "tools"):
                    text = t["ref"] if good else "{}" if t["kind"] == "json" else "[]"
                elif good:
                    p, pairs = _good_edits(t)
                    for o, n in pairs:
                        r = edit(d, [p], p, o, n)
                        if not r.startswith("OK"):
                            check(t["id"] + " reference edit", False, (o, r))
                    text = "NO CHANGE: isNight is already true from 18:00." if t.get("noChange") else "Done."
                save_answer(t, d, text)
                g = grade(t, d)
                check("%s: %s (%d/%d checks)" % (t["id"], "right answer passes" if good else "unsolved fails", g["good"], g["total"]), g["pass"] == good, g)
        srv = fake_server()
        r = run("http://127.0.0.1:%d" % srv.server_port, full=True, ctx=FULL_CTX, log=lambda m: None)
        check("a whole run with a pretend model solves all %d" % r["total"], r["passed"] == [r["total"]], [x for x in r["runs"][0] if not x["pass"]])
        check("both speed sizes measured", len(r["speed"]) == 2, r["speed"])
        srv = fake_server(broken=("f2-lost-days",))
        r = run("http://127.0.0.1:%d" % srv.server_port, repeat=2, log=lambda m: None)
        check("a wrong answer costs one task in each run", r["passed"] == [7, 7] and r["total"] == 8, r["passed"])
        w = next(t for t in load()["tasks"] if t["id"] == "w1-departures")
        hostile = {"write a file": 'import fs from "node:fs"; fs.writeFileSync("%s", "x");' % os.path.join(root, "hacked.txt").replace("\\", "/"),
                   "read outside the task": 'import fs from "node:fs"; fs.readFileSync("%s");' % os.path.join(HERE, "server.py").replace("\\", "/"),
                   "start a program": 'import { execSync } from "node:child_process"; execSync("echo hi");'}
        for what, code in hostile.items():
            d = os.path.join(root, "hostile", what.replace(" ", "-"))
            prepare(w, d)
            save_answer(w, d, "```js\n" + code + "\n" + w["ref"] + "\n```")
            g = grade(w, d)
            check("tested code cannot " + what, not g["pass"] and "restricted" in " ".join(g["failed"]), g)
        t0, stop = time.time(), threading.Event()
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen()        # accepts, never answers
        slow = "http://127.0.0.1:%d" % s.getsockname()[1]
        r = run_task(slow, w, os.path.join(root, "late"), limit=2)
        check("a silent server ends at the time limit", r["late"] and not r["pass"] and time.time() - t0 < 6, r)
        threading.Timer(1, stop.set).start()
        t0 = time.time()
        try:
            run_task(slow, w, os.path.join(root, "cancel"), 60, stop.is_set)
            check("cancel works in the middle of an answer", False)
        except Cancelled:
            check("cancel works in the middle of an answer", time.time() - t0 < 4)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("SELFTEST", "FAILED: %d" % len(bad) if bad else "PASSED")
    return len(bad)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["selftest", "run"])
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--limit", type=float, default=8, help="minutes per task")
    a = ap.parse_args()
    if a.cmd == "selftest":
        sys.exit(1 if selftest() else 0)
    out = run(a.url, a.full, limit_min=a.limit)
    print(json.dumps({k: v for k, v in out.items() if k != "runs"}, indent=1))
