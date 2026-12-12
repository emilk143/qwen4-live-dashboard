"""Progress pictures: one picture per passing item, kept for the whole project, plus a timelapse.

  data/progress/<project-slug>/progress.json   [{id, t, head, item, file, frames, source}]
  data/progress/<project-slug>/<id>.png        the chosen picture for that point
  data/progress/<project-slug>/timelapse.mp4 / timelapse.gif
"""
import json
import os
import shutil
import subprocess
import threading
import time

import settings

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(settings.DATA, "progress")
NOWIN, IDLE = 0x08000000, 0x00000040
_lock = threading.Lock()
_jobs = {}   # slug -> {"running": bool, "msg": str}


def _dir(slug):
    d = os.path.join(ROOT, slug)
    os.makedirs(d, exist_ok=True)
    return d


def entries(slug):
    try:
        with open(os.path.join(ROOT, slug, "progress.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _save(slug, items):
    p = os.path.join(_dir(slug), "progress.json")
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(items, f, indent=1)
    os.replace(p + ".tmp", p)


def best_frame(paths):
    """The most detailed picture (largest PNG) is usually the most telling one: a menu or gameplay, not a blank screen."""
    paths = [p for p in paths if os.path.exists(p)]
    return max(paths, key=os.path.getsize) if paths else None


def record(slug, snap_id, frame_paths, item, head, t=None, source="passed item"):
    best = best_frame(frame_paths)
    if not best:
        return None
    with _lock:
        items = entries(slug)
        if any(e["id"] == snap_id for e in items):
            return None
        d = _dir(slug)
        shutil.copy2(best, os.path.join(d, snap_id + ".png"))
        e = {"id": snap_id, "t": t or time.time(), "head": head or "", "item": item or "", "file": snap_id + ".png",
             "source": source}
        items.append(e)
        items.sort(key=lambda x: x["t"])
        _save(slug, items)
        return e


def remove(slug, snap_id):
    with _lock:
        items = entries(slug)
        keep = [e for e in items if e["id"] != snap_id]
        if len(keep) == len(items):
            return False
        try:
            os.remove(os.path.join(ROOT, slug, snap_id + ".png"))
        except OSError:
            pass
        _save(slug, keep)
        return True


def backfill(slug, snap_root, subject_of):
    """Adds pictures from earlier dashboard renders (made before this feature) once, so the timeline is not empty."""
    base = os.path.join(snap_root, slug)
    if not os.path.isdir(base) or entries(slug):
        return 0
    n, seen = 0, set()
    for d in sorted(os.listdir(base)):
        try:
            with open(os.path.join(base, d, "info.json"), encoding="utf-8") as f:
                info = json.load(f)
        except (OSError, ValueError):
            continue
        head = info.get("head") or ""
        if not info.get("frames") or head in seen:
            continue
        seen.add(head)
        t = time.mktime(time.strptime(d, "%Y%m%d-%H%M%S"))
        if record(slug, d, [os.path.join(base, d, f) for f in info["frames"]], subject_of(head), head, t, "earlier render"):
            n += 1
    return n


def ffmpeg():
    p = shutil.which("ffmpeg")
    if p:
        return p
    root = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    if os.path.isdir(root):
        for dp, _, fs in os.walk(root):
            if "ffmpeg.exe" in fs:
                return os.path.join(dp, "ffmpeg.exe")
    return None


def job(slug):
    return _jobs.get(slug, {"running": False, "msg": ""})


def timelapse(slug, secs_per=0.8):
    """Builds timelapse.mp4 and timelapse.gif from the progress pictures, in the background at idle priority."""
    ff = ffmpeg()
    if not ff:
        return False, "FFmpeg is not installed, so a timelapse can't be made (winget install Gyan.FFmpeg)."
    items = entries(slug)
    if len(items) < 2:
        return False, "There need to be at least 2 progress pictures first."
    if job(slug)["running"]:
        return False, "A timelapse is already being made."
    _jobs[slug] = {"running": True, "msg": "Making the timelapse…"}

    def work():
        d = _dir(slug)
        lst = os.path.join(d, "frames.txt")
        try:
            with open(lst, "w", encoding="utf-8") as f:
                for e in items:
                    f.write("file '%s'\nduration %.2f\n" % (os.path.join(d, e["file"]).replace("\\", "/").replace("'", "'\\''"), secs_per))
                f.write("file '%s'\n" % os.path.join(d, items[-1]["file"]).replace("\\", "/").replace("'", "'\\''"))
            vf = "scale=960:540:force_original_aspect_ratio=decrease,pad=960:540:(ow-iw)/2:(oh-ih)/2:color=0x0f1320,format=yuv420p"
            mp4, gif = os.path.join(d, "timelapse.mp4"), os.path.join(d, "timelapse.gif")
            r1 = subprocess.run([ff, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-vf", vf, "-r", "30",
                                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", mp4],
                                capture_output=True, timeout=600, creationflags=NOWIN | IDLE)
            r2 = subprocess.run([ff, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-vf",
                                 "scale=640:-2:flags=lanczos,split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse",
                                 "-r", "10", gif], capture_output=True, timeout=600, creationflags=NOWIN | IDLE)
            ok = r1.returncode == 0
            _jobs[slug] = {"running": False, "ok": ok, "t": time.time(),
                           "msg": ("Timelapse ready (%d pictures)." % len(items)) if ok else
                           "The timelapse failed: " + (r1.stderr or r2.stderr or b"").decode("utf-8", "replace")[-300:]}
        except Exception as e:  # noqa: BLE001
            _jobs[slug] = {"running": False, "ok": False, "msg": "The timelapse failed: %s" % e}
        finally:
            try:
                os.remove(lst)
            except OSError:
                pass
    threading.Thread(target=work, daemon=True).start()
    return True, "Making the timelapse…"
