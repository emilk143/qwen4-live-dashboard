"""Quick answers from models that cannot switch their thinking off.

Qwen Live asks for short answers with enable_thinking false. Some models (Muse Glimmer 1.5 for example) ignore that and
only know reasoning_effort, so they could use up a short answer limit on thinking and reply with nothing. For those,
quick() asks for the lowest effort and leaves room to think first. All other models get exactly the request as it was.
"""
import json
import time
import urllib.request

_seen = {}


def always_thinks(url):
    """Asks llama.cpp's /props which settings the chat template reads. Other servers: False. Remembered for 30 seconds,
    because the model behind the address can change."""
    base = url.split("/v1/")[0].rstrip("/")
    if time.time() - _seen.get(base, (0, 0))[0] > 30:
        try:
            with urllib.request.urlopen(base + "/props", timeout=5) as r:
                t = json.loads(r.read().decode("utf-8")).get("chat_template") or ""
            ans = "reasoning_effort" in t and "enable_thinking" not in t
        except Exception:  # noqa: BLE001
            ans = False
        _seen[base] = (time.time(), ans)
    return _seen[base][1]


def quick(body, url):
    if always_thinks(url):
        body["chat_template_kwargs"] = {"reasoning_effort": "low"}
        body["max_tokens"] = (body.get("max_tokens") or 900) + 2000
    return body
