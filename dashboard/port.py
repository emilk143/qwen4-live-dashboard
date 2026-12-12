"""Ask Qwen to make a Godot or Unity version of a project.

Nothing is ported here. This only makes a NEW sibling project (the original is never touched) with:
  TODO.md  small steps: engine project, a porting map, logic, screens, assets, a headless test
  GOAL.md  parity checks with goal mode on, so Qwen keeps going until the port matches the original
  PORT_SOURCE.md  where the original is
Qwen works on it only when someone starts the loop on that project.
"""
import glob
import os
import re
import shutil

ENGINES = ("godot", "unity")


def godot_exe(cfg):
    c = (cfg or {}).get("godot_exe")
    found = [c] if c else []
    found += [shutil.which(n) for n in ("godot", "godot4", "Godot")]
    # only standard places (and config.json "godot_exe"): nothing machine-specific
    for root in (os.environ.get("ProgramFiles", ""), os.environ.get("LOCALAPPDATA", ""), os.path.join(os.path.expanduser("~"), "Downloads")):
        if root:
            found += glob.glob(os.path.join(root, "Godot*", "Godot*.exe")) + glob.glob(os.path.join(root, "Godot*.exe"))
    for f in found:
        if f and os.path.isfile(f) and "console" not in os.path.basename(f).lower():
            return f
    return None


def unity_exe(cfg=None):
    c = (cfg or {}).get("unity_exe")
    if c and os.path.isfile(c):
        return c
    base = os.path.join(os.environ.get("ProgramFiles", ""), "Unity", "Hub", "Editor")
    eds = sorted(glob.glob(os.path.join(base, "*", "Editor", "Unity.exe")), reverse=True)
    return eds[0] if eds else None


def tools(cfg):
    g, u = godot_exe(cfg), unity_exe(cfg)
    return {
        "godot": {"ok": bool(g), "path": g,
                  "need": None if g else "Godot 4 is not installed. It's a free, small download (one .exe, no sign-in) from godotengine.org. "
                                         "Then point the Play tab's Game engines box at it. Qwen can still write the project without it, "
                                         "but can't run its test until it's there."},
        "unity": {"ok": bool(u), "path": u,
                  "version": os.path.basename(os.path.dirname(os.path.dirname(u))) if u else None,
                  "need": None if u else "The Unity editor is not installed. It needs Unity Hub and a Unity account sign-in, which only you can do. "
                                         "Qwen can still write the C# code without it, but can't compile or test it. Then point the Play tab's Game engines box at it."},
    }


def version(engine, exe):
    """Godot: 'godot --version' (fast). Unity: the editor folder name (starting Unity just to ask takes a minute)."""
    if not exe or not os.path.isfile(exe):
        return None
    if engine == "unity":
        v = os.path.basename(os.path.dirname(os.path.dirname(exe)))
        return v if re.match(r"^\d", v) else "found"
    import subprocess
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, timeout=20, creationflags=0x08000000 if os.name == "nt" else 0)
        return (r.stdout or r.stderr).decode("utf-8", "replace").strip().splitlines()[0][:60] or None
    except Exception:  # noqa: BLE001
        return None


def engines_file(cfg):
    """<projects folder>/_tools/engines.json: next to the projects (port projects find it at ..\\_tools), never in this repo."""
    root = (cfg or {}).get("projects_root") or (os.path.dirname(os.path.normpath(cfg["project"])) if (cfg or {}).get("project") else "")
    return os.path.join(root, "_tools", "engines.json") if root else None


def write_engines(cfg):
    """Writes <projects>/_tools/engines.json so the model's tests (smoke_test.py in a port project) find the same editors."""
    import json
    f = engines_file(cfg)
    if not f:
        return None
    os.makedirs(os.path.dirname(f), exist_ok=True)
    with open(f, "w", encoding="utf-8") as fh:
        json.dump({"godot": godot_exe(cfg), "unity": unity_exe(cfg),
                   "note": "Set from the Qwen dashboard's Play tab. Tests read the editor paths from here."}, fh, indent=2)
    return f


def browse(engine):
    """Shows a Windows 'pick a file' box on this PC and returns the chosen .exe (or None)."""
    import subprocess
    title = "Pick the Godot editor (Godot_v4....exe)" if engine == "godot" else "Pick the Unity editor (Editor\\Unity.exe)"
    start = os.path.join(os.environ.get("ProgramFiles", ""), "Unity", "Hub", "Editor") if engine == "unity" else os.path.join(os.path.expanduser("~"), "Downloads")
    ps = ("Add-Type -AssemblyName System.Windows.Forms; $f = New-Object System.Windows.Forms.OpenFileDialog; "
          "$f.Title = '%s'; $f.Filter = 'Programs (*.exe)|*.exe'; $f.InitialDirectory = '%s'; "
          "$w = New-Object System.Windows.Forms.Form; $w.TopMost = $true; "
          "if ($f.ShowDialog($w) -eq 'OK') { $f.FileName }") % (title, start)
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps], capture_output=True, timeout=600,
                           creationflags=0x08000000 if os.name == "nt" else 0)
        out = r.stdout.decode("utf-8", "replace").strip()
        return out if out.lower().endswith(".exe") and os.path.isfile(out) else None
    except Exception:  # noqa: BLE001
        return None


def target(project, engine):
    return os.path.normpath(project) + (" Godot" if engine == "godot" else " Unity")


