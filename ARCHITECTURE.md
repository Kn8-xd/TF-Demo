# TetherFlow — Modularity Architecture & Build Rules v1.0

> **Status (2026-12-14): built.** Dashboard is a single offline HTML file (backend/static/index.html), not React. Config has no mock mode key; mock is the TETHERFLOW_MOCK env var. Version 0.2.0. Sections below are the original design rules; where they conflict with the code, the code + README win.


**Project:** TetherFlow (was PocketPool) — solo HackWithAditya build
**Hardware (measured 2026-11-30, Module 0 done):** HP Victus 16GB / i5-13420H / RTX 4050 6GB, ~60GB free storage. Laptop Available 8.9GB with Zen browser (was 3.1GB with Opera open). M51 SM-M515F Android 12, serial MOCKPHONE01, MemAvailable 4.47GB, 97GB free on /data. Pooled usable ~13.37GB. Target demo: 14B Q4 (~8.5GB), not 7B (runs on Victus alone). 24B Q4 is stretch/backup only. Friend's 8GB laptop = 7B portability test.
**Constraints:** No root, no custom ROM, reversible by deleting one binary + turning off USB Debugging. Fully offline after one-time setup (model + llama.cpp + deps download). User cannot debug code alone — every step must prove it works, not just claim it.
**Status:** Built. Modules 0-6 shipped; the rules below governed the build and still govern changes. Planning/audit history lives in `docs/history/`.

---

## 1. Governing Principles — 10 Rules, Non-Negotiable

1. **One module = one job, one folder, one owner.** If you can't describe it in one sentence, split it.
2. **One feature at a time, one working drip at a time.** Never start Module N+1 until Module N passes its exit check in real + mock mode. No big-bang integration at Day 9.
3. **Talk through contracts, never through internals.** Modules exchange only the 3 JSON contracts in §3. No module imports another module's private functions, reads its files directly, or reaches into its state.
4. **Config is the single source of truth.** No magic numbers in code. If it's a port, path, headroom, timeout or model name, it lives in `tetherflow.toml` (§4) and is read through the config loader only.
5. **Every module works without hardware.** Mock mode is not a demo trick — it's the default dev path. If a module can't run with `TETHERFLOW_MOCK=1`, it's not done.
6. **Every module is replaceable in <30 min.** See §6. If a swap touches more than 2 files, the boundary was wrong — fix the boundary, not the swap.
7. **Fail fast, fail clearly, fail locally.** Validate inputs at the boundary. A bad model, missing ADB, or low RAM must produce one clear error with a fix, not a crash 10 steps later.
8. **Use off-the-shelf before building.** llama.cpp, FastAPI, psutil, matplotlib, ADB — don't reinvent. Our original work is orchestration, planner, resilience and measurement, not an inference engine.
9. **No hardcoded paths, names, or machine specifics.** No `C:\Users\<user>\...`, no `MOCKPHONE01`, no `SM-M515F` in code. Everything is discovered at runtime or read from config. This is what makes the friend's 8GB laptop port work.
10. **Each module leaves the system in a clean state.** `down` must kill what `up` started. No orphan processes, no locked ports, no half-pushed binaries. A second run must work without a reboot.

**Inconsistency guard:** If two docs disagree, this file wins. If this file and the Claude PDF disagree, this file wins for the solo Victus build (the PDF assumes a 6-person team and a 7B-fails-on-laptop story — both false for us).

---

## 2. Folder Layout — Monorepo, One Folder Per Module

