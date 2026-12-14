"""All ADB contact lives here. Nothing else in the project shells out to adb.

Mock mode: TETHERFLOW_MOCK=1 fakes the phone so the orchestrator logic can
run without hardware. The mock keeps a little state (forwarded ports, a
fake rpc-server PID) so a full `up` can run against it; the laptop side
(llama-server) is still real, so mock runs are laptop-only.
"""

import os
import subprocess
import time
from pathlib import Path

from .errors import TFError

MOCK = os.environ.get("TETHERFLOW_MOCK") == "1"

# Mock-only state: laptop ports the fake phone forwards.
_MOCK_FORWARDS = set()


def get_adb_path(config):
    """Resolve the adb exe, repo-anchored only. CWD-first resolution
    let a planted platform-tools/adb.exe execute with your privileges
    (audit2 H2)."""
    raw = config["transport"]["adb_path"]
    p = Path(raw)
    if p.is_absolute():
        return p
    return (Path(__file__).resolve().parents[1] / raw).resolve()


def _mock(args):
    joined = " ".join(args)
    if joined.startswith("devices"):
        return "List of devices attached\nMOCKPHONE01\tdevice\n"
    if joined.startswith("forward --list"):
        return "".join(
            "MOCKPHONE01 tcp:" + port + " tcp:50052\n"
            for port in sorted(_MOCK_FORWARDS)
        )
    if joined.startswith("forward --remove"):
        for part in args:
            if part.startswith("tcp:"):
                _MOCK_FORWARDS.discard(part[4:])
        return ""
    if joined.startswith("forward "):
        local = args[1] if len(args) > 1 else ""
        if local.startswith("tcp:"):
            _MOCK_FORWARDS.add(local[4:])
        return ""
    if "pidof rpc-server" in joined:
        return "12345"
    if "test -f" in joined:
        return "yes\n21\nb12887" if ".tf-build" in joined else "yes"
    if "dumpsys battery" in joined:
        return "  temperature: 282\n"
    if "grep MemAvailable /proc/meminfo" in joined:
        return "MemAvailable:    4500000 kB\n"
    if "grep VmRSS /proc/" in joined and "status" in joined:
        return "VmRSS:   1173272 kB\n"
    if "cat /data/local/tmp/rpc-server.log" in joined:
        return "Starting RPC server v10.0.2\n"
    return ""


def _serial(config):
    """Pinned phone serial (config [phone] serial, env override), or "".
    Survives a second phone/emulator appearing mid-demo (Batch F)."""
    return (os.environ.get("TETHERFLOW_SERIAL")
            or str(config.get("phone", {}).get("serial", "") or "")).strip()


