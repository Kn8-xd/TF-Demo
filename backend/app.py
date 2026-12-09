# backend/app.py - TetherFlow backend (Module 5). Thin FastAPI wrapper around the orchestrator.
# Step 5: read-only endpoints + background start/stop (jobs.py).
# Each endpoint calls the orchestrator/planner and returns JSON. No new logic here.
import argparse
import contextlib
import io
import json
import os
import re
import sys
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config_loader import load_config
from mock.mock_devices import get_mock_devices
from orchestrator.cli import _quiet_lock, do_doctor, do_down, do_status, resolve_model
from orchestrator.errors import TFError
from contracts.models import DeviceStatus
from planner.device_probe import probe_laptop, probe_phone
from planner.fit_advisor import fit_model
from backend import chat, jobs, ram, telemetry

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "tetherflow.toml"

app = FastAPI(title="TetherFlow", version="0.1.0")


def _is_mock():
    # P1-7: "2" is the fast mock (canned ready, no server). It must still
    # read as mock here, or /api/devices would do a real probe.
    return os.environ.get("TETHERFLOW_MOCK", "") in ("1", "2")


def _config():
    return load_config(str(CONFIG_PATH))


def _default_ctx():
    try:
        return int(_config()["planner"]["context_length"])
    except Exception:
        return 2048


def _call_quiet(fn, *args):
    """Run an orchestrator do_* that prints CLI lines, capturing stdout so the
    server log is not flooded. Returns the dict it returns."""
    buf = io.StringIO()
    # P0-5: redirect_stdout swaps the process-wide sys.stdout, so serialise
    # concurrent calls with the shared lock or prints leak between requests.
    with _quiet_lock, contextlib.redirect_stdout(buf):
        return fn(*args)


def _tf_error_response(e):
    """Map a TFError to (status_code, error dict)."""
    code = e.code or "TF-API-000"
    if code in ("TF-API-001", "TF-API-005"):
        status = 503
    elif code == "TF-PLAN-001":
        status = 404
    elif code in ("TF-PLAN-003", "TF-CONFIG-004"):
        status = 422
    elif code.startswith("TF-ADB"):
        status = 503
    else:
        status = 400
    return status, {"error": code, "message": e.message, "fix": e.fix}


class PlanRequest(BaseModel):
    model: str = "3B"
    ctx: int | None = None


class StartRequest(BaseModel):
    model: str = "3B"
    cpu_only: bool = False
    tensor_split: str | None = None


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    # P1-4: bound the knobs. An unbounded max_tokens could ask llama-server
    # to generate forever and block a worker; a wild temperature is a typo.
    max_tokens: int = Field(default=256, ge=1, le=2048)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)


class FreeRamRequest(BaseModel):
    dry_run: bool = True


def _plain_to_tferror(e):
    """Convert a plain ValueError/FileNotFoundError from the planner into a
    TFError, reading the TF-XXX-NNN code out of the message. Lets the
    callers return a clean status instead of a 500 with a traceback."""
    m = re.search(r"TF-[A-Z]+-\d+", str(e))
    code = m.group(0) if m else "TF-API-000"
    return TFError(code, str(e), "Check the model file and context, then retry.")


def _fit_plan(model_name, ctx):
    """Resolve a model name + ctx to a SplitPlan dict. Raises TFError."""
    try:
        path = resolve_model(model_name)
        plan = fit_model(str(path), ctx=ctx)
    except TFError:
        raise
    except (ValueError, FileNotFoundError) as e:
        # P0-6: the planner raises plain ValueError/FileNotFoundError for a
        # bad ctx (TF-CONFIG-004), a corrupt GGUF (TF-PLAN-002/003) and a
        # missing file. Convert so the API returns a clean status, not 500.
        raise _plain_to_tferror(e)
    return plan.model_dump(mode="json")


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "tetherflow-backend"}


# P1-2: cache the do_status dict for 2 s. The dashboard polls /api/status
# every 1 s and do_status runs ~3 adb calls each time, so this roughly
# halves the status cost. The job is NEVER cached — it is always attached
# live, so a start/stop shows up immediately. Status is at most 2 s stale.
STATUS_CACHE_TTL_S = 2.0
_status_cache = {"value": None, "fetched_at": 0.0}


@app.get("/api/status")
def api_status():
    now = time.time()
    cached = _status_cache["value"]
    if cached is not None and (now - _status_cache["fetched_at"]) < STATUS_CACHE_TTL_S:
        st = dict(cached)
    else:
        try:
            st = _call_quiet(do_status, None)
        except TFError as e:
            status, body = _tf_error_response(e)
            return JSONResponse(status_code=status, content=body)
        _status_cache["value"] = dict(st)
        _status_cache["fetched_at"] = now
    st["job"] = jobs.get_job()
    return st


