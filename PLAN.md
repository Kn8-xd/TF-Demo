# TetherFlow â€” Master Plan v1.0
Planning only. No code built yet. Beast-mode synthesis, 2026-11-30.

This is the single plan for the whole build. If this file and any other doc disagree, this file wins for the solo Victus build.

Sources merged here:
- `planning/01-audit.md` â€” loophole / failure audit, module by module
- `planning/02-alternatives.md` â€” build vs reuse, module by module
- `planning/03-architecture.md` / `ARCHITECTURE.md` â€” modularity law, contracts, config
- `MODULE0.md` â€” Module 0 checklist (done)

## Updated baseline â€” Module 0 DONE, numbers improved

- Laptop: HP Victus 16GB (15.6GB total), i5-13420H, RTX 4050 6GB, ~60GB free storage, Python 3.14.2, Node v24.13, git 2.53, ADB 1.0.41
- Phone: Samsung M51 SM-M515F, Android 12, Snapdragon 730G, 8GB RAM, serial RZ8N92ZKWHV, 97GB free on /data
- Measured free RAM, latest 2026-11-30 20:57: laptop **11.1GB available** (was 8.9GB, 5.1GB, 4.5GB, 3.1GB with Opera open â€” Opera ate ~6GB, Zen is ~1.1GB), phone **MemAvailable 4,789,848 kB (~4.57GB)**, pooled total free **~15.67GB**
- Usable after headroom (laptop 1.5GB, phone 1.0GB): laptop ~9.6GB + phone ~3.57GB = **~13.17GB usable**. That is the planner budget, not 15.67GB.
- Lesson already learned: RAM is not a fixed number. It was 3.1GB with Opera, 11.1GB with Zen + tabs closed. Always record browser + Available together, and for real model runs use the phone app for Muse chat and close the laptop browser.

## P0 decisions â€” resolved with new numbers

1. **14B Q4 vs 24B vs 32B:** 14B Q4 (~8.5GB) is the primary demo target (decided 2026-12-01). 24B Q4 (~14GB) is stretch/backup only — borderline-feasible at ctx 2048 + Q8_0 KV and only if the laptop is at ~11GB free; the fit advisor must test it on real numbers and honestly return fit / no-fit. Fallbacks, in order: 24B Q4, then 32B Q3 (~13GB). Never force 24B if fit says no. Never demo 7B on Victus as "doesn't fit" — it does. 7B is the friend's 8GB laptop demo only.
2. **Dashboard v1:** **Plain HTML + vanilla JS, served by FastAPI.** No React build in the critical path. React is polish after Gate 2, only if HTML already works. Chat comes from llama-server built-in WebUI, linked from the dashboard.
3. **Engine:** **Reuse prebuilt llama.cpp, pinned build number, same build both sides.** No NDK build in v1, no custom GGUF parser, no custom split algorithm in v1. Termux is fallback, NDK is last resort.

## Governing principles â€” non-negotiable, saved in memory

1. One module = one job, one folder, one sentence. If you can't describe it in one sentence, split it.
2. One feature at a time. Never start N+1 until N passes its exit check in real + mock.
3. Talk through contracts only. No module imports another's internals.
4. Config is single source of truth. No magic numbers in code. Everything in `tetherflow.toml`, read via `config_loader.py` only.
5. Every module works without hardware (`TETHERFLOW_MOCK=1`). If it can't run in mock, it's not done.
6. Every module replaceable in <30 min. If a swap touches >2 files, fix the boundary.
7. Fail fast, fail clearly, with a fix. No crash 10 steps later, no bare `except: pass`.
8. Use off-the-shelf first. llama.cpp, FastAPI, psutil, matplotlib, ADB, `gguf` package, `huggingface-cli`. Our work is orchestration / planner validation / resilience / honest measurement.
9. No hardcoded paths, serials, or machine specifics. Discovered at runtime or from config. This makes the friend's laptop port work.
10. Each module leaves a clean state. `down` kills what `up` started. Second run works without reboot.
11. Prove, don't claim. Every module ends with a runnable PASS/FAIL exit check.
12. Honest claims only. Never direct RAM sharing, never speed-up, never 7B-fails-on-Victus. Claim: runs models that don't fit alone. GPU is separate.

## Architecture at a glance

```
Chat / Open WebUI / VS Code
  |
llama-server (laptop, :8080) â€” layers 1..N â€” OpenAI API + built-in WebUI
  | --rpc over adb forward :50052 (USB)
rpc-server (phone, /data/local/tmp/) â€” layers N+1..end
  |
TetherFlow orchestrator (Python): adb, tunnel, planner, watchdog
FastAPI + polling (1s) -> one-page HTML dashboard
```

