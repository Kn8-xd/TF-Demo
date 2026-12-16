"""Detect laptop GPU via nvidia-smi. Returns dict, never crashes.
Cached 2s (audit speed): fit polling used to spawn nvidia-smi on
every call; free VRAM moves slowly, name/total do not move at all."""
import subprocess
import threading
import time

_cache = {"at": 0.0, "value": None}
_cache_lock = threading.Lock()


def detect_gpu():
    with _cache_lock:
        now = time.time()
        if _cache["value"] is not None and (now - _cache["at"]) < 2.0:
            return dict(_cache["value"])
    value = _detect_gpu_uncached()
    with _cache_lock:
        _cache["at"] = time.time()
        _cache["value"] = value
    return dict(value)

def _detect_gpu_uncached():
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return {"gpu_available": False, "gpu_name": None, "gpu_vram_total_gb": None, "gpu_vram_free_gb": None, "reason": "nvidia-smi not found - no NVIDIA GPU or driver missing"}
    if r.returncode != 0 or not r.stdout.strip():
        return {"gpu_available": False, "gpu_name": None, "gpu_vram_total_gb": None, "gpu_vram_free_gb": None, "reason": "nvidia-smi failed: " + (r.stderr.strip() or "unknown")}
    parts = [p.strip() for p in r.stdout.strip().splitlines()[0].split(",")]  # first GPU only
    try:
        name = parts[0]
        total = round(float(parts[1]) / 1024, 2)
        free = round(float(parts[2]) / 1024, 2)
    except Exception:
        return {"gpu_available": False, "gpu_name": None, "gpu_vram_total_gb": None, "gpu_vram_free_gb": None, "reason": "nvidia-smi output unparsable: " + r.stdout.strip()}
    return {"gpu_available": True, "gpu_name": name, "gpu_vram_total_gb": total, "gpu_vram_free_gb": free, "reason": ""}

if __name__ == "__main__":
    import json
    print(json.dumps(detect_gpu(), indent=2))