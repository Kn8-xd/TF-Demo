# TetherFlow — Module 0-2 Lock Audit
Date: 2026-12-01, after Module 2 commit 8779387 + untrack 577bc4c.
Status at audit: Module 1 4/4 PASS, Module 2 6/6 PASS, grep audit 0 hits in planner/, fit advisor 3B fits_laptop GPU, git status clean.
This audit is a code review against PLAN.md, ARCHITECTURE.md, MODULE2_AUDIT.md, and the pasted outputs. It was not run on the user's laptop — the fix/test commands below must be run there before lock.

## What is solid — lock these
- GGUF reader via official `gguf` 0.19.0, TF-PLAN-001/002/003 fail-fast, head_count + head_count_kv now returned (3B: 36 layers, 2048 hidden, 16 heads, 2 KV heads, file_type 15 = Q4_K_M).
- Device probe: laptop psutil Available, phone /proc/meminfo MemAvailable, every run, no cache. Rewrite 2026-12-01 14:05 detects real values (laptop N8, phone SM-M515F via getprop) — no hardcoded Victus/M51 strings in planner code.
- GPU detect: nvidia-smi, RTX 4050 Laptop GPU, 6.0GB total / 5.78GB free, clean fallback dict when missing.
- Split invariants hold in tests: layers contiguous, sum == total, total_est == sum + context within 0.6GB.
- Fit verdicts honest in tests: 3B/7B fits_laptop, 14B does_not_fit at 6.8GB free / fits_split at 7.0GB usable + phone, 70B does_not_fit.
- Git hygiene fixed: llama.cpp/ binaries untracked (577bc4c), .gitignore now covers llama.cpp/, models/, platform-tools/, .venv/.
- RAM lesson baked in: probe every run. Pooled usable fell 8.63GB -> 8.34GB in one hour (laptop 5.3 -> 5.28, phone 3.33 -> 3.06).

## P0 — fix before lock

### P0-1. phone=None crashes plan_split (reachable today)
`fit_advisor.py` catches phone probe failure and passes `phone=None` to `plan_split`.
In `fits_split` and `does_not_fit` paths, `phone_layers` is computed from `phone_usable` (0.0 when None) — actually phone_share = 0, so phone_layers = 0 in fits_split. Wait, re-check: pooled = laptop_usable + 0, phone_share = 0, phone_layers = 0, laptop_layers = remaining. That path is safe.
In `does_not_fit` path, `phone_layers = min(remaining, max_phone_layers)` — this does NOT check phone is None. It sets phone_layers > 0, laptop_layers = remaining - phone_layers, then `_build_assignments` drops the phone assignment because `phone is None`. Sum of assignments < total_layers, SplitPlan validator (sum == total) raises ValidationError — a traceback, not a clean TF error.
Fix in `split.py`, in the does_not_fit branch, before `_build_assignments`:
```
phone_layers = 0 if phone is None else min(remaining, max_phone_layers)
```
Same guard in fits_split branch for safety, even though current math gives 0 there.
Test: unplug phone, run `python -m planner.fit_advisor .\models\Qwen2.5-3B-Instruct-Q4_K_M.gguf --ctx 2048` — must print a plan, not a traceback.

### P0-2. fits_laptop wastes the GPU
If total_est <= laptop_usable, planner returns ALL layers on CPU, even when GPU can take 29 of 48 layers (14B case). That is correct for RAM, wrong for speed: GPU 57 tok/s vs CPU 16 tok/s in the smoke test.
Fix in `split.py`, fits_laptop branch: if 0 < gpu_layers < total_layers, return two assignments — GPU gpu_layers + CPU (total - gpu_layers) — fit stays `fits_laptop`, reason notes hybrid. Only return all-CPU when gpu_layers == 0, all-GPU when gpu_layers == total.
Test: 14B mock at laptop usable 9.6GB must give GPU + CPU, not all-CPU. Add to test_module2.py.

### P0-3. fits_split can return a plan that exceeds laptop RAM
After the shift-to-phone logic, there is no final check that each assignment fits its device. If laptop_layers * per_layer > laptop_usable even after shifting to the phone cap, planner still returns `fits_split`.
Fix: after computing laptop_layers / phone_layers in fits_split, check:
- laptop CPU assignment GB <= laptop_usable
- phone assignment GB <= phone_usable
- GPU assignment GB <= gpu_vram_free - headroom
If any fails, return `does_not_fit` with reason naming the device that overflows. Do not return an unsafe split.
Add a test: laptop usable 5.0, phone usable 1.0, model 8.5GB — must be does_not_fit, not fits_split.

