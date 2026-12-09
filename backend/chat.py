# backend/chat.py - Chat proxy (Module 5, Step 6). Forwards a user message to
# the running llama-server and returns the reply. Non-streaming in v1.
"""POST /api/chat -> llama-server /v1/chat/completions (OpenAI-compatible).
Checks the stack is up first (else 503 TF-API-001). In mock mode returns a
canned reply clearly marked mock. Uses stdlib urllib (no new dependency).
"""
import contextlib
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orchestrator.cli import _quiet_lock, do_status
from orchestrator.errors import TFError

CHAT_URL = "http://127.0.0.1:8080/v1/chat/completions"


def _is_mock():
    # P1-7: "2" is the fast mock. It must still read as mock here, or
    # /api/chat would try a real llama-server call.
    return os.environ.get("TETHERFLOW_MOCK", "") in ("1", "2")


def _call_quiet(fn, *args):
    buf = io.StringIO()
    # P0-5: redirect_stdout swaps the process-wide sys.stdout, so serialise
    # concurrent calls with the shared lock or prints leak between requests.
    with _quiet_lock, contextlib.redirect_stdout(buf):
        return fn(*args)


def chat_reply(message, max_tokens=256, temperature=0.7):
    """Return {"reply", "tokens", "elapsed_ms"}. Raises TFError if the stack
    is down (TF-API-001) or the server does not answer (TF-API-005)."""
    if _is_mock():
        return {"reply": "[mock] The capital of France is Paris.", "tokens": 8, "elapsed_ms": 120}
    # Stack up?
    try:
        st = _call_quiet(do_status, None)
    except Exception:
        st = {"status": "down"}
    if st.get("status") != "up":
        raise TFError("TF-API-001", "stack is down. Press Start first.",
                      "POST /api/start, wait for ready, then chat.")
    model = st.get("model") or "3B"
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": message}],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }).encode("utf-8")
    req = urllib.request.Request(CHAT_URL, data=payload, headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            body = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise TFError("TF-API-005", "chat server replied HTTP " + str(e.code) + ".",
                      "read the server log, then run: python tetherflow.py down, then up again.")
    except urllib.error.URLError as e:
        raise TFError("TF-API-005", "chat server unreachable: " + str(e.reason) + ".",
                      "the stack may have died; run: python tetherflow.py down, then up again.")
    except (json.JSONDecodeError, ValueError):
        raise TFError("TF-API-005", "chat server gave a bad reply.",
                      "read the server log, then run: python tetherflow.py down, then up again.")
    elapsed_ms = int((time.time() - t0) * 1000)
    try:
        reply = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise TFError("TF-API-005", "chat server reply had no content.",
                      "read the server log, then run: python tetherflow.py down, then up again.")
    usage = body.get("usage") or {}
    tokens = usage.get("total_tokens")
    if tokens is None:
        tokens = (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)
    return {"reply": reply, "tokens": int(tokens), "elapsed_ms": elapsed_ms}
