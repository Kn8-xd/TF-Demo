"""Orchestrator CLI: up / down / status / fit / doctor / bench.

One entry point for the whole stack: fit-gate -> phone -> forward ->
llama-server -> health -> first token -> proof. Every failure is a
TFError with a plain-English fix; nothing here prints a bare traceback.
"""

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config_loader import load_config  # noqa: E402
from orchestrator import adb, process_manager as pm  # noqa: E402
from orchestrator.errors import TFError  # noqa: E402
from orchestrator.transport import AdbForward  # noqa: E402
from planner.fit_advisor import fit_model  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "tetherflow.toml"

# P0-5: one shared lock for the backend's _call_quiet helpers. They capture
# stdout with contextlib.redirect_stdout, which swaps the process-wide
# sys.stdout (not thread-local). Without this lock, two requests running at
# once (dashboard polling /api/status while a chat or metrics call runs)
# can leak prints to the real stdout or leave it pointing at a closed
# buffer. Every backend _call_quiet wraps its redirect in `with _quiet_lock:`.
_quiet_lock = threading.Lock()


def _config():
    return load_config(str(CONFIG_PATH))


def _plan_dict(plan):
    return plan.model_dump(mode="json")


def resolve_model(name):
    config = _config()
    models_dir = REPO_ROOT / config["paths"]["models_dir"]
    if name.lower().endswith(".gguf"):
        p = models_dir / name
        if p.exists():
            return p
        raise TFError("TF-PLAN-001", "model file not found: " + str(p),
                      "put the .gguf in " + str(models_dir) + " or pass --model 3B / 7B / 14B.")
    matches = sorted(models_dir.glob("*" + name + "*.gguf"))
    if matches:
        # P2-3 (B11): don't silently pick one when several files match.
        if len(matches) > 1:
            print("note: " + str(len(matches)) + " models match '" + name + "', using " + matches[0].name + ".")
        return matches[0]
    raise TFError("TF-PLAN-001", "no model matching '" + name + "' in " + str(models_dir) + ".",
                  "put the .gguf in " + str(models_dir) + " or check the name.")


def first_model():
    """First .gguf in models/ (doctor uses this, never a hardcoded name)."""
    config = _config()
    models_dir = REPO_ROOT / config["paths"]["models_dir"]
    matches = sorted(models_dir.glob("*.gguf"))
    if matches:
        return matches[0]
    raise TFError("TF-PLAN-001", "no .gguf model in " + str(models_dir) + ".",
                  "put a model file in " + str(models_dir) + ".")


def _local_android_binaries(config):
    """(folder, binary path, [lib paths]) from the local Android build."""
    local_dir = REPO_ROOT / config["paths"]["android_bin_dir"]
    if not local_dir.exists():
        alt = REPO_ROOT / "llama-android" / "llama-b12887"
        if alt.exists():
            local_dir = alt
    binary = None
    for name in ("ggml-rpc-server", config["phone"]["rpc_binary_name"]):
        candidate = local_dir / name
        if candidate.exists():
            binary = candidate
            break
    if binary is None:
        binary = local_dir / config["phone"]["rpc_binary_name"]
    libs = sorted(local_dir.glob("*.so"))
    return local_dir, binary, libs


def _phone_so_count(config):
    out = adb.shell(config, "ls /data/local/tmp/*.so 2>/dev/null | wc -l")
    try:
        return int(out.strip())
    except ValueError:
        return 0


def _push_phone_binaries(config):
    """Push the rpc-server binary + libs + launcher when anything is
    missing. The .so set is checked by count every run: a deleted lib
    used to fail later as a linker error blamed on the wrong thing."""
    _local_dir, binary, libs = _local_android_binaries(config)
    remote = config["phone"]["remote_path"]
    if not binary.exists():
        raise TFError("TF-ORCH-010", "phone binary not found locally: " + str(binary) + ".",
                      "check [paths] android_bin_dir in tetherflow.toml (Module 3 build).")
    need_binary = not adb.phone_file_exists(config, remote)
    need_libs = _phone_so_count(config) != len(libs)
    if need_binary:
        print("pushing rpc-server to the phone...")
        adb.run_adb(config, ["push", str(binary), remote])
        for lib in libs:
            adb.run_adb(config, ["push", str(lib), "/data/local/tmp/"])
        adb.shell(config, "chmod +x " + remote)
    elif need_libs:
        print("pushing phone libs (count mismatch)...")
        for lib in libs:
            adb.run_adb(config, ["push", str(lib), "/data/local/tmp/"])
    script = Path(__file__).resolve().parent / "start-rpc.sh"
    # Always re-push: the script is ~200 bytes, and push-if-missing left a
    # stale copy on the phone after local edits (audit fix, 2026-12-03).
    adb.run_adb(config, ["push", str(script), "/data/local/tmp/start-rpc.sh"])
    adb.shell(config, "chmod +x /data/local/tmp/start-rpc.sh")


