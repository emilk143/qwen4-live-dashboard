"""Paid engines (optional): a small relay on the model server's own port, so Cline, the TODO loop, the planner and the chat
keep talking to the same address while a bigger model does the work. Nothing here runs unless you pick an engine.

Engines: deepseek (DeepSeek V4.1 Flash) and sonnet (Claude Sonnet 5.5), each with your own API key. Prices, model names and
spending limits are in data/engine-prices.json (made when you first change a limit; the built-in ones are DEFAULTS below).
Every answer is counted from the token numbers the provider reports, in data/history/engine-usage.jsonl.

A reached limit, a refused key, an empty balance or a long outage switches back to your own model: the relay gives the port
back, starts the server mode that ran last and leaves data/engine-alert.json for the dashboard to show.

    python dashboard/engine_relay.py status       what is spent and allowed (sends nothing)
    python dashboard/engine_relay.py serve --engine sonnet      what Qwen Live runs when you pick that engine

Two things worth knowing:
- Claude goes through Anthropic's own Messages API, not their OpenAI-compatible address: only the first one can cache, and
  a coding loop resends most of its text every time.
- Both providers want the model's earlier thinking back during a task. Claude's is signed, so it is kept here in memory.
"""
import argparse
import collections
import datetime
import hashlib
import http.client
import http.server
import json
import os
import re
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import keystore  # noqa: E402
import settings as cfgmod  # noqa: E402

STATE = os.path.join(cfgmod.DATA, "engine-state.json")            # which paid engine is on right now
PRICES = os.path.join(cfgmod.DATA, "engine-prices.json")
ALERT = os.path.join(cfgmod.DATA, "engine-alert.json")
USAGE = os.path.join(cfgmod.HISTORY, "engine-usage.jsonl")
MENTOR_USAGE = os.path.join(cfgmod.HISTORY, "mentor-usage.jsonl")
LOG = os.path.join(cfgmod.DATA, "logs", "engine-relay.log")
LAST_LAUNCHER = os.path.join(cfgmod.DATA, "last-launcher.json")
IDS = API_IDS = ("deepseek", "sonnet")
HOSTS = {"deepseek": "api.deepseek.com", "sonnet": "api.anthropic.com"}   # a key never goes anywhere else
KEY_NAME = {"deepseek": "deepseek", "sonnet": "anthropic"}
LOCAL = r"(127\.0\.0\.1|localhost)(:\d+)?"
CONTEXT = 96000      # what the loop is told: it tidies up its conversation in time, which also keeps the bill down

DEFAULTS = {
    "_about": "Prices in $ per million tokens. Limits are in $. Change limits in Qwen Live > Control > Paid engines, or here.",
    "deepseek": {
        "label": "DeepSeek V4.1 Flash", "model": "deepseek-flash", "base": "https://api.deepseek.com",
        "fresh": 0.30, "cached": 0.006, "cache_write": 0.0, "out": 1.20,
        "offpeak_factor": 0.5, "peak_utc_weekdays": [[1, 4], [6, 10]],
        "cap_day": 5.0, "cap_project": 25.0, "max_tokens": 32000,
        "source": "https://api-docs.deepseek.com/quick_start/pricing/ read Dec 21, 2026"},
    "sonnet": {
        "label": "Claude Sonnet 5.5", "model": "claude-sonnet-5-5", "base": "https://api.anthropic.com",
        "fresh": 2.0, "cached": 0.10, "cache_write": 2.50, "out": 10.0,
        "cap_day": 5.0, "cap_project": 25.0, "max_tokens": 32000,
        # Cline's thinking level -> Claude's effort. Anthropic advises medium for coding agents on this model.
        "effort": {"none": "low", "minimal": "low", "low": "low", "medium": "medium", "high": "medium", "xhigh": "high"},
        "source": "Anthropic's model table, read Dec 21, 2026"},
}
_secrets = set()


# ------------------------------------------------------------------ small helpers
def redact(s):
    s = str(s)
    for k in _secrets:
        if k:
            s = s.replace(k, "[key]")
    s = re.sub(r"(?i)(bearer|x-api-key:?)\s+\S+", r"\1 [key]", s)
    return re.sub(r"\b(sk-|tskey-|rpa_)[\w*-]+", "[key]", s)


def log(msg):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        if os.path.exists(LOG) and os.path.getsize(LOG) > 2_000_000:
            os.replace(LOG, LOG + ".old")
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), redact(msg)))
    except OSError:
        pass


def read_json(path, default=None):
    for n in range(10):
        try:
            with open(path, encoding="utf-8-sig") as f:
                return json.load(f)
        except PermissionError:          # Windows: being replaced by another process right now
            time.sleep(0.05)
        except (OSError, ValueError):
            return default
    return default


def write_json(path, d):
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2)
    for n in range(20):
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if n == 19:
                raise
            time.sleep(0.05)


# ------------------------------------------------------------------ settings
def _pos(v, default):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 100000 else default


def settings():
    """Prices and limits. A missing, broken or zero number falls back to the built-in one: a paid engine always has limits."""
    d = read_json(PRICES, {})
    out = {}
    for e in API_IDS:
        c = dict(DEFAULTS[e])
        got = d.get(e) if isinstance(d, dict) else None
        if isinstance(got, dict):
            c.update(got)
        for k in ("fresh", "cached", "out", "cap_day", "cap_project", "max_tokens"):
            c[k] = _pos(c.get(k), DEFAULTS[e][k])
        c["cache_write"] = _pos(c.get("cache_write"), DEFAULTS[e]["cache_write"])
        out[e] = c
    return out


