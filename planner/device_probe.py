"""Probe real RAM: laptop via psutil, phone via adb shell /proc/meminfo.

Speed (2026-12-09, P0-1 + P0-2): the phone probe used 6 separate adb calls
(measured ~0.14s each, ~0.8s total). It now uses ONE combined `adb shell`
call that prints memory, model, Android version, cores and hardware together,
and the phone's static fields (model, Android, cores, hardware, total RAM)
are cached per serial in .tetherflow-phonecache.json, so later probes only
re-read MemAvailable (1 call). The serial key is mandatory: a phone swap
must never reuse another phone's fields.
"""
import json
import os
import subprocess, time, platform, threading
from pathlib import Path
import psutil
from config_loader import load_config, get_adb_path
from contracts.models import DeviceStatus

# Hardware probe cache per serial (distinct from .tetherflow-phone-cache.json transport cache).
_CACHE_FILE = ".tetherflow-phonecache.json"
_CACHE_LOCK = threading.Lock()

def _gb(b):
    return round(b / 1024**3, 2)

def _anchored_config():
    return load_config(str(Path(__file__).resolve().parents[1] / "tetherflow.toml"))

def probe_laptop(config=None):
    cfg = config or _anchored_config()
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
        cpu=platform.processor() or "unknown", cpu_cores=psutil.cpu_count(logical=False) or psutil.cpu_count(logical=True) or 1,
        temperature_c=None, battery_pct=None, charging=None,
        connection="connected", transport="none", last_seen_unix=int(time.time()),
        warnings=warnings,
    )

def _pinned_serial(cfg=None):
    env_s = os.environ.get("TETHERFLOW_SERIAL", "").strip()
    if env_s:
        return env_s
    return str((cfg or {}).get("phone", {}).get("serial", "") or "").strip()


def _adb_shell(adb, *args, serial="", cfg=None):
    serial = (serial or _pinned_serial(cfg)).strip()
    cmd = [str(adb)] + (["-s", serial] if serial else []) + ["shell", *args]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "adb shell failed")
    return r.stdout

def _cache_path():
    return Path(__file__).resolve().parent.parent / _CACHE_FILE

def _load_phone_cache():
    try:
        with _CACHE_LOCK:
            p = _cache_path()
            if not p.exists():
                return {}
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def _save_phone_cache(cache):
    try:
        with _CACHE_LOCK:
            p = _cache_path()
            tmp = p.with_name(p.name + "." + str(os.getpid()) + "." + str(threading.get_ident()) + ".tmp")
            tmp.write_text(json.dumps(cache), encoding="utf-8")
            os.replace(tmp, p)
    except Exception:
        pass

def _first_line(lines, start, end):
    """First non-empty line between markers start and end (exclusive)."""
    try:
        i = lines.index(start)
    except ValueError:
        return ""
    j = lines.index(end, i + 1) if end else len(lines)
    for line in lines[i + 1:j]:
        line = line.strip()
        if line:
            return line
    return ""

def _parse_meminfo_lines(lines):
    """MemTotal / MemAvailable (kB) out of /proc/meminfo lines."""
    vals = {}
    for line in lines:
        if ":" in line:
            k, v = line.split(":", 1)
            parts = v.strip().split()
            if parts:
                vals[k.strip()] = parts[0]
    return int(vals.get("MemTotal", 0)), int(vals.get("MemAvailable", 0))

def _parse_battery(lines):
    """(temp_c, battery_pct, charging) from dumpsys battery lines."""
    temp = pct = None
    charging = None
    for line in lines:
        s = line.strip()
        try:
            if s.startswith("temperature:"):
                temp = int(s.split(":", 1)[1].strip()) / 10.0
            elif s.startswith("level:"):
                pct = int(s.split(":", 1)[1].strip())
            elif s.startswith("status:"):
                charging = int(s.split(":", 1)[1].strip()) in (2, 5)
        except (IndexError, ValueError):
            pass
    return temp, pct, charging


