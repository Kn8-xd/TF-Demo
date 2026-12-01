"""Generate Module 2 fixtures from real 3B + mock 14B plans. Validates each."""
import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config
from planner.gguf_reader import read_gguf_info
from planner.fit_advisor import fit_model, _mock_devices
from planner.split import plan_split
from contracts.models import SplitPlan

out = Path("tests/fixtures")
out.mkdir(parents=True, exist_ok=True)
cfg = load_config()
info3b = read_gguf_info(r"models\Qwen2.5-3B-Instruct-Q4_K_M.gguf")
(out / "gguf_info_3b.json").write_text(json.dumps(info3b, indent=2))
print("wrote gguf_info_3b.json, per_layer_source =", info3b["per_layer_source"])
plan_gpu = fit_model(r"models\Qwen2.5-3B-Instruct-Q4_K_M.gguf", ctx=2048)
SplitPlan.model_validate(plan_gpu.model_dump())
(out / "split_plan_3b_gpu.json").write_text(json.dumps(plan_gpu.model_dump(), indent=2))
print("wrote split_plan_3b_gpu.json, fit =", plan_gpu.fit)
plan_cpu = fit_model(r"models\Qwen2.5-3B-Instruct-Q4_K_M.gguf", ctx=2048, cpu_only=True)
SplitPlan.model_validate(plan_cpu.model_dump())
(out / "split_plan_3b_cpu.json").write_text(json.dumps(plan_cpu.model_dump(), indent=2))
print("wrote split_plan_3b_cpu.json, fit =", plan_cpu.fit, "compute =", plan_cpu.assignments[0].compute)
# mock 14B split at high RAM, using mock devices + mock GGUF info
laptop, phone, gpu = _mock_devices()
laptop.usable_ram_gb = 7.0
laptop.free_ram_gb = 8.5
info14 = {"path": "models/Qwen2.5-14B-Instruct-Q4_K_M.gguf", "file_size_gb": 8.5, "file_size_bytes": int(8.5*1024**3),
    "architecture": "qwen2", "block_count": 48, "embedding_length": 5120, "context_length": 32768,
    "feed_forward_length": 11008, "head_count": 40, "head_count_kv": 8, "file_type": 15,
    "per_layer_gb": [round(8.5/48, 4)]*48, "overhead_gb": 0.0, "per_layer_source": "average"}
plan14 = plan_split(info14, laptop, phone, gpu, cfg, ctx=2048)
SplitPlan.model_validate(plan14.model_dump())
(out / "split_plan_14b_split.json").write_text(json.dumps(plan14.model_dump(), indent=2))
print("wrote split_plan_14b_split.json, fit =", plan14.fit, [(a.compute, a.layer_count) for a in plan14.assignments])
print("fixtures OK")