Ports: llama 8080, rpc 50052, backend 8000, dashboard via FastAPI (no separate 5173 in v1).
Contracts v1.0: DeviceStatus, SplitPlan, Metrics â€” all JSON, snake_case, `schema_version: "1.0"`, consumers ignore unknown fields, reject major-version mismatch. See ARCHITECTURE.md Â§4 for exact fields.
Config: `tetherflow.toml` â€” project, devices (headrooms), planner (ctx 4096 default, v1 use 2048 for 24B), ports, paths (all relative), transport (adb), phone (remote path, temp warn 45C / max 50C), benchmark (3 runs, median).

## Modules 0-8 â€” plan, loopholes, best solution, simpler alternative, exit check

### Module 0 â€” Ground zero [DONE]
Done: folder, venv + psutil/fastapi/uvicorn, ADB 1.0.41, M51 connected (RZ8N92ZKWHV, device not unauthorized), RAM measured, git init, SM-M515F Android 12, 97GB free on phone.
Remaining gaps to close in Module 1 start: add `.gitignore` (.venv/, models/, platform-tools/, node_modules/, *.gguf, *.log), `pip freeze > requirements.txt`, save baseline to `docs/baseline.md` + `tetherflow.toml` with latest numbers (11.1 / 4.57 / 15.67, date, Zen open), check Desktop is not OneDrive-synced, pause Windows Update during build days.
Exit: `adb devices` shows device, RAM numbers filed, `git status` shows only source.

### Module 1 â€” Contracts + mock
Build: Pydantic models as source of truth for DeviceStatus / SplitPlan / Metrics, generate JSON Schema from them, mock provider returns real Module 0 numbers (laptop 15.6/11.1, phone 8/4.57) deterministically, seeded. Mock must simulate 50-150ms latency, jitter, slow phone, ADB drops, temp rise â€” add `mock --chaos`. No `if mock:` in rendering, flag only at data source. Contract version field, reject mismatch.
Simpler alt: use Claude PDF's 3 JSONs as-is, don't invent new format. Add `contracts/examples/` fixtures.
Loopholes: drift, mock-too-perfect, units (field names must include unit: `ram_available_gb`, `latency_ms`, `temp_c`), null temp (dashboard shows "â€”", never crashes).
Exit: mock + real both validate against same schemas, chaos mock behaves like real (slower, with warnings).

### Module 2 â€” Planner
Build thin: wrapper around official `gguf` package (`GGUFReader`) â€” 30 lines returning block_count, embedding_length, file size, per-layer bytes. RAM probe via psutil + `/proc/meminfo` MemAvailable. Validation + explanation + integer `--tensor-split` override. KV cache in budget, fit says "fits at 2048, not 4096" when relevant. Headrooms laptop 1.5-2GB, phone 1.0GB enforced. Probe every run, never cache. Print human reason ("Phone capped at 35% because usable 3.57GB...").
Do NOT build in v1: custom GGUF parser, custom calibration, custom split algorithm. llama.cpp auto-distributes by usable memory â€” planner validates, does not invent. Calibration is v2 after Gate 2 (timed prompt only).
Loopholes: per-layer size not uniform, quant confusion (Q4_K_M vs Q4_0 vs Q3), corrupt/partial model (check GGUF magic + size + layers >0), GPU confusion (explicit `--n-gpu-layers 0` for RAM mode, check nvidia-smi = 0MB VRAM), 24B tight (see P0).
Exit: `tetherflow fit` on 3 test models returns correct verdicts (7B fits laptop, 24B fits split at 2048 / no-fit at 4096 if true, 70B does not fit), split GB sums to file size Â±5%.

### Module 3 â€” Phone rpc-server
Order: A. Prebuilt Android arm64 binary first (official llama.cpp release, same build as laptop). Download, unzip, `adb push` to `/data/local/tmp/rpc-server`, `chmod 755`, run. B. Termux fallback only if A fails (F-Droid Termux, not Play Store). C. NDK cross-compile last resort only, timeboxed to one attempt, pin NDK + API 24 + ABI arm64-v8a, short path `C:\tetherflow\llama.cpp`.
Memory cap: the rpc-server binary has NO `-m` flag (checked 2026-12-02 — `--help` lists only -h/-t/-d/-H/-p/-c). The phone share is capped by the planner (`max_phone_share_pct` 50) instead, not by a server flag. Cache `-c` exists but what it caches is unproven — do not enable it until checked. Keep phone charging, uncased, wake-locked, battery-opt exempt. Verify ABI, Android 12, temp via `adb shell` health check.
Loopholes: version mismatch laptop vs phone (pin one commit, orchestrator refuses mismatch), wrong push location (/sdcard noexec), build path >260 chars, heat throttling (log temp/min, reduce share >45C, stop >50C), LMK kill (headroom + watchdog).
Exit: `adb shell /data/local/tmp/rpc-server --help` prints help, binary runs on M51, survives 10-min screen-off soak.