@app.get("/api/devices")
def api_devices():
    if _is_mock():
        return [d.model_dump(mode="json") for d in get_mock_devices()]
    devices = []
    try:
        devices.append(probe_laptop().model_dump(mode="json"))
    except Exception as e:
        return JSONResponse(status_code=503, content={"error": "TF-API-004", "message": "laptop probe failed: " + str(e), "fix": "check psutil and tetherflow.toml"})
    try:
        devices.append(probe_phone().model_dump(mode="json"))
    except Exception as e:
        # P1-6: phone unplugged / adb down — return the phone as
        # "disconnected" instead of hiding it. The dashboard can show
        # "phone not connected" instead of silently listing one device.
        # RAM/cores are 0 (unknown, not measured) and the error is in
        # warnings, so the entry is honest about what it does not know.
        print("[backend] phone probe failed: " + str(e))
        devices.append(DeviceStatus(
            device_id="phone", type="phone", model="unknown", os="unknown",
            total_ram_gb=0.0, free_ram_gb=0.0, usable_ram_gb=0.0,
            cpu="unknown", cpu_cores=0,
            connection="disconnected", transport="none",
            last_seen_unix=int(time.time()),
            warnings=["phone probe failed: " + str(e)],
        ).model_dump(mode="json"))
    return devices


@app.get("/api/fit")
def api_fit(model: str = "3B", ctx: int | None = None):
    if ctx is None:
        ctx = _default_ctx()
    try:
        return _fit_plan(model, ctx)
    except TFError as e:
        status, body = _tf_error_response(e)
        return JSONResponse(status_code=status, content=body)


@app.post("/api/plan")
def api_plan(req: PlanRequest):
    ctx = req.ctx if req.ctx is not None else _default_ctx()
    try:
        return _fit_plan(req.model, ctx)
    except TFError as e:
        status, body = _tf_error_response(e)
        return JSONResponse(status_code=status, content=body)


@app.post("/api/start", status_code=202)
def api_start(req: StartRequest):
    job, err = jobs.start_job(req.model, req.cpu_only, req.tensor_split)
    if err:
        return JSONResponse(status_code=409, content=err)
    return {"status": "starting", "job_id": job["job_id"], "model": job["model"]}


@app.post("/api/stop")
def api_stop():
    job = jobs.get_job()
    if job and job.get("status") == "starting":
        return JSONResponse(status_code=409, content={
            "error": "TF-API-002",
            "message": "A start is in progress. Wait for it to finish, then press Stop.",
            "fix": "If the start is stuck, run: python tetherflow.py down --force",
        })
    try:
        return _call_quiet(do_down, argparse.Namespace(force=False))
    except TFError as e:
        status, body = _tf_error_response(e)
        return JSONResponse(status_code=status, content=body)


@app.post("/api/chat")
def api_chat(req: ChatRequest):
    job = jobs.get_job()
    if job and job.get("status") == "starting":
        return JSONResponse(status_code=503, content={
            "error": "TF-API-001",
            "message": "Stack is still starting. Wait for READY, then chat.",
            "fix": "Wait for the status pill to turn green (up), then send your message.",
        })
    try:
        return chat.chat_reply(req.message, req.max_tokens, req.temperature)
    except TFError as e:
        status, body = _tf_error_response(e)
        return JSONResponse(status_code=status, content=body)


@app.post("/api/chat/stream")
def api_chat_stream(req: ChatRequest):
    """P2-1: streaming chat (SSE). Tokens arrive as `data: {"token": ...}`
    lines, then a final `data: {"done": true, "tokens": N,
    "elapsed_ms": M}` line. If the stack is starting, this returns the
    same 503 JSON as /api/chat instead of a stream. A TFError raised
    mid-stream becomes a `data: {"error": {...}}` event, not a 500."""
    job = jobs.get_job()
    if job and job.get("status") == "starting":
        return JSONResponse(status_code=503, content={
            "error": "TF-API-001",
            "message": "Stack is still starting. Wait for READY, then chat.",
            "fix": "Wait for the status pill to turn green (up), then send your message.",
        })

    def _sse():
        try:
            for event in chat.chat_stream(req.message, req.max_tokens, req.temperature):
                yield "data: " + json.dumps(event) + "\n\n"
        except TFError as e:
            _status, body = _tf_error_response(e)
            yield "data: " + json.dumps({"error": body}) + "\n\n"

    return StreamingResponse(_sse(), media_type="text/event-stream")


@app.post("/api/free-ram")
def api_free_ram(req: FreeRamRequest):
    return ram.free_ram(dry_run=req.dry_run)


@app.get("/api/doctor")
def api_doctor():
    try:
        return _call_quiet(do_doctor, None)
    except TFError as e:
        status, body = _tf_error_response(e)
        return JSONResponse(status_code=status, content=body)


@app.get("/api/metrics")
def api_metrics():
    return telemetry.get_metrics()


# Module 6 dashboard: serve backend/static/ at /. Mounted LAST so the
# /api/* routes above take precedence. html=True serves index.html at /.
_STATIC_DIR = Path(__file__).resolve().parent / "static"
if _STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(_STATIC_DIR), html=True), name="static")
