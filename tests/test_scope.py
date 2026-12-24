"""The scope guard's rules and file handling: python tests/test_scope.py (works in its own temporary folder)."""
import json, os, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import scope as S  # noqa: E402

FAILS = []


def check(name, got, want=True):
    print("ok  " if got == want else "FAIL", name, "" if got == want else ": got %r, wanted %r" % (got, want))
    FAILS.extend([] if got == want else [name])


# 1. the rules
def k(item, *rows):
    return (S.judge(item, [(x + (False,))[:3] for x in rows]) or [None])[0]


I = "In `src/hud.js` (drawHud): add a clock. Check: `node --check src/zoo.js`"
check("named file only", k(I, ("src/hud.js", 200)), None)
check("wiring in two other files", k(I, ("src/hud.js", 50), ("src/main.js", 60), ("index.html", 20)), None)
check("three other files: 60 lines pass", k(I, ("a.js", 20), ("b.js", 20), ("c.js", 20)), None)
check("three other files: 61 lines stop", k(I, ("a.js", 20), ("b.js", 20), ("c.js", 21)), "files")
check("five other files, tiny edits", k(I, *[("src/%s.js" % c, 1) for c in "abcde"]), "files")
check("tests, documents, assets and built files do not count",
      k(I, ("tests/a.js", 300), ("test_b.py", 300), ("src/c.test.ts", 300), ("pkg/d_test.go", 300), ("src/FooTests.cs", 300),
        ("README.md", 400), ("logo.png", 0), ("dist/x.js", 900)), None)
check("a file that only sounds like a test does count", [S.free(f) for f in ("src/contest.py", "src/latest.js", "src/attestation.go")], [False] * 3)
T = "In `tests/look_test.py` (new file): check the start page."
check("test item: 150 lines of other code pass, 151 stop", (k(T, ("app.py", 150)), k(T, ("app.py", 151))), (None, "files"))
check("make a test pass: the fault can be anywhere", k("Make `tests/look_test.py` pass again", *[("src/%s.py" % c, 60) for c in "abcd"]), None)
check("item that names no code file: wide work passes", k("Make it feel better on a phone", *[("src/%s.js" % c, 40) for c in "abcdefghi"]), None)
check("... but not ten files", k("Make it feel better", *[("src/%s.js" % c, 4) for c in "abcdefghij"]), "files")
check("600 lines pass, 601 stop, new files do not count",
      (k(I, ("src/hud.js", 600)), k(I, ("src/hud.js", 601)), k(I, ("src/hud.js", 601, True))), (None, "size", None))
check("an item that asks to move code may be big", k("Move the helpers out of `src/hud.js`", ("src/hud.js", 1500)), None)
check("files named by star, module or class name", (S.named("all `src/city_*.js` files", "src/city_props.js"),
      S.named("the city_props module", "src/city_props.js"), S.named("fix PlayerController", "Assets/PlayerController.cs"),
      S.named("in App.tsx", "src/App.tsx")), (True,) * 4)
check("files that only look named", (S.named("the main idea", "src/main.js"), S.named("see xhud.js", "src/hud.js"),
      S.named("in src/x.c", "src/x.cpp")), (False,) * 3)

# 2. a real git project: what is found, put back and left alone
with tempfile.TemporaryDirectory(prefix="scope test ", ignore_cleanup_errors=True) as D:
    P, ST, IT = os.path.join(D, "My App"), os.path.join(D, "s.json"), os.path.join(D, "i.txt")

    def git(*a):
        return subprocess.run(["git", "-C", P, *a], capture_output=True, text=True, check=True).stdout

    def put(f, t):
        os.makedirs(os.path.dirname(os.path.join(P, f)), exist_ok=True)
        with open(os.path.join(P, f), "w", encoding="utf-8", newline="") as h:
            h.write(t)

    def rd(f):
        with open(os.path.join(P, f), encoding="utf-8", newline="") as h:
            return h.read()

    def index():
        with open(os.path.join(P, ".git", "index"), "rb") as h:
            return h.read()

    def run(c, *m):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "scope.py"), c, "--project", P, "--state", ST, *m], capture_output=True, text=True)
        return json.loads(r.stdout)

    L = "".join("line %d \u00e9\r\n" % i for i in range(50))
    for f in "abcde":
        put("src/%s.js" % f, L)
    item = "In `src/hud.js`: add a clock"
    put("TODO.md", "- [ ] %s\n  also fine: src/e.js\n  > Blocked: needs also src/a.js, src/b.js\n- [ ] other in src/c.js\n" % item)
    git("init", "-q"); git("config", "core.autocrlf", "true"); git("config", "user.email", "test@example.com"); git("config", "user.name", "test")
    git("add", "-A"); git("commit", "-qm", "base")
    with open(IT, "w", encoding="utf-8") as h:
        h.write(item + "\n")
    put("src/a.js", L + "kept from the last try\r\n")
    before = index()
    check("start", run("start", "--item-file", IT)["status"], "ok")
    with open(ST, encoding="utf-8") as h:
        s = json.load(h)["text"]
    check("your note widens the item, the model's Blocked line and the next item do not", ("src/e.js" in s, "src/a.js" in s, "src/c.js" in s), (True, False, False))
    check("nothing changed: ok, and git's index is left alone", (run("check")["status"], index() == before), ("ok", True))
    put("src/hud.js", "new\n"); put("src/e.js", "all new\n"); put("src/zz.js", "x\n" * 5)
    for f in "abc":
        put("src/%s.js" % f, rd("src/%s.js" % f).replace("line 1", "LINE 1"))
    r = run("check")
    check("stray files are found", (r["status"], sorted(r.get("files", []))), ("stop", ["src/a.js", "src/b.js", "src/c.js", "src/zz.js"]))
    b = run("putback", "--dest", os.path.join(D, "out"))
    check("put back", (b["status"], len(b.get("back", []))), ("ok", 4))
    check("as the try found them, and the new stray file is gone",
          (rd("src/a.js") == L + "kept from the last try\r\n", rd("src/b.js") == L, os.path.exists(os.path.join(P, "src", "zz.js"))), (True, True, False))
    check("the item's own file and the allowed one stay", (rd("src/hud.js"), rd("src/e.js")), ("new\n", "all new\n"))
    with open(b["patch"], encoding="utf-8") as h:
        patch = h.read()
    check("the patch holds everything", all(x in patch for x in ("src/zz.js", "LINE 1", "src/c.js")))
    for f in "bcd":
        put("src/%s.js" % f, L.replace("line", "somebody else"))
    git("add", "src/b.js", "src/c.js", "src/d.js"); git("commit", "-qm", "other work")
    check("work committed by somebody else is not blamed", run("check")["status"], "ok")
    os.remove(ST)
    check("no start: an error, no crash", run("check")["status"], "error")

print("\nSCOPE TEST " + ("PASSED" if not FAILS else "FAILED: " + ", ".join(FAILS)))
sys.exit(1 if FAILS else 0)
