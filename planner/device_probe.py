"""Probe real RAM: laptop via psutil, phone via adb shell /proc/meminfo."""
import subprocess, time, platform
from pathlib import Path
import psutil
from config_loader import load_config, get_adb_path
from contracts.models import DeviceStatus

def _gb(b):
    return round(b / 1024**3, 2)

def probe_laptop(config=None):
    cfg = config or load_config()
    head = float(cfg["devices"]["laptop_headroom_gb"])
    min_free = float(cfg["devices"].get("min_laptop_free_gb", 2.0))
    mem = psutil.virtual_memory()
    total = _gb(mem.total)
    free = _gb(mem.available)
    usable = round(max(0.0, free - head), 2)
    warnings = []
    if free < min_free:
        warnings.append(f"Low free RAM ({free}GB < min {min_free}GB) - close browser/apps before running a model")
    return DeviceStatus(
        device_id="laptop", type="laptop", model=platform.uname().node or "laptop", os=f"{platform.system()} {platform.release()}",
        total_ram_gb=total, free_ram_gb=free, usable_ram_gb=usable,
        cpu=platform.processor() or "unknown", cpu_cores=psutil.cpu_count(logical=True) or 1,
        temperature_c=None, battery_pct=None, charging=None,
        connection="connected", transport="adb", last_seen_unix=int(time.time()),
        warnings=warnings,
    )

def _adb_shell(adb, *args):
    r = subprocess.run([str(adb), "shell", *args], capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "adb shell failed")
    return r.stdout

def probe_phone(config=None):
    cfg = config or load_config()
    adb = get_adb_path(cfg)
    head = float(cfg["devices"]["phone_headroom_gb"])
    min_free = float(cfg["devices"].get("min_phone_free_gb", 3.0))
    try:
        r = subprocess.run([str(adb), "devices"], capture_output=True, text=True, timeout=15)
    except FileNotFoundError:
        raise RuntimeError("TF-ADB-001: adb not found. Check platform-tools/adb.exe exists. Re-extract platform-tools.")
    lines = [l for l in r.stdout.splitlines() if "\tdevice" in l]
    if not lines:
        raise RuntimeError("TF-ADB-001: No device found. Check cable, USB Debugging ON, tap Allow on phone. Run: .\\platform-tools\\adb.exe devices")
    serial = lines[0].split("\t")[0].strip()
    meminfo = _adb_shell(adb, "cat", "/proc/meminfo")
    vals = {}
    for line in meminfo.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            vals[k.strip()] = v.strip().split()[0]
    total_kb = int(vals.get("MemTotal", 0))
    avail_kb = int(vals.get("MemAvailable", 0))
    total = round(total_kb / 1024**2, 2)
    free = round(avail_kb / 1024**2, 2)
    usable = round(max(0.0, free - head), 2)
    warnings = []
    if free < min_free:
        warnings.append(f"Phone free RAM low ({free}GB < min {min_free}GB) - close phone apps before running")
    try:
        model = _adb_shell(adb, "getprop", "ro.product.model").strip() or "unknown"
    except Exception:
        model = "unknown"
    try:
        android_ver = _adb_shell(adb, "getprop", "ro.build.version.release").strip() or ""
        os_name = f"Android {android_ver}".strip()
    except Exception:
        os_name = "Android"
    try:
        cores = int(_adb_shell(adb, "nproc").strip())
        if cores <= 0:
            cores = 1
    except Exception:
        cores = 1
    try:
        cpu = _adb_shell(adb, "getprop", "ro.hardware").strip() or "unknown"
    except Exception:
        cpu = "unknown"
    return DeviceStatus(
        device_id=serial, type="phone", model=model, os=os_name,
        total_ram_gb=total, free_ram_gb=free, usable_ram_gb=usable,
        cpu=cpu, cpu_cores=cores,
        temperature_c=None, battery_pct=None, charging=None,
        connection="connected", transport="adb", last_seen_unix=int(time.time()),
        warnings=warnings,
    )

if __name__ == "__main__":
    import json
    print("laptop:", json.dumps(probe_laptop().model_dump(), indent=2))
    try:
        print("phone:", json.dumps(probe_phone().model_dump(), indent=2))
    except Exception as e:
        print("phone: FAILED:", e)