def phone_layers_for(plan, total_layers, model_path, config):
    """Layers forced onto the phone when the planner puts everything on
    the GPU (a 3B fits the laptop alone, so the run would never cross
    USB). Capped by phone free RAM and by max_phone_share_pct."""
    for a in plan.get("assignments", []):
        if a.get("device") == "phone":
            phone_layers = a.get("layer_count", 0)
            if phone_layers > 0:
                return phone_layers
    # Speed (2026-12-09): force 1/6 of the layers, not 1/3. The phone still
    # holds real layers and computes them (proof intact), but the USB transfer
    # is half the size, so `up` starts much faster. The 14B still gets its
    # planner-assigned phone layers (it needs them to fit); this only trims
    # the forced demo split for models that fit the laptop alone (3B).
    forced = total_layers // 6
    max_share = int(total_layers * config["planner"]["max_phone_share_pct"] / 100)
    forced = min(forced, max_share)
    try:
        free_bytes = adb.phone_free_gb(config) * 1024 ** 3
        bytes_per_layer = model_path.stat().st_size / total_layers
        ram_cap = int(free_bytes * 0.8 / bytes_per_layer)
        forced = min(forced, ram_cap)
    except TFError:
        pass  # phone unreadable here; the device check already said so
    if forced <= 0:
        raise TFError("TF-ORCH-013", "The phone has no free RAM for even one layer.",
                      "close apps on the phone, then retry.")
    print("note: planner put all " + str(total_layers) + " layers on the GPU; "
          "forcing " + str(forced) + " onto the phone so the run crosses USB.")
    return forced


def _actual_assignments(plan, phone_layers, total_layers):
    """Rebuild the layer assignments to match the ACTUAL split the server
    runs, not just the planner's. The planner assigns 0 phone layers when
    a model fits the laptop alone (3B), but do_up forces phone_layers onto
    the phone so the run crosses USB. run.json and the do_up return must
    record the real split, or telemetry/the dashboard shows the phone
    holding 0 layers when it really holds phone_layers. Returns the
    planner's assignments unchanged when phone_layers <= 0 (no split)."""
    assignments = plan.get("assignments", [])
    if phone_layers <= 0 or total_layers <= 0:
        return assignments
    # Per-layer RAM from the planner's own estimate (weights share of the
    # total; the KV/context part is small and shared, so this is a fair
    # display estimate, not a measurement).
    total_ram = sum(float(a.get("est_ram_gb", 0)) for a in assignments)
    per_layer = total_ram / total_layers if total_layers else 0.0
    # Keep the planner's device_ids / compute where they exist.
    phone_id = "phone"
    laptop_compute = "gpu"
    for a in assignments:
        if a.get("device") == "phone" and a.get("device_id"):
            phone_id = a.get("device_id")
        if a.get("device") == "laptop" and a.get("compute"):
            laptop_compute = a.get("compute")
    laptop_layers = total_layers - phone_layers
    return [
        {"device": "phone", "device_id": phone_id,
         "layer_start": 0, "layer_end": phone_layers - 1,
         "layer_count": phone_layers,
         "est_ram_gb": round(phone_layers * per_layer, 3),
         "compute": "cpu"},
        {"device": "laptop", "device_id": "laptop",
         "layer_start": phone_layers, "layer_end": total_layers - 1,
         "layer_count": laptop_layers,
         "est_ram_gb": round(laptop_layers * per_layer, 3),
         "compute": laptop_compute},
    ]


