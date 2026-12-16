"""3-way split planner: GPU first, then laptop CPU, then phone. Memory-only v1.2, per-tensor sizes."""
import time
from pathlib import Path
from contracts.models import SplitPlan, SplitAssignment

def _kv_gb(info, ctx):
    layers = int(info["block_count"])
    emb = int(info["embedding_length"] or 0)
    kv_heads = int(info.get("head_count_kv") or 2)
    head_count = int(info.get("head_count") or 16)
    head_dim = emb // head_count if head_count else 128
    per_token = 2 * layers * kv_heads * head_dim * 1
    return round(per_token * int(ctx) / 1024**3, 3)

def _validate_planner_config(config, ctx):
    planner = config.get("planner", {}) if isinstance(config, dict) else {}
    pct = float(planner.get("max_phone_share_pct", 50))
    if not 0 <= pct <= 100:
        raise ValueError(f"TF-CONFIG-002: max_phone_share_pct must be 0-100, got {pct}. Fix tetherflow.toml [planner] max_phone_share_pct.")
    headroom = float(planner.get("gpu_headroom_gb", 1.0))
    if headroom < 0:
        raise ValueError(f"TF-CONFIG-003: gpu_headroom_gb must be >= 0, got {headroom}. Fix tetherflow.toml [planner] gpu_headroom_gb.")
    if int(ctx) <= 0:
        raise ValueError(f"TF-CONFIG-004: context_length must be > 0, got {ctx}. Fix tetherflow.toml [planner] context_length or --ctx.")

def _layer_gbs(info):
    total = int(info["block_count"])
    gbs = info.get("per_layer_gb")
    if isinstance(gbs, list) and len(gbs) == total and all(isinstance(x, (int, float)) and x > 0 for x in gbs):
        return [float(x) for x in gbs]
    avg = float(info["file_size_gb"]) / total if total else 0.0
    return [avg] * total

def _range_gb(gbs, start, end):
    if end < start:
        return 0.0
    return round(sum(gbs[start:end+1]), 3)

def _layers_for_budget(gbs, start, budget):
    n = 0
    used = 0.0
    for i in range(start, len(gbs)):
        if used + gbs[i] > budget:
            break
        used += gbs[i]
        n += 1
    return n

def _scale_phone_gb(raw_gb, factor):
    if factor == 1.0 or raw_gb <= 0.0:
        return round(raw_gb, 2)
    return round(raw_gb * factor, 2)


def _calibration_factor(calibration):
    if not isinstance(calibration, dict):
        return 1.0, None
    meta = dict(calibration) if (calibration.get("applied") or calibration.get("samples", 0) > 0) else None
    raw_f = calibration.get("factor", 1.0)
    if calibration.get("applied") and isinstance(raw_f, (int, float)) and not isinstance(raw_f, bool):
        return max(0.9, min(1.15, float(raw_f))), meta
    return 1.0, meta