def set_caps(engine, day, project):
    if engine not in API_IDS:
        return False, "Unknown engine."
    try:
        day, project = round(float(day), 2), round(float(project), 2)
    except (TypeError, ValueError):
        return False, "Type the limits as numbers."
    if not (0 < day <= 1000 and 0 < project <= 5000):      # also refuses NaN
        return False, "A limit must be above $0 (at most $1,000 a day and $5,000 a project)."
    d = read_json(PRICES, None)
    if not isinstance(d, dict):
        d = json.loads(json.dumps(DEFAULTS))
    if not isinstance(d.get(engine), dict):
        d[engine] = dict(DEFAULTS[engine])
    d[engine].update(cap_day=day, cap_project=project)
    write_json(PRICES, d)
    return True, "Limits saved: $%g a day, $%g a project." % (day, project)


def remote():
    """The paid engine that should be on right now, or None."""
    return (read_json(STATE, {}) or {}).get("remote")


def set_remote(engine):
    if remote() == engine:
        return
    write_json(STATE, {"remote": engine, "t": time.strftime("%Y-%m-%d %H:%M:%S")})


def local_launcher():
    """The server mode to go back to: the one that ran last, else the first one in config.json."""
    ls = [l for l in cfgmod.CFG.get("launchers") or [] if isinstance(l, dict) and l.get("command")]
    last = (read_json(LAST_LAUNCHER, {}) or {}).get("id")
    return next((l for k, l in enumerate(ls) if str(l.get("id") or k) == last), ls[0] if ls else None)


# ------------------------------------------------------------------ keys (Windows Credential Manager)
def get_key(engine):
    k = keystore.get(KEY_NAME[engine])
    if k:
        _secrets.add(k)
    return k


def no_place():
    """'' when a relay can take the model server's port on this PC, else why not."""
    if os.name != "nt":
        return "Paid engines need Windows for now"
    if urllib.parse.urlsplit(cfgmod.server_url()).hostname not in ("127.0.0.1", "localhost"):
        return "The model server is not on this PC, so there is no port to take over"
    if not local_launcher():
        return "Make a server mode in the Setup tab first, so there is a way back to your own model"
    return ""


def not_ready(engine):
    """'' when this engine can be switched on, else what is missing."""
    try:
        return no_place() or ("" if get_key(engine) else "No %s key yet" % ("DeepSeek" if engine == "deepseek" else "Claude"))
    except OSError as e:
        return "Windows Credential Manager did not answer (%s)" % type(e).__name__


# ------------------------------------------------------------------ spending
def rate_factor(c, now=None):
    """1 at peak hours, the off-peak factor otherwise (only for providers with peak hours). Chinese holidays count as peak
    here, so the count can be a little high, never low."""
    if not c.get("peak_utc_weekdays"):
        return 1.0
    t = datetime.datetime.fromtimestamp(now or time.time(), datetime.timezone.utc)
    h = t.hour + t.minute / 60.0
    peak = t.weekday() < 5 and any(a <= h < b for a, b in c["peak_utc_weekdays"])
    return 1.0 if peak else float(c.get("offpeak_factor", 1.0))


def cost(c, u, now=None):
    return rate_factor(c, now) * (u["in"] * c["fresh"] + u["cached"] * c["cached"] + u["cache_write"] * c["cache_write"]
                                  + u["out"] * c["out"]) / 1e6


def proj_key(p):
    return os.path.basename(str(p or "").rstrip("\\/")).lower()


class Ledger:
    """Running totals of a .jsonl spend log. Reads only what was added since the last look."""
    def __init__(self, path, who):
        self.path, self.who, self.pos = path, who, 0
        self.day, self.project = collections.Counter(), collections.Counter()
        self.lock = threading.Lock()

    def read(self):
        with self.lock:
            try:
                if os.path.getsize(self.path) < self.pos:      # the file was replaced by a shorter one: count again
                    self.pos = 0
                    self.day.clear()
                    self.project.clear()
                with open(self.path, "rb") as f:
                    f.seek(self.pos)
                    data = f.read()
            except FileNotFoundError:
                return self
            data = data[:data.rfind(b"\n") + 1]
            self.pos += len(data)
            for line in data.splitlines():
                try:
                    r = json.loads(line)
                    c, w = float(r.get("cost") or 0), self.who(r)
                except (ValueError, TypeError, AttributeError):
                    continue
                self.day[(str(r.get("ts", ""))[:10], w)] += c
                self.project[(proj_key(r.get("project")), w)] += c
            return self


_ledgers = {}


def ledger(path, who):
    if path not in _ledgers:
        _ledgers[path] = Ledger(path, who)
    return _ledgers[path].read()


def engine_ledger():
    return ledger(USAGE, lambda r: r.get("engine"))


def mentor_ledger():
    return ledger(MENTOR_USAGE, lambda r: "mentor")


def today():
    return time.strftime("%Y-%m-%d")


def over_cap(engine, project, extra=0.0):
    """'' while there is room, else which limit is reached. `extra` = what the next request may cost at least."""
    c, l = settings()[engine], engine_ledger()
    d, p = l.day[(today(), engine)], l.project[(proj_key(project), engine)]
    if d + extra >= c["cap_day"]:
        return "today's %s limit of $%g is reached ($%.2f used)" % (c["label"], c["cap_day"], d)
    if p + extra >= c["cap_project"]:
        return "the %s limit of $%g for %s is reached ($%.2f used)" % (c["label"], c["cap_project"], os.path.basename(str(project).rstrip("\\/")) or "this project", p)
    return ""


