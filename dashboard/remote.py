"""Access from anywhere (optional): a separate, private entrance for reaching Qwen Live away from home, through Tailscale.

Tailscale Serve forwards https://<pc>.<tailnet>.ts.net to this entrance on 127.0.0.1. Forwarded requests arrive from
127.0.0.1, so they must NEVER hit the normal port, which trusts this PC without asking. Everything on this port counts as
remote: it needs its own password, and PC-only settings stay PC-only. Never point Tailscale Serve at the normal port, and
never use Tailscale Funnel (that would be public).
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time

import extras
import settings

SESS_PATH = os.path.join(settings.DATA, "remote-sessions.json")   # only hashes of the sign-in tokens, so a restart keeps you signed in
DAYS = 30
HOST_OK = re.compile(r"[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63}){1,6}\.ts\.net")
MAX_FAILS, LOCK_S = 5, 300
COOKIE = "__Host-qd_remote"
ROUNDS = 600000
LOCK = threading.Lock()
FAILS = {"n": 0, "until": 0}
SRV = {"srv": None}
SESSIONS = {}


def cfg():
    return extras.G["CFG"].setdefault("remote", {"enabled": False})


def port():
    return int(cfg().get("port") or 8767)


def is_remote(handler):
    return bool(getattr(handler, "REMOTE", False))


def hosts():
    h = (cfg().get("host") or "").lower().rstrip(".")
    return ({h, h + ":443"} if h else set()) | {"127.0.0.1:%d" % port()}


def _hash(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), ROUNDS).hex()


def _tok_hash(tok):
    return hashlib.sha256(tok.encode("ascii")).hexdigest()


def _save_sessions():
    tmp = SESS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(SESSIONS, fh)
    os.replace(tmp, SESS_PATH)


def _load_sessions():
    SESSIONS.clear()
    try:
        with open(SESS_PATH, encoding="utf-8") as fh:
            SESSIONS.update({k: float(v) for k, v in json.load(fh).items() if float(v) > time.time()})
    except (OSError, ValueError, AttributeError, TypeError):
        pass


def set_password(pw):
    salt = secrets.token_hex(16)
    h = _hash(pw, salt)
    with LOCK:
        cfg().update(salt=salt, pw_hash=h)
        SESSIONS.clear()
        _save_sessions()
        FAILS.update(n=0, until=0)
        extras.save_cfg()


def set_host(host):
    """The address "tailscale serve status" shows for this PC. Returns (ok, message)."""
    host = re.sub(r"^https?://", "", str(host or "").strip().lower()).split("/")[0].rstrip(".")
    if host and not HOST_OK.fullmatch(host):
        return False, "That is not a Tailscale address (they end in .ts.net)."
    cfg()["host"] = host
    extras.save_cfg()
    return True, "Address saved."


def sign_out_all():
    with LOCK:
        SESSIONS.clear()
        _save_sessions()


def _token(handler):
    m = re.search(r"(?:^|;\s*)" + re.escape(COOKIE) + r"=([0-9a-f]{64})(?:;|$)", handler.headers.get("Cookie") or "")
    return m.group(1) if m else None


def _right_person(handler):
    """Tailscale Serve adds the signed-in Tailscale account (and strips faked copies). With remote.login set, only that account may go on."""
    want = (cfg().get("login") or "").strip().lower()
    return not want or (handler.headers.get("Tailscale-User-Login") or "").strip().lower() == want


def authorized(handler):
    tok = _token(handler)
    return bool(tok and _right_person(handler) and SESSIONS.get(_tok_hash(tok), 0) > time.time())


def login(handler, pw):
    if not _right_person(handler):
        return None, "This Tailscale account can't open Qwen Live."
    with LOCK:    # one try at a time, so parallel guesses can't slip past the lock
        now = time.time()
        if now < FAILS["until"]:
            return None, "Too many wrong tries. Try again in %d seconds." % (FAILS["until"] - now + 1)
        c = cfg()
        if not c.get("pw_hash") or len(pw) > 200 or not hmac.compare_digest(_hash(pw, c["salt"]), c["pw_hash"]):
            FAILS["n"] += 1
            if FAILS["n"] >= MAX_FAILS:
                FAILS.update(n=0, until=now + LOCK_S)
            return None, "Wrong password."
        FAILS["n"] = 0
        tok = secrets.token_hex(32)
        for k in [k for k, v in SESSIONS.items() if v <= now]:
            SESSIONS.pop(k)
        SESSIONS[_tok_hash(tok)] = now + DAYS * 86400
        _save_sessions()
        return tok, "ok"


def logout(handler):
    tok = _token(handler)
    if tok:
        with LOCK:
            if SESSIONS.pop(_tok_hash(tok), None):
                _save_sessions()


def cookie(tok):
    return "%s=%s; Path=/; Max-Age=%d; HttpOnly; Secure; SameSite=Strict" % (COOKIE, tok or "", DAYS * 86400 if tok else 0)


def start():
    from http.server import ThreadingHTTPServer
    stop()
    if not cfg().get("pw_hash"):
        return False, "Set a password first."
    _load_sessions()
    H = type("RemoteH", (extras.G["H"],), {"REMOTE": True, "timeout": 60})
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port()), H)
    except OSError as e:
        return False, str(e)
    srv.daemon_threads = True
    SRV["srv"] = srv
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return True, "http://127.0.0.1:%d" % port()


def stop():
    if SRV["srv"]:
        SRV["srv"].shutdown()
        SRV["srv"].server_close()
    SRV["srv"] = None


def view():
    c = cfg()
    return {"enabled": bool(c.get("enabled")), "has_password": bool(c.get("pw_hash")), "running": SRV["srv"] is not None, "port": port(),
            "url": "https://" + c["host"] if c.get("host") else None,
            "sessions": len([v for v in SESSIONS.values() if v > time.time()])}


LOGIN_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in - Qwen Live</title><style>*{box-sizing:border-box}body{margin:0;background:#0f1115;color:#e6e8ee;font:16px system-ui;display:flex;min-height:100vh;align-items:center;justify-content:center;padding:16px}
form{background:#171a21;border:1px solid #2a2f3a;border-radius:14px;padding:24px;width:100%;max-width:340px}
h1{font-size:22px;margin:0 0 4px}p{color:#9aa3b5;font-size:14px;margin:0 0 18px}label{font-size:14px;display:block;margin-bottom:6px}
input[type=password]{width:100%;font-size:18px;padding:12px;background:#0c0e12;color:#fff;border:1px solid #3a4150;border-radius:8px}
button{width:100%;margin-top:14px;padding:13px;font-size:17px;font-weight:600;background:#2a62bd;color:#fff;border:0;border-radius:8px}button:disabled{opacity:.6}
#e{color:#ff7b7b;min-height:22px;margin-top:12px;font-size:14px}</style></head>
<body><form onsubmit="go(event)"><h1>Qwen Live</h1><p>Sign in to see and control Qwen.</p>
<input type="text" name="username" value="qwen-live" autocomplete="username" hidden>
<label for="p">Password</label><input id="p" type="password" autocomplete="current-password" autofocus required>
<button id="b">Sign in</button><div id="e" role="alert"></div></form>
<script>async function go(e){e.preventDefault();const b=document.getElementById('b'),m=document.getElementById('e');b.disabled=true;m.textContent='';
try{const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:document.getElementById('p').value})});
const d=await r.json();if(d.ok){location.href='/';return}m.textContent=d.msg||d.error||'Could not sign in.'}catch(x){m.textContent='Could not reach the PC.'}b.disabled=false}</script></body></html>"""
