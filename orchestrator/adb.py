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
            "MOCKPHONE01 tcp:" + port + " tcp:" + port + "\n"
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


def device_issue(config):
    """Return a TFError explaining why no usable single phone is ready, or
    None when ready. Distinguishes unauthorized, offline, pinned-missing,
    and multiple unpinned devices instead of a generic 'no device found'."""
    out = run_adb(config, ["devices"])
    attached = {}
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            attached[parts[0]] = parts[1]
    pinned = _serial(config)
    if pinned:
        st = attached.get(pinned)
        if st == "device":
            return None
        if st == "unauthorized":
            return TFError("TF-ADB-001", "Pinned phone " + pinned + " is unauthorized.",
                           "Unlock the phone and tap Allow on 'Allow USB debugging?', then retry.")
        if st == "offline":
            return TFError("TF-ADB-001", "Pinned phone " + pinned + " is offline.",
                           "Replug the USB cable or toggle USB debugging off/on, then retry.")
        return TFError("TF-ADB-001", "Pinned phone " + pinned + " not found (seen: " +
                       (", ".join(attached) if attached else "none") + ").",
                       "Check cable or update [phone] serial in tetherflow.toml.")
    ready = [s for s, st in attached.items() if st == "device"]
    if len(ready) > 1:
        return TFError("TF-ADB-001", "Multiple phones attached (" + ", ".join(ready) + ") and no serial is pinned.",
                       "Set [phone] serial in tetherflow.toml or TETHERFLOW_SERIAL to pick one.")
    if len(ready) == 1:
        return None
    if any(st == "unauthorized" for st in attached.values()):
        return TFError("TF-ADB-001", "Phone is unauthorized.",
                       "Unlock the phone and tap Allow on 'Allow USB debugging?', then retry.")
    if any(st == "offline" for st in attached.values()):
        return TFError("TF-ADB-001", "Phone shows offline in adb.",
                       "Replug the USB cable or toggle USB debugging off/on, then retry.")
    return TFError("TF-ADB-001", "No device found. Check cable, USB Debugging ON, tap Allow on phone.",
                   "Run: .\\platform-tools\\adb.exe devices")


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
    cannot find libggml.so.

    IPv4 loopback only: ggml RPC is IPv4-only, so the old ::1 retry
    could never serve a connection (proven 2026-12-15). Phones whose
    OS blocks shell bind (OxygenOS / Motorola class) fall back to the
    companion agent app — see the transport selection in cli.py. The
    caller tells "bind blocked" apart from other deaths via the
    "Failed to create server socket" line in rpc-server.log.

    The launcher script is pushed fresh on EVERY start (596 bytes):
    it used to ride the build-stamp check, so a deleted or stale
    script (e.g. pre-port-arg) was never re-sent and `up` died with
    "nohup: exec start-rpc.sh: No such file" until a manual push
    (proven 2026-12-16). Any phone, first try, no manual steps."""
    script = Path(__file__).resolve().parent / "start-rpc.sh"
    use_cache = "1" if config.get("phone", {}).get("rpc_cache", True) else "0"
    run_adb(config, ["push", str(script), "/data/local/tmp/start-rpc.sh"])
    shell(config, "chmod +x /data/local/tmp/start-rpc.sh")
    shell(config, "nohup /data/local/tmp/start-rpc.sh 127.0.0.1 "
          + str(config["ports"]["rpc_server"]) + " " + use_cache
          + " </dev/null >/data/local/tmp/rpc-server.log 2>&1 &")
    delay = 0.1
    pid = ""
    for _ in range(20):
        pid = rpc_server_running(config)
        if pid:
            break
        time.sleep(delay)
        delay = min(0.5, delay * 1.5)
    if pid:
        # Bind failure kills it within ~0.3s; a PID that survives
        # the stability window is really listening.
        time.sleep(0.6)
        if rpc_server_running(config):
            return pid
    raise TFError("TF-ORCH-008", "rpc-server did not start on the phone.",
                  "run .\\platform-tools\\adb.exe shell cat /data/local/tmp/rpc-server.log")


# ---------------------------------------------------------------- agent app
# Companion agent (agent/TetherFlowAgent.apk): runs the same ggml RPC
# server in-process via JNI, for phones where adb-shell bind is blocked
# by the OS. The agent binds loopback-first and falls back internally
# (accept-filtered), so the laptop just sends START with no host extra.
# It reports state in a key=value status file (schema 2) and computes
# its own proof delta (VmRSS minus the baseline it took at START).

AGENT_PACKAGE = "com.tetherflow.agent"
AGENT_SERVICE = AGENT_PACKAGE + "/.RpcService"
AGENT_STATUS_PATH = ("/sdcard/Android/data/" + AGENT_PACKAGE +
                     "/files/agent-status.txt")

# Status fields that are numbers; everything else stays a string.
_AGENT_INT_FIELDS = {
    "schema", "host_fallback", "wifi_warning", "rejected_count", "port",
    "pid", "heartbeat_seq", "updated_at_ms", "vmrss_kb", "baseline_kb",
    "proof_delta_kb", "threads", "battery_pct", "charging",
}


def phone_serial(config):
    """Serial of the phone we will talk to: the pinned one if set, else
    the first attached device, else "". Keys the capability cache."""
    pinned = _serial(config)
    if pinned:
        return pinned
    found = devices(config)
    return found[0] if found else ""


def parse_agent_status(text):
    """Parse agent-status.txt (one key=value per line) into a dict, or
    None when there is no usable status (missing file / no state).
    Pure function so tests can feed it canned status text."""
    if not text:
        return None
    status = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if key in _AGENT_INT_FIELDS:
            try:
                value = int(value)
            except ValueError:
                pass  # keep the raw text; callers check types they need
        elif key == "temp_c":
            try:
                value = float(value)
            except ValueError:
                pass
        status[key] = value
    return status if status.get("state") else None


def agent_status(config):
    """The agent's status dict, or None when the app never ran / the
    file is gone. A missing file is an answer, not an error."""
    out = shell(config, "cat " + AGENT_STATUS_PATH + " 2>/dev/null || echo")
    return parse_agent_status(out)


def agent_status_fresh(status, now_ms=None, max_age_ms=6000):
    """True when the heartbeat is recent. updated_at_ms is the PHONE's
    clock, so allow the same window of clock skew the other way; the
    caller also accepts an advancing heartbeat_seq as proof of life."""
    if not status or status.get("state") != "running":
        return False
    updated = status.get("updated_at_ms")
    if not isinstance(updated, int):
        return False
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    return abs(now_ms - updated) <= max_age_ms


def agent_installed(config):
    out = shell(config, "pm list packages " + AGENT_PACKAGE + " || echo")
    return ("package:" + AGENT_PACKAGE) in out


def agent_version_code(config):
    """Installed agent versionCode, or None when not installed. The
    versionCode encodes the llama.cpp build, so an old agent must be
    upgraded before START or the RPC protocol will mismatch."""
    out = shell(config, "dumpsys package " + AGENT_PACKAGE +
                " 2>/dev/null | grep -m 1 versionCode || echo")
    for token in out.replace("=", " ").split():
        if token.isdigit():
            return int(token)
    return None


def agent_install(config, apk_path):
    """Install/upgrade the agent APK. Prints the tap warning BEFORE
    invoking adb: OxygenOS can hang the install on a phone-side
    confirmation prompt, and a silent 120s wait looks like a freeze."""
    print("installing the TetherFlow Agent app on the phone "
          "(one-time; needed because this phone blocks shell bind)...")
    print("check your phone screen and tap Install/Allow if it asks.")
    try:
        out = run_adb(config, ["install", "-r", str(apk_path)], timeout=120)
    except TFError as e:
        raise TFError("TF-ORCH-018",
                      "agent app install failed (" + e.message + ").",
                      "unlock the phone, tap Install/Allow if a prompt is "
                      "showing, then retry. Manual fallback: adb install -r "
                      "agent/TetherFlowAgent.apk")
    if "Success" not in out:
        raise TFError("TF-ORCH-018",
                      "agent app install did not report Success: " +
                      (out.strip() or "(no output)") + ".",
                      "unlock the phone, tap Install/Allow if a prompt is "
                      "showing, then retry.")
    return out


def agent_start(config):
    """START intent with the config RPC port as an extra. No host
    extra: the agent itself does loopback-first with an
    accept-filtered fallback (proven on Nord 4, host=127.0.0.1).

    The port extra is load-bearing since the default moved
    50052 -> 18080 (2026-12-16: 50052 bind-refused on Nord 4/CE4,
    18080 shell+spec 6.27 tok/s). Without it the agent binds its
    old default/pref port while adb forward + llama-server point at
    the config port, and the fallback silently serves nobody. The
    agent saves the extra to prefs, so later manual starts match.

    A leftover agent already running on a different port ignores
    START entirely (its onStartCommand returns early), so stop it
    first and let this START relaunch on the right port."""
    port = int(config["ports"]["rpc_server"])
    try:
        status = agent_status(config)
    except TFError:
        status = None
    if (status and status.get("state") == "running"
            and status.get("port") not in (None, port)):
        agent_stop(config)
        time.sleep(1.0)
    shell(config, "am start-foreground-service -n " + AGENT_SERVICE +
          " -a " + AGENT_PACKAGE + ".START --ei port " + str(port))


def agent_stop(config):
    """STOP intent. The agent kills its own process (ggml has no stop
    API), so a later START is a clean relaunch."""
    shell(config, "am start-foreground-service -n " + AGENT_SERVICE +
          " -a " + AGENT_PACKAGE + ".STOP")


def shell_bind_probe(config, port=None):
    """Can adb-shell bind the configured RPC port? True/False, or None
    when the probe itself could not run. Doctor-only, and only when the
    stack is down: nc holding a port on a live stack would disturb it.
    Probes the actual [ports] rpc_server port (18080) instead of a
    5005x port that OxygenOS blocks while 18080 works.
    `timeout 1 nc -l` still running at the timeout (exit 124) = bind
    worked; exiting immediately = bind refused by the OS."""
    if port is None:
        port = int((config.get("ports") or {}).get("rpc_server", 18080))
    out = shell(config, "command -v toybox >/dev/null 2>&1 || "
                        "{ echo probe:missing; exit 0; }; "
                        "timeout 1 toybox nc -l -p " + str(port) +
                        " </dev/null >/dev/null 2>&1; echo probe:$?")
    for line in out.splitlines():
        if line.strip().startswith("probe:"):
            code = line.strip().split(":", 1)[1]
            if code == "124":
                return True
            if code.isdigit():
                return False
    return None


def phone_proof_rss_kb(config, transport):
    """Phone proof in KB, whichever transport serves the RPC port.
    Shell: the rpc-server process RSS. Agent: proof_delta_kb, which the
    agent computes itself (VmRSS minus its START baseline, so the app
    overhead never inflates the proof). 0 when nothing proves anything."""
    if transport == "agent":
        status = agent_status(config)
        if not status:
            return 0
        delta = status.get("proof_delta_kb")
        if isinstance(delta, int):
            return max(0, delta)
        vmrss = status.get("vmrss_kb")
        baseline = status.get("baseline_kb")
        if isinstance(vmrss, int) and isinstance(baseline, int):
            return max(0, vmrss - baseline)
        return 0
    return phone_rpc_rss_kb(config)