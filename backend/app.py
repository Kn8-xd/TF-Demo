# backend/app.py - TetherFlow backend (Module 5; hardened 2026-12-14).
# Thin FastAPI wrapper around the orchestrator. Each endpoint calls the
# orchestrator/planner and returns JSON. No new logic here.
#
# Audit hardening: thread-local stdout capture (dashboard no longer
# freezes during Start), input bounds, Origin/Host guard (any open
# website could POST /api/stop cross-origin), docs endpoints off,
# TF-API-000 shape for unexpected errors, doctor/fit/devices caches,
# job cleared on stop, plus /api/models, /api/preflight, /api/runs,
# /api/reset.
import contextlib
import json
import re
import sys
import threading
import time
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config_loader import load_config
from mock.mock_devices import get_mock_devices
from orchestrator.cli import do_doctor, do_status, resolve_model
from orchestrator.errors import TFError
from contracts.models import DeviceStatus
from planner.device_probe import probe_laptop, probe_phone
from planner.fit_advisor import fit_model
from backend import chat, jobs, ram, telemetry
from backend._util import call_quiet, ensure_proxy, is_mock

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "tetherflow.toml"
VERSION = "0.2.0"

ensure_proxy()


def _prewarm_gguf_cache():
    """Warm the GGUF-info cache for every model in models/ at backend
    start (audit S10: a cold parse is 11.6s inside the first fit/up;
    warming here moves it off the demo path entirely)."""
    import threading

    def _warm():
        try:
            from orchestrator import model_registry
            from planner.gguf_reader import read_gguf_info
            for f in call_quiet(model_registry.all_model_files, _config()):
                try:
                    read_gguf_info(str(f))
                except Exception:
                    pass
        except Exception:
            pass

    threading.Thread(target=_warm, daemon=True).start()


_prewarm_gguf_cache()


@contextlib.asynccontextmanager
async def _lifespan(_app):
    try:
        yield
    finally:
        chat.close_client()
        telemetry.close_client()


app = FastAPI(title="TetherFlow", version=VERSION,
              docs_url=None, redoc_url=None, openapi_url=None,
              lifespan=_lifespan)
# Bind is 127.0.0.1 by launch command; this stops Host-header tricks
# and (with the Origin check below) cross-origin form posts from any
# website the presenter has open (audit I2).
app.add_middleware(TrustedHostMiddleware,
                   allowed_hosts=["127.0.0.1", "localhost", "testserver"])


MAX_BODY_BYTES = 512 * 1024


def _backend_port():
    try:
        return int((_config().get("ports") or {}).get("backend", 8000))
    except Exception:
        return 8000


@app.middleware("http")
async def _origin_guard(request: Request, call_next):
    # Exact origin match. Prefix matching let http://127.0.0.1.evil.com
    # and http://127.0.0.1@evil.com drive stop/reset/free-ram from any
    # website (audit2 critical). Missing Origin = local process/curl,
    # which already has user privileges: accepted local trust model.
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        origin = request.headers.get("origin")
        if origin:
            from urllib.parse import urlparse
            port = _backend_port()
            parsed = urlparse(origin)
            ok = (parsed.scheme == "http"
                  and parsed.hostname in ("127.0.0.1", "localhost")
                  and parsed.port in (None, port))
            if not ok:
                return JSONResponse(status_code=403, content={
                    "error": "TF-API-006",
                    "message": "cross-origin request refused.",
                    "fix": "use the TetherFlow dashboard on 127.0.0.1:" + str(port) + ".",
                })
        # Body size cap: enforce on both Content-Length and chunked bodies so
        # a huge POST never spikes RAM on a memory-constrained demo laptop.
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
            return JSONResponse(status_code=413, content={
                "error": "TF-API-009", "message": "request body too large.",
                "fix": "keep chat history and prompts reasonable."})
        if not (length and length.isdigit()):
            chunks = []
            seen = 0
            async for chunk in request.stream():
                seen += len(chunk)
                if seen > MAX_BODY_BYTES:
                    return JSONResponse(status_code=413, content={
                        "error": "TF-API-009", "message": "request body too large.",
                        "fix": "keep chat history and prompts reasonable."})
                chunks.append(chunk)
            request._body = b"".join(chunks)
    return await call_next(request)


from fastapi.exceptions import RequestValidationError


