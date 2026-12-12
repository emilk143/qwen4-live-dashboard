"""Optional GitHub link for Qwen Live.

Sign-in uses Git Credential Manager (ships with Git for Windows): it opens GitHub in the browser and keeps the
token in the Windows Credential Manager. This module never writes a token to disk; it asks Git for it when it
needs to call the GitHub API and keeps it only in memory for that call.

Per project (data/github.json, no secrets in it, never committed):
  mode      "local" (default) or "github"
  repo      "owner/name"
  push      "off" (default) | "branch" | "pr"   what happens after the loop commits a passing item
  branch    branch Qwen's work is pushed to (default "qwen/work")
  allow_main  must be true (explicit opt-in) before anything is pushed to the repo's default branch
"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request

import settings as _settings

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(_settings.DATA, "github.json")
NOWIN = 0x08000000  # CREATE_NO_WINDOW
_lock = threading.Lock()
_last = {}          # project -> {"head": sha, "t": time, "msg": str}
DEFAULT = {"mode": "local", "repo": "", "push": "off", "branch": "qwen/work", "allow_main": False}


def _run(args, cwd=None, timeout=60, env=None, inp=None):
    e = dict(os.environ, GCM_INTERACTIVE="never", GIT_TERMINAL_PROMPT="0")
    e.update(env or {})
    r = subprocess.run(args, cwd=cwd, capture_output=True, timeout=timeout, env=e, input=inp, creationflags=NOWIN)
    return r.returncode, (r.stdout or b"").decode("utf-8", "replace").strip(), (r.stderr or b"").decode("utf-8", "replace").strip()


# ---------------------------------------------------------------- settings
def _load():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def settings(project):
    s = dict(DEFAULT)
    s.update(_load().get(os.path.normcase(os.path.normpath(project)), {}))
    return s


def save_settings(project, new):
    with _lock:
        all_ = _load()
        key = os.path.normcase(os.path.normpath(project))
        cur = dict(DEFAULT)
        cur.update(all_.get(key, {}))
        for k in DEFAULT:
            if k in new:
                cur[k] = new[k]
        if cur["mode"] not in ("local", "github"):
            cur["mode"] = "local"
        if cur["push"] not in ("off", "branch", "pr"):
            cur["push"] = "off"
        cur["branch"] = clean_branch(cur["branch"]) or "qwen/work"
        cur["allow_main"] = bool(cur["allow_main"])
        all_[key] = cur
        os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
        with open(SETTINGS, "w", encoding="utf-8") as f:
            json.dump(all_, f, indent=2)
        return cur


def clean_branch(b):
    b = re.sub(r"[^A-Za-z0-9._/-]+", "-", (b or "").strip()).strip("/.-")
    return re.sub(r"/{2,}", "/", b)[:80]


# ---------------------------------------------------------------- sign-in (Git Credential Manager)
def gcm_ok():
    try:
        return _run(["git", "credential-manager", "--version"], timeout=15)[0] == 0
    except (OSError, subprocess.SubprocessError):
        return False


def accounts():
    try:
        rc, out, err = _run(["git", "credential-manager", "github", "list"], timeout=20)
    except (OSError, subprocess.SubprocessError):
        return []
    # GCM prints the account names on stderr
    names = [l.strip() for l in (out + "\n" + err).splitlines() if re.fullmatch(r"[A-Za-z0-9-]{1,39}", l.strip())]
    return names if rc == 0 else []


def login():
    """Opens a small console where Git Credential Manager signs in through the browser. Not blocking."""
    subprocess.Popen(["cmd", "/c", "title Connect GitHub && echo Sign in to GitHub in the browser window that opens. && "
                      "git credential-manager github login && echo. && echo Done. You can close this window. && pause"],
                     creationflags=subprocess.CREATE_NEW_CONSOLE)


def logout(user):
    if user not in accounts():
        return False, "That account is not connected."
    rc, out, err = _run(["git", "credential-manager", "github", "logout", user], timeout=30)
    return rc == 0, (out or err or "Disconnected.")


def _token(user=None):
    q = "protocol=https\nhost=github.com\n" + ("username=%s\n" % user if user else "") + "\n"
    rc, out, _ = _run(["git", "credential", "fill"], timeout=20, inp=q.encode())
    if rc != 0:
        return None
    for line in out.splitlines():
        if line.startswith("password="):
            return line[9:]
    return None


def api(path, method="GET", body=None, user=None):
    tok = _token(user)
    if not tok:
        raise RuntimeError("GitHub is not connected. Press Connect GitHub first.")
    req = urllib.request.Request("https://api.github.com" + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + tok, "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "qwen-live-dashboard"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("message", "")
        except Exception:
            msg = ""
        raise RuntimeError("GitHub said %s %s" % (e.code, msg)) from None


def status():
    acc = accounts()
    return {"gcm": gcm_ok(), "accounts": acc, "connected": bool(acc)}


def repos():
    out = api("/user/repos?per_page=100&sort=updated&affiliation=owner,collaborator,organization_member")
    return [{"full_name": r["full_name"], "private": r["private"], "default_branch": r["default_branch"],
             "description": r.get("description") or "", "updated": r.get("pushed_at")} for r in out]


# ---------------------------------------------------------------- projects
def remote_repo(project):
    """'owner/name' if the project's origin points at github.com."""
    try:
        rc, out, _ = _run(["git", "remote", "get-url", "origin"], cwd=project, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.match(r"(?:https://github\.com/|git@github\.com:)([^/]+/[^/]+?)(?:\.git)?/?$", out) if rc == 0 else None
    return m.group(1) if m else ""


def project_info(project):
    s = settings(project)
    rr = remote_repo(project)
    info = {"settings": s, "remote": rr, "is_git": os.path.isdir(os.path.join(project, ".git")), "last": _last.get(project)}
    try:
        info["branch"] = _run(["git", "branch", "--show-current"], cwd=project, timeout=15)[1]
    except (OSError, subprocess.SubprocessError):
        info["branch"] = ""
    return info


def clone(full_name, root):
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", full_name or ""):
        return False, "Pick a repository.", None
    name = full_name.split("/")[1]
    dest = os.path.join(root, name)
    if os.path.exists(dest):
        return False, "A folder called %s already exists in the projects folder." % name, None
    rc, out, err = _run(["git", "clone", "https://github.com/%s.git" % full_name, dest], timeout=900)
    if rc != 0:
        return False, err or out or "The clone failed.", None
    if not os.path.exists(os.path.join(dest, "TODO.md")):
        with open(os.path.join(dest, "TODO.md"), "w", encoding="utf-8") as fh:
            fh.write("# %s - build plan\n\n## Items\n\n" % name)
    save_settings(dest, {"mode": "github", "repo": full_name})
    return True, "Cloned %s into %s." % (full_name, dest), dest


def link(project, full_name):
    """Point a local project at a GitHub repo. Only adds origin when it has none; never rewrites history."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", full_name or ""):
        return False, "Pick a repository."
    if not os.path.isdir(os.path.join(project, ".git")):
        return False, "This project is not a git folder yet."
    cur = remote_repo(project)
    if cur and cur.lower() != full_name.lower():
        return False, "This project already pushes to %s. Change that in git yourself if you really want to move it." % cur
    if not cur:
        rc, out, err = _run(["git", "remote", "add", "origin", "https://github.com/%s.git" % full_name], cwd=project)
        if rc != 0:
            return False, err or out
    save_settings(project, {"mode": "github", "repo": full_name})
    return True, "Linked to %s." % full_name


def create_repo(project, name, private=True):
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", name or "").strip("-")
    if not name:
        return False, "Give the repository a name."
    r = api("/user/repos", "POST", {"name": name, "private": bool(private), "auto_init": False})
    return link(project, r["full_name"])


# ---------------------------------------------------------------- pushing
def _default_branch(repo):
    try:
        return api("/repos/" + repo)["default_branch"]
    except Exception:
        return "main"


def push(project, reason="asked from the dashboard", make_pr=None):
    """Push the committed HEAD to the configured branch (never the working tree, so it is safe while Qwen works)."""
    s = settings(project)
    repo = s["repo"] or remote_repo(project)
    if s["mode"] != "github" or not repo:
        return False, "This project is local only."
    if not remote_repo(project):
        return False, "The project has no GitHub remote yet. Link it first."
    base = _default_branch(repo)
    branch = s["branch"]
    if branch == base and not s["allow_main"]:
        return False, "Pushing straight to %s is off. Turn on 'Allow pushing to the main branch' first." % base
    rc, head, _ = _run(["git", "rev-parse", "HEAD"], cwd=project)
    if rc != 0:
        return False, "No commits yet."
    rc, out, err = _run(["git", "push", "origin", "HEAD:refs/heads/" + branch], cwd=project, timeout=300)
    if rc != 0:
        msg = (err or out).splitlines()[-1] if (err or out) else "push failed"
        if "rejected" in (err or "") and "non-fast-forward" in (err or ""):
            msg = "GitHub's %s has commits this PC doesn't. Nothing was overwritten; pull or pick another branch." % branch
        _last[project] = {"head": head, "t": time.time(), "msg": "Push failed: " + msg, "ok": False}
        return False, msg
    msg = "Pushed to %s on %s (%s)." % (branch, repo, reason)
    pr_url = None
    if (make_pr if make_pr is not None else s["push"] == "pr") and branch != base:
        try:
            owner = repo.split("/")[0]
            open_prs = api("/repos/%s/pulls?state=open&head=%s:%s" % (repo, owner, branch))
            if open_prs:
                pr_url = open_prs[0]["html_url"]
                msg += " The pull request is updated."
            else:
                pr = api("/repos/%s/pulls" % repo, "POST", {"title": "Qwen's work on %s" % branch, "head": branch, "base": base,
                                                               "body": "Items Qwen completed and checked locally. Review before merging."})
                pr_url = pr["html_url"]
                msg += " Opened a pull request."
        except RuntimeError as e:
            msg += " (Pull request: %s)" % e
    _last[project] = {"head": head, "t": time.time(), "msg": msg, "ok": True, "pr": pr_url}
    return True, msg


def auto_push_check(project, note=None):
    """Called every few seconds: if the project is set to push and HEAD moved since the last push, push it."""
    s = settings(project)
    if s["mode"] != "github" or s["push"] == "off":
        return
    try:
        rc, head, _ = _run(["git", "rev-parse", "HEAD"], cwd=project, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return
    if rc != 0:
        return
    last = _last.get(project)
    if last is None:
        _last[project] = {"head": head, "t": time.time(), "msg": "Watching for new passing items.", "ok": True}
        return
    if last["head"] == head or (not last.get("ok") and time.time() - last["t"] < 600):
        return
    ok, msg = push(project, "a passing item was committed")
    if note:
        note("GitHub: " + msg)