```
tetherflow/
├── README.md                    # quick start, demo, architecture image — user-facing only
├── LICENSE
├── tetherflow.toml              # §4 — single source of truth, the ONLY place for defaults
├── pyproject.toml               # Python deps + `tetherflow` command, pinned versions
├── .gitignore                   # models/, android/bin/, dashboard/node_modules/, *.log, __pycache__
├── contracts/                   # §3 — JSON schemas, versioned, owned by NO module, read by ALL
│   ├── device_status.schema.json
│   ├── split_plan.schema.json
│   └── metrics.schema.json
├── config_loader.py             # ONLY file allowed to read tetherflow.toml directly
├── orchestrator/                # Module 4 — CLI, ADB, tunnel, lifecycle, watchdog
│   ├── cli.py                   # up / down / status / fit / bench — thin, calls other modules
│   ├── adb.py                   # device detection, push, shell — wraps adb.exe only
│   ├── transport.py             # Transport interface + AdbForward + Tethering (see §6)
│   ├── process_manager.py       # start/stop llama-server + rpc-server
│   ├── watchdog.py              # heartbeat, reconnect, fallback
│   └── mock/                    # fake devices, fake transport
├── planner/                     # Module 2 — GGUF, RAM probe, calibration, split, fit advisor
│   ├── gguf_reader.py
│   ├── device_probe.py          # laptop via psutil, phone via adb shell — same output shape
│   ├── calibrate.py
│   ├── split.py
│   └── fit_advisor.py
├── backend/                     # Module 5 — FastAPI, WebSocket, telemetry, logs
│   ├── main.py
│   ├── routes/
│   ├── telemetry.py
│   └── ws.py
├── dashboard/                   # Module 6 — React + TS + Tailwind, ONLY a client of backend API
│   ├── src/components/          # RamBars, LayerMap, MetricsPanel, ChatBox, AlertBanner
│   └── src/hooks/
├── android/                     # Module 3 — phone runtime, NOT an app
│   ├── build_rpc_server.sh      # NDK cross-compile
│   ├── termux_build.md          # fallback build steps
│   └── bin/                     # built binaries, git-ignored
├── bench/                       # Module 7 — benchmarks, charts, soak, failure drills
│   ├── run_bench.py
│   ├── prompts.json             # fixed prompt set, never changes mid-benchmark
│   └── results/                 # CSV + charts, git-ignored
├── scripts/                     # one-click helpers — see §12, high-impact adds
│   ├── start.bat / start.ps1    # Windows one-click up
│   ├── check_ram.ps1            # RAM check + top eaters, both machines
│   └── demo.ps1                 # 3-prompt demo script
├── tests/                       # §7 — one file per module, mock fixtures only, no hardware
│   ├── fixtures/                # sample DeviceStatus / SplitPlan / Metrics JSONs
│   └── test_*.py
├── docs/                        # this file, Claude PDF, diagrams, screenshots
└── models/                      # GGUF files, git-ignored, never committed
```

**Folder rules:**
- A module folder must contain a `README.md` with: what it does, its public interface, how to test it in mock, how to swap it.
- A module folder must NOT contain another module's code, a hardcoded model path, or a copy of `tetherflow.toml`.
- `contracts/` and `config_loader.py` are shared — they are the only cross-module files. Everything else is private.
- `models/`, `android/bin/`, `bench/results/`, `*.log` are git-ignored. Never commit a 4–19GB model.

---

## 3. Interface Boundaries — What Each Module Owns / Must NOT Touch

| Module | Owns | Must NOT Touch | Exposes (public interface) | Depends On |
|---|---|---|---|---|
| 0 Ground zero | Repo, venv, ADB install, RAM baseline | No model, no NDK, no code | Folder + venv + `adb devices` + RAM numbers | Nothing |
| 1 Contracts + mock | 3 JSON schemas, mock devices, mock transport | Real ADB, real llama.cpp, real phone | Valid DeviceStatus / SplitPlan / Metrics in mock | Contracts only |
| 2 Planner | GGUF parsing, RAM probe, calibration, split algorithm, fit advisor | Starting/stopping servers, dashboard, ADB push | `plan(model) -> SplitPlan`, `fit(model) -> FitResult` | Contracts, config_loader, device_probe interface |
| 3 Phone rpc-server | NDK build, binary push, keep-alive, temp/battery readout | Planner logic, dashboard, laptop server config | A running `rpc-server` on phone port, health heartbeat | Transport interface, ADB only |
| 4 Orchestrator | CLI, device detection, tunnel, process lifecycle, watchdog, reconnect | GGUF parsing internals, dashboard rendering, benchmark math | `tetherflow up/down/status/fit/bench`, process state | Planner (via SplitPlan), Transport, config_loader |
| 5 Backend | FastAPI, WebSocket, telemetry collection, logs | Direct ADB calls, direct GGUF parsing, dashboard UI | `GET /api/devices`, `POST /api/plan`, `POST /api/start|stop`, `GET /api/fit`, `GET /api/metrics`, `WS /ws/telemetry` | Contracts, Orchestrator status, Planner |
| 6 Dashboard | React UI, RAM bars, layer map, chat box, charts display | Backend logic, planner, ADB, model files | Browser UI at localhost:5173, calls backend API only | Backend API only — never calls llama-server or ADB directly |
| 7 Bench + resilience | Benchmark harness, charts, soak, failure drills, fallback logic | Dashboard UI, planner algorithm internals | `bench --model X` -> CSV + chart, drill pass/fail report | Contracts, Orchestrator, Backend metrics |
| 8 Portability + demo | No-hardcoded-paths audit, friend-laptop test, README, slides, backup video | No new features — bug fixes only after freeze | Portable zip + one-command setup on 2nd laptop | All modules, via public interfaces only |

**Boundary violations to catch in review:**
- Dashboard importing `psutil` or calling `adb` — violation, must go via backend.
- Planner starting `llama-server` — violation, that's orchestrator.
- Orchestrator parsing GGUF bytes directly — violation, call planner.
- Any module reading `tetherflow.toml` directly — violation, use `config_loader.py`.
- Any module hardcoding a port, path, serial, or model name — violation, use config or runtime discovery.

