"""Module 2 exit tests: fit verdicts + split invariants, mock devices only."""
import sys, json, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config_loader import load_config
from contracts.models import DeviceStatus
from planner.split import plan_split
from planner.gguf_reader import read_gguf_info
import time

def _dev(device_id, dtype, free, usable, total=15.65):
    return DeviceStatus(device_id=device_id, type=dtype, model="mock", os="mock",
        total_ram_gb=total, free_ram_gb=free, usable_ram_gb=usable,
        cpu="mock", cpu_cores=8, temperature_c=None, battery_pct=None, charging=None,
        connection="connected", transport="adb", last_seen_unix=int(time.time()),
        warnings=[], gpu_name=None, gpu_vram_total_gb=None, gpu_vram_free_gb=None, gpu_available=False)

def _info(path, size_gb, layers, emb, heads, kv_heads):
    return {"path": path, "file_size_gb": size_gb, "file_size_bytes": int(size_gb*1024**3),
        "architecture": "qwen2", "block_count": layers, "embedding_length": emb,
        "context_length": 32768, "feed_forward_length": 11008,
        "head_count": heads, "head_count_kv": kv_heads, "file_type": 15}

def _check_invariants(plan):
    assert plan.assignments, "assignments empty"
    assert sum(a.layer_count for a in plan.assignments) == plan.total_layers, "layer sum != total"
    start = 0
    for a in plan.assignments:
        assert a.layer_start == start, f"gap at {a.layer_start} expected {start}"
        assert a.layer_end == a.layer_start + a.layer_count - 1, "layer_end wrong"
        start = a.layer_end + 1
    s = sum(a.est_ram_gb for a in plan.assignments) + plan.context_gb
    assert abs(s - plan.total_est_gb) <= 0.6, f"total_est mismatch: {s} vs {plan.total_est_gb}"

cfg = load_config()
gpu = {"gpu_available": True, "gpu_name": "NVIDIA GeForce RTX 4050 Laptop GPU", "gpu_vram_total_gb": 6.0, "gpu_vram_free_gb": 5.78}
lap_now = _dev("laptop", "laptop", 6.8, 5.3)
phone_now = _dev("MOCKPHONE01", "phone", 4.33, 3.33, total=7.34)
lap_high = _dev("laptop", "laptop", 8.5, 7.0)
phone_high = _dev("MOCKPHONE01", "phone", 4.57, 3.57, total=7.34)

checks = []
def check(name, fn):
    try:
        fn(); checks.append((name, True, "")); print(f"PASS: {name}")
    except Exception as e:
        checks.append((name, False, str(e))); print(f"FAIL: {name}: {e}")

def t_3b():
    p = plan_split(_info("models/Qwen2.5-3B-Instruct-Q4_K_M.gguf", 1.797, 36, 2048, 16, 2), lap_now, phone_now, gpu, cfg, ctx=2048)
    assert p.fit == "fits_laptop", p.fit
    assert p.assignments[0].compute == "gpu"
    _check_invariants(p)
def t_7b():
    p = plan_split(_info("models/Qwen2.5-7B-Instruct-Q4_K_M.gguf", 4.68, 28, 3584, 28, 4), lap_now, phone_now, gpu, cfg, ctx=2048)
    assert p.fit == "fits_laptop", p.fit
    _check_invariants(p)
def t_14b_now():
    # Batch A + audit2 C4 planner: GPU weights live in VRAM, RAM only
    # holds CPU layers + KV. At current RAM the 14B fits the laptop
    # alone on paper; execution still forces phone layers for the demo.
    p = plan_split(_info("models/Qwen2.5-14B-Instruct-Q4_K_M.gguf", 8.5, 48, 5120, 40, 8), lap_now, phone_now, gpu, cfg, ctx=2048)
    assert p.fit in ("fits_laptop", "fits_split"), p.fit
    phone_layers = sum(a.layer_count for a in p.assignments if a.compute == "phone")
    assert 0 <= phone_layers <= 24, "phone cap broken: " + str(phone_layers)
    _check_invariants(p)
def t_14b_low():
    lap_low = _dev("laptop", "laptop", 2.5, 1.0)
    phone_low = _dev("MOCKPHONE01", "phone", 2.0, 1.0, total=7.34)
    p = plan_split(_info("models/Qwen2.5-14B-Instruct-Q4_K_M.gguf", 8.5, 48, 5120, 40, 8), lap_low, phone_low, gpu, cfg, ctx=2048)
    assert p.fit == "does_not_fit", p.fit
    _check_invariants(p)
def t_14b_high():
    p = plan_split(_info("models/Qwen2.5-14B-Instruct-Q4_K_M.gguf", 8.5, 48, 5120, 40, 8), lap_high, phone_high, gpu, cfg, ctx=2048)
    assert p.fit in ("fits_split", "fits_laptop"), p.fit
    phone_layers = sum(a.layer_count for a in p.assignments if a.compute == "phone")
    assert phone_layers <= 24, "phone cap broken"
    _check_invariants(p)
def t_70b():
    p = plan_split(_info("models/Qwen2.5-72B-Instruct-Q4_K_M.gguf", 40.0, 80, 8192, 64, 8), lap_high, phone_high, gpu, cfg, ctx=2048)
    assert p.fit == "does_not_fit", p.fit
    _check_invariants(p)
def t_bad_file():
    try:
        read_gguf_info("models/does-not-exist.gguf")
        raise AssertionError("should have raised")
    except FileNotFoundError as e:
        assert "TF-PLAN-001" in str(e)
    with tempfile.NamedTemporaryFile(suffix=".gguf", delete=False) as f:
        f.write(b"NOTGGUF1234"); bad = f.name
    try:
        read_gguf_info(bad)
        raise AssertionError("should have raised")
    except ValueError as e:
        assert "TF-PLAN-002" in str(e)

check("3B fits_laptop GPU", t_3b)
check("7B fits_laptop", t_7b)
check("14B fits at current RAM (C4 planner)", t_14b_now)
check("14B does_not_fit at low RAM", t_14b_low)
check("14B fits at high RAM, phone capped", t_14b_high)
check("70B does_not_fit", t_70b)
check("bad file fail-fast TF-PLAN-001/002", t_bad_file)
print(f"{sum(1 for _, ok, _ in checks if ok)}/{len(checks)} checks PASS")
if any(not ok for _, ok, _ in checks):
    sys.exit(1)