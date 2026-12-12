"""Headless game snapshot for the Qwen dashboard.

Runs a COPY of a pygame project with the dummy video/audio drivers, presses the configured keys at the
configured times and saves the screen at the capture times. Never touches the real project folder.

  python -B snap_runner.py <work_dir> <entry.py> <out_dir> <plan.json>
"""
import json
import os
import runpy
import sys
import threading
import time

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"

work, entry, out, plan_path = sys.argv[1:5]
with open(plan_path, encoding="utf-8") as f:
    plan = json.load(f)
captures = sorted(float(t) for t in plan.get("captures", [1.0, 3.0]))
keys = plan.get("keys", [])
os.makedirs(out, exist_ok=True)
os.chdir(work)
sys.path.insert(0, work)
sys.argv = [entry]

import pygame  # noqa: E402

start = time.time()
pending = list(captures)
saved = []
done = threading.Event()


def grab():
    now = time.time() - start
    while pending and now >= pending[0]:
        t = pending.pop(0)
        surf = pygame.display.get_surface()
        if surf is not None:
            name = "shot_%02d_%04.1fs.png" % (len(saved) + 1, t)
            try:
                pygame.image.save(surf, os.path.join(out, name))
                saved.append(name)
                print("saved", name, flush=True)
            except Exception as e:  # noqa: BLE001
                print("save failed:", e, flush=True)
    if not pending and not done.is_set():
        done.set()
        try:
            pygame.event.post(pygame.event.Event(pygame.QUIT))
        except Exception:  # noqa: BLE001
            pass


_flip, _update = pygame.display.flip, pygame.display.update


def flip(*a, **k):
    r = _flip(*a, **k)
    grab()
    return r


def update(*a, **k):
    r = _update(*a, **k)
    grab()
    return r


pygame.display.flip = flip
pygame.display.update = update


def press_keys():
    for t, name in keys:
        delay = float(t) - (time.time() - start)
        if delay > 0:
            time.sleep(delay)
        code = getattr(pygame, "K_" + str(name), None)
        if code is None:
            continue
        for kind in (pygame.KEYDOWN, pygame.KEYUP):
            try:
                pygame.event.post(pygame.event.Event(kind, key=code, mod=0, unicode="", scancode=0))
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.05)


def watchdog():
    limit = (captures[-1] if captures else 5) + 6
    while time.time() - start < limit:
        if done.is_set():
            time.sleep(2.5)  # let the game quit by itself
            break
        time.sleep(0.2)
    print("SNAPSHOT DONE: %d frame(s)" % len(saved), flush=True)
    os._exit(0 if saved else 3)


threading.Thread(target=press_keys, daemon=True).start()
threading.Thread(target=watchdog, daemon=True).start()
try:
    runpy.run_path(os.path.join(work, entry), run_name="__main__")
except SystemExit:
    pass
print("SNAPSHOT DONE: %d frame(s) (game ended)" % len(saved), flush=True)
os._exit(0 if saved else 3)
