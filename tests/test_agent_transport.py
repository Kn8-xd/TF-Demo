"""Agent transport tests (hermetic): status parsing, proof math, and
the shell/agent selection matrix with the adb layer mocked out.
No phone, no live stack — safe during rehearsal."""
import os
import sys
import tempfile
import time as real_time
from pathlib import Path

os.environ["TETHERFLOW_MOCK"] = "2"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from orchestrator import adb, cli  # noqa: E402
from orchestrator.errors import TFError  # noqa: E402

checks = 0


def ok(label):
    global checks
    checks += 1
    print(str(checks) + ". " + label + ": PASS")


CONFIG = {}
SERIAL = "TESTPHONE01"


def running_status(**over):
    status = {
        "schema": 2, "state": "running", "error": "", "host": "127.0.0.1",
        "host_mode": "auto", "host_fallback": 0, "wifi_warning": 0,
        "filter": "got-accept", "rejected_count": 0, "port": 50052,
        "pid": 4242, "boot_id": "abc", "heartbeat_seq": 10,
        "updated_at_ms": int(real_time.time() * 1000),
        "vmrss_kb": 700000, "baseline_kb": 6364, "proof_delta_kb": 693636,
        "threads": 5, "backend": "cpu", "ggml_build": "b12887",
        "app_version": "5.2", "temp_c": 31.0, "battery_pct": 80,
        "charging": 1, "watchdog_state": "ok", "mode": "agent",
    }
    status.update(over)
    return status


# 1. Status parsing: schema-2 text, typed numbers, junk tolerated.
text = "\n".join([
    "schema=2", "state=running", "error=", "host=127.0.0.1",
    "host_fallback=0", "filter=got-accept", "port=50052", "pid=4242",
    "heartbeat_seq=10", "updated_at_ms=1765800000000",
    "vmrss_kb=700000", "baseline_kb=6364", "proof_delta_kb=693636",
    "temp_c=31.5", "watchdog_state=ok", "garbage line without equals",
])
parsed = adb.parse_agent_status(text)
assert parsed["state"] == "running" and parsed["host"] == "127.0.0.1"
assert parsed["pid"] == 4242 and parsed["proof_delta_kb"] == 693636
assert parsed["temp_c"] == 31.5 and parsed["host_fallback"] == 0
assert adb.parse_agent_status("") is None
assert adb.parse_agent_status("pid=1\nport=50052") is None  # no state
ok("agent status parsing")

# 2. Freshness: fresh heartbeat, stale heartbeat, clock skew window.
now_ms = int(real_time.time() * 1000)
assert adb.agent_status_fresh(running_status(updated_at_ms=now_ms))
assert not adb.agent_status_fresh(running_status(updated_at_ms=now_ms - 60000))
assert adb.agent_status_fresh(running_status(updated_at_ms=now_ms + 3000))
assert not adb.agent_status_fresh(running_status(state="stopped"))
assert not adb.agent_status_fresh(None)
ok("agent status freshness")

# 3. Proof source + gate math. Proven Nord 4 numbers: 14B, 4 phone
# layers, proof_delta_kb=693636 must clear the 50% TF-ORCH-016 gate.
expected_kb = int(8988110976 / 48 * 4 / 1024)
assert 693636 >= expected_kb * 0.5, expected_kb
assert 100000 < expected_kb * 0.5
_orig_status = adb.agent_status
try:
    adb.agent_status = lambda config: running_status()
    assert adb.phone_proof_rss_kb(CONFIG, "agent") == 693636
    # Older status without proof_delta_kb: vmrss - baseline fallback.
    adb.agent_status = lambda config: running_status(proof_delta_kb="n/a")
    assert adb.phone_proof_rss_kb(CONFIG, "agent") == 700000 - 6364
    adb.agent_status = lambda config: None
    assert adb.phone_proof_rss_kb(CONFIG, "agent") == 0
