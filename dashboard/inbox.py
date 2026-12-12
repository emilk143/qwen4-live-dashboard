"""Files you drop into the Talk chat (drag and drop, the paperclip / folder buttons, or Ctrl+V for a screenshot).

They are saved in the project's own _inbox folder (<project>/_inbox/<batch>/...). The folder is listed in the
project's local git exclude file (.git/info/exclude, never committed), so the TODO loop never commits it and never
moves it away when it undoes a failed try. The model gets to see them with your message:
  - images go to Qwen's vision (a few per message)
  - text and code files are read (within a size budget)
  - folders get a file list plus their most useful text files
You can then copy them into the project (only while the loop is stopped) or turn them into TODO tasks.
"""
import base64
import os
import re
import shutil
import time

import settings

INBOX = "_inbox"
IMG = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
TEXT = {".py", ".txt", ".md", ".json", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".html", ".htm", ".css", ".cs", ".gd", ".tscn",
        ".tres", ".cfg", ".ini", ".yaml", ".yml", ".toml", ".csv", ".ps1", ".bat", ".cmd", ".sh", ".lua", ".c", ".cpp", ".h",
        ".hpp", ".java", ".kt", ".rs", ".go", ".xml", ".svg", ".log", ".shader", ".glsl", ".hlsl", ".tmx", ".tsx", ".godot", ".rb", ".php", ".sql"}
MAX_FILE = 200 * 1024 * 1024
MAX_IMAGES = 4
MAX_IMAGE_BYTES = 8 * 1024 * 1024
TEXT_EACH = 12000
TEXT_TOTAL = 40000


def root(project):
    return os.path.join(project, INBOX)


def ensure_exclude(project):
    """Keeps _inbox out of git (local exclude file only; the project's .gitignore is not touched)."""
    gi = os.path.join(project, ".git", "info")
    if not os.path.isdir(os.path.join(project, ".git")):
        return
    os.makedirs(gi, exist_ok=True)
    ex = os.path.join(gi, "exclude")
    try:
        with open(ex, "r", encoding="utf-8", errors="replace") as fh:
            cur = fh.read()
    except OSError:
        cur = ""
    if "/" + INBOX + "/" not in cur.split():
        with open(ex, "a", encoding="utf-8") as fh:
            fh.write(("" if cur.endswith("\n") or not cur else "\n") + "/" + INBOX + "/\n")


def clean_rel(rel):
    parts = [p for p in re.split(r"[\\/]+", rel or "") if p not in ("", ".", "..")]
    parts = [re.sub(r'[<>:"|?*\x00-\x1f]', "_", p).strip() or "_" for p in parts]
    return os.path.join(*parts) if parts else None


def clean_batch(b):
    b = re.sub(r"[^\w.-]+", "_", b or "")[:60]
    return b or time.strftime("%Y%m%d-%H%M%S")


