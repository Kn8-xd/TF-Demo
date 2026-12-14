# backend/_util.py - shared backend helpers (audit 2026-12-14).
"""call_quiet without the global lock.

The old _call_quiet (copied in 4 files) used contextlib.redirect_stdout,
which swaps the process-wide sys.stdout, so a shared lock serialised
every caller. The start job held that lock across the whole 15-60s
do_up, freezing /api/status, /api/metrics, /api/stop and chat exactly
while the dashboard showed "Starting..." (backend audit C1).

Fix: install a thread-aware stdout proxy once. Each thread that calls
call_quiet registers its own capture buffer; writes from that thread go
to the buffer, writes from every other thread go to the real stdout.
No lock is held across the wrapped call, so polls stay live during a
start. Worker threads spawned inside the call (the phone-setup thread)
print to the server log — informative, not captured.
"""
import io
import os
import sys
import threading

_real_stdout = sys.stdout
_local = threading.local()
_installed = False


class _StdoutProxy:
    def write(self, s):
        buf = getattr(_local, "buf", None)
        if buf is not None:
            return buf.write(s)
        return _real_stdout.write(s)

    def flush(self):
        buf = getattr(_local, "buf", None)
        if buf is not None:
            return buf.flush()
        return _real_stdout.flush()

    def __getattr__(self, name):
        return getattr(_real_stdout, name)


def ensure_proxy():
    global _installed
    if not _installed:
        sys.stdout = _StdoutProxy()
        _installed = True


def call_quiet(fn, *args, **kwargs):
    """Run fn capturing THIS thread's stdout. Returns fn's result."""
    ensure_proxy()
    buf = io.StringIO()
    prev = getattr(_local, "buf", None)
    _local.buf = buf
    try:
        return fn(*args, **kwargs)
    finally:
        _local.buf = prev


def is_mock():
    # "1" = mock phone, "2" = fast mock (canned ready, no server).
    # Both must read as mock in the backend.
    return os.environ.get("TETHERFLOW_MOCK", "") in ("1", "2")