finally:
    adb.agent_status = _orig_status
_orig_rss = adb.phone_rpc_rss_kb
try:
    adb.phone_rpc_rss_kb = lambda config: 650000
    assert adb.phone_proof_rss_kb(CONFIG, "shell") == 650000
finally:
    adb.phone_rpc_rss_kb = _orig_rss
ok("proof delta source + gate math")

# 4. Capability cache read/write, corrupt cache tolerated.
tmp = Path(tempfile.mkdtemp())
cache_path = tmp / "cache.json"
cli._phone_cache_update(SERIAL, path=cache_path, shell_bind="blocked")
cli._phone_cache_update(SERIAL, path=cache_path, agent_version=7)
entry = cli._phone_cache_load(cache_path)[SERIAL]
assert entry["shell_bind"] == "blocked" and entry["agent_version"] == 7
assert entry["last_seen"]
cache_path.write_text("not json", encoding="utf-8")
assert cli._phone_cache_load(cache_path) == {}
assert cli._phone_cache_load(tmp / "missing.json") == {}
ok("capability cache read/write")

# 5. agent/VERSION stamp parses and matches the shipped requirement.
assert cli._agent_required_version_code() == 7
assert cli.AGENT_APK_PATH.exists() and cli.AGENT_APK_PATH.stat().st_size > 1000000
ok("agent VERSION + APK present")

# 6. Config: [phone] transport defaults to auto, bogus rejected.
from config_loader import load_config  # noqa: E402

base = (ROOT / "tetherflow.toml").read_text(encoding="utf-8")
cfg_path = tmp / "tetherflow.toml"
cfg_path.write_text(base, encoding="utf-8")
assert load_config(str(cfg_path))["phone"]["transport"] == "auto"
cfg_path.write_text(base.replace('transport = "auto"', 'transport = "wifi"'),
                    encoding="utf-8")
try:
    load_config(str(cfg_path))
    raise AssertionError("bogus transport accepted")
except ValueError as e:
    assert "TF-CONFIG-001" in str(e)
ok("config transport validation")


# 7. Selection matrix with mocked adb helpers. A fake clock makes the
# 10s agent poll instant; every scenario resets the fakes it needs.
class FakeTime:
    def __init__(self):
        self.now = real_time.time()

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def strftime(self, fmt, *args):
        return real_time.strftime(fmt, *args)


cli.time = FakeTime()
cli.PHONE_CACHE_PATH = tmp / "phone-cache.json"
version_path = tmp / "VERSION"
version_path.write_text("required_version_code=7\n", encoding="utf-8")
cli.AGENT_VERSION_PATH = version_path
apk_path = tmp / "TetherFlowAgent.apk"
apk_path.write_bytes(b"fake")
cli.AGENT_APK_PATH = apk_path
cli._push_phone_binaries = lambda config: None

calls = {}


def reset_fakes():
    calls.clear()
    state = {"agent_started": False, "version": 7, "shell_pid": "",
             "shell_blocked": False, "agent_dead": False,
             "agent_already_running": False, "install_fails": False}
    calls["state"] = state

    def agent_status(config):
        if state["agent_already_running"] or state["agent_started"]:
            if state["agent_dead"]:
                return running_status(state="error", error="filter_failed")
            return running_status()
        return None

    def start_rpc_server(config):
        calls["shell_start"] = calls.get("shell_start", 0) + 1
        if state["shell_blocked"]:
            raise TFError("TF-ORCH-008", "rpc-server did not start.", "log")
        return "1111"

    def agent_install(config, path):
        calls["install"] = calls.get("install", 0) + 1
        if state["install_fails"]:
            raise TFError("TF-ORCH-018", "install failed.", "tap Allow")
        state["version"] = 7

    def agent_start(config):
        calls["agent_start"] = calls.get("agent_start", 0) + 1
        state["agent_started"] = True

    adb.phone_serial = lambda config: SERIAL
    adb.agent_status = agent_status
    adb.rpc_server_running = lambda config: state["shell_pid"]
    adb.start_rpc_server = start_rpc_server
    adb.rpc_server_log = lambda config: (
        "Failed to create server socket" if state["shell_blocked"]
        else "Starting RPC server")
    adb.agent_version_code = lambda config: state["version"]
    adb.agent_install = agent_install
    adb.agent_start = agent_start
    adb.agent_stop = lambda config: calls.__setitem__(
        "agent_stop", calls.get("agent_stop", 0) + 1)
    adb.shell = lambda config, command, timeout=15: ""
    if cli.PHONE_CACHE_PATH.exists():
        cli.PHONE_CACHE_PATH.unlink()
    return state


