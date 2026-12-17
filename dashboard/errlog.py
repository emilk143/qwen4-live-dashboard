"""Error log for Qwen Live: errors that the dashboard used to swallow are written to
dashboard-errors.log (kept under 1 MB, one older file kept), and counted so the Control tab can show a badge."""
import os
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "dashboard-errors.log")
_lock = threading.Lock()
STATE = {"count": 0, "last": None, "seen": 0, "recent": []}
_last_key = {}


def errlog(where, e=None):
    """Writes one error. The same error from the same place is written and counted at most once every 10 minutes."""
    try:
        msg = e if isinstance(e, str) else ("%s: %s" % (type(e).__name__, e) if e is not None else "error")
        key = (where, msg[:120])
        now = time.time()
        with _lock:
            if now - _last_key.get(key, 0) < 600:
                return                       # the same problem again within 10 minutes: not counted twice
            _last_key[key] = now
            STATE["count"] += 1
            STATE["last"] = now
            STATE["recent"] = (STATE["recent"] + [{"t": time.strftime("%H:%M:%S"), "where": where, "msg": msg[:300]}])[-20:]
            tb = "".join(traceback.format_exception(type(e), e, e.__traceback__)) if isinstance(e, BaseException) else ""
            if os.path.exists(PATH) and os.path.getsize(PATH) > 1024 * 1024:
                os.replace(PATH, PATH + ".old")
            with open(PATH, "a", encoding="utf-8") as fh:
                fh.write("[%s] %s: %s\n%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), where, msg, tb.rstrip()))
    except Exception:  # noqa: BLE001  the error log must never break the dashboard
        pass


def view():
    return {"count": STATE["count"] - STATE["seen"], "total": STATE["count"], "recent": STATE["recent"][-8:],
            "path": PATH}


def mark_seen():
    STATE["seen"] = STATE["count"]


def install_hooks():
    """Errors in background threads are logged instead of only printed to the dashboard window."""
    def hook(args):
        errlog("thread %s" % (args.thread.name if args.thread else "?"), args.exc_value)
    threading.excepthook = hook
