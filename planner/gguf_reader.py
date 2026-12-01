"""Thin wrapper around official gguf package. Returns model info, no parsing."""
from pathlib import Path
from gguf import GGUFReader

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

def read_gguf_info(path):
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"TF-PLAN-001: model file not found: {path}. Check the path and try again.")
    with open(p, "rb") as fh:
        magic = fh.read(4)
    if magic != b"GGUF":
        raise ValueError(f"TF-PLAN-002: not a GGUF file (bad magic): {path}. Re-download the model.")
    reader = GGUFReader(str(p))
    arch = _get(reader, "general.architecture")
    arch = str(arch) if arch is not None else "llama"
    info = {
        "path": str(p),
        "file_size_gb": round(p.stat().st_size / 1024**3, 3),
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
    if info["embedding_length"] is not None:
        info["embedding_length"] = int(info["embedding_length"])
    if info["context_length"] is not None:
        info["context_length"] = int(info["context_length"])
    if info.get("head_count") is not None:
        info["head_count"] = int(info["head_count"])
    if info.get("head_count_kv") is not None:
        info["head_count_kv"] = int(info["head_count_kv"])
    return info

if __name__ == "__main__":
    import sys, json
    print(json.dumps(read_gguf_info(sys.argv[1]), indent=2))