# 7a. Shell ok: no install, transport=shell.
state = reset_fakes()
result = cli._phone_setup(CONFIG, "auto")
assert result["phone_transport"] == "shell" and result["rpc_pid"] == "1111"
assert "install" not in calls and "agent_start" not in calls
assert cli._phone_cache_load()[SERIAL]["shell_bind"] == "ok"
ok("selection: shell ok")

# 7b. Shell blocked + agent installed: fall back to agent.
state = reset_fakes()
state["shell_blocked"] = True
result = cli._phone_setup(CONFIG, "auto")
assert result["phone_transport"] == "agent" and result["agent_pid"] == 4242
assert result["agent_host"] == "127.0.0.1" and "install" not in calls
assert cli._phone_cache_load()[SERIAL]["shell_bind"] == "blocked"
ok("selection: shell blocked + agent ok")

# 7c. Install needed (missing, then old version): install, then agent.
for start_version in (None, 5):
    state = reset_fakes()
    state["shell_blocked"] = True
    state["version"] = start_version
    result = cli._phone_setup(CONFIG, "auto")
    assert result["phone_transport"] == "agent", start_version
    assert calls.get("install") == 1, start_version
ok("selection: install needed (missing + old version)")

# 7d. Agent dead after START: TF-ORCH-019, plain-English fix.
state = reset_fakes()
state["shell_blocked"] = True
state["agent_dead"] = True
try:
    cli._phone_setup(CONFIG, "auto")
    raise AssertionError("dead agent accepted")
except TFError as e:
    assert e.code == "TF-ORCH-019" and "tap Start" in e.fix
ok("selection: agent dead -> TF-ORCH-019")

# 7e. Install failure: TF-ORCH-018 propagates.
state = reset_fakes()
state["shell_blocked"] = True
state["version"] = None
state["install_fails"] = True
try:
    cli._phone_setup(CONFIG, "auto")
    raise AssertionError("failed install accepted")
except TFError as e:
    assert e.code == "TF-ORCH-018"
ok("selection: install failure -> TF-ORCH-018")

# 7f. Running agent reused before trying shell.
state = reset_fakes()
state["agent_already_running"] = True
result = cli._phone_setup(CONFIG, "auto")
assert result["phone_transport"] == "agent"
assert "shell_start" not in calls and "agent_start" not in calls
ok("selection: reuse running agent")

# 7g. Cache says blocked: shell attempt skipped entirely.
state = reset_fakes()
cli._phone_cache_update(SERIAL, shell_bind="blocked")
result = cli._phone_setup(CONFIG, "auto")
assert result["phone_transport"] == "agent" and "shell_start" not in calls
ok("selection: cache skips doomed shell attempt")

# 7h. Cache is a hint: agent fails, shell retry succeeds (OS fixed bind).
state = reset_fakes()
state["agent_dead"] = True
cli._phone_cache_update(SERIAL, shell_bind="blocked")
result = cli._phone_setup(CONFIG, "auto")
assert result["phone_transport"] == "shell"
assert cli._phone_cache_load()[SERIAL]["shell_bind"] == "ok"
ok("selection: cache hint, shell retry after agent failure")