@app.exception_handler(RequestValidationError)
async def _validation_shape(request: Request, exc: RequestValidationError):
    # Same {error,message,fix} shape as everything else (audit2).
    first = (exc.errors() or [{}])[0]
    where = ".".join(str(x) for x in first.get("loc", []))
    return JSONResponse(status_code=422, content={
        "error": "TF-API-010",
        "message": "invalid request" + (": " + where if where else "") + ".",
        "fix": "check the values and retry.",
    })


@app.exception_handler(Exception)
async def _unexpected(request: Request, exc: Exception):
    # Audit I4: unexpected errors keep the {error,message,fix} shape
    # the dashboard renders, never a bare 500 detail.
    return JSONResponse(status_code=500, content={
        "error": "TF-API-000",
        "message": "unexpected backend error (see server log).",
        "fix": "paste the server log when reporting this.",
    })


_config_cache = {"mtime": None, "value": None}
_config_lock = threading.Lock()


def _config():
    # Re-parsing+validating toml per call (per model in a loop) was
    # pure waste; cache by mtime (audit2).
    with _config_lock:
        try:
            mtime = CONFIG_PATH.stat().st_mtime
        except OSError:
            mtime = None
        if _config_cache["value"] is not None and _config_cache["mtime"] == mtime:
            return _config_cache["value"]
        try:
            value = load_config(str(CONFIG_PATH))
        except (ValueError, FileNotFoundError) as e:
            raise _plain_to_tferror(e)
        _config_cache["mtime"] = mtime
        _config_cache["value"] = value
        return value


def _default_ctx():
    try:
        return int(_config()["planner"]["context_length"])
    except Exception:
        return 2048


def _tf_error_response(e):
    """Map a TFError to (status_code, error dict)."""
    code = e.code or "TF-API-000"
    if code in ("TF-API-001", "TF-API-005"):
        status = 503
    elif code in ("TF-API-002", "TF-API-008", "TF-ORCH-015", "TF-ORCH-017"):
        status = 409
    elif code == "TF-PLAN-001":
        status = 404
    elif code in ("TF-PLAN-003", "TF-CONFIG-004"):
        status = 422
    elif code.startswith("TF-ADB"):
        status = 503
    else:
        status = 400
    return status, {"error": code, "message": e.message, "fix": e.fix}


MODEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._\- ()+]{0,127}$"


class StartRequest(BaseModel):
    model: str = Field(default="3B", pattern=MODEL_PATTERN)
    cpu_only: bool = False
    force_split: bool = False
    spec: bool = False
    tensor_split: str | None = Field(
        default=None, max_length=16, pattern=r"^\d+(\.\d+)?,\d+(\.\d+)?$")

    @model_validator(mode="after")
    def _split_range(self):
        if self.tensor_split:
            a, b = (float(x) for x in self.tensor_split.split(","))
            if not (0 < a < 1 and 0 < b < 1 and abs(a + b - 1.0) < 0.01):
                raise ValueError("tensor_split fractions must be in (0,1) and sum to 1")
        return self


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class ChatRequest(BaseModel):
    message: str | None = Field(default=None, min_length=1, max_length=8000)
    messages: list[ChatMessage] | None = Field(default=None, max_length=50)
    # P1-4: bound the knobs.
    max_tokens: int = Field(default=256, ge=1, le=2048)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)

    @model_validator(mode="after")
    def _need_message_or_history(self):
        if not self.message and not self.messages:
            raise ValueError("message or messages is required")
        total = len(self.message or "") + sum(len(m.content) for m in self.messages or [])
        if total > 16000:
            raise ValueError("total prompt too long (max 16000 chars)")
        return self


class FreeRamRequest(BaseModel):
    dry_run: bool = True


def _plain_to_tferror(e):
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
        raise _plain_to_tferror(e)
    return plan.model_dump(mode="json")


# Small TTL caches: dashboard polls hard; doctor (~5.5s) and fit
# (~2.2s) must not re-run on every poll (audit speed table).
_caches = {}
_cache_locks = {}
_cache_locks_guard = threading.Lock()
_cache_gen = 0


def _cached(key, ttl, fn):
    # Single-flight per key: at TTL expiry N tabs used to each run
    # doctor/fit/devices concurrently (audit2). Generation counter prevents
    # an in-flight refresh from repopulating caches after _clear_caches().
    now = time.time()
    hit = _caches.get(key)
    if hit and (now - hit[0]) < ttl:
        return hit[1]
    with _cache_locks_guard:
        lock = _cache_locks.setdefault(key, threading.Lock())
    with lock:
        gen_before = _cache_gen
        now = time.time()
        hit = _caches.get(key)
        if hit and (now - hit[0]) < ttl:
            return hit[1]
        value = fn()
        if gen_before == _cache_gen:
            _caches[key] = (time.time(), value)
        return value


