"""Laptop-side process control: llama-server spawn, PID state, port checks.

Paths are anchored to the repo root (the folder above orchestrator/), so
the CLI works from any working directory, not just the repo root.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
STATE_FILE = REPO_ROOT / ".tetherflow-state.json"
RUN_ROOT = REPO_ROOT / "logs"


def llama_server_exe():
    """llama-server binary name for this OS (Windows carries the .exe)."""
    return "llama-server.exe" if sys.platform.startswith("win") else "llama-server"


def fit_params_exe():
    """llama-fit-params binary name for this OS."""
    return "llama-fit-params.exe" if sys.platform.startswith("win") else "llama-fit-params"


def port_in_use(port, timeout=0.2):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def new_run_dir():
    # PID suffix: two ups in the same second (CLI + backend) must not
    # share a run dir and overwrite each other's logs (audit I7).
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-" + str(os.getpid())
    d = RUN_ROOT / stamp
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_state(state):
    # Atomic write (audit I7): watchdog/backend read this file every
    # 1-2s; an in-place write can be read torn and treated as "down".
    # Per-pid tmp: watchdog + up/down saving concurrently used to
    # interleave on one shared tmp name (audit2 C7).
    tmp = STATE_FILE.with_name(STATE_FILE.name + "." + str(os.getpid()) + ".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def load_state():
    """State dict, or None when there is none. A corrupt state file is
    treated as 'down' (it is rewritten on the next `up`), never a crash."""
    if not STATE_FILE.exists():
        return None
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def clear_state():
    try:
        STATE_FILE.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def start_llama_server(exe_path, args, log_path):
    """Start llama-server detached, logging to log_path. Returns the PID."""
    with open(log_path, "w", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            [str(exe_path)] + args,
            stdout=log_file, stderr=subprocess.STDOUT,
            creationflags=subprocess.DETACHED_PROCESS if sys.platform.startswith("win") else 0,
            start_new_session=not sys.platform.startswith("win"),
        )
    return proc.pid


def _process_image_name(pid):
    """Image name of a Windows process (None when it is gone/unknown)."""
    if not sys.platform.startswith("win"):
        return None
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "PID eq " + str(pid), "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        )
    except Exception:
        return None
    line = out.stdout.strip()
    if not line or line.startswith("INFO:"):
        return None
    first = line.split('","')[0]
    return first.strip('"') or None


def pid_alive(pid):
    """True when the PID exists right now (any process, not just ours).
    psutil fast path (audit speed): the old tasklist subprocess cost
    50-200ms on every status/down call."""
    if not pid:
        return False
    try:
        import psutil
        return psutil.pid_exists(int(pid))
    except Exception:
        pass
    if sys.platform.startswith("win"):
        return _process_image_name(pid) is not None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def is_llama_pid(pid):
    """True only when `pid` is alive and (on Windows) is llama-server.exe."""
    if not pid_alive(pid):
        return False
    if sys.platform.startswith("win"):
        try:
            import psutil
            name = (psutil.Process(int(pid)).name() or "").lower()
            return name == llama_server_exe().lower()
        except Exception as e:
            try:
                import psutil as _ps
                if isinstance(e, _ps.NoSuchProcess):
                    return False
            except Exception:
                pass
            image = _process_image_name(pid)
            return image is not None and image.lower() == llama_server_exe().lower()
    return True


def _stop_psutil_verified(pid, allowed_names, include_children=False, wait_s=2.0):
    """Verify Windows image name, terminate gracefully, wait, then kill stragglers.
    Returns True when handled (including already-dead or PID reused); False falls back."""
    try:
        import psutil
        proc = psutil.Process(int(pid))
        if sys.platform.startswith("win"):
            name = (proc.name() or "").lower()
            if name not in allowed_names:
                return True  # PID reused by another binary; do not touch it
        targets = []
        if include_children:
            try:
                targets.extend(proc.children(recursive=True))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        targets.append(proc)
        for p in targets:
            try:
                p.terminate()
            except psutil.NoSuchProcess:
                pass
            except psutil.AccessDenied:
                return False
        _, alive = psutil.wait_procs(targets, timeout=wait_s)
        for p in alive:
            try:
                p.kill()
            except psutil.NoSuchProcess:
                pass
            except psutil.AccessDenied:
                return False
        if alive:
            psutil.wait_procs(alive, timeout=0.5)
        return True
    except Exception as e:
        try:
            import psutil as _ps
            if isinstance(e, _ps.NoSuchProcess):
                return True
        except Exception:
            pass
        return False


def stop_pid_tree(pid):
    """Stop our llama-server tree. On Windows the PID is only killed when
    it is still llama-server.exe, so a reused PID can never kill an
    innocent process."""
    if not pid:
        return
    if _stop_psutil_verified(pid, {llama_server_exe().lower()}, include_children=True):
        return
    if sys.platform.startswith("win"):
        image = _process_image_name(pid)
        if image is None:
            return  # already gone
        if image.lower() != llama_server_exe().lower():
            return  # PID was reused by something else; do not touch it
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, timeout=15)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def stop_named_process(pid, image_names):
    """Stop a process only when its image name is one of image_names
    (used for the watchdog, which runs under python.exe)."""
    if not pid:
        return
    allowed = {n.lower() for n in image_names}
    if _stop_psutil_verified(pid, allowed, include_children=False):
        return
    if sys.platform.startswith("win"):
        image = _process_image_name(pid)
        if image is None:
            return
        if image.lower() not in allowed:
            return
        subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                       capture_output=True, timeout=15)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def stop_llama_servers_by_image():
    """Force escape hatch: kill every llama-server process by image name.
    Only used by `down --force`."""
    target = llama_server_exe().lower()
    fallback = False
    try:
        import psutil
        procs = []
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                if (proc.info.get("name") or "").lower() == target:
                    proc.terminate()
                    procs.append(proc)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                fallback = True
        if procs:
            _, alive = psutil.wait_procs(procs, timeout=2.0)
            for p in alive:
                try:
                    p.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    fallback = True
            if alive:
                _, still = psutil.wait_procs(alive, timeout=0.5)
                if still:
                    fallback = True
    except Exception:
        fallback = True
    if not fallback:
        return
    if sys.platform.startswith("win"):
        subprocess.run(["taskkill", "/F", "/IM", llama_server_exe()],
                       capture_output=True, timeout=15)
    else:
        subprocess.run(["pkill", "-f", "llama-server"], capture_output=True, timeout=15)