_write_lock = threading.Lock()


def record(engine, project, u, est=False):
    c = settings()[engine]
    row = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "role": "engine", "engine": engine,
           "project": os.path.basename(str(project or "").rstrip("\\/")), "model": c["model"], "in": u["in"], "cached": u["cached"],
           "cache_write": u["cache_write"], "out": u["out"], "cost": round(cost(c, u), 6)}
    if est:
        row["estimated"] = True          # the answer was cut off before the provider sent its numbers
    with _write_lock:
        os.makedirs(os.path.dirname(USAGE), exist_ok=True)
        with open(USAGE, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    return row


# ------------------------------------------------------------------ what the dashboard shows
def relay_health(port=None, timeout=1.0):
    """{'engine', 'label', ...} when our relay answers on Qwen's port, else None."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % (port or cfgmod.server_port()), timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8")).get("relay")
    except Exception:  # noqa: BLE001
        return None


def view(project, live=None):
    s, el, ml = settings(), engine_ledger(), mentor_ledger()
    d, p = today(), proj_key(project)
    day = {e: el.day[(d, e)] for e in API_IDS}
    day["mentor"] = ml.day[(d, "mentor")]
    pro = {e: el.project[(p, e)] for e in API_IDS}
    pro["mentor"] = ml.project[(p, "mentor")]
    opts = [{"id": e, "label": s[e]["label"], "why": not_ready(e), "has_key": keystore.has(KEY_NAME[e]), "cap_day": s[e]["cap_day"],
             "cap_project": s[e]["cap_project"], "day": round(day[e], 4), "project": round(pro[e], 4)} for e in API_IDS]
    a = read_json(ALERT, None)
    back = local_launcher() or {}
    return {"live": live, "options": opts, "day": {k: round(v, 4) for k, v in day.items()}, "day_total": round(sum(day.values()), 4),
            "project": {k: round(v, 4) for k, v in pro.items()}, "project_total": round(sum(pro.values()), 4),
            "project_name": os.path.basename(str(project or "").rstrip("\\/")), "back_to": back.get("label") or back.get("id") or "",
            "alert": a if isinstance(a, dict) and not a.get("seen") else None}


def clear_alert():
    a = read_json(ALERT, None)
    if isinstance(a, dict) and not a.get("seen"):
        write_json(ALERT, dict(a, seen=True))


def current_project():
    """The project of the running loop, else the one open in Qwen Live."""
    try:
        import psutil
        for pr in psutil.process_iter(["name"]):
            if (pr.info["name"] or "").lower() in ("powershell.exe", "pwsh.exe"):
                try:
                    cmd = " ".join(pr.cmdline())
                except psutil.Error:
                    continue
                if os.path.normcase(cfgmod.LOOP_SCRIPT) in os.path.normcase(cmd):
                    m = re.search(r'-Project\s+"?([^"]+?)"?(\s+-|$)', cmd)
                    if m:
                        return m.group(1)
    except ImportError:
        pass
    return (read_json(cfgmod.CFG_PATH, {}) or {}).get("project", "")


# ------------------------------------------------------------------ translation: OpenAI chat -> each provider
def parts_of(content):
    """Message content as a list of ('text', str) / ('image', url)."""
    if isinstance(content, str):
        return [("text", content)] if content else []
    out = []
    for p in content or []:
        if isinstance(p, str):
            out.append(("text", p))
        elif isinstance(p, dict):
            if p.get("type") == "image_url":
                u = p.get("image_url")
                out.append(("image", u.get("url", "") if isinstance(u, dict) else str(u)))
            elif p.get("text"):
                out.append(("text", str(p["text"])))
    return out


def text_of(content):
    return "\n".join(v for k, v in parts_of(content) if k == "text")


def no_thinking(b):
    return (b.get("chat_template_kwargs") or {}).get("enable_thinking") is False or b.get("reasoning_effort") == "none"


def msg_key(text, calls):
    """Names an assistant message so that its thinking can be found again: by its tool calls, else by its text."""
    if calls:
        return "c:" + ",".join(str(i) for i in calls)
    return "t:" + hashlib.sha256((text or "").strip().encode("utf-8")).hexdigest()


class Memory:
    """The newest assistant answers, whole, so that their thinking can go back unchanged."""
    def __init__(self, n=3000):
        self.d, self.n, self.lock = collections.OrderedDict(), n, threading.Lock()

    def put(self, k, v):
        with self.lock:
            self.d[k] = v
            self.d.move_to_end(k)
            while len(self.d) > self.n:
                self.d.popitem(last=False)

    def get(self, k):
        with self.lock:
            return self.d.get(k)


def call_ids(m):
    return [t.get("id") for t in m.get("tool_calls") or []]


def deepseek_body(b, c, mem):
    out = {k: b[k] for k in ("tools", "stop", "response_format") if b.get(k)}
    if b.get("tools") and b.get("tool_choice"):
        out["tool_choice"] = b["tool_choice"]
    out["model"] = c["model"]
    out["max_tokens"] = int(min(b.get("max_tokens") or b.get("max_completion_tokens") or c["max_tokens"], c["max_tokens"]))
    think = not no_thinking(b)
    out["thinking"] = {"type": "enabled" if think else "disabled"}
    if think:
        out["reasoning_effort"] = {"minimal": "low", "low": "low"}.get(b.get("reasoning_effort"), "high")
    msgs, pics = [], []

    def flush():
        if pics:
            msgs.append({"role": "user", "content": [{"type": "text", "text": "Pictures from the tool result:"}]
                         + [{"type": "image_url", "image_url": {"url": u}} for u in pics]})
            pics.clear()
    for m in b.get("messages") or []:
        role = m.get("role")
        if role != "tool":
            flush()
        if role == "assistant":
            a = {"role": "assistant", "content": text_of(m.get("content"))}
            if m.get("tool_calls"):
                a["tool_calls"] = m["tool_calls"]
            r = m.get("reasoning_content") or mem.get(msg_key(a["content"], call_ids(m)))
            if think and b.get("tools"):
                a["reasoning_content"] = r or ""      # with tools it must come back, or DeepSeek answers with an error
            msgs.append(a)
        elif role == "tool":
            msgs.append({"role": "tool", "tool_call_id": m.get("tool_call_id"), "content": text_of(m.get("content"))})
            pics += [v for k, v in parts_of(m.get("content")) if k == "image"]
        else:
            msgs.append({"role": "system" if role in ("system", "developer") else "user", "content": m.get("content")})
    flush()
    out["messages"] = msgs
    out["stream"] = bool(b.get("stream"))
    if out["stream"]:
        out["stream_options"] = {"include_usage": True}
    return out


def _image(url):
    m = re.match(r"data:(image/[\w.+-]+);base64,(.+)", url, re.S)
    if m:
        return {"type": "image", "source": {"type": "base64", "media_type": m.group(1), "data": re.sub(r"\s", "", m.group(2))}}
    return {"type": "image", "source": {"type": "url", "url": url}} if url.startswith("https://") else {"type": "text", "text": "[picture left out]"}


def _blocks(content):
    return [{"type": "text", "text": v} if k == "text" else _image(v) for k, v in parts_of(content)]


def sonnet_body(b, c, mem):
    system, msgs, seen = [], [], False

    def add(role, blocks):
        if not blocks:
            return
        if msgs and msgs[-1]["role"] == role:
            msgs[-1]["content"] += blocks       # all results of one round go back in one message
        else:
            msgs.append({"role": role, "content": list(blocks)})
    for m in b.get("messages") or []:
        role = m.get("role")
        if role in ("system", "developer") and not seen:
            if text_of(m.get("content")):
                system.append({"type": "text", "text": text_of(m.get("content"))})
            continue
        seen = True
        if role == "assistant":
            text = text_of(m.get("content"))
            kept = mem.get(msg_key(text, call_ids(m)))
            if kept is None:                     # from another engine or before a restart: no thinking to give back
                kept = [{"type": "text", "text": text}] if text.strip() else []
                for t in m.get("tool_calls") or []:
                    f = t.get("function") or {}
                    kept.append({"type": "tool_use", "id": re.sub(r"[^\w-]", "_", str(t.get("id"))), "name": f.get("name"), "input": _args(f.get("arguments"))})
            add("assistant", kept)
        elif role == "tool":
            add("user", [{"type": "tool_result", "tool_use_id": re.sub(r"[^\w-]", "_", str(m.get("tool_call_id"))),
                          "content": _blocks(m.get("content")) or [{"type": "text", "text": "(empty)"}]}])
        else:
            add("user", _blocks(m.get("content")))
    if msgs and msgs[0]["role"] == "assistant":
        msgs.insert(0, {"role": "user", "content": [{"type": "text", "text": "(continuing)"}]})
    quick = no_thinking(b)
    ask = int(b.get("max_tokens") or b.get("max_completion_tokens") or c["max_tokens"])
    out = {"model": c["model"], "messages": msgs, "stream": True, "max_tokens": int(min(max(ask, 16), c["max_tokens"]))}
    if quick:
        out["thinking"] = {"type": "between_tools"}
        out["output_config"] = {"effort": "low"}
    else:
        out["thinking"] = {"type": "adaptive", "display": "summarized", "block_binding": {"prefix_mismatch_behavior": "drop_block"}}
        out["output_config"] = {"effort": (c.get("effort") or {}).get(b.get("reasoning_effort") or "high", "medium")}
    if system:
        out["system"] = system
    if b.get("tools"):
        out["tools"] = [{"name": t["function"]["name"], "description": t["function"].get("description") or "",
                         "input_schema": t["function"].get("parameters") or {"type": "object", "properties": {}}}
                        for t in b["tools"] if t.get("function")]
        if b.get("tool_choice") == "none":
            out["tool_choice"] = {"type": "none"}
        # Only conversations that go on are cached: a one-off question would pay the 25% extra for storing and never read it.
        if system:
            system[-1]["cache_control"] = {"type": "ephemeral"}
        out["cache_control"] = {"type": "ephemeral"}
    if b.get("stop"):
        stop = [b["stop"]] if isinstance(b["stop"], str) else b["stop"]
        out["stop_sequences"] = [x for x in stop if x.strip()]
    return out


def _args(s):
    try:
        v = json.loads(s or "{}")
    except (ValueError, TypeError):
        v = {"INVALID_JSON": str(s)}
    return v if isinstance(v, dict) else {"value": v}


def new_usage():
    return {"in": 0, "cached": 0, "cache_write": 0, "out": 0}


class Answer:
    """One answer as it comes in, in OpenAI's shape. feed(event) returns the chunk deltas to pass on."""
    def __init__(self):
        self.text, self.think, self.calls, self.finish = [], [], [], None
        self.usage, self.final, self.chars, self.error = new_usage(), False, 0, None

    def message(self):
        m = {"role": "assistant", "content": "".join(self.text)}
        if self.think:
            m["reasoning_content"] = "".join(self.think)
        if self.calls:
            m["tool_calls"] = [{"id": t["id"], "type": "function", "function": {"name": t["name"], "arguments": t["args"] or "{}"}} for t in self.calls]
        return m


class ClaudeAnswer(Answer):
    STOP = {"end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool_calls", "max_tokens": "length", "refusal": "stop",
            "model_context_window_exceeded": "length"}

    def __init__(self):
        super().__init__()
        self.blocks, self.raw, self.toolno = {}, {}, {}

    def _usage(self, u):
        for ours, theirs in (("in", "input_tokens"), ("cached", "cache_read_input_tokens"), ("cache_write", "cache_creation_input_tokens"), ("out", "output_tokens")):
            if u.get(theirs) is not None:
                self.usage[ours] = int(u[theirs])

    def feed(self, e):
        t, out = e.get("type"), []
        if t == "message_start":
            self._usage(e["message"].get("usage") or {})
        elif t == "content_block_start":
            i, b = e["index"], dict(e["content_block"])
            self.blocks[i] = b
            if b["type"] == "tool_use":
                self.toolno[i], self.raw[i] = len(self.calls), ""
                self.calls.append({"id": b["id"], "name": b["name"], "args": ""})
                out.append({"tool_calls": [{"index": self.toolno[i], "id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": ""}}]})
            elif b["type"] == "text" and b.get("text"):
                self.text.append(b["text"])
                out.append({"content": b["text"]})
            elif b["type"] == "thinking" and b.get("thinking"):
                self.think.append(b["thinking"])
                out.append({"reasoning_content": b["thinking"]})
        elif t == "content_block_delta":
            i, d = e["index"], e["delta"]
            b, k = self.blocks[i], d.get("type")
            if k == "text_delta":
                b["text"] = b.get("text", "") + d["text"]
                self.text.append(d["text"])
                self.chars += len(d["text"])
                out.append({"content": d["text"]})
            elif k == "thinking_delta":
                b["thinking"] = b.get("thinking", "") + d["thinking"]
                self.think.append(d["thinking"])
                self.chars += len(d["thinking"])
                out.append({"reasoning_content": d["thinking"]})
            elif k == "signature_delta":
                b["signature"] = b.get("signature", "") + d["signature"]
            elif k == "input_json_delta" and i in self.toolno:
                self.raw[i] += d["partial_json"]
                self.calls[self.toolno[i]]["args"] += d["partial_json"]
                self.chars += len(d["partial_json"])
                out.append({"tool_calls": [{"index": self.toolno[i], "function": {"arguments": d["partial_json"]}}]})
        elif t == "content_block_stop" and e["index"] in self.raw:
            i = e["index"]
            self.blocks[i]["input"] = _args(self.raw[i])
            if not self.raw[i]:
                self.calls[self.toolno[i]]["args"] = "{}"
                out.append({"tool_calls": [{"index": self.toolno[i], "function": {"arguments": "{}"}}]})
        elif t == "message_delta":
            self._usage(e.get("usage") or {})
            why = (e.get("delta") or {}).get("stop_reason")
            self.finish = self.STOP.get(why, "stop")
            if why == "refusal":
                kind = ((e["delta"].get("stop_details") or {}).get("category")) or "no reason given"
                say = "[Claude declined this request: %s]" % kind
                self.text.append(say)
                out.append({"content": say})
            self.final = True
        elif t == "error":
            self.error = (e.get("error") or {}).get("message") or "the provider reported an error"
        return out

    def remember(self, mem):
        blocks = [b for _, b in sorted(self.blocks.items()) if b["type"] != "text" or b.get("text", "").strip()]
        if blocks and self.final:
            mem.put(msg_key("".join(self.text), [t["id"] for t in self.calls]), blocks)


