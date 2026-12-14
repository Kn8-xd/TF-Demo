# TetherFlow — Local 3B smoke test (laptop-only, before Module 2)

Agreed 2026-11-30: run a tiny model on the Victus alone first, before Module 2 Planner.
Goal: prove llama.cpp works on this laptop, and get the laptop-only tok/s baseline
to compare pooled speed against later. Phone stays out of this test.

## Before you start
- Close Opera completely; use Zen with 1 tab, or use Muse on your phone app.
  Lesson from Module 0: Opera ate ~6GB (3.1GB free), Zen ~1.1GB (11.1GB free).
  Record browser + free RAM together.
- Work from `C:\Users\<user>\Desktop\tetherflow`, venv activated
  (`(.venv)` showing in the prompt).
- Model goes in `models/` — already git-ignored, so it won't bloat the repo.

## Step 0 — record free RAM
```powershell
python -c "import psutil; print(f'Available: {psutil.virtual_memory().available/1024**3:.1f} GB')"
```
Expect ~11GB with Zen / phone app. If it's under ~6GB, close apps first.

## Step 1 — download the model (1.93 GB)
Qwen2.5-3B-Instruct Q4_K_M, bartowski repo — verified 2026-12-01:
https://huggingface.co/bartowski/Qwen2.5-3B-Instruct-GGUF
```powershell
python -m pip install -U "huggingface_hub[cli]"
huggingface-cli download bartowski/Qwen2.5-3B-Instruct-GGUF --include "Qwen2.5-3B-Instruct-Q4_K_M.gguf" --local-dir ./models
```
Check the file is ~1.93 GB in `models\`.

## Step 2 — download prebuilt llama.cpp (pin the build number)
From https://github.com/ggml-org/llama.cpp/releases — take the latest `bNNNNN`
and write it down; that same build must be used on the phone later (Module 3).
- Windows x64 CUDA 12.4: `llama-bNNNNN-bin-win-cuda-12.4-x64.zip`
- PLUS the matching runtime DLLs, same build: `cudart-llama-bin-win-cuda-12.4-x64.zip`
  (~373 MB — without it the CUDA build won't start)
- Extract BOTH zips into the SAME folder, e.g. `tetherflow\llama.cpp\`.

## Step 3 — trap: the binary name changed
New builds (v1.0.0, Nov 2026) merged the old tools into ONE binary:
- `llama.exe cli -m model.gguf ...`  (was `llama-cli.exe`)
- `llama.exe serve -m model.gguf ...` (was `llama-server.exe`)
Some builds still ship the legacy exes alongside — don't rely on them.
First run:
```powershell
.\llama.cpp\llama.exe --version
Get-ChildItem .\llama.cpp\*.exe | Select-Object Name
```
If `llama.exe` isn't there but `llama-cli.exe` is, use that instead and paste
back the folder listing so the plan can be corrected.

## Step 4 — CPU run (baseline)
```powershell
.\llama.cpp\llama.exe cli -m .\models\Qwen2.5-3B-Instruct-Q4_K_M.gguf -p "Explain TetherFlow in one sentence." -n 100 -c 2048 -ngl 0
```
Paste back: the answer, and the timing line at the end (tok/s).
Expected: it answers, CPU tok/s in single digits to low teens (compare with
the Module 7 estimate of 3B pooled 8–12 tok/s — laptop-only CPU will be slower
than that pooled figure only if the GPU is off; record it, don't judge it yet).

## Step 5 — GPU run (RTX 4050, 6GB VRAM — the 3B fits fully)
```powershell
.\llama.cpp\llama.exe cli -m .\models\Qwen2.5-3B-Instruct-Q4_K_M.gguf -p "Explain TetherFlow in one sentence." -n 100 -c 2048 -ngl 99
```
`-ngl 99` = offload all layers to the GPU. If the build rejects it, try
`-ngl all`. Paste back the tok/s — this is the number Module 2's planner
compares the pooled split against.

## Pass / fail
- PASS: both runs answer sensibly, tok/s recorded for CPU and GPU.
  Then Module 2 — Planner — starts on real numbers.
- FAIL: paste the last 20 lines of the error. Most likely suspects:
  missing cudart DLLs (Step 2), wrong exe name (Step 3), or low free RAM (Step 0).

## After the test
- Don't commit the model or the llama.cpp folder (both git-ignored / untracked).
- Keep the build number written down — Module 3 needs the SAME build on the M51.
