# backend/chat.py - Chat proxy (Module 5, Step 6; hardened 2026-12-14).
"""POST /api/chat[/stream] -> llama-server /v1/chat/completions.

Accepts a single message or a full messages[] history (multi-turn:
judges ask follow-ups). Checks the stack is up first (else 503
TF-API-001). In mock mode returns a canned reply clearly marked mock.
Stdlib urllib only.

Audit fixes: timeouts scale with max_tokens (a 2048-token 14B reply
at ~3 tok/s needs ~680s; the old flat 120s guaranteed failure),
stream idle deadline (phone death mid-generation used to hang the
dashboard forever), TimeoutError/OSError converted to TF-API-005
(they used to escape as bare 500 / dead SSE), stream_options
include_usage for true token counts, first-token time recorded into
telemetry so TTFT stops being -1.
"""
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend._util import is_mock
from backend import telemetry
from orchestrator.errors import TFError

import threading

# One generation at a time (llama-server --parallel 1). Without this,
# ~40 concurrent chats exhaust the backend threadpool and the whole
# dashboard freezes (audit2 #4).
_gen_lock = threading.Lock()
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_ORIG_URLOPEN = urllib.request.urlopen


def is_generating():
    return _gen_lock.locked()


def _urlopen_local(url_or_req, timeout=2):
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        return urllib.request.urlopen(url_or_req, timeout=timeout)
    return _DIRECT_OPENER.open(url_or_req, timeout=timeout)


def _chat_url():
    """Chat URL from the state file port, not hardcoded 8080 (#7)."""
    from orchestrator import process_manager as pm
    state = pm.load_state() or {}
    port = state.get("server_port", 8080)
    if not isinstance(port, int) or not (1 <= port <= 65535):
        port = 8080
    return "http://127.0.0.1:" + str(port) + "/v1/chat/completions"


def _acquire_gen():
    if not _gen_lock.acquire(blocking=False):
        raise TFError("TF-API-008", "already generating a reply.",
                      "wait for the current reply, or press Stop generation.")
STREAM_IDLE_TIMEOUT_S = 120  # no token for 120s = server/phone is stuck


def _messages(message, messages):
    if messages:
        return [{"role": m["role"], "content": m["content"]} for m in messages]
    return [{"role": "user", "content": message}]


def _stack_model():
    """Model name of the running stack, or raise TF-API-001. Fast path
    (audit speed): state file + one /health ping, instead of do_status
    with its adb calls in front of every message's first token."""
    from orchestrator import process_manager as pm
    state = pm.load_state()
    if not state or state.get("status") != "up":
        raise TFError("TF-API-001", "stack is down. Press Start first.",
                      "POST /api/start, wait for ready, then chat.")
    port = state.get("server_port", 8080)
    try:
        with _urlopen_local(
                "http://127.0.0.1:" + str(port) + "/health", timeout=2) as r:
            ok = r.status == 200 and json.loads(
                r.read().decode("utf-8")).get("status") == "ok"
    except Exception:
        ok = False
    if not ok:
        raise TFError("TF-API-001", "stack is not answering /health. Press Stop, then Start.",
                      "POST /api/stop, then /api/start, wait for ready, then chat.")
    return state.get("model") or "3B"


def _server_error(e):
    if isinstance(e, urllib.error.HTTPError):
        return TFError("TF-API-005", "chat server replied HTTP " + str(e.code) + ".",
                       "read the server log, then run: python tetherflow.py down, then up again.")
    if isinstance(e, (TimeoutError, OSError)):
        return TFError("TF-API-005", "chat server stopped responding (timeout).",
                       "the phone may have died mid-generation; run: python tetherflow.py down, then up again.")
    return TFError("TF-API-005", "chat server unreachable: " + str(getattr(e, "reason", e)) + ".",
                   "the stack may have died; run: python tetherflow.py down, then up again.")


def chat_reply(message=None, max_tokens=256, temperature=0.7, messages=None):
    """Return {"reply", "tokens", "elapsed_ms"}. Raises TFError if the
    stack is down (TF-API-001) or the server does not answer (TF-API-005)."""
    if is_mock():
        return {"reply": "[mock] The capital of France is Paris.", "tokens": 8, "elapsed_ms": 120}
    _acquire_gen()
    try:
        return _chat_reply_locked(message, max_tokens, temperature, messages)
    finally:
        _gen_lock.release()


def _chat_reply_locked(message, max_tokens, temperature, messages):
    model = _stack_model()
    payload = json.dumps({
        "model": model,
        "messages": _messages(message, messages),
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }).encode("utf-8")
    req = urllib.request.Request(_chat_url(), data=payload, headers={"Content-Type": "application/json"})
    # ~1 tok/s worst case + prompt processing headroom, capped at 15 min.
    timeout = min(900, 60 + max_tokens)
    t0 = time.time()
    try:
        with _urlopen_local(req, timeout=timeout) as r:
            body = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise _server_error(e)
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


def chat_stream(message=None, max_tokens=256, temperature=0.7, messages=None):
    """Streaming chat. Yields {"token": str} per token, then a final
    {"done": True, "tokens": N, "elapsed_ms": M, "ttft_ms": T}.
    Acquires _gen_lock eagerly BEFORE returning the generator so concurrent
    requests get HTTP 409 instead of HTTP 200 SSE errors."""
    if not is_mock():
        _acquire_gen()

    def _gen():
        try:
            yield from _chat_stream_locked(message, max_tokens, temperature, messages)
        finally:
            if not is_mock() and _gen_lock.locked():
                _gen_lock.release()

    return _gen()


def _chat_stream_locked(message, max_tokens, temperature, messages):
    if is_mock():
        for tok in ["[mock] ", "The capital ", "of France ", "is Paris."]:
            time.sleep(0.05)
            yield {"token": tok}
        yield {"done": True, "tokens": 8, "elapsed_ms": 120, "ttft_ms": 50}
        return
    model = _stack_model()
    payload = json.dumps({
        "model": model,
        "messages": _messages(message, messages),
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }).encode("utf-8")
    req = urllib.request.Request(_chat_url(), data=payload, headers={"Content-Type": "application/json"})
    t0 = time.time()
    tokens = 0
    ttft_ms = None
    draft_n = None
    draft_accepted = None
    try:
        with _urlopen_local(req, timeout=STREAM_IDLE_TIMEOUT_S) as r:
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
                    if ttft_ms is None:
                        ttft_ms = int((time.time() - t0) * 1000)
                        telemetry.record_ttft(ttft_ms)
                    tokens += 1
                    yield {"token": tok}
                usage = obj.get("usage") or {}
                if usage.get("completion_tokens"):
                    tokens = int(usage["completion_tokens"])
                timings = obj.get("timings") or {}
                if timings.get("draft_n") is not None:
                    draft_n = int(timings["draft_n"])
                    draft_accepted = int(timings.get("draft_n_accepted") or 0)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise _server_error(e)
    elapsed_ms = int((time.time() - t0) * 1000)
    done_ev = {"done": True, "tokens": tokens, "elapsed_ms": elapsed_ms,
               "ttft_ms": ttft_ms if ttft_ms is not None else -1}
    if draft_n is not None:
        done_ev["draft_n"] = draft_n
        done_ev["draft_n_accepted"] = draft_accepted
    yield done_ev
