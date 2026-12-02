"""v1 watchdog: REPORTS only, never restarts (auto-restart is Module 7).
Polls every 2s, 3 consecutive failures -> print TF-ORCH-WARN and exit 1.
Reads the state file first: if `down` already ran, exits 0 quietly, so it
never fights a manual stop."""

import time
import urllib.request

from config_loader import load_config
from orchestrator import adb
from orchestrator.errors import TFError
from orchestrator.process_manager import load_state


def _healthy(config, state):
    try:
        with urllib.request.urlopen("http://127.0.0.1:" + str(state["server_port"]) + "/health", timeout=2) as r:
            if r.status != 200:
                return False
    except Exception:
        return False
    try:
        if not adb.pidof(config, "rpc-server"):
            return False
    except TFError:
        return False
    return True


def main():
    config = load_config()
    interval = config["transport"]["health_interval_sec"]
    fails = 0
    while True:
        state = load_state()
        if not state or state.get("status") != "up":
            return 0
        if _healthy(config, state):
            fails = 0
        else:
            fails += 1
            if fails >= 3:
                print("TF-ORCH-WARN: stack unhealthy 3 checks in a row. Run: python tetherflow.py status")
                return 1
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())