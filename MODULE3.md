# Module 3 — Phone rpc-server (M51) — LOCKED

Date: 2026-12-02. Status: `--help` PASS, 10-min screen-off soak **PASS**. Module 3 locked.

## What is on the phone
- Device: Samsung Galaxy M51 (SM-M515F), Snapdragon 730G (arm64-v8a), Android 12, serial RZ8N92ZKWHV.
- Binary: `ggml-rpc-server` from llama.cpp **b12887** Android arm64 tarball
  (`https://github.com/ggml-org/llama.cpp/releases/download/b12887/llama-b12887-bin-android-arm64.tar.gz`,
  83,414,824 bytes, downloaded via BITS, extracted to `llama-android\llama-b12887\`).
  Upstream renamed the binary: it is `ggml-rpc-server` (1,248,040 bytes), NOT `rpc-server`.
- Pushed as `/data/local/tmp/rpc-server` (rename on push, so the config path
  `[phone] rpc-server /data/local/tmp/rpc-server` still works), `chmod +x` done.
- All 21 `.so` files from the package pushed flat into `/data/local/tmp/`
  (adb push does NOT expand `*.so` on Windows — loop with
  `Get-ChildItem ...\*.so | ForEach-Object { adb push $_.FullName /data/local/tmp/ }`).

## Verified 2026-12-02
- `adb shell LD_LIBRARY_PATH=/data/local/tmp /data/local/tmp/rpc-server --help` prints usage, exit 0.
  - `load_backend: loaded RPC backend from /data/local/tmp/libggml-rpc.so`
  - `load_backend: loaded CPU backend from /data/local/tmp/libggml-cpu-android_armv8.2_2.so`
  - Defaults: host 127.0.0.1, port 50052, threads 4.
- **LD_LIBRARY_PATH is mandatory.** Without it the run fails with
  `CANNOT LINK EXECUTABLE ... library "libggml.so" not found` — Android's linker
  does not search the executable's own folder. Module 4 orchestrator must ALWAYS
  launch the phone server with `LD_LIBRARY_PATH=/data/local/tmp` set.

## Soak — VERIFIED 2026-12-02 (PASS)
- Started detached: `adb shell "LD_LIBRARY_PATH=/data/local/tmp nohup /data/local/tmp/rpc-server > /data/local/tmp/rpc-server.log 2>&1 &"` → PID **27088**.
- After 10 min screen-off: `pidof rpc-server` still prints **27088** — same process, survived.
- Battery temp after soak: `282` = **28.2°C** — cool at idle, no thermal concern.
- Android does NOT kill the shell rpc-server on screen-off. No `stayon` workaround needed.

## Close-out — VERIFIED 2026-12-02
- `--help` exit code **0** (via `$LASTEXITCODE`).
- `--version` does NOT exist (`error: unknown argument: --version`). Version
  matching must use the server log line `Starting RPC server v10.0.2` or the
  recorded b12887 source build — never `--version`.
- Server log (`/data/local/tmp/rpc-server.log`) proves it LISTENS:
  `endpoint: 127.0.0.1:50052`, `transport: TCP`, `local cache: n/a`,
  `CPU: CPU (7520 MiB, 7520 MiB free)` — that is the server's view of phone RAM;
  the planner's MemAvailable probes (~4.5GB free) remain the budgeting source.
  What is still unproven is only an actual RPC request being answered — Gate 1.

## Git hygiene (done 2026-12-02)
- `.gitignore` now has `llama-android/` and `llama-android.tar.gz`; `git status --short`
  shows only ` M .gitignore` and `?? README.md`. Binaries never committed.
- Commit (after soak passes): README.md + .gitignore + this file, on `master`.

## Phone stays handover-ready
- No root, no custom ROM, no app installed. Binary + libs live only in
  `/data/local/tmp` and vanish on factory reset. USB debugging stays on;
  re-tap Allow if the prompt reappears.