**Data flow (one direction only):**
User → Dashboard → Backend → Orchestrator → Planner + Transport → llama-server (laptop) + rpc-server (phone) → back via Metrics → Backend → Dashboard. No shortcuts, no reverse calls.

---

## 4. The 3 JSON Contracts — Exact Fields, Versioning

All contracts are JSON, UTF-8, keys in snake_case. Every producer must include `schema_version`. Every consumer must ignore unknown fields, and must reject (with a clear error) if `schema_version` is missing or its major version differs.

**Versioning rule:** v1.0 now. Additive only in v1.x — new fields must be optional. Renaming, removing, or changing a field type requires v2.0 and a migration note. Never silently change a field's meaning.

### 4.1 DeviceStatus v1.0

| Field | Type | Required | Meaning / Notes |
|---|---|---|---|
| schema_version | string | yes | `"1.0"` |
| device_id | string | yes | `"laptop"` or phone serial, e.g. `"MOCKPHONE01"` — never hardcode, discover via ADB |
| type | string | yes | `"laptop"` or `"phone"` |
| model | string | yes | `"HP Victus"` / `"SM-M515F"` — from OS, not from config |
| os | string | yes | `"Windows 11"` / `"Android 12"` |
| total_ram_gb | float | yes | Total physical RAM, e.g. 15.6 |
| free_ram_gb | float | yes | Real free: laptop `Available`, phone `MemAvailable` — NOT total, NOT Free |
| usable_ram_gb | float | yes | `free_ram_gb - headroom` from config. This is the planner budget. |
| cpu | string | yes | `"i5-13420H"` / `"Snapdragon 730G"` |
| cpu_cores | int | yes | Logical cores |
| temperature_c | float or null | no | Phone temp if available, else null — never fake it |
| battery_pct | int or null | no | Phone only, null on laptop |
| charging | bool or null | no | Phone only |
| connection | string | yes | `"connected"` / `"disconnected"` / `"unauthorized"` / `"unknown"` |
| transport | string | yes | `"adb"` / `"tethering"` / `"mock"` / `"none"` |
| last_seen_unix | int | yes | Unix timestamp of last successful probe |
| warnings | string[] | yes | e.g. `["Opera using 6GB — close it for max RAM"]` — human-readable, empty list if none |

**Loopholes:** Windows `Available` ≠ `Free` — use Available. Android `MemAvailable` ≠ `MemFree` — use MemAvailable. Temperature on Windows may be null — that's allowed, don't invent a value. `usable_ram_gb` must never exceed `free_ram_gb`.

### 4.2 SplitPlan v1.0

| Field | Type | Required | Meaning |
|---|---|---|---|
| schema_version | string | yes | `"1.0"` |
| model_name | string | yes | Filename only, e.g. `"Qwen2.5-24B-Instruct-Q4_K_M.gguf"` |
| model_path | string | yes | Relative path from repo root, e.g. `"models/..."` — never absolute |
| model_size_gb | float | yes | File size on disk |
| total_layers | int | yes | From GGUF metadata |
| hidden_size | int | yes | From GGUF, for activation-size estimate |
| fit | string | yes | `"fits_laptop"` / `"fits_split"` / `"does_not_fit"` |
| assignments | array | yes | One entry per device, in order: laptop first, phone second. Each: `{device, device_id, layer_start, layer_end, layer_count, est_ram_gb}` — layers are contiguous, no gaps, no overlap, sum = total_layers |
| context_gb | float | yes | Estimated KV-cache + overhead for configured context length |
| total_est_gb | float | yes | Sum of assignments + context |
| reason | string | yes | Human explanation, e.g. `"Phone capped at 40% because usable memory is 3.4GB and calibrated speed is 0.4x laptop"` — dashboard shows this verbatim |
| warnings | string[] | yes | e.g. `["Phone will throttle if temp > 45C"]` |
| calibration | object or null | no | `{laptop_tps, phone_tps, ratio, duration_sec}` — null in v1 memory-only planner, present after calibration |
| created_at_unix | int | yes | Timestamp |

**Invariants (planner must validate before returning):** layers contiguous and complete; each device `est_ram_gb + (context share) <= usable_ram_gb`; if not, return `does_not_fit` with a suggestion (smaller quant / smaller model / shorter context) — never return an unsafe plan. `fit` must match the numbers — don't claim `fits_split` if math says otherwise.

### 4.3 Metrics v1.0

