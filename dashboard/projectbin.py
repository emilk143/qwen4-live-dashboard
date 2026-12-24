"""Deleting a project from the Projects tab. Nothing is erased at first: the whole folder moves to <projects_root>/_deleted
(a rename on the same drive, so it is instant and complete or not done at all) and can be brought back. Only "Remove for
good" on a deleted project frees the disk space."""
import json
import os
import re
import shutil
import stat
import sys
import threading
import time

try:
    import psutil
except ImportError:
    psutil = None

BIN = "_deleted"      # list_projects and the loop skip folders that start with _
_lock = threading.RLock()


def _root(cfg):
    r = cfg.get("projects_root") or ""
    return os.path.normpath(r) if r and os.path.isdir(r) else ""


def _same(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _link(path):
    try:      # a junction is a reparse point; os.path.isjunction needs Python 3.12
        return os.path.islink(path) or bool(getattr(os.lstat(path), "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1))
    except OSError:
        return False


def _index(cfg):
    return os.path.join(_root(cfg), BIN, "deleted.json")


def _read(cfg):
    try:
        with open(_index(cfg), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(cfg, d):
    f = _index(cfg)
    with open(f + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(d, fh, indent=1)
    os.replace(f + ".tmp", f)


def _users(path):
    """Names of programs started for this project (the loop, its tests, a running game)."""
    if not psutil:
        return []
    want = re.compile(re.escape(os.path.normcase(os.path.normpath(path))) + r"(?=[\\/\"']|\s+-|\s*$)")
    out = set()
    for p in psutil.process_iter(["pid", "name"]):
        name = p.info["name"] or ""
        if p.info["pid"] == os.getpid() or name.lower() == "explorer.exe":
            continue
        try:
            if any(want.search(os.path.normcase(a.replace("/", os.sep))) for a in p.cmdline()):
                out.add(name)
        except Exception:  # noqa: BLE001  (ended meanwhile, or not ours to look at)
            continue
    return sorted(out)


def _free(folder, name):
    """name, or "name (2)" when that is taken in folder."""
    n, i = name, 2
    while os.path.lexists(os.path.join(folder, n)):
        n, i = "%s (%d)" % (name, i), i + 1
    return n


def _size(cfg, bid):
    """Adds the folder's size to the list, in the background (big projects take a while)."""
    total = 0
    for base, dirs, files in os.walk(os.path.join(_root(cfg), BIN, bid)):
        dirs[:] = [d for d in dirs if not _link(os.path.join(base, d))]
        for f in files:
            try:
                total += os.lstat(os.path.join(base, f)).st_size
            except OSError:
                pass
    with _lock:
        d = _read(cfg)
        if bid in d:
            d[bid]["size"] = total
            _write(cfg, d)


def why_not(cfg, path, known, loop=None, busy=()):
    """Why this project cannot be deleted right now, or ""."""
    root, path = _root(cfg), os.path.normpath(path or "")
    name = os.path.basename(path)
    if not root or not os.path.isabs(path) or os.path.normcase(path) not in [os.path.normcase(os.path.normpath(k)) for k in known]:
        return "That project is not in the list."
    if not _same(os.path.dirname(path), root) or name.startswith(("_", ".")):
        return "Only projects in %s can be deleted here." % root
    if not os.path.isdir(path):
        return "That project's folder is not there any more."
    if _link(path):
        return "%s is a link to a folder somewhere else, so it is left alone." % name
    if loop and _same(loop, path):
        return "The TODO loop is working on %s. Stop the loop first." % name
    if any(b and _same(b, path) for b in busy):
        return "%s is next in line for the TODO loop. Let that finish or cancel it first." % name
    return ""


def delete(cfg, path, known, loop=None, busy=()):
    """Moves the project to the deleted ones. Returns (ok, message, id)."""
    with _lock:
        why = why_not(cfg, path, known, loop, busy)
        if why:
            return False, why, None
        path = os.path.normpath(path)
        name = os.path.basename(path)
        users = _users(path)
        if users:
            return False, "%s is still in use by %s. Close that first." % (name, ", ".join(users[:3])), None
        folder = os.path.join(_root(cfg), BIN)
        if _link(folder):
            return False, "%s is a link, so nothing was moved." % folder, None
        os.makedirs(folder, exist_ok=True)
        bid = _free(folder, name)
        try:
            os.rename(path, os.path.join(folder, bid))      # never a copy: all of it moves, or nothing
        except OSError:
            return False, "%s is still in use by another program (a running game, an open file or a terminal in its folder). Close it and try again. Nothing was changed." % name, None
        d = _read(cfg)
        d[bid] = {"name": name, "t": time.time()}
        try:
            _write(cfg, d)
        except OSError:
            pass      # the list then shows the folder with its own name
    threading.Thread(target=_size, args=(cfg, bid), daemon=True).start()
    return True, "Deleted %s. You can bring it back under Recently deleted." % name, bid


def _entry(cfg, bid):
    folder = os.path.join(_root(cfg), BIN)
    if not _root(cfg) or not bid or not isinstance(bid, str) or not os.path.isdir(folder) or _link(folder) or bid not in os.listdir(folder):
        return None      # only a name that is really in the folder: no paths, no ".."
    f = os.path.join(folder, bid)
    return f if os.path.isdir(f) and not _link(f) else None


def restore(cfg, bid):
    """Puts a deleted project back. Returns (ok, message, path)."""
    with _lock:
        f = _entry(cfg, bid)
        if not f:
            return False, "That deleted project is not there any more.", None
        d = _read(cfg)
        name = (d.get(bid) or {}).get("name") or bid
        if os.path.basename(name) != name or name.startswith(("_", ".")):
            name = bid
        back = _free(_root(cfg), name)
        try:
            os.rename(f, os.path.join(_root(cfg), back))
        except OSError:
            return False, "%s is in use by another program. Close it and try again." % name, None
        d.pop(bid, None)
        _write(cfg, d)
        return True, "%s is back%s." % (name, "" if back == name else ', as "%s" because the old name is taken' % back), os.path.join(_root(cfg), back)


def purge(cfg, bid, typed):
    """Erases a deleted project for good. The user types its name to confirm."""
    with _lock:
        f = _entry(cfg, bid)
        if not f:
            return False, "That deleted project is not there any more."
        name = (_read(cfg).get(bid) or {}).get("name") or bid
        if (typed or "").strip().lower() != name.lower():
            return False, "The name did not match, so nothing was removed."

        def again(fn, p, _exc):      # git marks its files read-only
            os.chmod(p, stat.S_IWRITE)
            fn(p)
        try:
            shutil.rmtree(f, **{"onexc" if sys.version_info >= (3, 12) else "onerror": again})      # does not follow links or junctions
        except OSError:
            return False, "Part of %s could not be removed because it is in use. Close it and try again." % name
        d = _read(cfg)
        d.pop(bid, None)
        _write(cfg, d)
        return True, "%s was removed for good." % name


def view(cfg):
    folder = os.path.join(_root(cfg), BIN)
    if not _root(cfg) or not os.path.isdir(folder) or _link(folder):
        return []
    d, out = _read(cfg), []
    for e in os.scandir(folder):
        if e.is_dir(follow_symlinks=False) and not _link(e.path):
            x = d.get(e.name) or {}
            out.append({"id": e.name, "name": x.get("name") or e.name, "t": x.get("t"), "size": x.get("size")})
    return sorted(out, key=lambda x: x["t"] or 0, reverse=True)
