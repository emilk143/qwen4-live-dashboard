"""Every model has its own lessons: python tests/test_lessons.py (own temporary data folder and a small fake model server)."""
import http.server
import json
import os
import re
import sys
import tempfile
import threading
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "dashboard")]
TMP = tempfile.mkdtemp(prefix="lessons-test-")
os.environ["QWEN_DATA_DIR"] = TMP
import learn  # noqa: E402
import lessonbook  # noqa: E402
import planner  # noqa: E402

learn.set_data(TMP)
planner.HIST = learn.HIST
SERVER = {"model": "Alpha-7B-Q4_K_M.gguf", "answer": "", "asked": []}
A, B = "alpha-7b-q4-k-m", "beta-9b-q4-k-m"


class Fake(http.server.BaseHTTPRequestHandler):
    def reply(self, d):
        b = json.dumps(d).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self.reply({"data": [{"id": SERVER["model"]}]})

    def do_POST(self):
        SERVER["asked"].append(self.rfile.read(int(self.headers["Content-Length"])).decode())
        self.reply({"choices": [{"message": {"content": SERVER["answer"]}, "finish_reason": "stop"}]})

    def log_message(self, *a):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = "http://127.0.0.1:%d" % srv.server_port
PROJ = os.path.join(TMP, "Demo")
os.makedirs(PROJ)
ITEM = os.path.join(TMP, "item.txt")
FAILS = []


def check(name, ok, got=""):
    print(("ok    " if ok else "FAIL  ") + name + ("" if ok else "   got: %r" % (got,)))
    if not ok:
        FAILS.append(name)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def live():
    return learn.read(learn.LESSONS)


def args(**kw):
    return types.SimpleNamespace(**dict(dict(project=PROJ, item_file=ITEM, url=URL, model="", dry=False, force=False, failed=True, outcome="FAILED"), **kw))


def try_(model, answer, text="Add a door"):
    """One failed try: planning notes the model, the loop records the result, then the lesson is written."""
    SERVER.update(model=model, answer=answer)
    write(ITEM, text)
    learn.activate(planner.note_model(PROJ, text, URL))
    planner.history_add(PROJ, text, "failed", 5, "check failed", 1, model=planner.tried_by(PROJ, text, URL)[0])
    return learn.do_reflect(args())


OLD = """# Lessons from earlier tasks

Follow them.

**Standing rule: keep it safe (approved).** Never delete saves.

LESSONS

1. Read the whole error before changing code. (Dec 1)
2. Use short anchors when an edit fails. (Dec 2)
"""
write(learn.LESSONS, OLD)
write(os.path.join(learn.LESSONS_DIR, "last-task.txt"), "the log of a failed task")
write(learn.HIST, "".join(json.dumps({"t": "2026-01-0%d 10:00:00" % (i + 1), "project": "Demo", "item": "old %d" % i, "result": "passed", "mins": 3,
                                      "attempt": 1, "kinds": ["other"], "model": "Alpha-7B-Q4_K_M"}) + "\n" for i in range(3)))

# 1. the one old list goes to the model that did the tries, also when another model runs first
SERVER["model"] = "Beta-9B-Q4_K_M.gguf"
learn.activate(planner.model_now(URL))
s = learn.store()
check("old lessons went to the model that learned them", len(s.load(A)["lessons"]) == 2, s.load(A))
check("the rule is shared", "keep it safe" in live() and s.load("shared")["rules"], live())
check("the other model does not see them", "whole error" not in live(), live())
check("the old file was backed up", any("before-models" in f for f in os.listdir(learn.BACKUPS)))
check("the introduction was kept", live().startswith("# Lessons from earlier tasks\n\nFollow them."), live()[:80])

# 2. a failed try teaches only the model that did it
r = try_("Beta-9B-Q4_K_M.gguf", "LESSON NEW: Start the server before opening the page in a test.\nRETRY:\n- start it first")
check("beta wrote a lesson", r.get("action") == "new" and r["model"] == "Beta-9B-Q4_K_M", r)
check("beta sees it", "1. Start the server before" in live(), live())
check("alpha's list did not change", len(s.load(A)["lessons"]) == 2)
learn.activate("Alpha-7B-Q4_K_M")
check("after switching, alpha sees its own", "whole error" in live() and "Start the server" not in live() and "keep it safe" in live(), live())