| Field | Type | Required | Meaning |
|---|---|---|---|
| schema_version | string | yes | `"1.0"` |
| run_id | string | yes | Unique per run, e.g. timestamp + model short name |
| timestamp_unix | int | yes | Sample time |
| model_name | string | yes | As in SplitPlan |
| mode | string | yes | `"laptop_only"` / `"split"` / `"mock"` |
| tokens_per_sec | float | yes | Measured, median over last window — never predicted |
| time_to_first_token_ms | int | yes | Measured, -1 if not yet produced |
| total_tokens | int | yes | Tokens generated so far in this run |
| elapsed_ms | int | yes | Run elapsed |
| link_latency_ms | float or null | no | Round-trip over USB, null in laptop-only mode |
| link_type | string | yes | `"adb"` / `"tethering"` / `"none"` / `"mock"` |
| per_device | array | yes | One per device: `{device_id, ram_used_gb, ram_peak_gb, temp_c, layer_count}` |
| status | string | yes | `"running"` / `"done"` / `"failed"` |
| error | string or null | no | Error code + message if status is failed, else null |

**Honesty rule:** Never report a predicted tps as measured. Never copy laptop-only numbers into a split run. Benchmarks report median of 3 runs, with min/max, not best-of-3.

---

## 5. Config — `tetherflow.toml` as Single Source of Truth

One file, in repo root. No other file holds defaults. CLI flags override config, env vars override file only for secrets/paths (none in v1), file overrides built-in defaults. Config loader validates on startup and fails fast with a clear message naming the bad key and the fix.

**Sections and defaults (v1):**

- `[project]` — name = `"TetherFlow"`, version = `"0.1.0"`, mode = `"mock"` or `"live"` (default mock until Gate 1 passes)
- `[devices]` — laptop_headroom_gb = 1.5, phone_headroom_gb = 1.0, min_phone_free_gb = 3.0, min_laptop_free_gb = 2.0
- `[planner]` — algorithm = `"memory"` (v1) then `"memory+speed"` (after calibration), context_length = 4096, max_phone_share_pct = 50
- `[ports]` — llama_server = 8080, rpc_server = 50052, backend = 8000, dashboard = 5173
- `[paths]` — models_dir = `"models"`, android_bin_dir = `"android/bin"`, results_dir = `"bench/results"`, log_file = `"tetherflow.log"` — all relative to repo root
- `[transport]` — type = `"adb"` (alternative `"tethering"`), adb_path = `"platform-tools/adb.exe"`, forward_timeout_sec = 10, health_interval_sec = 2
- `[phone]` — rpc_binary_name = `"rpc-server"`, remote_path = `"/data/local/tmp/rpc-server"`, wake_lock = true, temp_warn_c = 45, temp_max_c = 50
- `[benchmark]` — prompts_file = `"bench/prompts.json"`, runs = 3, warmup_tokens = 10, soak_minutes = 30
- `[dashboard]` — refresh_ms = 1000, show_reason = true

**Rules:** No module reads the file directly. No module caches config at import time — read once at startup via loader, pass values explicitly. If a key is missing, loader uses the default above and logs a warning, never crashes silently. If a value is out of range (e.g. port <1024, headroom negative), loader fails with `TF-CONFIG-...` error.

**Portability rule:** All paths relative. If a path works only on the Victus, it's a bug. Test on the friend's laptop is the gate for §8.

---

## 6. Mock Mode — Every Module Works Without Hardware

**Trigger:** `TETHERFLOW_MOCK=1` env or `--mock` flag. Mock is default until Gate 1. Live mode must be explicitly requested.

**Mock providers (in `orchestrator/mock/` + `tests/fixtures/`):**
- `MockDeviceProvider` — returns two fixed DeviceStatus objects: laptop (15.6GB total, 8.9GB free, usable 7.4GB) and phone (8GB total, 4.47GB free, usable 3.47GB) — the real Module 0 numbers, not invented totals. Deterministic, seeded.
- `MockTransport` — pretends `adb forward` succeeds, latency 2ms, never drops unless a drill tells it to.
- `MockRpcServer` — pretends to compute layers, returns fake tokens at a fixed tps, so backend/dashboard can be tested end-to-end with no phone.
- `MockPlanner` is NOT a separate planner — the real planner runs against mock DeviceStatus. That's the point: planner logic is tested, only the data source is fake.

**Mock rules:**
- Mock data must be valid against the schemas in `contracts/` — contract tests run against mock output first.
- Mock must be indistinguishable by shape — backend/dashboard must not have `if mock:` branches in rendering logic. The only mock branch is at the data-source boundary.
- Mock must support failure drills: `mock_unplug`, `mock_kill_phone`, `mock_overheat` — so resilience can be tested without touching a cable.
- Switching mock → live is one config change (`mode = "live"`), no code change. If a swap needs code edits, the boundary is wrong.

---

## 7. Swaps in <30 Minutes — How to Replace a Component

**Swap principle:** Replace at the interface, not in the middle. Each swap touches at most 2 files: the new implementation + one line in config / one import in the factory. All callers keep working because the contract doesn't change.

