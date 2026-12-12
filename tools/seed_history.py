"""Fill the try history (data/history/tries.jsonl) from existing TODO loop logs, so the loop can judge risk from day one.

    python tools/seed_history.py "C:\\path\\to\\project" ["C:\\path\\to\\other project" ...] [--history file.jsonl]

Each project's todo-run.log is read; every finished try ("done in" / "FAILED after") becomes one history row.
Run it once: running it again adds the same tries a second time.
"""
import argparse
import importlib.util
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("planner", os.path.join(HERE, "..", "scripts", "planner.py"))
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("projects", nargs="+")
    ap.add_argument("--history", default="")
    a = ap.parse_args()
    if a.history:
        P.HIST = a.history
    n = 0
    for proj in a.projects:
        log = os.path.join(proj, "todo-run.log")
        if not os.path.exists(log):
            print("no todo-run.log in", proj)
            continue
        cur = None
        for line in open(log, encoding="utf-8", errors="replace"):
            m = re.match(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)$", line.rstrip())
            if not m:
                continue
            s = m.group(2).strip()
            r = re.match(r"Round \d+ \(attempt (\d+)\): (.+?)(?:\.\.\.)?\s*(?:\[.*)?$", s)
            if r:
                cur = (int(r.group(1)), r.group(2))
                continue
            if cur and s.startswith("done in"):
                P.history_add(proj, cur[1], "passed", float(re.findall(r"[\d.]+", s)[0]), "", cur[0])
                n += 1
                cur = None
            elif cur and s.startswith("FAILED after"):
                f = re.match(r"FAILED after ([\d.]+) min: (.*)", s)
                P.history_add(proj, cur[1], "failed", float(f.group(1)) if f else 0, f.group(2) if f else "", cur[0])
                n += 1
                cur = None
    print(n, "tries recorded in", P.HIST)


if __name__ == "__main__":
    main()