### Module 4 â€” Orchestrator CLI
Build thin: 4 files + polling watchdog. `cli.py` (up/down/status/fit/bench), `adb.py`, `transport.py` (AdbForward + Tethering interface), `process_manager.py`, `watchdog.py` polling every 2s. Start order: check ADB â†’ push binary if missing â†’ start rpc-server â†’ adb forward â†’ start llama-server with --rpc â†’ poll /health until ready (60s timeout) â†’ start FastAPI/dashboard. Stop reverse. Watchdog debounce: 3 fails over 5s before fallback. Fallback = smaller model/ctx, never same 24B laptop-only (would OOM). Logs per component to `logs/<timestamp>/`.
Simpler alt: no async/threads, no supervisor lib, no Docker. List-form subprocess, never `shell=True`, pathlib everywhere.
Loopholes: ADB unauthorized after reboot, stale forward, orphan processes (track PIDs, kill tree, `down --force` verifies ports free), name drift (`grep -r pocketpool` = 0 in code), paths with spaces, config drift (single toml, all ports from config), `up` returns before ready.
High-leverage adds built in here: `tetherflow doctor` (PASS/FAIL Python/ADB/phone/ports/RAM/versions), `tetherflow status`, `/api/health`.
Exit: Gate 1 â€” first token across USB with tiny 3B model. Second `up` after crash succeeds. Unplug/replug recovers without manual `adb kill-server`.

