# TetherFlow — Loophole / Failure Audit & Modular Build Plan
**Planning only — no code. Beast-mode audit, 2026-11-30.**
**Project:** TetherFlow (was PocketPool) — solo HackWithAditya build
**Hardware baseline (measured Module 0, DONE):** HP Victus 16GB (15.6GB total), i5-13420H, RTX 4050 6GB VRAM, ~60GB free storage, Python 3.14.2, Node v24.13.0, npm 11.6.2, git 2.53.0, ADB 1.0.41. Phone: Samsung M51 SM-M515F, Android 12, Snapdragon 730G, 8GB RAM, serial MOCKPHONE01, MemAvailable 4.47GB, 97GB free on /data. Laptop Available 8.9GB with Zen browser (was 3.1GB with Opera open — Opera ate ~6GB). Pooled usable **~13.37GB**. Repo: `C:\Users\<user>\Desktop\tetherflow`, venv active, `git init` done.
**Target demo:** 24B Q4 (~14GB) on Victus+M51, 7B Q4 on friend's 8GB laptop for portability. **Architecture:** llama.cpp RPC, layer split over ADB forward USB, Python orchestrator + planner, FastAPI + WebSocket, React dashboard, benchmark suite. No root, no app install on phone, fully offline after setup.

## Global Rules — Save in Context, Never Forget
1. **Modular, one feature at a time.** One folder = one owner, one responsibility. No file does two jobs. Every module must run alone with a mock / stub for its neighbours, and must be replaceable without touching other modules. If replacing a module requires editing 3+ other files, the interface is wrong — fix the interface, not the callers.
2. **Single source of truth.** One config file (`tetherflow.toml`), one contract schema set, one pinned llama.cpp commit, one pinned requirements list. No hardcoded ports, paths, RAM numbers, or layer counts in code — all from config / probe.
3. **Prove, don't claim.** Every module ends with a runnable exit check that prints PASS/FAIL. No "should work". If it can't be demonstrated in 30 seconds, it isn't done.
4. **Simpler alternative first.** Before building anything custom, check if an existing, working thing can be used directly. Custom code is a liability solo — every custom line is a line you must debug alone.
5. **Honest claims only.** Never claim direct RAM sharing, never claim speed-up, never claim 7B fails on Victus (it doesn't). Claim is: *runs models that don't fit on the laptop alone*. GPU is a separate path — document it.
6. **Names:** TetherFlow everywhere. PocketPool is dead. Sweep repo, docs, PDF, dashboard, CLI help, slides, video for old name before submission.

## Global Silent-Failure Patterns (apply to all modules)
- **Version drift:** llama.cpp flags, FastAPI, React/Vite, NDK, Python 3.14 — all move fast. Pin exact versions, record them in README, test `pip install` / `npm install` from clean venv.
- **Units mismatch:** GB vs GiB vs MB vs kB, ms vs s, °C vs raw thermal value. Define units in contracts, enforce in code, test with known values.
- **Cached vs Available RAM:** Windows `Available` includes standby cache that can be reclaimed, but not instantly and not contiguously. Android `MemAvailable` is an estimate, LMK can kill at ~500MB free. Always keep headroom: laptop 2GB, phone 1GB.
- **Windows paths:** Usernames with spaces on friend's laptop (`C:\Users\John Doe\...`), Desktop OneDrive sync, path length >260 chars, PowerShell 5.1 vs 7. Always quote paths, use `pathlib`, list-form subprocess, never `shell=True` with string concat.
- **PowerShell:** Execution policy blocks venv activation on a fresh machine, history is lost on close (PS 5.1). Provide a `.bat` launcher + document `Set-ExecutionPolicy -Scope Process`.
- **Offline assumption:** Setup needs internet once (models, llama.cpp, NDK, pip/npm). Runtime is offline. Never let runtime code try to phone home, check updates, or fetch CDN assets.

---

## Module 0 — Ground Zero [DONE, but audit remaining gaps]
| # | What can break | Why | Early detection | Best solution / simpler alternative | Exit check |
|---|---|---|---|---|---|
| 0.1 | Python 3.14.2 too new — some wheels missing, pip builds from source and fails without C compiler | 3.14 released late 2026, many packages lag | `pip install` error on fresh venv | Pin known-good versions in `requirements.txt`; test clean install; fallback plan: Python 3.12 if 3.14 blocks a key package | Clean venv `pip install -r requirements.txt` succeeds, `python -c "import psutil, fastapi"` passes |
| 0.2 | No `.gitignore` — `.venv`, `models/`, `platform-tools/`, `node_modules/`, `__pycache__` get committed, repo bloats / leaks | `git init` done, no ignore file yet | `git status` shows thousands of files | Add `.gitignore` Day 1: `.venv/`, `models/`, `platform-tools/`, `node_modules/`, `*.gguf`, `*.log`, `__pycache__/` | `git status` shows only source files |
| 0.3 | No frozen requirements — friend laptop installs different versions, works on Victus, breaks there | Unpinned `pip install psutil fastapi` drifts | Compare `pip freeze` on two machines | `pip freeze > requirements.txt` now, commit it; same for `npm` | Fresh clone + install reproduces same versions |
| 0.4 | RAM numbers lost — PowerShell closed, history gone, baseline forgotten | PS 5.1 doesn't persist history | No file with numbers | Save baseline to `docs/baseline.md` + `tetherflow.toml`: laptop 8.9GB, phone 4.47GB, pooled 13.37GB, date, browser state | File exists and matches measured values |
| 0.5 | Desktop is OneDrive-synced — file locks, slow sync, path changes | Many Windows Desktops sync to OneDrive | Check OneDrive icon / path | Keep project on Desktop for now but verify not syncing; if it is, move to `C:\tetherflow\` and note it | `git status` fast, no OneDrive lock errors |
| 0.6 | Zen vs Opera confusion — RAM measured with Zen open underestimates free RAM for model run | Browser is 1.1GB itself | Measure twice: browser open vs browser closed / phone app | Record both numbers; for real runs, use phone app for Muse chat, close browser on laptop | Two measurements recorded, delta explained |
| 0.7 | ADB driver / Windows Update — Windows Update reboots mid-build, driver reinstalls | Unattended updates | Check Windows Update settings | Pause updates during build days, set Active Hours; document driver reinstall step | No reboot during 30-min soak |

**Simpler alternative:** Don't install NDK / build tools in Module 0. Defer to Module 3. Module 0 stays: folder, venv, git, ADB, RAM probe only.
**High-leverage simple add:** A one-line `tetherflow status` script that prints laptop/phone RAM, ADB state, and versions — saves 10 minutes every session.

## Module 1 — Contracts + Mock
| # | What can break | Why | Early detection | Best solution / simpler alternative | Exit check |
|---|---|---|---|---|---|
| 1.1 | Contract drift — field renamed in planner but not dashboard, silent `None` / crash | Three JSONs hand-written in three places | Schema validation test on every load | Single source: `contracts/*.schema.json` + Pydantic models generated from them; validate on load, fail fast | `pytest tests/test_contracts.py` passes; mock and real both validate |
| 1.2 | Mock too perfect — instant, constant RAM, zero latency, no failures; code that passes mock fails on real hardware | Mock doesn't simulate timing / jitter / failure | Mock with fixed values only | Mock must simulate: 50-150ms latency, jitter, slow phone (730G), occasional ADB drop, temperature rise; add `mock --chaos` mode | Planner/dashboard behave same (slower, with warnings) on mock-chaos as on real |
| 1.3 | Units mismatch — GB vs MB vs kB, ms vs s, temp raw vs °C | No unit in field name | Test with known values (e.g. 4.47GB) | Field names include unit (`ram_available_gb`, `latency_ms`, `temp_c`); enforce in schema | Known input produces known output, no factor-1000 error |
| 1.4 | No contract version — v1 vs v2 breaking change undetected | No version field | Old dashboard talks to new backend silently wrong | Add `contract_version: 1` to every payload; backend rejects mismatched version with clear error | Version mismatch produces explicit error, not silent wrong data |
| 1.5 | Mock / real code paths diverge — `if mock: ... else: ...` in 5 files, real path untested | Branching everywhere | Coverage check | One interface, flag only at data-source layer; all downstream code identical | Same test suite passes in mock and real modes |
| 1.6 | Null vs missing — phone temp missing when sensor unavailable, dashboard crashes on `None` | Optional fields not marked optional | Test with sensor missing | Mark optional fields nullable in schema; dashboard shows "—" not crash | Mock with missing temp renders fine |

**Simpler alternative:** Don't invent a new contract format. Use the three JSONs from Claude PDF as-is (DeviceStatus / SplitPlan / Metrics) — they are already good. Don't build a code generator yet.
**High-leverage simple add:** JSON examples in `contracts/examples/` — copy-paste fixtures for every test.

## Module 2 — Planner (GGUF, Probe, Split, Fit Advisor)
| # | What can break | Why | Early detection | Best solution / simpler alternative | Exit check |
|---|---|---|---|---|---|
| 2.1 | Custom GGUF parser misreads layer count / sizes — wrong split, OOM | GGUF format has variants, metadata keys differ per model family | Compare parser output vs `llama.cpp` tool output for 3B/7B/24B | **Use existing `gguf` Python library from llama.cpp** — don't write a parser from scratch; validate against known models | Parser output matches llama.cpp metadata for all test models |
| 2.2 | Per-layer size not uniform — embedding + output head are huge, first/last layers differ; naive `bytes/layers` is wrong | Architecture-specific | Test with Qwen vs Llama — different head sizes | Use actual per-tensor sizes from GGUF, not average; planner shows per-device GB, not just layer count | Split GB sums to file size ±5% |
| 2.3 | Context (KV cache) ignored — 24B at 4096 ctx needs 2-4GB extra KV, planner says fits, runtime OOMs | KV = layers × hidden × ctx × 2 bytes × 2 (K+V) | Calculate KV for ctx 2048/4096/8192 and include in fit | Planner includes KV in per-device budget; fit advisor says "fits at 2048 ctx, not at 4096 ctx" | Fit result changes correctly when ctx changes |
| 2.4 | 24B Q4 (~14GB) vs pooled 13.37GB — tight, may not fit with overhead | Measured pooled is 13.37GB, model + KV + headroom exceeds it | Run fit advisor on real numbers now | Fit advisor must offer: Q3 (~13GB), smaller ctx, or 14B fallback; don't force 24B if it doesn't fit | `tetherflow fit` on 24B Q4 returns honest fit / no-fit with reason, not a crash |
| 2.5 | Calibration lies — 10s calibration on cold phone looks fast, phone throttles after 2 min and drops 30-50% | Snapdragon 730G thermal throttling | Run calibration + 60s sustained test, log temp | Calibration = 10s + sustained check; cap phone share conservatively (e.g. max 40%); re-calibrate if temp >45°C | Sustained speed within 20% of calibrated speed |
| 2.6 | GPU confusion — llama-server offloads to RTX 4050 by default, invalidating RAM plan | `--n-gpu-layers` defaults to GPU | Check `nvidia-smi` during run; VRAM use unexpected | Planner explicitly sets `--n-gpu-layers 0` for CPU/RAM mode; GPU mode is a separate, documented experiment | RAM-mode run shows 0MB VRAM used, CPU/RAM only |
| 2.7 | Planner caches Victus numbers and reuses them on friend's 8GB laptop | Hardcoded RAM values | Test planner on friend laptop | Probe every run, never cache RAM; planner prints probed values each time | Same command on two laptops gives different splits |
| 2.8 | Quant confusion — Q4_K_M vs Q4_0 vs Q3_K_M sizes differ by GBs for same parameter count | Quant name not parsed | Fit advisor treats all Q4 as same size | Parse quant from GGUF metadata / filename, use actual file size | 24B Q4 vs Q3 give different fit results |
| 2.9 | Model file corrupt / partial download — planner crashes or gives wrong split | Hugging Face download interrupted, no checksum | Check file size vs expected, GGUF magic bytes | Validate magic `GGUF`, file size, layer count >0 before planning; suggest re-download if corrupt | Corrupt file produces clear "file invalid" error, not a split |
| 2.10 | Headroom too small — Android LMK kills rpc-server at ~500MB free, Windows needs 2GB | Headroom set to 200MB | Soak test kills phone process | Laptop headroom 2GB, phone headroom 1GB, enforced in validation | Planner refuses plan that leaves <1GB free on phone |

**Simpler alternative:** v1 planner = memory-only, no calibration. Add calibration in v2 after Gate 1 works. Don't block first token on perfect calibration.
**High-leverage simple add:** Planner prints a one-line human reason: "Phone capped at 35% because usable 4.47GB and calibrated speed 0.4× laptop" — evaluators love this, dashboard shows it.

## Module 3 — Phone rpc-server (NDK)
| # | What can break | Why | Early detection | Best solution / simpler alternative | Exit check |
|---|---|---|---|---|---|
| 3.1 | NDK version drift — NDK r26 vs r27, clang flags change, build fails | NDK moves fast, docs lag | Pin NDK version in README, test build from clean machine | Pin exact NDK (e.g. r27c), record download link + checksum; **try prebuilt rpc-server from llama.cpp releases first** — if a matching arm64 binary exists, use it, don't build | `rpc-server --help` runs on phone, or prebuilt binary verified |
| 3.2 | Wrong ABI — built for armeabi-v7a (32-bit) not arm64-v8a, runs slow / uses less RAM / fails | Default ABI in some templates is 32-bit | `adb shell getprop ro.product.cpu.abi` must be `arm64-v8a` | Build with `-DANDROID_ABI=arm64-v8a`; verify binary with `file` / `adb shell` | Binary reports arm64, runs on M51 |
| 3.3 | Wrong API level — targeting API 35 on Android 12 phone fails to run; targeting API 21 misses features | `minSdk` / `targetSdk` mismatch | Test binary on M51 immediately after build, don't wait | Target API 24 (Android 7), minSdk 24; document why | Binary launches on Android 12 M51 |
| 3.4 | llama.cpp version mismatch — laptop server and phone rpc-server built from different commits, RPC protocol differs, silent failure / cryptic error | Two builds from two times | Record commit hash in both binaries, compare at startup | **Pin single commit hash, build both from same source tree**; orchestrator checks versions match and refuses to start if not | `tetherflow status` shows same llama.cpp commit on both sides |
| 3.5 | Wrong push location — `/sdcard` is noexec, `/data/local/tmp` cleared on reboot, binary not executable | Android filesystem rules | `adb shell ls -l /data/local/tmp/rpc-server` + try running it | Push to `/data/local/tmp/rpc-server`, `chmod 755`, verify execute; re-push on every `up` if missing | `adb shell /data/local/tmp/rpc-server --help` prints help |
| 3.6 | Build takes 30-60 min, fails on missing CMake / Ninja / Python on Windows | NDK build is heavy | Time the build, log errors | Use prebuilt first; if building, use short path `C:\tetherflow\llama.cpp` (no spaces, <260 chars), install CMake + Ninja via NDK bundle | Build completes or prebuilt path succeeds within Module 3 timebox; if build fails twice, switch to Termux fallback and don't block |
| 3.7 | Termux fallback traps — Termux binary uses different libc, storage permission, battery optimization kills Termux | Termux is a separate environment | Test Termux build only if NDK fails | Termux is Plan B, not Plan A; document exact Termux steps (F-Droid, not Play Store), exempt from battery optimization | Termux binary runs and answers RPC if NDK path fails |
| 3.8 | Keep-alive fails — Android Doze / battery optimization kills rpc-server when screen off | Android power management | Screen-off soak test: does rpc-server survive 10 min screen-off? | Wake lock, charging, uncased, exempt from battery optimization, keep screen on during demo; monitor via heartbeat | rpc-server survives 10-min screen-off test |
| 3.9 | Heat / throttling — 730G throttles at 45-50°C, sustained load drops speed, phone in case worse | Old chip + sustained CPU | Log temp every minute during soak | Uncased, ventilated, charging (helps, but also heats — monitor), reduce phone share if temp >45°C, stop if >50°C | 30-min soak: temp logged, no crash, speed drop <30% |
| 3.10 | No root limits — can't set CPU governor, can't read some thermal zones, can't disable throttling | Android restrictions | Accept as constraint | Monitor via `/sys/class/thermal/` where readable + `dumpsys battery`; don't promise governor control | Temperature telemetry works without root |
| 3.11 | Windows path length — NDK build path `C:\Users\<user>\Desktop\tetherflow\llama.cpp\...` exceeds 260 chars | Windows MAX_PATH | Build error about path too long | Use short root `C:\tetherflow\` for llama.cpp source, or enable LongPaths in Windows | Build path <200 chars |

**Simpler alternative:** Don't build rpc-server at all in v1 — download the official llama.cpp Android release binary if available for that commit. Building is a demo risk, not a feature.
**High-leverage simple add:** `adb shell` health check script that prints ABI, Android version, temp, MemAvailable in one go — reuse in every module.

## Module 4 — Orchestrator CLI (`tetherflow up/down/status/fit/bench`)
| # | What can break | Why | Early detection | Best solution / simpler alternative | Exit check |
|---|---|---|---|---|---|
| 4.1 | ADB flakiness — device goes `unauthorized` after reboot, cable wiggle, USB port sleep, driver reinstall | USB is physical, Windows USB selective suspend | Heartbeat every 2s, not just at startup | Watchdog pings ADB + rpc-server; on 3 failed pings over 5s, try reconnect; log each event | Unplug/replug drill recovers without manual `adb kill-server` |
| 4.2 | Stale port forward — `adb forward tcp:50052` already in use from previous crashed run | Previous process didn't clean up | `adb forward --list` at startup | `adb forward --remove-all` on `up` and `down`; kill stale rpc-server / llama-server PIDs tracked in a pidfile | Second `up` after crash succeeds, no "port in use" |
| 4.3 | Orphan processes — llama-server doesn't exit on Ctrl+C, holds port/RAM | Windows Ctrl+C doesn't kill child processes | Check ports after `down` | Process manager tracks PIDs, kills process tree on exit; `tetherflow down` verifies ports free | After `down`, ports 8080/8000/50052 are free, RAM returns |
| 4.4 | Name drift — old docs say `pocketpool up`, new CLI is `tetherflow`, user types old name | Rename incomplete | Grep repo for `pocketpool` | Global rename sweep; keep alias `pocketpool` as deprecated alias only in docs, not code | `grep -r pocketpool` returns 0 in code (except changelog) |
| 4.5 | Paths with spaces — friend laptop username `John Doe` breaks unquoted `adb push` / subprocess | String-concatenated shell commands | Test on a path with a space | List-form `subprocess.run([...])`, never `shell=True` with string; use `pathlib` everywhere | CLI works from a folder with a space in its path |
| 4.6 | Watchdog false positives — brief USB glitch triggers fallback, model reload takes minutes, worse than waiting | No debounce | Log every watchdog trigger | Debounce: 3 failed pings over 5s before fallback; log reason | Brief cable wiggle (<2s) does NOT trigger fallback |
| 4.7 | Fallback is wrong — falling back to laptop-only for 24B will OOM, not just slow | Fallback assumes same model fits alone | Fit advisor check in fallback path | Fallback = smaller model or smaller ctx, never same 24B laptop-only; dashboard says "fell back to 7B" explicitly | Unplug drill on 24B falls back cleanly, doesn't OOM |
| 4.8 | No logs — rpc-server crashes silently, user doesn't know why | No log files | Check for log files after a crash | Log per component with timestamps to `logs/`; `tetherflow status` shows last log lines | After a forced kill, logs explain what happened |
| 4.9 | Config drift — ports hardcoded in 3 files, `tetherflow.toml` vs `pocketpool.toml` | Multiple config sources | Grep for hardcoded `8080` / `50052` | Single `tetherflow.toml`, all ports from config, CLI `--port` overrides | Changing port in one file changes it everywhere |
| 4.10 | `up` succeeds but model not loaded — CLI returns success before llama-server is ready, chat fails | No readiness check | `up` returns instantly, first chat fails | `up` waits for `/health` endpoint, polls until ready or timeout 60s, then prints "ready" | `up` only returns after first health check passes |

**Simpler alternative:** v1 orchestrator = 4 Python files (`cli.py`, `adb.py`, `tunnel.py`, `process_manager.py`) + a simple `watchdog.py` polling loop. No async, no threads until needed.
**High-leverage simple add:** `tetherflow doctor` — one command that checks Python, ADB, phone, ports, RAM, and prints PASS/FAIL per check. Saves hours on friend's laptop.

## Module 5 — Backend (FastAPI + WebSocket Telemetry)
| # | What can break | Why | Early detection | Best solution / simpler alternative | Exit check |
|---|---|---|---|---|---|
| 5.1 | Port conflicts — 8000 / 8080 / 5173 already in use by another app | Common dev ports | Check ports at startup, fail fast | Check ports on `up`, print clear "port 8000 in use by X, use --port 8001" | Startup fails fast with clear message, not cryptic traceback |
| 5.2 | llama-server API drift — `/v1/chat/completions` vs `/completion`, streaming format changes | llama.cpp API changes per release | Test with `curl` after every llama.cpp update | Pin llama.cpp commit; test OpenAI endpoint with a real client (e.g. VS Code extension / Open WebUI) in Module 5, not Module 8 | Third-party client works unchanged |
| 5.3 | Telemetry polling too frequent — polling every 100ms adds CPU, skews benchmark | Polling loop too tight | CPU use during benchmark | Poll 1s, cache last metrics; don't poll during benchmark runs except at start/end | Benchmark with telemetry on vs off differs <5% |
| 5.4 | WebSocket disconnects — browser sleep, tab hidden, network glitch, dashboard freezes with stale data | No auto-reconnect | Close laptop lid for 30s, reopen | Client auto-reconnect with backoff + heartbeat ping; server sends `connected` on reconnect | Dashboard recovers within 5s after lid close/reopen |
| 5.5 | CORS blocked — React dev 5173 calling FastAPI 8000 blocked by browser | CORS not configured | Browser console error | Configure CORS explicitly for `http://localhost:5173` + `127.0.0.1:5173`; test in browser | Dashboard loads data in browser, no CORS error |
| 5.6 | State lost on restart — plan held only in memory, restart loses it, dashboard shows stale plan | In-memory state | Restart backend, check dashboard | Persist plan to `tetherflow-state.json`, reload on start | Restart backend, dashboard shows same plan |
| 5.7 | Error mapping — llama-server OOM returns 500, backend returns generic error, user doesn't know it's RAM | No error translation | Force OOM and see message | Map errors: OOM → "not enough RAM, try smaller model/ctx", ADB lost → "phone disconnected", etc. | Forced OOM shows user-friendly RAM message |
| 5.8 | Python 3.14 + FastAPI/uvicorn — some versions don't support 3.14 yet | Very new Python | Import test on clean venv | Pin tested FastAPI/uvicorn versions from Module 0 freeze; test import | `uvicorn --version` works in clean venv |
| 5.9 | Binding to 0.0.0.0 — ports exposed on public Wi-Fi, anyone on network can hit API | Default bind | Check `netstat` | Bind to `127.0.0.1` only; document why | `netstat` shows 127.0.0.1 only, not 0.0.0.0 |

**Simpler alternative:** Don't build a separate backend in v1 — serve telemetry from the orchestrator's FastAPI directly, or serve a static HTML dashboard from FastAPI (no React build). Add React only after Gate 2 works.
**High-leverage simple add:** `/api/health` endpoint that returns `{status, phone_connected, model_loaded, ram_laptop_gb, ram_phone_gb}` — used by CLI, dashboard, and demo.

## Module 6 — Dashboard (React)
| # | What can break | Why | Early detection | Best solution / simpler alternative | Exit check |
|---|---|---|---|---|---|
| 6.1 | Node 24 + Vite drift — Node 24 breaks older Vite templates, Tailwind v4 vs v3 syntax differs | Fast-moving frontend toolchain | `npm run build` fails on clean clone | Pin Vite/React/Tailwind versions, test `npm run build` on Day 1 of Module 6, not Day 7 | Clean clone `npm install && npm run build` succeeds |
| 6.2 | Mock vs real mismatch — component expects field real backend doesn't send, crashes | Types not shared | Contract test: mock payload renders, real payload renders | TypeScript types generated from JSON schemas; test both payloads | Dashboard renders with mock and real data, no crash |
| 6.3 | Layer-map hardcoded — hard-coded 32 layers breaks for 24B (different layer count) | Assumes 7B | Test with 3B (different layers) and 24B | Dynamic rendering from `total_layers` in SplitPlan; no hardcoded counts | Layer map correct for 3B, 7B, 24B |
| 6.4 | RAM bars lie — shows total RAM, not available / used / headroom | Wrong field used | Compare bar vs Task Manager | Show Available, Used, Headroom as three segments; label units | Bar matches `psutil` numbers ±0.2GB |
| 6.5 | Streaming tokens out of order / partial — SSE chunks split mid-token, markdown breaks | Streaming is chunked | Test with long answer, watch for garbled text | Append-only token buffer, handle SSE correctly, don't re-render whole chat on every token | Long answer streams cleanly, no duplication |
| 6.6 | Re-render storm — telemetry every 1s re-renders whole dashboard, flicker + high CPU | No memoization | CPU use while dashboard open | Throttle updates, memoize components, update only changed bars | Dashboard CPU <5% idle |
| 6.7 | Build vs dev — `npm run dev` works, `npm run build` fails (TS errors, missing env) | Dev hides build errors | Run `npm run build` early | Test build in Module 6 Day 1 | `npm run build` passes |
| 6.8 | No offline assets — dashboard loads fonts / CDN, fails offline at demo venue | CDN links in HTML | Test dashboard with Wi-Fi off | No CDN, no external fonts; all assets local; test offline | Dashboard works with Wi-Fi off / airplane mode |
| 6.9 | Visual verification skipped — dashboard looks broken on mobile / small screen, only checked on laptop | No screenshot loop | Screenshot at 1280x800 and 390x844 | Screenshot in real Chromium, inspect, fix, repeat (per user preference) | Screenshots for desktop + mobile in `docs/` |

**Simpler alternative:** v1 dashboard = plain HTML + vanilla JS served by FastAPI, no build step, no npm. React is Plan B for polish after Gate 2. This is the biggest time-saver if React blocks.
**High-leverage simple add:** A single "Copy diagnostics" button that copies RAM, temps, versions, and last errors to clipboard — perfect for debugging on friend's laptop.

## Module 7 — Benchmarks + Resilience
| # | What can break | Why | Early detection | Best solution / simpler alternative | Exit check |
|---|---|---|---|---|---|
| 7.1 | Benchmark not reproducible — background apps, thermal state, cold vs warm start differ | No controls | Run same bench twice, compare | Fixed `prompts.json`, 3 runs each, median reported, close apps, cooldown 2 min between runs, log temp + RAM at start | Two runs of same bench differ <10% |
| 7.2 | Unfair comparison — laptop-only uses GPU, pooled uses CPU, or different ctx lengths | Flags differ | Check flags in bench script | Same flags except split, same ctx, same prompts, document flags in chart | Bench script prints flags used for both runs |
| 7.3 | TTFT vs load time confusion — TTFT includes model load time, looks slow | Metric definition unclear | Separate load time vs TTFT in logs | Report load time, TTFT, and tokens/sec separately | Chart labels each metric correctly |
| 7.4 | Resilience drill corrupts state — unplug mid-generation, model state corrupt, requires restart | No recovery test | Unplug drill 5x, log recovery time | Test each drill 5x, measure recovery time, dashboard shows "reconnecting..." not crash | 5/5 unplug drills recover without manual restart |
| 7.5 | Soak test passes by stopping early — 30 min test stopped at 10 min because phone hot, but reported as pass | No temp logging | Log temp every minute | Log temp + tokens/sec every minute, fail if temp >50°C sustained or crash | 30-min log file exists, no crash, temp curve shown |
| 7.6 | Mock numbers in charts — benchmark charts accidentally use mock data, look good but fake | Mock and real results mixed | Label source in every chart | Every chart / CSV has `source: real|mock` field; never mix | Charts are labelled real, with run date + hardware |
| 7.7 | Phone killed by LMK — rpc-server killed when RAM low, watchdog restarts but model needs reload, tokens lost | LMK + no reload handling | Kill drill: `adb shell kill` rpc-server, watch recovery | Test kill drill, measure reload time, dashboard shows reload progress | Kill drill recovers within 60s, user sees progress |
| 7.8 | Benchmark on 24B laptop-only is impossible — laptop-only run OOMs, no baseline to compare | Baseline doesn't exist | Try laptop-only 24B, it OOMs | Baseline is "laptop-only fails / OOM" — that's the point; chart shows "OOM" not a fake number | Chart honestly shows laptop-only = OOM, pooled = X tok/s |

**Simpler alternative:** Benchmark v1 = Python script + CSV + matplotlib, no fancy chart library. One command, three runs, median, CSV in `bench/results/`.
**High-leverage simple add:** A one-page benchmark summary that prints in plain English: "Laptop-only: OOM. Pooled: 4.2 tok/s, TTFT 3.1s, peak RAM laptop 8.1GB / phone 4.1GB." — evaluators read this, not the chart.

## Module 8 — Portability + Demo
| # | What can break | Why | Early detection | Best solution / simpler alternative | Exit check |
|---|---|---|---|---|---|
| 8.1 | Friend laptop differs — different username with spaces, Python version, ADB driver, Windows version, missing VC++ redist | Environment drift | Run `tetherflow doctor` on friend laptop | Portable checklist + `doctor` command; setup script checks and installs missing pieces; no hardcoded paths | `doctor` passes on friend laptop, `up` works there |
| 8.2 | Model download on friend laptop — 14GB on slow hostel Wi-Fi takes hours / fails | Network speed | Time a 1GB download | Copy model via USB drive / external SSD, verify checksum (SHA256), don't download at demo | Model file present + checksum matches on friend laptop |
| 8.3 | Demo-day disaster — venue no Wi-Fi, no power outlet, projector HDMI, phone battery low, cable forgotten, ADB driver missing, Windows Update reboot | Live demo is fragile | Rehearse in venue-like conditions (offline, battery) | Backup video + backup charts, offline demo, spare cable, fully charged phone, disable Windows Update, bring power strip | Demo succeeds 3x in a row in rehearsal, backup video exists |
| 8.4 | GitHub repo leaks models — `models/` accidentally committed, repo size blows up | Missing .gitignore | Check repo size | `.gitignore` for `*.gguf`, `models/`, `node_modules/`; check `git ls-files` | Repo <50MB, no .gguf files tracked |
| 8.5 | Claims are wrong — slides say 7B fails on Victus (false), speed-up (false), direct RAM sharing (false) | Copy-paste from old docs | Review slides against measured numbers | Honest limitations slide: capacity, not speed; M51 chip paces pipeline; combined usable RAM, not total | Slides match measured bench numbers |
| 8.6 | Old name in video / slides — recorded video shows PocketPool, inconsistent branding | Rename incomplete | Grep all files for `PocketPool` | Re-record after rename, global sweep before submission | `grep -r PocketPool` returns 0 except changelog |
| 8.7 | Demo focuses on wrong metric — shows tokens/sec (slower pooled) instead of capacity (bigger model runs) | Wrong story | Ask: what does evaluator care about? | Demo story: laptop-only OOM → pooled runs; show RAM bars + model size, not just speed | Demo script leads with OOM, not speed |
| 8.8 | No fallback ladder ready — Plan A fails live, no Plan B/C ready | No rehearsal of fallbacks | Rehearse Plan B (3B live) and Plan C (video) | Plan A: 24B live. Plan B: 7B live + 24B recorded bench. Plan C: video + charts. Rehearse all three | All three plans rehearsed, video file exists |

**Simpler alternative:** Submission = GitHub repo + README + demo video, not a live URL. Don't try to host a demo site.
**High-leverage simple add:** A 1-page `DEMO.md` runbook: exact commands in order, what to say at each step, what to do if each step fails. Rehearse from this file, not from memory.

---

## Cross-Cutting: Simpler Alternatives (use these before building custom)
| Need | Don't build | Use instead |
|---|---|---|
| GGUF parsing | Custom parser | `gguf` library from llama.cpp |
| rpc-server binary | NDK build from scratch | Official llama.cpp Android prebuilt for same commit; Termux only if that fails |
| Dashboard v1 | Full React + Tailwind + charts | Plain HTML + vanilla JS served by FastAPI, or Open WebUI pointed at localhost:8080 |
| Benchmark charts | Custom chart lib | Matplotlib + CSV, 3 runs median |
| Calibration | Complex speed model | Timed forward pass on small slice, cap phone at 40% |
| Watchdog | Async / threads | Simple polling loop every 2s |
| Chat client | Custom chat UI | Any OpenAI-compatible client (VS Code extension, Open WebUI) for proof |
| Model download | Custom downloader | `huggingface-cli` / direct link + SHA256 check; USB copy for friend laptop |

## Cross-Cutting: High-Leverage Simple Additions (cheap, big impact)
1. `tetherflow doctor` — checks Python, ADB, phone, ports, RAM, versions, prints PASS/FAIL.
2. `/api/health` — `{status, phone_connected, model_loaded, ram_gb}` for CLI, dashboard, demo.
3. Planner reason line — "Phone capped at 35% because usable 4.47GB and speed 0.4×" — shown on dashboard.
4. `tetherflow status` — one-line RAM + phone + model + ports, for every session start.
5. `DEMO.md` runbook + backup video + backup charts — demo insurance.
6. `.gitignore` + `requirements.txt` freeze on Day 1 — portability insurance.
7. Log files per component — debugging insurance.
8. `docs/baseline.md` — measured RAM, versions, serial, dates — never lose numbers again.

## Risk Priority (fix first)
1. **P0 — 24B may not fit pooled 13.37GB with KV + headroom.** Decide now: Q3, smaller ctx, or 14B fallback. Test fit advisor on real numbers before Module 3.
2. **P0 — llama.cpp version mismatch laptop vs phone.** Pin one commit, verify at startup.
3. **P0 — NDK build failure blocks Gate 1.** Timebox NDK to one attempt, then prebuilt / Termux.
4. **P1 — ADB authorization flakiness on demo day.** Rehearse unplug/replug, spare cable, revoke + re-allow drill.
5. **P1 — GPU vs CPU confusion invalidates bench.** Explicit `--n-gpu-layers 0` for RAM mode, document GPU separately.
6. **P1 — Phone throttling after 10 min.** Soak test with temp logging, cap phone share.
7. **P2 — WebSocket / dashboard desync.** Auto-reconnect, heartbeat, persist plan.
8. **P2 — Portability to friend laptop.** `doctor` + USB model copy + no hardcoded paths.

## Modularity Rules (for every future step)
- One module, one folder, one README in that folder with its interface + exit check.
- Replaceable: mock can replace real, Termux can replace NDK, HTML dashboard can replace React, Q3 can replace Q4 — without editing other modules.
- No silent failures: every failure prints a human reason + next step. No bare `except: pass`.
- No new dependency without a reason in the module README and a pinned version.
- Every feature added one at a time, tested alone, then integrated. No big-bang merges.

## What to do next (planning only, no build yet)
- Parent agent: confirm P0 decision (24B Q4 vs Q3 vs 14B) and dashboard choice (React vs plain HTML v1).
- Then Module 1: contracts + mock, with schema validation + chaos mock.
- Keep this file as the living audit — update it when a loophole is found or fixed, don't let it go stale.