def _probe_phone_combined(adb, serial=""):
    """One adb shell call returning every phone field at once."""
    cmd = ("grep -E 'MemTotal|MemAvailable' /proc/meminfo; echo __TF_MODEL__; "
           "getprop ro.product.model; echo __TF_ANDROID__; "
           "getprop ro.build.version.release; echo __TF_CORES__; "
           "nproc; echo __TF_HW__; getprop ro.hardware; echo __TF_BATT__; "
           "dumpsys battery | grep -E 'temperature:|level:|status:'")
    out = _adb_shell(adb, cmd, serial=serial)
    lines = out.splitlines()
    # meminfo lines come before the first marker.
    try:
        mem_end = lines.index("__TF_MODEL__")
    except ValueError:
        mem_end = len(lines)
    total_kb, avail_kb = _parse_meminfo_lines(lines[:mem_end])
    model = _first_line(lines, "__TF_MODEL__", "__TF_ANDROID__") or "unknown"
    android_ver = _first_line(lines, "__TF_ANDROID__", "__TF_CORES__")
    try:
        cores = int(_first_line(lines, "__TF_CORES__", "__TF_HW__"))
        if cores <= 0:
            cores = 1
    except Exception:
        cores = 1
    cpu = _first_line(lines, "__TF_HW__", "__TF_BATT__") or "unknown"
    batt_lines = lines[lines.index("__TF_BATT__") + 1:] if "__TF_BATT__" in lines else []
    temp, pct, charging = _parse_battery(batt_lines)
    return {
        "total_kb": total_kb, "avail_kb": avail_kb,
        "model": model, "android_ver": android_ver,
        "cores": cores, "cpu": cpu,
        "temperature_c": temp, "battery_pct": pct, "charging": charging,
    }

def _probe_memavail(adb, serial=""):
    """MemAvailable (kB) + battery, one call. Used on cache hits so the
    dashboard temp/battery are live, not dashes (Batch F)."""
    out = _adb_shell(adb, "grep MemAvailable /proc/meminfo; echo __TF_BATT__; "
                          "dumpsys battery | grep -E 'temperature:|level:|status:'",
                     serial=serial)
    lines = out.splitlines()
    mem_end = lines.index("__TF_BATT__") if "__TF_BATT__" in lines else len(lines)
    _, avail_kb = _parse_meminfo_lines(lines[:mem_end])
    temp, pct, charging = _parse_battery(lines[mem_end + 1:])
    return avail_kb, temp, pct, charging


def _phone_status(serial, entry, avail_kb, head, min_free,
                  temperature_c=None, battery_pct=None, charging=None,
                  extra_warnings=None):
    total_kb = int(entry["total_kb"])
    total = round(total_kb / 1024**2, 2)
    free = round(avail_kb / 1024**2, 2)
    usable = round(max(0.0, free - head), 2)
    warnings = list(extra_warnings or [])
    if free < min_free:
        warnings.append(f"Phone free RAM low ({free}GB < min {min_free}GB) - close phone apps before running")
    android_ver = entry.get("android_ver", "")
    os_name = f"Android {android_ver}".strip() if android_ver else "Android"
    return DeviceStatus(
        device_id=serial, type="phone", model=entry["model"], os=os_name,
        total_ram_gb=total, free_ram_gb=free, usable_ram_gb=usable,
        cpu=entry.get("cpu", "unknown"), cpu_cores=int(entry.get("cores", 1) or 1),
        temperature_c=temperature_c, battery_pct=battery_pct, charging=charging,
        connection="connected", transport="adb", last_seen_unix=int(time.time()),
        warnings=warnings,
    )

