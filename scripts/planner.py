"""Planner for the TODO loop: gathers the code that matters for an item, asks the model for a plan in ONE direct request
(no tools, so no searching loops), checks the answer's shape, retries once, and writes .plan.md.

    python planner.py --project "C:\\path\\to\\project" --item-file item.txt [--retry-file note.txt] [--prev-plan old.md]
                      [--url http://127.0.0.1:8080] [--model name] [--check "command"] [--minutes 30] [--budget 90000]

The API key, if the server needs one, is read from the QWEN_API_KEY environment variable (never the command line).

Writes <project>\\.plan-context.md (what the model was shown) and, on success, <project>\\.plan.md.
The last line printed is JSON: {"status": "plan|already|toobig|needs|fail", "steps": n, "secs": s, "why": "..."}.
"""
import argparse
import ast
import json
import os
import re
import sys
import time
import urllib.request

SKIP_DIRS = {".git", "__pycache__", "node_modules", "build", ".venv", "venv", "_inbox", "assets", "dist", "web_test_shots"}
CODE_EXT = (".py", ".js", ".ts", ".gd", ".cs", ".html", ".css", ".json", ".ps1", ".toml", ".cfg")
STOP = set("""the and for with that this from into when then than each every they them their there have has had will would
should could must make made does done add adds added use uses using used item items file files code test tests check checks
game games after before about which while where what your you are was were not but all any one two three four five also
only more most some such very just like same other into onto over under same new old way ways show shows shown sure keep
keeps change changes changed screen screens player players verify verified run runs running working works work step steps
split true false none self value values line lines number numbers call calls called frame frames""".split())


def read(path, limit=None):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read() if limit is None else fh.read(limit)
    except OSError:
        return ""


def project_files(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith((".", "_"))]
        for f in files:
            if f.endswith(CODE_EXT) and not f.startswith(".") and not f.startswith("todo-run") and f != "TODO.md":
                p = os.path.join(d, f)
                if os.path.getsize(p) < 400_000:
                    out.append(p)
    return out


def item_terms(item):
    """Code-like names (snake_case, dotted, file names, CamelCase, `backticked`) and plain key words."""
    names = set()
    for m in re.findall(r"`([^`]+)`", item):
        names.update(re.findall(r"[A-Za-z_][\w.]*", m))
    names.update(re.findall(r"\b[\w-]+\.(?:py|js|ts|html|json|ps1|gd|cs)\b", item))
    names.update(re.findall(r"\b[a-z]+_[a-z0-9_]+\b", item))
    names.update(re.findall(r"\b[A-Z][a-z]+[A-Z]\w*\b", item))
    parts = set()
    for n in list(names):
        n = n.strip(".()")
        if not n:
            continue
        parts.add(n)
        for piece in n.split("."):
            if len(piece) > 2 and piece not in ("py", "self", "g"):
                parts.add(piece)
    words = [w.lower() for w in re.findall(r"[A-Za-z]{4,}", item)]
    words = [w for w in dict.fromkeys(words) if w not in STOP and w not in {p.lower() for p in parts}]
    return sorted(parts, key=len, reverse=True), words[:14]


def py_units(path, src):
    """(name, start, end) for every function/class (nested ones included) in a Python file."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    units = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            units.append((node.name, node.lineno, getattr(node, "end_lineno", node.lineno), isinstance(node, ast.ClassDef)))
    return units


def numbered(lines, a, b):
    return "\n".join("%5d| %s" % (i + 1, lines[i]) for i in range(max(0, a), min(len(lines), b)))


def gather(project, item, extra, budget):
    names, words = item_terms(item)
    files = project_files(project)
    rel = lambda p: os.path.relpath(p, project)
    picks = []      # (score, title, text)
    tests = []
    lower_names = [n.lower() for n in names]

    for path in files:
        r = rel(path).replace("\\", "/")
        base = os.path.basename(path).lower()
        src = read(path)
        lines = src.splitlines()
        if not lines:
            continue
        if base == "qtest.py":
            continue                      # the helper's own code is summarised separately
        is_test = bool(re.search(r"(_test|_check|^test_)\w*\.py$", base))
        named_file = any(base == n.lower() or r.lower().endswith(n.lower()) for n in names if "." in n and n.split(".")[-1] in ("py", "js", "ts", "html", "json", "ps1", "gd", "cs"))
        low = src.lower()
        kw = sum(low.count(w) for w in words)
        if is_test:
            tests.append((kw + (50 if named_file else 0), path))
        if named_file:
            body = numbered(lines, 0, 260) + ("\n  ... (%d more lines)" % (len(lines) - 260) if len(lines) > 260 else "")
            picks.append((1000, "%s (named in the item)" % r, body))
            continue
        if path.endswith(".py"):
            for name, a, b, is_cls in py_units(path, src):
                seg = "\n".join(lines[a - 1:b])
                sl = seg.lower()
                score = 0
                if name.lower() in lower_names:
                    score += 300
                score += 40 * sum(1 for n in lower_names if len(n) > 3 and n in sl and n != name.lower())
                score += sum(min(sl.count(w), 5) for w in words)
                if is_cls and b - a > 150:      # big classes: their methods are scored on their own
                    score = score if name.lower() in lower_names else 0
                    if score:
                        b = min(b, a + 40)
                if score <= 0:
                    continue
                if b - a > 160:
                    b = a + 160
                picks.append((score, "%s : %s (lines %d-%d)" % (r, name, a, b), numbered(lines, a - 1, b)))
        else:
            # other code: keyword windows
            hits = [i for i, l in enumerate(lines) if any(w in l.lower() for w in words) or any(n.lower() in l.lower() for n in names if len(n) > 3)]
            for i in hits[:6]:
                picks.append((10, "%s (around line %d)" % (r, i + 1), numbered(lines, i - 8, i + 12)))

    out, used, seen = [], 0, set()
    head = ["# Context for planning (gathered by the TODO loop; line numbers are real)", "",
            "Item names: " + (", ".join(names) or "-"), "Key words: " + (", ".join(words) or "-"), ""]
    cm = read(os.path.join(project, ".codemap.md"), 6000)
    if cm:
        head += ["## Code map (all files, functions and line numbers)", cm, ""]
    for section in extra:
        head += section
    text = "\n".join(head)
    used = len(text)
    picks.sort(key=lambda x: -x[0])
    for score, title, body in picks:
        key = (title.split(" : ")[0], body[:60])
        if key in seen:
            continue
        seen.add(key)
        block = "\n## %s\n```\n%s\n```\n" % (title, body)
        if used + len(block) > budget * 0.8:
            continue
        out.append(block)
        used += len(block)
    tests.sort(key=lambda x: -x[0])
    if tests and used < budget:
        p = tests[0][1]
        lines = read(p).splitlines()
        block = "\n## Closest existing test to copy: %s\n```\n%s\n```\n" % (os.path.relpath(p, project), numbered(lines, 0, 120))
        if used + len(block) <= budget:
            out.append(block)
            used += len(block)
    q = os.path.join(project, "qtest.py")
    if os.path.exists(q) and used < budget:
        out.append("\n## qtest.py (ready-made headless test helper: use it for new tests)\n```\n%s\n```\n" % "\n".join(read(q).splitlines()[:40]))
    return text + "".join(out), names, words


PROMPT = """You plan ONE TODO item for a coding agent that will then do the work with tools. You cannot run anything now:
everything you need is in the context below (real code with real line numbers). Answer with EXACTLY one of these four forms
and nothing else:

