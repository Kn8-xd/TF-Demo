"""Batch 2 regression tests (hermetic: process lifecycle, locks, modes, backend jobs)."""
import argparse
import inspect
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["TETHERFLOW_MOCK"] = "2"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
import backend.app as app_mod  # noqa: E402
import backend.jobs as jobs_mod  # noqa: E402
from orchestrator import adb, cli, process_manager as pm  # noqa: E402
from orchestrator.errors import TFError  # noqa: E402

checks = 0


def ok(label):
    global checks
    checks += 1
    print(str(checks) + ". " + label + ": PASS")


# 1. pm.port_in_use default timeout=0.2, PID-reuse safety, and psutil clean termination.
sig = inspect.signature(pm.port_in_use)
assert sig.parameters["timeout"].default == 0.2, sig

# Find a guaranteed free loopback port and assert port_in_use returns False quickly.
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.bind(("127.0.0.1", 0))
free_port = s.getsockname()[1]
s.close()
assert pm.port_in_use(free_port) is False

if sys.platform.startswith("win"):
    assert pm.is_llama_pid(os.getpid()) is False
    # Reused PID safeguard: calling stop_pid_tree on our own python.exe PID must do nothing.
    pm.stop_pid_tree(os.getpid())
    assert pm.pid_alive(os.getpid()) is True

# Spawn a harmless child python process; mismatched image leaves it alive, matched kills it cleanly.
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
try:
    assert pm.pid_alive(child.pid) is True
    if sys.platform.startswith("win"):
        pm.stop_named_process(child.pid, ["not-a-python.exe"])
        assert child.poll() is None
    child_exe = Path(sys.executable).name
    pm.stop_named_process(child.pid, [child_exe, "python.exe", "pythonw.exe"])
    rc = child.wait(timeout=3)
    assert rc is not None
    assert pm.pid_alive(child.pid) is False
finally:
    if child.poll() is None:
        child.kill()
        child.wait(timeout=2)
ok("process_manager fast port probe, PID-reuse guard, and psutil stop")


# 2. _StackLock fresh empty-file grace window vs stale dead-PID unlock + owner-checked __exit__.
with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    orig_root = cli.REPO_ROOT
    orig_pid_alive = pm.pid_alive
    try:
        cli.REPO_ROOT = tmp
        lock_file = tmp / ".tetherflow-stack.lock"

        # Empty lock modified right now (<1s): second acquirer must NOT treat it as stale.
        lock_file.write_text("", encoding="utf-8")
        try:
            with cli._StackLock():
                raise AssertionError("fresh empty lock should block concurrent acquirer")
        except TFError as e:
            assert e.code == "TF-ORCH-015", e

        # Aged empty lock (>= 2s): stale recovery unlinks and acquires cleanly.
        old = time.time() - 5.0
        os.utime(lock_file, (old, old))
        with cli._StackLock() as lk:
            assert lock_file.read_text(encoding="utf-8") == str(os.getpid())
            # Simulate another owner replacing lock: __exit__ must NOT unlink someone else's lock.
            lock_file.write_text("99999999", encoding="utf-8")
        assert lock_file.exists() and lock_file.read_text(encoding="utf-8") == "99999999"
        lock_file.unlink()

        # Stale dead-PID lock is replaced cleanly and unlinked on exit.
        lock_file.write_text("99999999", encoding="utf-8")
        pm.pid_alive = lambda _pid: False
        with cli._StackLock():
            assert lock_file.read_text(encoding="utf-8") == str(os.getpid())
        assert not lock_file.exists()
    finally:
        cli.REPO_ROOT = orig_root
        pm.pid_alive = orig_pid_alive
ok("_StackLock fresh-empty race protection and owner-verified unlock")


# 3. Contradictory mode flags + --no-phone idempotency check against live split stack.
for kwargs in (
    dict(model="3B", cpu_only=False, force_split=True, no_phone=True, tensor_split=None, spec=False),
    dict(model="3B", cpu_only=False, force_split=False, no_phone=True, tensor_split="0.25,0.75", spec=False),
    dict(model="3B", cpu_only=True, force_split=True, no_phone=False, tensor_split=None, spec=False),
):
    try:
        cli._do_up(argparse.Namespace(**kwargs))
        raise AssertionError("expected TF-ORCH-017 for " + str(kwargs))
    except TFError as e:
        assert e.code == "TF-ORCH-017", (kwargs, e)

orig_load = pm.load_state
orig_live = cli._stack_is_live
orig_cfg = cli._config
try:
    cli._config = lambda: {"ports": {"llama_server": 18991, "rpc_server": 18992},
                           "spec": {"enabled": False}, "paths": {"models_dir": "models"}}
    pm.load_state = lambda: {"status": "up", "mode": "split", "model": "Qwen2.5-3B-Instruct-Q4_K_M.gguf",
                             "spec": False, "server_port": 18991}
    cli._stack_is_live = lambda _s, _c: True
    try:
        cli._do_up(argparse.Namespace(model="3B", cpu_only=False, force_split=False,
                                      no_phone=True, tensor_split=None, spec=False, dry_run=False))
        raise AssertionError("expected TF-ORCH-017 when --no-phone called on live split stack")
    except TFError as e:
        assert e.code == "TF-ORCH-017" and "--no-phone" in e.message, e
finally:
    pm.load_state = orig_load
    cli._stack_is_live = orig_live
    cli._config = orig_cfg
ok("_do_up rejects conflicting --no-phone/--cpu-only/--force-split combinations")


