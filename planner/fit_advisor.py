"""Fit advisor: GGUF + probe + GPU + split, prints SplitPlan."""
import sys, json, time
from config_loader import load_config
from planner.gguf_reader import read_gguf_info
from planner.device_probe import probe_laptop, probe_phone
from planner.gpu_detect import detect_gpu
from planner.split import plan_split

def fit_model(model_path, ctx=None):
    cfg = load_config()
    ctx = int(ctx or cfg["planner"].get("context_length", 2048))
    info = read_gguf_info(model_path)
    laptop = probe_laptop(cfg)
    try:
        phone = probe_phone(cfg)
    except Exception as e:
        phone = None
        print(f"phone probe failed, continuing laptop-only: {e}")
    gpu = detect_gpu()
    # merge GPU info into laptop DeviceStatus for the plan record
    if gpu.get("gpu_available"):
        laptop.gpu_available = True
        laptop.gpu_name = gpu.get("gpu_name")
        laptop.gpu_vram_total_gb = gpu.get("gpu_vram_total_gb")
        laptop.gpu_vram_free_gb = gpu.get("gpu_vram_free_gb")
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