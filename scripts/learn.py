"""Learning for the TODO loop: lessons the model writes itself, a playbook of what worked, a scorecard, a daily
self-review (proposals that wait for the user's approval) and a fine-tune dataset. Nothing here trains a model.
Every model has its own lessons, rules and self-review (lessonbook.py); the shared ones go to all of them.

    python learn.py pass        --project P --item-file F --mins M --attempts N   # after a passing item (after the commit)
    python learn.py reflect     --item-file F [--failed] [--outcome "..."]         # write a lesson from lessons\\last-task.txt
    python learn.py due                                                            # between items: weekly consolidate, daily self-review
    python learn.py consolidate [--force] [--dry]
    python learn.py selfreview  [--force] [--dry]
    python learn.py scorecard | playbook --item-file F | status

Every command also takes --data (the data folder, default <repo>/data) and --url / --model (the model server).
The last line printed is JSON. Files live in <data>/learn (playbook, lesson dates, proposals, notes) and <data>/dataset
(JSONL). Every change to lessons.md is backed up in <data>/lessons/backups first.
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import planner  # noqa: E402  (features, item_terms, ask, PROMPT)
import lessonbook  # noqa: E402  (the shared lessons and one book per model)
for _d in (os.path.join(HERE, "dashboard"), os.path.join(os.path.dirname(HERE), "dashboard")):
    if os.path.exists(os.path.join(_d, "modelwork.py")) and _d not in sys.path:
        sys.path.append(_d)
try:
    import modelwork  # noqa: E402  (which model did which try)
except ImportError:
    modelwork = None



def set_data(data):
    """Points every file at a data folder (config.json "data_dir"; the loop and the dashboard pass it)."""
    global DATA, LEARN, DATASET, LESSONS_DIR, LESSONS, BACKUPS, HIST, PLAYBOOK, META, PROPOSALS, NOTES, STATE, EVENTS
    DATA = os.path.abspath(data)
    LEARN = os.path.join(DATA, "learn")
    DATASET = os.path.join(DATA, "dataset")
    LESSONS_DIR = os.path.join(DATA, "lessons")
    LESSONS = os.path.join(LESSONS_DIR, "lessons.md")
    BACKUPS = os.path.join(LESSONS_DIR, "backups")
    HIST = os.path.join(DATA, "history", "tries.jsonl")
    PLAYBOOK = os.path.join(LEARN, "playbook.jsonl")
    META = os.path.join(LEARN, "lessons-meta.json")
    PROPOSALS = os.path.join(LEARN, "proposals.json")
    NOTES = os.path.join(LEARN, "planner-notes.md")
    STATE = os.path.join(LEARN, "state.json")
    EVENTS = os.path.join(LEARN, "events.jsonl")


set_data(os.environ.get("QWEN_DATA_DIR") or os.path.join(os.path.dirname(HERE), "data"))
MODEL = ""
CAP = 40                 # most lessons kept (standing rules are separate and never touched here)
URL = "http://127.0.0.1:8080"
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def jload(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def jsave(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, path)


def jlines(path):
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def jappend(path, row):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def event(kind, **kw):
    jappend(EVENTS, {"t": now(), "kind": kind, **kw})


def read(path, limit=None):
    return planner.read(path, limit)


def ts(s):
    try:
        return dt.datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ lessons file
def store():
    return lessonbook.Store(LESSONS_DIR)


def model_id(row, periods=None):
    if modelwork is None:
        return lessonbook.book_id(row.get("model"))
    m = modelwork.model_of(row, periods or [])
    return "" if m == modelwork.UNKNOWN else lessonbook.book_id(m)


def periods():
    return jload(os.path.join(os.path.dirname(HIST), "model-periods.json"), [])


def rows_of(rows, bid):
    ps = periods()
    return [r for r in rows if model_id(r, ps) == bid and not r.get("by")]


def model_name(name):
    if not name or modelwork is None:
        return name or ""
    title, bits, _ = modelwork.label(name)
    return " \u00b7 ".join(x for x in (title, bits) if x)


def book_store(model=""):
    """The lesson books. The first time, the one list there was goes to the model that did most of the tries."""
    s = store()
    if not s.ready():
        os.makedirs(LESSONS_DIR, exist_ok=True)
        ps, count = periods(), {}
        for r in jlines(HIST):
            m = modelwork.model_of(r, ps) if modelwork else r.get("model")
            if m and (modelwork is None or m != modelwork.UNKNOWN):
                count[m] = count.get(m, 0) + 1
        owner = max(count, key=count.get) if count else model
        s.migrate(owner)
        if owner:
            st = jload(STATE, {})
            st.setdefault("models", {})[lessonbook.book_id(owner)] = {k: st[k] for k in ("last_consolidate", "last_selfreview") if k in st}
            jsave(STATE, st)
    return s


def activate(model=""):
    """Called when a try is planned: lessons.md becomes the list of the model that is going to do it."""
    s = book_store(model)
    if s.activate(model):
        event("lessons_for", text=model_name(model))
        return True
    return False


def own_book(s, bid, model=""):
    b = s.load(bid)
    b["model"] = b["model"] or model or (s.active()["model"] if s.active()["id"] == bid else bid)
    return b


def split_lessons(text):
    """(head lines, [lesson texts], tail lines). Lessons are the '1. ...' lines; head holds the title and standing rules."""
    lines = text.splitlines()
    idx = [i for i, l in enumerate(lines) if re.match(r"^\d+\.\s+\S", l)]
    if not idx:
        return lines, [], []
    head, body, tail = lines[:idx[0]], [], lines[idx[-1] + 1:]
    for i in range(idx[0], idx[-1] + 1):
        m = re.match(r"^\d+\.\s+(.*)$", lines[i])
        if m:
            body.append(m.group(1).strip())
        elif lines[i].strip() and body:      # a wrapped line belongs to the lesson above
            body[-1] += " " + lines[i].strip()
    return head, body, tail


def words(s):
    return {w for w in re.findall(r"[a-z][a-z0-9_]{2,}", s.lower()) if w not in planner.STOP}


def jac(a, b):
    a, b = words(a), words(b)
    return len(a & b) / max(1, len(a | b))


def date_in(text):
    m = re.search(r"\((%s) (\d{1,2})\)" % "|".join(MONTHS), text)
    if not m:
        return None
    month = MONTHS.index(m.group(1)) + 1
    year = dt.date.today().year - (1 if month > dt.date.today().month else 0)
    return "%04d-%02d-%02d 12:00:00" % (year, month, int(m.group(2)))


def meta_file(bid):
    return os.path.join(LEARN, "meta", (bid or "none") + ".json")


def lesson_meta(body, bid=""):
    """One record per current lesson: when it was added, which kinds of item it came from. Kept in step with
    lessons.md by matching text (lessons get sharpened and merged, so exact text changes)."""
    meta = jload(meta_file(bid), None)
    if meta is None:      # from before every model had its own lessons
        meta = jload(META, [])
    out, used = [], set()
    for text in body:
        best, bi = 0.0, -1
        for i, m in enumerate(meta):
            if i in used:
                continue
            s = jac(text, m.get("text", ""))
            if s > best:
                best, bi = s, i
        if bi >= 0 and best >= 0.45:
            used.add(bi)
            m = dict(meta[bi], text=text)
        else:   # older than the tracking: the (Dec N) date in the lesson, else unknown
            d = date_in(text)
            m = {"text": text, "added": d, "approx": True, "kinds": [], "source": "before tracking"}
        out.append(m)
    return out


def save_meta(metas, bid):
    jsave(meta_file(bid), metas)


# ------------------------------------------------------------------ scorecard
def first_tries(rows, kinds=None):
    return [r for r in rows if r.get("attempt") == 1 and (not kinds or set(r.get("kinds") or []) & set(kinds))]


def rate(rows):
    if not rows:
        return None
    return round(sum(1 for r in rows if r.get("result") == "passed") / len(rows), 3)


def lesson_benefit(meta, rows):
    """First-try pass rate of look-alike items (same kinds) in the 20 first tries before the lesson and the 20 after.
    Rough: other changes happen at the same time, so it is a hint, not proof."""
    t = ts(meta.get("added") or "")
    if not t:
        return {"verdict": "unknown", "why": "no date"}
    kinds = [k for k in (meta.get("kinds") or []) if k != "other"]
    proj = meta.get("project")
    if proj and len([r for r in rows if r.get("project") == proj]) >= 20:   # projects differ a lot in difficulty
        rows = [r for r in rows if r.get("project") == proj]
    pool = first_tries(rows, kinds)
    if len(pool) < 10 and kinds:
        pool, kinds = first_tries(rows), []
    before = [r for r in pool if (ts(r["t"]) or t) < t][-20:]
    after = [r for r in pool if (ts(r["t"]) or t) >= t][:20]
    rb, ra = rate(before), rate(after)
    mb = round(sum(r.get("mins", 0) for r in before) / len(before), 1) if before else None
    ma = round(sum(r.get("mins", 0) for r in after) / len(after), 1) if after else None
    res = {"before": rb, "after": ra, "n_before": len(before), "n_after": len(after), "mins_before": mb, "mins_after": ma,
           "kinds": kinds or ["all"]}
    if len(after) < 8 or len(before) < 5:
        res["verdict"] = "too early"
    else:
        d = ra - rb
        res["delta"] = round(d, 3)
        res["verdict"] = "helping" if d >= 0.1 else ("no benefit" if d <= 0 and len(after) >= 15 and len(before) >= 10 else "unclear")
    if meta.get("approx"):
        # Lessons from before the tracking only have a day, so the numbers are shown but never used to drop them.
        res["measured"] = res["verdict"]
        res["verdict"] = "not tracked"
    return res


def scorecard(bid=None):
    """All tries together, or one model's own tries and lessons (bid = its book)."""
    rows = jlines(HIST)
    if bid is not None:
        rows = rows_of(rows, bid)
    kinds = [k for k, _ in planner.KINDS] + ["other"]

    def stats(rs):
        ft = [r for r in rs if r.get("attempt") == 1]
        passed = [r for r in rs if r.get("result") == "passed"]
        return {"tries": len(rs), "first_tries": len(ft), "first_pass": rate(ft),
                "mins": round(sum(r.get("mins", 0) for r in rs) / len(rs), 1) if rs else None,
                "tries_to_pass": round(sum(r.get("attempt", 1) for r in passed) / len(passed), 2) if passed else None,
                "repeat_stops": sum(1 for r in rs if "repeat" in (r.get("why") or "")),
                "passed": len(passed), "failed": len(rs) - len(passed)}

    by_kind = {k: stats([r for r in rows if k in (r.get("kinds") or ["other"])]) for k in kinds}
    days = sorted({r["t"][:10] for r in rows if r.get("t")})
    by_day = []
    for d in days[-21:]:
        rs = [r for r in rows if r.get("t", "").startswith(d)]
        by_day.append(dict(stats(rs), day=d, kinds={k: rate(first_tries(rs, [k])) for k in kinds if first_tries(rs, [k])}))
    s = store()
    if s.ready():
        book, shared = s.load(bid if bid is not None else lessonbook.SHARED), s.load(lessonbook.SHARED)
        body, n_rules = book["lessons"], len(shared["rules"]) + (len(book["rules"]) if bid is not None else 0)
    else:
        head, body, _ = split_lessons(read(LESSONS))
        n_rules = len([l for l in head if l.startswith("**Standing rule")])
    metas = lesson_meta(body, bid if bid is not None else lessonbook.SHARED)
    lessons = [dict(m, n=i + 1, benefit=lesson_benefit(m, rows)) for i, m in enumerate(metas)]
    marks = [{"t": m.get("added"), "n": m["n"], "text": m["text"][:90]} for m in lessons if m.get("added") and not m.get("approx")]
    return {"overall": stats(rows), "by_kind": by_kind, "by_day": by_day, "lessons": lessons, "lesson_marks": marks,
            "standing_rules": n_rules}


