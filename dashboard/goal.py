"""Goal mode: reads and writes GOAL.md in a project.

GOAL.md layout (the TODO loop reads the same file):
    # Goal
    <what the finished project should be>

    ## Checklist
    - [ ] a check the model can test
      > Review <time>: PASS|NOT YET - <evidence>   (written by the loop after each review)

    ## Settings
    goal_mode: on|off
    max_cycles: 10
    max_hours: 12
When the TODO list runs out and goal_mode is on, the model reviews the project against the checklist, ticks what passes,
adds the next TODO items for what does not, and carries on until every check passes or a limit is reached.
"""
import os
import re
import shutil
import time
import urllib.request

DEFAULTS = {"goal_mode": "off", "max_cycles": 10, "max_hours": 12}


def path(project):
    return os.path.join(project, "GOAL.md")


def read(project):
    p = path(project)
    out = {"exists": os.path.exists(p), "goal": "", "checks": [], "settings": dict(DEFAULTS), "cycles": []}
    if not out["exists"]:
        return out
    with open(p, encoding="utf-8", errors="replace") as fh:
        lines = fh.read().splitlines()
    sec, goal = "", []
    for l in lines:
        if re.match(r"^#\s*Goal\s*$", l):
            sec = "goal"
            continue
        if re.match(r"^##\s*Checklist", l):
            sec = "checks"
            continue
        if re.match(r"^##\s*Settings", l):
            sec = "settings"
            continue
        if l.startswith("#"):
            sec = ""
            continue
        if sec == "goal" and l.strip():
            goal.append(l.strip())
        elif sec == "checks":
            m = re.match(r"^\s*- \[([ xX])\]\s*(.+)$", l)
            if m:
                out["checks"].append({"done": m.group(1) != " ", "text": m.group(2).strip(), "note": ""})
                continue
            m = re.match(r"^\s+> Review\s*(.*)$", l)
            if m and out["checks"]:
                out["checks"][-1]["note"] = m.group(1).strip()
        elif sec == "settings":
            m = re.match(r"^\s*(goal_mode|max_cycles|max_hours)\s*:\s*(\S+)", l)
            if m:
                k, v = m.group(1), m.group(2)
                if k == "goal_mode":
                    out["settings"][k] = "on" if v.lower() in ("on", "yes", "true", "1") else "off"
                else:
                    try:
                        out["settings"][k] = float(v) if k == "max_hours" else int(v)
                    except ValueError:
                        pass
    out["goal"] = "\n".join(goal)
    # goal cycles the loop added to TODO.md
    try:
        with open(os.path.join(project, "TODO.md"), encoding="utf-8", errors="replace") as fh:
            out["cycles"] = [m.group(1) for m in re.finditer(r"^## (Goal cycle .+)$", fh.read(), re.M)][-10:]
    except OSError:
        pass
    return out


def write(project, goal_text, checks, settings, backups_dir):
    """Saves GOAL.md. Checks whose text is unchanged keep their tick and review note."""
    old = read(project)
    keep = {c["text"]: c for c in old["checks"]}
    st = dict(old["settings"])
    for k in DEFAULTS:
        if k in (settings or {}):
            st[k] = settings[k]
    st["goal_mode"] = "on" if str(st["goal_mode"]).lower() in ("on", "yes", "true", "1") else "off"
    st["max_cycles"] = max(1, min(200, int(float(st["max_cycles"]))))
    st["max_hours"] = max(0.5, min(168.0, float(st["max_hours"])))
    texts = [re.sub(r"^\s*(?:- \[[ xX]\]\s*|[-*]\s+|\d+[.)]\s+)", "", str(t)).strip() for t in (checks or [])]
    texts = [t for t in texts if t]
    lines = ["# Goal", (goal_text or "").strip() or "(describe the finished project here)", "", "## Checklist"]
    for t in texts:
        c = keep.get(t)
        lines.append("- [%s] %s" % ("x" if c and c["done"] else " ", t))
        if c and c["note"]:
            lines.append("  > Review " + c["note"])
    lines += ["", "## Settings", "goal_mode: %s" % st["goal_mode"], "max_cycles: %d" % st["max_cycles"],
              "max_hours: %g" % st["max_hours"], ""]
    p = path(project)
    if os.path.exists(p) and backups_dir:
        os.makedirs(backups_dir, exist_ok=True)
        name = re.sub(r"[^\w.-]+", "_", os.path.basename(project)) + "-" + time.strftime("%Y%m%d-%H%M%S") + "-GOAL.md"
        shutil.copyfile(p, os.path.join(backups_dir, name))
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines))
    return True