class DeepSeekAnswer(Answer):
    def _usage(self, u):
        hit = u.get("prompt_cache_hit_tokens")
        if hit is None:
            hit = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        total = int(u.get("prompt_tokens") or 0)
        self.usage = {"in": max(0, total - int(hit)), "cached": int(hit), "cache_write": 0, "out": int(u.get("completion_tokens") or 0)}
        self.final = True

    def feed(self, e):
        out = []
        if e.get("error"):
            self.error = str((e["error"] or {}).get("message") or "the provider reported an error")
        if e.get("usage"):
            self._usage(e["usage"])
        for ch in (e.get("choices") or [])[:1]:
            d = ch.get("delta") or ch.get("message") or {}
            keep = {k: d[k] for k in ("content", "reasoning_content", "tool_calls") if d.get(k)}
            if keep.get("content"):
                self.text.append(keep["content"])
                self.chars += len(keep["content"])
            if keep.get("reasoning_content"):
                self.think.append(keep["reasoning_content"])
                self.chars += len(keep["reasoning_content"])
            for n, t in enumerate(keep.get("tool_calls") or []):
                i, f = t.get("index", n), t.get("function") or {}
                while len(self.calls) <= i:
                    self.calls.append({"id": "", "name": "", "args": ""})
                self.calls[i]["id"] = t.get("id") or self.calls[i]["id"]
                self.calls[i]["name"] = f.get("name") or self.calls[i]["name"]
                self.calls[i]["args"] += f.get("arguments") or ""
                self.chars += len(f.get("arguments") or "")
            if keep:
                out.append(keep)
            if ch.get("finish_reason"):
                self.finish = ch["finish_reason"]
        return out

    def remember(self, mem):
        if self.think and self.final:
            mem.put(msg_key("".join(self.text), [t["id"] for t in self.calls]), "".join(self.think))