def run_adb(config, args, timeout=15):
    """Run one adb command. Returns stdout (stripped). Any failure is a
    TFError with a plain-English fix, never a raw traceback."""
    if MOCK:
        return _mock(args)
    exe = get_adb_path(config)
    serial = _serial(config)
    if serial and args and args[0] not in ("devices", "version"):
        args = ["-s", serial] + list(args)
    try:
        out = subprocess.run(
            [str(exe)] + args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except FileNotFoundError:
        raise TFError("TF-ADB-002", "adb not found at " + str(exe) + ".",
                      "check [transport] adb_path in tetherflow.toml.")
    except subprocess.TimeoutExpired:
        raise TFError("TF-ADB-004", "adb timed out after " + str(timeout) + "s.",
                      "check the cable and retry.")
    if out.returncode != 0:
        raise TFError("TF-ADB-003", "adb failed: " + (out.stderr.strip() or "no error text") + ".",
                      "run .\\platform-tools\\adb.exe devices and check the phone is allowed.")
    return out.stdout.strip()


def device_present(config):
    """True if a usable phone is attached — the PINNED serial when one
    is set, not just any device (audit2 C3)."""
    serial = _serial(config)
    found = devices(config)
    return serial in found if serial else bool(found)


def devices(config):
    out = run_adb(config, ["devices"])
    found = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            found.append(parts[0])
    return found


def shell(config, command, timeout=15):
    return run_adb(config, ["shell", command], timeout=timeout)


def pidof(config, name):
    """PID of a process on the phone, or "" when it is not running.
    The `|| echo` makes the phone shell exit 0 even when nothing
    matches, so 'not running' is an empty answer, not an error.
    A real adb failure still raises TFError."""
    out = shell(config, "pidof " + name + " || echo")
    return out.strip()


def rpc_server_running(config):
    return pidof(config, "rpc-server")


def phone_file_exists(config, path):
    return shell(config, "test -f " + path + " && echo yes || echo no").strip() == "yes"


def phone_temp_c(config):
    out = shell(config, "dumpsys battery | grep temperature")
    for line in out.splitlines():
        if "temperature" in line:
            try:
                return int(line.split(":")[1].strip()) / 10.0
            except (IndexError, ValueError):
                break
    raise TFError("TF-ORCH-011", "Could not read the phone temperature.",
                  "run .\\platform-tools\\adb.exe shell dumpsys battery and check the temperature line.")


def phone_free_gb(config):
    out = shell(config, "grep MemAvailable /proc/meminfo")
    for line in out.splitlines():
        if "MemAvailable" in line:
            try:
                return int(line.split()[1]) / 1024.0 / 1024.0
            except (IndexError, ValueError):
                break
    raise TFError("TF-ORCH-012", "Could not read the phone free RAM.",
                  "run .\\platform-tools\\adb.exe shell grep MemAvailable /proc/meminfo.")


def phone_rpc_rss_kb(config):
    """Resident memory of the phone rpc-server (0 when it is not running).
    This is the self-proof: a running server holding weights shows > 0.
    One combined shell call (pidof + VmRSS), not two adb spawns."""
    out = shell(config, "pid=$(pidof rpc-server); "
                        "[ -n \"$pid\" ] && grep VmRSS /proc/$pid/status || echo none")
    for line in out.splitlines():
        if "VmRSS" in line:
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return 0
    return 0


def rpc_server_log(config):
    # Tail only: the log grows unbounded and status polls this (audit S8).
    return shell(config, "tail -n 5 /data/local/tmp/rpc-server.log 2>/dev/null || echo")


def rpc_status(config):
    """(pid or '', last log line or '') in ONE adb call, for do_status."""
    out = shell(config, "pidof rpc-server || echo; "
                        "tail -n 1 /data/local/tmp/rpc-server.log 2>/dev/null || echo")
    lines = out.splitlines()
    pid = lines[0].strip() if lines else ""
    last = lines[1].strip() if len(lines) > 1 else ""
    return pid, last


def forward_list(config):
    out = run_adb(config, ["forward", "--list"])
    found = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            found.append((parts[1], parts[2]))
    return found


def forward_add(config, port):
    run_adb(config, ["forward", "tcp:" + str(port), "tcp:" + str(port)])


def forward_remove(config, port):
    run_adb(config, ["forward", "--remove", "tcp:" + str(port)])


def start_rpc_server(config):
    """Start the rpc-server on the phone (detached). Returns its PID.
    The phone-side script sets LD_LIBRARY_PATH; without it the linker
    cannot find libggml.so."""
    shell(config, "nohup /data/local/tmp/start-rpc.sh >/data/local/tmp/rpc-server.log 2>&1 &")
    # Immediate first check, then 0.1s -> 0.5s backoff (audit speed:
    # the old sleep-first poll wasted ~0.4s on every up).
    delay = 0.1
    for _ in range(20):
        pid = rpc_server_running(config)
        if pid:
            return pid
        time.sleep(delay)
        delay = min(0.5, delay * 1.5)
    raise TFError("TF-ORCH-008", "rpc-server did not start on the phone.",
                  "run .\\platform-tools\\adb.exe shell cat /data/local/tmp/rpc-server.log")