ALREADY DONE: <file:line where it is> - <one sentence>
1. <how to confirm it works with an existing test or by reading the code> Done when: <command and the output that proves it>

TOO BIG: <why one {minutes}-minute try cannot do it>
- <smaller item 1: which file/screen, what to change, how to verify>
- <smaller item 2>   (2 to 4 lines)

NEEDS YOU: <why the item does not fit this project, one sentence> | Try: <reworded item that fits> | Try: <second option>

PLAN:
1. <file + function, what to change, concretely> Done when: <a command and the output that proves this step>
2. ...
(2 to 5 steps; name real files and functions from the context; a new file is fine if you say it is new; the last step is
always: {last_step})

Rules: in every step name the file and the function with its parameters (e.g. `app/search.py` `find_notes(notes, word)`),
so the steps form a clear contract of what changes. Say ALREADY DONE only if the context shows the feature really exists. Say TOO BIG only if it needs several different
features or more than 3 files. For new tests copy the closest existing test{qtest}. Each command must finish in
under 30 seconds (one test file per command). Keep each step to one or two sentences."""


SPLIT_PROMPT = """You break ONE TODO item into pieces for a coding agent. Each piece must be finishable and checkable in ONE
try: one part of the feature that works by itself, usually one or two functions plus the place that calls them, up to about
120 changed lines, and ONE check command that runs in under 30 seconds. Use as FEW pieces as possible: 2 is normal, 3 at most.
Use the real files and functions from the context. Answer with 2 or 3 lines and nothing else, each exactly:

- <file> :: <function or 'new function NAME' or 'new file'> :: <what to change, one or two concrete sentences> :: Check: <command> -> <the output that proves it>

If one try can do the whole item, answer with ONE such line for all of it.

Rules:
- Put the pieces in the order they must be done; together they must do everything the item asks, nothing more.
- Never make a separate piece for a one-line change, an import, a style rule or a call site: put it in the piece it belongs to.
- <file> is the one main file; when the piece must also touch a second file (the place that calls it), say so in <what to change>.
- A FEATURE item is mostly pieces that change the program's code (one feature part per piece). Never answer a feature item with
  test pieces alone.
- CODE FIRST, then the test: the loop runs the project check after every piece and it must pass, so a piece may never leave a
  failing test or broken code behind for a later piece to repair. A test piece (copying the closest existing test{qtest}) comes
  after the code it proves, and its check is that the test passes.