def _clear_caches():
    global _cache_gen
    with _cache_locks_guard:
        _cache_gen += 1
        _caches.clear()
    _status_cache["value"] = None
    _status_cache["fetched_at"] = 0.0


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "tetherflow-backend",
            "version": VERSION, "mock": is_mock()}


STATUS_CACHE_TTL_S = 2.0
_status_cache = {"value": None, "fetched_at": 0.0}
_status_lock = threading.Lock()


@app.get("/api/status")
def api_status():
    now = time.time()
    job = jobs.get_job()
    job_starting = bool(job and job.get("status") == "starting")
    cached = _status_cache["value"]
    # Never serve cached starting/down while a start job is running or just transitioned.
    stale_starting = (cached is not None and cached.get("status") == "starting")
    stale_down_during_start = (job_starting and cached is not None and cached.get("status") == "down")
    if (cached is not None and not stale_starting and not stale_down_during_start
            and (now - _status_cache["fetched_at"]) < STATUS_CACHE_TTL_S):
        st = dict(cached)
        st["job"] = job
        return st
    # During active token generation, avoid spawning adb subprocesses over the
    # USB link carrying RPC activations; reuse cached phone status fields.
    if chat.is_generating() and cached and cached.get("status") == "up":
        st = dict(cached)
        st["job"] = job
        return st
    with _status_lock:
        now = time.time()
        cached = _status_cache["value"]
        stale_starting = (cached is not None and cached.get("status") == "starting")
        stale_down_during_start = (job_starting and cached is not None and cached.get("status") == "down")
        if (cached is not None and not stale_starting and not stale_down_during_start
                and (now - _status_cache["fetched_at"]) < STATUS_CACHE_TTL_S):
            st = dict(cached)
        else:
            try:
                st = call_quiet(do_status, None)
            except TFError as e:
                status, body = _tf_error_response(e)
                return JSONResponse(status_code=status, content=body)
            if st.get("status") != "starting" and not (job_starting and st.get("status") == "down"):
                _status_cache["value"] = dict(st)
                _status_cache["fetched_at"] = time.time()
    st["job"] = job
    return st


def _devices():
    if is_mock():
        return [d.model_dump(mode="json") for d in get_mock_devices()]
    devices = [probe_laptop().model_dump(mode="json")]
    try:
        devices.append(probe_phone().model_dump(mode="json"))
    except Exception as e:
        # P1-6: phone unplugged — return it as "disconnected", honestly.
        devices.append(DeviceStatus(
            device_id="phone", type="phone", model="unknown", os="unknown",
            total_ram_gb=0.0, free_ram_gb=0.0, usable_ram_gb=0.0,
            cpu="unknown", cpu_cores=0,
            connection="disconnected", transport="none",
            last_seen_unix=int(time.time()),
            warnings=["phone probe failed: " + str(e)],
        ).model_dump(mode="json"))
    return devices


@app.get("/api/devices")
def api_devices():
    try:
        return _cached("devices", 5.0, _devices)
    except Exception as e:
        return JSONResponse(status_code=503, content={
            "error": "TF-API-004", "message": "laptop probe failed: " + str(e),
            "fix": "check psutil and tetherflow.toml"})


@app.get("/api/fit")
def api_fit(model: str = "3B", ctx: int | None = None):
    if ctx is None:
        ctx = _default_ctx()
    if not (256 <= ctx <= 32768) or not re.match(MODEL_PATTERN, model):
        return JSONResponse(status_code=422, content={
            "error": "TF-CONFIG-004",
            "message": "model or ctx out of range.",
            "fix": "ctx must be 256-32768; model is a name like 3B or a .gguf file."})
    try:
        return _cached(("fit", model, ctx), 25.0, lambda: _fit_plan(model, ctx))
    except TFError as e:
        status, body = _tf_error_response(e)
        return JSONResponse(status_code=status, content=body)


@app.post("/api/start", status_code=202)
def api_start(req: StartRequest):
    job, err = jobs.start_job(req.model, req.cpu_only, req.tensor_split,
                              force_split=req.force_split, spec=req.spec,
                              on_start=_clear_caches, on_done=_clear_caches)
    if err:
        return JSONResponse(status_code=409, content=err)
    return {"status": "starting", "job_id": job["job_id"], "model": job["model"]}


