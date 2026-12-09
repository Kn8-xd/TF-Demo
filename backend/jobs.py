# backend/jobs.py - Background start-job manager (Module 5, Step 5).
"""One start job at a time. A plain threading.Thread runs do_up; the dashboard
polls GET /api/status (which includes the job) instead of waiting on a slow
HTTP call. The job dict is guarded by a lock. No asyncio, no event-loop use.
"""
import argparse
import contextlib
import io
import threading
import time
import uuid

from orchestrator.cli import _quiet_lock, do_status, do_up
from orchestrator.errors import TFError

_lock = threading.Lock()
_job = None  # the current (or last) start job dict, or None


def _call_quiet(fn, *args):
    buf = io.StringIO()
    # P0-5: redirect_stdout swaps the process-wide sys.stdout, so serialise
    # concurrent calls with the shared lock or prints leak between requests.
    # (This is the shared _quiet_lock, not this file's job-state _lock.)
    with _quiet_lock, contextlib.redirect_stdout(buf):
        return fn(*args)


def _new_job_id():
    return uuid.uuid4().hex[:8]


def get_job():
    """Return the current/last start job dict, or None if never started."""
    with _lock:
        return dict(_job) if _job else None


def _run_up(job_id, model, cpu_only, tensor_split, started_at):
    """Thread target: run do_up, record ready (with proof) or failed (TFError)."""
    global _job
    try:
        args = argparse.Namespace(model=model, cpu_only=cpu_only, tensor_split=tensor_split)
        result = _call_quiet(do_up, args)
        with _lock:
            _job = {"job_id": job_id, "status": "ready", "model": model,
                    "started_at": started_at, "result": result, "error": None}
    except TFError as e:
        with _lock:
            _job = {"job_id": job_id, "status": "failed", "model": model,
                    "started_at": started_at, "result": None,
                    "error": {"error": e.code, "message": e.message, "fix": e.fix}}
    except Exception as e:
        with _lock:
            _job = {"job_id": job_id, "status": "failed", "model": model,
                    "started_at": started_at, "result": None,
                    "error": {"error": "TF-API-000", "message": "unexpected: " + str(e),
                              "fix": "paste the server log when reporting this."}}


def start_job(model, cpu_only=False, tensor_split=None):
    """Start a background up. Returns (job_dict, None) on success, or
    (None, error_dict) with a 409 reason if a start is already running or the
    stack is already up. The caller maps error_dict to the HTTP response."""
    global _job
    job_id = _new_job_id()
    started_at = time.strftime("%Y-%m-%d %H:%M:%S")
    job = {"job_id": job_id, "status": "starting", "model": model,
           "started_at": started_at, "result": None, "error": None}
    # P1-9: claim the slot under the lock BEFORE calling do_status.
    # do_status takes time (it prints, reads the state file, probes the
    # port), so two concurrent calls could both see "no start in
    # progress", both call do_status, and both start do_up — two 202s.
    # Claiming first makes the second call see "starting" and return 409.
    with _lock:
        if _job and _job.get("status") == "starting":
            return None, {"error": "TF-API-002", "message": "a start is already in progress",
                          "fix": "wait for the current start to finish, then retry.",
                          "job_id": _job["job_id"]}
        prev_job = _job
        _job = job
    # Already up? (do_status prints, so suppress it; it does not raise.)
    try:
        st = _call_quiet(do_status, None)
    except Exception:
        st = {"status": "down"}
    if st.get("status") == "up":
        # Roll the claim back so a later start is not blocked by a job
        # that never actually started.
        with _lock:
            if _job is job:
                _job = prev_job
        return None, {"error": "TF-API-002", "message": "stack is already up",
                      "fix": "press Stop first, or use the running stack."}
    t = threading.Thread(target=_run_up, args=(job_id, model, cpu_only, tensor_split, started_at), daemon=True)
    t.start()
    return dict(job), None
