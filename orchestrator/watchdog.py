"""Watchdog: polls the running stack and performs at most one full-stack
recovery if phone RPC dies in split mode (shell or agent). Never loops on
failure, never restarts pure llama-server crashes, and never fights `down`."""

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config_loader import load_config  # noqa: E402
from orchestrator import adb, cli, process_manager as pm  # noqa: E402
from orchestrator.errors import TFError  # noqa: E402
from orchestrator.transport import AdbForward  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ALERT_PATH = ROOT / ".tetherflow-watchdog.json"
LOCK_PATH = ROOT / ".tetherflow-stack.lock"
SETTLE_SECONDS = 1
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_ORIG_URLOPEN = urllib.request.urlopen


def _log(msg):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    print("[" + stamp + "] [watchdog] " + msg, flush=True)


def _urlopen_local(url_or_req, timeout=3):
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        return urllib.request.urlopen(url_or_req, timeout=timeout)
    return _DIRECT_OPENER.open(url_or_req, timeout=timeout)


def _healthy(port):
    try:
        with _urlopen_local("http://127.0.0.1:" + str(port) + "/health", timeout=3) as r:
            if r.status != 200:
                return False
            body = json.loads(r.read().decode("utf-8"))
            return body.get("status") == "ok"
    except Exception:
        return False


def _lock_held():
    """True when an active up/down holds .tetherflow-stack.lock."""
    if not LOCK_PATH.exists():
        return False
    owner = cli._read_lock_owner(LOCK_PATH, wait_fresh=False)
    if owner is None:
        return True  # freshly created empty lock or mid-write
    return bool(pm.pid_alive(owner))


def _down_or_changed(expected_run_dir):
    """True when `down` ran, a new run replaced this one, or stack lock is held."""
    if _lock_held():
        return True
    fresh = pm.load_state()
    if not fresh or fresh.get("status") != "up":
        return True
    return fresh.get("run_dir") != expected_run_dir


def _llama_alive(state, server_port):
    """True when llama-server PID is alive and /health reports ok."""
    llama_pid = state.get("llama_pid")
    if llama_pid and not pm.pid_alive(llama_pid):
        return False
    return _healthy(server_port)