# 4. _do_down batches shell rpc-server stop + wake_prior whitelist restore into 1 adb.shell call.
with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    orig_state = pm.STATE_FILE
    orig_root = cli.REPO_ROOT
    orig_cfg = cli._config
    orig_dev = adb.device_present
    orig_sh = adb.shell
    orig_fl = adb.forward_list
    orig_port = pm.port_in_use
    orig_stop_w = pm.stop_named_process
    orig_stop_l = pm.stop_pid_tree
    orig_alive = pm.pid_alive
    try:
        pm.STATE_FILE = tmp / ".state.json"
        cli.REPO_ROOT = tmp
        pm.save_state({
            "status": "up", "mode": "split", "llama_pid": 0, "watchdog_pid": 0,
            "server_port": 18993, "wake_prior": "malicious;rm",
        })
        cli._config = lambda: {"ports": {"llama_server": 18993, "rpc_server": 18994}, "phone": {}}
        adb.device_present = lambda _c: True
        shell_cmds = []
        adb.shell = lambda _c, cmd: (shell_cmds.append(cmd), "killed:4321\n")[1]
        adb.forward_list = lambda _c: []
        pm.port_in_use = lambda _p, timeout=0.2: False
        pm.stop_named_process = lambda _p, _n: None
        pm.stop_pid_tree = lambda _p: None
        pm.pid_alive = lambda _p: False
        res = cli._do_down(argparse.Namespace(force=False))
        assert res["status"] == "down"
        assert len(shell_cmds) == 1, shell_cmds
        assert "pidof rpc-server" in shell_cmds[0] and "stay_on_while_plugged_in 0" in shell_cmds[0], shell_cmds[0]
        assert "malicious" not in shell_cmds[0]
        assert pm.load_state() is None
    finally:
        pm.STATE_FILE = orig_state
        cli.REPO_ROOT = orig_root
        cli._config = orig_cfg
        adb.device_present = orig_dev
        adb.shell = orig_sh
        adb.forward_list = orig_fl
        pm.port_in_use = orig_port
        pm.stop_named_process = orig_stop_w
        pm.stop_pid_tree = orig_stop_l
        pm.pid_alive = orig_alive
ok("_do_down batches shell stop + whitelisted wake_prior restore into one ADB call")


# 5. Backend api_stop / api_reset serialization & TF-ORCH-015 preservation.
client = TestClient(app_mod.app, raise_server_exceptions=False)
orig_down = jobs_mod.do_down
orig_stat = jobs_mod.do_status
orig_job = jobs_mod._job
try:
    jobs_mod.do_status = lambda _a: {"status": "down"}
    # Seed a non-starting active job record and simulate CLI holding _StackLock (TF-ORCH-015).
    with jobs_mod._lock:
        jobs_mod._job = {"job_id": "abcd1234", "status": "ready", "model": "3B"}
    jobs_mod.do_down = lambda _a: (_ for _ in ()).throw(
        TFError("TF-ORCH-015", "another up/down is already running.", "wait"))
    r_reset_lock = client.post("/api/reset", json={})
    assert r_reset_lock.status_code == 409 and r_reset_lock.json()["error"] == "TF-ORCH-015", r_reset_lock.text
    assert jobs_mod.get_job()["job_id"] == "abcd1234"  # job record NOT wiped on lock conflict!

    # Starting job rejects both /api/stop and /api/reset with 409 TF-API-002.
    with jobs_mod._lock:
        jobs_mod._job = {"job_id": "abcd1234", "status": "starting", "model": "3B"}
    assert client.post("/api/stop", json={}).status_code == 409
    assert client.post("/api/reset", json={}).status_code == 409

    # Non-lock cleanup failure during force reset still clears job and returns {"status": "reset"}.
    with jobs_mod._lock:
        jobs_mod._job = {"job_id": "abcd1234", "status": "ready", "model": "3B"}
    jobs_mod.do_down = lambda _a: (_ for _ in ()).throw(
        TFError("TF-ORCH-005", "port busy", "retry"))
    r_reset_ok = client.post("/api/reset", json={})
    assert r_reset_ok.status_code == 200 and r_reset_ok.json()["status"] == "reset"
    assert jobs_mod.get_job() is None

    # Serialized stop_or_reset blocks start_job until do_down releases _lifecycle_lock.
    entered_down = threading.Event()
    release_down = threading.Event()
    events = []

    def _slow_down(_a):
        entered_down.set()
        release_down.wait(timeout=2)
        events.append("down_done")
        return {"status": "down", "server_port": 8080, "rpc_port": 18080}

    jobs_mod.do_down = _slow_down
    jobs_mod.do_status = lambda _a: {"status": "up"}
    t_stop = threading.Thread(target=lambda: jobs_mod.stop_or_reset(force=False))
    t_stop.start()
    assert entered_down.wait(timeout=2)

    t_start = threading.Thread(target=lambda: (
        jobs_mod.start_job("3B"),
        events.append("start_returned"),
    ))
    t_start.start()
    time.sleep(0.05)
    assert events == [], "start_job returned while stop_or_reset still held _lifecycle_lock: " + str(events)
    release_down.set()
    t_stop.join(timeout=2)
    t_start.join(timeout=2)
    assert events == ["down_done", "start_returned"], events
finally:
    jobs_mod.do_down = orig_down
    jobs_mod.do_status = orig_stat
    with jobs_mod._lock:
        jobs_mod._job = orig_job
ok("backend stop_or_reset serializes against start_job and preserves job on TF-ORCH-015")

print("test_batch2: ALL " + str(checks) + " PASS")
