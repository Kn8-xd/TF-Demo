# TetherFlow backend (Module 5)

Thin FastAPI wrapper around the orchestrator. The dashboard (Module 6) and
other clients talk to this instead of the terminal. No new logic lives here:
every endpoint calls the orchestrator (`orchestrator/cli.py`), the planner
(`planner/`), or `llama-server` through a small proxy, and returns JSON.

## Run

From the repo root, venv active:

```
python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
```

Binds `127.0.0.1` only (never `0.0.0.0`). The dashboard (single-file
`backend/static/index.html`, no build step, works offline) is at
`http://127.0.0.1:8000/`.

## Endpoints

| Method | Path | What it does |
|---|---|---|
| GET | `/` | Dashboard (single-file HTML). |
| GET | `/api/health` | Backend itself is up (`{"status": "ok", "version": ..., "mock": bool}`). |
| GET | `/api/status` | Stack state + current/last start job (`job` field). |
| GET | `/api/devices` | Laptop + phone `DeviceStatus` list (mock: 2 fake devices). |
| GET | `/api/fit?model=3B&ctx=2048` | `SplitPlan` for a model (query params). |
| POST | `/api/start` | Start the stack in the background. Returns `202` + `job_id` at once; poll `/api/status` for `ready`/`failed`. Body `{"model", "cpu_only", "force_split", "spec", "tensor_split"}`. Second start while one runs, or while already up, is `409 TF-API-002`. |
| POST | `/api/stop` | Stop the stack (`do_down`). Returns `{"status": "down", ...}`. |
| GET | `/api/doctor` | The 12 doctor checks, run in parallel (`passed`/`failed`/`warned`/`total`), 25s cache. |
| GET | `/api/models` | GGUF files in `models/` with size + fit verdict. |
| GET | `/api/preflight?model=3B` | Status + devices + fit + doctor in one call (cached). |
| GET | `/api/runs` | Recent run history from `logs/*/run.json`. |
| POST | `/api/reset` | Force-stop best-effort, clear job + caches. |
| GET | `/api/metrics` | Cached `Metrics` (1s cache, never hits llama-server more than once/sec). Note: `mode` is only meaningful when `status == "running"` — a stopped stack reports `laptop_only` with `status: "down"`, which means nothing. |
| POST | `/api/chat` | Chat proxy to llama-server `/v1/chat/completions`. Body `{"message" or "messages": [...], "max_tokens", "temperature"}`. Returns `{"reply", "tokens", "elapsed_ms"}`. Stack down is `503 TF-API-001`. |
| POST | `/api/chat/stream` | Streaming chat (P2-1, SSE). Same body as `/api/chat`. Tokens arrive as `data: {"token": ...}` lines, then a final `data: {"done": true, "tokens": N, "elapsed_ms": M, "ttft_ms": T}` line (with `draft_n`/`draft_n_accepted` when spec is active). A mid-stream error arrives as `data: {"error": {...}}`. |
| POST | `/api/chat/stop` | Aborts the active `llama-server` stream socket so Stop frees generation immediately. |
| POST | `/api/free-ram` | List (dry-run) or close allowlisted apps. Body `{"dry_run": true}` (default). Same allowlist as `free_ram.ps1`. |

## Errors

Backend errors are `{"error": "TF-API-xxx", "message": "...", "fix": "..."}`.
Orchestrator / planner / ADB errors pass through unchanged (`TF-ORCH-xxx`,
`TF-PLAN-xxx`, `TF-ADB-xxx`). HTTP codes: `404` model not found
(`TF-PLAN-001`), `422` model does not fit (`TF-PLAN-003`), `409` start
conflict (`TF-API-002`), `503` stack down / phone down / server unreachable.

## Mock mode

`TETHERFLOW_MOCK=1` makes the backend testable with no hardware: devices
return the Module 1 mocks, metrics return 4.5 tok/s, chat returns a canned
reply marked `[mock]`, start/stop run the mock orchestrator (which still
starts a real laptop-only llama-server, so a mock start takes ~30-60s).
No `if mock:` in response shaping; the flag only switches the data source.

`TETHERFLOW_MOCK=2` (P1-7) is the fast mock, for the API test suite:
`do_up` returns a canned `{"status": "ready", ...}` right after the fit
gate and starts no server, so `tests/test_module5.py` runs in seconds
instead of a minute. Devices/metrics/chat still read as mock. The test
suite defaults to `2`; set `1` (PowerShell:
`$env:TETHERFLOW_MOCK="1"`) to run the real laptop-only start check.
`2` is test-only — never use it for a real demo, because no server runs
and no state file is written.

## Files

- `app.py` — routes, thin. Each endpoint is a few lines.
- `telemetry.py` — metrics fetch/parse (llama-server `/metrics`, `/health`, `/props`) + 1s cache.
- `jobs.py` — background start/stop/reset serialization (plain thread + lifecycle lock).
- `chat.py` — chat proxy to `/v1/chat/completions` (`httpx` keep-alive pool + abort support).
- `ram.py` — free-RAM helper (psutil allowlist, dry-run default).

## Test

```
python tests/test_module5.py
```

Plain script (not pytest), 14 checks, mock mode, TestClient. Needs `httpx`
(`pip install httpx`). Live smoke: start uvicorn, open
`http://127.0.0.1:8000/api/health`, then `POST /api/start` / poll
`/api/status` / `POST /api/stop`.