- When an earlier try crashed, the FIRST piece fixes that exact error and its check is the command that crashed.
- A check is a real command, e.g. python search_test.py -> prints SEARCH OK, or python -c "..." -> prints OK.
- If the item does not fit the project at all, answer instead with ONE line: NEEDS YOU: <why> | Try: <option> | Try: <option>"""

WHOLE_JOB = " WHOLE JOB (last step: before ticking, go through every part of the original request below, check it works, and finish any part the steps left out): "


def add_whole_job(pieces, item):
    """Splits can drop a part of the request, so the last piece carries the whole original item."""
    mark = WHOLE_JOB.strip()[:22]
    orig = str(item).split(mark)[-1].split("): ", 1)[-1] if mark in str(item) else str(item or "")
    orig = re.sub(r"\s*\((split(?: \d+)?|no split)\)\s*$", "", orig).strip()
    return pieces[:-1] + [pieces[-1] + WHOLE_JOB + orig[:1500]] if orig else pieces


PIECE = re.compile(r"^\s*[-*]\s*(.+?)\s*::\s*(.+?)\s*::\s*(.+?)\s*(?:::\s*|[;,.]\s*|\s)\(?check:\s*(.+?)\s*$", re.I)


def check_split(ans, project, item=None):
    """Returns (status, problem, pieces as TODO item texts)."""
    lines = [l for l in ans.strip().strip("`").splitlines() if l.strip()]
    if lines and lines[0].strip().upper().startswith("NEEDS YOU:"):
        return "needs", "", [lines[0].strip()]
    pieces, bad, is_testfile = [], [], []
    for l in lines:
        m = PIECE.match(l)
        if not m:
            if l.lstrip().startswith(("-", "*")):
                bad.append("a line does not have the 4 parts (file :: function :: change :: Check:)")
            continue
        f, fn, what, chk = [x.strip().strip("`") for x in m.groups()]
        if re.match(r"(no change|nothing to change|just re-?run|only re-?run|verify only)", what, re.I):
            bad.append("every piece must change something; drop pieces that only re-run a check (put that check on the piece before)")
            continue
        if re.match(r"(temporarily|(re-?store|put back|undo|revert)\b.*\b(guard|call|line|fix|branch|check|code|original))", what, re.I) or \
                re.search(r"\btemporarily (remove|delete|disable|comment|break|revert)", what, re.I):
            bad.append("no piece may break the program and leave the repair to another piece")
            continue
        if "," in f or " and " in f or ";" in f:
            bad.append("one file per piece (%s)" % f)
            continue
        path = os.path.join(project, f)
        is_new = re.search(r"\bnew\b", fn + " " + what, re.I)
        if not os.path.exists(path) and not is_new:
            bad.append("%s does not exist (say 'new file' if it should be created)" % f)
            continue
        if os.path.exists(path) and f.endswith(".py") and not is_new:
            names = {u[0] for u in py_units(path, read(path))}
            wanted = [x.strip("() ") for x in re.split(r",|/| and ", fn) if x.strip()]
            missing = [w for w in wanted if w.split(".")[-1] not in names and w.lower() not in ("module", "top level", "module level")]
            if len(wanted) > 4:
                bad.append("at most four functions per piece (%s)" % fn)
                continue
            if missing:
                bad.append("%s has no function %s" % (f, ", ".join(missing)))
                continue
        if "->" not in chk:
            bad.append("each Check needs '-> expected output'")
            continue
        cmd, expect = chk.split("->", 1)
        pieces.append("In `%s` (%s): %s Check: `%s` -> %s" % (f, fn, what.rstrip(". ") + ".", cmd.strip().strip("`"), expect.strip().strip("`")))
        is_testfile.append(bool(re.search(r"(_test|_check|^test_)\w*\.py$", os.path.basename(f))))
    if bad:
        return None, "; ".join(sorted(set(bad))[:4]), pieces
    if len(pieces) == 1:   # one good piece = the item is one try
        return "keep", "", pieces
    if not 2 <= len(pieces) <= 3:
        return None, "give 2 or 3 pieces, merged where they belong together (found %d)" % len(pieces), pieces
    if item is not None and is_testfile and all(is_testfile) and "test" not in features(item)["kinds"]:
        return None, "the pieces only write tests, but the item asks for a feature: most pieces must change the program's code", pieces
    return "split", "", add_whole_job(pieces, item)


# ---- history: every try is recorded, and items that look like past failures are split before their first try
# data/history/tries.jsonl next to the dashboard by default (it stays on this PC and is never committed); --history overrides.
HIST = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "history", "tries.jsonl")
KINDS = [("test", r"\btest|assert|check\.py|_check|headless|verify"), ("debug", r"\bfix|bug|crash|error|broken|wrong"),
         ("ui", r"screen|menu|hud|title|button|panel|layout|font|draw"), ("sound", r"sound|music|sfx|audio|tone"),
         ("gameplay", r"enemy|battle|fight|boss|item|level|floor|room|race|lap|car|track|ai\b|player"),
         ("web", r"web|browser|pygbag|html"), ("art", r"sprite|art|tile|animation|portrait")]


def features(item):
    low = item.lower()
    kinds = [k for k, rx in KINDS if re.search(rx, low)] or ["other"]
    names, words = item_terms(item)
    files = sorted({n for n in names if re.search(r"\.(py|js|html)$", n)})
    return {"kinds": kinds, "len": len(item), "files": files, "words": words[:12],
            "parts": len(re.findall(r"\(\w\)|\b\d[.)]\s|->|→|;", item)), "split": bool(re.search(r"\(split(?: \d+)?\)", item))}


def model_now(url="http://127.0.0.1:8080"):
    """Name of the model that answers right now, or "" when nothing does."""
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/v1/models", timeout=5) as r:
            m = str(((json.load(r).get("data") or [{}])[0]).get("id") or "")
        return re.sub(r"\.gguf$", "", re.split(r"[\\/]", m)[-1], flags=re.I)[:80]
    except Exception:  # noqa: BLE001
        return ""


def _item_key(project, item):
    return os.path.basename(project.rstrip("\\/")) + "|" + item[:400]


def note_model(project, item, url):
    """Planning starts a try: remember which model is running, so the try's result gets the right name even when the
    server is down or another model runs by the time the result is written."""
    m = model_now(url)
    if m:
        try:
            os.makedirs(os.path.dirname(HIST), exist_ok=True)
            with open(os.path.join(os.path.dirname(HIST), "current-model.json"), "w", encoding="utf-8") as fh:
                json.dump({"key": _item_key(project, item), "model": m}, fh)
        except OSError:
            pass
    return m


def tried_by(project, item, url):
    """(model, model at the end when another one took over) of the try that just finished."""
    now, start = model_now(url), ""
    try:
        with open(os.path.join(os.path.dirname(HIST), "current-model.json"), encoding="utf-8") as fh:
            d = json.load(fh)
        start = d["model"] if d.get("key") == _item_key(project, item) else ""
    except (OSError, ValueError, KeyError):
        pass
    return start or now, now if start and now and now != start else ""


def history_add(project, item, result, mins, why, attempt, model="", model_end=""):
    os.makedirs(os.path.dirname(HIST), exist_ok=True)
    row = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "project": os.path.basename(project.rstrip("\\/")), "item": item[:400],
           "result": result, "mins": mins, "why": (why or "")[:200], "attempt": attempt, **features(item)}
    if model:   # which model did this try, for the Models used card
        row["model"] = model
    if model_end:
        row["model_end"] = model_end
    with open(HIST, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


def history_risk(item):
    """Chance this item fails on its first try, from look-alike past items (same kind, shared words). Returns (risk, n, why)."""
    try:
        rows = [json.loads(l) for l in open(HIST, encoding="utf-8") if l.strip()]
    except OSError:
        return 0.0, 0, "no history yet"
    f = features(item)
    mine = set(f["words"]) | set(f["files"])
    first = [r for r in rows if r.get("attempt") == 1]
    scored = []
    for r in first:
        theirs = set(r.get("words", [])) | set(r.get("files", []))
        shared_kind = len(set(r.get("kinds", [])) & set(f["kinds"]) - {"other"})
        overlap = len(mine & theirs) / max(1, min(len(mine), len(theirs)))
        sim = 0.5 * min(shared_kind, 2) / 2 + 0.5 * overlap
        if sim >= 0.45:
            scored.append((sim, r))
    if len(scored) < 4:
        return 0.0, len(scored), "too few look-alike items (%d)" % len(scored)
    scored.sort(key=lambda x: -x[0])
    top = scored[:12]
    fails = sum(1 for _, r in top if r["result"] != "passed")
    risk = fails / len(top)
    return risk, len(top), "%d of %d look-alike items failed their first try (kinds: %s)" % (fails, len(top), "/".join(f["kinds"]))


_ALWAYS = {}


def always_thinks(url):
    """True for a model that cannot switch its thinking off, only turn it down (its chat template reads
    reasoning_effort but not enable_thinking). Asked once per run from llama.cpp's /props; other servers: False."""
    base = url.split("/v1/")[0].rstrip("/")
    if base not in _ALWAYS:
        try:
            with urllib.request.urlopen(base + "/props", timeout=5) as r:
                t = json.loads(r.read().decode("utf-8")).get("chat_template") or ""
            _ALWAYS[base] = "reasoning_effort" in t and "enable_thinking" not in t
        except Exception:  # noqa: BLE001
            _ALWAYS[base] = False
    return _ALWAYS[base]