def _sleep_guard(seconds, expected_run_dir):
    """Sleep up to `seconds`, returning False early if shutdown begins."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if _down_or_changed(expected_run_dir):
            return False
        time.sleep(min(0.25, max(0.0, deadline - time.time())))
    return not _down_or_changed(expected_run_dir)


def _record_own_pid(state):
    """Record our PID in the state file so the next `up` / `down` can stop a
    stale watchdog. Re-reads state first so a `down` in between is never
    overwritten."""
    try:
        if _lock_held():
            return False
        fresh = pm.load_state()
        if not fresh or fresh.get("status") != "up":
            return False
        if fresh.get("run_dir") != state.get("run_dir"):
            return False
        fresh["watchdog_pid"] = os.getpid()
        pm.save_state(fresh)
        return True
    except Exception:
        return False


def _update_state_fields(expected_run_dir, fields):
    """Persist selected state fields if the same run is still up."""
    if _down_or_changed(expected_run_dir):
        return False
    fresh = pm.load_state()
    if not fresh or fresh.get("status") != "up" or fresh.get("run_dir") != expected_run_dir:
        return False
    fresh.update(fields)
    pm.save_state(fresh)
    return True


def _agent_ok(config, rpc_port, last_agent_seq):
    """(ok, new_last_seq) for companion agent transport.
    When clock skew exceeds max_age_ms on the very first poll (last_agent_seq is
    None), seed last_agent_seq once and wait for the next heartbeat tick instead
    of false-triggering full-stack recovery 2s after `up`."""
    status = adb.agent_status(config)
    seq = status.get("heartbeat_seq") if status else None
    seq_ok = isinstance(seq, int) and last_agent_seq is not None and seq > last_agent_seq
    new_seq = seq if isinstance(seq, int) else last_agent_seq
    if not status or status.get("state") != "running":
        return False, new_seq
    if status.get("port") not in (None, rpc_port):
        return False, new_seq
    if adb.agent_status_fresh(status, max_age_ms=10000) or seq_ok:
        return True, new_seq
    if last_agent_seq is None and isinstance(seq, int):
        return True, seq
    return False, new_seq


def _restart_agent_once(config, expected_run_dir, rpc_port):
    """Stop any stale agent process, send START --ei port <rpc_port>, poll until running."""
    try:
        adb.agent_stop(config)
    except TFError:
        pass
    if not _sleep_guard(0.5, expected_run_dir):
        return None
    adb.agent_start(config)
    deadline = time.time() + 10
    first_seq = None
    while time.time() < deadline:
        if _down_or_changed(expected_run_dir):
            return None
        status = adb.agent_status(config)
        if status and status.get("state") == "running" and status.get("port") in (None, rpc_port):
            seq = status.get("heartbeat_seq")
            if first_seq is None and isinstance(seq, int):
                first_seq = seq
            seq_ok = isinstance(seq, int) and isinstance(first_seq, int) and seq > first_seq
            if adb.agent_status_fresh(status) or seq_ok:
                return status.get("pid"), status.get("host"), seq
        if not _sleep_guard(0.5, expected_run_dir):
            return None
    raise TFError("TF-ORCH-019", "agent did not reach running on :" + str(rpc_port) + " within 10s.")


def _read_run_json(run_dir):
    if not run_dir:
        return {}
    path = Path(run_dir) / "run.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _launch_spec(state, expected_run_dir):
    """Load exact llama-server launch args and proof target from state or run.json."""
    run_data = _read_run_json(expected_run_dir)
    server_args = state.get("server_args") or run_data.get("server_args")
    if not server_args or not isinstance(server_args, list):
        raise TFError("TF-ORCH-006", "missing saved llama-server launch args for recovery.")
    phone_layers = state.get("phone_layers")
    if phone_layers is None:
        phone_layers = run_data.get("phone_layers", 0)
    expected_kb = state.get("expected_proof_kb")
    if expected_kb is None:
        expected_kb = run_data.get("expected_proof_kb", 0)
    size_gb = state.get("model_size_gb")
    if size_gb is None:
        size_gb = run_data.get("model_size_gb", 0)
    return {
        "server_args": list(server_args),
        "phone_layers": int(phone_layers or 0),
        "expected_kb": int(expected_kb or 0),
        "size_gb": float(size_gb or 0),
    }


def _wait_port_free(port, expected_run_dir, timeout=5):
    """Wait briefly for stopped llama-server to release its TCP port."""
    deadline = time.time() + timeout
    while pm.port_in_use(port):
        if _down_or_changed(expected_run_dir):
            return False
        if time.time() >= deadline:
            raise TFError("TF-ORCH-003", "port :" + str(port) + " remained busy after stopping llama-server.")
        if not _sleep_guard(0.5, expected_run_dir):
            return False
    return True


def _restart_phone_transport(config, transport, expected_run_dir, rpc_port):
    if transport == "agent":
        res = _restart_agent_once(config, expected_run_dir, rpc_port)
        if res is None:
            return None
        return res
    return adb.start_rpc_server(config), None, None


def _abort_new_llama(new_llama_pid):
    if new_llama_pid:
        try:
            pm.stop_pid_tree(new_llama_pid)
        except Exception:
            pass


def _update_recovery_records(expected_run_dir, transport, new_llama_pid, new_rpc_pid,
                             agent_host, tokens, proof_kb):
    """Persist recovered PIDs, proof RSS, and tokens to state and run.json."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    fields = {"llama_pid": new_llama_pid, "rpc_pid": new_rpc_pid, "recovered_at": stamp}
    if transport == "agent":
        fields["agent_pid"] = new_rpc_pid
        if agent_host:
            fields["agent_host"] = agent_host
    if not _update_state_fields(expected_run_dir, fields):
        return False
    run_path = Path(expected_run_dir) / "run.json"
    if run_path.exists():
        try:
            record = json.loads(run_path.read_text(encoding="utf-8"))
            record.update(fields)
            record["first_tokens"] = tokens
            record["phone_vm_rss_kb"] = proof_kb
            cli._save_run_json(Path(expected_run_dir), record)
        except Exception:
            pass
    return True


