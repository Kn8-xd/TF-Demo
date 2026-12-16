"""Fit advisor: GGUF + probe + GPU + split, prints SplitPlan."""
import os, sys, json, time
from pathlib import Path
from config_loader import load_config
from planner.gguf_reader import read_gguf_info
from planner.device_probe import probe_laptop, probe_phone
from planner.gpu_detect import detect_gpu
from planner.split import plan_split
from planner.calibration import calibration_status, resolve_transport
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

from concurrent.futures import ThreadPoolExecutor

def fit_model(model_path, ctx=None, cpu_only=False, reserve_vram_gb=0.0, transport=None, calibration_path=None, no_phone=False):
    # Repo-anchored (audit I2): relative load died when uvicorn was
    # launched from another directory, while doctor still passed.
    cfg = load_config(str(Path(__file__).resolve().parents[1] / "tetherflow.toml"))
    ctx = int(ctx or cfg["planner"].get("context_length", 2048))
    mock = os.environ.get("TETHERFLOW_MOCK") in ("1", "2")
    try:
        info = read_gguf_info(model_path)
    except (FileNotFoundError, ValueError):
        if not mock:
            raise
        # Hermetic mock (Batch H): no model file needed. Known shapes
        # by name token; default is the 3B shape.
        name = Path(model_path).name
        shapes = {"14B": (8.5, 48, 5120, 40, 8), "7B": (4.68, 28, 3584, 28, 4),
                  "3B": (1.797, 36, 2048, 16, 2)}
        size_gb, layers, emb, heads, kv = next(
            (v for k, v in shapes.items() if k in name), shapes["3B"])
        info = {"path": str(model_path), "file_size_gb": size_gb,
                "file_size_bytes": int(size_gb * 1024 ** 3),
                "architecture": "qwen2", "block_count": layers,
                "embedding_length": emb, "context_length": 32768,
                "feed_forward_length": 11008, "head_count": heads,
                "head_count_kv": kv, "file_type": 15}
    need_phone = not (cpu_only or no_phone)
    need_gpu = not cpu_only
    if mock:  # hermetic fast mock
        laptop, phone, gpu = _mock_devices()
        if not need_phone:
            phone = None
    else:
        laptop = probe_laptop(cfg)
        phone = None
        gpu = {"gpu_available": False, "gpu_name": None, "gpu_vram_total_gb": None, "gpu_vram_free_gb": None}

        def _get_phone():
            try:
                return probe_phone(cfg)
            except Exception as e:
                print(f"phone probe failed, continuing laptop-only: {e}")
                return None

        if need_phone and need_gpu:
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_phone = pool.submit(_get_phone)
                f_gpu = pool.submit(detect_gpu)
                phone = f_phone.result()
                gpu = f_gpu.result()
        elif need_phone:
            phone = _get_phone()
        elif need_gpu:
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
    cal_status = None
    if need_phone:
        resolved_t = resolve_transport(cfg, serial=phone.device_id if phone else None, pref=transport)
        cal_status = calibration_status(Path(model_path).name, resolved_t, path=calibration_path)
    plan = plan_split(info, laptop, phone, gpu, cfg, ctx=ctx, reserve_vram_gb=reserve_vram_gb, calibration=cal_status)
    return plan

if __name__ == "__main__":
    path = sys.argv[1]
    ctx = 2048
    if "--ctx" in sys.argv:
        ctx = int(sys.argv[sys.argv.index("--ctx") + 1])
    plan = fit_model(path, ctx=ctx)
    print(json.dumps(plan.model_dump(), indent=2))
    print(f"FIT: {plan.fit} - {plan.reason}")