### P0-4. Config values the planner ignores
- `min_laptop_free_gb` (2.0) and `min_phone_free_gb` (3.0) in tetherflow.toml are never read by the planner. `device_probe.py` hardcodes `free < 6.0` (laptop) and `free < 3.0` (phone) instead — magic numbers, violates config-as-source-of-truth.
- `max_phone_share_pct` is read, but never validated (0-100). A typo of 500 would cap phone at >100%.
Fix: in `config_loader.py`, validate `max_phone_share_pct` 0-100, and in `device_probe.py` read min_free from config for warnings. In `split.py`, refuse if free < min_free with TF-PLAN reason.
Test: set max_phone_share_pct = 150 in toml, run fit — must fail fast with TF-CONFIG, not silently cap.

## P1 — fix before lock if cheap, else log as known limitation

### P1-1. Per-layer size is averaged, not per-tensor (audit P0 #4, not done)
`split.py` uses file_size / total_layers. Embedding + output head skew this. For Qwen 3B the error is small, for 14B/24B it grows.
Fix path (v2, before Module 4 uses split for real): read `GGUFReader.tensors`, sum weights per `blk.N.*`, use real per-layer GB. Until then, document in planner/README.md: "v1 uses average per-layer size, ±5% tolerance, validate with llama.cpp --fit in Module 4".
Do not block lock on this, but do not claim ±5% is proven — tests only check our own math sums to itself.

### P1-2. KV cache assumptions are unverified
`_kv_gb` assumes Q8_0 (1 byte), head_dim = emb / head_count, no llama.cpp overhead (~0.3-0.5GB), no activation memory, no RPC overhead. If llama.cpp runs KV in F16 by default, KV doubles (3B 0.035 -> 0.07GB, 14B 0.2 -> 0.4GB — still small, but 24B ctx 4096 would be ~0.8GB, enough to flip a borderline fit).
Fix before Module 4: in orchestrator, pass `--cache-type-k q8_0 --cache-type-v q8_0` explicitly, and record that assumption in planner/README.md. Add a test at ctx 4096: 14B fit must change or stay the same for the right reason, with KV printed.

### P1-3. No `tetherflow fit` CLI, no mock mode, no fixtures
- Only entry is `python -m planner.fit_advisor`. PLAN exit says `tetherflow fit`. No pyproject.toml, no entry point, no `--cpu-only`, `--dry-run`, `--mock`.
- `TETHERFLOW_MOCK=1` does nothing in planner code. Tests use mock devices manually.
- No Module 2 fixtures in tests/fixtures/ (only Module 1 fixtures exist).
Fix (cheap, do before lock):
- Add a thin `fit.py` in repo root that parses model + --ctx + --cpu-only + --dry-run and calls fit_model.
- In `fit_advisor.fit_model`, if `os.environ.get("TETHERFLOW_MOCK") == "1"`, use mock devices from mock/mock_devices.py instead of probing hardware.
- Add fixtures: `tests/fixtures/split_plan_3b_gpu.json`, `tests/fixtures/split_plan_14b_split.json`, `tests/fixtures/gguf_info_3b.json` generated from real runs, and a check that they validate.

### P1-4. VRAM headroom is 0.5GB, hardcoded, and ignores CUDA context
`split.py` leaves 0.5GB VRAM headroom. CUDA context alone is ~0.5-1GB, plus KV on GPU. 0.5GB is optimistic.
Fix: raise to 1.0GB headroom in the GPU layer calc, move the value to tetherflow.toml `[planner] gpu_headroom_gb = 1.0` or document it as a constant with a comment. Re-run the 3B fit — must still be all-GPU (1.8GB << 4.78GB usable VRAM).

### P1-5. GPU detect parsing is fragile for multi-GPU / comma in name
`gpu_detect.py` splits nvidia-smi CSV on commas and takes parts[0] as name. A GPU name with a comma, or a second GPU line, breaks parsing (returns unparsable, falls back to CPU — safe, but silent).
Fix: take only the first line of stdout, and if parsing fails, return gpu_available False with reason, which is already the behaviour. Log the reason in fit output. No code change needed for lock, just record it.