def _recover_full_stack(config, state, server_port, rpc_port):
    """Attempt one full-stack recovery after phone RPC death in split mode.
    Returns ('ok', seq) | ('aborted', None) | ('unplugged', None) | ('failed', None)."""
    expected_run_dir = state.get("run_dir")
    transport = state.get("phone_transport") or "shell"
    if not _sleep_guard(SETTLE_SECONDS, expected_run_dir):
        _log("shutdown detected before recovery; aborting.")
        return "aborted", None
    if not adb.device_present(config):
        _log("phone not detected over ADB; skipping recovery.")
        return "unplugged", None
    fresh_state = pm.load_state()
    if not fresh_state or _down_or_changed(expected_run_dir):
        _log("shutdown detected before stopping llama-server; aborting.")
        return "aborted", None

    new_llama_pid = None
    try:
        spec = _launch_spec(fresh_state, expected_run_dir)
        _log("phone RPC died in split mode (transport=" + transport
             + "); any in-flight prompt is lost. Attempting single full-stack recovery...")
        old_llama_pid = fresh_state.get("llama_pid")
        if old_llama_pid:
            pm.stop_pid_tree(old_llama_pid)
        if not _wait_port_free(server_port, expected_run_dir):
            return "aborted", None
        if _down_or_changed(expected_run_dir):
            return "aborted", None

        res = _restart_phone_transport(config, transport, expected_run_dir, rpc_port)
        if res is None or _down_or_changed(expected_run_dir):
            return "aborted", None
        new_rpc_pid, agent_host, new_seq = res

        fwd_state = AdbForward(config, rpc_port).ensure()
        if not pm.port_in_use(rpc_port, timeout=2):
            raise TFError("TF-ORCH-008",
                          "restarted phone server does not answer TCP :" + str(rpc_port) + ".")
        if _down_or_changed(expected_run_dir):
            return "aborted", None

        exe = ROOT / "llama.cpp" / pm.llama_server_exe()
        if not exe.exists():
            raise TFError("TF-ORCH-002", "llama-server not found: " + str(exe) + ".")
        log_path = Path(expected_run_dir) / "llama-server-recovery.log"
        new_llama_pid = pm.start_llama_server(exe, spec["server_args"], log_path)

        # Record recovered PIDs right away so a concurrent `down` kills the new stack too.
        interim = {"llama_pid": new_llama_pid, "rpc_pid": new_rpc_pid}
        if transport == "agent":
            interim["agent_pid"] = new_rpc_pid
            if agent_host:
                interim["agent_host"] = agent_host
        if not _update_state_fields(expected_run_dir, interim):
            _abort_new_llama(new_llama_pid)
            return "aborted", None

        abort_fn = lambda: _down_or_changed(expected_run_dir)  # noqa: E731
        timeout = max(60, int(spec["size_gb"] * 15))
        if not cli.wait_health(server_port, timeout, config=config, rpc_port=rpc_port,
                               llama_pid=new_llama_pid, abort_fn=abort_fn):
            _abort_new_llama(new_llama_pid)
            return "aborted", None
        if abort_fn():
            _abort_new_llama(new_llama_pid)
            return "aborted", None

        tokens = cli.first_token(server_port)
        proof_kb = 0
        if spec["phone_layers"] > 0:
            proof_kb = cli.verify_phone_proof(
                config, transport, spec["phone_layers"], spec["expected_kb"], abort_fn=abort_fn)
            if proof_kb is None:
                _abort_new_llama(new_llama_pid)
                return "aborted", None

        if not _update_recovery_records(expected_run_dir, transport, new_llama_pid,
                                        new_rpc_pid, agent_host, tokens, proof_kb):
            _abort_new_llama(new_llama_pid)
            return "aborted", None
        try:
            ALERT_PATH.unlink(missing_ok=True)
        except Exception:
            pass
        _log("full-stack recovery succeeded (transport=" + transport
             + ", rpc_pid=" + str(new_rpc_pid)
             + ", llama_pid=" + str(new_llama_pid)
             + ", forward=" + fwd_state + ", tcp=ok"
             + ", proof=" + str(round(proof_kb / 1024, 1)) + " MB).")
        return "ok", new_seq
    except Exception as e:
        _abort_new_llama(new_llama_pid)
        if _down_or_changed(expected_run_dir):
            _log("shutdown detected during recovery; aborting cleanly.")
            return "aborted", None
        reason = e.message if isinstance(e, TFError) else str(e)
        _log("single full-stack recovery failed: " + reason)
        _write_alert(server_port,
                     "Full-stack recovery failed (" + reason
                     + "). In-flight prompt lost. Run down, then up.")
        return "failed", None