# 7i. Forced shell on a blocked phone: clear error, no install.
state = reset_fakes()
state["shell_blocked"] = True
try:
    cli._phone_setup(CONFIG, "shell")
    raise AssertionError("forced shell on blocked phone accepted")
except TFError as e:
    assert e.code == "TF-ORCH-008" and "install" not in calls
ok("selection: forced shell blocked -> TF-ORCH-008")

# 7j. Forced agent: shell never tried.
state = reset_fakes()
result = cli._phone_setup(CONFIG, "agent")
assert result["phone_transport"] == "agent" and "shell_start" not in calls
ok("selection: forced agent")

# 8. Crash recovery: stale "starting" -> failed; stale "up" allows model switch.
import argparse  # noqa: E402
from orchestrator import model_registry, process_manager as pm  # noqa: E402
_orig_state_file = pm.STATE_FILE
_orig_reg_file = model_registry.REGISTRY_FILE
try:
    pm.STATE_FILE = tmp / "state.json"
    pm.save_state({"status": "starting", "model": "14B", "llama_pid": 999999, "server_port": 18999})
    st = cli.do_status(None)
    assert st["status"] == "failed" and "stale starting" in st["reason"], st
    pm.save_state({"status": "up", "model": "Qwen2.5-14B-Instruct-Q4_K_M.gguf",
                   "llama_pid": 999999, "server_port": 18999, "spec": False})
    res = cli._do_up(argparse.Namespace(model="3B", cpu_only=False, force_split=False,
                                        no_phone=False, dry_run=False, tensor_split=None, spec=False))
    assert res["status"] == "ready", res
    model_registry.REGISTRY_FILE = tmp / "dirs.json"
    dpath = tmp / "SampleModels"
    dpath.mkdir()
    model_registry.add_dir(str(dpath))
    model_registry.remove_dir(str(dpath).lower())
    assert model_registry.load_dirs() == []
finally:
    pm.STATE_FILE = _orig_state_file
    model_registry.REGISTRY_FILE = _orig_reg_file
ok("stale state recovery + registry case-safe remove")

# 9. Batch 3: shell_bind_probe uses config port (18080, not 50053);
# _wait_agent_running ignores wrong-port status; device_issue names
# unauthorized / multi-device; _reusable_agent checks ggml_build.
_orig_shell = adb.shell
_orig_run_adb = adb.run_adb
try:
    seen_cmd = []
    adb.shell = lambda cfg, cmd, timeout=15: (seen_cmd.append(cmd) or "probe:124")
    assert adb.shell_bind_probe({"ports": {"rpc_server": 18080}}) is True
    assert "-p 18080" in seen_cmd[-1], seen_cmd[-1]
    adb.run_adb = lambda cfg, args, timeout=15: "List of devices attached\nAAA\tunauthorized\n"
    err = adb.device_issue({"phone": {"serial": ""}})
    assert err is not None and err.code == "TF-ADB-001" and "unauthorized" in err.message.lower()
    adb.run_adb = lambda cfg, args, timeout=15: "List of devices attached\nAAA\tdevice\nBBB\tdevice\n"
    err2 = adb.device_issue({"phone": {"serial": ""}})
    assert err2 is not None and "Multiple phones" in err2.message
finally:
    adb.shell = _orig_shell
    adb.run_adb = _orig_run_adb

_orig_as = adb.agent_status
try:
    adb.agent_status = lambda cfg: running_status(port=50052)
    assert cli._wait_agent_running({"ports": {"rpc_server": 18080}}, 0.1) is None
    adb.agent_status = lambda cfg: running_status(port=18080, ggml_build="b9999")
    assert cli._reusable_agent({"ports": {"rpc_server": 18080}}) is None
finally:
    adb.agent_status = _orig_as
ok("18080 bind probe + agent port/build check + device_issue")

print("test_agent_transport: ALL " + str(checks) + " PASS")
