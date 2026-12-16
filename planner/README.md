# Planner (Module 2)

Decides whether a GGUF model fits, and how to split its layers.

Files:
- gguf_reader.py - reads model header via official gguf package. Fail-fast TF-PLAN-001 not found, TF-PLAN-002 bad magic, TF-PLAN-003 bad layer count.
- device_probe.py - laptop RAM via psutil, phone RAM via adb shell /proc/meminfo. No hardcoded models, laptop from platform, phone from getprop/nproc. TF-ADB-001 if no device.
- gpu_detect.py - nvidia-smi VRAM total/free, clean fallback if no GPU.
- split.py - 3-way split: GPU layers first, then laptop CPU, then phone capped at config max_phone_share_pct default 50 percent. KV cache Q8_0.
- calibration.py - Phase A observe-only cache (.tetherflow-calibration.json): records predicted vs actual phone MB separately for shell and agent; previews candidate factor (median ratio clamped to [0.9, 1.15] after >= 3 runs) in --dry-run, status, and doctor without changing split decisions.
- fit_advisor.py - ties it together, prints a SplitPlan.

Usage: python -m planner.fit_advisor .\models\Qwen2.5-3B-Instruct-Q4_K_M.gguf --ctx 2048

Fit verdicts:
- fits_laptop - model + KV fits laptop RAM or VRAM alone
- fits_split - fits pooled laptop + phone usable RAM
- does_not_fit - needs more than pooled, with reason + suggestion

Notes:
- Probe RAM every run, never cache it - free RAM changes (6.8GB vs 11.1GB on the same laptop).
- Pooled speed is bottlenecked by the slowest device (phone).
- Per-layer size is file_size / layers average in v1.