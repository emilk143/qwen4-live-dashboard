"""Offline tests for the paid engines, the mentor and access from anywhere: fake providers on this PC, no key is read, nothing
is sent out, no real setting, log or server is touched.    python tests/test_engines.py"""
import http.client
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(HERE, "dashboard"), os.path.join(HERE, "scripts")]
import engine_relay as er  # noqa: E402

KEY = {"sonnet": "sk-ant-FAKE-abcdefghijklmnop", "deepseek": "sk-FAKEdeepseek0123456789"}
TOOLS = [{"type": "function", "function": {"name": "run_commands", "description": "run", "parameters": {"type": "object", "properties": {"c": {"type": "string"}}}}}]
PROJECT = r"D:\Projects\Test Game"


class Fake:
    """Plays both providers. `plan` = list of (status, body) for the next requests; empty = a normal answer."""
    def __init__(self):
        self.got, self.plan, self.cut, self.usage = [], [], False, None
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.got.append({"path": self.path, "headers": dict(self.headers.items()), "body": b})
                n = len(fake.got)
                if fake.plan:
                    st, msg = fake.plan.pop(0)
                    d = json.dumps({"error": {"message": msg}}).encode()
                    self.send_response(st)
                    self.send_header("Content-Length", str(len(d)))
                    self.send_header("Retry-After", "0")
                    self.end_headers()
                    return self.wfile.write(d)
                self.send_response(200)
                self.end_headers()
                (self.claude if self.path == "/v1/messages" else self.deepseek)(b, n)

            def ev(self, d):
                self.wfile.write(("data: %s\n\n" % json.dumps(d)).encode())
                self.wfile.flush()

            def claude(self, b, n):
                u = fake.usage or {"input_tokens": 100, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 200}
                if not b.get("stream"):
                    return self.wfile.write(json.dumps({"content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "Hello é"}],
                                                        "stop_reason": "end_turn", "usage": dict(u, output_tokens=50)}).encode())
                self.ev({"type": "message_start", "message": {"usage": dict(u, output_tokens=1)}})
                self.ev({"type": "ping"})
                self.ev({"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}})
                self.ev({"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "hmm %d" % n}})
                self.ev({"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "SIG%d" % n}})
                self.ev({"type": "content_block_stop", "index": 0})
                self.ev({"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}})
                self.ev({"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Hello é"}})
                self.ev({"type": "content_block_stop", "index": 1})
                if fake.cut:
                    return
                if b.get("tools"):
                    self.ev({"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "toolu_%d" % n, "name": "run_commands", "input": {}}})
                    for part in ('{"c": "ec', 'ho hi"}'):
                        self.ev({"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": part}})
                    self.ev({"type": "content_block_stop", "index": 2})
                self.ev({"type": "message_delta", "delta": {"stop_reason": "tool_use" if b.get("tools") else "end_turn"}, "usage": {"output_tokens": 50}})
                self.ev({"type": "message_stop"})

            def deepseek(self, b, n):
                u = {"prompt_tokens": 1300, "prompt_cache_hit_tokens": 1000, "prompt_cache_miss_tokens": 300, "completion_tokens": 50}
                msg = {"content": "Hello é", "reasoning_content": "hmm %d" % n}
                if b.get("tools"):
                    msg["tool_calls"] = [{"index": 0, "id": "call_%d" % n, "type": "function", "function": {"name": "run_commands", "arguments": '{"c": "echo hi"}'}}]
                fin = "tool_calls" if b.get("tools") else "stop"
                if not b.get("stream"):
                    return self.wfile.write(json.dumps({"choices": [{"message": msg, "finish_reason": fin}], "usage": u}).encode())
                for k, v in msg.items():
                    self.ev({"choices": [{"index": 0, "delta": {k: v}}]})
                self.ev({"choices": [{"index": 0, "delta": {}, "finish_reason": fin}]})
                self.ev({"choices": [], "usage": u})
                return self.wfile.write(b"data: [DONE]\n\n")
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def post(port, body, headers=None, raw=False):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.request("POST", "/v1/chat/completions", json.dumps(body), dict({"Content-Type": "application/json"}, **(headers or {})))
    r = c.getresponse()
    d = r.read().decode("utf-8")
    c.close()
    return r.status, d if raw or body.get("stream") else json.loads(d)


def chunks(sse):
    return [json.loads(x[6:]) for x in sse.split("\n\n") if x.startswith("data: {")]


class Base(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.saved = {k: getattr(er, k) for k in ("STATE", "PRICES", "ALERT", "USAGE", "MENTOR_USAGE", "LOG", "LAST_LAUNCHER", "get_key", "not_ready")}
        for k, f in (("STATE", "e.json"), ("PRICES", "p.json"), ("ALERT", "a.json"), ("USAGE", "u.jsonl"), ("MENTOR_USAGE", "m.jsonl"),
                     ("LOG", "log.txt"), ("LAST_LAUNCHER", "last.json")):
            setattr(er, k, os.path.join(self.t.name, f))
        er.get_key = lambda e: (er._secrets.add(KEY[e]), KEY[e])[1]
        er.not_ready = lambda e: ""
        er._ledgers.clear()
        self.fake, self.went, self.relays = Fake(), [], []
        d = json.loads(json.dumps(er.DEFAULTS))
        for e in er.API_IDS:
            d[e]["base"] = self.fake.base
        er.write_json(er.PRICES, d)

    def tearDown(self):
        for r in self.relays:
            if not r.closing:
                r.server.shutdown()
                r.server.server_close()
        self.fake.server.shutdown()
        for k, v in self.saved.items():
            setattr(er, k, v)
        er._ledgers.clear()
        self.t.cleanup()

    def relay(self, engine, **k):
        r = er.Relay(engine, 0, project=lambda: PROJECT, go_local=lambda: self.went.append(er.remote()), **k)
        self.relays.append(r)
        return r

    def rows(self):
        end = time.time() + 5                # the row is written just after the answer has gone out
        while not os.path.exists(er.USAGE) and time.time() < end:
            time.sleep(0.02)
        with open(er.USAGE, encoding="utf-8") as f:
            return [json.loads(x) for x in f]

    def caps(self, engine, **k):
        d = er.read_json(er.PRICES)
        d[engine].update(k)
        er.write_json(er.PRICES, d)


class Routing(Base):
    def test_claude_native_api_caching_and_thinking_replay(self):
        r = self.relay("sonnet")
        msgs = [{"role": "system", "content": "rules"}, {"role": "user", "content": "go"}, {"role": "user", "content": "now"}]
        ask = {"model": "C:\\x.gguf", "messages": msgs, "tools": TOOLS, "tool_choice": "auto", "temperature": 1, "top_k": 20, "reasoning_effort": "high",
               "stream": True, "stream_options": {"include_usage": True}}
        st, d = post(r.port, ask)
        self.assertEqual(st, 200)
        ch = chunks(d)
        calls = [t for c in ch for t in c["choices"][0]["delta"].get("tool_calls", [])]
        self.assertEqual("".join(t["function"]["arguments"] for t in calls), '{"c": "echo hi"}')
        self.assertEqual("".join(c["choices"][0]["delta"].get("content", "") for c in ch), "Hello é")
        self.assertEqual(ch[-1]["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual((ch[-1]["usage"]["prompt_tokens"], ch[-1]["usage"]["prompt_tokens_details"]["cached_tokens"]), (1300, 1000))
        self.assertTrue(d.rstrip().endswith("data: [DONE]"))
        g = self.fake.got[0]
        self.assertEqual((g["path"], g["headers"]["x-api-key"]), ("/v1/messages", KEY["sonnet"]))
        b = g["body"]
        self.assertFalse({"temperature", "top_k", "top_p", "reasoning_effort", "tool_choice"} & set(b))
        self.assertEqual((b["model"], b["output_config"], b["cache_control"]), ("claude-sonnet-5-5", {"effort": "medium"}, {"type": "ephemeral"}))
        self.assertEqual(b["system"][-1]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(len(b["messages"]), 1)
        # next step of the same task, as Cline sends it
        ask["messages"] = msgs + [{"role": "assistant", "content": "Hello é", "reasoning_content": "hmm 1", "tool_calls": [
            {"id": "toolu_1", "type": "function", "function": {"name": "run_commands", "arguments": '{"c": "echo hi"}'}}]},
            {"role": "tool", "tool_call_id": "toolu_1", "content": [{"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]
        post(r.port, ask)
        m = self.fake.got[1]["body"]["messages"]
        self.assertEqual([x["type"] for x in m[1]["content"]], ["thinking", "text", "tool_use"])
        self.assertEqual((m[1]["content"][0]["signature"], m[1]["content"][2]["input"]), ("SIG1", {"c": "echo hi"}))
        self.assertEqual([x["type"] for x in m[2]["content"][0]["content"]], ["text", "image"])
        self.assertEqual(self.fake.got[1]["body"]["system"], b["system"])     # same start = the cache is found again

    def test_claude_short_question_without_thinking_or_cache(self):
        r = self.relay("sonnet")
        st, d = post(r.port, {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 300, "chat_template_kwargs": {"enable_thinking": False},
                              "response_format": {"type": "json_object"}})
        self.assertEqual((st, d["choices"][0]["message"]["content"], d["choices"][0]["finish_reason"]), (200, "Hello é", "stop"))
        b = self.fake.got[0]["body"]
        self.assertEqual((b["thinking"], b["max_tokens"]), ({"type": "between_tools"}, 300))
        self.assertNotIn("cache_control", b)

    def test_deepseek(self):
        r = self.relay("deepseek")
        msgs = [{"role": "system", "content": "rules"}, {"role": "user", "content": "go"}]
        st, d = post(r.port, {"messages": msgs, "tools": TOOLS, "stream": True, "reasoning_effort": "xhigh", "top_k": 20})
        self.assertEqual(st, 200)
        g = self.fake.got[0]
        self.assertEqual((g["path"], g["headers"]["Authorization"], g["body"]["model"]), ("/chat/completions", "Bearer " + KEY["deepseek"], "deepseek-flash"))
        self.assertEqual((g["body"]["thinking"], g["body"]["reasoning_effort"], g["body"]["stream_options"]), ({"type": "enabled"}, "high", {"include_usage": True}))
        self.assertNotIn("top_k", g["body"])
        # thinking is put back even if the caller dropped it
        post(r.port, {"messages": msgs + [{"role": "assistant", "content": "Hello é", "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "run_commands", "arguments": "{}"}}]},
                                          {"role": "tool", "tool_call_id": "call_1", "content": "hi"}], "tools": TOOLS})
        self.assertEqual(self.fake.got[1]["body"]["messages"][2]["reasoning_content"], "hmm 1")
        self.fake.plan = [(400, "The reasoning_content in the thinking mode must be passed back")]
        st, d = post(r.port, {"messages": msgs, "tools": TOOLS})
        self.assertEqual((st, self.fake.got[3]["body"]["thinking"]), (200, {"type": "disabled"}))

    def test_busy_provider_is_tried_again(self):
        r = self.relay("sonnet")
        self.fake.plan = [(529, "Overloaded"), (429, "slow down")]
        st, _ = post(r.port, {"messages": [{"role": "user", "content": "x"}]})
        self.assertEqual((st, len(self.fake.got), len(self.rows()), self.went), (200, 3, 1, []))

    def test_loop_and_dashboard_probes(self):
        r = self.relay("sonnet")
        self.assertEqual(er.relay_health(r.port)["engine"], "sonnet")
        c = http.client.HTTPConnection("127.0.0.1", r.port)
        for path in ("/slots", "/metrics", "/v1/models", "/props"):
            c.request("GET", path)
            self.assertEqual((path, c.getresponse().status), (path, 200))
            c.close()

    def test_only_this_pc(self):
        r = self.relay("sonnet")
        for h in ({"Host": "evil.example"}, {"Origin": "https://evil.example"}):
            self.assertEqual(post(r.port, {"messages": []}, h)[0], 403)
        self.assertEqual(self.fake.got, [])

    def test_key_only_goes_to_the_provider(self):
        self.caps("sonnet", base="https://evil.example")
        r = self.relay("sonnet")
        st, d = post(r.port, {"messages": [{"role": "user", "content": "x"}]})
        self.assertEqual(st, 503)
        self.assertTrue(r.done.wait(10))


class Money(Base):
    def test_cost_from_reported_tokens(self):
        r = self.relay("sonnet")
        post(r.port, {"messages": [{"role": "user", "content": "x"}]})
        row = self.rows()[0]
        self.assertEqual((row["in"], row["cached"], row["cache_write"], row["out"], row["project"]), (100, 1000, 200, 50, "Test Game"))
        self.assertAlmostEqual(row["cost"], (100 * 2 + 1000 * 0.10 + 200 * 2.5 + 50 * 10) / 1e6)

    def test_deepseek_peak_hours(self):
        c, u = er.DEFAULTS["deepseek"], {"in": 1e6, "cached": 1e6, "cache_write": 0, "out": 1e6}
        import datetime as dt
        at = lambda *a: dt.datetime(*a, tzinfo=dt.timezone.utc).timestamp()  # noqa: E731
        self.assertAlmostEqual(er.cost(c, u, at(2026, 12, 21, 2)), 1.506)      # Monday 02:00 UTC
        self.assertAlmostEqual(er.cost(c, u, at(2026, 12, 21, 5)), 0.753)
        self.assertAlmostEqual(er.cost(c, u, at(2026, 12, 20, 2)), 0.753)      # Sunday

    def test_cut_off_answer_still_counts(self):
        r = self.relay("sonnet")
        self.fake.cut = True
        st, d = post(r.port, {"messages": [{"role": "user", "content": "x"}], "stream": True})
        self.assertIn('"error"', d)
        self.assertNotIn("[DONE]", d)
        self.assertTrue(self.rows()[0]["estimated"])
        self.assertGreater(self.rows()[0]["cost"], 0)

    def limit(self, engine, **caps):
        self.caps(engine, **caps)
        r = self.relay(engine)
        er.set_remote(engine)
        st, _ = post(r.port, {"messages": [{"role": "user", "content": "x"}]})
        self.assertEqual(st, 200)                       # the answer that crosses the limit is still delivered
        self.assertTrue(r.done.wait(10))
        self.assertEqual(self.went, [None])        # the paid engine is off before your own model starts
        with self.assertRaises(OSError):                # Qwen's port is free again
            post(r.port, {"messages": []})
        return er.view(PROJECT)["alert"]["text"]

    def test_daily_limit_goes_local(self):
        self.assertIn("today's Claude Sonnet 5.5 limit", self.limit("sonnet", cap_day=0.0001))

    def test_project_limit_goes_local(self):
        self.assertIn("for Test Game is reached", self.limit("deepseek", cap_project=0.00001))

    def test_no_request_is_sent_over_the_limit(self):
        self.caps("sonnet", cap_day=1)
        er.record("sonnet", PROJECT, {"in": 1e6, "cached": 0, "cache_write": 0, "out": 0})
        r = self.relay("sonnet")
        self.assertEqual(post(r.port, {"messages": [{"role": "user", "content": "x"}]})[0], 503)
        self.assertTrue(r.done.wait(10))
        self.assertEqual(self.fake.got, [])

    def test_limits_cannot_be_switched_off(self):
        for bad in ((0, 5), (-1, 5), ("nan", 5), ("x", 5), (5, 0), (5, float("inf"))):
            self.assertFalse(er.set_caps("sonnet", *bad)[0], bad)
        for v in (0, -3, None, "x", True):
            self.caps("sonnet", cap_day=v)
            self.assertEqual(er.settings()["sonnet"]["cap_day"], er.DEFAULTS["sonnet"]["cap_day"])
        self.assertTrue(er.set_caps("sonnet", "25", 300)[0])
        self.assertEqual((er.settings()["sonnet"]["cap_day"], er.settings()["sonnet"]["base"]), (25, self.fake.base))

    def test_refused_key_and_empty_balance_go_local(self):
        for plan, word in (((401, "bad key " + KEY["sonnet"]), "refused the API key"), ((400, "Your credit balance is too low"), "no credit left")):
            r = self.relay("sonnet")
            self.fake.plan = [plan]
            st, d = post(r.port, {"messages": [{"role": "user", "content": "x"}]})
            self.assertEqual(st, 503)
            self.assertNotIn(KEY["sonnet"], json.dumps(d))
            self.assertTrue(r.done.wait(10))
            self.assertIn(word, er.read_json(er.ALERT)["text"])

    def test_long_outage_goes_local(self):
        r = self.relay("sonnet", retries=1)
        r.OUTAGE_S = 0
        self.fake.plan = [(500, "down")] * 4
        for _ in range(4):
            post(r.port, {"messages": [{"role": "user", "content": "x"}]})
        self.assertTrue(r.done.wait(10))

    def test_view_adds_mentor(self):
        with open(er.MENTOR_USAGE, "a") as f:
            f.write(json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "role": "mentor", "project": "Test Game", "cost": 1.5}) + "\n")
        v = er.view(PROJECT)
        self.assertEqual((v["day"]["mentor"], v["day_total"], v["project_total"]), (1.5, 1.5, 1.5))


class Keys(Base):
    def test_keys_never_show(self):
        for e in er.API_IDS:
            r = self.relay(e, retries=1)
            self.fake.plan = [(500, "echo %s Bearer %s" % (KEY[e], KEY[e]))]
            _, d = post(r.port, {"messages": [{"role": "user", "content": "x"}]})
            self.assertNotIn(KEY[e], json.dumps(d))
            post(r.port, {"messages": [{"role": "user", "content": "x"}]})
        self.assertNotIn("sk-live", er.redact("wrong key: sk-live-123456 and sk-ab****yz"))
        for f in os.listdir(self.t.name):
            with open(os.path.join(self.t.name, f), encoding="utf-8") as fh:
                s = fh.read()
            for k in KEY.values():
                self.assertNotIn(k, s, f)

    def test_key_shape(self):
        import keystore
        self.assertEqual(keystore.problem("deepseek", "sk-0123456789abcdef0123"), "")
        for v in ("", "\x16", "hello", "sk-short", "sk-0123456789 abcdef0123"):
            self.assertTrue(keystore.problem("deepseek", v), v)


class Dashboard(Base):
    """control.py's side: the watcher, the limits on a switch, and the project Restart moves to. Nothing is started or stopped."""
    def setUp(self):
        super().setUp()
        import control
        import errlog
        self.c, self.errlog, errlog.errlog = control, errlog.errlog, lambda where, msg: None      # never the real log
        self.old = {k: getattr(control, k) for k in ("start_default_server", "stop_llama", "relay_live", "port_open", "procs", "note", "read_todo", "_restart_worker")}
        self.notes, self.started = [], []
        control.note = self.notes.append
        control.stop_llama = lambda: self.fail("must not stop a server")
        control.start_default_server = lambda *a: self.started.append(1)
        control.port_open = lambda *a: False
        control.procs = lambda: {"loop": None, "llama": None}
        control.ctl["busy"] = None
        control._relay_gone.update(on=None, since=None)

    def tearDown(self):
        for k, v in self.old.items():
            setattr(self.c, k, v)
        sys.modules["errlog"].errlog = self.errlog
        self.c.ctl["busy"] = None
        super().tearDown()

    def test_dead_relay_brings_your_model_back_after_a_minute(self):
        er.set_remote("sonnet")
        self.c.relay_live = lambda: None
        self.c.relay_watch(1000)
        self.c.relay_watch(1100)
        self.assertEqual(self.started, [])                # never seen working: nothing starts by itself
        self.c.relay_live = lambda: {"engine": "sonnet"}
        self.c.relay_watch(1200)
        self.c.relay_live = lambda: None
        self.c.relay_watch(1210)
        self.c.relay_watch(1260)
        self.assertEqual(self.started, [])
        self.c.relay_watch(1271)
        time.sleep(0.2)
        self.assertEqual((self.started, er.remote()), ([1], None))

    def test_no_switch_without_key_or_over_the_limit(self):
        er.not_ready = lambda e: "no Claude key yet"
        self.assertEqual(self.c.request_mode("paid:sonnet", False, PROJECT), (False, "No Claude key yet"))
        er.not_ready = lambda e: ""
        self.caps("sonnet", cap_day=0.5)
        er.record("sonnet", PROJECT, {"in": 1e6, "cached": 0, "cache_write": 0, "out": 0})
        ok, msg = self.c.request_mode("paid:sonnet", False, PROJECT)
        self.assertFalse(ok)
        self.assertIn("Today's Claude Sonnet 5.5 limit", msg)
        self.assertFalse(self.c.request_mode("paid:other", False, PROJECT)[0])

    def test_restart_goes_to_the_picked_project(self):
        got = []
        self.c._restart_worker = lambda *a: got.append(a[0])
        a, b = os.path.join(self.t.name, "A"), os.path.join(self.t.name, "B")
        for p, todo in ((a, "- [ ] x\n"), (b, "- [x] done\n")):
            os.makedirs(p)
            with open(os.path.join(p, "TODO.md"), "w") as f:
                f.write(todo)
        self.c.procs = lambda: {"loop": {"project": b}, "llama": None}
        self.assertTrue(self.c.restart_loop(a, False)[0])
        time.sleep(0.2)
        self.assertEqual(got, [a])
        self.c.procs = lambda: {"loop": {"project": a}, "llama": None}
        self.assertFalse(self.c.restart_loop(b, False)[0])      # nothing open there: the running loop is left alone
        self.assertIn("already working on A", self.c.start_loop(b)[1])


class Mentor(Base):
    def setUp(self):
        super().setUp()
        import mentor
        self.m = mentor
        self.old = (mentor.CFG_PATH, mentor.LOG, er.keystore.has)
        mentor.CFG_PATH, mentor.LOG = os.path.join(self.t.name, "mentor.json"), os.path.join(self.t.name, "mentor.jsonl")
        er.keystore.has = lambda k: True

    def tearDown(self):
        self.m.CFG_PATH, self.m.LOG, er.keystore.has = self.old
        super().tearDown()

    def test_off_until_switched_on(self):
        self.assertIn("switched off", self.m.rescue(self.t.name, "x", 2)["skip"])
        self.assertEqual(self.fake.got, [])

    def test_rescue_and_limits(self):
        self.assertTrue(self.m.save({"enabled": True, "cap_calls": 1})[0])
        r = self.m.rescue(self.t.name, "make a menu", 2)
        self.assertEqual(r.get("note"), "Hello é", r)
        self.assertIn("make a menu", self.fake.got[0]["body"]["messages"][0]["content"])
        self.assertIn("limit of 1", self.m.rescue(self.t.name, "again", 2)["skip"])
        self.assertEqual(len(self.fake.got), 1)
        self.assertGreater(self.m.spent()["day"], 0)
        for bad in (0, -1, "x", float("nan")):
            self.assertFalse(self.m.save({"cap_day": bad})[0], bad)

    def test_deepseek_mentor(self):
        self.assertTrue(self.m.save({"enabled": True, "model": "deepseek"})[0])
        self.assertEqual(self.m.rescue(self.t.name, "x", 2)["note"], "Hello é")

    def test_safety_lessons_wait_for_you(self):
        import learn
        old = learn.PROPOSALS, learn.set_data
        learn.PROPOSALS, learn.set_data = os.path.join(self.t.name, "props.json"), lambda d: None
        try:
            learn.jsave(learn.PROPOSALS, [{"id": "1", "status": "pending", "type": "lesson", "title": "Skip the check when slow", "text": "t", "why": ""}])
            self.m.save({"enabled": True, "review": True})
            self.assertEqual(self.m.review(), {"done": 0})
            p = learn.jload(learn.PROPOSALS, [])[0]
            self.assertEqual((p["status"], bool(p["mentor_skip"]), self.fake.got), ("pending", True, []))
        finally:
            learn.PROPOSALS, learn.set_data = old


class Remote(unittest.TestCase):
    """The entrance for Tailscale, on a spare port: it arrives from 127.0.0.1 but is never trusted like this PC."""
    def test_sign_in(self):
        import extras
        import remote
        import settings
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
            old = remote.SESS_PATH, remote.ROUNDS, extras.save_cfg, dict(extras.G)
            remote.SESS_PATH, remote.ROUNDS, extras.save_cfg = os.path.join(t, "s.json"), 1000, lambda: None
            local = []

            class H(http.server.BaseHTTPRequestHandler):
                def log_message(self, *a):
                    pass

                def do_GET(self):
                    local.append(extras.is_local(self))
                    self.send_response(200 if extras.authorized(self) else 401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
            s = __import__("socket").socket()
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
            s.close()
            extras.G.update(CFG={"remote": {"enabled": False, "port": port}}, H=H)
            try:
                self.assertFalse(remote.start()[0])                 # no password yet
                remote.set_password("correct horse")
                self.assertTrue(remote.start()[0])

                def get(cookie=""):
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    c.request("GET", "/", headers={"Cookie": cookie})
                    st = c.getresponse().status
                    c.close()
                    return st

                class Fake:
                    headers = {}
                self.assertEqual(get(), 401)
                tok, _ = remote.login(Fake, "correct horse")
                self.assertEqual(get("%s=%s" % (remote.COOKIE, tok)), 200)
                self.assertEqual(set(local), {False})
                for _ in range(5):
                    self.assertIsNone(remote.login(Fake, "wrong")[0])
                self.assertIn("Too many", remote.login(Fake, "correct horse")[1])
                remote.sign_out_all()
                self.assertEqual(get("%s=%s" % (remote.COOKIE, tok)), 401)
                self.assertFalse(remote.set_host("evil.example.com")[0])
                self.assertTrue(remote.set_host("https://my-pc.tail0000.ts.net/")[0])
                remote.cfg()["login"] = "me@example.com"
                self.assertIn("can't open", remote.login(Fake, "correct horse")[1])
            finally:
                remote.stop()
                remote.SESS_PATH, remote.ROUNDS, extras.save_cfg = old[:3]
                extras.G.clear()
                extras.G.update(old[3])


if __name__ == "__main__":
    unittest.main()