def plan_split(info, laptop, phone, gpu, config, ctx=2048, reserve_vram_gb=0.0, calibration=None):
    total_layers = int(info["block_count"])
    _validate_planner_config(config, ctx)
    model_gb = float(info["file_size_gb"])
    gbs = _layer_gbs(info)
    overhead = float(info.get("overhead_gb") or 0.0)
    ctx_gb = _kv_gb(info, ctx)
    total_est = round(model_gb + ctx_gb, 3)
    phone_factor, cal_meta = _calibration_factor(calibration)
    max_phone_pct = float(config["planner"].get("max_phone_share_pct", 50))
    max_phone_layers = int(total_layers * max_phone_pct / 100)
    gpu_headroom = float(config["planner"].get("gpu_headroom_gb", 1.0))
    # Speculative decoding: draft weights+KV live in VRAM next to the
    # target's GPU layers, so reserve that space before counting how
    # many target layers fit. Honest trade: fewer GPU layers, more CPU.
    reserve_vram_gb = max(0.0, float(reserve_vram_gb or 0.0))
    gpu_headroom += reserve_vram_gb
    laptop_usable = float(laptop.usable_ram_gb)
    phone_usable = float(phone.usable_ram_gb) if phone else 0.0
    gpu_free = float((gpu or {}).get("gpu_vram_free_gb") or 0.0) if gpu and gpu.get("gpu_available") else 0.0
    gpu_name = (gpu or {}).get("gpu_name")
    warnings = []
    if info.get("per_layer_source") == "average":
        warnings.append("Per-layer sizes estimated from average - GGUF tensors unavailable.")
    # GPU layers: how many real layers from 0 fit in usable VRAM, overhead included on first device
    gpu_layers = 0
    if gpu_free > 0:
        usable_vram = max(0.0, gpu_free - gpu_headroom)
        gpu_layers = _layers_for_budget(gbs, 0, max(0.0, usable_vram - overhead))
        gpu_layers = min(total_layers, gpu_layers)
    remaining = total_layers - gpu_layers
    # RAM only holds CPU layers + KV; GPU weights live in VRAM. When no layers
    # fit on GPU, non-layer overhead tensors (embed/output head) also live in
    # laptop RAM — omitting them underestimates 8GB no-GPU laptops by up to 1GB.
    cpu_overhead = overhead if gpu_layers == 0 else 0.0
    cpu_ram_need = (_range_gb(gbs, gpu_layers, total_layers - 1) if remaining else 0.0) + cpu_overhead + ctx_gb
    if cpu_ram_need <= laptop_usable or (gpu_layers == total_layers):
        fit = "fits_laptop"
        if gpu_layers == total_layers:
            assignments = [SplitAssignment(device="laptop", device_id="laptop", layer_start=0, layer_end=total_layers-1, layer_count=total_layers, est_ram_gb=round(_range_gb(gbs, 0, total_layers-1) + overhead, 2), compute="gpu")]
            reason = f"Fits on laptop GPU ({gpu_name}, {gpu_free}GB VRAM free) - all {total_layers} layers on GPU."
        elif gpu_layers > 0:
            cpu_layers = total_layers - gpu_layers
            assignments = [
                SplitAssignment(device="laptop", device_id="laptop", layer_start=0, layer_end=gpu_layers-1, layer_count=gpu_layers, est_ram_gb=round(_range_gb(gbs, 0, gpu_layers-1) + overhead, 2), compute="gpu"),
                SplitAssignment(device="laptop", device_id="laptop", layer_start=gpu_layers, layer_end=total_layers-1, layer_count=cpu_layers, est_ram_gb=round(_range_gb(gbs, gpu_layers, total_layers-1), 2), compute="cpu"),
            ]
            reason = f"Fits on laptop alone: GPU {gpu_layers} layers + CPU {cpu_layers} layers. Needs {total_est}GB, laptop usable {laptop_usable}GB, VRAM free {gpu_free}GB."
            if reserve_vram_gb:
                reason += f" Spec reserve {reserve_vram_gb}GB VRAM held for the draft model."
        else:
            assignments = [SplitAssignment(device="laptop", device_id="laptop", layer_start=0, layer_end=total_layers-1, layer_count=total_layers, est_ram_gb=round(_range_gb(gbs, 0, total_layers-1) + overhead, 2), compute="cpu")]
            reason = f"Fits on laptop alone: needs {total_est}GB, laptop usable {laptop_usable}GB."
        return SplitPlan(model_name=Path(info["path"]).name, model_path=str(info["path"]), model_size_gb=model_gb, total_layers=total_layers, hidden_size=int(info["embedding_length"] or 0), fit=fit, assignments=assignments, context_gb=ctx_gb, total_est_gb=total_est, reason=reason, warnings=warnings, calibration=cal_meta, created_at_unix=int(time.time()))
    # Pooled capacity credits usable VRAM: GPU-resident weights do not
    # also need RAM residency. Without this the gate double-counted GPU
    # layers and rejected splits that physically fit (audit 2026-12-14).
    # Per-device overflow checks below remain the real guard.
    usable_vram = max(0.0, gpu_free - gpu_headroom)
    pooled = laptop_usable + phone_usable + usable_vram
    non_phone_overflow = max(0.0, total_est - laptop_usable - usable_vram)
    if phone is None or non_phone_overflow * phone_factor > phone_usable:
        fit = "does_not_fit"
        cal_note = f" (phone calibrated {phone_factor}x)" if (phone is not None and phone_factor != 1.0) else ""
        if phone is None:
            reason = (f"Does not fit on laptop alone: needs {round(cpu_ram_need, 2)}GB laptop RAM "
                      f"(usable {laptop_usable}GB), and no phone is connected.")
        else:
            reason = f"Does not fit pooled: needs {total_est}GB{cal_note}, pooled usable {round(pooled,2)}GB (laptop {laptop_usable} + phone {phone_usable}). Try smaller model, Q3 quant, ctx 2048, or close apps to free RAM."
        phone_layers = 0 if phone is None else min(remaining, max_phone_layers)
        laptop_layers = remaining - phone_layers
        assignments = _build_assignments(total_layers, gpu_layers, laptop_layers, phone_layers, gbs, overhead, laptop, phone, phone_factor=phone_factor)
        raw_phone_gb = _range_gb(gbs, gpu_layers + laptop_layers, total_layers - 1) if phone_layers > 0 else 0.0
        cal_phone_gb = _scale_phone_gb(raw_phone_gb, phone_factor) if phone_layers > 0 else 0.0
        adj_total = round(total_est + (cal_phone_gb - raw_phone_gb), 3) if (phone_layers > 0 and phone_factor != 1.0) else total_est
        return SplitPlan(model_name=Path(info["path"]).name, model_path=str(info["path"]), model_size_gb=model_gb, total_layers=total_layers, hidden_size=int(info["embedding_length"] or 0), fit=fit, assignments=assignments, context_gb=ctx_gb, total_est_gb=adj_total, reason=reason, warnings=warnings + ["Plan shown is unsafe - do not run it."], calibration=cal_meta, created_at_unix=int(time.time()))
    # Minimum phone layers (audit 2026-12-14): phone compute is the
    # bottleneck and every phone layer crosses USB at load, so the phone
    # takes only what the laptop cannot hold (CPU weights + KV), up to
    # the share cap. The old RAM-share split gave the phone far more.
    phone_layers = 0
    laptop_layers = remaining
    if phone is not None:
        while (laptop_layers > 0 and phone_layers < max_phone_layers
               and _range_gb(gbs, gpu_layers, gpu_layers + laptop_layers - 1) + cpu_overhead + ctx_gb > laptop_usable):
            phone_layers += 1
            laptop_layers -= 1
    gpu_gb = round(_range_gb(gbs, 0, gpu_layers-1) + overhead, 2) if gpu_layers > 0 else 0.0
    cpu_gb = round(_range_gb(gbs, gpu_layers, gpu_layers + laptop_layers - 1) + cpu_overhead, 2) if laptop_layers > 0 else 0.0
    raw_phone_gb = _range_gb(gbs, gpu_layers + laptop_layers, total_layers-1) if phone_layers > 0 else 0.0
    phone_gb = _scale_phone_gb(raw_phone_gb, phone_factor) if phone_layers > 0 else 0.0
    adj_total = round(total_est + (phone_gb - raw_phone_gb), 3) if (phone_layers > 0 and phone_factor != 1.0) else total_est
    overflow = None
    if cpu_gb + ctx_gb > laptop_usable + 0.05:
        overflow = f"laptop CPU needs {cpu_gb}GB but usable is {laptop_usable}GB"
    elif phone_gb > phone_usable + 0.05:
        cal_txt = f" (calibrated {phone_factor}x)" if phone_factor != 1.0 else ""
        overflow = f"phone needs {phone_gb}GB{cal_txt} but usable is {phone_usable}GB"
    elif gpu_gb > usable_vram + 0.05 and gpu_layers > 0:
        overflow = f"GPU needs {gpu_gb}GB but usable VRAM is {round(usable_vram,2)}GB"
    if overflow:
        assignments = _build_assignments(total_layers, gpu_layers, laptop_layers, phone_layers, gbs, overhead, laptop, phone, phone_factor=phone_factor)
        return SplitPlan(model_name=Path(info["path"]).name, model_path=str(info["path"]), model_size_gb=model_gb, total_layers=total_layers, hidden_size=int(info["embedding_length"] or 0), fit="does_not_fit", assignments=assignments, context_gb=ctx_gb, total_est_gb=adj_total, reason=f"Does not fit pooled: {overflow}. Try smaller model, Q3 quant, or close apps.", warnings=warnings + ["Plan shown is unsafe - do not run it."], calibration=cal_meta, created_at_unix=int(time.time()))
    warnings.append("Pooled speed is bottlenecked by the slowest device (phone) - expect slower tok/s than GPU-only.")
    assignments = _build_assignments(total_layers, gpu_layers, laptop_layers, phone_layers, gbs, overhead, laptop, phone, phone_factor=phone_factor)
    reason = f"Fits split: GPU {gpu_layers} layers, laptop CPU {laptop_layers} layers, phone {phone_layers} layers. Needs {adj_total}GB, pooled usable {round(pooled,2)}GB."
    if phone_layers > 0 and phone_factor != 1.0:
        t_lbl = cal_meta.get("transport", "phone") if cal_meta else "phone"
        reason += f" Calibration [{t_lbl}] {phone_factor}x (phone {round(raw_phone_gb,2)}GB -> {phone_gb}GB)."
    if reserve_vram_gb:
        reason += f" Spec reserve {reserve_vram_gb}GB VRAM held for the draft model."
    return SplitPlan(model_name=Path(info["path"]).name, model_path=str(info["path"]), model_size_gb=model_gb, total_layers=total_layers, hidden_size=int(info["embedding_length"] or 0), fit="fits_split", assignments=assignments, context_gb=ctx_gb, total_est_gb=adj_total, reason=reason, warnings=warnings, calibration=cal_meta, created_at_unix=int(time.time()))

