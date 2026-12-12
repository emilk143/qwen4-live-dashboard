"""qtest: a ready-made headless test helper for pygame games (the TODO loop copies it into pygame projects).

Use it instead of writing your own probe scripts. It runs the game's REAL main loop with no window,
feeds it scripted key presses, steps frames at a fixed time step, keeps screenshots of chosen frames
and stops the game after a set number of frames. Every run stops itself well inside the 30 s
command limit.

    from qtest import Play

    play = Play(fps=30)                       # fixed time step: 1/30 s per frame
    play.press("RETURN", at=5)                # key down + up on frame 5
    play.press("RETURN", at=20)
    play.hold("UP", start=40, frames=60)      # held for 60 frames (pygame.key.get_pressed sees it)
    play.click(480, 320, at=30)               # mouse click
    play.snap("race", at=100)                 # keep a copy of what is on screen at frame 100
    r = play.run("main:main", frames=120)     # "module:function" (async main is fine) or any callable

    assert r.ok, r.error                      # r.error holds the game's traceback, if it crashed
    s = r.shot("race")                        # a pygame.Surface
    assert r.count(s, (430, 0, 100, 640), (200, 30, 30), tol=40) > 50   # red pixels in a rect
    r.save("race", "_scratch/race.png")       # look at it yourself when unsure

Objects instead of a main function (when the game is a class):

    from mygame.main import Game
    g = Game()
    r = Play().press("RETURN", at=3).run(g.run, frames=60)
    assert g.state == "create", g.state       # read the game's own state afterwards

Run one test at a time:  python my_feature_test.py   (each test file should finish in a few seconds).
Self-check of this helper:  python qtest.py
"""
import asyncio
import inspect
import importlib
import os
import sys
import time
import traceback

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import pygame  # noqa: E402

WALL_LIMIT = 20.0   # seconds: a run never takes longer than this (the agent's commands stop at 30 s)


class _Stop(BaseException):
    """Raised inside the game to end a run (BaseException so a game's 'except Exception' cannot swallow it)."""


def _key(name):
    if isinstance(name, int):
        return name
    n = str(name)
    k = getattr(pygame, "K_" + n, None) or getattr(pygame, "K_" + n.lower(), None) or getattr(pygame, "K_" + n.upper(), None)
    if k is None:
        raise ValueError("unknown key %r (use names like RETURN, SPACE, UP, a, 1)" % name)
    return k


class _Pressed:
    """Stands in for pygame.key.get_pressed(): indexable by any key constant."""

    def __init__(self, held):
        self.held = set(held)

    def __getitem__(self, k):
        return k in self.held

    def __len__(self):
        return 512

    def __iter__(self):
        return (i in self.held for i in range(512))


