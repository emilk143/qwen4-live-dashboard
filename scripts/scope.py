"""Scope guard: has this try wandered far outside its item? One JSON line per call, used by run-todo.ps1.

  python scope.py start   --project P --state S --item-file I     remember the files as they are when the try starts
  python scope.py check   --project P --state S                   {"status": "ok"} or {"status": "stop", "kind": "files|size", "why", "files"}
  python scope.py putback --project P --state S --dest D          save the changes in the stray files to D, then put those files back

Allowed: every file the item or its notes name, tests, documents and assets. A few lines of wiring in one or two other files are
normal work and pass. The limits were set on 908 finished items (mostly JavaScript games): none of those would have been stopped.
"""
import argparse, fnmatch, json, os, re, subprocess, sys, tempfile
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CODE = tuple("." + e for e in ("js mjs cjs jsx ts tsx vue svelte py gd cs java kt swift go rs c h cc cpp hpp m php rb lua dart scala sh ps1 bat sql "
                              "html css scss tscn shader gdshader glsl hlsl").split())
FILES, LINES = 3, 60     # this many unnamed code files with more than this many changed lines together (finished items: never)
MANY = 5                 # or this many unnamed code files, however small the changes
TESTONLY = 150           # an item that only names tests: lines changed in unnamed code (finished items: 91 at most)
OPEN = 10                # an item that names no code file, or asks to make a test pass: only this many files count as wandering
SIZE = 600               # changed lines in files that existed already, unless the item asks to move, extend or rewrite (finished items: 544 at most)
FILE = r"[\w*./\\-]*[\w*]\.(?:%s)\b" % "|".join(sorted((e[1:] for e in CODE), key=len, reverse=True))
TEST = r"(^|/)(tests?|__tests__|specs?|testhooks)/|(^|/)(test_[^/]*|conftest\.py|[^/]*([._-]test|[._-]spec|Tests?)\.\w+)$"


def git(p, *a, env=None, raw=False):
    r = subprocess.run(["git", "-C", p, "-c", "core.quotepath=false", *a], capture_output=True, timeout=90, creationflags=NOWIN, env=env)
    if r.returncode: raise RuntimeError("git %s: %s" % (a[0], r.stderr.decode("utf-8", "replace")[:200]))
    return r.stdout if raw else r.stdout.decode("utf-8", "replace")


def snap(p):
    """The files as they are now as a git tree, without touching the project's own index."""
    fd, ix = tempfile.mkstemp(prefix="scope-"); os.close(fd)
    try:
        real = os.path.join(p, git(p, "rev-parse", "--git-path", "index").strip())
        with open(real, "rb") as a, open(ix, "wb") as b: b.write(a.read())
        env = {**os.environ, "GIT_INDEX_FILE": ix}
        git(p, "add", "-A", env=env)
        return git(p, "write-tree", env=env).strip()
    finally:
        for f in (ix, ix + ".lock"):
            if os.path.exists(f): os.remove(f)


def notes(p, item):
    """The notes under the item. What the loop or the model wrote there does not widen the item."""
    try: L = open(os.path.join(p, "TODO.md"), encoding="utf-8-sig", errors="replace").read().splitlines()
    except OSError: return ""
    out = []
    for i, l in enumerate(L):
        if not re.match(r"\s*- \[.\] ", l) or l.split("] ", 1)[1].strip()[:80] != item.strip()[:80]: continue
        for n in L[i + 1:]:
            if not n.startswith((" ", "\t")) or re.match(r"\s*- \[.\] ", n): break
            if not re.match(r"\s*>?\s*(Blocked|Loop|Needs you)\b", n): out.append(n.strip())
        break
    return "\n".join(out)


def free(f):
    return not f.lower().endswith(CODE) or re.search(TEST, f) is not None \
        or re.search(r"(^|/)(build|dist|out|target|node_modules|vendor|third_party|addons|\.[^/]+)/|\.min\.\w+$|bundle\.\w+$", f.lower()) is not None


def named(text, f):
    base = os.path.basename(f).lower()
    for m in re.findall(FILE, text, re.I):
        m = m.replace("\\", "/").lower().split("/")[-1]
        if m == base or "*" in m and fnmatch.fnmatch(base, m): return True
    stem = os.path.splitext(os.path.basename(f))[0]       # a module called by its name: `city_streets`, `CityStreets` (a plain word like "main" is no name)
    return re.search(r"_|[a-z][A-Z]", stem) is not None and re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(stem), text, re.I) is not None


