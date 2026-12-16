# backend/chat.py - Chat proxy (Module 5, Step 6; hardened 2026-12-14).
"""POST /api/chat[/stream] -> llama-server /v1/chat/completions.

Accepts a single message or a full messages[] history (multi-turn:
judges ask follow-ups). Checks the stack is up first (else 503
TF-API-001). In mock mode returns a canned reply clearly marked mock.
Uses pooled httpx for persistent loopback connections + fast stream abort.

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
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend._util import is_mock
from backend import telemetry
from orchestrator.errors import TFError

# One generation at a time (llama-server --parallel 1). Without this,
# ~40 concurrent chats exhaust the backend threadpool and the whole
# dashboard freezes (audit2 #4).
_gen_lock = threading.Lock()
_active_lock = threading.Lock()
_active_cancel = None
_client_lock = threading.Lock()
_http_client = None
_ORIG_URLOPEN = urllib.request.urlopen


def is_generating():
    return _gen_lock.locked()


def _get_client():
    global _http_client
    with _client_lock:
        if _http_client is None or _http_client.is_closed:
            # trust_env=False bypasses HTTP(S)_PROXY on 127.0.0.1 and keeps TCP sockets pooled.
            _http_client = httpx.Client(trust_env=False)
        return _http_client


def close_client():
    """Close the pooled HTTP client (used at shutdown/test teardown)."""
    global _http_client
    with _client_lock:
        if _http_client is not None:
            try:
                _http_client.close()
            except Exception:
                pass
            _http_client = None


def cancel_generation():
    """Force-close the active llama-server HTTP stream so a blocked stream
    or reply exits immediately instead of waiting up to STREAM_IDLE_TIMEOUT_S."""
    with _active_lock:
        fn = _active_cancel
    if fn is None:
        return False
    try:
        fn()
        return True
    except Exception:
        return False


def _set_active_cancel(fn):
    global _active_cancel
    with _active_lock:
        _active_cancel = fn


class _HttpxResp:
    """Urllib-response-compatible wrapper over an active httpx stream."""
    def __init__(self, ctx, resp):
        self._ctx = ctx
        self._resp = resp
        self.status = resp.status_code
        self.aborted = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self._ctx.__exit__(*exc)
        except Exception:
            pass
        return False

    def read(self):
        return self._resp.read()

    def __iter__(self):
        for line in self._resp.iter_lines():
            yield (line + "\n").encode("utf-8")

    def abort(self):
        self.aborted = True
        try:
            self._resp.close()
        except Exception:
            pass


def _open_keepalive(url_or_req, timeout=2):
    if isinstance(url_or_req, urllib.request.Request):
        url = url_or_req.full_url
        data = url_or_req.data
        headers = dict(url_or_req.header_items())
        method = "POST" if data is not None else "GET"
    else:
        url = str(url_or_req)
        data = None
        headers = {}
        method = "GET"
    ctx = _get_client().stream(method, url, content=data, headers=headers, timeout=timeout)
    resp = ctx.__enter__()
    if resp.status_code >= 400:
        try:
            resp.read()
        finally:
            try:
                ctx.__exit__(None, None, None)
            except Exception:
                pass
        raise urllib.error.HTTPError(url, resp.status_code, resp.reason_phrase, resp.headers, None)
    return _HttpxResp(ctx, resp)


def _urlopen_local(url_or_req, timeout=2):
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        return urllib.request.urlopen(url_or_req, timeout=timeout)
    return _open_keepalive(url_or_req, timeout=timeout)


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
    if isinstance(e, (TimeoutError, httpx.TimeoutException, OSError)):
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
            if hasattr(r, "abort"):
                _set_active_cancel(r.abort)
            body = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, httpx.HTTPError, TimeoutError, OSError) as e:
        raise _server_error(e)
    except (json.JSONDecodeError, ValueError):
        raise TFError("TF-API-005", "chat server gave a bad reply.",
                      "read the server log, then run: python tetherflow.py down, then up again.")
    finally:
        _set_active_cancel(None)
    elapsed_ms = int((time.time() - t0) * 1000)
    try:
        reply = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise TFError("TF-API-005", "chat server reply had no content.",
                      "read the server log, then run: python tetherflow.py down, then up again.")
    usage = body.get("usage") or {}
    tokens = usage.get("completion_tokens")
    if tokens is None:
        tokens = usage.get("total_tokens")
    if tokens is None:
        tokens = (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)
    return {"reply": reply, "tokens": int(tokens), "elapsed_ms": elapsed_ms}


class _LockedStream:
    """Release _gen_lock cleanly even if the stream is closed before iterating."""
    def __init__(self, inner, release_lock):
        self._inner = inner
        self._release = release_lock

    def __iter__(self):
        return self

    def __next__(self):
        try:
            return next(self._inner)
        except BaseException:
            self.close()
            raise

    def close(self):
        try:
            self._inner.close()
        finally:
            if self._release:
                self._release = False
                try:
                    _gen_lock.release()
                except RuntimeError:
                    pass

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def chat_stream(message=None, max_tokens=256, temperature=0.7, messages=None):
    """Streaming chat. Yields {"token": str} per token, then a final
    {"done": True, "tokens": N, "elapsed_ms": M, "ttft_ms": T}.
    Acquires _gen_lock eagerly BEFORE returning the iterator so concurrent
    requests get HTTP 409 instead of HTTP 200 SSE errors."""
    locked = not is_mock()
    if locked:
        _acquire_gen()
    return _LockedStream(_chat_stream_locked(message, max_tokens, temperature, messages), locked)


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
    r_ref = None
    try:
        with _urlopen_local(req, timeout=STREAM_IDLE_TIMEOUT_S) as r:
            r_ref = r
            if hasattr(r, "abort"):
                _set_active_cancel(r.abort)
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
    except (urllib.error.URLError, httpx.HTTPError, TimeoutError, OSError) as e:
        if getattr(r_ref, "aborted", False):
            return
        raise _server_error(e)
    finally:
        _set_active_cancel(None)
    elapsed_ms = int((time.time() - t0) * 1000)
    done_ev = {"done": True, "tokens": tokens, "elapsed_ms": elapsed_ms,
               "ttft_ms": ttft_ms if ttft_ms is not None else -1}
    if draft_n is not None:
        done_ev["draft_n"] = draft_n
        done_ev["draft_n_accepted"] = draft_accepted
    yield done_ev