### P1-6. Phone probe edge cases
- `adb` binary missing raises FileNotFoundError, not TF-ADB-001. `fit_advisor` catches it (continues laptop-only), standalone `probe_phone` does not.
- `nproc` fallback cores=0 is nonsense — DeviceStatus with 0 cores passes validation but is wrong. Fallback should be 1, or None is not allowed by the contract (cpu_cores is required int). Use 8 only if you can prove it from the device; otherwise use 1 and warn.
- Phone temp/battery always None — correct per audit (never fake), but planner cannot warn about a hot phone. That warning lives in Module 7, not a lock blocker.
Fix P1-6 first bullet: wrap the `adb devices` subprocess call in try/except FileNotFoundError and raise TF-ADB-001 with "adb not found, check platform-tools/adb.exe".

## P2 — log, do not block lock
- GGUF `_to_py` still takes `lst[0]` for non-string arrays — could silently truncate a list field. Only string fields are used today, so low risk. Note it.
- `context_length` 32768 from GGUF is model max, not runtime ctx — fit correctly uses config ctx 2048, but the field name confuses. Document in README.
- No SHA/checksum on model files — a truncated file with valid magic + layers>0 passes TF-PLAN-003 and fails later in llama.cpp. Module 4 should verify file size against HF metadata or at least log size.
- `platform.processor()` returns "Intel64 Family 6..." not "i5-13420H", and phone `ro.hardware` returns "qcom" not "Snapdragon 730G" — less readable, but portable and honest. Keep.
- `last_seen_unix` is wall-clock time, fine.
- requirements.txt is a full pip freeze, not a pinned manifest. Add a `pyproject.toml` with direct deps (psutil, fastapi, uvicorn, pydantic, requests, gguf) in Module 4, and a VERSIONS file pinning llama.cpp b12887, Python 3.14.2, ADB 1.0.41.

## Alternatives checked before lock — keep / reject
- Keep: official `gguf` package, psutil + /proc/meminfo, nvidia-smi, llama.cpp auto-distribution as fallback.
- Keep: custom split as an override, not the only path. Module 4 must be able to run with `--tensor-split` from our SplitPlan, AND with llama.cpp auto-split if planner fails. If our split and llama.cpp disagree, llama.cpp wins at runtime and planner logs the difference.
- Check before Module 4: `llama-fit-params` / `llama-server --fit` in the b12887 zip can empirically validate a fit — use it once on 3B and once on 14B (when the file arrives) and compare to planner math. If they disagree by >1GB, trust the empirical tool and fix the math.
- Reject: torch / GPUtil for GPU detect (extra dep, nvidia-smi is enough). Reject: custom GGUF parser, custom RPC protocol, Ollama/LM Studio as engine.
- Cheap adds from PLAN §13 to do before lock (30 min each): `tetherflow doctor` (Python/ADB/phone/ports/RAM/versions PASS/FAIL), `--dry-run` on fit, config validation on startup, per-run log file. Do doctor + dry-run now; the rest in Module 4.

## Lock checklist — run on the laptop, paste results
1. Fix P0-1, P0-2, P0-3, P0-4 (code changes above).
2. Re-run: `python tests\test_module1.py` (4/4), `python tests\test_module2.py` (6/6 + new tests for P0-2 phone=None, P0-3 overflow, ctx 4096).
3. Unplug phone, run fit_advisor on 3B — must print a plan, no traceback.
4. `Select-String -Path planner\*.py -Pattern 'C:\\|kn8xd|RZ8N92ZKWHV|SM-M515F|HP Victus|i5-13420H|Snapdragon 730G'` — must be empty.
5. `python -m planner.fit_advisor .\models\Qwen2.5-3B-Instruct-Q4_K_M.gguf --ctx 2048` and `--ctx 4096` — paste both FIT lines, KV must double.
6. `git status --short` clean after commit, `git log --oneline` shows Module 2 lock commit.
7. When friend's 14B file arrives: verify filename exact, size ~8.5GB, run gguf_reader (expect qwen2, 48 layers — do not assume), run fit_advisor at current RAM and after closing apps — paste both verdicts.

## Verdict
Do NOT lock yet. Module 2 is 90% done and the tests pass, but P0-1 (phone=None crash) and P0-3 (unsafe split can pass) are real correctness bugs that will bite in Module 4 Gate 1 the first time the cable wiggles. Fix those four P0 items, add the two new tests, re-run the checklist above, then lock and commit as "Module 2 lock: P0 fixes".
