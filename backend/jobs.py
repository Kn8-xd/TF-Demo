# backend/jobs.py - Background start-job manager (Module 5, Step 5).
"""One start job at a time. A plain threading.Thread runs do_up; the dashboard
polls GET /api/status (which includes the job) instead of waiting on a slow
HTTP call. The job dict is guarded by a lock. No asyncio, no event-loop use.
"""
import argparse
import threading
import time
import uuid

from backend._util import call_quiet
from orchestrator.cli import do_status, do_up
from orchestrator.errors import TFError

_lock = threading.Lock()
_job = None  # the current (or last) start job dict, or None


def _new_job_id():
    return uuid.uuid4().hex[:8]


def clear_job():
    """Forget the last job (audit I9: after Stop, /api/status kept
    reporting job.status='ready' while the stack was down)."""
    global _job
    with _lock:
        _job = None


def get_job():
    """Return the current/last start job dict, or None if never started."""
    with _lock:
        return dict(_job) if _job else None


def _run_up(job_id, model, cpu_only, tensor_split, started_at, force_split=False, spec=False, on_done=None):
    """Thread target: run do_up, record ready (with proof) or failed (TFError)."""
    global _job
    try:
        args = argparse.Namespace(model=model, cpu_only=cpu_only, tensor_split=tensor_split, force_split=force_split, spec=spec)
        result = call_quiet(do_up, args)
        with _lock:
            if _job and _job.get("job_id") == job_id:
                _job = {"job_id": job_id, "status": "ready", "model": model,
                        "started_at": started_at, "result": result, "error": None}
    except TFError as e:
        with _lock:
            if not (_job and _job.get("job_id") == job_id):
                return
            _job = {"job_id": job_id, "status": "failed", "model": model,
                    "started_at": started_at, "result": None,
                    "error": {"error": e.code, "message": e.message, "fix": e.fix}}
    except Exception as e:
        with _lock:
            if not (_job and _job.get("job_id") == job_id):
                return
            _job = {"job_id": job_id, "status": "failed", "model": model,
                    "started_at": started_at, "result": None,
                    "error": {"error": "TF-API-000", "message": "unexpected: " + str(e),
                              "fix": "paste the server log when reporting this."}}
    finally:
        if on_done is not None:
            try:
                on_done()
            except Exception:
                pass


def start_job(model, cpu_only=False, tensor_split=None, force_split=False, spec=False, on_done=None):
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
    # Already up or starting? (do_status prints, so suppress it; it does not raise.)
    try:
        st = call_quiet(do_status, None)
    except Exception:
        st = {"status": "down"}
    if st.get("status") in ("up", "starting"):
        # Roll the claim back so a later start is not blocked by a job
        # that never actually started.
        with _lock:
            if _job is job:
                _job = prev_job
        msg = "a start is already in progress" if st.get("status") == "starting" else "stack is already up"
        return None, {"error": "TF-API-002", "message": msg,
                      "fix": "press Stop first, or wait for the active stack."}
    t = threading.Thread(target=_run_up, args=(job_id, model, cpu_only, tensor_split, started_at, force_split, spec, on_done), daemon=True)
    t.start()
    return dict(job), None