def short_thinking(body, url):
    """Quick answers: such a model gets its lowest effort and room to think first. Others are left as they are."""
    if always_thinks(url):
        body["chat_template_kwargs"] = {"reasoning_effort": "low"}
        body["max_tokens"] = body.get("max_tokens", 900) + 2000
    return body


def ask(url, msgs, model="", max_tokens=900):
    b = {"messages": msgs, "max_tokens": max_tokens, "temperature": 0.2, "top_p": 0.8, "stream": False,
         "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False}}
    if model:
        b["model"] = model
    headers = {"Content-Type": "application/json"}
    if os.environ.get("QWEN_API_KEY"):
        headers["Authorization"] = "Bearer " + os.environ["QWEN_API_KEY"]
    req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", data=json.dumps(short_thinking(b, url)).encode("utf-8"), headers=headers)
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read().decode("utf-8"))
    out = (d.get("choices") or [{}])[0].get("message", {}).get("content") or ""
    return re.sub(r"(?s)<think>.*?</think>", "", out).strip()


_NAMES = {}


def _file_exists(project, f):
    """True if f exists relative to the project, or (for a bare file name) anywhere in it."""
    if os.path.exists(os.path.join(project, f)):
        return True
    if re.search(r"[\\/]", f):
        return False
    if project not in _NAMES:
        names = set()
        for root, dirs, files in os.walk(project):
            dirs[:] = [d for d in dirs if not d.startswith((".", "_")) and d not in ("node_modules", "venv", "build", "dist", "__pycache__")]
            names.update(x.lower() for x in files)
            if len(names) > 20000:
                break
        _NAMES[project] = names
    return f.lower() in _NAMES[project]


