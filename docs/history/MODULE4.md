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
## Fix pass (2026-12-02, after the 14:33 re-audit)

User chose "fix everything". One file at a time, verified before moving on.
All 24 audit items + 4 bigger ideas addressed; no new dependencies.

- adb.py: mock keeps state (fake PID 12345, test -f yes, forwards remembered) so mock up runs end to end; temp/RAM parse guards raise TF-ORCH-011/012; start_rpc_server retries 5x; new phone_rpc_rss_kb() (VmRSS reader for the self-proof); get_adb_path() resolves relative paths against CWD then repo root.
- process_manager.py: corrupt state file returns None instead of crashing; stop_pid_tree verifies the image name is llama-server.exe before killing (PID-reuse guard); log handles closed properly; paths anchored to repo root; llama_server_exe() platform helper; new pid_alive(), stop_named_process(), stop_llama_servers_by_image() (for down --force).
- watchdog.py: records its own PID in the state file (re-reads state and compares run_dir first, so a down in between is never overwritten); health check now requires status == "ok" in the body; exits quietly if config is unreadable.
- cli.py: down --force implemented (kill by image name); main() catch-all prints tracebacks under TF-ORCH-000; up probes the phone server's TCP port after the forward (a reused server that doesn't answer is killed and restarted); first_token() wraps HTTP/URL/JSON errors into TF-ORCH-009; health timeout names the dead stage; forced phone layers capped by phone free RAM and max_phone_share_pct; startup checks both 8080 and 50052; .so count re-checked every run; start-rpc.sh pushed whenever missing; doctor uses the first model in models/ and no longer creates a run dir; doctor phone-binary missing-but-pushable is WARN; --model defaults to 3B; paths anchored to repo root; stale "no RPC lines" warning replaced by the self-proof line ("proof: phone holds X MB"); run.json saved per run; up is idempotent ("already up"); --cpu-only admits the phone gets no layers; status verifies the llama PID and shows the phone log tail.
- config_loader.py: validates required keys (transport.adb_path, paths.*, phone.rpc_binary_name, phone.remote_path must start with "/"); violations raise TF-CONFIG-001. New tests/test_config_keys.py: 4/4 PASS.

Regressions found by verification (all fixed and re-verified):
- adb.py rewrite dropped forward_add/forward_remove that transport.py calls; restored. It also changed forward_list to 3-tuples; transport.py unpacks 2; restored.
- pidof guard broke (failure message changed, string match never matched) so a dead phone server crashed down; fixed by running `pidof <name> || echo` on the phone; down's phone-kill block also wrapped so down always reaches cleanup.
- Fix strings started with "Fix: " while TFError adds " Fix: " itself ("Fix: Fix:"); stripped from 22 strings.
- Plan shape: SplitPlan has top-level total_layers and an assignments list, not plan["layers"]["total"] / plan["assignment"]; fixed (also in run.json).
- Local phone binary is upstream-named ggml-rpc-server on disk, pushed as rpc-server; lookup now tries ggml-rpc-server first.
- Proof label printed as "vproof" (typo); fixed.
- down raced the socket release after taskkill (TF-ORCH-005 right after a clean stop); down now polls both ports up to 5s before declaring busy.
- Fix #10 (check both ports at startup) broke crash recovery: the crashed stack's adb forward still holds 50052, so up refused with TF-ORCH-005. Startup check is now forward-aware: 50052 is skipped when our forward already holds it (is_live()), only a foreign listener blocks.

Verification (2026-12-02): suite 14/14 (Module 1 4/4, Module 2 6/6, config_keys 4/4). doctor 10/10. Mock up end to end + "already up" + mock down clean. Real up + "already up" + status healthy + run.json correct. Crash recovery: taskkill + up reuses phone server (PID 17368) + forward ("reused"), tokens back. down --force: kills the live server by image name, clean. Stack DOWN after re-check.
## Calibration: tensor-split order (2026-12-02)

The phone held ~1.15 GB (~24 layers) when the orchestrator asked for 12.
Cause: llama.cpp --tensor-split lists devices RPC-first, so the order is
[phone, laptop], not [laptop, phone]. Measured on the 3B (36 layers):
- 0.667,0.333 -> phone 1144.6 MB (~24 layers)
- 0.333,0.667 -> phone 567.7 MB (~12 layers)
The mapping is linear: phone holds (first fraction) x model size.
Fix: split_arg is now built phone-first (str(phone_frac) + "," + str(gpu_frac)),
and `up` accepts --tensor-split as a phone,laptop override (validated, TF-ORCH-014).
Verified: default up prints 12 layers to the phone, split 0.333,0.667,
proof 567.7 MB. The planner's phone-share cap (50%) now means what it says,
so the 14B split (48 layers) can trust it: a 1/3 phone share is ~2.8 GB,
inside the phone's ~4.5 GB free.