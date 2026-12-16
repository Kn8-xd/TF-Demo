"""Thin wrapper around official gguf package. Returns model info, no parsing.

Speed (2026-12-09): GGUFReader takes ~11.6s on the 3B (measured on the
laptop). The header is parsed once per model file and cached to
.tetherflow-ggufcache.json keyed by (resolved path, size, mtime), so later
fits read the cache (~0.01s) instead of re-parsing. The cache is only a
speedup: a miss, a corrupt cache, or a changed file just re-parses.
"""
import json
import os
import threading
from pathlib import Path
from gguf import GGUFReader

_CACHE_FILE = ".tetherflow-ggufcache.json"
_CACHE_LOCK = threading.Lock()
_PATH_LOCKS = {}


def _path_lock(key):
    with _CACHE_LOCK:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


def _cache_path():
    return Path(__file__).resolve().parent.parent / _CACHE_FILE


def _load_cache():
    try:
        p = _cache_path()
        if not p.exists():
            return {}
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_cache(cache):
    try:
        p = _cache_path()
        tmp = p.with_name(p.name + "." + str(os.getpid()) + "." + str(threading.get_ident()) + ".tmp")
        tmp.write_text(json.dumps(cache), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def _to_py(v):
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", "ignore")
    dtype = str(getattr(v, "dtype", ""))
    if "uint8" in dtype:
        try:
            return bytes(v.tolist()).decode("utf-8", "ignore")
        except Exception:
            pass
    if hasattr(v, "tolist"):
        try:
            lst = v.tolist()
            if isinstance(lst, list):
                if len(lst) > 1 and all(isinstance(x, int) and 0 <= x < 256 for x in lst):
                    try:
                        return bytes(lst).decode("utf-8", "ignore")
                    except Exception:
                        pass
                return _to_py(lst[0]) if lst else None
            return lst
        except Exception:
            pass
    if hasattr(v, "item"):
        try:
            return v.item()
        except Exception:
            pass
    return v

def _get(reader, name):
    try:
        f = reader.get_field(name)
    except Exception:
        f = reader.fields.get(name)
    if f is None:
        return None
    parts = getattr(f, "parts", None)
    if parts:
        return _to_py(parts[-1])
    return _to_py(getattr(f, "value", None))

def _per_layer_gb(reader, block_count, file_size_gb):
    """Real per-layer GB from tensor n_bytes. Falls back to average if tensors are missing."""
    try:
        layers = [0] * int(block_count)
        overhead_bytes = 0
        seen = 0
        for t in getattr(reader, "tensors", []) or []:
            name = getattr(t, "name", "") or ""
            n_bytes = int(getattr(t, "n_bytes", 0) or 0)
            if name.startswith("blk."):
                try:
                    idx = int(name.split(".")[1])
                except Exception:
                    continue
                if 0 <= idx < len(layers):
                    layers[idx] += n_bytes
                    seen += 1
            else:
                overhead_bytes += n_bytes
        if seen == 0 or any(v == 0 for v in layers):
            raise ValueError("no per-layer tensors")
        per_layer = [round(b / 1024**3, 4) for b in layers]
        overhead = round(overhead_bytes / 1024**3, 3)
        return per_layer, overhead, "tensors"
    except Exception:
        avg = round(float(file_size_gb) / int(block_count), 4) if block_count else 0.0
        return [avg] * int(block_count), 0.0, "average"

def read_gguf_info(path):
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"TF-PLAN-001: model file not found: {path}. Check the path and try again.")
    with open(p, "rb") as fh:
        magic = fh.read(4)
    if magic != b"GGUF":
        raise ValueError(f"TF-PLAN-002: not a GGUF file (bad magic): {path}. Re-download the model.")
    # Cache hit: same file (path + size + mtime) -> return the stored info.
    # The cache only ever stores a successful parse, so a hit is safe.
    key = str(p.resolve())
    # Per-path single-flight lock prevents duplicate ~11s GGUFReader parses
    # when prewarm and /api/fit hit the same uncached model concurrently.
    with _path_lock(key):
        with _CACHE_LOCK:
            try:
                st = p.stat()
                entry = _load_cache().get(key)
                if isinstance(entry, dict) and entry.get("size") == st.st_size and entry.get("mtime") == st.st_mtime:
                    info = entry.get("info")
                    if isinstance(info, dict) and info.get("block_count"):
                        return info
            except Exception:
                pass
        # Cache miss: parse with GGUFReader (slow, ~11s on the 3B) and store it.
        reader = GGUFReader(str(p))
        arch = _get(reader, "general.architecture")
        arch = str(arch) if arch is not None else "llama"
        file_size_gb = round(p.stat().st_size / 1024**3, 3)
        info = {
            "path": str(p),
            "file_size_gb": file_size_gb,
            "file_size_bytes": int(p.stat().st_size),
            "architecture": arch,
            "block_count": _get(reader, f"{arch}.block_count"),
            "embedding_length": _get(reader, f"{arch}.embedding_length"),
            "context_length": _get(reader, f"{arch}.context_length"),
            "feed_forward_length": _get(reader, f"{arch}.feed_forward_length"),
            "head_count": _get(reader, f"{arch}.attention.head_count"),
            "head_count_kv": _get(reader, f"{arch}.attention.head_count_kv"),
            "file_type": _get(reader, "general.file_type"),
        }
        if info["block_count"] is None or int(info["block_count"]) <= 0:
            raise ValueError(f"TF-PLAN-003: bad layer count in {path}. File may be corrupt, re-download.")
        info["block_count"] = int(info["block_count"])
        if info["block_count"] > 512:
            # Crafted GGUF DoS: per-layer list allocation (audit2).
            raise ValueError("TF-PLAN-002: implausible block_count " + str(info["block_count"]) + " in GGUF header.")
        if info["embedding_length"] is not None:
            info["embedding_length"] = int(info["embedding_length"])
        if info["context_length"] is not None:
            info["context_length"] = int(info["context_length"])
        if info.get("head_count") is not None:
            info["head_count"] = int(info["head_count"])
        if info.get("head_count_kv") is not None:
            info["head_count_kv"] = int(info["head_count_kv"])
        per_layer, overhead, source = _per_layer_gb(reader, info["block_count"], file_size_gb)
        info["per_layer_gb"] = per_layer
        info["overhead_gb"] = overhead
        info["per_layer_source"] = source
        with _CACHE_LOCK:
            try:
                cache = _load_cache()
                cache[key] = {"size": p.stat().st_size, "mtime": p.stat().st_mtime, "info": info}
                _save_cache(cache)
            except Exception:
                pass
        return info

if __name__ == "__main__":
    import sys, json
    print(json.dumps(read_gguf_info(sys.argv[1]), indent=2))