class Result:
    def __init__(self):
        self.frames = 0
        self.ok = True
        self.error = ""
        self.shots = {}
        self.seconds = 0.0
        self.ended = "frames"     # frames | game_quit | crash | wall_limit

    def shot(self, name):
        if name not in self.shots:
            raise KeyError("no snapshot %r (taken: %s; the game may have ended before that frame)" % (name, sorted(self.shots)))
        return self.shots[name]

    def save(self, name, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        pygame.image.save(self.shot(name), path)
        return path

    @staticmethod
    def pixel(surface, x, y):
        return tuple(surface.get_at((int(x), int(y))))[:3]

    @staticmethod
    def count(surface, rect, color, tol=30):
        """How many pixels inside rect (x, y, w, h) are within tol of color (r, g, b)."""
        x, y, w, h = [int(v) for v in rect]
        sw, sh = surface.get_size()
        n = 0
        for py in range(max(0, y), min(sh, y + h)):
            for px in range(max(0, x), min(sw, x + w)):
                c = surface.get_at((px, py))
                if abs(c[0] - color[0]) <= tol and abs(c[1] - color[1]) <= tol and abs(c[2] - color[2]) <= tol:
                    n += 1
        return n

    @staticmethod
    def differs(a, b, rect=None, step=4):
        """Fraction (0..1) of sampled pixels that differ between two snapshots: did something move or change?"""
        x, y, w, h = rect or (0, 0) + a.get_size()
        same = tot = 0
        for py in range(y, y + h, step):
            for px in range(x, x + w, step):
                tot += 1
                same += a.get_at((px, py)) == b.get_at((px, py))
        return 1 - same / max(1, tot)

    def __repr__(self):
        return "Result(ok=%s, frames=%d, ended=%s, shots=%s, %.1fs)" % (self.ok, self.frames, self.ended, sorted(self.shots), self.seconds)


class Play:
    def __init__(self, fps=30):
        self.fps = fps
        self.events = {}      # frame -> [pygame events]
        self.holds = []       # (key, start, end)
        self.snaps = {}       # frame -> name
        self.every = None

    # ---- script -------------------------------------------------------------
    def _add(self, frame, ev):
        self.events.setdefault(int(frame), []).append(ev)
        return self

    def press(self, key, at):
        k = _key(key)
        self._add(at, pygame.event.Event(pygame.KEYDOWN, key=k, mod=0, unicode="", scancode=0))
        return self._add(at + 1, pygame.event.Event(pygame.KEYUP, key=k, mod=0, unicode="", scancode=0))

    def type(self, text, at, gap=2):
        for i, ch in enumerate(text):
            k = _key("SPACE" if ch == " " else ch)
            self._add(at + i * gap, pygame.event.Event(pygame.KEYDOWN, key=k, mod=0, unicode=ch, scancode=0))
        return self

    def hold(self, key, start, frames):
        k = _key(key)
        self.holds.append((k, int(start), int(start + frames)))
        self._add(start, pygame.event.Event(pygame.KEYDOWN, key=k, mod=0, unicode="", scancode=0))
        return self._add(start + frames, pygame.event.Event(pygame.KEYUP, key=k, mod=0, unicode="", scancode=0))

    def click(self, x, y, at, button=1):
        self._add(at, pygame.event.Event(pygame.MOUSEMOTION, pos=(x, y), rel=(0, 0), buttons=(0, 0, 0)))
        self._add(at, pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(x, y), button=button))
        return self._add(at + 1, pygame.event.Event(pygame.MOUSEBUTTONUP, pos=(x, y), button=button))

    def snap(self, name, at):
        self.snaps[int(at)] = name
        return self

    def snap_every(self, n):
        """Keep a snapshot every n frames, named 'f<frame>'."""
        self.every = int(n)
        return self

    # ---- run ----------------------------------------------------------------
    def run(self, target, frames=300, args=()):
        """Run target (a callable, or 'module:function') for at most `frames` frames."""
        if isinstance(target, str):
            mod, _, fn = target.partition(":")
            target = getattr(importlib.import_module(mod), fn or "main")
        res = Result()
        state = {"frame": 0}
        t0 = time.time()
        orig = {"get": pygame.event.get, "poll": pygame.event.poll, "pressed": pygame.key.get_pressed,
                "flip": pygame.display.flip, "update": pygame.display.update, "ticks": pygame.time.get_ticks,
                "Clock": pygame.time.Clock,
                "wait": pygame.time.wait, "delay": pygame.time.delay, "quit": pygame.quit, "exit": sys.exit,
                "sleep": asyncio.sleep, "mouse": pygame.mouse.get_pos}
        mouse = [(0, 0)]

        def now_ms():
            return int(state["frame"] * 1000 / self.fps)

        def held():
            f = state["frame"]
            return [k for k, a, b in self.holds if a <= f < b]

        def get(*a, **kw):
            evs = self.events.pop(state["frame"], [])
            for e in evs:
                if e.type in (pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN):
                    mouse[0] = e.pos
            evs += orig["get"]()            # anything the game posted itself
            et = kw.get("eventtype") or (a[0] if a else None)
            if et is not None:
                want = set(et) if isinstance(et, (list, tuple, set)) else {et}
                keep = [e for e in evs if e.type not in want]
                for e in keep:
                    self.events.setdefault(state["frame"], []).append(e)
                evs = [e for e in evs if e.type in want]
            return evs

        def poll():
            q = self.events.get(state["frame"]) or []
            return q.pop(0) if q else pygame.event.Event(pygame.NOEVENT)

        def frame_done(*a, **kw):
            f = state["frame"]
            surf = pygame.display.get_surface()
            name = self.snaps.get(f) or ("f%d" % f if self.every and f % self.every == 0 else None)
            if name and surf is not None:
                res.shots[name] = surf.copy()
            state["frame"] = f + 1
            res.frames = state["frame"]
            if state["frame"] >= frames:
                res.ended = "frames"
                raise _Stop()
            if time.time() - t0 > WALL_LIMIT:
                res.ended = "wall_limit"
                raise _Stop()

        step = int(1000 / self.fps)

        class FakeClock:
            """Never sleeps: every tick is exactly one fixed time step."""
            def __init__(self, *a):
                pass

            def tick(self, fps=0):
                return step
            tick_busy_loop = tick

            def get_time(self):
                return step

            def get_rawtime(self):
                return step

            def get_fps(self):
                return float(fps_value)
        fps_value = self.fps
        swapped = []
        owner = getattr(target, "__self__", None)     # a bound method like game.run: swap clocks it already made
        if owner is not None and hasattr(owner, "__dict__"):
            for k, v in list(vars(owner).items()):
                if isinstance(v, orig["Clock"]):
                    swapped.append((owner, k, v))
                    setattr(owner, k, FakeClock())

        def game_exit(*a):
            res.ended = "game_quit"
            raise _Stop()

        async def fast_sleep(*a, **kw):
            return None

        pygame.event.get = get
        pygame.event.poll = poll
        pygame.key.get_pressed = lambda: _Pressed(held())
        pygame.mouse.get_pos = lambda: mouse[0]
        pygame.display.flip = frame_done
        pygame.display.update = frame_done
        pygame.time.get_ticks = now_ms
        pygame.time.Clock = FakeClock
        pygame.time.wait = lambda ms: 0
        pygame.time.delay = lambda ms: 0
        pygame.quit = lambda: None          # keep the display alive so snapshots can still be read
        sys.exit = game_exit
        asyncio.sleep = fast_sleep
        try:
            pygame.init()
            if pygame.display.get_surface() is None:
                pygame.display.set_mode((1, 1))
            out = target(*args)
            if inspect.isawaitable(out):
                asyncio.run(out)
            if res.ended == "frames" and state["frame"] < frames:
                res.ended = "game_quit"
        except _Stop:
            pass
        except SystemExit:
            res.ended = "game_quit"
        except Exception:  # noqa: BLE001
            res.ok = False
            res.ended = "crash"
            res.error = traceback.format_exc()
        finally:
            pygame.event.get, pygame.event.poll = orig["get"], orig["poll"]
            pygame.key.get_pressed, pygame.mouse.get_pos = orig["pressed"], orig["mouse"]
            pygame.display.flip, pygame.display.update = orig["flip"], orig["update"]
            pygame.time.get_ticks = orig["ticks"]
            pygame.time.Clock = orig["Clock"]
            for o, k, v in swapped:
                setattr(o, k, v)
            pygame.time.wait, pygame.time.delay = orig["wait"], orig["delay"]
            pygame.quit, sys.exit, asyncio.sleep = orig["quit"], orig["exit"], orig["sleep"]
            res.seconds = time.time() - t0
        return res


def _selftest():
    def tiny_game():
        screen = pygame.display.set_mode((100, 100))
        clock = pygame.time.Clock()
        x = 0
        while True:
            for e in pygame.event.get():
                if e.type == pygame.KEYDOWN and e.key == pygame.K_ESCAPE:
                    return
            if pygame.key.get_pressed()[pygame.K_RIGHT]:
                x += 1
            screen.fill((0, 0, 0))
            pygame.draw.rect(screen, (255, 0, 0), (x, 40, 10, 10))
            pygame.display.flip()
            clock.tick(60)

    r = Play().hold("RIGHT", start=0, frames=20).snap("start", 0).snap("moved", 30).press("ESCAPE", at=40).run(tiny_game, frames=100)
    assert r.ok, r.error
    assert r.ended == "game_quit" and r.frames == 40, r
    assert Result.pixel(r.shot("start"), 5, 45) == (255, 0, 0)
    assert Result.count(r.shot("moved"), (20, 40, 10, 10), (255, 0, 0)) == 100
    assert Result.differs(r.shot("start"), r.shot("moved")) > 0
    print("qtest OK", r)


if __name__ == "__main__":
    _selftest()
