"""Deleting a project and bringing it back: python tests/test_projects.py (works in its own temporary folder)."""
import os, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "dashboard"))
import projectbin as B  # noqa: E402

FAILS = []


def check(name, got, want=True):
    print("ok  " if got == want else "FAIL", name, "" if got == want else ": got %r, wanted %r" % (got, want))
    FAILS.extend([] if got == want else [name])


with tempfile.TemporaryDirectory(prefix="projects test ", ignore_cleanup_errors=True) as D:
    R = os.path.join(D, "Projects")
    cfg = {"projects_root": R}

    def make(name, base=R):
        p = os.path.join(base, name)
        os.makedirs(os.path.join(p, "src"))
        with open(os.path.join(p, "TODO.md"), "w") as h:
            h.write("- [ ] " + name)
        return p

    a, b, out = make("Alpha"), make("Beta"), make("Outside", D)
    known = [a, b, out]
    check("the loop's project is refused", B.delete(cfg, a, known, loop=a)[0], False)
    check("a project that is next in line is refused", B.delete(cfg, a, known, busy=[a])[0], False)
    check("a folder outside projects_root is refused", B.delete(cfg, out, known)[0], False)
    check("a folder that is not in the list is refused", B.delete(cfg, os.path.join(R, "Beta", "src"), known)[0], False)
    check("no projects_root: refused", B.delete({"projects_root": ""}, a, known)[0], False)
    check("nothing was moved by that", (os.path.isdir(a), os.path.isdir(out), B.view(cfg)), (True, True, []))
    ok, msg, bid = B.delete(cfg, a, known)
    check("delete moves the whole folder", (ok, os.path.exists(a), os.path.isfile(os.path.join(R, "_deleted", bid, "TODO.md"))), (True, False, True))
    time.sleep(0.5)
    check("it is listed with its size", [(x["name"], bool(x["size"])) for x in B.view(cfg)], [("Alpha", True)])
    make("Alpha")
    ok, msg, back = B.restore(cfg, bid)
    check("restore keeps a new project with the same name", (ok, os.path.basename(back), os.path.isdir(a)), (True, "Alpha (2)", True))
    bid = B.delete(cfg, b, known)[2]
    check("remove for good needs the right name", (B.purge(cfg, bid, "Bet")[0], len(B.view(cfg))), (False, 1))
    check("paths are not accepted", [B.purge(cfg, x, "Alpha")[0] for x in ("..", "../Alpha", R, "", None)] + [B.restore(cfg, "..")[0]], [False] * 6)
    check("remove for good", (B.purge(cfg, bid, "beta")[0], B.view(cfg)), (True, []))
    check("the other projects are still there", sorted(os.listdir(R)), ["Alpha", "Alpha (2)", "_deleted"])

print("\nPROJECTS TEST " + ("PASSED" if not FAILS else "FAILED: " + ", ".join(FAILS)))
sys.exit(1 if FAILS else 0)
