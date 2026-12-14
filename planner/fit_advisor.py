"""Fit advisor: GGUF + probe + GPU + split, prints SplitPlan."""
import os, sys, json, time
from pathlib import Path
from config_loader import load_config
from planner.gguf_reader import read_gguf_info
from planner.device_probe import probe_laptop, probe_phone
from planner.gpu_detect import detect_gpu
from planner.split import plan_split
from contracts.models import DeviceStatus

def _mock_devices():
    now = int(time.time())
    laptop = DeviceStatus(device_id="laptop", type="laptop", model="mock", os="mock",
        total_ram_gb=15.65, free_ram_gb=11.1, usable_ram_gb=9.6,
        cpu="mock", cpu_cores=8, temperature_c=None, battery_pct=None, charging=None,
        connection="connected", transport="mock", last_seen_unix=now,
        warnings=[], gpu_name="NVIDIA GeForce RTX 4050 Laptop GPU", gpu_vram_total_gb=6.0, gpu_vram_free_gb=5.78, gpu_available=True)
    phone = DeviceStatus(device_id="mock-phone", type="phone", model="mock", os="mock",
        total_ram_gb=7.34, free_ram_gb=4.57, usable_ram_gb=3.57,
        cpu="mock", cpu_cores=6, temperature_c=None, battery_pct=None, charging=None,
        connection="connected", transport="mock", last_seen_unix=now,
        warnings=[])
    gpu = {"gpu_available": True, "gpu_name": "NVIDIA GeForce RTX 4050 Laptop GPU", "gpu_vram_total_gb": 6.0, "gpu_vram_free_gb": 5.78}
    return laptop, phone, gpu

def fit_model(model_path, ctx=None, cpu_only=False):
    # Repo-anchored (audit I2): relative load died when uvicorn was
    # launched from another directory, while doctor still passed.
    cfg = load_config(str(Path(__file__).resolve().parents[1] / "tetherflow.toml"))
    ctx = int(ctx or cfg["planner"].get("context_length", 2048))
    info = read_gguf_info(model_path)
    if os.environ.get("TETHERFLOW_MOCK") in ("1", "2"):  # hermetic fast mock
        laptop, phone, gpu = _mock_devices()
    else:
        laptop = probe_laptop(cfg)
        try:
            phone = probe_phone(cfg)
        except Exception as e:
            phone = None
            print(f"phone probe failed, continuing laptop-only: {e}")
        gpu = detect_gpu()
        if gpu.get("gpu_available"):
            laptop.gpu_available = True
            laptop.gpu_name = gpu.get("gpu_name")
            laptop.gpu_vram_total_gb = gpu.get("gpu_vram_total_gb")
            laptop.gpu_vram_free_gb = gpu.get("gpu_vram_free_gb")
    if cpu_only:
        gpu = {"gpu_available": False, "gpu_name": None, "gpu_vram_total_gb": None, "gpu_vram_free_gb": None}
        laptop.gpu_available = False
        laptop.gpu_name = None
        laptop.gpu_vram_total_gb = None
        laptop.gpu_vram_free_gb = None
    plan = plan_split(info, laptop, phone, gpu, cfg, ctx=ctx)
    return plan

if __name__ == "__main__":
    path = sys.argv[1]
    ctx = 2048
    if "--ctx" in sys.argv:
        ctx = int(sys.argv[sys.argv.index("--ctx") + 1])
    plan = fit_model(path, ctx=ctx)
    print(json.dumps(plan.model_dump(), indent=2))
    print(f"FIT: {plan.fit} - {plan.reason}")