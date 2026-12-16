"""Planner calibration: per-(model, transport) cache and bounded [0.9, 1.15] factor.

Records raw predicted (GGUF tensor MiB) vs actual phone weight RAM per split
run, then applies the clamped median correction factor once >= 3 runs exist
for that exact (model, transport). Shell VmRSS and agent proof_delta_kb never mix.
"""
import json
import math
import os
import statistics
import threading
import time
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / ".tetherflow-calibration.json"
PHONE_CACHE_PATH = Path(__file__).resolve().parent.parent / ".tetherflow-phone-cache.json"
_CAL_LOCK = threading.Lock()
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


def resolve_transport(config, serial=None, pref=None, phone_cache_path=None):
    """Resolve effective phone transport ('shell' or 'agent') without side effects.
    Matches auto precedence: explicit pref/config wins, else blocked shell in
    .tetherflow-phone-cache.json picks 'agent', else 'shell'."""
    p = (pref or (config.get("phone", {}) if isinstance(config, dict) else {}).get("transport") or "auto").lower()
    if p in TRANSPORTS:
        return p
    if serial:
        try:
            cp = Path(phone_cache_path) if phone_cache_path is not None else PHONE_CACHE_PATH
            if cp.exists():
                cache = json.loads(cp.read_text(encoding="utf-8"))
                entry = cache.get(serial) if isinstance(cache, dict) else None
                if isinstance(entry, dict) and entry.get("shell_bind") == "blocked":
                    return "agent"
        except Exception:
            pass
    return "shell"


def predict_phone_mb(model_path, phone_layers, total_layers=None, fallback_bytes=None, per_layer_gb=None):
    """Predict raw (uncalibrated) phone weight RAM in MB (MiB) from GGUF per-layer
    tensors. Falls back to file_size / total_layers when tensor metadata is absent."""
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
    """Record one verified split run (raw predicted_mb vs actual_mb).
    Never mixes shell and agent measurements."""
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
        with _CAL_LOCK:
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
            tmp = p.with_name(p.name + "." + str(os.getpid()) + "." + str(threading.get_ident()) + ".tmp")
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.replace(tmp, p)
        return True
    except Exception:
        return False


def calibration_status(model_name, transport, path=None, _data=None):
    """Return calibration summary and bounded [0.9, 1.15] factor for (model_name, transport).
    Applies only when >= MIN_RUNS (3) valid runs exist; otherwise factor=1.0, applied=False."""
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
        "mode": "no_data",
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
        applied = True
        mode = "active"
    else:
        factor = 1.0
        clamped = False
        applied = False
        mode = "insufficient_data"
    last = entries[-1]
    base.update({
        "samples": len(entries),
        "ready": ready,
        "raw_factor": raw,
        "factor": factor,
        "clamped": clamped,
        "applied": applied,
        "mode": mode,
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
    """One concise plain-English phrase describing one (model, transport) state."""
    tag = "[" + str(st["transport"]) + "]"
    n = st["samples"]
    need = st["min_runs"]
    if n == 0:
        return tag + " 0/" + str(need) + " runs (no data; factor 1.0x)"
    raw_txt = "raw " + str(st["raw_factor"]) + "x"
    if not st["ready"]:
        return tag + " " + str(n) + "/" + str(need) + " runs (" + raw_txt + ", needs >=" + str(need) + "; factor 1.0x)"
    clamp_txt = ", clamped [" + str(FACTOR_MIN) + ", " + str(FACTOR_MAX) + "]" if st["clamped"] else ""
    return (tag + " " + str(n) + " runs (" + raw_txt + clamp_txt +
            " -> applied " + str(st["factor"]) + "x)")