def check_shape(ans, project, item=""):
    """Returns (status, problem, cleaned_text)."""
    t = ans.strip().strip("`").strip()
    first = next((l.strip() for l in t.splitlines() if l.strip()), "")
    if first.upper().startswith("ALREADY DONE:"):
        return "already", "", t
    if first.upper().startswith("NEEDS YOU:"):
        return "needs", "", first
    if first.upper().startswith("TOO BIG:"):
        parts = [l for l in t.splitlines() if re.match(r"^\s*(?:-|\*|\d+[.)])\s+\S", l)]
        if 2 <= len(parts) <= 5:
            return "toobig", "", t
        return None, "TOO BIG needs 2 to 4 lines that start with - ", t
    body = t[t.upper().find("PLAN:") + 5:] if "PLAN:" in t.upper() else t
    steps = re.findall(r"(?ms)^\s*(?:\*\*)?(?:Step\s*)?(\d+)[.)]\s*(.+?)(?=^\s*(?:\*\*)?(?:Step\s*)?\d+[.)]\s|\Z)", body)
    if not 2 <= len(steps) <= 6:
        return None, "a PLAN needs 2 to 5 numbered steps (found %d)" % len(steps), t
    missing = [n for n, s in steps if "done when" not in s.lower()]
    if missing:
        return None, "every step must end with 'Done when:' plus a check (missing in step %s)" % ", ".join(missing), t
    bad = []
    for n, s in steps:
        # Full paths ("C:\\My Projects\\App\\x.py") may contain spaces: make them project-relative first.
        s2 = re.sub(re.escape(os.path.normpath(project)) + r"[\\/]?", "", s.replace("/", os.sep), flags=re.I)
        for f in re.findall(r"\b[\w/\\-]+\.(?:py|js|ts|html|json|gd|cs)\b", s2):
            # a file the item itself says is new (or any new test file) may be planned without the word 'new'
            named_new = re.search(r"(?i)new (?:file|test)?\s*`?" + re.escape(os.path.basename(f)), item or "") or \
                re.search(r"(_test|_check|\.test|\.spec|^test_)\w*\.\w+$", os.path.basename(f))
            if not _file_exists(project, f) and not named_new and not re.search(r"\bnew\b|creat|copy|add a|write a", s, re.I):
                bad.append(f)
    if bad:
        return None, "these files do not exist (say 'new' if you mean to create them): %s" % ", ".join(sorted(set(bad))), t
    return "plan", "", "PLAN:\n" + body.strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--item-file", required=True)
    ap.add_argument("--retry-file")
    ap.add_argument("--prev-plan")
    ap.add_argument("--note-file")
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--model", default="")
    ap.add_argument("--check", default="", help="the project check command; the last step of a plan runs it")
    ap.add_argument("--minutes", type=int, default=30, help="how long one try may take")
    ap.add_argument("--budget", type=int, default=90000, help="characters of context (about 4 per token)")
    ap.add_argument("--dry", action="store_true", help="only gather the context")
    ap.add_argument("--mode", default="plan", choices=["plan", "split", "record", "risk", "review"])
    ap.add_argument("--goal-file", help="review: the project's GOAL.md")
    ap.add_argument("--check-file", help="review: the output of the project check, if one ran")
    ap.add_argument("--history", default="", help="where tries are recorded (default data/history/tries.jsonl)")
    ap.add_argument("--why", default="", help="split: why it is being split; record: the failure reason")
    ap.add_argument("--result", default="")
    ap.add_argument("--mins", type=float, default=0)
    ap.add_argument("--attempt", type=int, default=1)
    a = ap.parse_args()
    if a.history:
        global HIST
        HIST = a.history
    if a.mode == "review":
        return do_review(a, time.time())
    if a.mode in ("record", "risk"):
        item = read(a.item_file).strip()
        if a.mode == "record":
            history_add(a.project, item, a.result, a.mins, a.why, a.attempt, *tried_by(a.project, item, a.url))
            print(json.dumps({"status": "recorded"}))
        else:
            risk, n, why = history_risk(item)
            print(json.dumps({"status": "risk", "risk": round(risk, 2), "n": n, "why": why}))
        return
    t0 = time.time()
    item = read(a.item_file).strip()
    extra = []
    if a.retry_file and read(a.retry_file).strip():
        extra.append(["## Notes from the failed earlier try at this item", read(a.retry_file, 3000), ""])
    if a.prev_plan and read(a.prev_plan).strip():
        extra.append(["## The plan used in the earlier try (keep what was right, fix what failed)", read(a.prev_plan, 4000), ""])
    if a.note_file and read(a.note_file).strip():
        extra.append(["## Note from the user (plan around it)", read(a.note_file, 2000), ""])
    # The item just above it in TODO.md: split items say things like "in the same file", which only that explains.
    todo = read(os.path.join(a.project, "TODO.md")).splitlines()
    key = item.strip()[:60]
    for i, l in enumerate(todo):
        if key and key in l:
            prev = [x for x in todo[:i] if re.match(r"^\s*- \[[ xX]\]", x)]
            if prev:
                extra.append(["## The item just before it in TODO.md (for words like 'the same file')", prev[-1].strip()[:1500], ""])
            break
    if a.mode == "plan":
        running = note_model(a.project, item, a.url)
        try:   # every model has its own lessons: the coding agent gets the list of the one that does this try
            import learn
            learn.activate(running)
        except Exception as e:  # noqa: BLE001
            print("lessons: %s" % e, file=sys.stderr)
        try:   # learn.py: 1-2 recipes from similar items that passed (the playbook), kept short so reading stays quick
            import learn
            learn.set_data(os.path.dirname(os.path.dirname(HIST)))
            rec = learn.recipes_text(item, project=a.project)
            if rec:
                extra.append(["## How similar items were done before (they passed; reuse what fits, the code may have changed)", rec, ""])
        except Exception:  # noqa: BLE001
            pass
    ctx, names, words = gather(a.project, item, extra, a.budget)
    with open(os.path.join(a.project, ".plan-context.md"), "w", encoding="utf-8") as fh:
        fh.write("# Item\n" + item + "\n\n" + ctx)
    if a.dry:
        print(json.dumps({"status": "dry", "chars": len(ctx), "names": names, "words": words}))
        return
    if a.mode == "split":
        return do_split(a, item, ctx, t0)
    last_step = ("run %s Done when: it passes" % a.check) if a.check else \
        "run the project's tests (one test file per command) Done when: they all pass"
    qt = " or use qtest.py" if os.path.exists(os.path.join(a.project, "qtest.py")) else ""
    prompt = PROMPT.replace("{minutes}", str(a.minutes)).replace("{last_step}", last_step).replace("{qtest}", qt)
    try:   # extra planner rules the user approved in the dashboard (daily self-review)
        import learn
        learn.set_data(os.path.dirname(os.path.dirname(HIST)))
        prompt += learn.planner_notes()
    except Exception:  # noqa: BLE001
        pass
    msgs = [{"role": "system", "content": prompt}, {"role": "user", "content": "TODO ITEM: " + item + "\n\n" + ctx}]
    status, why, text, ans = None, "", "", ""
    for attempt in range(2):
        try:
            ans = ask(a.url, msgs, a.model)
        except Exception as e:  # noqa: BLE001
            why = "the model did not answer: %s" % e
            break
        status, why, text = check_shape(ans, a.project, item)
        if status:
            break
        msgs += [{"role": "assistant", "content": ans},
                 {"role": "user", "content": "That does not follow the format: %s. Answer again in exactly one of the four forms." % why}]
    secs = round(time.time() - t0, 1)
    if status == "toobig":
        # A TOO BIG answer gets proper code-aware pieces from the split prompt instead of its own rough lines.
        st, pieces, w2 = split_pieces(a, item, ctx, "The planner judged it too big: " + text.splitlines()[0][:300])
        if st == "split":
            text = text.splitlines()[0] + "\n" + "\n".join("- " + p for p in pieces)
    steps = len(re.findall(r"(?m)^\s*\d+[.)]\s", text)) if status == "plan" else 0
    if status == "plan":
        text = text.strip() + "\n" + plan_sections(text, item)
    if status:
        with open(os.path.join(a.project, ".plan.md"), "w", encoding="utf-8") as fh:
            fh.write(text.strip() + "\n")
    print(json.dumps({"status": status or "fail", "steps": steps, "secs": secs, "why": why, "context_chars": len(ctx)}))


