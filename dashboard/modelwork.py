"""Which model did what on a project: the numbers behind the "Models used" card on the Progress tab.

Every finished try of the TODO loop is one line in tries.jsonl, with the model that did it ("model", written by
planner.py). Older lines have no model. model-periods.json next to it can fill those in by time, first match wins:
    [{"model": "Name", "from": "2026-01-31 08:00:00", "to": "...", "project": "Only this one"}]
"from", "to" and "project" are optional. A try that no line covers is shown under "Not recorded".
"""
import json
import os
import re

UNKNOWN = "?"
_cache = {}


def _load(path, lines=False):
    """A file parsed once per change."""
    try:
        st = os.stat(path)
    except OSError:
        return []
    mark = (st.st_mtime_ns, st.st_size)
    if _cache.get(path, (None,))[0] == mark:
        return _cache[path][1]
    out = []
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            if lines:
                for line in fh:
                    try:
                        row = json.loads(line)
                    except ValueError:      # a line that is being written right now
                        continue
                    if isinstance(row, dict):
                        out.append(row)
            else:
                out = json.load(fh)
    except (OSError, ValueError):
        return []
    _cache[path] = (mark, out)
    return out


def label(name):
    """("Muse Glimmer 1.5 30B", "4-bit", "UD-Q4_K_XL") from a model file or server name."""
    n = re.sub(r"\.gguf$", "", re.split(r"[\\/]", name)[-1], flags=re.I)
    m = re.search(r"[-_.]((?:(?:UD|GSQ|RCO|i1|imat)-)*(?:I?Q(\d)(?:_\w+)?|(BF16|F16|F32)))$", n, re.I)
    base, quant, bits = (n[:m.start()], m.group(1), (m.group(2) + "-bit") if m.group(2) else m.group(3).upper()) if m else (n, "", "")
    base = re.sub(r"[-_](UD|GSQ|RCO|GGUF|Instruct|it)(?=[-_]|$)", "", base, flags=re.I)
    base = re.sub(r"(?<![A-Za-z])(a?\d+(?:\.\d+)?)b\b", lambda x: x.group(0).upper(), base, flags=re.I)
    base = re.sub(r"[-_]+", " ", base).strip()
    return (base[:1].upper() + base[1:]) or n, bits, quant.upper()


def reason(why):
    """A failed try's reason in a few plain words, so the same kind of problem is counted together."""
    w = (why or "").lower()
    for rx, text in ((r"repeat", "Kept repeating the same action"), (r"without changing any code|probing", "Kept looking without changing code"),
                     (r"vision check", "The picture check found a problem"), (r"failed: fail|check\S* failed", "The tests failed"),
                     (r"time ?out|time limit|too long|ran out of time", "Ran out of time"), (r"still unchecked", "Stopped without finishing the item"),
                     (r"server|connection", "The model server had a problem")):
        if re.search(rx, w):
            return text
    return "Other"


def model_of(row, periods):
    if row.get("model"):
        return str(row["model"])
    t = str(row.get("t") or "")
    for p in periods if isinstance(periods, list) else []:
        if (isinstance(p, dict) and p.get("model") and str(p.get("from") or "") <= t and (not p.get("to") or t < str(p["to"]))
                and (not p.get("project") or p["project"].lower() == str(row.get("project") or "").lower())):
            return str(p["model"])
    return UNKNOWN


def _num(x):
    try:
        return max(0.0, float(x or 0))
    except (TypeError, ValueError):
        return 0.0


def summary(history, project):
    """Everything the card shows for one project. history = tries.jsonl, project = the project folder or its name."""
    name = os.path.basename(str(project).rstrip("\\/"))
    periods = _load(os.path.join(os.path.dirname(history), "model-periods.json"))
    items, models, guessed = {}, {}, 0
    for row in _load(history, True):
        if str(row.get("project") or "").lower() != name.lower() or row.get("result") not in ("passed", "failed"):
            continue
        m = model_of(row, periods)
        guessed += m != UNKNOWN and not row.get("model")
        k = m.lower()
        models.setdefault(k, m)
        items.setdefault(str(row.get("item") or ""), []).append({
            "m": k, "ok": row["result"] == "passed", "mins": _num(row.get("mins")), "t": str(row.get("t") or ""),
            "why": str(row.get("why") or ""), "kinds": row.get("kinds") or ["other"], "switched": bool(row.get("model_end"))})
    out = {}
    for k, full in models.items():
        title, bits, quant = label(full) if full != UNKNOWN else ("Not recorded", "", "")
        out[k] = {"id": k, "name": title, "bits": bits, "quant": quant, "full": "" if full == UNKNOWN else full, "unknown": full == UNKNOWN,
                  "tries": 0, "passed_tries": 0, "mins": 0.0, "items": 0, "done": 0, "fresh": 0, "first_try": 0, "kinds": {}, "reasons": {},
                  "list": [], "from": "", "to": ""}
    shared = []
    for text, tries in items.items():
        tries.sort(key=lambda x: x["t"])
        order = list(dict.fromkeys(x["m"] for x in tries))
        parts = []
        for k in order:
            mine, o = [x for x in tries if x["m"] == k], out[k]
            fresh = tries[0]["m"] == k                 # nobody worked on it before, so its first try says something
            done = tries[-1]["ok"] and tries[-1]["m"] == k
            mins = sum(x["mins"] for x in mine)
            o["tries"] += len(mine)
            o["passed_tries"] += sum(x["ok"] for x in mine)
            o["mins"] += mins
            o["items"] += 1
            o["done"] += done
            if fresh:
                o["fresh"] += 1
                o["first_try"] += mine[0]["ok"]
                for kind in mine[0]["kinds"]:
                    c = o["kinds"].setdefault(kind, [0, 0])
                    c[0] += mine[0]["ok"]
                    c[1] += 1
            for x in mine:
                if not x["ok"]:
                    r = reason(x["why"])
                    o["reasons"][r] = o["reasons"].get(r, 0) + 1
            o["from"] = min(o["from"] or mine[0]["t"], mine[0]["t"])
            o["to"] = max(o["to"], mine[-1]["t"])
            part = {"m": k, "tries": len(mine), "ok": mine[-1]["ok"], "mins": round(mins, 1)}
            parts.append(part)
            fails = [x["why"] for x in mine if not x["ok"]]
            o["list"].append(dict(part, text=text, t=mine[-1]["t"], why=fails[-1] if fails else "", done=done,
                                  after=[p["m"] for p in parts[:-1]], switched=any(x["switched"] for x in mine)))
        if len(order) > 1:
            shared.append({"text": text, "parts": parts, "t": tries[-1]["t"]})
    names = [(o["name"], o["bits"]) for o in out.values()]
    for o in out.values():
        o["short"] = " · ".join(x for x in (o["name"], o["quant"] if names.count((o["name"], o["bits"])) > 1 else o["bits"]) if x)
        o["mins"] = round(o["mins"], 1)
        o["per_item"] = round(o["mins"] / o["done"], 1) if o["done"] else None    # failed tries cost time too
        o["reasons"] = sorted(o["reasons"].items(), key=lambda x: -x[1])
        o["list"].sort(key=lambda x: x["t"], reverse=True)
        o["more"] = max(0, len(o["list"]) - 200)
        o["list"] = o["list"][:200]
    shared.sort(key=lambda x: x["t"], reverse=True)
    return {"project": name, "models": sorted(out.values(), key=lambda o: o["to"], reverse=True), "shared": shared[:50], "from_notes": guessed}
