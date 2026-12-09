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


def chat_stream(message, max_tokens=256, temperature=0.7):
    """P2-1: streaming chat. Yields {"token": str} per token as it arrives,
    then a final {"done": True, "tokens": N, "elapsed_ms": M}. Raises
    TFError like chat_reply if the stack is down (TF-API-001) or the
    server does not answer (TF-API-005). Reads llama-server's SSE
    (stream: true) line by line with stdlib urllib — no new dependency."""
    if _is_mock():
        # Canned mock stream: a few tokens with a small delay, so the
        # dashboard's incremental rendering is actually exercised.
        for tok in ["[mock] ", "The capital ", "of France ", "is Paris."]:
            time.sleep(0.05)
            yield {"token": tok}
        yield {"done": True, "tokens": 8, "elapsed_ms": 120}
        return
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
        "stream": True,
    }).encode("utf-8")
    req = urllib.request.Request(CHAT_URL, data=payload, headers={"Content-Type": "application/json"})
    t0 = time.time()
    tokens = 0
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except (json.JSONDecodeError, ValueError):
                    continue
                try:
                    delta = obj["choices"][0].get("delta") or {}
                    tok = delta.get("content")
                except (KeyError, IndexError, TypeError):
                    tok = None
                if tok:
                    tokens += 1
                    yield {"token": tok}
                usage = obj.get("usage") or {}
                if usage.get("total_tokens"):
                    tokens = int(usage["total_tokens"])
    except urllib.error.HTTPError as e:
        raise TFError("TF-API-005", "chat server replied HTTP " + str(e.code) + ".",
                      "read the server log, then run: python tetherflow.py down, then up again.")
    except urllib.error.URLError as e:
        raise TFError("TF-API-005", "chat server unreachable: " + str(e.reason) + ".",
                      "the stack may have died; run: python tetherflow.py down, then up again.")
    elapsed_ms = int((time.time() - t0) * 1000)
    yield {"done": True, "tokens": tokens, "elapsed_ms": elapsed_ms}
