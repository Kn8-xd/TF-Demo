# orchestrator/

The CLI that brings the stack up and down. One command starts the phone
server, the USB forward, and llama-server — and proves the phone did work.

## Public interface

```powershell
python tetherflow.py up [--model 3B] [--force-split] [--spec] [--no-phone] [--cpu-only] [--phone-transport auto|shell|agent] [--tensor-split 0.333,0.667]
python tetherflow.py down [--force]
python tetherflow.py status
python tetherflow.py fit [--model 3B]
python tetherflow.py doctor [--model 3B]
python tetherflow.py models [--add <folder>] [--remove <folder>]
python tetherflow.py bench [--max-tokens 128]
```

- `up` — fit-gate (refuses `does_not_fit`) → device + temp guard → push
  selective `libggml*.so` + `rpc-server` if stale → start phone RPC on port
  `18080` (shell first with `-c` / `LLAMA_CACHE` when >=2 GB free, agent APK
  fallback) → `adb forward` → `llama-server` with `--rpc`, `-ngl`, `--tensor-split`,
  Q8 KV flags → `/health` poll → first-token probe → self-proof line (phone
  VmRSS / `proof_delta_kb`) → `run.json` + watchdog. Idempotent: a healthy stack
  for the same model/mode/spec prints "already up".
- `down` — stops llama-server, the phone rpc-server, and the forward;
  verifies both ports are free. `--force` kills by image name.
- `status` — PIDs, ports, health, phone rpc-server PID + last log line.
- `fit` — the planner verdict for a model (thin wrapper over Module 2).
- `doctor` — 12 checks (Python, config, adb, phone, temp, ports,
  llama-server version, phone binary, agent app, model, fit-params, logs).
- `bench` — runs 3 fixed temp-0 prompts against the live stack, reports
  median tok/s + TTFT + phone proof/temp, writes JSON in `bench/results/`.

## Files

- `cli.py` — the commands above.
- `adb.py` — every ADB call. Mock mode (`TETHERFLOW_MOCK=1`) fakes the
  phone so the logic runs with no hardware.
- `transport.py` — `AdbForward`: `ensure()` / `is_live()` / `remove()`.
- `process_manager.py` — PID state file (`.tetherflow-state.json`),
  `psutil` image-verified shutdown (`taskkill`/`pkill` fallback), per-run log dirs (`logs/YYYYMMDD-HHMMSS/`).
- `watchdog.py` — polls `/health` + phone RPC (2s fresh -> 5s stable); if
  phone RPC dies in split mode (shell or agent), attempts one full-stack
  recovery (stops `llama-server`, restarts phone RPC on configured port,
  re-verifies `adb forward` + TCP, restarts `llama-server` with saved args,
  checks `/health`, first token, and phone weight proof). Never retries
  recovery in a loop, never restarts pure `llama-server` crashes, and
  never fights `down`.
- `errors.py` — `TFError`, every error a `TF-ORCH-NNN` code + fix.
- `start-rpc.sh` — phone-side launcher: sets `LD_LIBRARY_PATH` and
  starts rpc-server (arguments pass through).

## How to test in mock

```powershell
$env:TETHERFLOW_MOCK = "1"
python tetherflow.py up --model 3B
python tetherflow.py down
```

## How to swap

- A different transport: replace `transport.py` (`AdbForward`) — the
  rest of the orchestrator only calls `ensure()` / `is_live()` /
  `remove()`.
- A different device bridge: replace `adb.py` — `cli.py` only calls its
  small public surface.