def _build_assignments(total_layers, gpu_layers, laptop_layers, phone_layers, gbs, overhead, laptop, phone, phone_factor=1.0):
    out = []
    start = 0
    if gpu_layers > 0:
        out.append(SplitAssignment(device="laptop", device_id="laptop", layer_start=start, layer_end=start+gpu_layers-1, layer_count=gpu_layers, est_ram_gb=round(_range_gb(gbs, start, start+gpu_layers-1) + overhead, 2), compute="gpu"))
        start += gpu_layers
    if laptop_layers > 0:
        cpu_extra = overhead if gpu_layers == 0 else 0.0
        out.append(SplitAssignment(device="laptop", device_id="laptop", layer_start=start, layer_end=start+laptop_layers-1, layer_count=laptop_layers, est_ram_gb=round(_range_gb(gbs, start, start+laptop_layers-1) + cpu_extra, 2), compute="cpu"))
        start += laptop_layers
    if phone_layers > 0 and phone is not None:
        ph_ram = _scale_phone_gb(_range_gb(gbs, start, start+phone_layers-1), phone_factor)
        out.append(SplitAssignment(device="phone", device_id=phone.device_id, layer_start=start, layer_end=start+phone_layers-1, layer_count=phone_layers, est_ram_gb=ph_ram, compute="phone"))
        start += phone_layers
    return out