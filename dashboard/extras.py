"""Dashboard extras: metrics history, item history + ETA, Windows notifications, streaming chat,
and phone access over the home network with a PIN.

server.py calls init(...) with its own helpers, then uses the functions here.
"""
import hashlib
import html
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

import settings
import backend

HERE = os.path.dirname(os.path.abspath(__file__))
HIST_DIR = settings.HISTORY
NO_WINDOW = 0x08000000
G = {}  # filled by init(): CFG, proj, llama_status, control, slug, H (handler class)


def init(**kw):
    G.update(kw)


def save_cfg():
    settings.save()


# ------------------------------------------------------------------ 10. metrics history (1 hour, every 5 s)
METRICS = []


def metrics_sampler():
    while True:
        try:
            c = G["control"]
            pt = {"t": time.time(), "cpu": c._cpu["v"]}
            if psutil:
                vm = psutil.virtual_memory()
                pt["ram"] = round(vm.used / 1073741824, 2)
                pt["ram_total"] = round(vm.total / 1073741824, 1)
            for i, g in enumerate(c.gpus()):
                pt["g%d_mem" % i] = round((g["mem_used"] or 0) / 1024, 2)
                pt["g%d_util" % i] = g["util"]
                pt["g%d_name" % i] = g["name"]
            L = G["llama_status"]()
            pt["tps"] = L.get("tps") if L.get("busy") else 0
            pt["rtps"] = L.get("read_tps") if L.get("busy") else 0
            pt["ctx"] = L.get("prompt_tokens") if L.get("busy") else None
            METRICS.append(pt)
            del METRICS[:-720]
        except Exception:  # noqa: BLE001
            pass
        time.sleep(5)


# ------------------------------------------------------------------ 6. item history + ETA, 8. notifications
_hist_lock = threading.Lock()
_seen = {"init": set(), "notified": set()}


def hist_path(p):
    return os.path.join(HIST_DIR, G["slug"](p.path) + ".json")


