"""Planner calibration (Phase A: observe-only cache + factor preview).

Records predicted vs actual phone weight RAM per split run so Phase B can later
apply a bounded per-(model, transport) correction factor. Phase A only records
and reports what factor *would* apply — it never alters split decisions.

Shell RSS (`VmRSS`) and companion agent (`proof_delta_kb`) measure different
things and are strictly isolated under separate keys per model.
"""
import json
import math
import statistics
import time
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / ".tetherflow-calibration.json"
MIN_RUNS = 3
FACTOR_MIN = 0.9
FACTOR_MAX = 1.15
MAX_ENTRIES = 20
TRANSPORTS = ("shell", "agent")


def _cache_path(path=None):
    return Path(path) if path is not None else DEFAULT_PATH


def _pos_num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if (math.isfinite(f) and f > 0.0) else None


def _valid_entry(entry):
    if not isinstance(entry, dict):
        return None
    layers = entry.get("phone_layers")
    if isinstance(layers, bool) or not isinstance(layers, int) or layers <= 0:
        return None
    pred = _pos_num(entry.get("predicted_mb"))
    act = _pos_num(entry.get("actual_mb"))
    if pred is None or act is None:
        return None
    return {
        "model": str(entry.get("model", "")),
        "transport": str(entry.get("transport", "")),
        "phone_layers": layers,
        "predicted_mb": pred,
        "actual_mb": act,
        "at": str(entry.get("at", "")),
    }


def load_calibration(path=None):
    """Load cache {model: {transport: [entries]}}. Returns {} if missing or corrupt."""
    try:
        p = _cache_path(path)
        if not p.exists():
            return {}
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _entries_for(data, model_name, transport):
    by_model = data.get(model_name)
    if not isinstance(by_model, dict):
        return []
    raw_list = by_model.get(transport)
    if not isinstance(raw_list, list):
        return []
    out = []
    for item in raw_list:
        clean = _valid_entry(item)
        if clean is not None:
            out.append(clean)
    return out


def predict_phone_mb(model_path, phone_layers, total_layers=None, fallback_bytes=None, per_layer_gb=None):
    """Predict phone weight RAM in MB (MiB) from GGUF per-layer tensors.
    Falls back to file_size / total_layers when GGUF tensor metadata is absent."""
    n = int(phone_layers or 0)
    if n <= 0:
        return 0.0
    gbs = per_layer_gb
    if gbs is None and model_path:
        try:
            from planner.gguf_reader import read_gguf_info
            info = read_gguf_info(str(model_path))
            gbs = info.get("per_layer_gb")
            if total_layers is None:
                total_layers = info.get("block_count")
        except Exception:
            gbs = None
    if isinstance(gbs, list) and len(gbs) >= n and all(_pos_num(x) is not None for x in gbs[-n:]):
        return round(sum(float(x) for x in gbs[-n:]) * 1024.0, 1)
    if fallback_bytes and total_layers and int(total_layers) > 0:
        return round((float(fallback_bytes) / int(total_layers) * n) / (1024.0 ** 2), 1)
    return 0.0


def record_run(model_name, transport, phone_layers, predicted_mb, actual_mb, path=None):
    """Record one verified split run. Never mixes shell and agent measurements."""
    if not model_name or transport not in TRANSPORTS:
        return False
    if isinstance(phone_layers, bool):
        return False
    try:
        layers = int(phone_layers)
    except (TypeError, ValueError):
        return False
    pred = _pos_num(predicted_mb)
    act = _pos_num(actual_mb)
    if layers <= 0 or pred is None or act is None:
        return False
    entry = {
        "model": str(model_name),
        "transport": transport,
        "phone_layers": layers,
        "predicted_mb": round(pred, 1),
        "actual_mb": round(act, 1),
        "ratio": round(act / pred, 4),
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        p = _cache_path(path)
        data = load_calibration(p)
        valid = _entries_for(data, model_name, transport)
        valid.append(entry)
        by_model = data.get(model_name)
        if not isinstance(by_model, dict):
            by_model = {}
        # Preserve only sanitized lists on write so corrupt siblings don't break structure.
        cleaned_model = {}
        for t in TRANSPORTS:
            if t == transport:
                cleaned_model[t] = valid[-MAX_ENTRIES:]
            else:
                other = _entries_for(data, model_name, t)
                if other:
                    cleaned_model[t] = other[-MAX_ENTRIES:]
        data[str(model_name)] = cleaned_model
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def calibration_status(model_name, transport, path=None, _data=None):
    """Return Phase A calibration summary and candidate Phase B factor (observe-only)."""
    base = {
        "model": model_name,
        "transport": transport,
        "samples": 0,
        "min_runs": MIN_RUNS,
        "ready": False,
        "raw_factor": None,
        "factor": 1.0,
        "clamped": False,
        "last_predicted_mb": None,
        "last_actual_mb": None,
        "applied": False,
        "mode": "observe_only",
    }
    if not model_name or transport not in TRANSPORTS:
        return base
    data = _data if isinstance(_data, dict) else load_calibration(path)
    entries = _entries_for(data, model_name, transport)
    if not entries:
        return base
    ratios = [e["actual_mb"] / e["predicted_mb"] for e in entries]
    raw = round(statistics.median(ratios), 4)
    ready = len(entries) >= MIN_RUNS
    if ready:
        bounded = max(FACTOR_MIN, min(FACTOR_MAX, raw))
        factor = round(bounded, 4)
        clamped = abs(factor - raw) > 1e-6
    else:
        factor = 1.0
        clamped = False
    last = entries[-1]
    base.update({
        "samples": len(entries),
        "ready": ready,
        "raw_factor": raw,
        "factor": factor,
        "clamped": clamped,
        "last_predicted_mb": last["predicted_mb"],
        "last_actual_mb": last["actual_mb"],
    })
    return base


def summarize_model(model_name, path=None):
    """Per-transport status dict {'shell': ..., 'agent': ...} for one model."""
    data = load_calibration(path)
    return {t: calibration_status(model_name, t, _data=data) for t in TRANSPORTS}


def summarize_all(path=None):
    """List calibration_status entries for every recorded (model, transport) pair."""
    data = load_calibration(path)
    out = []
    for model_name in sorted(k for k in data.keys() if isinstance(k, str) and k):
        for transport in TRANSPORTS:
            st = calibration_status(model_name, transport, _data=data)
            if st["samples"] > 0:
                out.append(st)
    return out


def format_entry_brief(st):
    """One concise plain-English phrase describing one (model, transport) status."""
    tag = "[" + str(st["transport"]) + "]"
    n = st["samples"]
    need = st["min_runs"]
    if n == 0:
        return tag + " 0/" + str(need) + " runs (no data; would use 1.0x)"
    raw_txt = "raw " + str(st["raw_factor"]) + "x"
    if not st["ready"]:
        return tag + " " + str(n) + "/" + str(need) + " runs (" + raw_txt + ", needs >=" + str(need) + "; would apply 1.0x)"
    clamp_txt = ", clamped [" + str(FACTOR_MIN) + ", " + str(FACTOR_MAX) + "]" if st["clamped"] else ""
    return (tag + " " + str(n) + " runs (" + raw_txt + clamp_txt +
            " -> would apply " + str(st["factor"]) + "x)")