class Refused(Exception):
    """The provider said no. status = its HTTP code, back = why Qwen should go back to local ('' = just this request)."""
    def __init__(self, status, text, back=""):
        super().__init__(redact(text)[:400])
        self.status, self.back = status, back


# ------------------------------------------------------------------ the relay
class Relay:
    OUTAGE_S, OUTAGE_N = 300, 4      # no good answer for this long and this many tries: back to local

    def __init__(self, engine, port=0, project=current_project, go_local=None, retries=3):
        self.engine, self.project_fn, self.go_local = engine, project, go_local
        self.cfg = settings()[engine]
        self.key = get_key(engine)
        self.retries = retries
        self.mem, self.lock = Memory(), threading.Lock()
        self.live, self.requests, self.totals = {}, collections.deque(maxlen=20), {"output_tokens": 0, "decode_ms": 0}
        self.closing, self.bad_since, self.bad_n = "", None, 0
        self._proj, self.done = (0, ""), threading.Event()
        relay = self

        class H(http.server.BaseHTTPRequestHandler):
            timeout = 120

            def reply(self, code, d):
                b = json.dumps(d).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b)
                self.close_connection = True

            def refuse(self, code, msg):
                self.reply(code, {"error": {"message": redact(msg), "type": "qwen_live_engine", "code": code}})

            def ok_caller(self):
                # Only programs on this PC: no other Host names (DNS rebinding) and no web pages from elsewhere.
                origin = self.headers.get("Origin")
                if not re.fullmatch(LOCAL, self.headers.get("Host", "")) or (origin and not re.fullmatch("https?://" + LOCAL, origin)):
                    self.refuse(403, "local use only")
                    return False
                return True

            def do_GET(self):
                if not self.ok_caller():
                    return None
                p = self.path.split("?")[0].rstrip("/")
                if p == "/health":
                    return self.reply(503 if relay.closing else 200, {"status": "closing" if relay.closing else "ok", "relay": relay.about()})
                if p == "/slots":
                    return self.reply(200, relay.slots())
                if p == "/metrics":
                    return self.reply(200, relay.metrics())
                if p in ("/v1/models", "/models"):
                    return self.reply(200, {"object": "list", "data": [{"id": relay.cfg["model"], "object": "model"}]})
                if p == "/props":
                    return self.reply(200, {"model_path": relay.cfg["label"], "default_generation_settings": {"n_ctx": CONTEXT},
                                            "modalities": {"vision": relay.engine == "sonnet"}})
                return self.refuse(404, "not here")

            def do_POST(self):
                if not self.ok_caller():
                    return None
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = 0
                if self.headers.get("Transfer-Encoding") or not 0 < n <= 64_000_000:
                    return self.refuse(411, "send a Content-Length (at most 64 MB)")
                raw = self.rfile.read(n)
                if self.path.split("?")[0] not in ("/v1/chat/completions", "/chat/completions"):
                    return self.refuse(404, "only chat completions")
                if relay.closing:
                    return self.refuse(503, "Going back to your own model: " + relay.closing)
                try:
                    b = json.loads(raw)
                    if not isinstance(b, dict) or not isinstance(b.get("messages"), list):
                        raise ValueError
                except ValueError:
                    return self.refuse(400, "not a chat request")
                rid = object()
                with relay.lock:
                    relay.live[rid] = {"t": time.time(), "first": None, "a": None}
                try:
                    relay.chat(self, b, len(raw), relay.live[rid])
                except (OSError, http.client.HTTPException) as e:
                    log("the caller went away (%s)" % type(e).__name__)
                    self.close_connection = True
                finally:
                    with relay.lock:
                        relay.live.pop(rid, None)
                    # the limits are checked right after each answer too, so the switch does not wait for the next request
                    if not relay.closing:
                        why = over_cap(relay.engine, relay.project())
                        if why:
                            relay.back_to_local(why)
                return None

            def log_message(self, *a):
                pass

        class S(http.server.ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = False      # on Windows "reuse" would let two servers share the port

        self.server = S(("127.0.0.1", port), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # ---- facts for the dashboard and the loop
    def about(self):
        return {"engine": self.engine, "label": self.cfg["label"], "model": self.cfg["model"]}

    def slots(self):
        """The part of llama-server's /slots that the dashboard's speed meter and context bar read."""
        with self.lock:
            rid, cur = next(iter(self.live.items()), (None, None))
            a = cur and cur["a"]
            u = a.usage if a else new_usage()
            return [{"id": 0, "n_ctx": CONTEXT, "is_processing": bool(cur), "id_task": id(rid) if cur else 0,
                     "n_prompt_tokens": u["in"] + u["cached"] + u["cache_write"], "n_prompt_tokens_cache": u["cached"],
                     "next_token": [{"n_decoded": (u["out"] if a.final else int(a.chars / 3.5)) if a else 0}]}]

    def metrics(self):
        with self.lock:
            cur = next(iter(self.live.values()), None)
            live = {"state": "idle"}
            if cur:
                a, first = cur["a"], cur["first"]
                live = {"state": "generating" if first else "reading"}
                if a:
                    n = a.usage["out"] if a.final else int(a.chars / 3.5)
                    live.update(prompt_tokens=a.usage["in"] + a.usage["cached"] + a.usage["cache_write"], reused=a.usage["cached"], generated=n)
                    if first and time.time() - first > 0.5:
                        live["tok_s"] = n / (time.time() - first)
            return {"live": live, "requests": list(self.requests), "totals": dict(self.totals), "engine": {"context": CONTEXT}, "relay": self.about()}

    def project(self):
        if time.time() - self._proj[0] > 20:
            self._proj = (time.time(), self.project_fn())
        return self._proj[1]

    # ---- going back
    def back_to_local(self, why):
        with self.lock:
            if self.closing:
                return
            self.closing = redact(why)
        log("back to local: " + why)
        threading.Thread(target=self._leave, args=(redact(why),), daemon=False).start()

    def _leave(self, why):
        end = time.time() + 120                  # let answers that are already paid for finish
        while self.live and time.time() < end:
            time.sleep(0.1)
        self.server.shutdown()
        self.server.server_close()
        try:
            write_json(ALERT, {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "engine": self.engine,
                               "text": "%s is off: %s. Qwen Live went back to your own model." % (self.cfg["label"], why)})
            set_remote(None)
        except OSError as e:
            log("could not save the notice: %s" % e)
        try:
            if self.go_local:
                self.go_local()
        finally:
            self.done.set()

    def _bad(self, e):
        """Counts failures in a row; a long outage sends Qwen back to local."""
        with self.lock:
            self.bad_n += 1
            self.bad_since = self.bad_since or time.time()
            long = self.bad_n >= self.OUTAGE_N and time.time() - self.bad_since >= self.OUTAGE_S
        if e.back:
            self.back_to_local(e.back)
        elif long:
            self.back_to_local("no usable answer for %d minutes (%s)" % (self.OUTAGE_S // 60, e))

    # ---- paid APIs
    def _open(self, body, path, headers):
        """Sends the request, trying again on a busy or failing provider. Returns (connection, response) or raises Refused."""
        u = urllib.parse.urlsplit(self.cfg["base"])
        loop_back = u.hostname in ("127.0.0.1", "localhost")
        if not (u.scheme == "https" and u.hostname == HOSTS[self.engine]) and not loop_back:
            raise Refused(500, "data/engine-prices.json names another address for this provider: refused", "its address in engine-prices.json is not the provider's own")
        data, last = json.dumps(body).encode("utf-8"), None
        for n in range(self.retries):
            c = http.client.HTTPConnection(u.hostname, u.port, timeout=600) if loop_back else \
                http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=600, context=ssl.create_default_context())
            wait = 2.0 * 2 ** n
            try:
                c.request("POST", u.path.rstrip("/") + path, data, headers)
                r = c.getresponse()
                if r.status == 200:
                    return c, r
                text = r.read(20000).decode("utf-8", "replace")
                try:
                    msg = json.loads(text)["error"]["message"]
                except (ValueError, KeyError, TypeError):
                    msg = text[:200]
                low, back = str(msg).lower(), ""
                if r.status in (401, 403):
                    back = "the provider refused the API key"
                elif r.status == 402 or "credit balance" in low or "insufficient balance" in low:
                    back = "the account has no credit left"
                last = Refused(r.status, "%s answered %d: %s" % (self.cfg["label"], r.status, msg), back)
                if r.status not in (408, 409, 429) and r.status < 500:
                    c.close()
                    raise last
                try:
                    wait = min(30.0, float(r.getheader("Retry-After") or wait))
                except ValueError:
                    pass
            except (OSError, http.client.HTTPException) as e:
                last = Refused(502, "%s did not answer (%s)" % (self.cfg["label"], type(e).__name__))
            c.close()
            if n < self.retries - 1:
                time.sleep(wait)
        raise last

    def request_for(self, b):
        self.cfg = settings()[self.engine]
        if self.engine == "sonnet":
            return sonnet_body(b, self.cfg, self.mem), "/v1/messages", {
                "Content-Type": "application/json", "x-api-key": self.key, "anthropic-version": "2026-10-21",
                "anthropic-beta": "thinking-binding-controls-2026-08-01"}
        return deepseek_body(b, self.cfg, self.mem), "/chat/completions", {
            "Content-Type": "application/json", "Authorization": "Bearer " + self.key}

    def chat(self, h, b, size, slot):
        project = self.project()
        # At the very least this request costs its text at the cached price; that alone may not cross a limit.
        why = over_cap(self.engine, project, size / 4 * settings()[self.engine]["cached"] / 1e6)
        if why:
            h.refuse(503, "Going back to your own model: " + why)
            return self.back_to_local(why)
        body, path, headers = self.request_for(b)
        try:
            try:
                c, r = self._open(body, path, headers)
            except Refused as e:
                if self.engine != "deepseek" or e.status != 400 or "reasoning_content" not in str(e):
                    raise
                log("DeepSeek wants thinking text that is no longer known: this request goes without thinking")
                c, r = self._open(deepseek_body(dict(b, reasoning_effort="none"), self.cfg, self.mem), path, headers)
        except Refused as e:
            log(e)
            h.refuse(503 if e.back else e.status, str(e))
            return self._bad(e)
        a = ClaudeAnswer() if self.engine == "sonnet" else DeepSeekAnswer()
        slot["a"] = a
        try:
            self._pass_on(h, b, r, a, slot)
        finally:
            c.close()
            u, est = a.usage, not a.final
            if est:      # cut off: count what was sent (as fresh text if unknown) and what came back, by length
                if not (u["in"] or u["cached"] or u["cache_write"]):
                    u["in"] = size // 3
                u["out"] = max(u["out"], int(a.chars / 3))
            record(self.engine, project, u, est)
            a.remember(self.mem)
            ms = (time.time() - (slot["first"] or time.time())) * 1000
            with self.lock:
                self.totals["output_tokens"] += u["out"]
                self.totals["decode_ms"] += ms
                if ms > 200:
                    self.requests.appendleft({"decode_tok_s": u["out"] / ms * 1000})
                if a.final:
                    self.bad_since, self.bad_n = None, 0
        if a.error:
            log("%s stopped in the middle: %s" % (self.cfg["label"], a.error))
            self._bad(Refused(502, a.error))
        return None

    def usage_out(self, a):
        u = a.usage
        n = u["in"] + u["cached"] + u["cache_write"]
        return {"prompt_tokens": n, "completion_tokens": u["out"], "total_tokens": n + u["out"], "prompt_tokens_details": {"cached_tokens": u["cached"]}}

    def _pass_on(self, h, b, r, a, slot):
        stream, sent = bool(b.get("stream")), False
        head = {"id": "chatcmpl-%d" % (time.time() * 1000), "created": int(time.time()), "model": self.cfg["model"]}

        def put(s):
            h.wfile.write(s.encode("utf-8"))
            h.wfile.flush()

        def chunk(delta, fin=None, **more):
            put("data: %s\n\n" % json.dumps(dict(head, object="chat.completion.chunk", choices=[{"index": 0, "delta": delta, "finish_reason": fin}], **more)))
        if stream:
            h.send_response(200)
            h.send_header("Content-Type", "text/event-stream")
            h.send_header("Cache-Control", "no-cache")
            h.send_header("Connection", "close")
            h.end_headers()
            h.close_connection = True
            chunk({"role": "assistant", "content": ""})
        try:
            if self.engine == "deepseek" and not stream:
                a.feed(json.loads(r.read()))
            else:
                for line in r:
                    if not line.startswith(b"data:"):
                        if stream and line.startswith(b":"):
                            put(": waiting\n\n")
                        continue
                    s = line[5:].strip()
                    if s == b"[DONE]":
                        break
                    e = json.loads(s)
                    if e.get("type") == "ping" and stream:
                        put(": waiting\n\n")         # keeps Cline from giving up while the model thinks
                    for d in a.feed(e):
                        slot["first"] = slot["first"] or time.time()
                        if stream:
                            sent = True
                            chunk(d)
                    if a.error or e.get("type") == "message_stop":
                        break
        except (ValueError, KeyError, http.client.HTTPException, TimeoutError) as e:
            a.error = "unreadable or cut-off answer (%s)" % type(e).__name__
        if not a.final and not a.error:
            a.error = "the answer ended early"
        if a.error:
            if not stream:
                return h.refuse(502, a.error)
            return put("data: %s\n\n" % json.dumps({"error": {"message": redact(a.error), "type": "qwen_live_engine", "code": 502}}))
        if not stream:
            return h.reply(200, dict(head, object="chat.completion", usage=self.usage_out(a),
                                     choices=[{"index": 0, "message": a.message(), "finish_reason": a.finish or "stop"}]))
        want = (b.get("stream_options") or {}).get("include_usage")
        chunk({}, a.finish or "stop", **({"usage": self.usage_out(a)} if want else {}))
        return put("data: [DONE]\n\n")


# ------------------------------------------------------------------ starting and stopping (used by control.py)
def start_local():
    """Starts your own model again in its own window, as the dashboard does."""
    l = local_launcher()
    if not l:
        return log("no server mode in config.json to go back to")
    log("starting your own model: %s" % (l.get("label") or l.get("id")))
    # pid None: the dashboard fills it in once that server answers (control.last_launcher)
    write_json(LAST_LAUNCHER, {"id": str(l.get("id") or 0), "label": l.get("label") or l.get("id"), "pid": None, "t": time.time()})
    subprocess.Popen('cmd /s /c "%s"' % os.path.expandvars(l["command"]), creationflags=0x10, cwd=cfgmod.ROOT)


def spawn(engine):
    """Starts the relay in the background. It keeps running when the dashboard is closed, as a model server does."""
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a") as err:
        return subprocess.Popen([sys.executable, os.path.abspath(__file__), "serve", "--engine", engine], cwd=cfgmod.ROOT,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


def serve(engine, port):
    why = not_ready(engine) or over_cap(engine, current_project())
    if why:
        log("not started: " + why)
        sys.exit(why)
    r = Relay(engine, port, go_local=start_local)
    set_remote(engine)
    clear_alert()
    log("%s is on, port %d, project %s" % (r.cfg["label"], r.port, proj_key(r.project())))
    while not r.done.wait(3600):
        pass


def status():
    v = view(current_project(), relay_health())
    print("Now: %s" % (v["live"]["label"] if v["live"] else "your own model"))
    for o in v["options"]:
        print("  %-22s %-28s today $%.2f of $%g, %s $%.2f of $%g" % (o["label"], o["why"] or "ready", o["day"], o["cap_day"],
                                                                     v["project_name"] or "project", o["project"], o["cap_project"]))
    print("Today, everything paid: $%.2f (Mentor $%.2f)" % (v["day_total"], v["day"]["mentor"]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("status")
    s = sp.add_parser("serve")
    s.add_argument("--engine", choices=IDS, required=True)
    s.add_argument("--port", type=int, default=cfgmod.server_port())
    a = ap.parse_args()
    if a.cmd == "status":
        status()
    else:
        serve(a.engine, a.port)


if __name__ == "__main__":
    main()
