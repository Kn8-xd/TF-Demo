# Module 4 Audit — Orchestrator CLI (Gate 1)

Date: 2026-12-02. Goal: `tetherflow up` starts phone rpc-server + laptop llama-server
and returns the first token across USB with the tiny 3B model. No FastAPI, no
dashboard in this module — those are Modules 5/6. This module proves the pipe.

## What already exists (do not rebuild)
- Planner (Module 2): `tetherflow fit` verdicts + SplitPlan, GGUF reader, GPU detect.
  `up` calls the planner internally and REFUSES a does_not_fit plan — never starts
  a model that does not fit.
- Phone rpc-server (Module 3, LOCKED): `/data/local/tmp/rpc-server`, default port
  50052, host 127.0.0.1, MUST launch with `LD_LIBRARY_PATH=/data/local/tmp`.
  **Live precondition: the soak-test server is STILL RUNNING on the phone right
  now (PID 27088).** `up` must handle an already-running healthy server — reuse
  it, never start a second one on the same port.
- llama.cpp b12887 Windows CUDA build on the laptop (`llama.cpp/` folder, cudart
  DLLs flattened beside the exe). llama-server is in that zip.
- 3B model: Qwen2.5-3B-Instruct-Q4_K_M.gguf, 1,929,903,264 bytes, already
  smoke-tested laptop-only (CPU ~15-17, GPU ~57-59 tok/s). Path comes from
  `tetherflow.toml`, never hardcoded.

## Route 1 (do this): thin Python orchestrator, subprocess + PID files
- 4 files + watchdog: `cli.py` (up/down/status/fit/bench/doctor),
  `adb.py`, `transport.py` (AdbForward), `process_manager.py`, `watchdog.py`.
- Start order: ADB check → planner fit-gate → push binary if missing → start
  rpc-server (or reuse healthy one) → `adb forward tcp:50052 tcp:50052` →
  start llama-server with `--rpc 127.0.0.1:50052` → poll `/health` until ready
  (60s timeout) → print ready + prove first token. Stop is the reverse.
- List-form subprocess, NEVER `shell=True`. `pathlib` everywhere — a friend's
  laptop may have spaces in the username path.
- Logs per component to `logs/<timestamp>/` — timestamp format `YYYYMMDD-HHMMSS`,
  never `:` (illegal in Windows filenames).

## Route 2 (rejected): .bat / PowerShell scripts as the orchestrator
- No structured errors, no fit-gate, no watchdog, not portable. Scripts are
  launchers only (Module 8), never the orchestrator.

## Route 3 (rejected): llama-server --rpc + a tiny wrapper, no orchestrator
- No fit-gate (OOM risk), no clean `down`, no orphan handling, no `status`.
  llama-server is the engine, not the operator.

## Unknowns to resolve FIRST (empirical, before writing orchestrator code)
1. **How do layers actually land on the phone?** `--rpc` + `--tensor-split` /
   `-ngl` semantics in b12887 are NOT verified. Run `llama-server --help` and
   read the `--rpc`, `--tensor-split`, `-ngl`, `--cache-type-k/v` entries. Then
   run a 3B test and read the startup log for which device got which layers.
   Do NOT build the orchestrator around assumed flags.
2. **The 3B GPU trap (biggest Gate 1 risk).** 3B fits entirely in the 6GB VRAM.
   With `-ngl 99` the GPU takes ALL layers and the phone gets ZERO — the model
   answers, but nothing crossed USB. Gate 1 would be fake. The orchestrator
   must FORCE layers onto the phone for the Gate 1 proof (limit `-ngl` so layers
   spill to RPC, or explicit split) AND prove it from logs, not from vibes.
3. **How to prove the phone did work.** Candidates, in order: llama-server
   startup log naming the RPC device + layer range; rpc-server log showing
   requests; phone RAM/CPU moving during generation (`adb shell` snapshot
   before/after); tok/s dropping vs GPU-only (slower = phone involved).
   Pick the log line as the primary proof — it is the only one that names the
   phone. Record it in the run log.
4. **`llama-fit-params` presence.** Check whether it exists in the b12887
   Windows zip. If yes, cross-check the planner's verdict with it before `up`.
   If no, drop it — do not chase it.
5. **`--version` output format on both sides.** Orchestrator must refuse a
   version mismatch (laptop b12887 vs phone rpc-server). Run
   `llama-server --version` and the phone's `--version` first; if the phone
   side prints nothing useful, fall back to matching the pushed binary's
   source build (b12887) recorded in MODULE3.md.