| Swap | What Changes | What Does NOT Change | Steps (<30 min) |
|---|---|---|---|
| React dashboard → plain HTML | Delete/replace `dashboard/` only. New `dashboard/index.html` calls same `GET /api/*` + `WS /ws/telemetry`. | Backend, contracts, ports, API. No backend code touched. | 1. Build static HTML that fetches `/api/devices` + `/api/metrics`. 2. Point backend static mount to new folder. 3. Test in mock — RAM bars + chat work. |
| `adb forward` → USB tethering | Add `TetheringTransport` in `orchestrator/transport.py`, set `transport.type = "tethering"` in toml. | Planner, backend, dashboard, SplitPlan shape, ports (logical ports same, physical link changes). | 1. Implement `forward_port`, `check_health`, `close` for tethering. 2. Flip config. 3. Run Gate 1 test (first token) + latency compare. Keep the lower-latency one. |
| NDK build → Termux build | Add `TermuxRuntime` in `android/`, set `phone.runtime = "termux"` in toml. | Orchestrator CLI, planner, backend. Binary path changes, interface (`start/stop/health`) same. | 1. Document Termux steps in `android/termux_build.md`. 2. Push via Termux path instead of NDK path. 3. Run same health check. |
| Memory-only planner → memory+speed planner | Add `calibrate.py` result into `split.py`, set `planner.algorithm = "memory+speed"`. | SplitPlan schema (calibration field already optional), dashboard, orchestrator. | 1. Run calibration, fill `calibration` object. 2. Flip config. 3. Re-run fit on 24B — split must change only if speed justifies it, else stay memory-based. |
| llama.cpp version upgrade | Pin new commit in `pyproject.toml` / docs, re-run contract + Gate 1 tests. | No contract change unless llama.cpp flags change — if flags change, update only `process_manager.py` + docs, nowhere else. | 1. Check llama.cpp changelog for flag changes. 2. Update flag mapping in one file. 3. Re-run integration test. |
| FastAPI → plain stdlib server (if needed) | Replace `backend/` only, keep same routes + JSON shapes. | Dashboard, contracts, ports. Dashboard must not notice. | 1. Re-implement same 6 endpoints + WS. 2. Run contract tests. 3. Swap folder. |

**Swap test:** After any swap, run: contract tests → mock end-to-end → Gate 1 (first token, tiny model) → 10-prompt smoke. If any fails, revert the one config line — the old implementation stays in the repo until the new one passes.

---

## 8. Testing Seams Per Module

Each module must be testable alone, in mock, without the others. No module's test may require a phone, a model file, or the internet (except the one-time model download, which is not a test).

| Module | Seam / How to Test Alone | Exit Check |
|---|---|---|
| Planner | Feed it fake DeviceStatus + fake GGUF headers from `tests/fixtures/`. Check SplitPlan invariants (§4.2). | Splits respect memory, layers sum correctly, `does_not_fit` triggers correctly. |
| Orchestrator | MockTransport + MockDeviceProvider. Test `up/down/status` state machine, no real ADB. | `up` → `running`, `down` → `stopped`, second `up` works without reboot. |
| Phone runtime | Mock ADB shell that pretends push succeeds. Test keep-alive logic, temp parsing. Real phone test is separate, Day 2 Gate 1 only. | Binary path correct, health heartbeat parses, kill → restart works in mock. |
| Backend | FastAPI TestClient, mock telemetry. Test all 6 endpoints + WS, contract validation on every response. | Every response validates against schemas, WS reconnects after drop. |
| Dashboard | Run against mock backend (`TETHERFLOW_MOCK=1`). Visual check in Chromium desktop + mobile, screenshot each time. | RAM bars, layer map, chat, alert banner all render with mock data, no console errors. |
| Bench | Fixed prompts, mock Metrics. Test chart generation, median calculation, CSV format. | Median of 3, not best-of, charts reproducible from same CSV. |
| Resilience | Mock drills: `mock_unplug`, `mock_kill_phone`, `mock_overheat`. Test fallback + reconnect. | Unplug → alert within 5s → fallback to laptop-only → replug → rejoin without dashboard restart. |
| Portability | Fresh clone on 2nd machine, no edits, run `check_ram.ps1` + `fit` + `up` with 3B model. | Works with zero hardcoded-path fixes. If it needs a fix, the fix goes into the repo, not into a DM. |

**Test naming:** `tests/test_<module>_<behaviour>.py`, e.g. `test_planner_split_respects_memory.py`. Fixtures in `tests/fixtures/` are versioned with the contracts — if a contract bumps, fixtures bump in the same commit.

**No-test rule:** A feature with no mock test is not done, even if it works live once. Live-once is luck; mock-test is repeatable.

---

## 9. Logging & Error Format