def load_hist(p):
    try:
        with open(hist_path(p), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return []


def record_rounds(p):
    """Keeps every finished try in history\\<project>.json, so stats survive log restarts."""
    done = [r for r in p.rounds if r["result"] in ("passed", "failed")]
    if not done:
        return
    with _hist_lock:
        hist = load_hist(p)
        keys = {(h["start"], h["item"][:80]) for h in hist}
        added = False
        for r in done:
            k = (r["start"], r["item"][:80])
            if k in keys:
                continue
            try:
                mins = float(r["mins"]) if r["mins"] is not None else None
            except ValueError:
                mins = None
            hist.append({"start": r["start"], "item": r["item"], "attempt": r["attempt"], "result": r["result"],
                         "mins": mins, "why": r.get("why", ""), "commit": r.get("commit")})
            keys.add(k)
            added = True
        if added:
            os.makedirs(HIST_DIR, exist_ok=True)
            hist.sort(key=lambda h: h["start"])
            with open(hist_path(p), "w", encoding="utf-8") as fh:
                json.dump(hist[-2000:], fh, indent=1)


def history_view(p):
    hist = load_hist(p)
    t = p.todo()
    recent = [h for h in hist if h["mins"] is not None][-40:]
    passed = [h for h in recent if h["result"] == "passed"]
    eta = None
    if passed:
        # all minutes spent (failed tries included) per passed item, over the recent history
        per_item = sum(h["mins"] for h in recent) / max(1, len(passed))
        cur = p.rounds[-1] if p.rounds else None
        spent = 0
        if cur and cur["result"] == "running":
            try:
                spent = (time.time() - time.mktime(time.strptime(cur["start"], "%Y-%m-%d %H:%M:%S"))) / 60
            except ValueError:
                spent = 0
        left = max(0.0, t["open"] * per_item - min(spent, per_item * 0.9))
        eta = {"minutes_left": round(left, 1), "per_item": round(per_item, 1), "finish_at": time.time() + left * 60,
               "items_left": t["open"]}
    all_done = [h for h in hist if h["result"] == "passed"]
    return {"history": hist[-300:], "eta": eta,
            "stats": {"tries": len(hist), "passed": len(all_done), "failed": len(hist) - len(all_done),
                      "pass_rate": round(100 * len(all_done) / len(hist)) if hist else None,
                      "avg_pass_mins": round(sum(h["mins"] or 0 for h in all_done) / len(all_done), 1) if all_done else None}}


def toast(title, body):
    if not G["CFG"].get("notify", True):
        return
    x = ("<toast><visual><binding template='ToastGeneric'><text>%s</text><text>%s</text></binding></visual>"
         "<audio src='ms-winsoundevent:Notification.Default'/></toast>") % (html.escape(title[:120]), html.escape(body[:300]))
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
          "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null;"
          "$x = New-Object Windows.Data.Xml.Dom.XmlDocument; $x.LoadXml($env:QD_TOAST);"
          "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                         env={**os.environ, "QD_TOAST": x}, creationflags=NO_WINDOW,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:  # noqa: BLE001
        pass


def short_item(t):
    t = (t or "").replace("`", "")
    m = re.match(r"^([^:(.]{6,80})[:(.]", t)
    return (m.group(1) if m else t[:80]).strip()


def check_events(p):
    """Called after each log update. Sends one notification per new event (not for history at start-up)."""
    keyset = set()
    for r in p.rounds:
        if r["result"] in ("passed", "failed"):
            keyset.add(("round", r["start"], r["item"][:60], r["result"]))
    stops = [f for f in p.feed if f["kind"] == "stop" or (f["kind"] == "loop" and f["text"].startswith(("=== Run ended", "All TODO items")))]
    for f in stops[-5:]:
        keyset.add(("stop", f["t"], f["text"][:80]))
    for f in [f for f in p.feed if f["kind"] == "goal"][-5:]:
        keyset.add(("goal", f["t"], f["text"][:120]))
    if p.path not in _seen["init"]:
        _seen["init"].add(p.path)
        _seen["notified"] |= {(p.path,) + k for k in keyset}
        return
    for k in sorted(keyset, key=lambda k: k[1] or ""):
        kk = (p.path,) + k
        if kk in _seen["notified"]:
            continue
        _seen["notified"].add(kk)
        if k[0] == "round":
            r = next((x for x in p.rounds if x["start"] == k[1] and x["item"][:60] == k[2]), None)
            if not r:
                continue
            if r["result"] == "passed":
                toast("✅ %s finished an item" % settings.assistant_name(), "%s — passed in %s min (%s)" % (short_item(r["item"]), r["mins"], p.name))
            else:
                toast("❌ A try failed", "%s — %s" % (short_item(r["item"]), (r.get("why") or "")[:150]))
        elif k[0] == "goal":
            gm = re.match(r"Goal review (\d+) of up to (\d+).*?\((\d+) checks\)", k[2])
            pm = re.match(r"goal review: (\d+) of (\d+) checks pass", k[2])
            if gm and gm.group(1) == "1":
                toast("🎯 TODO list done: moving on to the goal", "Goal review 1 of up to %s: checking %s against %s checks" % (gm.group(2), p.name, gm.group(3)))
            elif gm:
                toast("🎯 Goal review %s of up to %s" % (gm.group(1), gm.group(2)), "Checking %s against %s checks" % (p.name, gm.group(3)))
            elif pm:
                toast("🎯 Goal: %s of %s checks pass" % (pm.group(1), pm.group(2)), "The model adds the next items for the rest (%s)" % p.name)
        elif k[0] == "stop":
            if k[2].startswith("STOPPED: Goal reached"):
                toast("🏆 Goal reached!", "Every goal check passes (%s)" % p.name)
            elif k[2].startswith("STOPPED"):
                toast("⏸ The TODO loop stopped — it may need you", k[2][9:200])
            elif k[2].startswith("All TODO items"):
                toast("🎉 Every TODO item is done", p.name)


# ------------------------------------------------------------------ 9. streaming chat
def chat_stream(handler, p, message, history, chat_messages, max_tokens=300):
    import urllib.request
    msgs = chat_messages(p, message, history)
    req = backend.chat_request(msgs, max_tokens, 0.7, stream=True)
    t0, n, thinking = time.time(), 0, False
    handler.send_response(200)
    handler.send_header("Content-Type", "text/plain; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Accel-Buffering", "no")
    handler.end_headers()
    try:
        with urllib.request.urlopen(req, timeout=900) as r:
            for line in r:
                line = line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    d = json.loads(data)
                except ValueError:
                    continue
                delta = (d.get("choices") or [{}])[0].get("delta", {}).get("content") or ""
                # hide <think>...</think> blocks from servers that stream them inside the content
                if "<think>" in delta:
                    thinking, delta = True, delta.split("<think>")[0]
                if thinking:
                    if "</think>" not in delta:
                        continue
                    thinking, delta = False, delta.split("</think>", 1)[1]
                n += 1
                if delta:
                    handler.wfile.write(delta.encode("utf-8"))
                    handler.wfile.flush()
        backend.note_chat_speed(n, time.time() - t0)
    except Exception as e:  # noqa: BLE001
        try:
            handler.wfile.write(("\n[error: %s]" % e).encode("utf-8"))
        except OSError:
            pass


# ------------------------------------------------------------------ 12. phone access (home network + PIN)
SESSIONS = {}
FAILS = {"n": 0, "until": 0}
LAN = {"srv": None, "ip": None}


def lan_cfg():
    return G["CFG"].setdefault("lan", {"enabled": False})


def lan_ip():
    if psutil:
        for name, addrs in psutil.net_if_addrs().items():
            if re.search(r"vEthernet|VirtualBox|VMware|Loopback|Bluetooth|WSL", name, re.I):
                continue
            for a in addrs:
                if a.family == socket.AF_INET:
                    try:
                        ip = ipaddress.ip_address(a.address)
                    except ValueError:
                        continue
                    if ip.is_private and not ip.is_loopback and not str(ip).startswith("169.254"):
                        return a.address
    return None


def is_local(handler):
    """This PC itself. The access-from-anywhere entrance also arrives from 127.0.0.1 (Tailscale), so it never counts."""
    return not getattr(handler, "REMOTE", False) and handler.client_address[0] in ("127.0.0.1", "::1")


def pin_hash(pin, salt):
    return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), bytes.fromhex(salt), 200000).hex()