6. **KV flags exist?** Confirm `--cache-type-k q8_0 --cache-type-v q8_0` are
   real flags in b12887 `llama-server --help`. The planner's KV math assumes
   Q8_0 — the orchestrator must pass them explicitly, never rely on default.

## Loopholes to check before calling it done
1. **Stale soak server (live now).** PID 27088 still holds port 50052 on the
   phone. `up` must detect it via `pidof` + a health probe and reuse it. A
   second rpc-server on the same port fails to bind — that failure must read
   as "server already running, reusing it", never as a crash.
2. **Stale `adb forward`.** `adb forward --list` may already map 50052 from an
   earlier session. `up` reuses a live forward, recreates a dead one.
   `down` removes it (`adb forward --remove tcp:50052`) and verifies it is gone.
3. **Orphan processes.** If `up` dies mid-start, llama-server / rpc-server /
   forward can linger. Track every PID in a state file, kill the whole tree on
   `down` (Windows: `taskkill /T`), and verify ports 50052 + 8080 are free
   afterwards. `down --force` is the escape hatch.
4. **Port 8080 occupied.** A previous llama-server may still hold it. Check at
   startup, fail fast with a plain-English message, never silently pick
   another port (config is the single source of ports).
5. **ADB unauthorized / offline after reboot.** `adb devices` showing
   `unauthorized` or `offline` is a normal case — fail fast with the fix
   (re-plug, tap Allow), never hang on the health poll.
6. **Model file missing / corrupt.** Reuse Module 2's GGUF validation (magic +
   size + layers > 0) before starting. Do not re-implement, do not trust the
   filename alone.
7. **Health poll timeout.** 3B loads in seconds; 14B takes longer. Timeout must
   scale with model size or be generous (60s floor). A timeout must say which
   stage hung (rpc-server? forward? llama-server load?) — never a bare timeout.
8. **Watchdog restart fights.** Watchdog polls every 2s, debounces 3 fails over
   5s. It must NEVER fight a manual `down` — `down` writes state first, the
   watchdog reads state before acting. v1 watchdog REPORTS and stops cleanly;
   auto-restart is a Module 7 resilience feature, not a Module 4 one.
9. **Phone temp / battery guard.** Check temp before a run; warn >45C, refuse
   >50C. Gate 1 with 3B is light load, but the check must exist now — Module 7
   soak depends on it.
10. **Windows sleep / USB suspend.** Laptop sleeping kills the whole stack.
    Precondition for demo and Gate 1, not code: sleep off while running.
11. **Name drift.** `grep -r pocketpool` = 0 in code. The old name must not
    survive anywhere in the orchestrator.
12. **Config drift.** All ports (50052, 8080, 8000) and the model path come from
    `tetherflow.toml` only. A hardcoded port is a bug.
13. **`up` returns before ready.** `up` must not print "ready" until `/health`
    answers AND the first-token probe succeeds. Anything earlier is a lie.

## Simpler alternatives (use these)
- No supervisor lib, no NSSM, no Docker, no async/threads in v1 — plain
  subprocess + PID files + a polling loop.
- No custom health protocol — llama-server `/health` already exists.
- No custom RPC client — llama-server `--rpc` already does it.
- No auto-restart in v1 — fail fast with a clear TF-ORCH error + `status`
  showing what died. Controlled failure is what Module 7 drills need.
- Reuse `tetherflow fit` as the gate inside `up`; reuse Module 2's GGUF
  validation; reuse Module 3's MODULE3.md as the phone-side source of truth.

## High-leverage adds (build in here, cheap, used forever)
- `tetherflow doctor`: PASS/FAIL per check — Python version, ADB present +
  device, phone reachable, ports free, RAM probe, llama.cpp version both
  sides, model file present + valid. Every later module debugs through this.
- `tetherflow status`: one screen — what is running (PIDs), which ports,
  which model, phone temp/battery, last error in plain English.
- `/api/health` shape decided now (even though FastAPI lands in Module 5), so
  the dashboard never has to guess the orchestrator's state.

## Exit check — Gate 1
- `tetherflow up --model 3B` → llama-server healthy on :8080, rpc-server alive
  on the phone, a prompt returns tokens, AND the run log contains the
  log-line proof that layers ran on the phone (see unknown #3).
- Second `up` after `down` — and after a crash — succeeds with no manual
  `adb kill-server` and no stale forward/port.
- Unplug/replug the phone → `up` recovers without manual `adb kill-server`.
- `tetherflow down` leaves NO orphan llama-server/rpc-server and ports
  50052/8080 free (verified, not assumed).
- `tetherflow doctor` reports PASS on every check on this laptop.
- `git status` clean after committing (no binaries, no logs in the repo).
