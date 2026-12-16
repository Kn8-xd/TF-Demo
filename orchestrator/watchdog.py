"""Watchdog: polls the running stack and REPORTS problems. It never
restarts anything and never fights a manual `down` (Module 7 owns
auto-recovery)."""

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config_loader import load_config  # noqa: E402
from orchestrator import adb, process_manager as pm  # noqa: E402
from orchestrator.errors import TFError  # noqa: E402


def _healthy(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:" + str(port) + "/health", timeout=3) as r:
            if r.status != 200:
                return False
            body = json.loads(r.read().decode("utf-8"))
            return body.get("status") == "ok"
    except Exception:
        return False


def _record_own_pid(state):
    """Record our PID in the state file so the next `up` can stop a stale
    watchdog instead of leaving two of us polling. Re-reads the state
    first so a `down` that landed in between is never overwritten."""
    try:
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


def main():
    try:
        config = load_config(str(Path(__file__).resolve().parents[1] / "tetherflow.toml"))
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
    _record_own_pid(state)
    server_port = state.get("server_port", config["ports"]["llama_server"])
    fails = 0
    stable_cycles = 0
    last_agent_seq = None
    while True:
        # 2s while fresh, 5s once stable: halves adb/USB wakeups
        # during long generations (audit2 speed).
        time.sleep(2 if stable_cycles < 30 else 5)
        state = pm.load_state()
        if not state or state.get("status") != "up":
            return 0
        ok = _healthy(server_port)
        if ok:
            try:
                if state.get("phone_transport") == "agent":
                    # No rpc-server process to pidof in agent mode; accept
                    # fresh timestamp OR advancing heartbeat_seq (covers
                    # phone/laptop clock skew on offline phones).
                    status = adb.agent_status(config)
                    seq = status.get("heartbeat_seq") if status else None
                    seq_ok = (isinstance(seq, int) and last_agent_seq is not None and seq > last_agent_seq)
                    if isinstance(seq, int):
                        last_agent_seq = seq
                    if not (status and status.get("state") == "running"
                            and (adb.agent_status_fresh(status, max_age_ms=10000) or seq_ok)):
                        ok = False
                elif state.get("mode") not in ("laptop_only", "cpu_only"):
                    # Shell transport (also old state files with no
                    # transport recorded but a split mode).
                    if not adb.rpc_server_running(config):
                        ok = False
                # Laptop-only: /health above is the whole verdict.
            except TFError:
                ok = False
        if ok:
            fails = 0
            stable_cycles += 1
        else:
            fails += 1
            if fails >= 3:
                # Surface it where status/dashboard can see it (Batch F):
                # a log line nobody reads is not an alert.
                try:
                    alert = Path(__file__).resolve().parents[1] / ".tetherflow-watchdog.json"
                    alert.write_text(json.dumps({
                        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "message": "Stack unhealthy after 3 checks (llama-server or phone rpc-server). Run down, then up.",
                    }), encoding="utf-8")
                except Exception:
                    pass
                print("TF-ORCH-WARN: stack unhealthy after 3 checks "
                      "(server on :" + str(server_port) + " or phone rpc-server). "
                      "Run: python tetherflow.py down, then up again.", flush=True)
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())