def _healthy(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:" + str(port) + "/health", timeout=3) as r:
            if r.status != 200:
                return False
            body = json.loads(r.read().decode("utf-8"))
            return body.get("status") == "ok"
    except Exception:
        return False


def _diagnose_unhealthy(config, server_port, rpc_port, llama_pid):
    """Name the first dead stage when the server never becomes healthy."""
    try:
        if not pm.pid_alive(llama_pid):
            return "llama-server died (PID " + str(llama_pid) + " is gone)"
        if not pm.port_in_use(server_port):
            return "llama-server is alive but nothing listens on :" + str(server_port)
        fwd = AdbForward(config, rpc_port)
        if not fwd.is_live():
            return "adb forward for :" + str(rpc_port) + " is gone"
        if not adb.rpc_server_running(config):
            return "phone rpc-server died"
        return "server is up but /health never said ok (still loading a big model?)"
    except TFError:
        return "could not probe the phone (unplugged?)"


def wait_health(port, timeout, config=None, rpc_port=None, llama_pid=None):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:" + str(port) + "/health", timeout=3) as r:
                if r.status == 200:
                    body = json.loads(r.read().decode("utf-8"))
                    if body.get("status") == "ok":
                        return True
        except Exception:
            pass
        # P1-3: poll every 0.5s instead of 1s. The deadline is unchanged,
        # so this only notices a healthy server sooner (~0.5s per up).
        time.sleep(0.5)
    stage = ""
    if config is not None and llama_pid is not None:
        stage = " Hung stage: " + _diagnose_unhealthy(config, port, rpc_port or 50052, llama_pid) + "."
    raise TFError("TF-ORCH-006", "llama-server did not answer /health within " + str(timeout) + "s." + stage,
                  "read the server log, then run: python tetherflow.py down, then up again.")


def first_token(port, prompt="The capital of France is"):
    url = "http://127.0.0.1:" + str(port) + "/completion"
    # Speed (2026-12-09): 2 tokens is enough to prove generation works.
    # 8 tokens wasted ~2s at pooled speed for no extra proof.
    payload = json.dumps({"prompt": prompt, "n_predict": 2, "temperature": 0}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise TFError("TF-ORCH-009", "first-token probe got HTTP " + str(e.code) + " from the server.",
                      "read the server log, then run: python tetherflow.py down, then up again.")
    except urllib.error.URLError as e:
        raise TFError("TF-ORCH-009", "first-token probe could not reach the server: " + str(e.reason) + ".",
                      "read the server log, then run: python tetherflow.py down, then up again.")
    except (json.JSONDecodeError, ValueError):
        raise TFError("TF-ORCH-009", "first-token probe got a bad reply from the server.",
                      "read the server log, then run: python tetherflow.py down, then up again.")
    return body.get("content", "").strip()


def _rpc_port_answers(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def _save_run_json(run_dir, record):
    (run_dir / "run.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


def _spawn_watchdog(config, run_dir):
    state = pm.load_state()
    if state:
        old_pid = state.get("watchdog_pid")
        if old_pid:
            pm.stop_named_process(old_pid, ["python.exe", "pythonw.exe"])
    log_path = run_dir / "watchdog.log"
    log_file = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "orchestrator" / "watchdog.py")],
        stdout=log_file, stderr=subprocess.STDOUT,
        cwd=str(REPO_ROOT),
        creationflags=subprocess.DETACHED_PROCESS if sys.platform.startswith("win") else 0,
        start_new_session=not sys.platform.startswith("win"),
    )
    log_file.close()
    return proc.pid


def _phone_setup_worker(config, out):
    """P2-2: phone setup (push binaries + start rpc-server) for the
    background thread. Runs Steps 5-6 so their ~6s overlaps the
    fit-params/temp/ports steps on the main thread. Records
    out["rpc_pid"] on success or out["error"] on failure. Prints the
    progress lines as it goes (they interleave with the main thread's
    lines, which is fine); the final "rpc-server on the phone (PID N)"
    line is printed by the main thread after the join, with timing."""
    try:
        _push_phone_binaries(config)
        rpc_pid = adb.rpc_server_running(config)
        if rpc_pid:
            print("rpc-server already on the phone.")
        else:
            print("starting rpc-server on the phone...")
            rpc_pid = adb.start_rpc_server(config)
        out["rpc_pid"] = rpc_pid
    except Exception as e:
        out["error"] = e


def do_up(args):
    """Start the stack and prove the first token. Returns a dict for the
    backend / API (the CLI wrapper cmd_up prints the same lines and
    returns the exit code). Prints progress as it goes — the exact lines
    the old cmd_up printed, in the same order — so the CLI output is
    unchanged. Raises TFError on failure, exactly as before.
    """
    config = _config()
    model = resolve_model(args.model)
    model_name = model.name
    mock = adb.MOCK
    # Idempotent fast path: a healthy stack for the same model is already up.
    state = pm.load_state()
    if state and state.get("status") == "up" and state.get("model") == model_name:
        server_port = state.get("server_port", config["ports"]["llama_server"])
        if pm.port_in_use(server_port) and _healthy(server_port):
            print("already up: http://127.0.0.1:" + str(server_port) + " (" + model_name + ", since " + str(state.get("started", "?")) + ")")
            return {"status": "already_up", "model": model_name, "server_port": server_port,
                    "started": state.get("started"), "url": "http://127.0.0.1:" + str(server_port)}
    # Step 1: fit gate.
    run_dir = pm.new_run_dir()
    print("run log: " + str(run_dir))
    t0 = time.time()
    def _t():
        return str(round(time.time() - t0, 1)) + "s"
    plan = _plan_dict(fit_model(str(model), ctx=config["planner"]["context_length"]))
    print("fit: " + plan["fit"] + " - " + plan["reason"] + " [" + _t() + "]")
    if plan["fit"] == "does_not_fit":
        raise TFError("TF-PLAN-003", "Model does not fit: " + plan["reason"],
                      "close apps to free RAM, or use a smaller model.")

    # P1-7: fast mock (TETHERFLOW_MOCK=2). Return a canned ready dict
    # right after the fit gate, without starting any server. The fit
    # gate is fast (GGUF + phone caches), so the API test suite runs
    # in seconds. Gated strictly on == "2"; "1" still does the real
    # laptop-only start. No state file is written and no server runs,
    # so this is test-only — never use it for a real demo.
    if os.environ.get("TETHERFLOW_MOCK") == "2":
        return {"status": "ready", "model": model_name, "fit": plan["fit"],
                "total_layers": plan["total_layers"],
                "assignments": plan.get("assignments", []),
                "ngl": 0, "tensor_split": ["0.0,1.0"],
                "first_tokens": "[mock] Paris.",
                "phone_vm_rss_kb": 0, "phone_temp_c": None,
                "server_port": config["ports"]["llama_server"],
                "rpc_port": config["ports"]["rpc_server"],
                "rpc_pid": 0, "llama_pid": 0,
                "run_dir": "mock",
                "url": "http://127.0.0.1:" + str(config["ports"]["llama_server"])}

    # P2-2: start the phone setup (Steps 5-6: push binaries + rpc-server)
    # in a background thread now, so its ~6s overlaps the fit-params /
    # temp / ports steps below. The main thread joins it where Step 6
    # used to be. Mock mode never reaches here (P1-7 returns above).
    _phone_out = {}
    _phone_thread = None
    if not mock:
        _phone_thread = threading.Thread(target=_phone_setup_worker, args=(config, _phone_out), daemon=True)
        _phone_thread.start()

    # Step 1.5: cross-check the planner with llama-fit-params (M4.25).
    # Warn-only: the planner stays authoritative. Skipped in mock mode.
    # Speed (2026-12-09): cached per model file. If the model is unchanged
    # since the last successful cross-check, skip the subprocess (it reloads
    # the model metadata every time for the same answer).
    if not mock:
        _fit_cache = REPO_ROOT / ".tetherflow-fitcache.json"
        _fit_cached = False
        # P1-5: the cross-check result depends on ctx and GPU layers, not
        # just the model file. A config change (or a different free-RAM
        # split) must re-run the check, so both are part of the cache key.
        _ctx = config["planner"]["context_length"]
        _ngl = sum(int(a.get("layer_count", 0)) for a in plan.get("assignments", []) if a.get("compute") == "gpu")
        try:
            _st = model.stat()
            _c = json.loads(_fit_cache.read_text(encoding="utf-8"))
            _fit_cached = (_c.get("model") == str(model)
                           and _c.get("size") == _st.st_size
                           and _c.get("mtime") == _st.st_mtime
                           and _c.get("ctx") == _ctx
                           and _c.get("ngl") == _ngl)
        except Exception:
            _fit_cached = False
        if _fit_cached:
            print("fit-params cross-check: skipped (model unchanged) [" + _t() + "]")
        else:
            try:
                import re, subprocess
                fit_exe = REPO_ROOT / "llama.cpp" / pm.fit_params_exe()
                gpu_layers = _ngl
                fit_out = subprocess.run([str(fit_exe), "-m", str(model), "-c", str(_ctx), "-ngl", str(gpu_layers), "--cache-type-k", "q8_0", "--cache-type-v", "q8_0", "--fit", "off", "--fit-print", "on"], capture_output=True, text=True, timeout=120).stdout
                fit_rows = {}
                for fit_line in fit_out.splitlines():
                    fit_m = re.match(r"^(\S+)\s+(\d+)\s+(\d+)\s+(\d+)\s*$", fit_line.strip())
                    if fit_m:
                        fit_rows[fit_m.group(1)] = [int(x) for x in fit_m.groups()[1:]]
                if fit_rows:
                    tool_ctx = sum(v[1] for v in fit_rows.values())
                    plan_ctx = float(plan.get("context_gb", 0)) * 1024
                    tool_gpu = fit_rows.get("CUDA0", [0, 0, 0])[0]
                    plan_gpu = sum(float(a.get("est_ram_gb", 0)) * 1024 for a in plan.get("assignments", []) if a.get("compute") == "gpu")
                    warns = []
                    if plan_ctx > 0 and abs(tool_ctx - plan_ctx) / plan_ctx > 0.5:
                        warns.append("KV " + str(round(plan_ctx)) + " vs " + str(tool_ctx) + " MiB")
                    if plan_gpu > 0 and abs(tool_gpu - plan_gpu) / plan_gpu > 0.25:
                        warns.append("GPU " + str(round(plan_gpu)) + " vs " + str(tool_gpu) + " MiB")
                    if warns:
                        print("warn: fit-params disagrees with the planner (" + "; ".join(warns) + ") - planner wins, continuing.")
                    else:
                        print("fit-params cross-check: OK (KV " + str(tool_ctx) + " vs " + str(round(plan_ctx)) + " MiB; GPU " + str(tool_gpu) + " vs " + str(round(plan_gpu)) + " MiB) [" + _t() + "]")
                    try:
                        _st2 = model.stat()
                        _fit_cache.write_text(json.dumps({"model": str(model), "size": _st2.st_size, "mtime": _st2.st_mtime, "ctx": _ctx, "ngl": _ngl}), encoding="utf-8")
                    except Exception:
                        pass
            except Exception:
                pass
    # Step 2: phone present (skipped in mock mode, where the phone is fake).
    if not mock and not adb.device_present(config):
        raise TFError("TF-ADB-001", "No device found. Check cable, USB Debugging ON, tap Allow on phone.",
                      "Run: .\\platform-tools\\adb.exe devices")
    # Step 3: phone temp guard.
    temp = None
    if not mock:
        temp = adb.phone_temp_c(config)
        print("phone temp: " + str(temp) + "C [" + _t() + "]")
        if temp > config["phone"]["temp_max_c"]:
            raise TFError("TF-ORCH-004", "Phone too hot: " + str(temp) + "C (max " + str(config["phone"]["temp_max_c"]) + "C).",
                          "let the phone cool down, then retry.")
        if temp > config["phone"]["temp_warn_c"]:
            print("warn: phone is warm (" + str(temp) + "C), watch the temperature.")
    else:
        print("mock mode: phone is fake, laptop-only run.")
    # Step 4: ports free.
    server_port = config["ports"]["llama_server"]
    rpc_port = config["ports"]["rpc_server"]
    # Port 50052 may already be held by OUR adb forward from a crashed
    # stack; that is fine (step 7 reuses it). Only a foreign listener blocks.
    rpc_forward_ours = AdbForward(config, rpc_port).is_live()
    for port in (server_port, rpc_port):
        if port == rpc_port and rpc_forward_ours:
            continue
        if pm.port_in_use(port):
            if state and state.get("status") == "up":
                fix = "A stack may already be starting. Wait a few seconds and run: python tetherflow.py status. If it is stuck, run: python tetherflow.py down --force, then retry."
            else:
                fix = "Run: python tetherflow.py down --force, then retry."
            raise TFError("TF-ORCH-005", "Port " + str(port) + " is already in use.", fix)
    # Steps 5-6 (phone binaries + rpc-server) ran in the background thread
    # (P2-2). Join it here: the rpc-server must be up before the forward.
    rpc_pid = None
    if not mock:
        _phone_thread.join()
        if "error" in _phone_out:
            raise _phone_out["error"]
        rpc_pid = _phone_out.get("rpc_pid")
        print("rpc-server on the phone (PID " + str(rpc_pid) + ") [" + _t() + "].")
    # Step 7: adb forward + liveness check (a reused server must answer).
    if not mock:
        fwd = AdbForward(config, rpc_port)
        print("adb forward: " + fwd.ensure() + " [" + _t() + "]")
        if not _rpc_port_answers(rpc_port):
            print("warn: phone server PID " + str(rpc_pid) + " does not answer on :" + str(rpc_port) + "; restarting it.")
            adb.shell(config, "kill " + rpc_pid)
            rpc_pid = adb.start_rpc_server(config)
            print("rpc-server restarted on the phone (PID " + rpc_pid + ").")
            if not _rpc_port_answers(rpc_port):
                raise TFError("TF-ORCH-008", "rpc-server does not answer on :" + str(rpc_port) + " after a restart.",
                              "run .\\platform-tools\\adb.exe shell cat /data/local/tmp/rpc-server.log")
    # Step 8: llama-server.
    total_layers = plan["total_layers"]
    phone_layers = 0
    if mock or args.cpu_only:
        ngl = 0 if args.cpu_only else total_layers
        split_arg = []
    else:
        phone_layers = phone_layers_for(plan, total_layers, model, config)
        ngl = total_layers
        phone_frac = round(phone_layers / total_layers, 3)
        gpu_frac = round(1.0 - phone_frac, 3)
        # llama.cpp tensor-split order is [RPC/phone, CUDA/laptop]: the first
        # fraction goes to the phone. Calibrated 2026-12-02: 0.333,0.667 put
        # 568 MB on the phone; 0.667,0.333 put 1145 MB there.
        split_arg = ["--tensor-split", str(phone_frac) + "," + str(gpu_frac)]
        if getattr(args, "tensor_split", None):
            parts = args.tensor_split.split(",")
            if len(parts) != 2:
                raise TFError("TF-ORCH-014", "--tensor-split needs two fractions (phone,laptop), e.g. 0.667,0.333.",
                              "Run: python tetherflow.py up --model 3B --tensor-split 0.667,0.333")
            try:
                vals = [float(x) for x in parts]
            except ValueError:
                raise TFError("TF-ORCH-014", "--tensor-split fractions must be numbers, e.g. 0.667,0.333.",
                              "Run: python tetherflow.py up --model 3B --tensor-split 0.667,0.333")
            if abs(sum(vals) - 1.0) > 0.01 or any(v < 0 or v > 1 for v in vals):
                raise TFError("TF-ORCH-014", "--tensor-split fractions must be 0-1 and sum to 1.",
                              "Run: python tetherflow.py up --model 3B --tensor-split 0.667,0.333")
            split_arg = ["--tensor-split", args.tensor_split]
            phone_layers = int(round(vals[0] * total_layers))
            print("note: using --tensor-split override " + args.tensor_split)
    exe = REPO_ROOT / "llama.cpp" / pm.llama_server_exe()
    if not exe.exists():
        raise TFError("TF-ORCH-002", "llama-server not found: " + str(exe) + ".",
                      "check the llama.cpp build (Module 3) is in llama.cpp/.")
    server_args = ["--host", "127.0.0.1", "--port", str(server_port),
                   "-m", str(model), "-ngl", str(ngl),
                   "--cache-type-k", "q8_0", "--cache-type-v", "q8_0",
                   "-c", str(config["planner"]["context_length"])]
    if not mock:
        server_args += ["--rpc", "127.0.0.1:" + str(rpc_port)]
    server_args += split_arg
    if args.cpu_only:
        print("cpu-only: GPU skipped; the phone gets no layers in this build (no split).")
    if not mock and not args.cpu_only:
        print("starting llama-server: -ngl " + str(ngl) + " (all offloadable; split governs), " + str(phone_layers) + " layers to the phone. split " + str(split_arg) + " [" + _t() + "]")
    else:
        print("starting llama-server: -ngl " + str(ngl) + " (laptop only) [" + _t() + "].")
    log_path = run_dir / "llama-server.log"
    llama_pid = pm.start_llama_server(exe, server_args, log_path)
    try:
        size_gb = model.stat().st_size / 1024 ** 3
        timeout = max(60, int(size_gb * 15))
        wait_health(server_port, timeout, config=config, rpc_port=rpc_port, llama_pid=llama_pid)
    except TFError:
        pm.stop_pid_tree(llama_pid)
        raise
    print("llama-server healthy on :" + str(server_port) + " [" + _t() + "]")
    tokens = first_token(server_port)
    print("first tokens: " + tokens + " [" + _t() + "]")
    # Self-proof: the phone holds model weights (replaces the old log-line warning).
    proof_kb = 0
    if not mock:
        proof_kb = adb.phone_rpc_rss_kb(config)
        if proof_kb > 0:
            print("proof: phone holds " + str(round(proof_kb / 1024, 1)) + " MB of model weights. [" + _t() + "]")
        else:
            print("warn: phone rpc-server holds no weights yet (VmRSS 0) - check the phone log.")
    _save_run_json(run_dir, {
        "model": model_name,
        "fit": plan["fit"],
        "total_layers": plan["total_layers"],
        # P1-1b: record the ACTUAL split (phone_layers forced onto the
        # phone), not just the planner's. Otherwise run.json says the phone
        # holds 0 layers for a 3B and telemetry shows laptop_only.
        "assignments": _actual_assignments(plan, phone_layers, plan["total_layers"]),
        "ngl": ngl,
        "tensor_split": split_arg,
        "first_tokens": tokens,
        "phone_vm_rss_kb": proof_kb,
        "phone_temp_c": temp,
        "server_port": server_port,
        "rpc_port": rpc_port,
        "rpc_pid": rpc_pid,
        "llama_pid": llama_pid,
        "run_dir": str(run_dir),
    })
    pm.save_state({
        "status": "up",
        "model": model_name,
        "run_dir": str(run_dir),
        "llama_pid": llama_pid,
        "rpc_pid": rpc_pid,
        "server_port": server_port,
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    _spawn_watchdog(config, run_dir)
    print("READY: http://127.0.0.1:" + str(server_port) + " - up log: " + str(run_dir) + " (total " + _t() + ")")
    return {"status": "ready", "model": model_name, "fit": plan["fit"],
            "total_layers": plan["total_layers"],
            "assignments": _actual_assignments(plan, phone_layers, plan["total_layers"]),
            "ngl": ngl, "tensor_split": split_arg, "first_tokens": tokens,
            "phone_vm_rss_kb": proof_kb, "phone_temp_c": temp,
            "server_port": server_port, "rpc_port": rpc_port,
            "rpc_pid": rpc_pid, "llama_pid": llama_pid,
            "run_dir": str(run_dir), "url": "http://127.0.0.1:" + str(server_port)}


def cmd_up(args):
    """CLI wrapper: run do_up, return the exit code (0 on success).
    TFError propagates to main(), which prints it and returns 1 — unchanged.
    """
    do_up(args)
    return 0


def do_down(args):
    """Stop the stack. Returns a dict for the backend / API; the CLI
    wrapper cmd_down returns the exit code. Prints as before, raises
    TFError as before.
    """
    config = _config()
    state = pm.load_state()
    server_port = config["ports"]["llama_server"]
    rpc_port = config["ports"]["rpc_server"]
    if args.force:
        print("down --force: killing every llama-server by image name.")
        pm.stop_llama_servers_by_image()
    elif state and state.get("llama_pid"):
        # P2-3 (B7): don't claim we stopped it when it was already gone.
        if pm.pid_alive(state["llama_pid"]):
            pm.stop_pid_tree(state["llama_pid"])
            print("stopped llama-server (PID " + str(state["llama_pid"]) + ").")
        else:
            print("llama-server already stopped (PID " + str(state["llama_pid"]) + ").")
    if adb.device_present(config):
        pid = adb.pidof(config, "rpc-server")
        if pid:
            adb.shell(config, "kill " + pid)
            print("stopped rpc-server on the phone (PID " + pid + ").")
    fwd = AdbForward(config, rpc_port)
    print("adb forward: " + fwd.remove())
    pm.clear_state()
    for _ in range(10):
        if not pm.port_in_use(server_port) and not pm.port_in_use(rpc_port):
            break
        time.sleep(0.5)
    if pm.port_in_use(server_port):
        raise TFError("TF-ORCH-005", "Port " + str(server_port) + " still in use after down.",
                      "Run: python tetherflow.py down --force, then retry.")
    if pm.port_in_use(rpc_port):
        raise TFError("TF-ORCH-005", "Port " + str(rpc_port) + " still in use after down.",
                      "run .\\platform-tools\\adb.exe forward --remove-all, then retry.")
    print("down: clean. Ports " + str(rpc_port) + " + " + str(server_port) + " free.")
    return {"status": "down", "server_port": server_port, "rpc_port": rpc_port}


def cmd_down(args):
    """CLI wrapper: run do_down, return the exit code (0 on success)."""
    do_down(args)
    return 0


def do_status(args):
    """Show the stack state. Returns a dict for the backend / API; the CLI
    wrapper cmd_status returns the exit code. Prints as before."""
    config = _config()
    state = pm.load_state()
    if not state or state.get("status") != "up":
        print("status: down (no state file).")
        return {"status": "down", "reason": "no state file"}
    server_port = state.get("server_port", config["ports"]["llama_server"])
    llama_pid = state.get("llama_pid")
    alive = pm.pid_alive(llama_pid) if llama_pid else False
    port_listening = pm.port_in_use(server_port)
    health_ok = _healthy(server_port)
    # P0-4: a state file that says "up" but nothing alive and nothing
    # healthy is a stale state, not "up". Report "failed" so the dashboard
    # and the backend stop showing green for a dead server (and Start works
    # again instead of 409 "already up").
    if not alive and not health_ok:
        print("status: failed (stale state) - model " + str(state.get("model", "?")) + " since " + str(state.get("started", "?")))
        print("llama-server PID " + str(llama_pid) + ": NOT RUNNING (stale state)")
        print("port :" + str(server_port) + ": " + ("listening" if port_listening else "free"))
        print("health: NOT OK")
        return {"status": "failed", "reason": "stale state: llama-server not running and health check failed",
                "model": state.get("model"), "started": state.get("started"),
                "server_port": server_port, "llama_pid": llama_pid, "llama_alive": alive,
                "port_listening": port_listening, "health_ok": health_ok,
                "phone_rpc_pid": None, "phone_log_last_line": None}
    print("status: up since " + str(state.get("started", "?")) + " - model " + str(state.get("model", "?")))
    print("llama-server PID " + str(llama_pid) + ": " + ("running" if alive else "NOT RUNNING (stale state)"))
    print("port :" + str(server_port) + ": " + ("listening" if port_listening else "free"))
    print("health: " + ("ok" if health_ok else "NOT OK"))
    rpc_pid = None
    phone_log_last = None
    if adb.device_present(config):
        rpc_pid = adb.rpc_server_running(config)
        print("phone rpc-server: " + ("PID " + rpc_pid if rpc_pid else "not running"))
        try:
            log = adb.rpc_server_log(config)
            lines = [l for l in log.splitlines() if l.strip()]
            if lines:
                phone_log_last = lines[-1]
                print("phone log (last line): " + lines[-1])
        except TFError:
            pass
    return {"status": "up", "model": state.get("model"), "started": state.get("started"),
            "server_port": server_port, "llama_pid": llama_pid, "llama_alive": alive,
            "port_listening": port_listening, "health_ok": health_ok,
            "phone_rpc_pid": rpc_pid, "phone_log_last_line": phone_log_last,
            # P1-1c: telemetry needs run_dir to find run.json. The state file
            # has it, but do_status never passed it through, so telemetry's
            # run_dir was always None and it always fell back to do_fit.
            "run_dir": state.get("run_dir")}


def cmd_status(args):
    """CLI wrapper: run do_status, return the exit code (0)."""
    do_status(args)
    return 0


def do_fit(args):
    """Show the fit plan for a model. Returns the SplitPlan dict (for the
    backend / API); the CLI wrapper cmd_fit returns the exit code.
    Prints the plan JSON + the FIT line, as before."""
    config = _config()
    try:
        model = resolve_model(args.model)
        plan = _plan_dict(fit_model(str(model), ctx=config["planner"]["context_length"]))
    except TFError:
        raise
    except (ValueError, FileNotFoundError) as e:
        # P0-6: the planner raises plain ValueError/FileNotFoundError for a
        # bad ctx (TF-CONFIG-004) or a corrupt GGUF (TF-PLAN-002/003).
        # Convert to TFError so the CLI prints a clean error, not a traceback.
        m = re.search(r"TF-[A-Z]+-\d+", str(e))
        code = m.group(0) if m else "TF-API-000"
        raise TFError(code, str(e), "Check the model file and context, then retry.")
    print(json.dumps(plan, indent=2))
    print("FIT: " + plan["fit"] + " - " + plan["reason"])
    return plan


def cmd_fit(args):
    """CLI wrapper: run do_fit, return the exit code (0)."""
    do_fit(args)
    return 0


def do_doctor(args):
    """Check the whole setup. Returns a dict for the backend / API; the CLI
    wrapper cmd_doctor returns the exit code (1 if any check FAILs, else 0).
    Prints as before."""
    config = _config()
    results = []

    def check(name, ok, detail, warn=False):
        results.append((name, "WARN" if warn else ("PASS" if ok else "FAIL"), detail))

    check("python", sys.version_info >= (3, 10), sys.version.split()[0])
    try:
        load_config(str(CONFIG_PATH))
        check("config", True, "tetherflow.toml loads")
    except Exception as e:
        check("config", False, str(e))
    try:
        out = adb.run_adb(config, ["version"])
        check("adb", True, out.splitlines()[0] if out else "adb replies")
    except TFError as e:
        check("adb", False, e.message)
    try:
        devs = adb.devices(config)
        check("phone", bool(devs), ", ".join(devs) if devs else "no device")
    except TFError as e:
        check("phone", False, e.message)
    try:
        temp = adb.phone_temp_c(config)
        check("phone temp", temp <= config["phone"]["temp_max_c"], str(temp) + "C")
    except TFError as e:
        check("phone temp", False, e.message)
    server_port = config["ports"]["llama_server"]
    rpc_port = config["ports"]["rpc_server"]
    busy = pm.port_in_use(server_port) or pm.port_in_use(rpc_port)
    check("ports", not busy, "8080 + 50052 free" if not busy else "a port is busy")
    exe = REPO_ROOT / "llama.cpp" / pm.llama_server_exe()
    try:
        out = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=15)
        text = (out.stdout + out.stderr).strip()
        check("llama-server", "12887" in text, text[:80] if text else "(no output)")
    except Exception as e:
        check("llama-server", False, str(e))
    try:
        remote = config["phone"]["remote_path"]
        if adb.phone_file_exists(config, remote):
            check("phone binary", True, "present at " + remote)
        else:
            _local, binary, _libs = _local_android_binaries(config)
            check("phone binary", False, "not on the phone (up will push it)", warn=binary.exists())
    except TFError as e:
        check("phone binary", False, e.message)
    try:
        m = first_model()
        plan = _plan_dict(fit_model(str(m), ctx=config["planner"]["context_length"]))
        check("model", True, m.name + " (" + plan["fit"] + ")")
    except TFError as e:
        check("model", False, e.message)
    try:
        logs_dir = pm.RUN_ROOT
        logs_dir.mkdir(parents=True, exist_ok=True)
        probe = logs_dir / ".doctor-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        check("logs", True, "writable: " + str(logs_dir))
    except Exception as e:
        check("logs", False, str(e))

    for name, status, detail in results:
        print(status + "  " + name + ": " + detail)
    fails = sum(1 for _n, s, _d in results if s == "FAIL")
    warns = sum(1 for _n, s, _d in results if s == "WARN")
    print("doctor: " + str(len(results) - fails - warns) + "/" + str(len(results)) + " PASS" + (", " + str(warns) + " WARN" if warns else ""))
    return {"checks": [{"name": n, "status": s, "detail": d} for n, s, d in results],
            "passed": len(results) - fails - warns, "failed": fails, "warned": warns,
            "total": len(results)}


def cmd_doctor(args):
    """CLI wrapper: run do_doctor, return 1 if any check FAILs, else 0."""
    result = do_doctor(args)
    return 1 if result["failed"] else 0


def cmd_bench(args):
    print("bench: not built yet (Module 7).")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tetherflow", description="TetherFlow orchestrator: split LLM inference across laptop + phone.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_up = sub.add_parser("up", help="Start the stack and prove the first token.")
    p_up.add_argument("--model", default="3B", help="Model name or .gguf file (default: 3B).")
    p_up.add_argument("--cpu-only", action="store_true", help="Skip the GPU (laptop CPU only; the phone gets no layers in this build).")
    p_up.add_argument("--tensor-split", default=None, help="Override the phone,laptop split fractions, e.g. 0.333,0.667 (calibration). Default: from the planner.")
    p_up.set_defaults(func=cmd_up)

    p_down = sub.add_parser("down", help="Stop the stack.")
    p_down.add_argument("--force", action="store_true", help="Kill every llama-server by image name (escape hatch for orphaned servers).")
    p_down.set_defaults(func=cmd_down)

    p_status = sub.add_parser("status", help="Show the stack state.")
    p_status.set_defaults(func=cmd_status)

    p_fit = sub.add_parser("fit", help="Show the fit plan for a model.")
    p_fit.add_argument("--model", default="3B", help="Model name or .gguf file (default: 3B).")
    p_fit.set_defaults(func=cmd_fit)

    p_doctor = sub.add_parser("doctor", help="Check the whole setup.")
    p_doctor.set_defaults(func=cmd_doctor)

    p_bench = sub.add_parser("bench", help="Benchmark (Module 7).")
    p_bench.set_defaults(func=cmd_bench)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except TFError as e:
        print("error: " + str(e), file=sys.stderr)
        return 1
    except Exception:
        traceback.print_exc()
        print("TF-ORCH-000: unexpected error. Paste the traceback above when reporting this.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
