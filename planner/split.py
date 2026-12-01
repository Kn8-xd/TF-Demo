"""3-way split planner: GPU first, then laptop CPU, then phone. Memory-only v1."""
import time
from pathlib import Path
from contracts.models import SplitPlan, SplitAssignment

def _kv_gb(info, ctx):
    layers = int(info["block_count"])
    emb = int(info["embedding_length"] or 0)
    kv_heads = int(info.get("head_count_kv") or 2)
    head_count = int(info.get("head_count") or 16)
    head_dim = emb // head_count if head_count else 128
    # Q8_0 KV = 1 byte per element, K+V = 2
    per_token = 2 * layers * kv_heads * head_dim * 1
    return round(per_token * int(ctx) / 1024**3, 3)

def plan_split(info, laptop, phone, gpu, config, ctx=2048):
    total_layers = int(info["block_count"])
    model_gb = float(info["file_size_gb"])
    ctx_gb = _kv_gb(info, ctx)
    total_est = round(model_gb + ctx_gb, 3)
    per_layer = model_gb / total_layers if total_layers else 0
    max_phone_pct = float(config["planner"].get("max_phone_share_pct", 50))
    max_phone_layers = int(total_layers * max_phone_pct / 100)
    laptop_usable = float(laptop.usable_ram_gb)
    phone_usable = float(phone.usable_ram_gb) if phone else 0.0
    gpu_free = float((gpu or {}).get("gpu_vram_free_gb") or 0.0) if gpu and gpu.get("gpu_available") else 0.0
    gpu_name = (gpu or {}).get("gpu_name")
    warnings = []
    # GPU layers first
    gpu_layers = 0
    if gpu_free > 0 and per_layer > 0:
        gpu_layers = min(total_layers, int(gpu_free / per_layer))
        # leave 0.5GB VRAM headroom
        if gpu_layers > 0 and (gpu_layers * per_layer) > (gpu_free - 0.5):
            gpu_layers = max(0, int((gpu_free - 0.5) / per_layer))
    remaining = total_layers - gpu_layers
    # fits laptop alone? (RAM or VRAM)
    if total_est <= laptop_usable or (gpu_layers == total_layers):
        fit = "fits_laptop"
        if gpu_layers == total_layers:
            assignments = [SplitAssignment(device="laptop", device_id="laptop", layer_start=0, layer_end=total_layers-1, layer_count=total_layers, est_ram_gb=round(model_gb, 2), compute="gpu")]
            reason = f"Fits on laptop GPU ({gpu_name}, {gpu_free}GB VRAM free) - all {total_layers} layers on GPU."
        else:
            assignments = [SplitAssignment(device="laptop", device_id="laptop", layer_start=0, layer_end=total_layers-1, layer_count=total_layers, est_ram_gb=round(model_gb, 2), compute="cpu")]
            reason = f"Fits on laptop alone: needs {total_est}GB, laptop usable {laptop_usable}GB."
        return SplitPlan(model_name=Path(info["path"]).name, model_path=str(info["path"]), model_size_gb=model_gb, total_layers=total_layers, hidden_size=int(info["embedding_length"] or 0), fit=fit, assignments=assignments, context_gb=ctx_gb, total_est_gb=total_est, reason=reason, warnings=warnings, calibration=None, created_at_unix=int(time.time()))
    pooled = laptop_usable + phone_usable
    if total_est > pooled:
        fit = "does_not_fit"
        reason = f"Does not fit pooled: needs {total_est}GB, pooled usable {round(pooled,2)}GB (laptop {laptop_usable} + phone {phone_usable}). Try smaller model, Q3 quant, ctx 2048, or close apps to free RAM."
        assignments = []
        # still return empty assignments? SplitPlan requires non-empty, so make a best-effort split for display
        # instead return a split that shows the shortfall
        phone_layers = min(remaining, max_phone_layers)
        laptop_layers = remaining - phone_layers
        assignments = _build_assignments(total_layers, gpu_layers, laptop_layers, phone_layers, per_layer, laptop, phone)
        return SplitPlan(model_name=Path(info["path"]).name, model_path=str(info["path"]), model_size_gb=model_gb, total_layers=total_layers, hidden_size=int(info["embedding_length"] or 0), fit=fit, assignments=assignments, context_gb=ctx_gb, total_est_gb=total_est, reason=reason, warnings=warnings + ["Plan shown is unsafe - do not run it."], calibration=None, created_at_unix=int(time.time()))
    # fits_split: remaining layers split laptop CPU / phone by usable RAM, phone capped
    # phone share by RAM ratio, capped at max_phone_pct
    if pooled > 0:
        phone_share = phone_usable / pooled
    else:
        phone_share = 0.0
    phone_layers = min(max_phone_layers, int(round(remaining * phone_share)))
    laptop_layers = remaining - phone_layers
    # if laptop CPU cannot hold its share in RAM, shift to phone up to cap
    if laptop_layers * per_layer > laptop_usable and phone_layers < max_phone_layers:
        need_shift = int((laptop_layers * per_layer - laptop_usable) / per_layer) + 1
        shift = min(need_shift, max_phone_layers - phone_layers)
        phone_layers += shift
        laptop_layers -= shift
    warnings.append("Pooled speed is bottlenecked by the slowest device (phone) - expect slower tok/s than GPU-only.")
    assignments = _build_assignments(total_layers, gpu_layers, laptop_layers, phone_layers, per_layer, laptop, phone)
    reason = f"Fits split: GPU {gpu_layers} layers, laptop CPU {laptop_layers} layers, phone {phone_layers} layers. Needs {total_est}GB, pooled usable {round(pooled,2)}GB."
    return SplitPlan(model_name=Path(info["path"]).name, model_path=str(info["path"]), model_size_gb=model_gb, total_layers=total_layers, hidden_size=int(info["embedding_length"] or 0), fit="fits_split", assignments=assignments, context_gb=ctx_gb, total_est_gb=total_est, reason=reason, warnings=warnings, calibration=None, created_at_unix=int(time.time()))

def _build_assignments(total_layers, gpu_layers, laptop_layers, phone_layers, per_layer, laptop, phone):
    out = []
    start = 0
    if gpu_layers > 0:
        out.append(SplitAssignment(device="laptop", device_id="laptop", layer_start=start, layer_end=start+gpu_layers-1, layer_count=gpu_layers, est_ram_gb=round(gpu_layers*per_layer, 2), compute="gpu"))
        start += gpu_layers
    if laptop_layers > 0:
        out.append(SplitAssignment(device="laptop", device_id="laptop", layer_start=start, layer_end=start+laptop_layers-1, layer_count=laptop_layers, est_ram_gb=round(laptop_layers*per_layer, 2), compute="cpu"))
        start += laptop_layers
    if phone_layers > 0 and phone is not None:
        out.append(SplitAssignment(device="phone", device_id=phone.device_id, layer_start=start, layer_end=start+phone_layers-1, layer_count=phone_layers, est_ram_gb=round(phone_layers*per_layer, 2), compute="phone"))
        start += phone_layers
    return out