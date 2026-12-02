# TetherFlow — Module 2 Planner: Beast-mode audit
Date: 2026-12-01, after smoke test PASS.
Smoke-test evidence (measured, not estimated):
- llama.cpp b12887, v1.1.0-dev, commit e89795bf7, Windows x64 CUDA 12.4 + cudart DLLs
- Model Qwen2.5-3B-Instruct Q4_K_M, 1,929,903,264 bytes (~1.93GB)
- CPU (-ngl 0): generation 15.4-17.2 tok/s, prompt 35-82 tok/s
- GPU (-ngl 99, RTX 4050): generation 57.2-58.7 tok/s, prompt up to 408.1 tok/s
- Hybrid (-ngl 18): generation 16.4-16.5 tok/s — CPU-bound, NOT ~25-30 as predicted
- Free RAM at test: 4.7GB (vs 11.1GB with Zen on 2026-11-30) — RAM is not fixed
- llama.exe merged in v1.0.0+, legacy llama-cli.exe / llama-server.exe still shipped in b12887
- ggml-rpc-server.exe present in same zip — Module 3 binary source

## P0 — must fix in Module 2, before exit check

1. **KV cache math is architecture-specific, not a constant.**
   Qwen vs Llama differ in hidden size, layers, KV heads / GQA.
   Must read n_layer, n_embd, n_head_kv, etc. from GGUF via official `gguf` package.
   Never hardcode KV per layer. Fit must change correctly when ctx goes 2048 -> 4096 -> 8192.
   Test: 24B Q4 fits_split at 2048, no-fit at 4096 if math says so.

2. **24B fit is borderline and RAM-dependent — planner must probe every run, never cache.**
   At 11.1GB laptop free: pooled usable ~13.17GB, 24B Q4 (~14GB) + KV only fits at ctx 2048 + Q8 KV.
   At 4.7GB free (today): pooled usable ~7.3GB, 24B does NOT fit at any ctx.
   Planner must return honest `does_not_fit` with reason + suggestion (Q3, 14B, ctx 2048, close Opera / browser),
   never force 24B. Probe laptop via psutil Available, phone via /proc/meminfo MemAvailable, every run.

3. **GPU auto-detect must be real, with fallback, and must account for the hybrid bottleneck.**
   Detect via nvidia-smi / llama.cpp: GPU name, VRAM total/free, assign GPU layers first.
   If detection fails, driver missing, cudart DLL missing, or no GPU: fall back to CPU+phone, cleanly, no crash.
   Lesson from smoke test: generation speed is limited by the slowest device in the chain.
   Hybrid -ngl 18 gave CPU speed, not the average. Planner must warn when a slow device (phone 730G)
   will bottleneck pooled speed, and must cap phone share (config max_phone_share_pct 50).
   GPU layers first is memory-correct; speed-correct needs the warning, calibration is v2.

4. **Per-layer size is not uniform.**
   Embedding + output head are huge, first/last layers differ.
   Use actual per-tensor sizes from GGUF, not file_size / total_layers.
   Split GB must sum to file size ±5%, per-device GB must be real, not averaged.

5. **Quant confusion.**
   Q4_K_M vs Q4_0 vs Q3_K_M differ by GBs for same parameter count.
   Parse quant from GGUF metadata / filename, use actual file size on disk.
   24B Q4 vs Q3 must give different fit results.

6. **Corrupt / partial model must fail fast with a fix.**
   Check GGUF magic bytes, file size >0, layers >0, file size matches expected.
   Corrupt file -> TF-PLAN-xxx "file invalid, re-download", not a split, not a crash.

7. **Headrooms + caps enforced from config, not hardcoded.**
   laptop_headroom 1.5GB, phone_headroom 1.0GB, min_phone_free 3.0GB, min_laptop_free 2.0GB,
   max_phone_share_pct 50, context_length from tetherflow.toml via config_loader.py only.
   Planner refuses a plan that leaves <1GB free on phone (LMK kill risk) or <1.5GB on laptop.

8. **Phone probe must handle ADB failure as a normal case.**
   ADB unauthorized / disconnected / cable wiggle / device missing must give
   TF-PLAN / TF-ADB error with fix (check cable, USB Debugging, tap Allow),
   not a traceback. Phone temp/battery missing -> null, never fake a value.

9. **No hardcoded paths, serials, model names, or Victus numbers.**
   adb_path OS-aware (Windows platform-tools/adb.exe, else platform-tools/adb),
   model path relative, device IDs discovered at runtime.
   Grep audit: `C:\`, `kn8xd`, `RZ8N92ZKWHV`, `SM-M515F`, `HP Victus` = 0 hits in planner code.
   Mock/test data only.

10. **Contracts must stay in sync.**
    SplitPlan produced by planner must validate against contracts/models.py invariants:
    layers contiguous, sum == total_layers, est_ram >=0, total_est == sum assignments + context within 0.6GB.
    Use mock devices + mock GGUF fixtures for tests, no hardware required.

## P1 — fix in Module 2 if cheap, else log and schedule

- GPU VRAM free vs total: other apps using VRAM, nvidia-smi output parsing must tolerate missing fields.
- Tensor-split override: integer ratios only, --split-mode layer explicitly, -fit off when explicit.
  Planner validates, llama.cpp auto-distributes by default — planner does not invent a split algorithm in v1.
- Config validation: port range, headroom >=0, context >0, temp_warn < temp_max — TF-CONFIG-xxx already in config_loader, planner must not bypass it.
- Error format: every planner error is TF-PLAN-NNN + one-line what + one-line fix, no raw traceback to user.
- Python 3.14 compat: `pip install gguf` must work on 3.14.2; if gguf lags, pin a known-good version and record it.
- Mock mode: TETHERFLOW_MOCK=1 must run planner end-to-end with mock devices + fixtures.
- Human reason line: "Phone capped at X% because usable Y GB..." — shown in SplitPlan.reason, dashboard-ready.

## Alternatives checked (reuse, don't build)

- GGUF parsing: REUSE official `gguf` PyPI package, GGUFReader. ~30-line wrapper only.
  Do NOT build custom parser, do NOT use Transformers to load GGUF.
- Split algorithm: REUSE llama.cpp auto-distribution in v1. Planner = validate + explain + optional --tensor-split override.
- RAM probe: REUSE psutil + /proc/meminfo MemAvailable.
- Calibration: DEFER to v2 (memory-only v1). Record measured tok/s (CPU 16, GPU 58, hybrid 16.4) as calibration input later.
  Do NOT block Gate 1 on perfect calibration.
- GPU detect: REUSE nvidia-smi first, llama.cpp second. No custom CUDA probe.

## Exit check (Module 2 PASS requires all)

- `tetherflow fit` on 3 test models returns correct verdicts:
  7B fits_laptop, 24B fits_split at 2048 / no-fit at 4096 if true, 70B does_not_fit
- Split GB sums to file size ±5%, layers contiguous, sum == total_layers
- GPU auto-detect: GPU present -> GPU layers first, GPU absent / detection fails -> CPU+phone fallback, no crash
- Probe every run: same command with different free RAM gives different plan / verdict
- All tests pass in mock mode, no hardware required
- No hardcoded Victus / M51 values in planner code (grep audit PASS)
- Schemas in sync, fixtures present, README in planner/ folder