def judge(text, rows):
    """rows: (file, changed lines, is new). None, or (kind, why, stray files)."""
    out = [(f, n) for f, n, _ in rows if not free(f) and not named(text, f)]
    lines, names = sum(n for _, n in out), [f for f, _ in sorted(out, key=lambda r: -r[1])]
    show = ", ".join(names[:6]) + (" and %d more" % (len(names) - 6) if len(names) > 6 else "")
    goal = re.split(r"\bCheck:", text)[0]
    own = [m.replace("\\", "/") for m in re.findall(FILE, goal, re.I)]
    main = [m for m in own if not re.search(TEST, m)]
    if not main and re.search(r"(?i)\b(pass|passes|repair|fix|green)\b", goal):      # "make tests/x pass": the fault can be anywhere
        if len(out) >= OPEN: return "files", "it changed %d code files (%s)" % (len(out), show), names
    elif own and (len(out) >= MANY or len(out) >= FILES and lines > LINES):
        return "files", "it changed %d code files the item does not name, %d lines (%s)" % (len(out), lines, show), names
    elif not own:
        if len(out) >= OPEN: return "files", "it changed %d code files (%s)" % (len(out), show), names
    elif not main and lines > TESTONLY:
        return "files", "the item is about a test, but it changed %d lines of code the item does not name (%s)" % (lines, show), names
    size = sum(n for f, n, new in rows if not new and not free(f))
    if size > SIZE and not re.search(r"(?i)\b(mov(e|ing)|extend|rewrit\w+|rewrite|refactor\w*|renam\w+|split)\b", goal):
        return "size", "it changed %d lines of existing code, far more than this item asks for" % size, []
    return None


def changed(p, st):
    now = snap(p)
    head = git(p, "rev-parse", "HEAD").strip()
    other = set(git(p, "diff", "--name-only", st["head"], head).splitlines()) if head != st["head"] else set()   # saved by somebody else meanwhile
    new = set(git(p, "diff", "--name-only", "--no-renames", "--diff-filter=A", st["tree"], now).splitlines())
    rows = []
    for l in git(p, "diff", "--numstat", "--no-renames", st["tree"], now).splitlines():
        a, b, f = l.split("\t", 2)
        if f not in other: rows.append((f, 0 if a == "-" else int(a) + int(b), f in new))
    return rows, now


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["start", "check", "putback"]); ap.add_argument("--project", required=True)
    ap.add_argument("--state", required=True); ap.add_argument("--item-file", default=""); ap.add_argument("--dest", default=""); a = ap.parse_args()
    if a.cmd == "start":
        if os.path.exists(a.state): os.remove(a.state)
        item = open(a.item_file, encoding="utf-8-sig", errors="replace").read()
        st = {"tree": snap(a.project), "head": git(a.project, "rev-parse", "HEAD").strip(), "text": item + "\n" + notes(a.project, item.splitlines()[0] if item.strip() else "")}
        with open(a.state, "w", encoding="utf-8") as f: json.dump(st, f, ensure_ascii=False)
        return {"status": "ok"}
    st = json.load(open(a.state, encoding="utf-8"))
    rows, now = changed(a.project, st); r = judge(st["text"], rows)
    if a.cmd == "check": return {"status": "stop", "kind": r[0], "why": r[1], "files": r[2]} if r else {"status": "ok", "files": len(rows)}
    if not r or r[0] != "files": return {"status": "ok", "back": []}
    os.makedirs(a.dest, exist_ok=True)
    with open(os.path.join(a.dest, "out-of-scope.patch"), "wb") as f: f.write(git(a.project, "diff", "--binary", "--no-renames", st["tree"], now, "--", *r[2], raw=True))
    new = {f for f, _, n in rows if n}
    old = [f for f in r[2] if f not in new]
    if old: git(a.project, "restore", "--source=" + st["tree"], "--worktree", "--", *old)
    for f in r[2]:
        if f in new and os.path.exists(os.path.join(a.project, f)): os.remove(os.path.join(a.project, f))      # its text is in the patch
    return {"status": "ok", "back": r[2], "patch": os.path.join(a.dest, "out-of-scope.patch")}


if __name__ == "__main__":
    try: print(json.dumps(main()))
    except Exception as e:      # noqa: BLE001  the guard never stops the loop
        print(json.dumps({"status": "error", "why": str(e)[:300]}))