SUGGEST_PROMPT = (
    "You help {you} write a goal for the project '{name}', which a local coding agent keeps improving until every check "
    "passes. Read what the project is and has so far, then reply in exactly this format and nothing else:\n"
    "GOAL: <one or two sentences describing the finished, polished project>\n"
    "GOAL: <a smaller, quicker version>\n"
    "GOAL: <a more ambitious version>\n"
    "CHECK: <one testable check>\n"
    "(12 to 15 CHECK lines). Every check must be something the agent can verify with a headless test, by running "
    "the program, or by reading the code: concrete numbers and screens, no vague words like 'fun' or 'better'. Mix what "
    "already exists (so it can be confirmed) with what is missing. Include one check that all tests pass.")


def _project_summary(project):
    parts = []
    for name, limit in (("README.md", 1500), (".codemap.md", 5000)):
        try:
            with open(os.path.join(project, name), encoding="utf-8", errors="replace") as fh:
                parts.append("%s:\n%s" % (name, fh.read(limit)))
        except OSError:
            pass
    g = read(project)
    if g["goal"].strip() and not g["goal"].startswith("("):
        parts.insert(0, "The goal written so far (improve on it, keep its idea):\n" + g["goal"][:800])
    if not any(p.startswith(".codemap.md") for p in parts):
        files = []
        for root, dirs, fs in os.walk(project):
            dirs[:] = [d for d in dirs if not d.startswith((".", "_")) and d not in ("build", "node_modules", "__pycache__", "assets")]
            files += [os.path.relpath(os.path.join(root, f), project) for f in fs if f.endswith((".py", ".js", ".ts", ".html", ".gd", ".cs"))]
        parts.append("Code files: " + ", ".join(sorted(files)[:80]))
    try:
        with open(os.path.join(project, "TODO.md"), encoding="utf-8", errors="replace") as fh:
            done = re.findall(r"^- \[[xX]\]\s*(.+)$", fh.read(), re.M)
        if done:
            parts.append("Finished TODO items (newest last):\n" + "\n".join("- " + d[:140] for d in done[-25:]))
    except OSError:
        pass
    return "\n\n".join(parts)[:9000]


def suggest(project, user="the user"):
    """Asks the model for goal and checklist ideas. Returns {'goals': [...], 'checks': [...], 'secs': n}."""
    import json
    import backend
    msgs = [{"role": "system", "content": SUGGEST_PROMPT.format(name=os.path.basename(project), you=user)},
            {"role": "user", "content": _project_summary(project) or "(an empty new project)"}]
    t0 = time.time()
    with urllib.request.urlopen(backend.chat_request(msgs, 1200, 0.4), timeout=300) as r:
        d = json.loads(r.read().decode("utf-8"))
    out = backend.strip_think((d.get("choices") or [{}])[0].get("message", {}).get("content") or "")
    goals = [m.strip() for m in re.findall(r"^\s*GOAL:\s*(.+)$", out, re.M)][:4]
    checks = [re.sub(r"^\s*(?:- \[[ xX]\]\s*|[-*]\s+|\d+[.)]\s+)", "", m).strip() for m in re.findall(r"^\s*CHECK:\s*(.+)$", out, re.M)]
    return {"goals": goals, "checks": [c for c in checks if c][:16], "secs": round(time.time() - t0, 1)}