def _write_alert(server_port, reason=None):
    msg = reason or "Stack unhealthy after 3 checks (llama-server or phone rpc-server). Run down, then up."
    try:
        ALERT_PATH.write_text(json.dumps({
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "message": msg,
        }), encoding="utf-8")
    except Exception:
        pass
    print("TF-ORCH-WARN: " + msg + " (:" + str(server_port) + ")", flush=True)


def main():
    try:
        config = load_config(str(ROOT / "tetherflow.toml"))
    except Exception:
        return 0
    # Spawned just before the final state save: wait for "up" instead
    # of exiting instantly and leaving the run unwatched (audit2 C7).
    state = None
    for _ in range(50):
        state = pm.load_state()
        if state and state.get("status") == "up":
            break
        time.sleep(0.2)
    if not state or state.get("status") != "up":
        return 0
    expected_run_dir = state.get("run_dir")
    _record_own_pid(state)
    server_port = state.get("server_port", config["ports"]["llama_server"])
    rpc_port = config["ports"]["rpc_server"]
    fails = 0
    stable_cycles = 0
    recovery_attempted = False
    last_agent_seq = None
    last_reason = None
    while True:
        # 2s while fresh, 5s once stable: halves adb/USB wakeups
        # during long generations (audit2 speed).
        time.sleep(2 if stable_cycles < 30 else 5)
        state = pm.load_state()
        if not state or state.get("status") != "up" or state.get("run_dir") != expected_run_dir:
            return 0
        if _lock_held():
            continue
        llama_pid = state.get("llama_pid")
        llama_proc_ok = not llama_pid or pm.pid_alive(llama_pid)
        llama_ok = llama_proc_ok and _healthy(server_port)
        split_mode = state.get("mode") not in ("laptop_only", "cpu_only")
        rpc_ok = True
        if split_mode:
            try:
                if state.get("phone_transport") == "agent":
                    rpc_ok, last_agent_seq = _agent_ok(config, rpc_port, last_agent_seq)
                else:
                    rpc_ok = bool(adb.rpc_server_running(config))
            except TFError:
                rpc_ok = False
        if llama_ok and rpc_ok:
            fails = 0
            last_reason = None
            stable_cycles += 1
            continue
        if not rpc_ok:
            last_reason = "phone RPC server stopped responding (" + str(state.get("phone_transport") or "shell") + ")"
        elif not llama_proc_ok:
            last_reason = "llama-server process exited unexpectedly"
        else:
            last_reason = "llama-server /health stopped responding"
        # Phone RPC death triggers at most ONE full-stack recovery (shell or agent).
        # Pure llama-server death while RPC is fine never restarts llama-server.
        if split_mode and not rpc_ok and not recovery_attempted:
            outcome, new_seq = _recover_full_stack(config, state, server_port, rpc_port)
            if outcome == "ok":
                recovery_attempted = True
                if new_seq is not None:
                    last_agent_seq = new_seq
                fails = 0
                last_reason = None
                stable_cycles = 0
                continue
            if outcome == "aborted":
                if _down_or_changed(expected_run_dir):
                    return 0
            elif outcome == "unplugged":
                last_reason = "phone disconnected over USB/ADB during split run"
            elif outcome == "failed":
                recovery_attempted = True
                return 1
        fails += 1
        if fails >= 3:
            if _down_or_changed(expected_run_dir):
                return 0
            _write_alert(server_port, (last_reason + ". Run down, then up.") if last_reason else None)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())