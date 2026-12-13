"""ComfyUI on demand, for the TODO loop (run-todo.ps1). Prints one JSON line.

    python comfy_ctl.py can-start     # is ComfyUI set up, and does the model server leave it a graphics card?
    python comfy_ctl.py start         # start it (if allowed) and wait until it answers (up to 3 minutes)
    python comfy_ctl.py jobs          # ids of the jobs queued or running now
    python comfy_ctl.py drop ID ...   # remove these queued jobs and stop the running one if it is among them
    python comfy_ctl.py stop          # close it if it has no jobs (only ComfyUI's own main.py processes)

Uses the same settings as the dashboard (config.json "comfyui"). It never starts ComfyUI while the model server runs in
a mode that needs ComfyUI's graphics card (a launcher with "comfyui": "stop", or a server spread over all GPUs).
"""
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dashboard"))
import comfy  # noqa: E402
import control  # noqa: E402


def _get(path):
    with urllib.request.urlopen(comfy.url() + path, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def _post(path, body):
    req = urllib.request.Request(comfy.url() + path, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    urllib.request.urlopen(req, timeout=20).read()


def jobs():
    try:
        q = _get("/queue")
    except Exception:  # noqa: BLE001
        return None
    run = [str(j[1]) for j in q.get("queue_running") or [] if len(j) > 1]
    pend = [str(j[1]) for j in q.get("queue_pending") or [] if len(j) > 1]
    return {"running": run, "pending": pend}


def can_start():
    if not comfy.path():
        return False, "ComfyUI is not set up (Setup tab)."
    cur = control.last_launcher()
    if cur:
        l = next((x for x in control.launchers() if x["id"] == cur.get("id")), None)
        if l and l.get("comfyui") == "stop":
            return False, "the model server runs in %s, which uses ComfyUI's graphics card" % l["label"]
    else:
        cmd = control.server_cmdline()
        dev = ""
        for flag in ("-dev", "--device"):
            if flag in cmd and cmd.index(flag) + 1 < len(cmd):
                dev = cmd[cmd.index(flag) + 1]
        if "," in dev:
            return False, "the model server is spread over all graphics cards"
    return True, ""


def main():
    act = sys.argv[1] if len(sys.argv) > 1 else "can-start"
    out = {"up": bool(comfy.status().get("up"))}
    if act in ("can-start", "start"):
        ok, why = can_start()
        out.update(ok=ok or out["up"], why=why)
        if act == "start" and ok and not out["up"]:
            ok2, msg = comfy.start()
            out.update(ok=ok2 and comfy.wait_up(180), why=msg)
            out["up"] = bool(comfy.status().get("up"))
    elif act == "jobs":
        j = jobs()
        out["ids"] = (j["running"] + j["pending"]) if j else []
    elif act == "drop":
        ids, j = set(sys.argv[2:]), jobs()
        if j:
            pend = [i for i in j["pending"] if i in ids]
            run = [i for i in j["running"] if i in ids]
            try:
                if pend:
                    _post("/queue", {"delete": pend})
                if run:
                    _post("/interrupt", {})
            except Exception as e:  # noqa: BLE001
                out["why"] = str(e)[:200]
            out["dropped"] = len(pend) + len(run)
    elif act == "stop":
        j = jobs()
        if j and (j["running"] or j["pending"]):
            out.update(stopped=False, why="it still has jobs")
        elif out["up"]:
            ok, msg = comfy.stop()
            out.update(stopped=ok, why=msg)
        else:
            out.update(stopped=False, why="not running")
    print(json.dumps(out))


if __name__ == "__main__":
    main()
