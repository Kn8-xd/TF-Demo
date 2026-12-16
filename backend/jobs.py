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
from orchestrator.cli import do_down, do_status, do_up
from orchestrator.errors import TFError

_lock = threading.Lock()
_lifecycle_lock = threading.Lock()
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


def start_job(model, cpu_only=False, tensor_split=None, force_split=False, spec=False,
              on_start=None, on_done=None):
    """Start a background up. Returns (job_dict, None) on success, or
    (None, error_dict) with a 409 reason if a start is already running or the
    stack is already up. The caller maps error_dict to the HTTP response."""
    global _job
    job_id = _new_job_id()
    started_at = time.strftime("%Y-%m-%d %H:%M:%S")
    job = {"job_id": job_id, "status": "starting", "model": model,
           "started_at": started_at, "result": None, "error": None}
    with _lifecycle_lock:
        # Claim the slot under the lock BEFORE calling do_status so two concurrent
        # start calls or stop/reset calls cannot interleave before _run_up launches.
        with _lock:
            if _job and _job.get("status") == "starting":
                return None, {"error": "TF-API-002", "message": "a start is already in progress",
                              "fix": "wait for the current start to finish, then retry.",
                              "job_id": _job["job_id"]}
            prev_job = _job
            _job = job
        try:
            st = call_quiet(do_status, None)
        except Exception:
            st = {"status": "down"}
        if st.get("status") in ("up", "starting"):
            with _lock:
                if _job is job:
                    _job = prev_job
            msg = "a start is already in progress" if st.get("status") == "starting" else "stack is already up"
            return None, {"error": "TF-API-002", "message": msg,
                          "fix": "press Stop first, or wait for the active stack."}
        if on_start is not None:
            try:
                on_start()
            except Exception:
                pass
        t = threading.Thread(target=_run_up, args=(job_id, model, cpu_only, tensor_split, started_at, force_split, spec, on_done), daemon=True)
        t.start()
        return dict(job), None


def stop_or_reset(force=False, on_done=None):
    """Serialized Stop / Reset against start_job so stop cannot check
    status before a racing start launches do_up. Raises TFError on lock
    conflict (including TF-ORCH-015 during force reset)."""
    from backend import chat
    chat.cancel_generation()
    with _lifecycle_lock:
        with _lock:
            if _job and _job.get("status") == "starting":
                action = "reset" if force else "press Stop"
                raise TFError("TF-API-002",
                              "A start is in progress. Wait for it to finish, then " + action + ".",
                              "If the start is stuck, run: python tetherflow.py down --force")
        if force:
            try:
                call_quiet(do_down, argparse.Namespace(force=True))
            except TFError as e:
                if e.code == "TF-ORCH-015":
                    raise
            except Exception:
                pass
            result = {"status": "reset"}
        else:
            result = call_quiet(do_down, argparse.Namespace(force=False))
        clear_job()
        if on_done is not None:
            try:
                on_done()
            except Exception:
                pass
        return result
