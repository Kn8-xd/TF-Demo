"""Watchdog full-stack recovery tests (hermetic): mock full recovery (shell),
proof-gate failure (TF-ORCH-016), down-race mid-recovery + guards, and
agent transport full recovery on 18080. No phone, no live stack."""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time as real_time
from pathlib import Path

os.environ["TETHERFLOW_MOCK"] = "2"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from orchestrator import adb, cli, process_manager as pm, watchdog  # noqa: E402
from orchestrator.errors import TFError  # noqa: E402

checks = 0
SAVED_ARGS = [
    "--host", "127.0.0.1", "--port", "8080", "-m", "models/qwen14b.gguf",
    "-ngl", "24", "--rpc", "127.0.0.1:18080", "--tensor-split", "4,20",
    "-md", "models/qwen0.5b.gguf", "--draft-max", "2", "-devd", "CUDA0", "-ngld", "99",
]


def ok(label):
    global checks
    checks += 1
    print(str(checks) + ". " + label + ": PASS")


class FakeClock:
    def __init__(self, on_sleep=None):
        self.now = real_time.time()
        self.sleeps = []
        self.on_sleep = on_sleep

    def time(self):
        return self.now

    def sleep(self, secs):
        self.sleeps.append(round(secs, 3))
        self.now += secs
        if self.on_sleep:
            self.on_sleep(self)

    def strftime(self, fmt, *args):
        return real_time.strftime(fmt, *args)


def _setup_fake_exe(tmp):
    exe_path = tmp / "llama.cpp" / pm.llama_server_exe()
    exe_path.parent.mkdir(parents=True, exist_ok=True)
    exe_path.write_text("", encoding="utf-8")
    return exe_path


def _with_env(fn):
    tmp = Path(tempfile.mkdtemp())
    orig_root = watchdog.ROOT
    orig_state = pm.STATE_FILE
    orig_alert = watchdog.ALERT_PATH
    orig_lock = watchdog.LOCK_PATH
    orig_load_cfg = watchdog.load_config
    orig_wd_time = watchdog.time
    orig_cli_time = cli.time
    orig_healthy = watchdog._healthy
    orig_pid_alive = pm.pid_alive
    orig_port_in_use = pm.port_in_use
    orig_start_llama = pm.start_llama_server
    orig_stop_tree = pm.stop_pid_tree
    orig_stop_named = pm.stop_named_process
    orig_dev_present = adb.device_present
    orig_rpc_running = adb.rpc_server_running
    orig_start_rpc = adb.start_rpc_server
    orig_proof_rss = adb.phone_proof_rss_kb
    orig_agent_status = adb.agent_status
    orig_agent_start = adb.agent_start
    orig_agent_stop = adb.agent_stop
    orig_fwd_list = adb.forward_list
    orig_fwd_add = adb.forward_add
    orig_wait_health = cli.wait_health
    orig_first_token = cli.first_token
    orig_verify_proof = cli.verify_phone_proof
    orig_urlopen = cli.urllib.request.urlopen
    orig_cli_cfg = cli._config
    try:
        watchdog.ROOT = tmp
        pm.STATE_FILE = tmp / "state.json"
        watchdog.ALERT_PATH = tmp / "watchdog.json"
        watchdog.LOCK_PATH = tmp / "stack.lock"
        watchdog.load_config = lambda _p=None: {
            "ports": {"llama_server": 8080, "rpc_server": 18080, "backend": 8000},
            "phone": {"serial": ""},
        }
        _setup_fake_exe(tmp)
        fn(tmp)
    finally:
        watchdog.ROOT = orig_root
        pm.STATE_FILE = orig_state
        watchdog.ALERT_PATH = orig_alert
        watchdog.LOCK_PATH = orig_lock
        watchdog.load_config = orig_load_cfg
        watchdog.time = orig_wd_time
        cli.time = orig_cli_time
        watchdog._healthy = orig_healthy
        pm.pid_alive = orig_pid_alive
        pm.port_in_use = orig_port_in_use
        pm.start_llama_server = orig_start_llama
        pm.stop_pid_tree = orig_stop_tree
        pm.stop_named_process = orig_stop_named
        adb.device_present = orig_dev_present
        adb.rpc_server_running = orig_rpc_running
        adb.start_rpc_server = orig_start_rpc
        adb.phone_proof_rss_kb = orig_proof_rss
        adb.agent_status = orig_agent_status
        adb.agent_start = orig_agent_start
        adb.agent_stop = orig_agent_stop
        adb.forward_list = orig_fwd_list
        adb.forward_add = orig_fwd_add
        cli.wait_health = orig_wait_health
        cli.first_token = orig_first_token
        cli.verify_phone_proof = orig_verify_proof
        cli.urllib.request.urlopen = orig_urlopen
        cli._config = orig_cli_cfg


