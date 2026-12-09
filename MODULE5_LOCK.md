# Module 5 — backend (LOCKED 2026-12-09)

Thin FastAPI wrapper around the orchestrator so the dashboard (Module 6) and
other clients can start, stop, check, watch, and chat with the stack without
the terminal. No new logic lives here: every endpoint calls the orchestrator,
the planner, or llama-server through a small proxy, and returns JSON.

## Files

- `backend/__init__.py` — package marker.
- `backend/app.py` — routes (thin, a few lines each). `GET /` placeholder,
  `GET /api/health`, `GET /api/status`, `GET /api/devices`, `GET /api/fit`,
  `POST /api/plan`, `POST /api/start`, `POST /api/stop`, `GET /api/doctor`,
  `GET /api/metrics`, `POST /api/chat`, `POST /api/free-ram`.
- `backend/telemetry.py` — metrics fetch/parse (`/metrics`, `/health`,
  `/props`) + 1s cache + `pause_telemetry()` / `resume_telemetry()`.
- `backend/jobs.py` — background start job (one at a time, plain thread + lock).
- `backend/chat.py` — chat proxy to llama-server `/v1/chat/completions`
  (stdlib urllib). Mock returns a canned reply marked `[mock]`.
- `backend/ram.py` — free-RAM helper (psutil allowlist, dry-run default).
- `backend/README.md` — endpoint table, run instructions, mock mode.
- `tests/test_module5.py` — full test, 14 checks, mock mode, TestClient.

## Verification (all on the user's laptop, 2026-12-09)

- `tests/test_module5.py`: **14/14 PASS** (health, status down, devices,
  fit 3B 36 layers, plan, doctor 10/10, start→ready + second start 409,
  metrics mock 4.5 tok/s, chat mock, free-ram dry-run, stop→down, chat when
  down 503 TF-API-001, bad body 422, contract validation).
- Live smoke (`live_smoke.py`, deleted after pass): **6/6 PASS** — real
  uvicorn on 127.0.0.1:8000, health/status/index + mock start/stop over
  real HTTP.
- Step 6 live chat: real reply "The capital of France is Paris.",
  44 tokens, 3324 ms — `/v1/chat/completions` works in b12887.
- `python tetherflow.py doctor`: 10/10 PASS.
- Commits: `4d57499` (skeleton + telemetry), `80ed25a` (read-only endpoints),
  `7f7c4f3` (start/stop jobs), `96d4834` (chat proxy), `3d6fb9e` (free-ram),
  `aef6b9d` (placeholder + README + full test).

## Decisions locked in

- **Option A refactor** (2026-12-07): `orchestrator/cli.py` `do_*` functions
  return dicts; `cmd_*` stay thin CLI wrappers, output byte-identical.
- **Polling, not WebSocket, in v1.** Dashboard polls `/api/status` every 1s.
- **Metrics cached 1s.** `GET /api/metrics` is an instant dict lookup; it
  never hits llama-server/ADB on request. Backend polls at most once/sec.
- **Background `up`.** `POST /api/start` returns 202 + `job_id` at once;
  the `up` thread is a plain `threading.Thread`, never asyncio.
- **One start job at a time.** Second start while one runs, or while already
  up, is 409 TF-API-002. Backend restart mid-`up` loses the in-memory job;
  recovery is via the state file + one Start press.
- **Binds 127.0.0.1 only.** Never 0.0.0.0. Same origin for the dashboard, so
  no CORS needed in v1.
- **Chat is non-streaming in v1** (`stream: False`).
- **Free-RAM defaults to dry-run.** Close mode only when `dry_run: false`
  is explicitly passed. Same allowlist as `free_ram.ps1`.
- **Mock mode at the data-source boundary.** No `if mock:` in response
  shaping. Mock `do_up` still starts a real laptop-only llama-server
  (takes ~30-60s); it only skips the phone/RPC parts.
- **Errors:** backend errors are `TF-API-xxx` with `message` + `fix`;
  orchestrator/planner/ADB errors pass through unchanged.
- **requirements.txt** records `fastapi==0.165.0`, `uvicorn==0.55.0`,
  `httpx==0.29.0` (added at lock; httpx was installed manually on 2026-12-09
  and was missing from the file). `httpx` is needed only by the TestClient
  tests, not by the backend itself (chat uses stdlib urllib).

## Known gaps (do not re-litigate; fix in the module that owns them)

- Telemetry: phone temperature/battery are `None`, TTFT is `-1`, link
  latency is `None`. Live phone values are not wired in yet (planner
  `probe_phone` also returns them as `None`). Dashboard shows `--`.
- Exact b12887 `/metrics` Prometheus names are unconfirmed live; telemetry
  tries likely name variants and falls back to 0 rather than crashing.
- `POST /api/start` defaults to model `"3B"` unless the client names one.
- Free-RAM close mode (`dry_run: false`) is manual-only; the automated
  test covers dry-run only and never closes the developer's browser.
- Starlette deprecation warning on TestClient import (httpx vs httpx2) is
  harmless; tests still pass.

## What Module 5 does NOT do

Dashboard HTML (Module 6), WebSocket (v1), streaming chat (v1), DB,
auto-restart/reconnect, speculative decoding, phone GPU/Vulkan, new config
keys, changes to planner/contracts/phone binary.

## Next

Module 6 — dashboard (single plain HTML + vanilla JS page, served by
FastAPI on :8000, buttons + live analytics + built-in chat).