**Log line (human + machine readable):**
`[2026-11-30T20:53:54+05:30] [INFO] [planner] Split computed: 18 laptop / 14 phone, reason=...`
Fields: timestamp (IST, ISO), level (DEBUG/INFO/WARN/ERROR), module name in brackets, message in plain English. One event per line. Log file `tetherflow.log` in repo root, plus console. Never log model prompts verbatim (privacy), never log full paths with username in shared logs — use relative paths.

**Error format — every user-facing error must have:**
- Code: `TF-<MODULE>-<NUMBER>`, e.g. `TF-ADB-001` (device not found), `TF-PLAN-002` (model does not fit), `TF-PHONE-003` (rpc-server killed), `TF-CONFIG-001` (bad toml key).
- What happened (one line, plain English)
- What to do (one line, exact command or tap)
- Never show a raw stack trace to the user — log it to file, show the fix in chat.

**Examples of good errors:**
- `TF-ADB-001: No device found. Check: cable is data-capable, USB Debugging is ON, tap Allow on phone. Run: .\platform-tools\adb.exe devices`
- `TF-PLAN-002: 24B Q4 needs 14.0GB, pooled usable is 13.37GB. Try: Q3 quant (~13GB) or shorter context (2048) or close Zen tabs to free RAM.`
- `TF-PHONE-003: rpc-server stopped (heartbeat timeout). Trying restart... If it repeats, check phone temp and keep it charging, uncased.`

**Levels:** INFO for normal steps (user should see progress), WARN for degraded but continuing (e.g. phone hot), ERROR for failed step (with code + fix). DEBUG only to file, never to console by default.

---

## 10. File Naming

- Python: `snake_case.py`, one public class/function per file where possible, `test_<module>_<behaviour>.py` for tests.
- Docs / markdown: `kebab-case.md`, e.g. `module-0-checklist.md`, `termux-build.md`.
- JSON schemas: `<name>.schema.json`, version in file content, not in filename — never `split_plan_v2.json`.
- Scripts (Windows): `kebab-case.ps1` / `.bat`, e.g. `check-ram.ps1`, `start-demo.ps1`.
- Dashboard components: `PascalCase.tsx`, e.g. `RamBars.tsx`, `LayerMap.tsx`.
- No spaces, no uppercase in Python filenames, no version numbers in filenames, no `final`, `final2`, `new` in names — use git for versions.
- Model files: keep original Hugging Face filename, never rename — the filename is part of the SplitPlan audit trail.

---

## 11. Loopholes, Hiccups & Inconsistencies — Anticipated Per Module

**Module 0–1 (Ground zero / Contracts):**
- PowerShell 5.1 loses history on close — keep all commands in chat + `scripts/check-ram.ps1`, never rely on history.
- Python 3.14 is very new — some libs may not have wheels yet. Pin versions, test `pip install` in venv first, keep `pyproject.toml` pinned. If a lib fails on 3.14, don't downgrade Python mid-project — pin an older lib version.
- Zen vs Opera RAM: browser choice changes Available RAM by 3–6GB. Always measure RAM with the same browser state as the demo will use. Record browser + Available together.
- Contract drift: dashboard expects a field planner didn't send. Prevent with contract tests on every commit — mock output must validate.

**Module 2 (Planner):**
- GGUF variants: Q4_K_M vs Q4_0 vs Q3 vs Q5 have different per-layer sizes. Never assume 7B = 4GB — read the header.
- Context memory: KV cache grows with context length. Planner must include it, else a plan that fits at 2048 OOMs at 4096.
- Calibration on a hot phone lies — phone throttles after 2 min, early calibration overestimates speed. Calibrate after warmup, cap phone share conservatively (max 50% in config).
- Free RAM changes during a run — user opens Chrome mid-run, planner's numbers go stale. Re-probe before `up`, warn if free drops >1GB during a run.

**Module 3 (Phone):**
- NDK version vs Android API: binary built for API 34 won't run on Android 12 if misconfigured. Pin NDK + API level in `android/build_rpc_server.sh`, document it.
- Android low-memory killer: if phone RAM gets tight, Android kills rpc-server with no warning. Mitigation: headroom 1.0GB, close phone apps, wake lock, watchdog restart.
- Cable: charge-only cables look identical to data cables. If `adb devices` is empty, try another cable/port first — don't debug code first.
- Thermal: M51 730G throttles under sustained load. Keep uncased, charging, temp telemetry on, reduce phone share if temp >45C.

**Module 4 (Orchestrator):**
- ADB daemon: first `adb devices` starts daemon, shows `unauthorized` before Allow — that's normal, not an error. Second run should show `device`.
- Port conflicts: 8080 / 8000 / 50052 may already be in use. Check ports at startup, fail with clear error naming the conflicting process, don't silently pick another port (dashboard would break).
- Orphan processes: if `up` crashes, llama-server may keep running. `down --force` must kill by port + process name, and `up` must check for orphans first.
- Windows path with spaces / execution policy: use relative paths, quote paths, document `Set-ExecutionPolicy -Scope Process` fix.