REVIEW_PROMPT = """You review a project against its goal checklist. You cannot run anything now: the loop already ran
the project check (if there is one) and gives you its output, the code map and the most relevant code. Judge each check honestly from that evidence.
A check PASSES only when the code clearly does it AND (where a test exists for it) that test passed. A check that is only
partly done, untested where a test is asked for, or that you cannot find in the code, is FAIL.

The verdict word starts the line: write FAIL 4: ..., never PASS 4: FAIL ...
Answer in exactly this form and nothing else:
PASS <number>: <evidence: file/function or test name, one short line>
FAIL <number>: <what is missing, one short line>
(one line for EVERY check number, in order)
NEXT:
- <file> :: <function or 'new function NAME' or 'new file'> :: <one small change> :: Check: <command> -> <expected output>
(3 to 6 NEXT lines: the next small TODO items that move the most important FAIL checks forward, in the order to do them.
Each one is ONE file, ONE small change and ONE check command. Prefer finishing a check that is nearly done. If a test
failed, the first NEXT item fixes it. If every check passes, write NEXT: with nothing after it.
Check commands run the project's own tests or check directly, e.g. python search_test.py -> SEARCH OK;
new behaviour gets a check in a new or extended test. A new file goes in the first part: <folder>/<name> :: new file.
Use ONLY this project's own files, folders and language (listed under PROJECT FILES): never invent a folder or package
that is not there, and never switch the project to another language.)
SUMMARY: <one line>"""


def read_goal(path):
    goal, checks, sec = [], [], ""
    for l in read(path).splitlines():
        if re.match(r"^#\s*Goal\s*$", l): sec = "goal"; continue
        if re.match(r"^##\s*Checklist", l): sec = "checks"; continue
        if l.startswith("#"): sec = ""; continue
        if sec == "goal" and l.strip(): goal.append(l.strip())
        m = re.match(r"^\s*- \[([ xX])\]\s*(.+)$", l)
        if sec == "checks" and m: checks.append([m.group(2).strip(), m.group(1) != " ", ""])
        m = re.match(r"^\s+> Review [^:]*:\s*(.*)$", l)
        if sec == "checks" and m and checks: checks[-1][2] = m.group(1)[:200]
    return " ".join(goal), checks


REVIEW_EXT = (".py", ".js", ".ts", ".gd", ".cs", ".html", ".css")
FENCE = {".py": "python", ".js": "javascript", ".ts": "typescript", ".gd": "gdscript", ".cs": "csharp", ".html": "html", ".css": "css"}


def project_listing(project):
    """The project's own files (so goal items never name another project's folders) and its main language."""
    rels = [os.path.relpath(p, project).replace("\\", "/") for p in project_files(project)]
    rels = [r for r in rels if not r.startswith(("_scratch", "lessons")) and os.path.basename(r) != "qtest.py"]
    src = [r for r in rels if r.endswith(REVIEW_EXT) and not re.search(r"(_test|_check|^test_|smoke_test)\w*\.py$", os.path.basename(r))]
    kinds = sorted({os.path.splitext(r)[1] for r in src})
    lang = ", ".join(FENCE.get(k, k) for k in kinds) or "not decided yet (no code)"
    return ("## PROJECT FILES (this project only: %s)\n%s\nThe code is written in: %s. NEXT items change these files, or add new\n"
            "files next to them in the same language." % (os.path.basename(project.rstrip("\\/")), "\n".join("- " + r for r in rels[:80]) or "(none yet)", lang))