# ------------------------------------------------------------------ playbook (recipes from passing items)
def git(project, *args):
    try:
        r = subprocess.run(["git", "-C", project, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def plan_text(project):
    t = read(os.path.join(project, ".plan.md"))
    kind = re.search(r"\(plan type: ([^)]*)\)", t)
    t = re.sub(r"\n?\(plan type: [^)]*\)\s*$", "", t).strip()
    return t, (kind.group(1) if kind else "")


def key_fix(project):
    """What the passing commit changed: files with +/- lines and the functions the hunks are in."""
    stat = git(project, "show", "--numstat", "--format=", "HEAD", "--", ".", ":(exclude)TODO.md")
    files = []
    for line in stat.splitlines():
        p = line.split("\t")
        if len(p) == 3:
            files.append("%s (+%s/-%s)" % (p[2], p[0], p[1]))
    diff = git(project, "show", "--format=", "-U0", "HEAD", "--", "*.py", "*.js", "*.ts", "*.gd", "*.cs", "*.html")
    funcs = []
    for m in re.finditer(r"^@@[^@]*@@\s*(?:async\s+)?(?:def|class|function)?\s*([A-Za-z_]\w*)", diff, re.M):
        if m.group(1) not in funcs:
            funcs.append(m.group(1))
    for m in re.finditer(r"^\+\s*(?:async\s+)?(?:def|class|function)\s+([A-Za-z_]\w*)", diff, re.M):
        if m.group(1) not in funcs:
            funcs.append(m.group(1))
    return files, funcs[:8]


def compact_plan(plan):
    steps = re.findall(r"(?ms)^\s*(\d+)[.)]\s*(.+?)(?=^\s*\d+[.)]\s|\Z)", plan)
    out = []
    for n, s in steps:
        s = re.sub(r"\s+", " ", s).strip()
        if re.match(r"(?i)run the project check", s):
            continue                     # the last step is always the same; leave it out
        out.append("%s. %s" % (n, s[:220]))
    return out[:5] if out else [re.sub(r"\s+", " ", plan)[:300]]


def do_pass(a):
    item = read(a.item_file).strip()
    subj = git(a.project, "log", "-1", "--format=%s").strip()
    if not subj.startswith("Done:") or item[:30].replace('"', "") not in subj.replace('"', ""):
        return {"status": "skip", "why": "HEAD is not this item's commit (%s)" % subj[:80]}
    commit = git(a.project, "rev-parse", "--short", "HEAD").strip()
    plan, ptype = plan_text(a.project)
    files, funcs = key_fix(a.project)
    f = planner.features(item)
    checks = re.findall(r"Done when:\s*([^\n]+)", plan)
    checks = [c.strip() for c in checks if "the project check" not in c.lower() and "it passes" != c.strip().lower()] or checks
    retry = read(os.path.join(LESSONS_DIR, "retry-note.txt"), 1500).strip()
    rec = {"t": now(), "project": os.path.basename(a.project.rstrip("\\/")), "commit": commit, "item": item[:400],
           "model": planner.tried_by(a.project, item, a.url)[0], "kinds": f["kinds"], "words": f["words"], "names": [n for n in planner.item_terms(item)[0]][:10],
           "plan": compact_plan(plan) if plan else [], "plan_type": ptype, "files": files[:8], "funcs": funcs,
           "check": (checks[-1] if checks else "")[:240], "mins": a.mins, "attempts": a.attempts,
           "earlier_fail": re.sub(r"\s+", " ", retry)[:300] if a.attempts > 1 else ""}
    jappend(PLAYBOOK, rec)
    ds = dataset_add(a.project, item, plan, ptype, commit, a.attempts)
    return {"status": "saved", "recipe": len(jlines(PLAYBOOK)), "dataset": ds}


def backfill(projects):
    """One-off: recipes from older 'Done:' commits (no plan was saved for those, so files, functions and checks only)."""
    have = {(r.get("project"), r.get("commit")) for r in jlines(PLAYBOOK)}
    hist = jlines(HIST)
    n = 0
    for proj in projects:
        name = os.path.basename(proj.rstrip("\\/"))
        for line in git(proj, "log", "--reverse", "--format=%h%x09%ci%x09%s", "--grep=^Done:").splitlines():
            h, when, subj = (line.split("\t") + ["", ""])[:3]
            if (name, h) in have or not subj.startswith("Done:"):
                continue
            item = subj[5:].strip().rstrip(".")
            if item.endswith("..."):
                item = item[:-3]
            full = next((r for r in hist if r.get("project") == name and r.get("result") == "passed" and r["item"].startswith(item[:60])), None)
            stat = git(proj, "show", "--numstat", "--format=", h, "--", ".", ":(exclude)TODO.md")
            files = ["%s (+%s/-%s)" % (p[2], p[0], p[1]) for p in (l.split("\t") for l in stat.splitlines()) if len(p) == 3]
            if not files:
                continue
            diff = git(proj, "show", "--format=", "-U0", h, "--", "*.py", "*.js", "*.ts", "*.gd", "*.cs", "*.html")
            funcs = list(dict.fromkeys(re.findall(r"^@@[^@]*@@\s*(?:async\s+)?(?:def|class|function)?\s*([A-Za-z_]\w*)", diff, re.M)))[:8]
            it = full["item"] if full else item
            f = planner.features(it)
            jappend(PLAYBOOK, {"t": when[:19], "project": name, "commit": h, "item": it[:400], "kinds": f["kinds"], "words": f["words"],
                               "names": planner.item_terms(it)[0][:10], "plan": [], "plan_type": "backfill", "files": files[:8],
                               "funcs": funcs, "check": "", "mins": full.get("mins") if full else None,
                               "attempts": full.get("attempt") if full else None, "earlier_fail": ""})
            n += 1
    return {"status": "ok", "added": n, "total": len(jlines(PLAYBOOK))}


def recipes_for(item, n=2, project=None):
    recs = jlines(PLAYBOOK)
    if project:   # only this project's recipes: another project's files and language would mislead the planner
        name = os.path.basename(project.rstrip("\\/"))
        recs = [r for r in recs if r.get("project") == name]
    if not recs:
        return []
    f = planner.features(item)
    mine = set(f["words"]) | set(f["files"]) | {x.lower() for x in planner.item_terms(item)[0]}
    scored = []
    for r in recs:
        if r.get("item", "")[:200] == item[:200]:
            continue
        theirs = set(r.get("words", [])) | {x.lower() for x in r.get("names", [])}
        kind = len(set(r.get("kinds", [])) & set(f["kinds"]) - {"other"})
        overlap = len(mine & theirs) / max(1, min(len(mine), len(theirs)))
        sim = 0.35 * min(kind, 2) / 2 + 0.65 * overlap + (0.05 if r.get("attempts") == 1 else 0)
        if sim >= 0.4:
            scored.append((sim, r))
    scored.sort(key=lambda x: -x[0])
    return [dict(r, sim=round(s, 2)) for s, r in scored[:n]]


def recipes_text(item, n=2, limit=1400, project=None):
    out = []
    for r in recipes_for(item, n, project):
        how = "/".join(r["kinds"]) + (", %s min" % r["mins"] if r.get("mins") else "") + (", try %s" % r["attempts"] if r.get("attempts") else "")
        lines = ["- Item that passed (%s): %s" % (how, r["item"][:200])]
        lines += ["  " + s for s in r.get("plan", [])[:4]]
        if r.get("files"):
            lines.append("  Changed: %s%s" % (", ".join(r["files"][:4]), (" in " + ", ".join(r["funcs"][:4])) if r.get("funcs") else ""))
        if r.get("check"):
            lines.append("  Proved by: " + r["check"][:160])
        if r.get("earlier_fail"):
            lines.append("  The try before it failed: " + r["earlier_fail"][:160])
        out.append("\n".join(lines))
    txt = "\n".join(out)
    return txt[:limit]


def notes_file(bid):
    return NOTES if not bid or bid == lessonbook.SHARED else os.path.join(LEARN, "planner-notes", bid + ".md")


def planner_notes():
    own = store().active()["id"]
    t = "\n".join(x for x in (read(NOTES).strip(), read(notes_file(own)).strip() if own else "") if x)
    return ("\n\nExtra rules approved by the user:\n" + t) if t else ""


# ------------------------------------------------------------------ fine-tune dataset (logged only, never trained here)
CODE_SYS = "You implement ONE planned TODO item in the project shown. Answer with a unified git diff of the change."


def dataset_add(project, item, plan, ptype, commit, attempts):
    """Clean examples from passing items: the planner prompt -> the plan that led to the pass, and item + plan + code ->
    the diff that passed the loop's check. Standard chat JSONL ({"messages": [...]}); details in meta.jsonl, same order."""
    os.makedirs(DATASET, exist_ok=True)
    readme = os.path.join(DATASET, "README.md")
    if not os.path.exists(readme):
        with open(readme, "w", encoding="utf-8") as fh:
            fh.write("# Training examples from the TODO loop\n\nOnly items that passed (the item was ticked and the loop's check passed).\n\n"
                     "- plans.jsonl: planner system prompt + item + the code context it was shown -> the plan that worked.\n"
                     "- code.jsonl: item + plan + code context -> the git diff that passed.\n"
                     "- meta.jsonl: one line per example (file, project, commit, attempts, time).\n\n"
                     "Format: one JSON object per line, {\"messages\": [{\"role\": ..., \"content\": ...}, ...]}, the usual chat\n"
                     "fine-tuning format (Unsloth, Axolotl, LLaMA-Factory, OpenAI). Nothing is trained automatically.\n")
    meta_rows = jlines(os.path.join(DATASET, "meta.jsonl"))
    if any(m.get("commit") == commit and m.get("project") == os.path.basename(project.rstrip("\\/")) for m in meta_rows):
        return {"added": 0, "why": "already logged"}
    ctx = read(os.path.join(project, ".plan-context.md"))
    ctx = re.sub(r"\A# Item\n.*?\n\n", "", ctx, count=1, flags=re.S)
    added = []
    base = {"t": now(), "project": os.path.basename(project.rstrip("\\/")), "commit": commit, "attempts": attempts}
    if plan and ptype.startswith("direct") and ctx and len(ctx) < 200000 and re.match(r"(PLAN:|ALREADY DONE:)", plan):
        jappend(os.path.join(DATASET, "plans.jsonl"), {"messages": [
            {"role": "system", "content": planner.PROMPT},
            {"role": "user", "content": "TODO ITEM: " + item + "\n\n" + ctx},
            {"role": "assistant", "content": plan}]})
        jappend(os.path.join(DATASET, "meta.jsonl"), dict(base, file="plans.jsonl"))
        added.append("plans")
    diff = git(project, "show", "--format=", "HEAD", "--", ".", ":(exclude)TODO.md", ":(exclude)*.png", ":(exclude)*.jpg",
               ":(exclude)*.wav", ":(exclude)*.ogg", ":(exclude)*.mp3")
    if diff.strip() and len(diff) < 40000 and "Binary files" not in diff:
        user = "TODO ITEM: " + item + ("\n\nPLAN:\n" + plan if plan else "") + ("\n\n" + ctx[:120000] if ctx else "")
        jappend(os.path.join(DATASET, "code.jsonl"), {"messages": [
            {"role": "system", "content": CODE_SYS}, {"role": "user", "content": user}, {"role": "assistant", "content": diff}]})
        jappend(os.path.join(DATASET, "meta.jsonl"), dict(base, file="code.jsonl"))
        added.append("code")
    return {"added": len(added), "files": added}


def dataset_counts():
    out = {}
    for f in ("plans.jsonl", "code.jsonl"):
        p = os.path.join(DATASET, f)
        try:
            with open(p, encoding="utf-8") as fh:
                out[f] = sum(1 for l in fh if l.strip())
            out[f + "_mb"] = round(os.path.getsize(p) / 1e6, 2)
        except OSError:
            out[f] = 0
    out["dir"] = DATASET
    return out


# ------------------------------------------------------------------ self-written lessons
REFLECT_PROMPT = """You are the coding agent of an automated TODO loop, looking back at one of your own tasks that went wrong.
Find the ONE main mistake that wasted the most time or made it fail, and turn it into a lesson for your future self.
A good lesson is general (helps in other projects), concrete (names the command, check or habit), and says what to do
instead. If an existing lesson already covers it, sharpen that one instead of adding a near-duplicate.
Answer in exactly this form and nothing else:
LESSON NEW: <one or two short sentences>
   or
LESSON SHARPEN <number>: <the improved full text of that lesson, one to three sentences>
   or
LESSON NONE: <why no new lesson is needed>
RETRY:
- <at most 5 short lines for the next try at this same item: what was tried, what exactly failed, what to do differently.
   The next try starts from the last good code, so describe the approach, not the edits. Write RETRY: with nothing after it
   if the task did not fail.>"""


def do_reflect(a):
    task = read(os.path.join(LESSONS_DIR, "last-task.txt"))
    if not task.strip():
        return {"status": "fail", "why": "no last-task.txt"}
    item = read(a.item_file).strip() if a.item_file else ""
    # The lesson belongs to the model that did the try, also when another one runs by now.
    model = planner.tried_by(a.project, item, a.url)[0] if a.project else planner.model_now(a.url)
    s = book_store(model)
    s.pull()
    model = model or s.active()["model"]
    if not model:
        return {"status": "ok", "action": "none (no model name)", "lesson": ""}
    book = own_book(s, lessonbook.book_id(model), model)
    body, bid = book["lessons"], book["id"]
    shared = s.load(lessonbook.SHARED)["lessons"]
    numbered = "\n".join("%d. %s" % (i + 1, b) for i, b in enumerate(body)) or "(none yet)"
    user = ("LESSONS YOU ALREADY GET FROM THE SHARED LIST (do not repeat them, they have no number):\n" + "\n".join("- " + b for b in shared)
            + "\n\n" if shared else "") + "YOUR CURRENT LESSONS:\n" + numbered + "\n\nTHE TASK (" + (a.outcome or "") + "):\n" + task[-40000:]
    if a.dry:
        return {"status": "dry", "chars": len(user)}
    msgs = [{"role": "system", "content": REFLECT_PROMPT}, {"role": "user", "content": user}]
    ans, m = "", None
    for _ in range(2):
        ans = planner.ask(a.url, msgs, a.model, max_tokens=500)
        m = re.search(r"LESSON\s+(NEW|SHARPEN\s+(\d+)|NONE)\s*:\s*(.+?)(?=\n\s*RETRY:|\Z)", ans, re.S | re.I)
        if m:
            break
        msgs += [{"role": "assistant", "content": ans}, {"role": "user", "content": "Use exactly the form: LESSON NEW: ... / LESSON SHARPEN n: ... / LESSON NONE: ..., then RETRY:"}]
    if not m:
        return {"status": "fail", "why": "answer did not follow the form: " + ans[:160]}
    kind = m.group(1).upper().split()[0]
    text = re.sub(r"\s+", " ", m.group(3)).strip().strip('"')
    retry = ""
    rm = re.search(r"RETRY:\s*(.*)\Z", ans, re.S | re.I)
    if rm and a.failed:
        rl = [l.strip() for l in rm.group(1).splitlines() if l.strip().startswith(("-", "*")) or re.match(r"\d+[.)]", l.strip())]
        retry = "\n".join(rl[:5])
    out = {"status": "ok", "action": kind.lower(), "lesson": "", "model": model}
    f = planner.features(item) if item else {"kinds": []}
    metas = lesson_meta(body, bid)
    stamp = "(%s %d)" % (MONTHS[dt.date.today().month - 1], dt.date.today().day)
    if kind != "NONE" and 15 <= len(text) <= 700:
        if not re.search(r"\((%s) \d{1,2}\)\s*\.?$" % "|".join(MONTHS), text):
            text = text.rstrip(". ") + ". " + stamp
        s.backup("lesson", bid)
        if kind == "SHARPEN" and m.group(2) and 1 <= int(m.group(2)) <= len(body):
            i = int(m.group(2)) - 1
            body[i] = text
            metas[i] = dict(metas[i], text=text, sharpened=now(), kinds=sorted(set(metas[i].get("kinds") or []) | set(f["kinds"])))
            out["lesson"] = "%d. %s" % (i + 1, text)
            event("lesson_sharpened", n=i + 1, text=text, item=item[:200], model=model)
        else:
            if any(jac(text, b) >= 0.6 for b in body + shared):
                out.update(action="duplicate", lesson=text)
            else:
                body.append(text)
                metas.append({"text": text, "added": now(), "approx": False, "kinds": f["kinds"], "source": item[:200], "outcome": a.outcome,
                              "project": os.path.basename(a.project.rstrip("\\/")) if a.project else None})
                out["lesson"] = "%d. %s" % (len(body), text)
                event("lesson_added", n=len(body), text=text, item=item[:200], kinds=f["kinds"], model=model)
                if len(body) > CAP:
                    open(os.path.join(LEARN, "consolidate-now.flag"), "w").close()
        s.save(book)
        save_meta(metas, bid)
    if retry:
        with open(os.path.join(LESSONS_DIR, "retry-note.txt"), "w", encoding="utf-8") as fh:
            fh.write(retry + "\n")
        out["retry"] = retry
    return out


# ------------------------------------------------------------------ weekly consolidation
CONSOLIDATE_PROMPT = """You keep the lessons list of an automated coding agent short and useful. Merge lessons that say the
same thing into one (keep every concrete command, file name or number that makes it useful, keep the earliest (Mon N) date),
shorten each to at most three sentences, and order them most useful first. Do not invent new lessons and do not drop a lesson
unless it is merged into another. Answer with the numbered list only, then one line:
MERGED: <old numbers merged, like 3+7, 5+9+12, or none>"""


def do_consolidate(a):
    s = book_store()
    s.pull()
    book = own_book(s, s.active()["id"])
    body, bid = book["lessons"], book["id"]
    if not body:
        return {"status": "skip", "why": "no lessons"}
    rows = rows_of(jlines(HIST), bid)
    metas = lesson_meta(body, bid)
    bens = [lesson_benefit(m, rows) for m in metas]
    # At most 3 lessons are retired per consolidation, worst first; they are kept in learn\retired-lessons.md.
    drop = sorted([i for i, b in enumerate(bens) if b.get("verdict") == "no benefit"], key=lambda i: bens[i].get("delta", 0))[:3]
    keep = [i for i in range(len(body)) if i not in drop]
    dropped = [{"text": body[i], "benefit": bens[i]} for i in drop]
    kb, km = [body[i] for i in keep], [metas[i] for i in keep]
    numbered = "\n".join("%d. %s" % (j + 1, t) for j, t in enumerate(kb))
    if a.dry:
        return {"status": "dry", "would_drop": dropped, "lessons": len(body)}
    new = kb
    merged = "none"
    try:
        ans = planner.ask(a.url, [{"role": "system", "content": CONSOLIDATE_PROMPT}, {"role": "user", "content": numbered}], a.model, max_tokens=4000)
        cand = [re.match(r"^\s*\d+\.\s+(.*)$", l).group(1).strip() for l in ans.splitlines() if re.match(r"^\s*\d+\.\s+\S", l)]
        mm = re.search(r"MERGED:\s*(.+)", ans)
        merged = mm.group(1).strip() if mm else "?"
        # Sanity: a merge never grows the list, never loses more than half, and keeps most of the words.
        if cand and len(kb) * 0.5 <= len(cand) <= len(kb) and sum(map(len, cand)) >= 0.45 * sum(map(len, kb)):
            new = cand
        else:
            merged = "kept as it was (the model's merge looked wrong: %d -> %d lessons)" % (len(kb), len(cand))
    except Exception as e:  # noqa: BLE001
        merged = "kept as it was (the model did not answer: %s)" % e
    new = new[:CAP]
    nm = []
    for t in new:   # each merged lesson keeps the earliest date and all kinds of the lessons it came from
        src = [m for m in km if jac(t, m["text"]) >= 0.3] or [max(km, key=lambda m: jac(t, m["text"]))]
        dates = sorted(m["added"] for m in src if m.get("added"))
        nm.append({"text": t, "added": dates[0] if dates else None, "approx": any(m.get("approx") for m in src),
                   "kinds": sorted({k for m in src for k in (m.get("kinds") or [])}), "source": "merged" if len(src) > 1 else src[0].get("source"),
                   "project": src[0].get("project") if len({m.get("project") for m in src}) == 1 else None})
    bak = s.backup("consolidate", bid)
    if dropped:
        with open(os.path.join(LEARN, "retired-lessons.md"), "a", encoding="utf-8") as fh:
            for d in dropped:
                b = d["benefit"]
                fh.write("- %s  [retired %s: first-try pass %s -> %s over %s/%s look-alike items]\n" % (
                    d["text"], now()[:10], b.get("before"), b.get("after"), b.get("n_before"), b.get("n_after")))
    book["lessons"] = new
    s.save(book)
    save_meta(nm, bid)
    st = jload(STATE, {})
    st["last_consolidate"] = now()
    st.setdefault("models", {}).setdefault(bid, {})["last_consolidate"] = now()
    jsave(STATE, st)
    rep = {"t": now(), "before": len(body), "after": len(new), "dropped": dropped, "merged": merged, "backup": bak, "model": book["model"]}
    jappend(os.path.join(LEARN, "consolidations.jsonl"), rep)
    event("consolidated", before=len(body), after=len(new), dropped=len(dropped), merged=merged, model=book["model"])
    return dict(rep, status="ok")


# ------------------------------------------------------------------ daily self-review -> proposals for the user
SELFREVIEW_PROMPT = """You are the coding agent of an automated TODO loop doing your daily self-review. Below are your recent
failed tries, your pass rates by kind of item, the standing rules and lessons you already follow, and the extra planner rules.
Find the patterns behind the failures that the current rules do not fix, and propose at most 3 changes. The user approves or
rejects each one; nothing changes without approval, so only propose what you would defend with the evidence below.
Kinds of change:
- rule: a new standing rule every coding task follows (one to three sentences, concrete).
- planner: an extra rule for the planner that writes the plan before each try (one or two sentences).
- edit-lesson: replace lesson <number> with better text.
- drop-lesson: remove lesson <number> (it is wrong, outdated or never helps).
Answer in exactly this form, one block per proposal, and nothing else:
PROPOSAL
TYPE: rule|planner|edit-lesson|drop-lesson
TARGET: <lesson number, or - >
TITLE: <three to six words>
TEXT: <the exact new text; for drop-lesson write - >
WHY: <which failures it addresses, with counts>
If nothing is worth changing, answer: NO PROPOSALS: <why>"""


def failures_since(rows, since):
    return [r for r in rows if r.get("result") != "passed" and (ts(r.get("t", "")) or since) >= since]


def do_selfreview(a):
    s = book_store()
    s.pull()
    book = own_book(s, s.active()["id"])
    bid, shared = book["id"], s.load(lessonbook.SHARED)
    rows = rows_of(jlines(HIST), bid)      # only this model's own tries: another model's mistakes are not its lessons
    st = jload(STATE, {})
    mine = st.setdefault("models", {}).setdefault(bid, {})
    since = ts(mine.get("last_selfreview", "")) or (dt.datetime.now() - dt.timedelta(days=1))
    since = min(since, dt.datetime.now() - dt.timedelta(hours=24))
    fails = failures_since(rows, since)
    if not fails and not a.force:
        return {"status": "skip", "why": "no failures since the last review"}
    if not fails:
        fails = [r for r in rows if r.get("result") != "passed"][-12:]
    if not fails:
        return {"status": "skip", "why": "no failed tries of this model yet"}
    sc = scorecard(bid)
    body = book["lessons"]
    rules = "\n".join(l[:400] for l in shared["rules"] + book["rules"])
    lessons = "\n".join("%d. %s [%s]" % (i + 1, l["text"][:300], l["benefit"].get("verdict")) for i, l in enumerate(sc["lessons"]))
    kinds = "\n".join("- %s: %s first tries, first-try pass %s, %s min per try, %s repeat stops" % (
        k, v["first_tries"], ("%d%%" % round(100 * v["first_pass"])) if v["first_pass"] is not None else "-", v["mins"], v["repeat_stops"])
        for k, v in sc["by_kind"].items() if v["tries"])
    flist = "\n".join("- [%s] %s (%s, %s min, try %s): %s" % (r["t"][5:16], r["item"][:220], "/".join(r.get("kinds", [])),
                                                               r.get("mins"), r.get("attempt"), r.get("why", "")[:160]) for r in fails[-25:])
    pending = [p for p in jload(PROPOSALS, []) if p.get("status") == "pending" and p.get("book", bid) == bid]
    user = ("RECENT FAILED TRIES (%d):\n%s\n\nPASS RATES BY KIND (all time):\n%s\n\nSTANDING RULES:\n%s\n\nYOUR LESSONS [measured benefit]:\n%s\n\n"
            "LESSONS SHARED WITH EVERY MODEL (you cannot change these):\n%s\n\n"
            "EXTRA PLANNER RULES:\n%s\n\nPROPOSALS STILL WAITING FOR THE USER (do not repeat them):\n%s") % (
        len(fails), flist, kinds, rules, lessons or "(none yet)",
        "\n".join("- " + t[:300] for t in shared["lessons"]) or "(none)", planner_notes().strip() or "(none)",
        "\n".join("- " + p["title"] for p in pending) or "(none)")
    if a.dry:
        return {"status": "dry", "chars": len(user), "fails": len(fails)}
    ans = planner.ask(a.url, [{"role": "system", "content": SELFREVIEW_PROMPT}, {"role": "user", "content": user}], a.model, max_tokens=1200)
    props = []
    for blk in re.split(r"(?m)^\s*PROPOSAL\s*$", ans)[1:]:
        g = {k: (re.search(r"(?mi)^\s*%s:\s*(.*)$" % k, blk) or [None, ""])[1].strip() for k in ("TYPE", "TARGET", "TITLE", "TEXT", "WHY")}
        typ = g["TYPE"].lower().split("|")[0].strip()
        if typ not in ("rule", "planner", "edit-lesson", "drop-lesson"):
            continue
        tgt = re.search(r"\d+", g["TARGET"] or "")
        if typ in ("edit-lesson", "drop-lesson"):
            if not tgt or not 1 <= int(tgt.group()) <= len(body):
                continue
        elif len(g["TEXT"]) < 15:
            continue
        p = {"id": "p%s-%d" % (time.strftime("%m%d%H%M%S"), len(props) + 1), "t": now(), "status": "pending", "type": typ, "book": bid, "model": book["model"],
             "title": g["TITLE"][:80] or typ, "text": g["TEXT"][:700], "why": g["WHY"][:500]}
        if tgt and typ.endswith("lesson"):
            p["target"] = int(tgt.group())
            p["target_text"] = body[p["target"] - 1]
        props.append(p)
    allp = jload(PROPOSALS, [])
    allp.extend(props[:3])
    jsave(PROPOSALS, allp)
    st["last_selfreview"] = mine["last_selfreview"] = now()
    st["last_selfreview_note"] = ans.strip()[:300] if not props else ""
    jsave(STATE, st)
    event("selfreview", proposals=len(props[:3]), fails=len(fails), model=book["model"])
    return {"status": "ok", "proposals": len(props[:3]), "fails": len(fails), "answer": ans[:400] if not props else ""}


def proposal_book(s, p):
    """The book a proposal is about. Proposals from before every model had its own are about whichever book has that text."""
    if p.get("book"):
        return own_book(s, p["book"], p.get("model", ""))
    books = [s.load(lessonbook.SHARED)] + s.books()
    want = p.get("applied") if p.get("status") == "approved" else p.get("target_text")
    if want and p.get("type") != "planner":
        return max(books, key=lambda b: max([jac(want, x) for x in b["lessons"] + b["rules"]] or [0]))
    return books[0]


def lessons_for(p):
    """The numbered lessons a proposal has to be judged against (used by the mentor)."""
    s = book_store()
    return proposal_book(s, p)["lessons"] if s.ready() else []


def decide(pid, approve, by="", note=""):
    """Called by the dashboard. Approving applies the change (with a backup); rejecting only records it."""
    allp = jload(PROPOSALS, [])
    p = next((x for x in allp if x.get("id") == pid), None)
    if not p or p.get("status") != "pending":
        return False, "That proposal is not waiting any more."
    if by:
        p.update(by=by, by_note=note)
    if not approve:
        p.update(status="rejected", decided=now())
        jsave(PROPOSALS, allp)
        event("proposal_rejected", id=pid, title=p["title"])
        return True, "Rejected. Nothing changed."
    s = book_store()
    s.pull()
    book = proposal_book(s, p)
    body, bid = book["lessons"], book["id"]
    whom = "every model" if bid == lessonbook.SHARED else model_name(book["model"])
    stamp = "%s %d" % (MONTHS[dt.date.today().month - 1], dt.date.today().day)
    if p["type"] == "rule":
        s.backup("rule", bid)
        para = "**Standing rule: %s (self-review, approved %s).** %s" % (p["title"].rstrip("."), stamp, p["text"])
        book["rules"].append(para)
        s.save(book)
        msg = "Added the standing rule for %s. It counts from the next item." % whom
    elif p["type"] == "planner":
        os.makedirs(os.path.dirname(notes_file(bid)), exist_ok=True)
        with open(notes_file(bid), "a", encoding="utf-8") as fh:
            fh.write("- %s (approved %s)\n" % (p["text"].strip(), stamp))
        msg = "Added to the planner rules for %s. Its next plan uses it." % whom
    else:
        tt = p.get("target_text", "")
        idx = max(range(len(body)), key=lambda i: jac(tt, body[i])) if body else -1
        if idx < 0 or jac(tt, body[idx]) < 0.6:
            return False, "That lesson changed since the review; reject this and wait for the next review."
        s.backup(p["type"], bid)
        metas = lesson_meta(body, bid)
        if p["type"] == "drop-lesson":
            body.pop(idx)
            metas.pop(idx)
            msg = "Removed lesson %d." % (idx + 1)
        else:
            body[idx] = p["text"]
            metas[idx] = dict(metas[idx], text=p["text"], sharpened=now())
            msg = "Replaced lesson %d." % (idx + 1)
        s.save(book)
        save_meta(metas, bid)
    p.update(status="approved", decided=now())
    jsave(PROPOSALS, allp)
    event("proposal_approved", id=pid, title=p["title"], type=p["type"])
    return True, msg


# ------------------------------------------------------------------ scheduling and the dashboard view
def do_due(a):
    activate(planner.model_now(a.url))
    bid = store().active()["id"]
    if not bid:
        return {"status": "nothing due"}
    st = jload(STATE, {})
    out = {}
    cflag, sflag = os.path.join(LEARN, "consolidate-now.flag"), os.path.join(LEARN, "selfreview-now.flag")
    if "since" not in st:     # first run: start the clocks now
        st.update(since=now(), last_consolidate=now())
        jsave(STATE, st)
    mine = st.setdefault("models", {}).get(bid)
    if mine is None:          # a new model: its first self-review comes after a day of its own work
        mine = st["models"][bid] = {"last_consolidate": now(), "last_selfreview": now()}
        jsave(STATE, st)
    lc = ts(mine.get("last_consolidate", "")) or dt.datetime.now()
    if os.path.exists(cflag) or dt.datetime.now() - lc >= dt.timedelta(days=7):
        if os.path.exists(cflag):
            os.remove(cflag)
        a.force = True
        out["consolidate"] = do_consolidate(a)
    ls = ts(mine.get("last_selfreview", ""))
    if os.path.exists(sflag) or not ls or dt.datetime.now() - ls >= dt.timedelta(hours=20):
        forced = os.path.exists(sflag)
        if forced:
            os.remove(sflag)
        a.force = forced
        out["selfreview"] = do_selfreview(a)
    return dict(out, status="ok" if out else "nothing due")


def model_books():
    """One entry per model that has lessons or did tries, the one working now first."""
    s = store()
    if not s.ready():
        return []
    act, names, ps = s.active(), {}, periods()
    for r in jlines(HIST):
        m = modelwork.model_of(r, ps) if modelwork else r.get("model")
        if m and m != "?":
            names[lessonbook.book_id(m)] = m
    for b in s.books():
        names[b["id"]] = b["model"] or names.get(b["id"]) or b["id"]
    if act["id"]:
        names[act["id"]] = act["model"]
    state, out = jload(STATE, {}).get("models", {}), []
    for bid, m in names.items():
        b = s.load(bid)
        out.append({"id": bid, "model": m, "name": model_name(m), "active": bid == act["id"], "scorecard": scorecard(bid), "rules": b["rules"],
                    "planner_notes": read(notes_file(bid)), "state": state.get(bid, {})})
    short = [b["name"] for b in out]
    for b in out:
        if short.count(b["name"]) > 1 and modelwork:      # the same model in two builds of the same size
            title, _, quant = modelwork.label(b["model"])
            b["name"] = " \u00b7 ".join(x for x in (title, re.sub(r"^(?:[A-Z0-9]+-)+(?=I?Q)", "", quant)) if x)
    return sorted(out, key=lambda b: (not b["active"], -b["scorecard"]["overall"]["tries"]))


def view():
    sc = scorecard()
    st = jload(STATE, {})
    recs = jlines(PLAYBOOK)
    props = jload(PROPOSALS, [])
    return {"scorecard": sc, "books": model_books(), "state": st, "dataset": dataset_counts(),
            "playbook": {"count": len(recs), "recent": [{k: r.get(k) for k in ("t", "item", "kinds", "plan", "files", "funcs", "check", "mins", "attempts")}
                                                       for r in recs[-8:][::-1]]},
            "proposals": [p for p in props if p.get("status") == "pending"],
            "decided": [p for p in props if p.get("status") != "pending"][-10:][::-1],
            "consolidations": jlines(os.path.join(LEARN, "consolidations.jsonl"))[-5:][::-1],
            "events": jlines(EVENTS)[-30:][::-1],
            "planner_notes": read(NOTES),
            "flags": {"consolidate": os.path.exists(os.path.join(LEARN, "consolidate-now.flag")),
                      "selfreview": os.path.exists(os.path.join(LEARN, "selfreview-now.flag"))}}


def request(what):
    os.makedirs(LEARN, exist_ok=True)
    open(os.path.join(LEARN, what + "-now.flag"), "w").close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["pass", "reflect", "due", "consolidate", "selfreview", "scorecard", "playbook", "status", "backfill", "activate"])
    ap.add_argument("--project", default="")
    ap.add_argument("--item-file")
    ap.add_argument("--mins", type=float, default=0)
    ap.add_argument("--attempts", type=int, default=1)
    ap.add_argument("--failed", action="store_true")
    ap.add_argument("--outcome", default="")
    ap.add_argument("--url", default=URL)
    ap.add_argument("--model", default="")
    ap.add_argument("--data", default="", help="the data folder (default <repo>/data)")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    if a.data:
        set_data(a.data)
    os.makedirs(LEARN, exist_ok=True)
    try:
        if a.mode == "pass":
            r = do_pass(a)
        elif a.mode == "reflect":
            r = do_reflect(a)
        elif a.mode == "due":
            r = do_due(a)
        elif a.mode == "consolidate":
            r = do_consolidate(a)
        elif a.mode == "selfreview":
            r = do_selfreview(a)
        elif a.mode == "scorecard":
            r = scorecard()
        elif a.mode == "activate":
            r = {"switched": activate(planner.model_now(a.url)), "model": store().active()["model"]}
        elif a.mode == "backfill":
            r = backfill([p for p in a.project.split(";") if p])
        elif a.mode == "playbook":
            r = {"text": recipes_text(read(a.item_file).strip())}
        else:
            r = view()
    except Exception as e:  # noqa: BLE001
        r = {"status": "fail", "why": "%s: %s" % (type(e).__name__, e)}
    print(json.dumps(r, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