def probe_phone(config=None):
    cfg = config or _anchored_config()
    adb = get_adb_path(cfg)
    head = float(cfg["devices"]["phone_headroom_gb"])
    min_free = float(cfg["devices"].get("min_phone_free_gb", 3.0))
    pinned = _pinned_serial(cfg)
    # Fast path (audit speed): probe the cached serial with `-s serial` so
    # swapping phones fails fast and falls through to discovery instead of
    # attributing the new phone's RAM to the old phone's cached metadata.
    cache0 = _load_phone_cache()
    if isinstance(cache0, dict):
        fast_serial = pinned if pinned in cache0 else (next(iter(cache0)) if not pinned and len(cache0) == 1 else None)
        entry0 = cache0.get(fast_serial) if fast_serial else None
        if fast_serial and isinstance(entry0, dict) and entry0.get("model") and entry0.get("total_kb"):
            try:
                avail_kb, temp, pct, charging = _probe_memavail(adb, serial=fast_serial)
                return _phone_status(fast_serial, entry0, avail_kb, head, min_free,
                                     temp, pct, charging)
            except Exception:
                pass
    try:
        r = subprocess.run([str(adb), "devices"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    except FileNotFoundError:
        raise RuntimeError("TF-ADB-001: adb not found. Check platform-tools/adb.exe exists. Re-extract platform-tools.")
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip() or ("exit " + str(r.returncode))
        raise RuntimeError("TF-ADB-001: adb devices failed (" + detail + ").")
    raw_lines = [l.strip() for l in r.stdout.splitlines()[1:] if l.strip()]
    attached = {}
    for l in raw_lines:
        parts = l.split()
        if len(parts) >= 2:
            attached[parts[0]] = parts[1]
    extra_warnings = []
    if pinned:
        state = attached.get(pinned)
        if state == "unauthorized":
            raise RuntimeError("TF-ADB-001: Phone is unauthorized. Unlock it and tap Allow on the USB debugging prompt, then retry.")
        if state != "device":
            raise RuntimeError(f"TF-ADB-001: Pinned phone {pinned} not connected (status: {state or 'missing'}). Check cable or [phone] serial.")
        serial = pinned
    else:
        if any(st == "unauthorized" for st in attached.values()) and "device" not in attached.values():
            raise RuntimeError("TF-ADB-001: Phone is unauthorized. Unlock it and tap Allow on the USB debugging prompt, then retry.")
        ready = [s for s, st in attached.items() if st == "device"]
        if not ready:
            raise RuntimeError("TF-ADB-001: No device found. Check cable, USB Debugging ON, tap Allow on phone. Run: .\\platform-tools\\adb.exe devices")
        if len(ready) > 1:
            extra_warnings.append("Multiple phones attached (" + str(len(ready)) + "); pin [phone] serial in tetherflow.toml")
        serial = ready[0]
    # P0-2: static fields are cached per serial. On a hit, only MemAvailable
    # is re-probed (free RAM changes; the rest does not).
    cache = _load_phone_cache()
    entry = cache.get(serial) if isinstance(cache, dict) else None
    if isinstance(entry, dict) and entry.get("model") and entry.get("total_kb"):
        avail_kb, temp, pct, charging = _probe_memavail(adb, serial=serial)
        return _phone_status(serial, entry, avail_kb, head, min_free, temp, pct, charging, extra_warnings)
    # P0-1: one combined call for every field.
    fields = _probe_phone_combined(adb, serial=serial)
    entry = {
        "model": fields["model"], "android_ver": fields["android_ver"],
        "cores": fields["cores"], "cpu": fields["cpu"], "total_kb": fields["total_kb"],
    }
    try:
        cache[serial] = entry
        _save_phone_cache(cache)
    except Exception:
        pass
    return _phone_status(serial, entry, fields["avail_kb"], head, min_free,
                         fields["temperature_c"], fields["battery_pct"], fields["charging"], extra_warnings)

if __name__ == "__main__":
    import json
    print("laptop:", json.dumps(probe_laptop().model_dump(), indent=2))
    try:
        print("phone:", json.dumps(probe_phone().model_dump(), indent=2))
    except Exception as e:
        print("phone: FAILED:", e)
