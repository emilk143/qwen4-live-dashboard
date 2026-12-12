"""Refine & Polish packs: ready-made goal checks that developers run through to improve a product.

Each pack is a JSON file in packs/: {id, icon, name, layer, desc, cycles, checks}.
layer "core" applies to anything; "game", "website", "app" and "api" are add-ons for that type of product.
Adding a new product type or pack = adding a JSON file.
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(HERE, "packs")
TYPES = {"game": "Game", "website": "Website", "app": "App", "api": "API or tool"}


def load():
    out = []
    for f in sorted(os.listdir(DIR)) if os.path.isdir(DIR) else []:
        if f.endswith(".json"):
            try:
                with open(os.path.join(DIR, f), encoding="utf-8") as fh:
                    p = json.load(fh)
                if p.get("id") and p.get("checks"):
                    out.append(p)
            except (OSError, ValueError):
                pass
    order = ["core"] + list(TYPES)
    out.sort(key=lambda p: (p.get("group") == "visual", p.get("pass") or 9,
                            order.index(p.get("layer")) if p.get("layer") in order else 99))
    return out


def detect(project):
    """Best guess at what kind of product the project is, plus the reason."""
    j = lambda *a: os.path.join(project, *a)
    if os.path.isfile(j("project.godot")):
        return "game", "Godot project"
    if os.path.isfile(j("ProjectSettings", "ProjectVersion.txt")):
        return "game", "Unity project"
    try:
        import play
        entry, _ = play.find_entry(project)
        if entry and play.uses_pygame(project, entry):
            return "game", "uses pygame"
    except Exception:  # noqa: BLE001
        pass
    pj = j("package.json")
    if os.path.isfile(pj):
        try:
            with open(pj, encoding="utf-8") as fh:
                pkg = json.load(fh)
            deps = " ".join(list(pkg.get("dependencies", {})) + list(pkg.get("devDependencies", {})))
            if re.search(r"\b(phaser|pixi|three|kaboom|excalibur)", deps):
                return "game", "uses a game library"
            if re.search(r"\b(electron|react-native|expo|tauri|capacitor)", deps):
                return "app", "desktop/mobile app framework"
            if re.search(r"\b(express|fastify|koa|hono)\b", deps) and not re.search(r"\b(react|vue|svelte|next|vite)", deps):
                return "api", "server framework"
            return "website", "web project (package.json)"
        except (OSError, ValueError):
            pass
    for d in ("", "public", "src", "site", "www", "docs"):
        if os.path.isfile(j(d, "index.html")):
            return "website", "has index.html"
    try:
        names = os.listdir(project)
    except OSError:
        names = []
    if any(n in names for n in ("app.py", "manage.py")) or any(n.endswith((".csproj", ".xcodeproj")) for n in names):
        return "app", "app files"
    return "api", "no screens found, so a tool or library"


def view(project, goal_checks):
    """Packs with each check marked if the goal already has it."""
    have = {re.sub(r"\W+", " ", c.lower()).strip() for c in goal_checks}
    t, why = detect(project)
    out = []
    for p in load():
        q = dict(p)
        q["have"] = [re.sub(r"\W+", " ", c.lower()).strip() in have for c in p["checks"]]
        q["suggested"] = p.get("layer") in ("core", t)
        out.append(q)
    return {"type": t, "why": why, "types": TYPES, "packs": out}


SUGGEST_PROMPT = (
    "You help {you} choose quality packs for the project '{name}'. The packs are listed below as 'id: name - description'. "
    "Read what the project is and has so far, then reply with the 2 to 5 pack ids that would improve it the most right now, "
    "most important first, one per line as 'id: one short reason'. Use only ids from the list. Nothing else.\n\nPacks:\n{packs}")


def suggest(project, you):
    import time
    import urllib.request
    import backend
    import goal
    ps = load()
    t, why = detect(project)
    lst = "\n".join("%s: %s - %s (%s)" % (p["id"], p["name"], p["desc"], "any product" if p["layer"] == "core" else TYPES.get(p["layer"], p["layer"]))
                    for p in ps)
    summary = goal._project_summary(project)
    msgs = [{"role": "system", "content": SUGGEST_PROMPT.format(you=you, name=os.path.basename(project), packs=lst)},
            {"role": "user", "content": ("The dashboard thinks this is a %s (%s).\n\n" % (TYPES[t], why)) + summary[:12000]}]
    req = backend.chat_request(msgs, 300, 0.2)
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=240) as r:
        d = json.loads(r.read().decode("utf-8"))
    out = backend.strip_think((d.get("choices") or [{}])[0].get("message", {}).get("content") or "")
    ids = {p["id"] for p in ps}
    picks = []
    for l in out.splitlines():
        m = re.match(r"^\W*([a-z_]+)\s*[:\-]\s*(.*)$", l.strip())
        if m and m.group(1) in ids and m.group(1) not in [x["id"] for x in picks]:
            picks.append({"id": m.group(1), "why": m.group(2).strip()[:200]})
    return {"picks": picks[:5], "secs": round(time.time() - t0, 1)}


def add_to_goal(project, checks, backups_dir):
    """Appends checks to GOAL.md (skips ones already there). Makes a GOAL.md if there is none, with goal mode on."""
    import goal
    g = goal.read(project)
    old = [c["text"] for c in g["checks"]]
    have = {re.sub(r"\W+", " ", c.lower()).strip() for c in old}
    new = []
    for c in checks or []:
        c = str(c).strip()
        k = re.sub(r"\W+", " ", c.lower()).strip()
        if c and k not in have:
            have.add(k)
            new.append(c)
    if not new:
        return 0, g["exists"]
    text = g["goal"] if g["exists"] and g["goal"].strip() else \
        "Make %s solid and polished: no known bugs, fast, clean code, good tests, ready to release." % os.path.basename(os.path.normpath(project))
    goal.write(project, text, old + new, {} if g["exists"] else {"goal_mode": "on"}, backups_dir)
    return len(new), g["exists"]
