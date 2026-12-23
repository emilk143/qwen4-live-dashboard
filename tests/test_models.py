"""Models tab: picking a model file you already have, switching to it and back. Uses pretend servers, no graphics card.
Run: python tests/test_models.py"""
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "dashboard"))

if len(sys.argv) > 1 and sys.argv[1] == "serve":      # a pretend model server: serve <port> <name>
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            b = json.dumps({"status": "ok", "data": [{"id": sys.argv[3]}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
    http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), H).serve_forever()

import modellab as ml  # noqa: E402

bad = []


def check(name, ok, info=""):
    print("ok  " if ok else "FAIL", name, "" if ok else info)
    if not ok:
        bad.append(name)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def done(secs=60):
    end = time.time() + secs
    while ml.busy() and time.time() < end:
        time.sleep(0.1)
    return ml.JOB["status"]


tmp = tempfile.mkdtemp(prefix="qwenlive-models-")
port, procs, loop = free_port(), {}, {"on": False}


def serve(name):
    stop()
    procs["p"] = subprocess.Popen([sys.executable, os.path.abspath(__file__), "serve", str(port), name])
    end = time.time() + 20
    while not ml._port_open(port) and time.time() < end:
        time.sleep(0.1)
    return procs["p"]


def stop():
    p = procs.pop("p", None)
    if p:
        p.kill()
        p.wait()


def make(rel, size=1000):
    f = os.path.join(tmp, rel)
    os.makedirs(os.path.dirname(f), exist_ok=True)
    with open(f, "wb") as fh:
        fh.write(b"x" * size)
    return f


try:
    own = make("elsewhere/Muse-Test-30B/Muse-Test-30B-UD-Q3_K_XL.gguf")
    make("elsewhere/Muse-Test-30B/dflash-draft.gguf")
    one = make("elsewhere/split/Big-Q4_K_M-00001-of-00002.gguf")
    inside = make("models/fam/Q4_K_M/Fam-7B-Q4_K_M.gguf")
    hooks = {"loop_running": lambda: loop["on"], "stop_main": stop, "start_default": lambda: serve("usual-model"), "main_port": lambda: port}
    cfg = {"modellab": {"models_dir": os.path.join(tmp, "models"), "no_auto_refresh": True, "llama_server_exe": sys.executable,
                        "extra_models": [{"file": own, "name": "Muse", "ctx": 98304, "args": ["-ngl", "999"]}, {"file": "nope.gguf"}]}}
    ml.llama_proc = lambda: None         # never look at real servers on this PC
    launched = []

    def launch(exe, path, p, ctx, logname, console=False, extra=None):
        launched.append(ml.server_args(path, p, ctx, extra=extra))
        if "broken" in path:
            return subprocess.Popen([sys.executable, "-c", "raise SystemExit(1)"])
        return serve(os.path.basename(path))
    ml._launch = launch
    ml.init(cfg, hooks, os.path.join(tmp, "data"))

    d = ml.state()["downloads"]
    mid = next(iter(d))
    check("a model from config.json is in the list, a wrong path is skipped", len(d) == 1 and d[mid]["name"] == "Muse" and d[mid]["quant"] == "UD-Q3_K_XL", d)
    ml.init(cfg, hooks, os.path.join(tmp, "data"))
    check("starting again does not add it twice", len(ml.state()["downloads"]) == 1)
    check("a missing piece is noticed", not ml.add_model(one)[0] and "missing" in ml.add_model(one)[1])
    check("a draft file is refused", not ml.add_model(os.path.join(os.path.dirname(own), "dflash-draft.gguf"))[0])
    check("another kind of file is refused", not ml.add_model(os.path.join(tmp, "x.txt"))[0])
    r = ml.handle_post("", {"action": "add", "file": inside, "args": ["--evil"]})
    d = ml.state()["downloads"]
    check("the page cannot set server settings", r["ok"] and len(d) == 2 and not any("--evil" in (x.get("args") or []) for x in d.values()), d)
    rows = ml.installed()["models"]
    check("each model has one row", len([m for m in rows if m["lab_id"]]) == 2 == len(rows), rows)
    check("own files cannot be deleted from here", not ml.uninstall(os.path.dirname(own), True, True)[0] and not ml.delete_download(mid)[0] and os.path.isfile(own))

    serve("usual-model")
    check("the usual model is seen", (ml.serving() or {}).get("name") == "usual-model", ml.serving())
    loop["on"] = True
    check("no switching while the loop works", not ml.start_use(mid)[0] and not ml.start_restore()[0])
    loop["on"] = False
    ok = ml.start_use(mid)[0]
    check("switching works", ok and done() == "done" and ml.state()["active"] == mid and "Muse-Test" in ml.serving()["name"], ml.JOB)
    check("its own settings are used", launched[-1][-2:] == ["-ngl", "999"] and "98304" in launched[-1], launched[-1:])
    check("the picked model cannot be taken off the list", not ml.forget_model(mid)[0])
    ok = ml.start_restore()[0]
    check("back to default works", ok and done() == "done" and ml.state()["active"] is None and ml.serving()["name"] == "usual-model", ml.JOB)
    ml.add_model(make("elsewhere/broken/broken-Q4_K_M.gguf"))
    bid = next(i for i, x in ml.state()["downloads"].items() if "broken" in x["path"])
    ml.start_use(bid)
    check("a model that does not start brings the default back", done() == "failed" and ml.serving()["name"] == "usual-model" and ml.state()["active"] is None, ml.JOB)

    # ---- the full benchmark over two picked models, with a pretend model that solves everything
    import fullbench as fb
    good, weak = fb.fake_server(), fb.fake_server(broken=("w1-departures", "t2-plan-json"))
    real = fb.run
    fb.run = lambda base, *a, **k: real("http://127.0.0.1:%d" % (weak if base.endswith(":%d" % port) else good).server_port, *a, **k)
    ml.CFG["bench_port"] = free_port()
    bench = {}

    def launch2(exe, path, p, ctx, logname, console=False, extra=None, cards=None):
        launched.append((path, p, ctx, cards))
        if p == port:
            return serve(os.path.basename(path))
        if "broken" in path or ctx > 40000 and "Fam" in path:       # Fam only fits with a small context
            return subprocess.Popen([sys.executable, "-c", "raise SystemExit(1)"])
        bench["p"] = subprocess.Popen([sys.executable, os.path.abspath(__file__), "serve", str(p), "bench"])
        return bench["p"]
    ml._launch = launch2
    ml.hardware = lambda: {"gpus": ["Test card 16 GB"]}
    fam = next(i for i, x in ml.state()["downloads"].items() if "Fam" in x["path"])
    post = lambda **k: ml.handle_post("", dict({"action": "full", "repeat": 1, "limit_min": 8}, **k))
    check("no models ticked is refused", not post(ids=[])["ok"] and not post(ids=["nope"])["ok"])
    check("odd settings are refused", not post(ids=["default"], repeat=50)["ok"] and not post(ids=["default"], limit_min="x")["ok"])
    loop["on"] = True
    check("no benchmark while the loop works", not post(ids=["default"])["ok"])
    loop["on"] = False
    r = post(ids=[mid, bid, "default"], repeat=2)
    st = done(120)
    full = ml.state().get("full") or {}
    check("two models tested, the broken one skipped", r["ok"] and st == "done" and sorted(full) == sorted(["default", mid]), ml.JOB)
    check("scores are right", full["default"]["short"]["passed"] == [6, 6] and full[mid]["short"]["passed"] == [8, 8], {k: v["short"]["passed"] for k, v in full.items()})
    check("the usual model runs again and the test server is gone", ml.serving()["name"] == "usual-model" and bench["p"].poll() is not None)
    post(ids=[fam], full=True)
    check("a model that does not fit gets a smaller context", done(120) == "done" and ml.state()["full"][fam]["full"]["ctx"] == 32768, ml.JOB)
    ml.start_use(mid)
    done()
    post(ids=[fam])
    check("a picked model is running again afterwards", done(120) == "done" and ml.state()["active"] == mid and "Muse" in ml.serving()["name"], ml.JOB)
    post(ids=[fam], repeat=3)
    time.sleep(1.5)
    ml.cancel()
    check("cancel stops it and brings the picked model back", done(60) == "failed" and "cancel" in ml.JOB["error"] and ml.state()["active"] == mid and "Muse" in ml.serving()["name"], ml.JOB)
    ml.start_restore()
    done()
    stop()
    post(ids=["default"])
    check("nothing was running, so nothing is left running", done(120) == "done" and not ml._port_open(port), ml.JOB)
    serve("usual-model")
    check("taking a file off the list keeps the file", ml.forget_model(mid)[0] and os.path.isfile(own))
finally:
    stop()
    shutil.rmtree(tmp, ignore_errors=True)
print("MODELS TEST", "FAILED: %d" % len(bad) if bad else "PASSED")
sys.exit(1 if bad else 0)
