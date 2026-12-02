"""All ADB contact with the phone goes through here. Nothing else in the
orchestrator runs adb directly, so a phone failure has exactly one place
to be diagnosed. Mock mode (TETHERFLOW_MOCK=1) fakes every call, so the
orchestrator can be exercised with no phone attached."""

import os
import subprocess

from .errors import TFError

MOCK = os.environ.get("TETHERFLOW_MOCK") == "1"


def _adb_exe(config):
    from config_loader import get_adb_path
    return str(get_adb_path(config))


def _mock(args):
    joined = " ".join(str(a) for a in args)
    if joined.startswith("devices"):
        return "List of devices attached\nRZ8N92ZKWHV\tdevice\n"
    if joined.startswith("forward --list"):
        return ""
    if "pidof rpc-server" in joined:
        return ""
    if "rpc-server.log" in joined:
        return "Starting RPC server v10.0.2\n"
    if "dumpsys battery" in joined:
        return "temperature: 282\n"
    if "meminfo" in joined:
        return "MemAvailable:       4718592 kB\n"
    return ""


def run_adb(config, args, timeout=30):
    """Run one adb command (list form, never shell=True). Returns stdout text."""
    if MOCK:
        return _mock(args)
    adb = _adb_exe(config)
    cmd = [adb] + [str(a) for a in args]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise TFError("TF-ADB-001", "adb not found at " + adb + ".",
                      "Check [transport] adb_path in tetherflow.toml.")
    except subprocess.TimeoutExpired:
        raise TFError("TF-ADB-002", "adb " + " ".join(args) + " timed out after " + str(timeout) + "s.",
                      "Unplug/replug the phone and retry.")
    if out.returncode != 0:
        raise TFError("TF-ADB-003", "adb " + " ".join(args) + " failed: " + out.stderr.strip(),
                      "Check the cable, USB Debugging, and tap Allow on the phone.")
    return out.stdout


def devices(config):
    """[(serial, state), ...] from `adb devices`."""
    lines = run_adb(config, ["devices"]).strip().splitlines()[1:]
    found = []
    for line in lines:
        parts = line.split()
        if len(parts) >= 2:
            found.append((parts[0], parts[1]))
    return found


def device_present(config):
    return any(state == "device" for _, state in devices(config))


def forward_list(config):
    """[(local, remote), ...] from `adb forward --list`."""
    out = run_adb(config, ["forward", "--list"]).strip()
    rows = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            rows.append((parts[1], parts[2]))
    return rows


def forward_add(config, port):
    run_adb(config, ["forward", "tcp:" + str(port), "tcp:" + str(port)])


def forward_remove(config, port):
    run_adb(config, ["forward", "--remove", "tcp:" + str(port)])


def shell(config, command, timeout=30):
    return run_adb(config, ["shell", command], timeout=timeout)


def pidof(config, name):
    """PID of a process on the phone, or "" if it is not running.
    pidof exits 1 with empty output when nothing matches - that is normal,
    not an error. A real adb failure (non-empty stderr) still raises."""
    try:
        return shell(config, "pidof " + name).strip()
    except TFError as e:
        if e.message.rstrip().endswith("failed:"):
            return ""
        raise


def push(config, local_path, remote_path):
    run_adb(config, ["push", str(local_path), remote_path], timeout=120)


def phone_file_exists(config, remote_path):
    out = shell(config, "test -f " + remote_path + " && echo yes || echo no").strip()
    return out == "yes"


def phone_temp_c(config):
    """Battery temperature in Celsius (dumpsys reports tenths of a degree)."""
    out = shell(config, "dumpsys battery")
    for line in out.splitlines():
        if "temperature" in line:
            return int(line.split(":")[1].strip()) / 10.0
    raise TFError("TF-ORCH-011", "Could not read phone temperature.",
                  "Check the phone is connected and awake.")


def phone_free_gb(config):
    out = shell(config, "cat /proc/meminfo")
    for line in out.splitlines():
        if line.startswith("MemAvailable"):
            kb = int(line.split()[1])
            return kb / 1024.0 / 1024.0
    raise TFError("TF-ORCH-012", "Could not read phone memory.",
                  "Check the phone is connected and awake.")


def rpc_server_running(config):
    return pidof(config, "rpc-server")


def rpc_server_log(config):
    return shell(config, "cat /data/local/tmp/rpc-server.log")


def start_rpc_server(config, threads=4):
    """Start rpc-server detached on the phone via start-rpc.sh (which sets
    LD_LIBRARY_PATH). Returns the new PID."""
    shell(config, "nohup sh /data/local/tmp/start-rpc.sh -t " + str(threads) +
          " > /data/local/tmp/rpc-server.log 2>&1 &", timeout=15)
    pid = ""
    for _ in range(3):
        pid = pidof(config, "rpc-server")
        if pid:
            break
        import time
        time.sleep(1)
    if not pid:
        raise TFError("TF-ORCH-008", "rpc-server did not start on the phone.",
                      "Read the log: .\\platform-tools\\adb.exe shell cat /data/local/tmp/rpc-server.log")
    return pid