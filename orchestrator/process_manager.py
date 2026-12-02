"""Laptop-side processes (llama-server) + the run state file. Every PID the
orchestrator starts is written to .tetherflow-state.json so `down` can kill
the whole tree even if `up` died halfway."""

import json
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path

STATE_FILE = Path(".tetherflow-state.json")


def port_in_use(port):
    s = socket.socket()
    s.settimeout(0.5)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def new_run_dir():
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = Path("logs") / stamp
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def start_llama_server(llama_exe, cmd_args, log_path):
    log_file = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen([str(llama_exe)] + [str(a) for a in cmd_args],
                            stdout=log_file, stderr=subprocess.STDOUT)
    return proc


def stop_pid_tree(pid):
    """Kill a process and its children (Windows taskkill /T)."""
    if sys.platform.startswith("win"):
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                       capture_output=True, text=True)
    else:
        import os
        import signal
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def save_state(state):
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def load_state():
    if not STATE_FILE.exists():
        return None
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def clear_state():
    if STATE_FILE.exists():
        STATE_FILE.unlink()