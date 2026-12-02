"""tetherflow up/down/status/fit/doctor - the Module 4 orchestrator CLI.
Usage: python tetherflow.py up --model 3B"""

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from config_loader import load_config
from planner.fit_advisor import fit_model

from orchestrator import adb
from orchestrator.errors import TFError
from orchestrator.process_manager import (port_in_use, new_run_dir, start_llama_server,
                                          stop_pid_tree, save_state, load_state, clear_state)
from orchestrator.transport import AdbForward


def resolve_model(name):
    p = Path(name)
    if p.exists():
        return p
    matches = sorted(Path("models").glob("*" + name + "*.gguf"))
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise TFError("TF-ORCH-002", "No model matching '" + name + "' in models/.",
                      "Put the .gguf file in models/ or pass the full path.")
    raise TFError("TF-ORCH-002", "Model name '" + name + "' matches more than one file: " +
                  ", ".join(str(m) for m in matches) + ".",
                  "Pass the full path to one file.")


def _plan_dict(plan):
    """fit_model returns a SplitPlan object, not a dict. Dump it to plain
    JSON-safe values so the rest of this file can use ["fit"] etc."""
    if hasattr(plan, "model_dump"):
        return plan.model_dump(mode="json")
    return plan

def phone_layers_for(plan):
    total = plan["total_layers"]
    phone = sum(a["layer_count"] for a in plan["assignments"] if a["device"] == "phone")
    if phone == 0:
        phone = max(1, total // 3)
        print("Gate 1 note: planner put all " + str(total) + " layers on the GPU; forcing " +
              str(phone) + " onto the phone so the run actually crosses USB.")
    return phone


def wait_health(port, timeout):
    url = "http://127.0.0.1:" + str(port) + "/health"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                body = json.loads(r.read().decode("utf-8"))
                if r.status == 200 and body.get("status") == "ok":
                    return True
        except Exception:
            pass
        time.sleep(1)
    return False


def first_token(port, prompt="The capital of France is"):
    url = "http://127.0.0.1:" + str(port) + "/completion"
    payload = json.dumps({"prompt": prompt, "n_predict": 8, "temperature": 0}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        body = json.loads(r.read().decode("utf-8"))
    text = body.get("content", "")
    if not text.strip():
        raise TFError("TF-ORCH-009", "llama-server answered but returned no tokens.",
                      "Check the server log in the latest logs/ folder.")
    return text


def _push_phone_binaries(config):
    local_dir = Path(config["paths"]["android_bin_dir"])
    if not (local_dir / "ggml-rpc-server").exists():
        alt = Path("llama-android") / "llama-b12887"
        if (alt / "ggml-rpc-server").exists():
            local_dir = alt
        else:
            raise TFError("TF-ORCH-003", "Phone binary ggml-rpc-server not found in " +
                          str(local_dir) + " or " + str(alt) + ".",
                          "Re-extract the b12887 Android arm64 tarball (see MODULE3.md).")
    adb.push(config, local_dir / "ggml-rpc-server", config["phone"]["remote_path"])
    adb.shell(config, "chmod +x " + config["phone"]["remote_path"])
    for so in sorted(local_dir.glob("*.so")):
        adb.push(config, so, "/data/local/tmp/" + so.name)
    adb.push(config, Path("orchestrator") / "start-rpc.sh", "/data/local/tmp/start-rpc.sh")
    adb.shell(config, "chmod +x /data/local/tmp/start-rpc.sh")


def _spawn_watchdog(run_dir):
    log = open(run_dir / "watchdog.log", "w", encoding="utf-8")
    subprocess.Popen([sys.executable, "-m", "orchestrator.watchdog"],
                     stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)


def cmd_up(args):
    config = load_config()
    model = resolve_model(args.model)
    ctx = args.ctx or config["planner"]["context_length"]
    rpc_port = config["ports"]["rpc_server"]
    server_port = config["ports"]["llama_server"]
    run_dir = new_run_dir()
    print("run log: " + str(run_dir))

    # 1. Fit-gate: never start a model that does not fit.
    plan = _plan_dict(fit_model(str(model), ctx=ctx))
    if plan["fit"] == "does_not_fit":
        raise TFError("TF-ORCH-001", "Model does not fit: " + plan["reason"],
                      "Close apps to free RAM, or pick a smaller model.")
    print("fit: " + plan["fit"] + " - " + plan["reason"])
    total = plan["total_layers"]

    # 2. Phone must be there.
    if not adb.device_present(config):
        raise TFError("TF-ADB-001", "No device found. Check cable, USB Debugging ON, tap Allow on phone.",
                      "Run: .\\platform-tools\\adb.exe devices")

    # 3. Temp guard.
    temp = adb.phone_temp_c(config)
    print("phone temp: " + str(temp) + "C")
    if temp > config["phone"]["temp_max_c"]:
        raise TFError("TF-ORCH-010", "Phone too hot (" + str(temp) + "C > " + str(config["phone"]["temp_max_c"]) + "C).",
                      "Let the phone cool down and retry.")
    if temp > config["phone"]["temp_warn_c"]:
        print("warn: phone warm (" + str(temp) + "C), watch it during the run.")

    # 4. Ports free.
    if port_in_use(server_port):
        raise TFError("TF-ORCH-005", "Port " + str(server_port) + " is already in use.",
                      "Run: python tetherflow.py down --force, then retry.")

    # 5. Binary on the phone (push if missing).
    remote = config["phone"]["remote_path"]
    if not adb.phone_file_exists(config, remote):
        print("pushing rpc-server to the phone...")
        _push_phone_binaries(config)
    else:
        print("rpc-server already on the phone.")
    # 5b. Launcher script, pushed separately: the binary was already here
    # from Module 3, so the push above was skipped and the script never
    # landed. Launching without it fails silently.
    if not adb.phone_file_exists(config, "/data/local/tmp/start-rpc.sh"):
        print("pushing start-rpc.sh to the phone...")
        adb.push(config, Path("orchestrator") / "start-rpc.sh", "/data/local/tmp/start-rpc.sh")
        adb.shell(config, "chmod +x /data/local/tmp/start-rpc.sh")

    # 6. rpc-server: reuse a healthy one, else start it.
    pid = adb.rpc_server_running(config)
    if pid:
        print("reusing rpc-server already running on the phone (PID " + pid + ").")
    else:
        pid = adb.start_rpc_server(config)
        print("rpc-server started on the phone (PID " + pid + ").")

    # 7. Forward.
    fwd = AdbForward(config, rpc_port)
    print("adb forward: " + fwd.ensure())

    # 8. llama-server. -ngl caps GPU layers; the rest flow to the RPC phone.
    phone_layers = phone_layers_for(plan)
    ngl = 0 if args.cpu_only else total
    split_arg = []
    if not args.cpu_only:
        gpu_frac = round((total - phone_layers) / total, 3)
        phone_frac = round(phone_layers / total, 3)
        split_arg = ["--tensor-split", str(gpu_frac) + "," + str(phone_frac)]
    llama_exe = Path("llama.cpp") / "llama-server.exe"
    if not llama_exe.exists():
        raise TFError("TF-ORCH-004", "llama-server.exe not found in llama.cpp/.",
                      "Re-extract the b12887 Windows zip into llama.cpp/.")
    server_log = run_dir / "llama-server.log"
    cmd = ["-m", str(model), "--host", "127.0.0.1", "--port", str(server_port),
           "--rpc", "127.0.0.1:" + str(rpc_port), "-ngl", str(ngl),
           "--cache-type-k", "q8_0", "--cache-type-v", "q8_0",
           "-c", str(ctx)] + split_arg
    print("starting llama-server: -ngl " + str(ngl) + " (all offloadable; split governs), " + str(phone_layers) + " layers to the phone. split " + str(split_arg))
    proc = start_llama_server(llama_exe, cmd, server_log)

    # 9. Health poll (60s floor, scales with model size).
    size_gb = model.stat().st_size / (1024 ** 3)
    timeout = max(60, int(size_gb * 15))
    if not wait_health(server_port, timeout):
        stop_pid_tree(proc.pid)
        raise TFError("TF-ORCH-006", "llama-server did not answer /health within " + str(timeout) + "s.",
                      "Check " + str(server_log) + " for the last lines.")
    print("llama-server healthy on :" + str(server_port))

    # 10. First token = the proof the pipe works.
    text = first_token(server_port)
    print("first tokens: " + text.strip())

    # 11. Phone proof from the server log.
    log_text = server_log.read_text(encoding="utf-8", errors="ignore")
    proof = [line for line in log_text.splitlines() if "rpc" in line.lower()]
    if proof:
        print("PHONE PROOF (server log lines naming RPC):")
        for line in proof[:10]:
            print("  " + line.strip())
    else:
        print("warn: no RPC lines in the server log yet - read " + str(server_log) +
              " before calling Gate 1 done.")

    save_state({"status": "up", "llama_pid": proc.pid, "rpc_pid": pid,
                "model": str(model), "server_port": server_port, "rpc_port": rpc_port,
                "run_dir": str(run_dir), "ngl": ngl, "phone_layers": phone_layers})
    _spawn_watchdog(run_dir)
    print("READY: http://127.0.0.1:" + str(server_port) + " - up log: " + str(run_dir))
    return 0


def cmd_down(args):
    config = load_config()
    state = load_state()
    rpc_port = config["ports"]["rpc_server"]
    server_port = config["ports"]["llama_server"]
    if state and state.get("llama_pid"):
        stop_pid_tree(state["llama_pid"])
        print("stopped llama-server (PID " + str(state["llama_pid"]) + ").")
    if adb.device_present(config):
        pid = adb.pidof(config, "rpc-server")
        if pid:
            adb.shell(config, "kill " + pid)
            print("stopped rpc-server on the phone (PID " + pid + ").")
    try:
        print("adb forward: " + AdbForward(config, rpc_port).remove())
    except TFError as e:
        print("warn: could not remove forward (" + str(e) + ") - phone may be unplugged.")
    clear_state()
    if port_in_use(server_port):
        raise TFError("TF-ORCH-005", "Port " + str(server_port) + " still in use after down.",
                      "Run: python tetherflow.py down --force, then check Task Manager.")
    print("down: clean. Ports " + str(rpc_port) + " + " + str(server_port) + " free.")
    return 0


def cmd_status(args):
    config = load_config()
    state = load_state()
    if not state:
        print("status: down (no state file).")
        return 0
    print("status: " + state.get("status", "?"))
    print("model: " + state.get("model", "?"))
    print("llama-server PID: " + str(state.get("llama_pid")) + " - port " +
          str(state.get("server_port")) +
          (" in use" if port_in_use(state.get("server_port", 0)) else " free"))
    try:
        pid = adb.rpc_server_running(config)
        print("rpc-server on phone: " + ("PID " + pid if pid else "not running"))
        print("phone temp: " + str(adb.phone_temp_c(config)) + "C")
    except TFError as e:
        print("phone: unreachable (" + str(e) + ")")
    print("run log: " + state.get("run_dir", "?"))
    return 0


def cmd_fit(args):
    config = load_config()
    model = resolve_model(args.model)
    ctx = args.ctx or config["planner"]["context_length"]
    plan = _plan_dict(fit_model(str(model), ctx=ctx))
    print(json.dumps(plan, indent=2))
    print("FIT: " + plan["fit"] + " - " + plan["reason"])
    return 0


def cmd_doctor(args):
    config = load_config()
    results = []

    def run_check(name, fn):
        try:
            detail = fn()
            results.append((name, True, detail))
        except Exception as e:
            results.append((name, False, str(e)))

    def py_version():
        if sys.version_info < (3, 10):
            raise Exception("Python " + sys.version.split()[0])
        return sys.version.split()[0]

    def cfg_ok():
        return config["project"]["name"] + " " + config["project"]["version"]

    def adb_version():
        return adb.run_adb(config, ["version"]).splitlines()[0]

    def device_ok():
        if not adb.device_present(config):
            raise Exception("no device in 'device' state")
        return str(adb.devices(config))

    def temp_ok():
        t = adb.phone_temp_c(config)
        if t > config["phone"]["temp_max_c"]:
            raise Exception("phone " + str(t) + "C over max " + str(config["phone"]["temp_max_c"]) + "C")
        return str(t) + "C"

    def ports_free():
        busy = [p for p in (config["ports"]["llama_server"], config["ports"]["rpc_server"])
                if port_in_use(p)]
        if busy:
            raise Exception("busy: " + ", ".join(str(p) for p in busy) + " - run: python tetherflow.py down")
        return "8080 + 50052 free"

    def server_version():
        exe = Path("llama.cpp") / "llama-server.exe"
        if not exe.exists():
            raise Exception("llama.cpp/llama-server.exe missing")
        out = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=15)
        for line in (out.stdout + out.stderr).splitlines():
            if "build 12887" in line:
                return line.strip()
        raise Exception("unexpected version: " + (out.stdout + out.stderr).strip()[:80])

    def phone_binary():
        if not adb.phone_file_exists(config, config["phone"]["remote_path"]):
            raise Exception("rpc-server not on the phone yet (up will push it)")
        return config["phone"]["remote_path"]

    def model_ok():
        model = resolve_model("3B")
        plan = _plan_dict(fit_model(str(model), ctx=config["planner"]["context_length"]))
        return plan["fit"] + " (" + str(plan["total_layers"]) + " layers)"

    def logs_ok():
        return str(new_run_dir())

    run_check("python >= 3.10", py_version)
    run_check("config loads", cfg_ok)
    run_check("adb present", adb_version)
    run_check("phone connected", device_ok)
    run_check("phone temp", temp_ok)
    run_check("ports free", ports_free)
    run_check("llama-server b12887", server_version)
    run_check("phone binary", phone_binary)
    run_check("3B model fits", model_ok)
    run_check("logs writable", logs_ok)

    failed = 0
    for name, ok, detail in results:
        print(("PASS " if ok else "FAIL ") + name + " - " + detail)
        if not ok:
            failed += 1
    if failed:
        print("doctor: " + str(failed) + " check(s) failed.")
        return 1
    print("doctor: all PASS.")
    return 0


def cmd_bench(args):
    raise TFError("TF-ORCH-010", "bench lands in Module 7.",
                  "Use: python tetherflow.py up, then check tok/s in the server log.")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tetherflow", description="TetherFlow orchestrator (Module 4).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_up = sub.add_parser("up", help="Start the stack and prove the first token.")
    p_up.add_argument("--model", required=True, help="3B, 14B, or a path to a .gguf file")
    p_up.add_argument("--ctx", type=int, default=None)
    p_up.add_argument("--cpu-only", action="store_true", help="Skip the GPU even if one is present")
    p_up.set_defaults(fn=cmd_up)
    p_down = sub.add_parser("down", help="Stop everything and free the ports.")
    p_down.add_argument("--force", action="store_true")
    p_down.set_defaults(fn=cmd_down)
    p_status = sub.add_parser("status", help="Show what is running.")
    p_status.set_defaults(fn=cmd_status)
    p_fit = sub.add_parser("fit", help="Planner verdict for a model.")
    p_fit.add_argument("model")
    p_fit.add_argument("--ctx", type=int, default=None)
    p_fit.set_defaults(fn=cmd_fit)
    p_doc = sub.add_parser("doctor", help="Check every precondition.")
    p_doc.set_defaults(fn=cmd_doctor)
    p_bench = sub.add_parser("bench", help="Benchmarks (Module 7, not built yet).")
    p_bench.set_defaults(fn=cmd_bench)
    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except TFError as e:
        print(str(e), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())