@app.post("/api/stop")
def api_stop():
    try:
        return jobs.stop_or_reset(force=False, on_done=_clear_caches)
    except TFError as e:
        status, body = _tf_error_response(e)
        return JSONResponse(status_code=status, content=body)


@app.post("/api/reset")
def api_reset():
    """One-click demo recovery between judge groups: stop whatever is
    running (non-lock errors ignored), clear job + caches."""
    try:
        return jobs.stop_or_reset(force=True, on_done=_clear_caches)
    except TFError as e:
        status, body = _tf_error_response(e)
        return JSONResponse(status_code=status, content=body)


def _starting_guard():
    job = jobs.get_job()
    if job and job.get("status") == "starting":
        return JSONResponse(status_code=503, content={
            "error": "TF-API-001",
            "message": "Stack is still starting. Wait for READY, then chat.",
            "fix": "Wait for the status pill to turn green (up), then send your message.",
        })
    return None


@app.post("/api/chat")
def api_chat(req: ChatRequest):
    guard = _starting_guard()
    if guard:
        return guard
    messages = [m.model_dump() for m in req.messages] if req.messages else None
    try:
        return chat.chat_reply(req.message, req.max_tokens, req.temperature,
                               messages=messages)
    except TFError as e:
        status, body = _tf_error_response(e)
        return JSONResponse(status_code=status, content=body)


@app.post("/api/chat/stream")
def api_chat_stream(req: ChatRequest):
    """Streaming chat (SSE): `data: {"token": ...}` lines, then a final
    `data: {"done": true, "tokens": N, "elapsed_ms": M, "ttft_ms": T}`.
    Mid-stream TFError becomes a `data: {"error": {...}}` event."""
    guard = _starting_guard()
    if guard:
        return guard
    messages = [m.model_dump() for m in req.messages] if req.messages else None
    try:
        stream_it = chat.chat_stream(req.message, req.max_tokens,
                                     req.temperature, messages=messages)
    except TFError as e:
        status, body = _tf_error_response(e)
        return JSONResponse(status_code=status, content=body)

    def _sse():
        try:
            for event in stream_it:
                yield "data: " + json.dumps(event) + "\n\n"
        except TFError as e:
            _status, body = _tf_error_response(e)
            yield "data: " + json.dumps({"error": body}) + "\n\n"
        except Exception as e:  # never die silently mid-stream
            yield "data: " + json.dumps({"error": {
                "error": "TF-API-000", "message": "unexpected: " + str(e),
                "fix": "paste the server log when reporting this."}}) + "\n\n"
        finally:
            try:
                stream_it.close()
            except Exception:
                pass

    return StreamingResponse(_sse(), media_type="text/event-stream")


@app.post("/api/chat/stop")
def api_chat_stop():
    """Force-close the active llama-server HTTP connection to abort generation."""
    return {"stopped": chat.cancel_generation()}


@app.post("/api/free-ram")
def api_free_ram(req: FreeRamRequest):
    result = ram.free_ram(dry_run=req.dry_run)
    if not req.dry_run:
        _clear_caches()
    return result


@app.get("/api/doctor")
def api_doctor():
    try:
        return _cached("doctor", 25.0, lambda: call_quiet(do_doctor, None))
    except TFError as e:
        status, body = _tf_error_response(e)
        return JSONResponse(status_code=status, content=body)


@app.get("/api/metrics")
def api_metrics():
    return telemetry.get_metrics()


@app.get("/api/models")
def api_models():
    """Every GGUF in models/ + registered folders, size + fit (60s cache)."""
    def _list():
        from orchestrator import model_registry
        out = []
        for f in call_quiet(model_registry.all_model_files, _config()):
            entry = {"file": f.name, "folder": str(f.parent),
                     "size_gb": round(f.stat().st_size / 1024 ** 3, 2),
                     "size_bytes": f.stat().st_size}
            try:
                plan = _cached(("fit", f.name, _default_ctx()), 25.0,
                               lambda f=f: _fit_plan(f.name, _default_ctx()))
                entry["fit"] = plan["fit"]
                entry["reason"] = plan["reason"]
                entry["total_layers"] = plan["total_layers"]
            except TFError as e:
                entry["fit"] = "unknown"
                entry["reason"] = e.message
            out.append(entry)
        return out
    return _cached("models", 60.0, _list)


