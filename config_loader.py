import tomllib
from pathlib import Path
import platform

def load_config(path="tetherflow.toml"):
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"TF-CONFIG-001: {path} not found. Fix: run from repo root, check file exists.")
    with open(p, "rb") as f:
        data = tomllib.load(f)
    # Validate ports
    for key, port in data.get("ports", {}).items():
        if not (1024 <= port <= 65535):
            raise ValueError(f"TF-CONFIG-001: port {key}={port} out of range 1024-65535. Fix: edit tetherflow.toml [ports].")
    # Validate headrooms
    if data["devices"]["laptop_headroom_gb"] < 0 or data["devices"]["phone_headroom_gb"] < 0:
        raise ValueError("TF-CONFIG-001: headroom cannot be negative. Fix: edit tetherflow.toml [devices].")
    if data["planner"]["context_length"] <= 0:
        raise ValueError("TF-CONFIG-001: context_length must be > 0. Fix: edit tetherflow.toml [planner].")
    if data["phone"]["temp_warn_c"] >= data["phone"]["temp_max_c"]:
        raise ValueError("TF-CONFIG-001: temp_warn_c must be < temp_max_c. Fix: edit tetherflow.toml [phone].")
    return data

def get_adb_path(config):
    system = platform.system()
    if system == "Windows":
        return Path(config["transport"]["adb_path"])
    return Path("platform-tools/adb")

def get_gpu_auto_detect(config):
    return config.get("planner", {}).get("gpu_auto_detect", True)

if __name__ == "__main__":
    cfg = load_config()
    print("project:", cfg["project"]["name"], cfg["project"]["version"], cfg["project"]["mode"])
    print("ports:", cfg["ports"])
    print("adb:", get_adb_path(cfg), "on", platform.system())
    print("gpu_auto_detect:", get_gpu_auto_detect(cfg))
    print("PASS: config loads")
