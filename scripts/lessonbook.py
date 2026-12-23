"""Where the lessons live: one book for every model, one book per model.

    lessons/shared.md         standing rules and lessons every model gets
    lessons/models/<id>.md    the rules and lessons one model earned from its own failed and slow tries
    lessons/lessons.md        built from those two for the model that is working now; this is what the coding agent reads
    lessons/active-model.json which model lessons.md was built for

Only the numbered lines in lessons.md belong to the model; the shared lessons are "- " lines above them. A change made
in lessons.md itself (by hand, or by the loop's lessons cleanup) is taken over into the right book before the next build.
"""
import hashlib
import json
import os
import re
import shutil
import time

SHARED = "shared"
RULE = "**Standing rule"
SHARED_HEAD = "SHARED LESSONS (every model gets these)"
OLD_HEADS = re.compile(r"^(LESSONS|SHARED LESSONS \(.*\)|RULES FOR .*|LESSONS OF .*)$")


def book_id(model):
    s = re.sub(r"[^a-z0-9]+", "-", str(model or "").lower()).strip("-")[:90]
    return s + "-model" if s == SHARED else s


def _read(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return fh.read()
    except OSError:
        return ""


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)


def parse(text):
    """{"intro": [lines], "rules": [...], "shared": ["- " lessons], "lessons": [numbered lessons]}"""
    out = {"intro": [], "rules": [], "shared": [], "lessons": []}
    in_shared, last = False, None
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"^\d+\.\s+(\S.*)$", line)
        if m:
            out["lessons"].append(m.group(1).strip())
            in_shared, last = False, out["lessons"]
        elif s.startswith(RULE):
            out["rules"].append(s)
            last = None
        elif OLD_HEADS.match(s):
            in_shared, last = s.startswith("SHARED"), None
        elif in_shared and s.startswith("- "):
            out["shared"].append(s[2:].strip())
            last = out["shared"]
        elif s and last:                    # a wrapped line belongs to the lesson above
            last[-1] += " " + s
        elif last is None and not (in_shared and not s):
            out["intro"].append(line.rstrip())
    out["intro"] = re.sub(r"\n{3,}", "\n\n", "\n".join(out["intro"]).strip()).split("\n") if any(out["intro"]) else []
    return out


def _title(rule):
    return rule[len(RULE):].split("**")[0].split(" (")[0].strip(" :.").lower()