### Module 5 â€” Backend
Build thin FastAPI: serves one-page dashboard, `GET /api/devices`, `POST /api/plan`, `POST /api/start|stop`, `GET /api/fit`, `GET /api/metrics`, `WS /ws/telemetry` (polling 1s in v1, WS only if needed). Telemetry reuses llama-server `/metrics` (Prometheus), `/health`, `/props` + `adb shell` temp/battery. No custom metrics collector, no DB (memory + `tetherflow-state.json`). Bind 127.0.0.1 only. CORS only localhost:5173 / 127.0.0.1:5173 (if React later). Error mapping: OOM â†’ RAM message, ADB lost â†’ phone disconnected.
Loopholes: port conflicts (check at startup, fail fast), API drift (pin commit, test with real third-party client here, not Module 8), telemetry polling skewing bench (poll 1s, cache, don't poll during bench except start/end), WS disconnect (auto-reconnect + backoff + heartbeat, dashboard shows last-known + reconnecting), state lost on restart (persist plan).
Exit: FastAPI TestClient passes, every response validates, third-party OpenAI client works unchanged against :8080, dashboard recovers within 5s after lid close.

### Module 6 â€” Dashboard
v1: one plain HTML + vanilla JS file, served by FastAPI, no build step. RAM bars (Available/Used/Headroom segments), layer map (dynamic from total_layers, never hardcoded 32), tok/s + latency + temp/battery, chat box that POSTs to FastAPI proxy (or link to llama-server WebUI at :8080 as "Chat here"). No CDN, no external fonts â€” works airplane mode. Throttle updates, memoize, dashboard CPU <5% idle. Visual verification in real Chromium desktop 1280x800 + mobile 390x844, screenshots each time.
React + TS + Tailwind is polish after Gate 2 only, and only if HTML already works. If React blocks, stay on HTML.
Loopholes: mock vs real mismatch (TS types from schemas, test both), streaming out of order (append-only buffer), null temp, mobile layout.
Exit: renders mock + real, no console errors, screenshots in docs/ desktop + mobile.

### Module 7 â€” Benchmarks + resilience
Build: `llama-bench` (in prebuilt zip) + tiny Python wrapper, fixed `prompts.json` (frozen), 3 runs each, median reported, same model/prompts/ctx/flags except split, close background apps, 2-min cooldown, log temp/RAM at start. Writes CSV + matplotlib PNG. Plain-English summary: "Laptop-only: OOM. Pooled: X tok/s, TTFT Y, peak RAM laptop A / phone B."
Resilience drills, 5x each, logged: unplug cable, kill rpc-server, kill llama-server. Must show banner, fall back cleanly, rejoin without dashboard restart. Soak: 30-min loop, log temp + tok/s every minute, fail if >50C sustained or crash.
Loopholes: not reproducible, unfair comparison (GPU vs CPU), TTFT vs load time (report separately), mock numbers in charts (every chart labelled real|mock with date + hardware), laptop-only 24B baseline is OOM â€” chart shows OOM, not fake number.
Exit: Gate 2 â€” full flow live, benchmarks reproducible <10% variance, 5/5 drills recover, 30-min soak no crash.

### Module 8 â€” Portability + demo
Build: portability audit early (Module 7, not Day 9). Grep for `C:\`, `kn8xd`, `RZ8N92ZKWHV`, `SM-M515F` in code â€” any hit is bug. `tetherflow doctor` on friend's laptop, setup.bat checks Python/ADB, model copy via USB + SHA256 (don't download 14GB on hostel Wi-Fi at demo), `.bat` launchers using `activate.bat` not `.ps1` (execution policy), platform-tools inside repo, binaries in `bin/` git-ignored, repo <50MB, no .gguf tracked.
Demo (3 min): Problem 20s â†’ Failure 30s (laptop-only OOM) â†’ Fix 60s (`tetherflow up`, split shown, both RAM bars partly filled, model answers) â†’ Proof 40s (benchmark chart + third-party client) â†’ Resilience 20s (unplug â†’ clean fallback) â†’ Honest close 10s (limitations slide). Fallback ladder: A 24B live, B 7B live + 24B recorded, C video + charts. Rehearse 3x, record backup video the moment Gate 2 passes (OBS / Game Bar), `DEMO.md` runbook with exact commands + what to say + what to do if each step fails. Run full demo once in airplane mode.
Exit: portable zip works on friend's laptop with zero hardcoded-path fixes, demo succeeds 3x in a row, backup video exists, slides match measured bench numbers.

## Build vs reuse â€” summary

- llama.cpp engine + llama-server + rpc-server: REUSE prebuilt, pinned
- Phone binary: REUSE prebuilt Android arm64; Termux fallback; NDK last
- GGUF parsing: REUSE `gguf` package
- RAM probing: REUSE psutil + /proc/meminfo
- Planner v1: BUILD thin validation; REUSE llama.cpp auto-split
- Calibration: DEFER to v2
- ADB link: REUSE adb forward; test tethering once, drop it
- Orchestrator: BUILD thin subprocess/psutil; REUSE /health + /metrics
- Backend: BUILD thin FastAPI; REUSE llama-server metrics
- Dashboard: BUILD one HTML file; REUSE llama-server WebUI for chat
- Chat / OpenAI API: REUSE llama-server; test Open WebUI once
- Benchmarks: REUSE llama-bench + matplotlib
- Model download: REUSE huggingface-cli + hf_transfer; USB copy for friend
- Packaging: BUILD .bat + toml; REJECT PyInstaller/Docker
- Contracts / mock: BUILD Pydantic source of truth

## Simple massive adds â€” ranked, build in order

Cheap, build into Modules 1-5 as you go: 1 Auto RAM check + warning at startup (refuse unsafe plans), 2 Dry-run mode (`fit --dry-run`, `up --dry-run`), 3 One-click Windows start (`start.bat`), 4 Health endpoint + `status`, 9 Config validation on startup, 11 Per-run log file, 12 Kill-all / `down --force`, 14 Auto-detect model file, 15 Graceful Ctrl+C, 16 Version pin file.
Post-Gate 2, pre-freeze: 5 Auto fallback to laptop-only + rejoin, 6 Auto-benchmark chart, 7 Watchdog auto-reconnect, 8 Model download resume + checksum, 10 Phone temp + battery banner (auto-reduce share >50C), 13 Demo script (3 fixed prompts), 17 Dashboard offline fallback, 18 README quickstart with screenshots + top-3 errors.
Nothing new after Day 7 freeze â€” bug fixes only.

## Risk priority

P0: 24B fit with KV + headroom (test fit advisor first, see P0 decision above). P0: llama.cpp version mismatch laptop vs phone (pin one commit, verify at startup). P0: NDK build failure blocks Gate 1 (timebox one attempt, then prebuilt/Termux).
P1: ADB flakiness on demo day (spare cable, revoke/re-allow drill). P1: GPU vs CPU confusion (explicit `--n-gpu-layers 0` for RAM mode). P1: Phone throttling after 10 min (soak + temp logging, cap phone â‰¤40-50%).
P2: WebSocket/dashboard desync. P2: Portability to friend laptop.

## Files for future work

- This file: `workspace/tetherflow/PLAN.md`
- `workspace/tetherflow/ARCHITECTURE.md` â€” modularity law
- `workspace/tetherflow/planning/01-audit.md` â€” full loophole tables
- `workspace/tetherflow/planning/02-alternatives.md` â€” full reuse analysis
- `workspace/tetherflow/planning/03-architecture.md` â€” copy of ARCHITECTURE.md
- `workspace/tetherflow/MODULE0.md` â€” Module 0 checklist (done)
- Claude PDF: `workspace/user/files/PocketPool_Project_Report_and_Documentation.pdf` â€” screening submission, but this PLAN wins where they disagree (6-person team, 7B-fails story)

Next step when user is ready: Module 1 â€” contracts + mock, with schema validation + chaos mock. No code until then.
