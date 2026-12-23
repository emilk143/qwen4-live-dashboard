"""python tests/test_modelwork.py - which model did what: recording it with each try, and the Models used numbers."""
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "dashboard"), os.path.join(ROOT, "scripts")]
import modelwork as mw
import planner

bad = []


def check(name, ok, info=""):
    print("ok  " if ok else "FAIL", name, "" if ok else info)
    bad.extend([] if ok else [name])


for full, want in {"Some-Model-1.5-30B-UD-Q4_K_XL.gguf": ("Some Model 1.5 30B", "4-bit", "UD-Q4_K_XL"), "qwen4-35b-a3b-gsq-rco-iq3_xxs": ("Qwen4 35B A3B", "3-bit", "GSQ-RCO-IQ3_XXS"),
                   r"C:\m\tiny-2-Mini-Q8_0.gguf": ("Tiny 2 Mini", "8-bit", "Q8_0"), "plain": ("Plain", "", "")}.items():
    check("name of " + full, mw.label(full) == want, mw.label(full))

with tempfile.TemporaryDirectory() as d:
    H = planner.HIST = os.path.join(d, "history", "tries.jsonl")
    P = os.path.join(d, "Demo")
    run = {"m": "A-7B-Q4_K_M"}
    planner.model_now = lambda url="": run["m"]

    def attempt(item, result, mins, end=None, why="", project=P):
        planner.note_model(project, item, "")
        start, run["m"] = run["m"], run["m"] if end is None else end
        planner.history_add(project, item, result, mins, why, 1, *planner.tried_by(project, item, ""))
        run["m"] = start
    check("no server, no file: no name", (run.update(m=""), planner.tried_by(P, "x", ""))[1] == ("", ""))
    check("an empty project", mw.summary(H, P)["models"] == [])
    os.makedirs(os.path.dirname(H), exist_ok=True)
    with open(H, "w", encoding="utf-8") as fh:
        for t, r in (("2026-01-01 10:00:00", "passed"), ("2026-02-01 10:00:00", "failed")):
            fh.write(json.dumps({"t": t, "project": "Demo", "item": "old " + t, "result": r, "mins": 3, "why": ""}) + "\n")
        fh.write('{"t": "half a li')
        fh.write("\n")
    run["m"] = "A-7B-Q4_K_M"
    attempt("one: add a test", "passed", 4)
    attempt("two: fix the bug", "failed", 10, why="stopped: it kept repeating the same action")
    attempt("two: fix the bug", "passed", 6, end="")              # the server went down before the result was written
    attempt("three: a menu screen", "failed", 5, why="checked off, but check.ps1 failed: FAIL x (exit code 1)")
    attempt("other project", "passed", 1, project=os.path.join(d, "Else"))
    run["m"] = "B-9B-Q4_K_M"
    attempt("three: a menu screen", "passed", 8)
    attempt("four", "passed", 2, end="A-7B-Q4_K_M")               # switched during the try
    s = mw.summary(H, P)
    m = {x["short"]: x for x in s["models"]}
    A, B, U = m.get("A 7B · 4-bit"), m.get("B 9B · 4-bit"), m.get("Not recorded")
    check("one tab per model, newest first, plus the unlabelled ones", [x["short"] for x in s["models"]][-1] == "Not recorded" and A and B and U and len(m) == 3, list(m))
    check("finished items and tries", (A["done"], A["items"], A["tries"]) == (2, 3, 4) and (B["done"], B["items"], B["tries"]) == (2, 2, 2), (A, B))
    check("a taken-over item does not count for the first try", (A["first_try"], A["fresh"]) == (1, 3) and (B["first_try"], B["fresh"]) == (1, 1), (A, B))
    check("failed tries cost time", A["per_item"] == 12.5 and B["per_item"] == 5, (A["per_item"], B["per_item"]))
    check("reasons in plain words", dict(A["reasons"]) == {"Kept repeating the same action": 1, "The tests failed": 1}, A["reasons"])
    check("items both worked on", len(s["shared"]) == 1 and [p["ok"] for p in s["shared"][0]["parts"]] == [False, True], s["shared"])
    check("a switch during a try is marked", [x["switched"] for x in B["list"] if x["text"] == "four"] == [True], B["list"])
    check("no failed work is hidden", U["items"] == 2 and U["done"] == 1, U)
    with open(os.path.join(d, "history", "model-periods.json"), "w", encoding="utf-8") as fh:
        json.dump([{"model": "B-9B-Q8_0", "to": "2026-01-15"}, {"model": "A-7B-Q4_K_M", "to": "2026-03-01", "project": "Demo"}], fh)
    s = mw.summary(H, P)
    m = {x["short"]: x for x in s["models"]}
    check("older tries matched by date", s["from_notes"] == 2 and set(m) == {"A 7B · 4-bit", "B 9B · 4-bit", "B 9B · 8-bit"} and m["A 7B · 4-bit"]["tries"] == 5, list(m))
    json.dumps(s)
print("MODELWORK TEST " + ("FAILED: %d" % len(bad) if bad else "PASSED"))
sys.exit(bool(bad))