**Module 5 (Backend):**
- CORS: dashboard on 5173 calling backend on 8000 will fail without CORS. Allow only localhost origins, never `*` in a shared build.
- WebSocket disconnect: browser refresh kills WS. Backend must handle reconnect, dashboard must show last-known state + "reconnecting", not blank.
- llama-server vs backend port confusion: llama-server 8080 is OpenAI API, backend 8000 is control API — never mix them in docs or code.

**Module 6 (Dashboard):**
- Mock vs live shape drift: dashboard must render null temperature as "—", not crash. Every optional field must have a fallback.
- Mobile viewport: layer map must work at 390px width — test mobile screenshot every time, per user rule.
- Chat box must not block telemetry: chat is a separate call, telemetry is WS — if chat hangs, RAM bars must keep updating.

**Module 7 (Bench):**
- Variance: first run is slower (warmup, disk cache). Always warmup 10 tokens, median of 3 runs, report min/max, close background apps, same prompts, same context.
- Phone thermal during soak: 30-min soak will throttle — log temp over time, don't report only the first 5 min tps as the headline.
- Laptop-only vs split must use same model, same prompts, same context — otherwise the chart is meaningless.

**Module 8 (Portability):**
- Hardcoded path sneaks in via a log, a README example, or a test fixture. Audit with grep for `C:\`, `kn8xd`, `MOCKPHONE01` before the friend-laptop test — any hit is a bug.
- Friend's laptop may have different Python / Node versions. Document minimums, test with `py --version` + `node --version` first, don't assume.
- Demo day: Wi-Fi off test — run the full demo in airplane mode once before recording, to prove offline claim.

---

## 12. Simpler Alternatives — Use Off-the-Shelf First

Don't build what already works. Our build is the glue, not the engine.

| Need | Use This (off-the-shelf) | Don't Build |
|---|---|---|
| Inference | llama.cpp + GGUF | Custom inference engine, custom quant |
| RAM probe (laptop) | psutil | Custom WMI / /proc parsing on laptop |
| RAM probe (phone) | `adb shell cat /proc/meminfo` | Custom Android app for RAM |
| RPC / layer split | llama.cpp RPC backend | Custom tensor protocol over USB |
| Backend API | FastAPI + Uvicorn | Custom HTTP server |
| Telemetry stream | FastAPI WebSocket | Custom socket protocol |
| Charts | matplotlib (bench) + chart lib in dashboard | Custom chart renderer |
| ADB control | platform-tools adb.exe | Custom USB driver |
| Model download | Hugging Face hub download with resume | Custom downloader |
| Phone build | Android NDK (primary), Termux (fallback) | Custom toolchain |

**Rule:** If an alternative already works and is MIT/Apache licensed, use it and credit it. Only build when no working alternative exists, or the alternative needs >2 hours to adapt and a 20-min glue script does the job.

---

## 13. High-Impact Simple Adds — Ranked by Impact / Effort

Ranked highest impact per minute first. All are optional after Gate 2 / Day 7 freeze — none may block Modules 1–7. Add in this order if time allows.

| Rank | Feature | What It Does | Effort | Impact — Why It Matters Massively | Risk If Skipped |
|---|---|---|---|---|---|
| 1 | **Auto RAM check + warning at startup** | `up` probes both machines first, prints Available + pooled, warns in plain English if < target (e.g. "Opera using 6GB — close it") and refuses unsafe plans | 30 min | Prevents the #1 demo failure (OOM mid-demo). Turns the embarrassing 3.1GB moment into a guided fix. Evaluators see honesty. | Demo OOMs live, no clear reason. |
| 2 | **Dry-run mode** | `tetherflow fit --dry-run` + `up --dry-run` — prints SplitPlan + checks without starting servers or pushing binaries | 20 min | Lets you test planner + fit on any model in seconds, no phone needed. Makes debugging 10x faster. | Every test needs a full phone + server start. |
| 3 | **One-click Windows start** | `scripts/start.bat` / `start.ps1` — double-click, activates venv, checks ADB, runs `up`. No PowerShell typing for the friend / judge. | 30 min | Portability proof. Friend's laptop test goes from "follow 10 steps" to "double-click". Huge for demo. | Judge / friend gets stuck on setup steps. |
| 4 | **Health endpoint + `status` command** | `GET /api/health` + `tetherflow status` — one line per device: connected, RAM, temp, model, tps, uptime. | 20 min | Instant diagnosis — "is it the phone or the laptop?" in 2 seconds. Saves hours of guessing. | Debugging is guesswork, logs only. |
| 5 | **Auto fallback to laptop-only** | If phone unplugs / rpc dies, automatically fall back to laptop-only (or smaller model) and show a banner, instead of crashing. Rejoin when replugged. | 1–2 hrs | The resilience story in the demo — unplug = clean fallback, not a crash. This is the 20-sec resilience clip. | Unplug = crash, demo fails. |
| 6 | **Auto-benchmark chart** | `bench` outputs CSV + PNG chart (laptop-only vs split: tps, TTFT, peak RAM) in one command, no manual plotting. | 1 hr | Numbers are what separate credible projects. One command = proof chart for slides. | Hand-made charts, inconsistent numbers. |
| 7 | **Watchdog auto-reconnect** | Heartbeat every 2s, restart rpc-server on timeout, re-run plan, resume. No manual restart. | 1–2 hrs | Makes long runs + soak test actually pass. Without it, one hiccup kills a 30-min test. | Soak test fails on first hiccup. |
| 8 | **Model download with resume + checksum** | Download via Hugging Face with resume, verify size/SHA, don't re-download if file exists and matches. | 45 min | 14GB model download failing at 90% is a day-killer. Resume saves it. | Re-download 14GB from scratch on failure. |
| 9 | **Config validation on startup** | Loader checks ports, paths, headrooms, model exists — fails fast with `TF-CONFIG-...` + fix, before any server starts. | 30 min | Catches typos / missing model in 2 sec instead of 10 min into a run. | Cryptic failure mid-run. |
| 10 | **Phone temp + battery banner** | Dashboard shows temp + battery + charging, warns at 45C, auto-reduces phone share if >50C (next plan). | 45 min | Prevents thermal throttle being mistaken for a bug. Shows you measure thermals, not ignore them. | Phone throttles silently, tps drops, no explanation. |
| 11 | **Per-run log file** | Every `up` writes `tetherflow-<timestamp>.log` with config, SplitPlan, RAM, tps, errors. | 20 min | Audit trail for benchmarks + debugging. "Show me the log" ends arguments. | No proof of what actually ran. |
| 12 | **Kill-all / cleanup command** | `tetherflow down --force` — kills llama-server + rpc-server + frees ports, even after a crash. | 20 min | Lets you recover from a bad run without rebooting. Essential for rehearsals. | Orphan processes block the next run. |
| 13 | **Demo script (3 prompts)** | `scripts/demo.ps1` — runs 3 fixed prompts (short, medium, long) and prints tps + answers, for rehearsal + video. | 30 min | Rehearsals become repeatable, not improvised. Same demo every time. | Demo varies, timing unpredictable. |
| 14 | **Auto-detect model file** | If `models/` has one GGUF, `up` uses it without `--model`. If multiple, list and ask. | 15 min | Removes the most common typo (wrong model path) for judges / friend. | Typo in model path = failed demo. |
| 15 | **Graceful Ctrl+C** | Ctrl+C stops servers, kills phone process, frees ports, prints "cleaned up". | 20 min | Prevents orphan processes after every test run. | Every Ctrl+C leaves orphans. |
| 16 | **Version pin file** | `pyproject.toml` + docs pin llama.cpp commit, Python 3.14.2, Node 24.13, ADB 1.0.41. | 15 min | Reproducibility — friend's laptop uses same versions, no "works on mine" drift. | Version drift breaks portability. |
| 17 | **Dashboard offline fallback** | If WS drops, dashboard shows last-known RAM/tps + "reconnecting…" banner, not blank. | 30 min | Demo survives a brief disconnect. Looks professional, not broken. | Blank dashboard on any hiccup. |
| 18 | **README quickstart with screenshots** | One page: prerequisites, 3 commands, expected output, troubleshooting for the 3 most common errors (unauthorized, no device, OOM). | 1 hr | Judge / friend can run it without you. This is the submission's first impression. | Judge can't run it alone. |

**Rule for adds:** Adds 1–4, 9, 11, 12, 14, 15, 16 are so cheap they should be built into Modules 1–5 as you go, not left to the end. Adds 5–8, 10, 13, 17, 18 are post-Gate 2, pre-freeze. Nothing new after Day 7 freeze — only bug fixes.

---

## 14. How Future Work Must Use This Doc

- Before starting any module, read its row in §2 + §3 + its loopholes in §11. If the plan contradicts this doc, stop and fix the plan, not the doc.
- Before merging any module, check: contracts validate? mock passes? config only via loader? no hardcoded paths? log + error format correct? swap test (can I replace this in <30 min?)?
- Before the friend-laptop test, grep for `C:\`, `kn8xd`, `MOCKPHONE01`, `SM-M515F` in code (not docs) — any hit is a bug to fix.
- Before the demo, run in airplane mode once, run the 30-min soak once, run the unplug drill 5 times.
- If a simpler alternative appears mid-build, prefer it — update §12 and note why in the module README. Simpler + working beats clever + fragile.

**Saved:** `~/workspace/tetherflow/ARCHITECTURE.md` — this is the context for all future TetherFlow work. Module 0 done, Module 1 next: contracts + mock.