def check_next_files(ans, project):
    """Rejects NEXT items that name a folder this project does not have, or switch the project to another language."""
    rels = [os.path.relpath(p, project).replace("\\", "/") for p in project_files(project)]
    dirs = {r.split("/")[0] for r in rels if "/" in r}
    src = [r for r in rels if r.endswith(REVIEW_EXT) and not re.search(r"(_test|_check|^test_)\w*\.py$", os.path.basename(r))
            and os.path.basename(r) not in ("qtest.py", "smoke_test.py")]
    langs = {os.path.splitext(r)[1] for r in src}
    langs |= {".js", ".css"} if ".html" in langs else set()
    bad = []
    for l in ans.splitlines():
        m = PIECE.match(l.strip())
        if not m:
            continue
        f = m.group(1).strip().strip("`").replace("\\", "/").lstrip("./")
        if os.path.exists(os.path.join(project, f)):
            continue
        base, ext = os.path.basename(f), os.path.splitext(f)[1]
        is_test = bool(re.search(r"(_test|_check|^test_)\w*\.py$", base))
        if "/" in f and f.split("/")[0] not in dirs and langs and not is_test:
            bad.append("%s (this project has no folder %s/)" % (f, f.split("/")[0]))
        elif langs and ext in REVIEW_EXT + (".rb", ".lua", ".java", ".cpp", ".c", ".rs", ".go", ".tsx", ".jsx") and ext not in langs and not is_test:
            bad.append("%s (the project is written in %s, not %s)" % (f, "/".join(sorted(langs)), ext))
    if bad:
        return None, "these NEXT files do not fit THIS project: %s. Use only its own files and language (see PROJECT FILES)" % "; ".join(bad[:4])
    return "review", ""


def check_review(ans, n):
    lines = [l.strip() for l in ans.strip().strip("`").splitlines()]
    got, nxt, in_next = {}, [], False
    for l in lines:
        if re.match(r"^NEXT:", l, re.I): in_next = True; continue
        if re.match(r"^SUMMARY:", l, re.I): in_next = False; continue
        if in_next and re.match(r"^[-*]\s+\S", l): nxt.append(l); continue
        m = re.match(r"^(PASS|FAIL)\s*#?(\d+)\s*[:.-]\s*(?:\**(PASS|FAIL)\b)?", l, re.I)
        if m and 1 <= int(m.group(2)) <= n: got[int(m.group(2))] = (m.group(3) or m.group(1)).upper()
    if len(got) < n:
        missing = [str(i) for i in range(1, n + 1) if i not in got]
        return None, "give one PASS/FAIL line for every check; missing: " + ", ".join(missing[:20])
    if "FAIL" in got.values() and not 3 <= len(nxt) <= 6:
        return None, "after NEXT: give 3 to 6 '- file :: function :: change :: Check: cmd -> output' lines (found %d)" % len(nxt)
    return "review", ""


