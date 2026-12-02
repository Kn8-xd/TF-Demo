# Module 4 — Orchestrator CLI (Gate 1) — LOCKED 2026-12-02

## What it is
`python tetherflow.py up --model 3B` starts the whole stack and proves the
first token: phone rpc-server + adb forward + laptop llama-server, with the
planner as a fit-gate. `down` / `status` / `fit` / `doctor` / `bench` (stub,
Module 7) alongside. No FastAPI, no dashboard — Modules 5/6.

## Files
- `orchestrator/adb.py` — every adb call in one place (+ TETHERFLOW_MOCK=1)
- `orchestrator/transport.py` — AdbForward (reuse live, recreate dead)
- `orchestrator/process_manager.py` — llama-server spawn, taskkill /T, PID state
- `orchestrator/watchdog.py` — reports only, never restarts (Module 7 owns that)
- `orchestrator/cli.py` — up/down/status/fit/doctor
- `orchestrator/start-rpc.sh` — phone launcher, LD_LIBRARY_PATH always set
- `tetherflow.py` — entry point
- State: `.tetherflow-state.json` (gitignored). Logs: `logs/YYYYMMDD-HHMMSS/`
  (gitignored). All ports + paths from `tetherflow.toml` only.

## Flags, verified 2026-12-02 (llama-server --help, build 12887)
- `--rpc 127.0.0.1:50052`, `-ngl`, `--tensor-split`, `--cache-type-k/v q8_0` all real.
- `llama-fit-params.exe` exists in the b12887 zip (not wired in yet).
- `--version` prints to STDERR: `version: 1.1.0-dev (build 12887, commit e89795bf7)`.
  Phone `--version` does not exist; version match is the log line
  "Starting RPC server v10.0.2" / recorded b12887 build.

## The layer-placement story (read this before touching -ngl)
- `-ngl 24` + `--rpc` alone: overflow layers went to CPU, not the phone.
  (Server log: only placement line says layer 0 → CPU; phone log only
  connect/close probes, no data.)
- `-ngl 24` + `--rpc` + `--tensor-split 0.667,0.333`: same result, CPU.
- `-ngl 36` (all offloadable) + `--tensor-split 0.667,0.333`: phone VmRSS
  1,173,272 kB (~1.15 GB) — the phone holds model weights.
- Lesson: `-ngl` caps offloadable layers; the split governs only within them.
  Set `-ngl` to total layers and let `--tensor-split` decide.

## Gate 1 proof (by measurement, NOT the log line)
- b12887's server log never names the RPC device, so the log-line proof the
  audit wanted does not exist in this build. Proof instead:
  - Phone VmRSS 1,173,272 kB (~1.15 GB) while up = holds model weights.
  - Phone utime delta 3124 ticks = 31.24 s of phone CPU for a 50-token
    generation (2026-12-02 14:05). The phone computes.
  - First tokens every run: "Paris. Paris is located in the north"
    (probe prompt is "The capital of France is" — change it in
    `first_token()` if you ever get sick of Paris).
- Open anomaly: the phone's share looks larger than the planned 12/36 layers
  (1.15 GB ≈ 24 layers + embedding/buffers). Distribution needs calibration
  before 14B (Module 7) — the planner's split and the real split disagree.

## Bugs found and fixed during the build
1. `doctor` called bare `run_adb` (NameError) — fixed to `adb.run_adb`.
2. `fit_model()` returns a SplitPlan object, not a dict — `_plan_dict()` dumps
   it with `model_dump(mode="json")` at all three call sites.
3. `llama-server --version` prints to stderr — version check reads both streams.
4. `pidof` exits 1 with empty output when no process matches — treated as
   "not running", not an error (real adb failures still raise).
5. `start-rpc.sh` was only pushed when the binary was missing — but the binary
   was already on the phone from Module 3, so the script never landed and the
   launch failed silently. Now pushed whenever missing.

## Exit checks (all PASS 2026-12-02)
- `doctor` 10/10 PASS (phone 28.3C, binary present, 3B fits_laptop).
- `up` → healthy on :8080, first tokens, phone compute proven (above).
- `up` after `down`: works (multiple cycles).
- `up` after crash (`taskkill /F /IM llama-server.exe`): reuses phone server
  PID 10047 + forward, no manual `adb kill-server`.
- Unplug → `up` fails fast TF-ADB-001, no hang. Replug → `down` + `up`
  clean (fresh phone server PID 11189, forward created, VRAM back to 5.78GB).
- `down`: no orphans, ports 50052 + 8080 free (verified).
- `up` refuses a busy port (TF-ORCH-005) by design — run `down` first.

## Known limitations
- `up` is not idempotent: if a stack is already up, it refuses (busy port)
  instead of reusing it. `down` first.
- `bench` is a stub (Module 7).
- Watchdog reports only; no auto-restart (Module 7).
- `up`'s "no RPC lines" warning is stale: b12887 never logs device
  placement. Phone compute is proven by VmRSS/utime instead.