def set_pin(pin):
    salt = secrets.token_hex(16)
    c = lan_cfg()
    c["salt"], c["pin_hash"] = salt, pin_hash(pin, salt)
    SESSIONS.clear()
    save_cfg()


def authorized(handler):
    if getattr(handler, "REMOTE", False):
        import remote
        return remote.authorized(handler)
    if is_local(handler):
        return True
    ck = handler.headers.get("Cookie") or ""
    m = re.search(r"qd_session=([0-9a-f]{32,})", ck)
    return bool(m and SESSIONS.get(m.group(1), 0) > time.time())


def login(handler, pin):
    c = lan_cfg()
    now = time.time()
    if now < FAILS["until"]:
        return None, "Too many wrong PINs. Try again in %d s." % (FAILS["until"] - now)
    if not c.get("pin_hash") or not secrets.compare_digest(pin_hash(pin or "", c["salt"]), c["pin_hash"]):
        FAILS["n"] += 1
        if FAILS["n"] >= 5:
            FAILS.update(n=0, until=now + 300)
        return None, "Wrong PIN."
    FAILS["n"] = 0
    tok = secrets.token_hex(24)
    SESSIONS[tok] = now + 30 * 86400
    return tok, "ok"


LOGIN_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Qwen Live</title><style>body{background:#0f1115;color:#e6e8ee;font:16px system-ui;display:flex;min-height:90vh;align-items:center;justify-content:center}
form{background:#171a21;border:1px solid #2a2f3a;border-radius:12px;padding:24px;width:280px;text-align:center}
input{width:100%;font-size:24px;text-align:center;letter-spacing:6px;padding:8px;margin:14px 0;background:#0c0e12;color:#fff;border:1px solid #2a2f3a;border-radius:8px}
button{width:100%;padding:10px;font-size:16px;background:#1f4f9c;color:#fff;border:0;border-radius:8px}#e{color:#ef5b5b;min-height:20px}</style></head>
<body><form onsubmit="go(event)"><div style="font-size:20px;font-weight:600">Qwen Live</div><div style="color:#8b93a5;font-size:13px">Enter the dashboard PIN</div>
<input id="p" type="password" inputmode="numeric" autocomplete="current-password" autofocus><button>Open</button><div id="e"></div></form>
<script>async function go(e){e.preventDefault();const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pin:document.getElementById('p').value})});
const d=await r.json();if(d.ok)location.href='/';else document.getElementById('e').textContent=d.msg;}</script></body></html>"""


def start_lan():
    from http.server import ThreadingHTTPServer
    stop_lan()
    ip = lan_ip()
    if not ip:
        return False, "No home-network address found."
    try:
        srv = ThreadingHTTPServer((ip, G["CFG"].get("port", 8765)), G["H"])
    except OSError as e:
        return False, str(e)
    srv.daemon_threads = True
    LAN.update(srv=srv, ip=ip)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return True, "http://%s:%d" % (ip, G["CFG"].get("port", 8765))


def stop_lan():
    if LAN["srv"]:
        try:
            LAN["srv"].shutdown()
            LAN["srv"].server_close()
        except Exception:  # noqa: BLE001
            pass
    LAN.update(srv=None, ip=None)


def firewall_rule_exists():
    try:
        out = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", "name=Qwen Dashboard (phone)"],
                             capture_output=True, timeout=10, creationflags=NO_WINDOW).stdout.decode("utf-8", "replace")
        return "Qwen Dashboard" in out
    except Exception:  # noqa: BLE001
        return False


def add_firewall_rule():
    """Opens a Windows admin (UAC) prompt that the user approves. Private networks, local subnet only."""
    port = G["CFG"].get("port", 8765)
    cmd = ('netsh advfirewall firewall add rule name="Qwen Dashboard (phone)" dir=in action=allow protocol=TCP '
           'localport=%d profile=private remoteip=localsubnet' % port)
    subprocess.Popen(["powershell", "-NoProfile", "-Command",
                      "Start-Process cmd -Verb RunAs -ArgumentList '/c %s'" % cmd.replace("'", "''")],
                     creationflags=NO_WINDOW)


def lan_view():
    c = lan_cfg()
    port = G["CFG"].get("port", 8765)
    return {"enabled": bool(c.get("enabled")), "has_pin": bool(c.get("pin_hash")), "running": LAN["srv"] is not None,
            "url": ("http://%s:%d" % (LAN["ip"], port)) if LAN["ip"] else None, "ip": lan_ip(),
            "firewall": firewall_rule_exists(), "sessions": len([v for v in SESSIONS.values() if v > time.time()])}