def _seed_split_run(run_dir, transport="shell", rpc_pid="222"):
    run_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "model": "qwen14b.gguf",
        "mode": "split",
        "llama_pid": 111,
        "rpc_pid": rpc_pid,
        "phone_transport": transport,
        "server_port": 8080,
        "rpc_port": 18080,
        "server_args": list(SAVED_ARGS),
        "phone_layers": 4,
        "expected_proof_kb": 665600,
        "model_size_gb": 8.99,
        "first_tokens": "Paris",
        "phone_vm_rss_kb": 665600,
        "run_dir": str(run_dir),
    }
    if transport == "agent":
        record["agent_pid"] = rpc_pid
        record["agent_host"] = "127.0.0.1"
    (run_dir / "run.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    state = dict(record)
    state["status"] = "up"
    pm.save_state(state)


# 1. Mock full recovery (shell): exact step order, state+run.json updated,
#    stale alert cleared, prompt loss logged, and NO retry on 2nd death.
def t_full_recovery_shell(tmp):
    run_dir = tmp / "run_shell"
    _seed_split_run(run_dir, transport="shell", rpc_pid="222")
    watchdog.ALERT_PATH.write_text('{"message": "stale"}', encoding="utf-8")

    clock = FakeClock()
    watchdog.time = clock
    cli.time = clock
    events = []
    live_pids = {111, os.getpid()}
    rpc_state = {"up": False, "pid": "222"}
    forwards = []
    checks_after = {"recovered_alert_cleared": None, "polls": 0, "state_snapshot": None}

    pm.pid_alive = lambda pid: pid in live_pids
    watchdog._healthy = lambda p: 333 in live_pids and p == 8080
    pm.port_in_use = lambda port, timeout=1: (
        (111 in live_pids or 333 in live_pids) if port == 8080 else rpc_state["up"]
    )
    adb.device_present = lambda _cfg: True

    def fake_stop_tree(pid):
        events.append(("stop_llama", pid))
        live_pids.discard(pid)

    def fake_start_rpc(_cfg):
        events.append(("start_rpc", _cfg["ports"]["rpc_server"]))
        rpc_state["up"] = True
        rpc_state["pid"] = "999"
        return "999"

    def fake_start_llama(exe, args, log_path):
        events.append(("start_llama", list(args)))
        assert exe == tmp / "llama.cpp" / pm.llama_server_exe(), exe
        assert args == SAVED_ARGS, args
        live_pids.add(333)
        return 333

    def fake_wait_health(port, timeout, config=None, rpc_port=None, llama_pid=None, abort_fn=None):
        events.append(("wait_health", port, llama_pid))
        assert port == 8080 and llama_pid == 333 and rpc_port == 18080
        assert abort_fn is not None and abort_fn() is False
        return True

    def fake_first_token(port):
        events.append(("first_token", port))
        return "Paris."

    def fake_proof_rss(_cfg, transport):
        events.append(("proof", transport))
        return 670000

    def fake_rpc_running(_cfg):
        checks_after["polls"] += 1
        if checks_after["polls"] == 2 and rpc_state["up"]:
            # Snapshot state/run.json/alert right after recovery, then simulate a 2nd death.
            checks_after["recovered_alert_cleared"] = not watchdog.ALERT_PATH.exists()
            checks_after["state_snapshot"] = pm.load_state()
            rpc_state["up"] = False
            return ""
        return rpc_state["pid"] if rpc_state["up"] else ""

    pm.stop_pid_tree = fake_stop_tree
    adb.start_rpc_server = fake_start_rpc
    adb.forward_list = lambda _cfg: list(forwards)
    adb.forward_add = lambda _cfg, p: (
        events.append(("forward", p)),
        forwards.append(("tcp:" + str(p), "tcp:" + str(p))),
    )
    pm.start_llama_server = fake_start_llama
    cli.wait_health = fake_wait_health
    cli.first_token = fake_first_token
    adb.phone_proof_rss_kb = fake_proof_rss
    adb.rpc_server_running = fake_rpc_running

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = watchdog.main()

    out = buf.getvalue()
    assert rc == 1, rc  # 2nd death must NOT retry recovery -> alerts & exits 1
    assert "in-flight prompt is lost" in out, out
    assert "full-stack recovery succeeded" in out, out
    assert events == [
        ("stop_llama", 111),
        ("start_rpc", 18080),
        ("forward", 18080),
        ("start_llama", SAVED_ARGS),
        ("wait_health", 8080, 333),
        ("first_token", 8080),
        ("proof", "shell"),
    ], events
    assert checks_after["recovered_alert_cleared"] is True
    snap = checks_after["state_snapshot"]
    assert snap["llama_pid"] == 333 and snap["rpc_pid"] == "999" and snap.get("recovered_at")
    run_after = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert run_after["llama_pid"] == 333 and run_after["rpc_pid"] == "999"
    assert run_after["first_tokens"] == "Paris." and run_after["phone_vm_rss_kb"] == 670000
    assert watchdog.ALERT_PATH.exists()  # Alert created when 2nd death fails with no retry.


_with_env(t_full_recovery_shell)
ok("mock full recovery (shell) + single-attempt enforcement")


# 2. Proof-gate failure (TF-ORCH-016): kills new llama-server, preserves alert, exits 1.
def t_proof_gate_failure(tmp):
    run_dir = tmp / "run_proof_fail"
    _seed_split_run(run_dir, transport="shell", rpc_pid="222")
    clock = FakeClock()
    watchdog.time = clock
    cli.time = clock

    stopped = []
    rpc_starts = {"n": 0}
    llama_starts = {"n": 0}
    live_pids = {111}

    pm.pid_alive = lambda pid: pid in live_pids
    watchdog._healthy = lambda _p: 444 in live_pids
    pm.port_in_use = lambda port, timeout=1: (
        (111 in live_pids or 444 in live_pids) if port == 8080 else True
    )
    adb.device_present = lambda _cfg: True
    adb.rpc_server_running = lambda _cfg: ""
    adb.forward_list = lambda _cfg: [("tcp:18080", "tcp:18080")]
    pm.stop_pid_tree = lambda pid: (stopped.append(pid), live_pids.discard(pid))
    adb.start_rpc_server = lambda _cfg: (rpc_starts.__setitem__("n", rpc_starts["n"] + 1), "999")[1]

    def fake_start_llama(_exe, _args, _log):
        llama_starts["n"] += 1
        live_pids.add(444)
        return 444

    pm.start_llama_server = fake_start_llama
    cli.wait_health = lambda *a, **kw: True
    cli.first_token = lambda _p: "?"
    # Real verify_phone_proof checks >= 50% of 665600 KB; 102400 KB must raise TF-ORCH-016.
    adb.phone_proof_rss_kb = lambda _cfg, _tr: 102400

    rc = watchdog.main()
    assert rc == 1, rc
    assert rpc_starts["n"] == 1 and llama_starts["n"] == 1  # Zero retry loop
    assert stopped == [111, 444], stopped  # Old AND newly spawned llama-server stopped
    assert watchdog.ALERT_PATH.exists()
    alert = json.loads(watchdog.ALERT_PATH.read_text(encoding="utf-8"))
    assert "recovery failed" in alert["message"] and "phone proof too small" in alert["message"], alert


_with_env(t_proof_gate_failure)
ok("proof-gate failure stops new llama-server + preserves alert + exits 1")


# 3. Down-race mid-recovery & guards: lock blocks recovery, state cleared during
#    wait_health aborts & stops new llama without alert, pure llama death never restarts.
def t_down_races(tmp):
    run_dir = tmp / "run_race"
    _seed_split_run(run_dir, transport="shell", rpc_pid="222")
    counts = {"starts": 0, "stops": []}

    pm.pid_alive = lambda pid: pid in (111, os.getpid())
    watchdog._healthy = lambda _p: True
    pm.port_in_use = lambda port, timeout=1: port == 18080
    adb.device_present = lambda _cfg: True
    adb.forward_list = lambda _cfg: [("tcp:18080", "tcp:18080")]
    adb.start_rpc_server = lambda _cfg: (counts.__setitem__("starts", counts["starts"] + 1), "999")[1]
    pm.stop_pid_tree = lambda pid: counts["stops"].append(pid)

    # 3a. Lock held by down -> _recover_full_stack aborts immediately.
    watchdog.LOCK_PATH.write_text(str(os.getpid()), encoding="utf-8")
    outcome, _ = watchdog._recover_full_stack(
        {"ports": {"rpc_server": 18080}}, pm.load_state(), 8080, 18080)
    assert outcome == "aborted" and counts["starts"] == 0 and counts["stops"] == []
    watchdog.LOCK_PATH.unlink()

    # 3b. Concurrent `down` clears state mid-wait_health -> aborts, kills new llama 555, no alert.
    live_3b = {111, os.getpid()}
    pm.pid_alive = lambda pid: pid in live_3b
    pm.start_llama_server = lambda _e, _a, _l: (live_3b.add(555), 555)[1]
    adb.rpc_server_running = lambda _cfg: ""

    def clear_state_mid_health(*_a, **_kw):
        # Clear state on 2nd urlopen inside real cli.wait_health.
        pm.clear_state()
        raise OSError("not ready")

    cli.urllib.request.urlopen = clear_state_mid_health
    clock = FakeClock()
    watchdog.time = clock
    cli.time = clock

    rc = watchdog.main()
    assert rc == 0, rc
    assert counts["stops"] == [111, 555], counts["stops"]
    assert not watchdog.ALERT_PATH.exists()
    assert pm.load_state() is None

    # 3c. Pure llama-server crash (rpc_ok=True) -> never restarts llama or phone RPC.
    _seed_split_run(run_dir, transport="shell", rpc_pid="222")
    counts = {"starts": 0, "stops": []}
    watchdog.time = FakeClock()
    watchdog._healthy = lambda _p: False
    pm.pid_alive = lambda _pid: False
    adb.rpc_server_running = lambda _cfg: "222"
    rc2 = watchdog.main()
    assert rc2 == 1 and counts["starts"] == 0 and counts["stops"] == []
    assert watchdog.ALERT_PATH.exists()

    # 3d. _do_down stops watchdog BEFORE killing llama-server.
    order = []
    run_dir2 = tmp / "run_down_order"
    run_dir2.mkdir()
    pm.save_state({
        "status": "up", "mode": "laptop_only", "llama_pid": 555,
        "watchdog_pid": 666, "server_port": 18998, "run_dir": str(run_dir2),
    })
    cli._config = lambda: {"ports": {"llama_server": 18998, "rpc_server": 18997}, "phone": {}}
    pm.pid_alive = lambda pid: pid == 555
    pm.port_in_use = lambda port, timeout=1: False
    adb.device_present = lambda _cfg: False
    adb.forward_list = lambda _cfg: []
    pm.stop_named_process = lambda pid, _imgs: order.append(("watchdog", pid))
    pm.stop_pid_tree = lambda pid: order.append(("llama", pid))
    cli._do_down(argparse.Namespace(force=False))
    assert order == [("watchdog", 666), ("llama", 555)], order


_with_env(t_down_races)
ok("down-race mid-recovery + llama-dead guard + do_down stops watchdog first")


# 4. Agent transport full recovery (--ei port 18080, clock-skew seq advance,
#    agent heartbeat proof poll, state + run.json updated).
def t_agent_full_recovery(tmp):
    run_dir = tmp / "run_agent"
    _seed_split_run(run_dir, transport="agent", rpc_pid=400)
    clock = FakeClock()
    watchdog.time = clock
    cli.time = clock

    ev = {"stopped_llama": [], "agent_stopped": 0, "started_port": None,
          "status_polls": 0, "proof_polls": 0}
    live_pids = {111}
    forwards = []
    skewed_ms = int(real_time.time() * 1000) - 60000

    pm.pid_alive = lambda pid: pid in live_pids
    watchdog._healthy = lambda _p: 777 in live_pids
    pm.port_in_use = lambda port, timeout=1: (
        (111 in live_pids or 777 in live_pids) if port == 8080 else ev["started_port"] == 18080
    )
    pm.stop_pid_tree = lambda pid: (ev["stopped_llama"].append(pid), live_pids.discard(pid))
    adb.device_present = lambda _cfg: True
    adb.forward_list = lambda _cfg: list(forwards)
    adb.forward_add = lambda _cfg, p: forwards.append(("tcp:" + str(p), "tcp:" + str(p)))

    def fake_agent_status(_cfg):
        ev["status_polls"] += 1
        if ev["started_port"] is None:
            return {"state": "stopped", "port": 18080}
        # Clean exit after post-recovery healthy poll.
        if 777 in live_pids and ev["status_polls"] >= 5:
            pm.clear_state()
        return {
            "state": "running", "port": ev["started_port"], "pid": 888,
            "host": "127.0.0.1", "heartbeat_seq": ev["status_polls"],
            "updated_at_ms": skewed_ms,
        }

    def fake_proof_rss(_cfg, transport):
        assert transport == "agent"
        ev["proof_polls"] += 1
        # Simulate 2s agent heartbeat lag on 1st read before landing on 2nd read.
        return 0 if ev["proof_polls"] == 1 else 665600

    adb.agent_status = fake_agent_status
    adb.agent_stop = lambda _cfg: ev.__setitem__("agent_stopped", ev["agent_stopped"] + 1)
    adb.agent_start = lambda cfg: ev.__setitem__("started_port", cfg["ports"]["rpc_server"])
    pm.start_llama_server = lambda _e, args, _l: (assert_args(args), live_pids.add(777), 777)[2]
    cli.wait_health = lambda *a, **kw: True
    cli.first_token = lambda _p: "Paris."
    adb.phone_proof_rss_kb = fake_proof_rss

    def assert_args(args):
        assert args == SAVED_ARGS, args

    rc = watchdog.main()
    assert rc == 0, rc
    assert ev["stopped_llama"] == [111]
    assert ev["agent_stopped"] == 1 and ev["started_port"] == 18080
    assert ev["proof_polls"] == 2
    run_after = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert run_after["llama_pid"] == 777 and run_after["rpc_pid"] == 888
    assert run_after["agent_pid"] == 888 and run_after["phone_vm_rss_kb"] == 665600
    assert not watchdog.ALERT_PATH.exists()


_with_env(t_agent_full_recovery)
ok("agent full recovery on 18080 + heartbeat proof poll")

print("test_watchdog: ALL " + str(checks) + " PASS")