class Store:
    def __init__(self, lessons_dir, copied=None):
        self.dir = lessons_dir
        self.live = os.path.join(lessons_dir, "lessons.md")
        self.active_file = os.path.join(lessons_dir, "active-model.json")
        self.backups = os.path.join(lessons_dir, "backups")
        self.copied = copied                # called after every build (e.g. to copy lessons.md into the agent's rules)

    def path(self, bid):
        return os.path.join(self.dir, "shared.md") if bid == SHARED else os.path.join(self.dir, "models", bid + ".md")

    def ready(self):
        return os.path.exists(self.path(SHARED))

    def active(self):
        """{"model": full name, "id": book id, "sha": of the lessons.md we built}"""
        try:
            d = json.loads(_read(self.active_file) or "{}")
        except ValueError:
            d = {}
        return {"model": str(d.get("model") or ""), "id": book_id(d.get("model")), "sha": d.get("sha", "")}

    def load(self, bid):
        text = _read(self.path(bid)) if bid else ""
        p = parse(text)
        m = re.search(r"(?m)^Model: (.+)$", text)
        return {"id": bid, "model": "" if bid == SHARED else (m.group(1).strip() if m else ""), "rules": p["rules"], "lessons": p["lessons"],
                "intro": p["intro"]}

    def books(self):
        d = os.path.join(self.dir, "models")
        names = sorted(f[:-3] for f in os.listdir(d) if f.endswith(".md")) if os.path.isdir(d) else []
        return [self.load(b) for b in names]

    def save(self, book, build=True):
        bid = book["id"]
        if not bid:
            raise ValueError("no model name for these lessons")
        if bid == SHARED:
            head = book.get("intro") or ["# Lessons from earlier tasks"]
        else:
            head = ["# Lessons this model learned from its own tasks", "", "Model: " + book["model"]]
        lines = list(head)
        for r in book["rules"]:
            lines += ["", r]
        lines += ["", "LESSONS", ""] + ["%d. %s" % (i + 1, t) for i, t in enumerate(book["lessons"])]
        _write(self.path(bid), "\n".join(lines).rstrip() + "\n")
        if build and bid in (SHARED, self.active()["id"]):
            self.build(self.active()["model"])

    def backup(self, tag, bid=""):
        os.makedirs(self.backups, exist_ok=True)
        stamp, dst = time.strftime("%Y%m%d-%H%M%S"), ""
        for name, src in (("lessons", self.live), (bid, self.path(bid) if bid else "")):
            if src and os.path.exists(src):
                f = os.path.join(self.backups, "%s.before-%s-%s.md" % (name, tag, stamp))
                shutil.copyfile(src, f)
                dst = dst or f
        return dst

    def text(self, model):
        shared, own = self.load(SHARED), self.load(book_id(model))
        lines = list(shared["intro"]) or ["# Lessons from earlier tasks"]
        for r in shared["rules"]:
            lines += ["", r]
        if shared["lessons"]:
            lines += ["", SHARED_HEAD, ""] + ["- " + t for t in shared["lessons"]]
        if own["rules"]:
            lines += ["", "RULES FOR " + model]
            for r in own["rules"]:
                lines += ["", r]
        if own["lessons"]:
            lines += ["", "LESSONS OF " + model, ""] + ["%d. %s" % (i + 1, t) for i, t in enumerate(own["lessons"])]
        return "\n".join(lines) + "\n"

    def build(self, model):
        text = self.text(model)
        if _read(self.live) != text:
            _write(self.live, text)
        _write(self.active_file, json.dumps({"model": model, "sha": self._sha(text), "t": time.strftime("%Y-%m-%d %H:%M:%S")}))
        if self.copied:
            self.copied()

    @staticmethod
    def _sha(text):
        return hashlib.sha1(text.encode("utf-8")).hexdigest()

    def migrate(self, owner="", share=()):
        """The one list from before: standing rules (and the lesson numbers in share) go to every model, the other
        lessons to the model that learned them. Without a known model everything stays shared."""
        self.backup("models")
        p = parse(_read(self.live))
        bid = book_id(owner)
        own = [t for i, t in enumerate(p["lessons"], 1) if bid and i not in share]
        if own:
            self.save({"id": bid, "model": owner, "rules": [], "lessons": own}, build=False)
        self.save({"id": SHARED, "intro": p["intro"], "rules": p["rules"], "lessons": [t for t in p["lessons"] if t not in own]}, build=False)
        self.build(owner)

    def pull(self):
        """Takes over what somebody changed in lessons.md since we built it. Returns True when something was."""
        a, text = self.active(), _read(self.live)
        if a["sha"] == self._sha(text):
            return False
        p, shared, own = parse(text), self.load(SHARED), self.load(a["id"])
        self.backup("pull", a["id"])
        was = json.dumps([shared, own])
        if a["id"]:
            own["model"] = own["model"] or a["model"]
            if p["lessons"] and len(p["lessons"]) * 2 >= len(own["lessons"]):      # an emptied or cut-off file is not a wish
                own["lessons"] = p["lessons"]
        else:
            shared["lessons"] += [t for t in p["lessons"] if t not in shared["lessons"]]
        if p["shared"] and len(p["shared"]) * 2 >= len(shared["lessons"]):
            shared["lessons"] = p["shared"] + ([] if a["id"] else [t for t in p["lessons"] if t not in p["shared"]])
        for r in p["rules"]:
            if r in shared["rules"] or r in own["rules"]:
                continue
            for book in (own, shared):      # the same title with new text replaces the old rule
                i = next((i for i, x in enumerate(book["rules"]) if _title(x) == _title(r)), -1)
                if i >= 0:
                    book["rules"][i] = r
                    break
            else:
                shared["rules"].append(r)
        changed = json.dumps([shared, own]) != was
        if changed:
            self.save(shared, build=False)
            if a["id"] and (own["lessons"] or own["rules"]):
                self.save(own, build=False)
        self.build(a["model"])
        return changed

    def activate(self, model):
        """Makes lessons.md the list for this model. Returns True when another model's list was there before."""
        self.pull()
        a = self.active()
        if not model or book_id(model) == a["id"]:
            return False
        self.build(model)
        return True