# 3. the model was switched while the try ran: the lesson still goes to the one that did the try
SERVER.update(model="Alpha-7B-Q4_K_M", answer="LESSON SHARPEN 1: Read the whole error first, then write down one guess.\nRETRY:\n- x")
write(ITEM, "Add a window")
learn.activate(planner.note_model(PROJ, "Add a window", URL))
SERVER["model"] = "Beta-9B-Q4_K_M"
r = learn.do_reflect(args())
check("lesson after a switch goes to the right model", r["model"] == "Alpha-7B-Q4_K_M" and "one guess" in s.load(A)["lessons"][0], r)
check("... and not to the other one", len(s.load(B)["lessons"]) == 1)

# 4. the self-review only reads the model's own failures, and its rule only reaches that model
learn.activate("Beta-9B-Q4_K_M")
planner.history_add(PROJ, "ALPHA-ONLY item", "failed", 5, "x", 1, model="Alpha-7B-Q4_K_M")
SERVER.update(asked=[], answer="PROPOSAL\nTYPE: rule\nTARGET: -\nTITLE: Start servers first\nTEXT: Always start the server before a browser test.\nWHY: one\n"
              "PROPOSAL\nTYPE: planner\nTARGET: -\nTITLE: Plan the server\nTEXT: The plan always names the server start step.\nWHY: one")
r = learn.do_selfreview(args(force=True))
asked = " ".join(SERVER["asked"])
check("self-review read its own failures only", r["status"] == "ok" and "Add a door" in asked and "ALPHA-ONLY" not in asked, r)
props = learn.jload(learn.PROPOSALS, [])
check("proposals name the model", len(props) == 2 and all(p["book"] == B for p in props), props)
learn.activate("Alpha-7B-Q4_K_M")                     # approved while the other model is working
for p in props:
    ok, msg = learn.decide(p["id"], True)
    check("approved: " + p["type"], ok and "Beta 9B" in msg, msg)
check("alpha gets neither", "Start servers first" not in live() and "server start step" not in learn.planner_notes(), live())
learn.activate("Beta-9B-Q4_K_M")
check("beta gets both", "Start servers first" in live() and "server start step" in learn.planner_notes(), live())

# 5. an edit made in lessons.md itself is kept, an emptied file is not taken over
write(learn.LESSONS, live().replace("Start the server before opening", "Start the test server before opening")
      + "2. Close the server afterwards. (Jan 2)\n")
learn.activate("Alpha-7B-Q4_K_M")
check("hand edits went to the right model", s.load(B)["lessons"][0].startswith("Start the test server") and len(s.load(B)["lessons"]) == 2, s.load(B))
write(learn.LESSONS, "")
learn.activate("Alpha-7B-Q4_K_M")
check("an emptied file is restored", "whole error" in live() and "keep it safe" in live(), live())
write(learn.LESSONS, live().replace("Never delete saves.", "Never delete saves or settings."))
learn.activate("Beta-9B-Q4_K_M")
check("a changed shared rule replaces the old one", live().count("keep it safe") == 1 and "or settings" in live(), live())

# 6. merging, the dashboard's view, and no model at all
SERVER.update(model="Beta-9B-Q4_K_M", answer="1. Start the test server before opening the page in a test, close it afterwards. (Jan 2)\nMERGED: 1+2")
r = learn.do_consolidate(args(force=True))
check("merging changes only this model", r["after"] == 1 and len(s.load(A)["lessons"]) == 2, r)
v = learn.view()
check("the view has one entry per model, the working one first", [b["id"] for b in v["books"]] == [B, A], [b["id"] for b in v["books"]])
check("each with its own numbers", v["books"][1]["scorecard"]["overall"]["tries"] == 4 and len(v["books"][0]["scorecard"]["lessons"]) == 1, v["books"][1]["scorecard"]["overall"])
before = live()
learn.activate("")
check("no model answers: nothing changes", live() == before)
check("a folder can't be left through a model name", lessonbook.book_id("..\\..\\x/../y.gguf") == "x-y-gguf" and lessonbook.book_id("Shared") != "shared")
check("numbering is clean", re.findall(r"(?m)^(\d+)\.", live()) == ["1"], live())

print("\nLESSONS TEST " + ("PASSED" if not FAILS else "FAILED: " + ", ".join(FAILS)))
sys.exit(1 if FAILS else 0)