def do_review(a, t0):
    goal, checks = read_goal(a.goal_file)
    if not checks:
        print(json.dumps({"status": "fail", "why": "no checks in GOAL.md"})); return
    # Earlier review notes are left out on purpose: they go stale as soon as the next item is done.
    listing = "\n".join("%d) %s" % (i + 1, c[0]) for i, c in enumerate(checks))
    results = read(a.check_file, 6000) if a.check_file else "(not run)"
    # The whole code (not the tests) when it fits, so every check is judged on the code as it is now.
    code, tests = [], []
    for path in project_files(a.project):
        r = os.path.relpath(path, a.project).replace("\\", "/")
        if r.endswith((".json", ".toml", ".cfg")) or r.startswith(("_scratch", "lessons")):
            continue
        src = read(path)
        if re.search(r"(_test|_check|\.test|\.spec|^test_)\w*\.\w+$", os.path.basename(r)):
            doc = [l for l in src.splitlines()[:12] if l.strip()][:4]
            tests.append("- %s: %s" % (r, " / ".join(x.strip().strip('"#') for x in doc)[:240]))
        else:
            code.append("### %s\n```%s\n%s\n```" % (r, os.path.splitext(r)[1].lstrip("."), src))
    # Top-level docs (README, CHANGELOG, ...): checks about them need their text, or the review keeps asking for files
    # that already exist.
    docs = []
    try:
        for e in sorted(os.scandir(a.project), key=lambda e: e.name.lower()):
            if e.is_file() and e.name.lower().endswith((".md", ".txt")) and e.name.upper() not in ("TODO.MD", "GOAL.MD") \
                    and not e.name.startswith(".") and not e.name.lower().startswith("todo-run"):
                docs.append("### %s\n```\n%s\n```" % (e.name, read(e.path)[:2500]))
    except OSError:
        pass
    ctx = ("## Check results (the loop just ran the project check)\n" + results + "\n\n## Test files\n" + "\n".join(tests) +
           ("\n\n## Project documents (they exist; first 2500 characters each)\n" + "\n\n".join(docs[:8]) if docs else "") +
           "\n\n## The code as it is now\n" + "\n\n".join(code))
    if len(ctx) > a.budget * 1.4:
        extra = [["## Check results (the loop just ran the project check)", results, ""], ["## Test files", "\n".join(tests), ""]]
        ctx, _, _ = gather(a.project, goal + "\n" + "\n".join(c[0] for c in checks), extra, a.budget)
    with open(os.path.join(a.project, ".plan-context.md"), "w", encoding="utf-8") as fh:
        fh.write("# Goal review\n" + listing + "\n\n" + ctx)
    msgs = [{"role": "system", "content": REVIEW_PROMPT},
            {"role": "user", "content": "GOAL: " + goal + "\n\nCHECKLIST:\n" + listing + "\n\n" + project_listing(a.project) + "\n\n" + ctx}]
    status, why, ans = None, "", ""
    for attempt in range(2):
        try:
            ans = ask(a.url, msgs, a.model, 3500)
        except Exception as e:  # noqa: BLE001
            why = "the model did not answer: %s" % e; break
        status, why = check_review(ans, len(checks))
        if status:
            status, why = check_next_files(ans, a.project)
        if os.environ.get("PLANNER_DEBUG"):
            sys.stderr.write("---- review answer %d (%s)\n%s\n" % (attempt + 1, why or status, ans))
        if status: break
        msgs += [{"role": "assistant", "content": ans}, {"role": "user", "content": "Fix this and answer again in the same form: " + why}]
    if status:
        # NEXT pieces become TODO-ready text, same wording as a code-aware split.
        out = []
        for l in ans.strip().strip("`").splitlines():
            v = re.match(r"^\s*(PASS|FAIL)\s*#?(\d+)\s*[:.-]\s*\**(PASS|FAIL)\b\**\s*[-—:]*\s*(.*)$", l, re.I)
            if v:
                l = "%s %s: %s" % (v.group(3).upper(), v.group(2), v.group(4))
            m = PIECE.match(l)
            if m:
                f, fn, what, chk = [x.strip().strip("`") for x in m.groups()]
                cmd, _, expect = chk.partition("->")
                l = "- In `%s` (%s): %s Check: `%s`%s" % (f, fn, what.rstrip(". ") + ".", cmd.strip().strip("`"), (" -> " + expect.strip().strip("`")) if expect else "")
            out.append(l)
        with open(os.path.join(a.project, ".goal-review.md"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(out).strip() + "\n")
    print(json.dumps({"status": status or "fail", "secs": round(time.time() - t0, 1), "why": why, "checks": len(checks)}))


def plan_sections(text, item):
    """Adds short headed sections under the plan (each rule under its own heading, so a small-active-parameter model
    does not drop rules): the interface contract (files and functions the steps name), standing code rules, and for
    bug fixes a reproduce-first rule."""
    contract = []
    for line in re.findall(r"(?m)^\s*\d+[.)]\s+(.+)$", text):
        line = re.split(r"(?i)done when:", line)[0]   # the check command is not part of the contract
        files = re.findall(r"`?([\w./\\-]+\.(?:py|gd|js|ts|tsx|cs|json|md|html|css|tscn))`?", line)
        funcs = re.findall(r"`?([A-Za-z_][\w.]*\([^)`]{0,60}\))`?", line)
        for f in files[:2]:
            if f.endswith(".md"):
                continue
            entry = f + (": " + ", ".join(dict.fromkeys(funcs[:3])) if funcs else "")
            if entry not in contract:
                contract.append(entry)
    out = []
    if contract:
        out += ["", "## Contract (the files and functions this plan changes; leave the rest alone unless a check needs it)"]
        out += ["- " + c for c in contract[:8]]
    out += ["", "## Code rules",
            "- Complete code only: no placeholders, TODO stubs, empty `pass` bodies or skipped methods. Everything you add works.",
            "- Keep state and logic separate from drawing or UI code: logic does not draw, drawing code does not change state."]
    if "debug" in features(item)["kinds"]:
        out += ["", "## Bug fix",
                "- Keep your reasoning brief. First reproduce the bug with ONE command and see it fail, then fix it, then run that same command again."]
    return "\n".join(out) + "\n"


def split_pieces(a, item, ctx, why):
    qt = " or using qtest.py" if os.path.exists(os.path.join(a.project, "qtest.py")) else ""
    msgs = [{"role": "system", "content": SPLIT_PROMPT.replace("{qtest}", qt)},
            {"role": "user", "content": "TODO ITEM TO BREAK DOWN: " + item + "\nWHY: " + (why or "-") + "\n\n" + ctx}]
    status, prob, pieces = None, "", []
    for attempt in range(3):
        try:
            ans = ask(a.url, msgs, a.model, 1100)
        except Exception as e:  # noqa: BLE001
            return None, [], "the model did not answer: %s" % e
        status, prob, pieces = check_split(ans, a.project, item)
        if os.environ.get("PLANNER_DEBUG"):
            sys.stderr.write("---- answer %d (%s)\n%s\n" % (attempt + 1, prob or status, ans))
        if status:
            break
        msgs += [{"role": "assistant", "content": ans},
                 {"role": "user", "content": "Fix this and answer again in the same line format: " + prob}]
    return status, pieces, prob


def do_split(a, item, ctx, t0):
    status, pieces, prob = split_pieces(a, item, ctx, a.why)
    out = os.path.join(a.project, ".split.md")
    if status == "split":
        with open(out, "w", encoding="utf-8") as fh:
            fh.write("".join("- " + p + "\n" for p in pieces))
    elif status == "needs":
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(pieces[0] + "\n")
    print(json.dumps({"status": status or "fail", "pieces": len(pieces) if status == "split" else 0,
                      "secs": round(time.time() - t0, 1), "why": prob}))


if __name__ == "__main__":
    main()