def _items(name, src, entry, engine, exe):
    ver = os.path.basename(os.path.dirname(os.path.dirname(exe))) if exe and engine == "unity" else None
    if engine == "godot":
        run = "the Godot editor from ..\\_tools\\engines.json (key godot)"
        return [
            "Read the original game in `%s` (starts at `%s`) and write PORTING.md here: every screen/state, every system and data table, the controls, sounds and art files, each mapped to the Godot scene or GDScript file it becomes. Do not change the original. Check: PORTING.md lists every screen/state and file of the original." % (src, entry),
            "Create a Godot 4 project here: project.godot (same window size and title as the original), res://scenes/main.tscn with a Main node and res://scripts/main.gd, and a smoke_test.py that runs %s with `--headless --path . --quit-after 300` and fails on any error line. Check: python smoke_test.py prints SMOKE OK." % run,
            "Port the game rules and data (no screens yet) to GDScript in res://scripts/, one file per original module, as listed in PORTING.md. Add tests/test_logic.gd and a logic_test.py that runs it headless with `-s tests/test_logic.gd` and checks its OK line. Check: python logic_test.py passes.",
            "Port the title screen and the flow between screens (states) as scenes, with the same controls as the original. Check: smoke_test.py passes and main.tscn opens the title screen.",
            "Port the main gameplay screen and its HUD, wired to the ported rules. Check: a headless test drives one full round of play and prints OK.",
            "Copy the original's sounds and art into res://assets/ (keep the originals) and hook them up; draw anything the original draws in code the same way. Check: smoke_test.py passes with no missing-resource errors.",
        ]
    run = "the Unity editor from ..\\_tools\\engines.json (key unity)"
    return [
        "Read the original game in `%s` (starts at `%s`) and write PORTING.md here: every screen/state, every system and data table, the controls, sounds and art files, each mapped to the Unity scene, prefab or C# script it becomes. Do not change the original. Check: PORTING.md lists every screen/state and file of the original." % (src, entry),
        "Create a Unity 2D project here by hand: Assets/Scenes, Assets/Scripts, Packages/manifest.json and ProjectSettings/ProjectVersion.txt%s, plus a smoke_test.py that runs %s with `-batchmode -nographics -quit -projectPath . -logFile -` and fails on any 'error CS' line. Check: python smoke_test.py prints SMOKE OK." % ((" (m_EditorVersion: %s)" % ver) if ver else "", run),
        "Port the game rules and data (no screens yet) to plain C# classes in Assets/Scripts/Core (no UnityEngine types), one per original module, as listed in PORTING.md. Add a small logic test (a dotnet console project in Tests/ that includes those files, or an EditMode test) and a logic_test.py that runs it. Check: python logic_test.py passes.",
        "Port the title screen and the flow between screens (states) with the same controls as the original. Check: smoke_test.py passes.",
        "Port the main gameplay screen and its HUD, wired to the Core rules. Check: smoke_test.py and logic_test.py pass.",
        "Copy the original's sounds and art into Assets/ (keep the originals) and hook them up; draw anything the original draws in code the same way. Check: smoke_test.py passes with no missing-asset errors.",
    ]


def _checks(engine):
    e = "Godot" if engine == "godot" else "Unity"
    return [
        "PORTING.md maps every screen, system and file of the original to the %s version" % e,
        "Every screen/state in PORTING.md exists in the %s version and is reachable like in the original" % e,
        "The same controls work as in the original",
        "The game rules give the same results as the original (logic tests pass)",
        "The original's sounds and art are used (or drawn the same way)",
        "A headless test plays from the title screen to the end of a run with no errors",
        "smoke_test.py and every *_test.py pass",
    ]


def plan(project, engine, entry, cfg):
    t = tools(cfg)[engine]
    name = os.path.basename(os.path.normpath(project))
    return {"engine": engine, "folder": target(project, engine), "exists": os.path.exists(target(project, engine)),
            "items": _items(name, os.path.normpath(project), entry or "its start file", engine, t["path"]),
            "checks": _checks(engine), "tool": t}


def create(project, engine, entry, cfg):
    if engine not in ENGINES:
        return False, "Unknown engine."
    p = plan(project, engine, entry, cfg)
    dst = p["folder"]
    if os.path.exists(dst):
        return False, "%s already exists, so nothing was changed. Pick it in the project list to carry on with it." % os.path.basename(dst)
    os.makedirs(dst)
    name, e = os.path.basename(dst), "Godot 4" if engine == "godot" else "Unity"
    with open(os.path.join(dst, "TODO.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# %s - port plan\n\n**Notes for the coding agent**\n- Do ONE unchecked item per task, then stop.\n"
                 "- This is a %s version of the game in `%s`. Read that game; never change it.\n\n## Items\n\n" % (name, e, os.path.normpath(project)) +
                 "".join("- [ ] %s\n" % x for x in p["items"]))
    with open(os.path.join(dst, "GOAL.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# Goal\nA %s version of %s that plays the same as the original (same screens, controls, rules, sounds and art), "
                 "with headless tests that pass.\n\n## Checklist\n" % (e, os.path.basename(os.path.normpath(project))) +
                 "".join("- [ ] %s\n" % c for c in p["checks"]) + "\n## Settings\ngoal_mode: on\nmax_cycles: 10\nmax_hours: 12\n")
    with open(os.path.join(dst, "PORT_SOURCE.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("Original game: %s\nStart file: %s\nEngine: %s\n%s\n" % (os.path.normpath(project), entry or "?", e,
                 ("Editor: " + p["tool"]["path"]) if p["tool"]["ok"] else "Editor: not installed yet. " + p["tool"]["need"]))
    with open(os.path.join(dst, ".gitignore"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(".godot/\n.import/\nLibrary/\nTemp/\nObj/\nLogs/\nUserSettings/\nBuild/\nBuilds/\n__pycache__/\n*.pyc\ntodo-run*.log\n.plan.md\n.vs/\n")
    return True, dst