class FolderRequest(BaseModel):
    folder: str = Field(min_length=1, max_length=512)


@app.post("/api/models/folder")
def api_add_model_folder(req: FolderRequest):
    """Register a folder of .gguf files from anywhere on disk."""
    from orchestrator import model_registry
    try:
        folder, count = model_registry.add_dir(req.folder)
    except ValueError as e:
        return JSONResponse(status_code=400, content={
            "error": "TF-API-007", "message": str(e),
            "fix": "pick an existing folder that contains .gguf files."})
    _clear_caches()
    return {"folder": str(folder), "gguf_count": count,
            "dirs": [str(d) for d in model_registry.search_dirs(_config())]}


@app.get("/api/folders")
def api_browse_folders(path: str = ""):
    """Local folder browser for the Add-folder picker. Localhost-only
    backend (trusted-host + origin guards); lists subfolders and how
    many .gguf files each holds. Empty path = drive roots / home."""
    import os
    import string
    if path.startswith("\\\\") or path.startswith("//"):
        return JSONResponse(status_code=400, content={
            "error": "TF-API-007", "message": "network paths are not browsable.",
            "fix": "pick a local drive folder."})
    if not path:
        roots = []
        if os.name == "nt":
            for letter in string.ascii_uppercase:
                drive = letter + ":\\"
                if Path(drive).exists():
                    roots.append({"name": drive, "path": drive, "gguf_count": 0})
        else:
            roots.append({"name": str(Path.home()), "path": str(Path.home()), "gguf_count": 0})
            roots.append({"name": "/", "path": "/", "gguf_count": 0})
        return {"path": "", "parent": None, "entries": roots}
    here = Path(path).expanduser()
    if not here.is_dir():
        return JSONResponse(status_code=400, content={
            "error": "TF-API-007", "message": "not a folder: " + path,
            "fix": "pick a folder from the list."})
    entries = []
    try:
        children = sorted((c for c in here.iterdir() if c.is_dir()),
                          key=lambda c: c.name.lower())
    except OSError:
        children = []
    for child in children[:200]:
        try:
            count = len(list(child.glob("*.gguf")))
        except OSError:
            count = 0
        entries.append({"name": child.name, "path": str(child), "gguf_count": count})
    parent = str(here.parent) if here.parent != here else ""
    try:
        here_count = len(list(here.glob("*.gguf")))
    except OSError:
        here_count = 0
    return {"path": str(here), "parent": parent, "gguf_count": here_count,
            "entries": entries}


@app.get("/api/preflight")
def api_preflight(model: str = "3B"):
    """One poll for the preflight card: status + devices + fit + doctor,
    each from its cache."""
    def _unwrap(value):
        if isinstance(value, JSONResponse):
            try:
                return json.loads(value.body.decode("utf-8"))
            except Exception:
                return {"error": "TF-API-000", "message": "unreadable sub-response",
                        "fix": "call the endpoint directly."}
        return value
    return {
        "status": _unwrap(api_status()),
        "devices": _unwrap(api_devices()),
        "fit": _unwrap(api_fit(model=model)),
        "doctor": _unwrap(api_doctor()),
    }


@app.get("/api/runs")
def api_runs(limit: int = 20):
    """Recent run history from logs/*/run.json (newest first)."""
    logs = REPO_ROOT / "logs"
    runs = []
    if logs.is_dir():
        dirs = sorted((d for d in logs.iterdir() if d.is_dir()),
                      key=lambda d: d.name, reverse=True)
        for d in dirs[:max(1, min(limit, 50))]:
            try:
                data = json.loads((d / "run.json").read_text(encoding="utf-8"))
            except Exception:
                continue
            runs.append({
                "run_id": d.name,
                "model": data.get("model"),
                "fit": data.get("fit"),
                "total_layers": data.get("total_layers"),
                "assignments": data.get("assignments", []),
                "first_tokens": data.get("first_tokens"),
                "phone_vm_rss_kb": data.get("phone_vm_rss_kb"),
                "phone_temp_c": data.get("phone_temp_c"),
            })
    return runs


# Module 6 dashboard: serve backend/static/ at /. Mounted LAST so the
# /api/* routes above take precedence. html=True serves index.html at /.
_STATIC_DIR = Path(__file__).resolve().parent / "static"
if _STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(_STATIC_DIR), html=True), name="static")
