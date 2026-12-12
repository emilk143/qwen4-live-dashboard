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

Rules: say ALREADY DONE only if the context shows the feature really exists. Say TOO BIG only if it needs several different
features or more than 3 files. For new tests copy the closest existing test{qtest}. Each command must finish in
under 30 seconds (one test file per command). Keep each step to one or two sentences."""


def ask(url, msgs, model="", max_tokens=900):
    b = {"messages": msgs, "max_tokens": max_tokens, "temperature": 0.2, "top_p": 0.8, "stream": False,
         "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False}}
    if model:
        b["model"] = model
    headers = {"Content-Type": "application/json"}
    if os.environ.get("QWEN_API_KEY"):
        headers["Authorization"] = "Bearer " + os.environ["QWEN_API_KEY"]
    req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", data=json.dumps(b).encode("utf-8"), headers=headers)
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read().decode("utf-8"))
    out = (d.get("choices") or [{}])[0].get("message", {}).get("content") or ""
    return re.sub(r"(?s)<think>.*?</think>", "", out).strip()


def check_shape(ans, project):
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
        for f in re.findall(r"\b[\w/\\-]+\.(?:py|js|ts|html|json|gd|cs)\b", s):
            if not os.path.exists(os.path.join(project, f)) and not re.search(r"\bnew\b|creat|copy|add a|write a", s, re.I):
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
    a = ap.parse_args()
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
    ctx, names, words = gather(a.project, item, extra, a.budget)
    with open(os.path.join(a.project, ".plan-context.md"), "w", encoding="utf-8") as fh:
        fh.write("# Item\n" + item + "\n\n" + ctx)
    if a.dry:
        print(json.dumps({"status": "dry", "chars": len(ctx), "names": names, "words": words}))
        return
    last_step = ("run %s Done when: it passes" % a.check) if a.check else \
        "run the project's tests (one test file per command) Done when: they all pass"
    qt = " or use qtest.py" if os.path.exists(os.path.join(a.project, "qtest.py")) else ""
    prompt = PROMPT.replace("{minutes}", str(a.minutes)).replace("{last_step}", last_step).replace("{qtest}", qt)
    msgs = [{"role": "system", "content": prompt}, {"role": "user", "content": "TODO ITEM: " + item + "\n\n" + ctx}]
    status, why, text, ans = None, "", "", ""
    for attempt in range(2):
        try:
            ans = ask(a.url, msgs, a.model)
        except Exception as e:  # noqa: BLE001
            why = "the model did not answer: %s" % e
            break
        status, why, text = check_shape(ans, a.project)
        if status:
            break
        msgs += [{"role": "assistant", "content": ans},
                 {"role": "user", "content": "That does not follow the format: %s. Answer again in exactly one of the four forms." % why}]
    secs = round(time.time() - t0, 1)
    steps = len(re.findall(r"(?m)^\s*\d+[.)]\s", text)) if status == "plan" else 0
    if status:
        with open(os.path.join(a.project, ".plan.md"), "w", encoding="utf-8") as fh:
            fh.write(text.strip() + "\n")
    print(json.dumps({"status": status or "fail", "steps": steps, "secs": secs, "why": why, "context_chars": len(ctx)}))


if __name__ == "__main__":
    main()
