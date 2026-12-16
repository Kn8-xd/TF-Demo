import math
import tomllib
from pathlib import Path
import platform


def _is_num(value):
    return (not isinstance(value, bool)
            and isinstance(value, (int, float))
            and math.isfinite(float(value)))


def load_config(path="tetherflow.toml"):
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"TF-CONFIG-001: {path} not found. Fix: run from repo root, check file exists.")
    with open(p, "rb") as f:
        data = tomllib.load(f)
    # Validate ports: ints, in range, unique (audit2 H5).
    ports = data.get("ports")
    if not isinstance(ports, dict):
        raise ValueError("TF-CONFIG-001: [ports] section missing. Fix: edit tetherflow.toml [ports].")
    for req_port in ("llama_server", "rpc_server"):
        if req_port not in ports:
            raise ValueError(f"TF-CONFIG-001: [ports] {req_port} missing. Fix: edit tetherflow.toml [ports].")
    seen_ports = {}
    for key, port in ports.items():
        if not isinstance(port, int) or isinstance(port, bool) or not (1024 <= port <= 65535):
            raise ValueError(f"TF-CONFIG-001: port {key}={port!r} must be an int 1024-65535. Fix: edit tetherflow.toml [ports].")
        if port in seen_ports:
            raise ValueError(f"TF-CONFIG-001: ports {seen_ports[port]} and {key} both {port}. Fix: edit tetherflow.toml [ports].")
        seen_ports[port] = key
    if "backend" not in ports and 8000 not in seen_ports:
        ports["backend"] = 8000
    # Validate headrooms & core sections (never bare KeyError on missing section).
    devices = data.get("devices")
    if not isinstance(devices, dict) or "laptop_headroom_gb" not in devices or "phone_headroom_gb" not in devices:
        raise ValueError("TF-CONFIG-001: [devices] laptop_headroom_gb / phone_headroom_gb missing. Fix: edit tetherflow.toml [devices].")
    if (not _is_num(devices["laptop_headroom_gb"]) or not _is_num(devices["phone_headroom_gb"])
            or devices["laptop_headroom_gb"] < 0 or devices["phone_headroom_gb"] < 0):
        raise ValueError("TF-CONFIG-001: headroom must be a finite number >= 0. Fix: edit tetherflow.toml [devices].")
    planner = data.get("planner")
    if not isinstance(planner, dict) or "context_length" not in planner:
        raise ValueError("TF-CONFIG-001: [planner] context_length missing. Fix: edit tetherflow.toml [planner].")
    if (not isinstance(planner["context_length"], int)
            or isinstance(planner["context_length"], bool)
            or not (256 <= planner["context_length"] <= 131072)):
        raise ValueError("TF-CONFIG-001: context_length must be an int 256-131072. Fix: edit tetherflow.toml [planner].")
    planner.setdefault("max_phone_share_pct", 50)
    if not _is_num(planner["max_phone_share_pct"]) or not (0 < planner["max_phone_share_pct"] <= 100):
        raise ValueError("TF-CONFIG-001: max_phone_share_pct must be 1-100. Fix: edit tetherflow.toml [planner].")
    if "gpu_headroom_gb" in planner and (not _is_num(planner["gpu_headroom_gb"]) or planner["gpu_headroom_gb"] < 0):
        raise ValueError("TF-CONFIG-001: gpu_headroom_gb must be >= 0. Fix: edit tetherflow.toml [planner].")
    phone = data.get("phone")
    if not isinstance(phone, dict) or "temp_warn_c" not in phone or "temp_max_c" not in phone:
        raise ValueError("TF-CONFIG-001: [phone] temp_warn_c / temp_max_c missing. Fix: edit tetherflow.toml [phone].")
    if (not _is_num(phone["temp_warn_c"]) or not _is_num(phone["temp_max_c"])
            or phone["temp_warn_c"] >= phone["temp_max_c"]):
        raise ValueError("TF-CONFIG-001: temp_warn_c must be < temp_max_c. Fix: edit tetherflow.toml [phone].")
    phone.setdefault("rpc_cache", True)
    if not isinstance(phone["rpc_cache"], bool):
        raise ValueError("TF-CONFIG-001: [phone] rpc_cache must be true or false. Fix: edit tetherflow.toml [phone].")
    # Validate required string keys (a typo here used to be a bare KeyError).
    def _need(section, key):
        value = data.get(section, {}).get(key)
        if not (isinstance(value, str) and value.strip() != ""):
            raise ValueError(f"TF-CONFIG-001: [{section}] {key} is missing or empty. Fix: edit tetherflow.toml [{section}].")
        return value
    _need("transport", "adb_path")
    for key in ("models_dir", "android_bin_dir"):
        _need("paths", key)
    _need("phone", "rpc_binary_name")
    remote = _need("phone", "remote_path")
    if not remote.startswith("/"):
        raise ValueError("TF-CONFIG-001: [phone] remote_path must start with '/'. Fix: edit tetherflow.toml [phone].")
    # Phone transport: auto (shell first, agent fallback) is the default
    # when the key is absent, so old config files keep loading.
    transport = data.get("phone", {}).get("transport", "auto")
    if transport not in ("auto", "shell", "agent"):
        raise ValueError("TF-CONFIG-001: [phone] transport must be \"auto\", \"shell\" or \"agent\". Fix: edit tetherflow.toml [phone].")
    data.setdefault("phone", {})["transport"] = transport
    # Speculative decoding defaults: old config files without [spec]
    # keep loading, spec off.
    spec = data.setdefault("spec", {})
    spec.setdefault("enabled", False)
    spec.setdefault("draft_model", "Qwen2.5-0.5B-Instruct-Q4_K_M.gguf")
    spec.setdefault("n_max", 2)
    spec.setdefault("p_min", 0.0)
    spec.setdefault("reserve_vram_gb", 0.0)
    spec.setdefault("device", "CUDA0")
    if not isinstance(spec["enabled"], bool):
        raise ValueError("TF-CONFIG-001: [spec] enabled must be true or false. Fix: edit tetherflow.toml [spec].")
    if not (isinstance(spec["n_max"], int) and not isinstance(spec["n_max"], bool) and 1 <= spec["n_max"] <= 16):
        raise ValueError("TF-CONFIG-001: [spec] n_max must be an int 1-16. Fix: edit tetherflow.toml [spec].")
    if not _is_num(spec["p_min"]) or not (0.0 <= float(spec["p_min"]) <= 1.0):
        raise ValueError("TF-CONFIG-001: [spec] p_min must be 0-1. Fix: edit tetherflow.toml [spec].")
    if not _is_num(spec["reserve_vram_gb"]) or float(spec["reserve_vram_gb"]) < 0:
        raise ValueError("TF-CONFIG-001: [spec] reserve_vram_gb cannot be negative. Fix: edit tetherflow.toml [spec].")
    _need("spec", "draft_model")
    _need("spec", "device")
    return data

def get_adb_path(config):
    """Repo-anchored adb path (audit I2: this used to return the raw
    relative path while orchestrator/adb.py anchored it — same config,
    different behavior depending on the caller's CWD)."""
    raw = Path(config["transport"]["adb_path"])
    if raw.is_absolute():
        return raw
    return (Path(__file__).resolve().parent / raw).resolve()

if __name__ == "__main__":
    cfg = load_config()
    print("project:", cfg["project"]["name"], cfg["project"]["version"])
    print("ports:", cfg["ports"])
    print("adb:", get_adb_path(cfg), "on", platform.system())
    print("PASS: config loads")