def save(project, batch, rel, data):
    rel = clean_rel(rel)
    if not rel:
        return None, "bad file name"
    if len(data) > MAX_FILE:
        return None, "file is too big (over 200 MB)"
    ensure_exclude(project)
    path = os.path.join(root(project), clean_batch(batch), rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return os.path.relpath(path, project).replace("\\", "/"), "ok"


def kind(name):
    e = os.path.splitext(name)[1].lower()
    return "image" if e in IMG else "text" if e in TEXT else "file"


def batch_files(project, batch):
    base = os.path.join(root(project), clean_batch(batch))
    out = []
    for r, _, files in os.walk(base):
        for f in files:
            p = os.path.join(r, f)
            out.append({"rel": os.path.relpath(p, base).replace("\\", "/"), "path": p, "size": os.path.getsize(p), "kind": kind(f)})
    out.sort(key=lambda x: x["rel"])
    return base, out


def listing(project):
    rt = root(project)
    try:
        names = sorted(os.listdir(rt), reverse=True)
    except OSError:
        names = []
    out = []
    for n in names[:30]:
        if os.path.isdir(os.path.join(rt, n)):
            _, files = batch_files(project, n)
            out.append({"batch": n, "files": [{k: v for k, v in f.items()} for f in files[:400]], "count": len(files)})
    return {"root": rt, "batches": out}


def _read_text(p, limit):
    try:
        with open(p, "rb") as fh:
            data = fh.read(limit + 1)
    except OSError:
        return ""
    t = data[:limit].decode("utf-8", "replace")
    return t + ("\n... (cut, the file is longer)" if len(data) > limit else "")


def message_parts(project, batch, text):
    """Builds the user message for the model: your words, then the attached files (images for vision, text read in)."""
    base, files = batch_files(project, batch)
    if not files:
        return text, ""
    where = "%s/%s" % (INBOX, clean_batch(batch))
    folders = sorted({f["rel"].split("/")[0] for f in files if "/" in f["rel"]})
    lines = ["%s attached %d file(s). They are saved in the project folder under %s/ ." % (settings.user_name().capitalize(), len(files), where)]
    if folders:
        lines.append("Folder(s): " + ", ".join(folders))
    lines.append("Files:")
    for f in files[:150]:
        lines.append("- %s (%s, %d KB)" % (f["rel"], f["kind"], max(1, f["size"] // 1024)))
    if len(files) > 150:
        lines.append("- ... and %d more" % (len(files) - 150))
    # text: README and docs first, then small files
    texts = [f for f in files if f["kind"] == "text"]
    texts.sort(key=lambda f: (0 if re.match(r"(?i)readme|.*\.md$", f["rel"].split("/")[-1]) else 1, f["size"]))
    budget = TEXT_TOTAL
    shown = []
    for f in texts:
        if budget < 500:
            break
        t = _read_text(f["path"], min(TEXT_EACH, budget))
        budget -= len(t)
        shown.append("\n--- %s ---\n%s" % (f["rel"], t))
    if len(shown) < len(texts):
        lines.append("(%d text file(s) not shown to keep the message small.)" % (len(texts) - len(shown)))
    content = [{"type": "text", "text": (text or "Have a look at what I attached.") + "\n\n" + "\n".join(lines) + "".join(shown)}]
    imgs = [f for f in files if f["kind"] == "image" and f["size"] <= MAX_IMAGE_BYTES][:MAX_IMAGES]
    for f in imgs:
        e = os.path.splitext(f["rel"])[1].lower().lstrip(".")
        mime = "image/jpeg" if e in ("jpg", "jpeg") else "image/" + e
        with open(f["path"], "rb") as fh:
            b64 = base64.b64encode(fh.read()).decode("ascii")
        content.append({"type": "text", "text": "Image: " + f["rel"]})
        content.append({"type": "image_url", "image_url": {"url": "data:%s;base64,%s" % (mime, b64)}})
    more = [f for f in files if f["kind"] == "image"][MAX_IMAGES:]
    if more:
        content[0]["text"] += "\n(%d more image(s) not shown: only %d go to you per message.)" % (len(more), MAX_IMAGES)
    note = "[attached: %s/ — %s]" % (where, ", ".join(f["rel"] for f in files[:12]) + (" ..." if len(files) > 12 else ""))
    return content, note


def copy_into(project, batch, dest):
    """Copies a dropped batch into a folder of the project (existing files are never overwritten)."""
    d = clean_rel(dest)
    if not d or d.split(os.sep)[0] in (INBOX, ".git"):
        return False, "Pick a folder inside the project, for example assets/images."
    base, files = batch_files(project, batch)
    if not files:
        return False, "Nothing to copy."
    target = os.path.join(project, d)
    copied, skipped = [], []
    for f in files:
        to = os.path.join(target, f["rel"])
        if os.path.exists(to):
            skipped.append(f["rel"])
            continue
        os.makedirs(os.path.dirname(to), exist_ok=True)
        shutil.copy2(f["path"], to)
        copied.append(f["rel"])
    msg = "Copied %d file(s) into %s/." % (len(copied), d.replace("\\", "/"))
    if skipped:
        msg += " Skipped %d that already exist there: %s" % (len(skipped), ", ".join(skipped[:8]))
    return True, msg
