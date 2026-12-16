"""Orchestrator CLI: up / down / status / fit / doctor / bench.

One entry point for the whole stack: fit-gate -> phone -> forward ->
llama-server -> health -> first token -> proof. Every failure is a
TFError with a plain-English fix; nothing here prints a bare traceback.
"""

import argparse
import json
import os
import re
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
from planner import calibration as cal  # noqa: E402
from planner.fit_advisor import fit_model  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "tetherflow.toml"
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_ORIG_URLOPEN = urllib.request.urlopen


def _urlopen_local(url_or_req, timeout=3):
    """Open local 127.0.0.1 URL bypassing HTTP(S)_PROXY unless urlopen was monkeypatched."""
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        return urllib.request.urlopen(url_or_req, timeout=timeout)
    return _DIRECT_OPENER.open(url_or_req, timeout=timeout)


def _config():
    return load_config(str(CONFIG_PATH))


def _plan_dict(plan):
    return plan.model_dump(mode="json")


def resolve_model(name):
    """Any .gguf in models/ or a registered folder, by exact filename
    or substring (3B still works)."""
    from orchestrator import model_registry
    config = _config()
    found = model_registry.find_model(config, name)
    if found is not None:
        return found
    models_dir = REPO_ROOT / config["paths"]["models_dir"]
    if os.environ.get("TETHERFLOW_MOCK") in ("1", "2"):
        # Hermetic mock (Batch H): synthetic path, fit_model fakes the rest.
        return models_dir / ("Qwen2.5-" + name.upper() + "-Instruct-Q4_K_M.gguf")
    raise TFError("TF-PLAN-001", "no model matching '" + name + "' in models/ or registered folders.",
                  "put the .gguf in " + str(models_dir) + ", or add its folder: "
                  "python tetherflow.py models --add <folder>")


def first_model():
    """First target .gguf anywhere registered (doctor uses this).
    Skips the speculative draft model when larger target models exist so
    `doctor` without --model verifies a real inference model."""
    from orchestrator import model_registry
    cfg = _config()
    matches = model_registry.all_model_files(cfg)
    if matches:
        draft = cfg.get("spec", {}).get("draft_model", "")
        non_draft = [m for m in matches if m.name.lower() != draft.lower()]
        return non_draft[0] if non_draft else matches[0]
    raise TFError("TF-PLAN-001", "no .gguf model in models/ or registered folders.",
                  "add a folder: python tetherflow.py models --add <folder>")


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
    ggml_libs = sorted(local_dir.glob("libggml*.so"))
    libs = ggml_libs if ggml_libs else sorted(local_dir.glob("*.so"))
    return local_dir, binary, libs


def _push_phone_binaries(config):
    """Push the rpc-server binary + required libggml*.so libs + launcher
    when missing. Pushes only libggml*.so (~55 MB vs ~291 MB total) when
    available, saving ~236 MB over USB on fresh phones."""
    _local_dir, binary, libs = _local_android_binaries(config)
    remote = config["phone"]["remote_path"]
    if not binary.exists():
        raise TFError("TF-ORCH-010", "phone binary not found locally: " + str(binary) + ".",
                      "check [paths] android_bin_dir in tetherflow.toml (Module 3 build).")
    # One combined shell call (exists + .so count + build stamp).
    lib_glob = "libggml*.so" if all(p.name.startswith("libggml") for p in libs) and libs else "*.so"
    _probe = adb.shell(config, "test -f " + remote + " && echo yes || echo no; "
                               "ls /data/local/tmp/" + lib_glob + " 2>/dev/null | wc -l; "
                               "cat /data/local/tmp/.tf-build 2>/dev/null || echo none")
    _lines = _probe.splitlines()
    _stamp = _lines[2].strip() if len(_lines) > 2 else "none"
    need_binary = not (_lines and _lines[0].strip() == "yes") or _stamp != "b12887-2"
    try:
        _so_count = int(_lines[1].strip()) if len(_lines) > 1 else 0
    except ValueError:
        _so_count = 0
    need_libs = _so_count != len(libs)
    if need_binary or need_libs:
        # Kill existing rpc-server safely via pidof (never pkill -f, which
        # matches its own sh -c command string on Android).
        try:
            adb.shell(config, 'p=$(pidof rpc-server); [ -n "$p" ] && kill $p || true')
        except TFError:
            pass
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
    # Re-push only when the stamp says the phone copy may be stale;
    # stamp is written LAST, after binary+libs+script (audit2 C6).
    if need_binary or need_libs or _stamp != "b12887-2":
        adb.run_adb(config, ["push", str(script), "/data/local/tmp/start-rpc.sh"])
        adb.shell(config, "chmod +x /data/local/tmp/start-rpc.sh; "
                          "echo b12887-2 > /data/local/tmp/.tf-build")


def _validate_tensor_split(raw):
    """Parse + validate a --tensor-split override BEFORE any phone setup
    (audit I11: it used to be checked after push/temp/ports, and 0,1 /
    1,0 were accepted). Returns (phone_frac, gpu_frac) or None."""
    if not raw:
        return None
    parts = raw.split(",")
    if len(parts) != 2:
        raise TFError("TF-ORCH-014", "--tensor-split needs two fractions (phone,laptop), e.g. 0.333,0.667.",
                      "Run: python tetherflow.py up --model 3B --tensor-split 0.333,0.667")
    try:
        vals = [float(x) for x in parts]
    except ValueError:
        raise TFError("TF-ORCH-014", "--tensor-split fractions must be numbers, e.g. 0.333,0.667.",
                      "Run: python tetherflow.py up --model 3B --tensor-split 0.333,0.667")
    if abs(sum(vals) - 1.0) > 0.01 or any(v <= 0 or v >= 1 for v in vals):
        raise TFError("TF-ORCH-014", "--tensor-split fractions must be between 0 and 1 (exclusive) and sum to 1.",
                      "Run: python tetherflow.py up --model 3B --tensor-split 0.333,0.667")
    return vals[0], vals[1]


def spec_enabled(config, args):
    """--spec / --no-spec flag wins; else [spec] enabled in the toml.
    Dashboard passes spec=True/False; CLI default None = config."""
    flag = getattr(args, "spec", None)
    if flag is not None:
        return bool(flag)
    return bool(config.get("spec", {}).get("enabled", False))


def resolve_draft_model(config):
    """Find the draft .gguf: exact [spec] draft_model name in models/
    or registered folders, else any *0.5B*Q4_K_M*.gguf (the official
    Qwen file is lowercase qwen2.5-0.5b-instruct-q4_k_m.gguf)."""
    from orchestrator import model_registry
    name = config.get("spec", {}).get("draft_model",
               "Qwen2.5-0.5B-Instruct-Q4_K_M.gguf")
    found = model_registry.find_model(config, name)
    if found is not None:
        return found
    for f in model_registry.all_model_files(config):
        low = f.name.lower()
        if "0.5b" in low and "q4_k_m" in low:
            return f
    models_dir = REPO_ROOT / config["paths"]["models_dir"]
    raise TFError(
        "TF-SPEC-001",
        "speculative decoding is on but the draft model is missing: "
        + name + " not found in " + str(models_dir) + ".",
        "download Qwen2.5-0.5B-Instruct Q4_K_M (~0.49GB) from "
        "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF "
        "into models, or run without --spec.")


def spec_server_args(config, draft_path):
    """llama-server flags for draft-simple speculative decoding
    (b12887). CRITICAL: -devd CUDA0 -ngld 99 pins the draft to the
    laptop GPU. Without the pin, RPC device enumeration can place
    draft layers on the phone — proof would jump and every draft
    token would cross USB, killing the speedup."""
    spec = config.get("spec", {})
    return ["--spec-type", "draft-simple",
            "--spec-draft-model", str(draft_path),
            "--spec-draft-n-max", str(int(spec.get("n_max", 2))),
            "--spec-draft-p-min", str(float(spec.get("p_min", 0.0))),
            "-devd", str(spec.get("device", "CUDA0")),
            "-ngld", "99"]


def execution_split(plan, total_layers, model_path, config, force_split=True):
    """Derive what llama-server actually runs from the planner's 3-way plan.

    Audit C1 (2026-12-14): the old code ran -ngl <total> with a 2-way
    tensor-split, silently dropping the planner's laptop-CPU assignment
    and stuffing every non-phone layer into VRAM — the 14B passed the
    fit gate, then died loading. Correct semantics: -ngl is the number
    of OFFLOADED layers (GPU + phone); the remainder stays on laptop
    CPU; --tensor-split fractions divide the offloaded layers between
    devices in order [RPC/phone, CUDA/laptop] (calibrated 2026-12-02).

    When the planner gives the phone 0 layers (model fits the laptop),
    force a few layers across USB so the run genuinely splits and the
    proof means something. Returns (phone, gpu, cpu, ngl, split_arg).
    """
    gpu = cpu = phone = 0
    for a in plan.get("assignments", []):
        n = int(a.get("layer_count", 0))
        if a.get("device") == "phone":
            phone += n
        elif a.get("compute") == "gpu":
            gpu += n
        else:
            cpu += n
    if phone == 0 and force_split:
        # Speed: a handful of layers proves the crossing; every forced
        # layer is USB transfer at load + phone compute per token.
        forced = max(2, total_layers // 12)
        max_share = int(total_layers * config["planner"]["max_phone_share_pct"] / 100)
        forced = min(forced, max_share)
        try:
            free_bytes = adb.phone_free_gb(config) * 1024 ** 3
            cal_info = plan.get("calibration") if isinstance(plan, dict) else None
            cal_factor = (float(cal_info["factor"])
                          if (isinstance(cal_info, dict) and cal_info.get("applied")
                              and isinstance(cal_info.get("factor"), (int, float)))
                          else 1.0)
            bytes_per_layer = (model_path.stat().st_size / total_layers) * cal_factor
            ram_cap = int(free_bytes * 0.8 / bytes_per_layer)
            forced = min(forced, ram_cap)
        except TFError:
            pass  # phone unreadable here; the device check already said so
        if forced <= 0:
            raise TFError("TF-ORCH-013", "The phone has no free RAM for even one layer.",
                          "close apps on the phone, then retry.")
        # Take forced layers from CPU first: same phone load, strictly
        # less slow CPU work (stage analysis 2026-12-14).
        take_cpu = min(forced, cpu)
        cpu -= take_cpu
        gpu -= (forced - take_cpu)
        phone = forced
        print("note: planner fits this model on the laptop; forcing " + str(forced) +
              " layers onto the phone so the run crosses USB.")
    ngl = gpu + phone
    if ngl == 0:
        split_arg = []
    elif gpu == 0:
        split_arg = ["--tensor-split", "1,0"]
    elif phone == 0:
        split_arg = ["--tensor-split", "0,1"]
    else:
        phone_frac = round(phone / ngl, 6)
        gpu_frac = round(1.0 - phone_frac, 6)
        split_arg = ["--tensor-split", str(phone_frac) + "," + str(gpu_frac)]
    return phone, gpu, cpu, ngl, split_arg


def _actual_assignments(plan, phone_layers, gpu_layers, cpu_layers, total_layers):
    """Layer assignments matching the ACTUAL executed split (gpu/cpu/phone
    counts), for run.json + telemetry + dashboard. Layer indices are
    sequential bookkeeping; llama.cpp assigns offloaded layers to
    devices by proportion, so counts are the truth, indices approximate."""
    assignments = plan.get("assignments", [])
    total_ram = sum(float(a.get("est_ram_gb", 0)) for a in assignments)
    per_layer = total_ram / total_layers if total_layers else 0.0
    phone_id = "phone"
    for a in assignments:
        if a.get("device") == "phone" and a.get("device_id"):
            phone_id = a.get("device_id")
    out = []
    start = 0
    for device, device_id, compute, n in (
        ("laptop", "laptop", "gpu", gpu_layers),
        ("laptop", "laptop", "cpu", cpu_layers),
        ("phone", phone_id, "phone", phone_layers),
    ):
        if n <= 0:
            continue
        out.append({"device": device, "device_id": device_id,
                    "layer_start": start, "layer_end": start + n - 1,
                    "layer_count": n,
                    "est_ram_gb": round(n * per_layer, 3),
                    "compute": compute})
        start += n
    return out




def _healthy(port):
    try:
        with _urlopen_local("http://127.0.0.1:" + str(port) + "/health", timeout=3) as r:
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
        if adb.rpc_server_running(config):
            pass  # shell transport alive
        else:
            # Agent transport has no rpc-server process to pidof; its
            # status heartbeat is the liveness signal.
            status = adb.agent_status(config)
            if not (status and status.get("state") == "running"
                    and adb.agent_status_fresh(status)):
                return "phone RPC server died (shell and agent both down)"
        return "server is up but /health never said ok (still loading a big model?)"
    except TFError:
        return "could not probe the phone (unplugged?)"


def wait_health(port, timeout, config=None, rpc_port=None, llama_pid=None, abort_fn=None):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if abort_fn and abort_fn():
            return False
        # Crash during load must fail in seconds, not after the full
        # 60-125s timeout (audit2 C2).
        if llama_pid and not pm.pid_alive(llama_pid):
            raise TFError("TF-ORCH-006",
                          "llama-server exited during load (PID " + str(llama_pid) + " gone).",
                          "read the newest logs/*/llama-server.log tail, fix the cause, then up again.")
        try:
            with _urlopen_local("http://127.0.0.1:" + str(port) + "/health", timeout=3) as r:
                if r.status == 200:
                    body = json.loads(r.read().decode("utf-8"))
                    if body.get("status") == "ok":
                        return True
        except Exception:
            pass
        # P1-3: poll every 0.5s instead of 1s. The deadline is unchanged,
        # so this only notices a healthy server sooner (~0.5s per up).
        time.sleep(0.5)
    if abort_fn and abort_fn():
        return False
    stage = ""
    if config is not None and llama_pid is not None:
        stage = " Hung stage: " + _diagnose_unhealthy(config, port, rpc_port or config["ports"]["rpc_server"], llama_pid) + "."
    raise TFError("TF-ORCH-006", "llama-server did not answer /health within " + str(timeout) + "s." + stage,
                  "read the server log, then run: python tetherflow.py down, then up again.")


def first_token(port, prompt="The capital of France is"):
    url = "http://127.0.0.1:" + str(port) + "/completion"
    # Speed (2026-12-09): 2 tokens is enough to prove generation works.
    # 8 tokens wasted ~2s at pooled speed for no extra proof.
    payload = json.dumps({"prompt": prompt, "n_predict": 2, "temperature": 0}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with _urlopen_local(req, timeout=60) as r:
            body = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise TFError("TF-ORCH-009", "first-token probe got HTTP " + str(e.code) + " from the server.",
                      "read the server log, then run: python tetherflow.py down, then up again.")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TFError("TF-ORCH-009", "first-token probe could not reach the server: " + str(getattr(e, "reason", e)) + ".",
                      "read the server log, then run: python tetherflow.py down, then up again.")
    except (json.JSONDecodeError, ValueError):
        raise TFError("TF-ORCH-009", "first-token probe got a bad reply from the server.",
                      "read the server log, then run: python tetherflow.py down, then up again.")
    return body.get("content", "").strip()


def _rpc_port_answers(port):
    return pm.port_in_use(port, timeout=2)


def _save_run_json(run_dir, record):
    (run_dir / "run.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


def verify_phone_proof(config, phone_transport, phone_layers, expected_kb,
                       abort_fn=None, elapsed_fn=None):
    """Verify the phone process holds >=50% of expected model weight RSS.
    Returns proof_kb (or None when aborted via abort_fn); raises TF-ORCH-016 on failure."""
    if abort_fn and abort_fn():
        return None
    proof_kb = adb.phone_proof_rss_kb(config, phone_transport)
    if phone_transport == "agent":
        deadline = time.time() + 6
        while proof_kb < expected_kb * 0.5 and time.time() < deadline:
            if abort_fn and abort_fn():
                return None
            time.sleep(0.5)
            if abort_fn and abort_fn():
                return None
            proof_kb = max(proof_kb,
                           adb.phone_proof_rss_kb(config, phone_transport))
    if abort_fn and abort_fn():
        return None
    if proof_kb > 0:
        suffix = " [" + elapsed_fn() + "]" if elapsed_fn else ""
        print("proof: phone holds " + str(round(proof_kb / 1024, 1)) +
              " MB of model weights (" + str(phone_transport) + ")." + suffix)
    if phone_layers > 0 and proof_kb < expected_kb * 0.5:
        # READY with no phone proof = the demo claim unverified
        # (audit2 H7). Fail loud, with the numbers.
        fix = ("check the TetherFlow Agent app still says running, then down + up."
               if phone_transport == "agent" else
               "check /data/local/tmp/rpc-server.log on the phone, then down + up.")
        raise TFError("TF-ORCH-016",
                      "phone proof too small (" + str(phone_transport) + "): holds " +
                      str(round(proof_kb / 1024, 1)) +
                      " MB, expected ~" + str(round(expected_kb / 1024, 1)) +
                      " MB for " + str(phone_layers) + " layers.",
                      fix)
    return proof_kb


def _calibration_report(model_name=None, transport=None):
    """Collect and print calibration state for status/doctor (never fails caller)."""
    try:
        if model_name and transport in cal.TRANSPORTS:
            by_t = cal.summarize_model(model_name)
            active = by_t[transport]
            mode = "active" if active["applied"] else active["mode"]
            print("calibration: " + model_name + " " + cal.format_entry_brief(active))
            other = "agent" if transport == "shell" else "shell"
            if by_t[other]["samples"] > 0:
                print("calibration (other transport): " + model_name + " " + cal.format_entry_brief(by_t[other]))
            return {"mode": mode, "model": model_name, "active_transport": transport,
                    "active": active, "by_transport": by_t}
        if model_name:
            by_t = cal.summarize_model(model_name)
            parts = [cal.format_entry_brief(by_t[t]) for t in cal.TRANSPORTS]
            any_applied = any(by_t[t]["applied"] for t in cal.TRANSPORTS)
            print("calibration: " + model_name + " " + "; ".join(parts))
            return {"mode": "active" if any_applied else "inactive",
                    "model": model_name, "by_transport": by_t}
        entries = cal.summarize_all()
        if not entries:
            print("calibration: none recorded yet (factor 1.0x).")
            return {"mode": "no_data", "entries": []}
        any_applied = any(e["applied"] for e in entries)
        parts = [e["model"] + " " + cal.format_entry_brief(e) for e in entries]
        print("calibration: " + "; ".join(parts))
        return {"mode": "active" if any_applied else "inactive", "entries": entries}
    except Exception:
        return {"mode": "inactive", "entries": []}


def _dry_run_calibration(config, args, model_name, model, plan, cpu_only, phone_layers, total_layers):
    """Print calibration status and applied/candidate factor for --dry-run."""
    transport_pref = (getattr(args, "phone_transport", None)
                      or config.get("phone", {}).get("transport", "auto")
                      or "auto").lower()
    fallback_bytes = model.stat().st_size if (model and Path(model).exists()) else None
    pred_mb = cal.predict_phone_mb(
        model, phone_layers, total_layers=total_layers, fallback_bytes=fallback_bytes
    ) if (not cpu_only and phone_layers > 0) else 0.0
    transports = [transport_pref] if transport_pref in cal.TRANSPORTS else list(cal.TRANSPORTS)
    summary = {}
    for t in transports:
        st = cal.calibration_status(model_name, t)
        summary[t] = st
        est_txt = ""
        if not cpu_only and phone_layers > 0 and pred_mb > 0:
            scaled_mb = round(pred_mb * st["factor"], 1)
            est_txt = ("; " + str(phone_layers) + " phone layers: "
                       + str(pred_mb) + " MB -> " + str(scaled_mb) + " MB")
        print("dry-run: calibration " + cal.format_entry_brief(st) + est_txt + ".")
    if cpu_only or phone_layers == 0:
        plan_cal = plan.get("calibration") if isinstance(plan, dict) else None
        note = ("applied " + str(plan_cal["factor"]) + "x in fit"
                if (isinstance(plan_cal, dict) and plan_cal.get("applied")) else "factor 1.0x")
        print("dry-run: calibration phone layers=0 (" + note + ").")
    return summary, pred_mb


def _spawn_watchdog(config, run_dir, old_pid=None):
    # Audit C3: the caller captures the old watchdog PID before any state
    # save; reading it here used to find nothing (save_state had just
    # wiped it), so watchdogs multiplied every run.
    if old_pid:
        py_names = sorted({"python.exe", "pythonw.exe", Path(sys.executable).name})
        pm.stop_named_process(old_pid, py_names)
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


# ------------------------------------------------------- phone transport
# Two ways the phone can serve ggml RPC on the config port:
#   shell — rpc-server binary pushed to /data/local/tmp, run via adb
#           shell. No install; proven on Samsung/Vivo/iQOO.
#   agent — companion app (agent/TetherFlowAgent.apk) running the same
#           server in-process. Needed where the OS blocks shell bind
#           (OnePlus/OxygenOS, Motorola A17 — proven blocked).
# "auto" reuses a running agent, else tries shell, and falls back to
# the agent only when the shell log proves bind is blocked. The proof
# gate (TF-ORCH-016) is identical either way; only the RSS source and
# the honest label change.

PHONE_CACHE_PATH = REPO_ROOT / ".tetherflow-phone-cache.json"
AGENT_APK_PATH = REPO_ROOT / "agent" / "TetherFlowAgent.apk"
AGENT_VERSION_PATH = REPO_ROOT / "agent" / "VERSION"
_BIND_BLOCKED_LINE = "Failed to create server socket"


def _phone_cache_load(path=None):
    """Capability cache {serial: {shell_bind, agent_version, last_seen}}.
    A hint only — a corrupt/missing cache just means "probe again"."""
    try:
        data = json.loads((path or PHONE_CACHE_PATH).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _phone_cache_update(serial, path=None, **fields):
    """Merge fields into one phone's cache entry. Never raises: losing
    the hint costs one re-probe, failing `up` over it would be worse."""
    if not serial:
        return
    try:
        cache = _phone_cache_load(path)
        entry = cache.get(serial) if isinstance(cache.get(serial), dict) else {}
        entry.update(fields)
        entry["last_seen"] = time.strftime("%Y-%m-%d %H:%M:%S")
        cache[serial] = entry
        (path or PHONE_CACHE_PATH).write_text(json.dumps(cache, indent=2),
                                              encoding="utf-8")
    except Exception:
        pass


def _agent_required_version_code(path=None):
    """required_version_code from agent/VERSION, or None if unreadable.
    The versionCode encodes the llama.cpp build (b12887), so an older
    agent on the phone must upgrade before START, not mismatch later."""
    try:
        for line in (path or AGENT_VERSION_PATH).read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "required_version_code" and value.strip().isdigit():
                return int(value.strip())
    except Exception:
        pass
    return None


def _agent_alive(status, first_seq):
    """Proof the agent process is alive right now: heartbeat timestamp
    fresh, OR heartbeat_seq advanced since we first saw it running.
    The seq check covers phone/laptop clock skew, which a timestamp
    comparison alone cannot."""
    if not status or status.get("state") != "running":
        return False
    if adb.agent_status_fresh(status):
        return True
    seq = status.get("heartbeat_seq")
    return isinstance(seq, int) and isinstance(first_seq, int) and seq > first_seq


def _wait_agent_running(config, timeout_s):
    """Poll agent status every 0.5s until state=running on the expected port
    AND alive (see _agent_alive). Returns the status dict, or None on timeout.
    The last status seen is stashed on the function for error messages."""
    deadline = time.time() + timeout_s
    expected_port = (config.get("ports") or {}).get("rpc_server")
    first_seq = None
    last = None
    while True:
        last = adb.agent_status(config)
        port_ok = not expected_port or (last and last.get("port") in (None, expected_port))
        if last and last.get("state") == "running" and port_ok:
            if first_seq is None and isinstance(last.get("heartbeat_seq"), int):
                first_seq = last["heartbeat_seq"]
            if _agent_alive(last, first_seq):
                _wait_agent_running.last_status = last
                return last
        if time.time() >= deadline:
            _wait_agent_running.last_status = last
            return None
        time.sleep(0.5)


def _reusable_agent(config, status=None):
    """Status dict when an agent is already running (started manually or
    left by a previous run), else None. Accepts pre-fetched status so
    auto-mode avoids reading agent-status.txt twice."""
    if status is None:
        status = adb.agent_status(config)
    if not status or status.get("state") != "running":
        return None
    _expected_port = (config.get("ports") or {}).get("rpc_server")
    if _expected_port and status.get("port") not in (None, _expected_port):
        # running agent is on the wrong port (pre-18080 leftover):
        # do not reuse it; shell/agent paths relaunch correctly.
        return None
    if status.get("ggml_build") and "b12887" not in str(status.get("ggml_build")):
        return None
    if adb.agent_status_fresh(status):
        return status
    return _wait_agent_running(config, 3)


def _agent_result(status, reused=False):
    pid = status.get("pid")
    return {"rpc_pid": pid, "phone_transport": "agent",
            "agent_host": status.get("host"), "agent_pid": pid,
            "reused": reused}


def _shell_result(pid, reused=False):
    return {"rpc_pid": pid, "phone_transport": "shell",
            "agent_host": None, "agent_pid": None,
            "reused": reused}


def _try_shell(config, serial):
    """Shell transport attempt. Returns (result, bind_blocked, error):
    exactly one of result/error is set. bind_blocked is True only when
    the rpc-server log proves the OS refused the bind — that, and only
    that, justifies falling back to installing an app on the phone."""
    try:
        _push_phone_binaries(config)
        rpc_pid = adb.rpc_server_running(config)
        if rpc_pid:
            print("rpc-server already on the phone.")
            _phone_cache_update(serial, shell_bind="ok")
            return _shell_result(rpc_pid, reused=True), False, None
        print("starting rpc-server on the phone...")
        rpc_pid = adb.start_rpc_server(config)
    except TFError as e:
        # Did it die because bind is blocked, or for some other reason
        # (missing lib, bad binary)? Only a start failure (TF-ORCH-008)
        # gets the log check — a push failure must not be reclassified
        # by a stale bind line from an earlier run.
        log = ""
        if e.code == "TF-ORCH-008":
            try:
                log = adb.rpc_server_log(config)
            except TFError:
                log = ""
        if _BIND_BLOCKED_LINE in log:
            _phone_cache_update(serial, shell_bind="blocked")
            return None, True, e
        return None, False, e
    _phone_cache_update(serial, shell_bind="ok")
    return _shell_result(rpc_pid), False, None


def _start_agent(config, serial):
    """Agent transport: install/upgrade if needed, START, wait for a
    live running status. Raises TF-ORCH-018 (install) / TF-ORCH-019
    (start) with plain-English fixes."""
    required = _agent_required_version_code()
    installed = adb.agent_version_code(config)
    if installed is None or (required is not None and installed < required):
        if not AGENT_APK_PATH.exists():
            raise TFError("TF-ORCH-018",
                          "this phone needs the TetherFlow Agent app, but "
                          "agent/TetherFlowAgent.apk is missing from the repo.",
                          "restore agent/TetherFlowAgent.apk (see agent/README.md), then retry.")
        if installed is not None:
            print("agent app on the phone is versionCode " + str(installed) +
                  ", this build needs " + str(required) + " - upgrading...")
        adb.agent_install(config, AGENT_APK_PATH)
        installed = adb.agent_version_code(config)
        if installed is None or (required is not None and installed < required):
            raise TFError("TF-ORCH-018",
                          "agent app still not at the needed version after install.",
                          "open the TetherFlow Agent app once, then retry. "
                          "If it keeps failing, uninstall it and retry.")
    # A shell rpc-server holding the RPC port would make the agent's bind fail.
    shell_pid = adb.rpc_server_running(config)
    if shell_pid:
        print("stopping shell rpc-server (PID " + str(shell_pid) +
              ") so the agent can take the port...")
        adb.shell(config, "kill " + str(shell_pid))
    print("starting TetherFlow Agent on the phone...")
    try:
        adb.agent_start(config)
    except TFError as e:
        raise TFError("TF-ORCH-019",
                      "could not send START to the agent app (" + e.message + ").",
                      "open the TetherFlow Agent app on the phone, tap Start, then retry.")
    status = _wait_agent_running(config, 10)
    if status is None:
        last = getattr(_wait_agent_running, "last_status", None) or {}
        detail = ("state=" + str(last.get("state")) +
                  (", error=" + str(last.get("error")) if last.get("error") else "")
                  ) if last else "no status file appeared"
        raise TFError("TF-ORCH-019",
                      "agent app did not reach running within 10s (" + detail + ").",
                      "open the TetherFlow Agent app on the phone, tap Start, "
                      "allow notifications/battery if asked, then retry.")
    if status.get("host_fallback") == 1 or status.get("wifi_warning") == 1:
        print("warn: agent could not bind loopback and is on " +
              str(status.get("host")) + " (accept-filtered to loopback "
              "peers, auto-stops on its TTL). Prefer Wi-Fi off + USB.")
    print("agent running on the phone (PID " + str(status.get("pid")) +
          ", host " + str(status.get("host")) + ").")
    _phone_cache_update(serial, agent_version=installed)
    return _agent_result(status)


def _phone_setup(config, transport_pref="auto"):
    """Pick a transport and get the phone serving RPC. Returns the
    result dict recorded in state/run.json. See the transport notes at
    the top of this section for the auto order."""
    pref = transport_pref if transport_pref in ("auto", "shell", "agent") else "auto"
    try:
        serial = adb.phone_serial(config)
    except TFError:
        serial = ""
    cache_entry = _phone_cache_load().get(serial) or {}

    # Reuse a running agent first (auto/agent): read status once so non-matching
    # leftover agents are stopped without repeating the ADB shell read.
    if pref in ("auto", "agent"):
        agent_st = adb.agent_status(config)
        status = _reusable_agent(config, status=agent_st)
        if status is not None:
            print("agent already running on the phone (PID " +
                  str(status.get("pid")) + ", host " + str(status.get("host")) + ").")
            return _agent_result(status, reused=True)
        # If an incompatible/stale-build agent still holds our RPC port, stop it
        # before shell tries to bind (otherwise EADDRINUSE poisons shell_bind).
        exp_port = (config.get("ports") or {}).get("rpc_server")
        if (agent_st and agent_st.get("state") == "running"
                and agent_st.get("port") in (None, exp_port)):
            try:
                adb.agent_stop(config)
                time.sleep(0.5)
            except TFError:
                pass
    if pref == "agent":
        return _start_agent(config, serial)
    if pref == "shell":
        # Explicit shell: stop a running agent so it frees the port.
        status = adb.agent_status(config)
        if status and status.get("state") == "running":
            print("stopping the agent app (--phone-transport shell)...")
            try:
                adb.agent_stop(config)
                time.sleep(0.5)
            except TFError:
                pass
        result, blocked, error = _try_shell(config, serial)
        if result is not None:
            return result
        if blocked:
            raise TFError("TF-ORCH-008",
                          "this phone blocks shell bind (rpc-server log: " +
                          _BIND_BLOCKED_LINE + "), and --phone-transport shell "
                          "forbids the agent fallback.",
                          "rerun without --phone-transport shell (auto installs "
                          "the agent app), or use --phone-transport agent.")
        raise error

    # auto: skip the doomed shell attempt on a known-blocked phone, but
    # the cache is a hint — if the agent path fails, retry shell once
    # before erroring (an OS update may have unblocked bind).
    if cache_entry.get("shell_bind") == "blocked":
        print("this phone is known to block shell bind; using the agent app.")
        try:
            return _start_agent(config, serial)
        except TFError as agent_error:
            print("warn: agent path failed (" + agent_error.message +
                  "); retrying shell once in case bind works now.")
            result, _blocked, _error = _try_shell(config, serial)
            if result is not None:
                return result
            raise agent_error
    result, blocked, error = _try_shell(config, serial)
    if result is not None:
        return result
    if not blocked:
        raise error
    print("this phone blocks shell bind; falling back to the agent app.")
    return _start_agent(config, serial)


def _phone_setup_worker(config, out, transport_pref="auto"):
    """P2-2: phone setup for the background thread. Runs Steps 5-6 so
    their ~6s overlaps the fit-params/temp/ports steps on the main
    thread. Records the transport result in `out` on success or
    out["error"] on failure. Prints progress lines as it goes (they
    interleave with the main thread's, which is fine); the final
    "phone serving RPC" line is printed by the main thread after the
    join, with timing."""
    try:
        out.update(_phone_setup(config, transport_pref))
    except Exception as e:
        out["error"] = e


KNOWN_MODEL_SIZES = {
    "Qwen2.5-3B-Instruct-Q4_K_M.gguf": 1929903264,
    "Qwen2.5-14B-Instruct-Q4_K_M.gguf": 8988110976,
}


def model_integrity(model_path):
    """(ok, detail): exact-size check for known models + GGUF magic.
    A partial download used to fail late, inside llama-server load,
    with a cryptic error. Now it fails at the fit gate, by name (F)."""
    try:
        size = model_path.stat().st_size
    except OSError as e:
        return False, "cannot stat model: " + str(e)
    expected = KNOWN_MODEL_SIZES.get(model_path.name)
    if expected is not None and size != expected:
        return False, (model_path.name + " is " + str(size) + " bytes, expected " +
                       str(expected) + " - partial or wrong download.")
    try:
        with open(model_path, "rb") as f:
            magic = f.read(4)
        if magic != b"GGUF":
            return False, model_path.name + " is not a GGUF file (bad magic)."
    except OSError as e:
        return False, "cannot read model: " + str(e)
    return True, "size + GGUF magic OK (" + str(size) + " bytes)"


def _wake_lock_on(config):
    """Keep the phone awake while plugged in during the run; returns the
    prior setting for restore, or None. Best-effort: never blocks up."""
    if not config.get("phone", {}).get("wake_lock", True):
        return None
    try:
        prior = adb.shell(
            config,
            "p=$(settings get global stay_on_while_plugged_in); "
            "settings put global stay_on_while_plugged_in 7; echo $p"
        ).strip()
        return prior if prior and prior != "null" else "0"
    except TFError:
        return None


def _wake_lock_restore(config, prior):
    if prior is None:
        return
    # prior came from the phone/state file: whitelist, never interpolate
    # raw into Android shell (audit2 H3).
    if str(prior) not in ("0", "1", "2", "3", "7"):
        prior = "0"
    try:
        adb.shell(config, "settings put global stay_on_while_plugged_in " + str(prior))
    except TFError:
        pass


def _read_lock_owner(lock_path, wait_fresh=False):
    """Return integer owner PID from a lock file, waiting briefly if just created."""
    attempts = 4 if wait_fresh else 1
    for i in range(attempts):
        try:
            raw = lock_path.read_text(encoding="utf-8").strip()
            if raw:
                return int(raw)
            if not wait_fresh or i + 1 >= attempts:
                return None
            if (time.time() - lock_path.stat().st_mtime) >= 1.0:
                return None
        except OSError:
            return None
        except ValueError:
            return None
        time.sleep(0.05)
    return None


class _StackLock:
    """Inter-process lock across do_up/do_down (audit2 C1): two ups
    (CLI + dashboard) used to orphan servers and fake READY off the
    winner's health check. O_EXCL pidfile; stale if owner pid dead."""
    def __init__(self):
        self.path = REPO_ROOT / ".tetherflow-stack.lock"
        self.acquired = False

    def __enter__(self):
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, str(os.getpid()).encode())
                finally:
                    os.close(fd)
                self.acquired = True
                return self
            except FileExistsError:
                owner = _read_lock_owner(self.path, wait_fresh=True)
                if owner is None and self.path.exists():
                    try:
                        if (time.time() - self.path.stat().st_mtime) < 1.0:
                            raise TFError("TF-ORCH-015",
                                          "another up/down is starting right now.",
                                          "wait a moment, then check: python tetherflow.py status")
                    except OSError:
                        pass
                if owner and pm.pid_alive(owner):
                    raise TFError("TF-ORCH-015",
                                  "another up/down is already running (PID " + str(owner) + ").",
                                  "wait for it to finish, then check: python tetherflow.py status")
                try:
                    self.path.unlink()
                except OSError:
                    pass
        raise TFError("TF-ORCH-015", "could not take the stack lock.",
                      "delete .tetherflow-stack.lock if no up/down is running.")

    def __exit__(self, *exc):
        if self.acquired:
            try:
                owner = _read_lock_owner(self.path)
                if owner is None or owner == os.getpid():
                    self.path.unlink()
            except OSError:
                pass
        return False


def _stack_is_live(state, config):
    """True only when a recorded 'up' state actually has a live server."""
    if not state or state.get("status") != "up":
        return False
    server_port = state.get("server_port", config["ports"]["llama_server"])
    llama_pid = state.get("llama_pid")
    return bool((llama_pid and pm.is_llama_pid(llama_pid)) or _healthy(server_port))


def _do_up(args):
    """Start the stack and prove the first token. Returns a dict for the
    backend / API (the CLI wrapper cmd_up prints the same lines and
    returns the exit code). Raises TFError on failure.

    Audit C2 (2026-12-14): everything after the phone thread starts is
    wrapped so ANY failure joins the thread, kills a spawned
    llama-server, and clears the starting-state — a failed start can
    no longer wedge the next one.
    """
    config = _config()
    spec_on = spec_enabled(config, args)
    if spec_on and bool(getattr(args, "cpu_only", False)):
        raise TFError("TF-SPEC-002",
                      "--spec pins the draft model to the laptop GPU, so it cannot combine with --cpu-only.",
                      "drop --cpu-only, or run without --spec.")
    draft_path = resolve_draft_model(config) if spec_on else None
    override = _validate_tensor_split(getattr(args, "tensor_split", None))
    model = resolve_model(args.model)
    model_name = model.name
    mock = adb.MOCK
    cpu_only = bool(getattr(args, "cpu_only", False))
    force_split = bool(getattr(args, "force_split", False))
    no_phone = bool(getattr(args, "no_phone", False))
    if no_phone and (force_split or override is not None):
        raise TFError("TF-ORCH-017",
                      "--no-phone cannot combine with --force-split or --tensor-split.",
                      "drop --no-phone to split across the phone, or remove --force-split/--tensor-split.")
    if cpu_only and (force_split or override is not None):
        raise TFError("TF-ORCH-017",
                      "--cpu-only runs on laptop CPU only, so it cannot combine with --force-split or --tensor-split.",
                      "drop --cpu-only to use GPU/phone, or remove --force-split/--tensor-split.")
    # Idempotent fast path: a healthy stack for the same model is already up.
    # Ignore stale "up" state if llama-server died so recovery works cleanly.
    state = pm.load_state()
    if not getattr(args, "dry_run", False) and _stack_is_live(state, config):
        if state.get("model") != model_name:
            raise TFError("TF-ORCH-017",
                          "already up with " + str(state.get("model")) + "; you asked for " + model_name + ".",
                          "run: python tetherflow.py down, then up with the new model.")
        if bool(state.get("spec")) != spec_on:
            raise TFError("TF-ORCH-017",
                          "already up with spec " + ("on" if state.get("spec") else "off")
                          + "; you asked for spec " + ("on" if spec_on else "off") + ".",
                          "run: python tetherflow.py down, then up again.")
        if bool(state.get("mode") == "cpu_only") != cpu_only:
            raise TFError("TF-ORCH-017",
                          "already up in mode " + str(state.get("mode")) + ".",
                          "run: python tetherflow.py down, then up with the new mode.")
        if no_phone and state.get("mode") == "split":
            raise TFError("TF-ORCH-017",
                          "already up in split mode (using the phone); you asked for --no-phone.",
                          "run: python tetherflow.py down, then up with --no-phone.")
        if force_split and state.get("mode") == "laptop_only":
            raise TFError("TF-ORCH-017",
                          "already up in laptop_only mode; you asked for --force-split.",
                          "run: python tetherflow.py down, then up with --force-split.")
        server_port = state.get("server_port", config["ports"]["llama_server"])
        if pm.port_in_use(server_port) and _healthy(server_port):
            print("already up: http://127.0.0.1:" + str(server_port) + " (" + model_name + ", since " + str(state.get("started", "?")) + ")")
            return {"status": "already_up", "model": model_name, "server_port": server_port,
                    "started": state.get("started"), "url": "http://127.0.0.1:" + str(server_port)}
    old_watchdog_pid = (state or {}).get("watchdog_pid")
    # Step 1: fit gate (cpu_only & no_phone reach the planner).
    run_dir = pm.new_run_dir()
    print("run log: " + str(run_dir))
    t0 = time.time()
    def _t():
        return str(round(time.time() - t0, 1)) + "s"
    transport_pref = (getattr(args, "phone_transport", None)
                      or config.get("phone", {}).get("transport", "auto"))
    try:
        reserve = float(config.get("spec", {}).get("reserve_vram_gb", 0.0)) if spec_on else 0.0
        fit_kwargs = {"ctx": config["planner"]["context_length"],
                      "cpu_only": cpu_only, "reserve_vram_gb": reserve,
                      "transport": transport_pref}
        if no_phone:
            fit_kwargs["no_phone"] = True
        plan = _plan_dict(fit_model(str(model), **fit_kwargs))
    except TFError:
        raise
    except (ValueError, FileNotFoundError) as e:
        # Audit I8: same conversion do_fit already had (P0-6) — corrupt
        # GGUF / bad config must be a clean TFError, not a traceback/500.
        m = re.search(r"TF-[A-Z]+-\d+", str(e))
        code = m.group(0) if m else "TF-API-000"
        raise TFError(code, str(e), "Check the model file and context, then retry.")
    print("fit: " + plan["fit"] + " - " + plan["reason"] + " [" + _t() + "]")
    _any_mock = mock or os.environ.get("TETHERFLOW_MOCK") == "2"
    if spec_on and not _any_mock and not any(a.get("compute") == "gpu" for a in plan.get("assignments", [])):
        from planner.gpu_detect import detect_gpu
        gpu_info = detect_gpu()
        if not gpu_info.get("gpu_available"):
            raise TFError("TF-SPEC-002",
                          "--spec pins the draft model to an NVIDIA GPU (" +
                          str(config.get("spec", {}).get("device", "CUDA0")) +
                          "), which was not detected on this laptop.",
                          "run without --spec (turn off Guess model).")
        raise TFError("TF-SPEC-002",
                      "--spec pins the draft model to the laptop GPU, which has too little free VRAM for GPU layers.",
                      "close GPU apps or run without --spec.")
    ok, detail = (True, "mock") if _any_mock else model_integrity(model)
    if not ok:
        raise TFError("TF-PLAN-004", "Model file problem: " + detail,
                      "Re-download the exact file; do not rename a partial download.")
    if spec_on and draft_path and not _any_mock:
        d_ok, d_detail = model_integrity(draft_path)
        if not d_ok:
            raise TFError("TF-SPEC-001", "Draft model file problem: " + d_detail,
                          "Re-download the draft .gguf; do not rename a partial download.")
    if getattr(args, "dry_run", False):
        if cpu_only:
            ph = 0
            print("dry-run: cpu-only, -ngl 0, all " + str(plan["total_layers"]) + " layers on laptop CPU.")
        elif no_phone or (plan["fit"] == "fits_laptop" and not force_split):
            ph, gp, cp, ng, sp = execution_split(
                plan, plan["total_layers"], model, config, force_split=False)
            print("dry-run: laptop-only (fits laptop) GPU " + str(gp) + " + CPU " + str(cp) +
                  " layers; -ngl " + str(ng) + "; phone idle.")
        else:
            ph, gp, cp, ng, sp = execution_split(plan, plan["total_layers"], model, config)
            print("dry-run: phone " + str(ph) + " + GPU " + str(gp) + " + CPU " + str(cp) +
                  " layers; -ngl " + str(ng) + "; split " + str(sp))
        if spec_on:
            print("dry-run: spec on, draft " + draft_path.name +
                  " pinned to " + str(config.get("spec", {}).get("device", "CUDA0")) +
                  ", n-max " + str(config.get("spec", {}).get("n_max", 2)) + ".")
        cal_summary, pred_mb = _dry_run_calibration(
            config, args, model_name, model, plan, cpu_only, ph, plan["total_layers"])
        print("dry-run: nothing started, phone untouched.")
        return {"status": "dry_run", "model": model_name, "fit": plan["fit"],
                "total_layers": plan["total_layers"], "assignments": plan.get("assignments", []),
                "predicted_phone_mb": pred_mb, "calibration": cal_summary,
                "plan_calibration": plan.get("calibration")}
    if plan["fit"] == "does_not_fit":
        raise TFError("TF-PLAN-003", "Model does not fit: " + plan["reason"],
                      "close apps to free RAM, or use a smaller model.")

    # P1-7: fast mock (TETHERFLOW_MOCK=2). Canned ready dict after the
    # fit gate; test-only, never a real demo.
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

    # Auto laptop-only (2026-12-15): a model that honestly fits the
    # laptop runs laptop-only through the TetherFlow interface at
    # native speed; the phone joins only when its RAM is needed.
    # --force-split overrides (demo proof), --no-phone forbids phone.
    if cpu_only:
        mode = "cpu_only"
    elif no_phone or (plan["fit"] == "fits_laptop" and not force_split and not override):
        mode = "laptop_only"
    else:
        mode = "split"
    if mode == "laptop_only":
        print("mode: laptop-only - model fits the laptop, phone idle. "
              "Native speed, TetherFlow interface. (--force-split to split anyway.)")
    else:
        print("mode: " + mode + (" (forced split for proof)" if force_split and plan["fit"] == "fits_laptop" else ""))
    if spec_on:
        print("spec: on - draft " + draft_path.name + " guesses on the laptop GPU, "
              "target verifies. Phone proof must stay unchanged.")
    use_phone = not mock and mode == "split"
    if use_phone:
        issue = adb.device_issue(config)
        if issue is not None:
            raise issue
    _phone_out = {}
    _phone_thread = None
    if use_phone:
        _phone_thread = threading.Thread(target=_phone_setup_worker,
                                         args=(config, _phone_out, transport_pref),
                                         daemon=True)
        _phone_thread.start()

    llama_pid = None
    wake_prior = None
    joined = False
    saved_starting = False
    fwd_created = None
    try:
        # Step 2: phone temp guard.
        temp = None
        if use_phone:
            temp = adb.phone_temp_c(config)
            print("phone temp: " + str(temp) + "C [" + _t() + "]")
            if temp > config["phone"]["temp_max_c"]:
                raise TFError("TF-ORCH-004", "Phone too hot: " + str(temp) + "C (max " + str(config["phone"]["temp_max_c"]) + "C).",
                              "let the phone cool down, then retry.")
            if temp > config["phone"]["temp_warn_c"]:
                print("warn: phone is warm (" + str(temp) + "C), watch the temperature.")
            elif temp >= 35.0:
                print("note: phone is " + str(temp) + "C (thermal clock throttling likely; <33C is fastest).")
            wake_prior = _wake_lock_on(config)
        elif mock:
            print("mock mode: phone is fake, laptop-only run.")
        elif mode == "laptop_only":
            print("laptop-only: GPU+CPU on this machine, phone untouched.")
        else:
            print("cpu-only: no phone, no GPU. Laptop CPU only.")
        # Step 4: ports free. The RPC port may already be held by OUR adb
        # forward from a crashed stack; that is fine (step 7 reuses it).
        server_port = config["ports"]["llama_server"]
        rpc_port = config["ports"]["rpc_server"]
        rpc_forward_ours = use_phone and AdbForward(config, rpc_port).is_live()
        for port in (server_port, rpc_port):
            if port == rpc_port and (rpc_forward_ours or not use_phone):
                continue
            if pm.port_in_use(port):
                if state and state.get("status") == "up":
                    fix = "A stack may already be starting. Wait a few seconds and run: python tetherflow.py status. If it is stuck, run: python tetherflow.py down --force, then retry."
                else:
                    fix = "Run: python tetherflow.py down --force, then retry."
                raise TFError("TF-ORCH-005", "Port " + str(port) + " is already in use.", fix)
        # Steps 5-6 ran in the background thread. Join before the forward.
        rpc_pid = None
        phone_transport = None
        agent_host = None
        agent_pid = None
        if use_phone:
            _phone_thread.join()
            joined = True
            if "error" in _phone_out:
                raise _phone_out["error"]
            rpc_pid = _phone_out.get("rpc_pid")
            phone_transport = _phone_out.get("phone_transport")
            agent_host = _phone_out.get("agent_host")
            agent_pid = _phone_out.get("agent_pid")
            print("phone serving RPC via " + str(phone_transport) +
                  " (PID " + str(rpc_pid) + ") [" + _t() + "].")
            # Step 7: adb forward + liveness (a reused server must answer).
            fwd = AdbForward(config, rpc_port)
            fwd_state = fwd.ensure()
            if fwd_state == "created":
                fwd_created = fwd
            print("adb forward: " + fwd_state + " [" + _t() + "]")
            if not _rpc_port_answers(rpc_port):
                print("warn: phone server PID " + str(rpc_pid) + " does not answer on :" + str(rpc_port) + "; restarting it.")
                if phone_transport == "agent":
                    # STOP kills the agent process; START is a clean relaunch.
                    try:
                        adb.agent_stop(config)
                        time.sleep(0.5)
                    except TFError:
                        pass
                    try:
                        serial = adb.phone_serial(config)
                    except TFError:
                        serial = ""
                    _phone_out.update(_start_agent(config, serial))
                    rpc_pid = _phone_out.get("rpc_pid")
                    agent_host = _phone_out.get("agent_host")
                    agent_pid = _phone_out.get("agent_pid")
                    if not _rpc_port_answers(rpc_port):
                        raise TFError("TF-ORCH-019", "agent does not answer on :" + str(rpc_port) + " after a restart.",
                                      "open the TetherFlow Agent app, check it says running, then down + up.")
                else:
                    pids = " ".join(p for p in str(rpc_pid).split() if p.isdigit())
                    if pids:
                        adb.shell(config, "kill " + pids)
                    rpc_pid = adb.start_rpc_server(config)
                    print("rpc-server restarted on the phone (PID " + str(rpc_pid) + ").")
                    if not _rpc_port_answers(rpc_port):
                        raise TFError("TF-ORCH-008", "rpc-server does not answer on :" + str(rpc_port) + " after a restart.",
                                      "run .\\platform-tools\\adb.exe shell cat /data/local/tmp/rpc-server.log")
        # Step 8: llama-server with the executed split derived from the plan.
        total_layers = plan["total_layers"]
        phone_layers = gpu_layers = cpu_layers = 0
        if cpu_only:
            ngl = 0
            cpu_layers = total_layers
            split_arg = []
        elif mock:
            ngl = total_layers
            gpu_layers = total_layers
            split_arg = []
        else:
            phone_layers, gpu_layers, cpu_layers, ngl, split_arg = execution_split(
                plan, total_layers, model, config, force_split=(mode == "split"))
            if override:
                split_arg = ["--tensor-split", str(override[0]) + "," + str(override[1])]
                phone_layers = int(round(override[0] * ngl))
                gpu_layers = ngl - phone_layers
                if use_phone and phone_layers <= 0:
                    raise TFError("TF-ORCH-014", "--tensor-split gave 0 phone layers (-ngl " + str(ngl) + ").",
                                  "increase the first fraction or drop --tensor-split.")
                if use_phone and total_layers > 0:
                    try:
                        free_bytes = adb.phone_free_gb(config) * 1024 ** 3
                        bytes_per_layer = model.stat().st_size / total_layers
                        if bytes_per_layer * phone_layers > free_bytes * 0.8:
                            raise TFError("TF-ORCH-013", "--tensor-split asks the phone for " +
                                          str(phone_layers) + " layers, exceeding safe free RAM.",
                                          "lower the phone fraction or close phone apps.")
                    except TFError as e:
                        if e.code == "TF-ORCH-013":
                            raise
                print("note: using --tensor-split override " + split_arg[1])
        exe = REPO_ROOT / "llama.cpp" / pm.llama_server_exe()
        if not exe.exists():
            raise TFError("TF-ORCH-002", "llama-server not found: " + str(exe) + ".",
                          "check the llama.cpp build (Module 3) is in llama.cpp/.")
        server_args = ["--host", "127.0.0.1", "--port", str(server_port),
                       "-m", str(model), "-ngl", str(ngl),
                       "--cache-type-k", "q8_0", "--cache-type-v", "q8_0",
                       "-c", str(config["planner"]["context_length"]),
                       "--parallel", "1", "--metrics", "--fit", "off"]
        if use_phone:
            server_args += ["--rpc", "127.0.0.1:" + str(rpc_port)]
        server_args += split_arg
        if spec_on:
            server_args += spec_server_args(config, draft_path)
        if use_phone:
            print("starting llama-server: -ngl " + str(ngl) + " offloaded (GPU " + str(gpu_layers) +
                  " + phone " + str(phone_layers) + "), CPU " + str(cpu_layers) +
                  " layers. split " + str(split_arg) + " [" + _t() + "]")
        else:
            print("starting llama-server: -ngl " + str(ngl) + " (laptop only) [" + _t() + "].")
        size_gb = model.stat().st_size / 1024 ** 3
        expected_proof_kb = (int(model.stat().st_size / total_layers * phone_layers / 1024)
                             if (use_phone and total_layers) else 0)
        log_path = run_dir / "llama-server.log"
        llama_pid = pm.start_llama_server(exe, server_args, log_path)
        # Record the starting stack immediately: if anything below fails,
        # `down` can still find and kill this server (audit C2).
        pm.save_state({
            "status": "starting",
            "model": model_name,
            "run_dir": str(run_dir),
            "llama_pid": llama_pid,
            "rpc_pid": rpc_pid,
            "phone_transport": phone_transport,
            "agent_host": agent_host,
            "agent_pid": agent_pid,
            "spec": spec_on,
            "draft_model": draft_path.name if draft_path else None,
            "server_port": server_port,
            "server_args": server_args,
            "phone_layers": phone_layers,
            "expected_proof_kb": expected_proof_kb,
            "model_size_gb": round(size_gb, 3),
            "watchdog_pid": old_watchdog_pid,
            "wake_prior": wake_prior,
            "started": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        saved_starting = True
        timeout = max(60, int(size_gb * 15))
        wait_health(server_port, timeout, config=config, rpc_port=rpc_port, llama_pid=llama_pid)
        print("llama-server healthy on :" + str(server_port) + " [" + _t() + "]")
        tokens = first_token(server_port)
        print("first tokens: " + tokens + " [" + _t() + "]")
        # Self-proof: the phone holds model weights. Same gate both
        # transports; agent proof is proof_delta_kb from its status
        # file, which updates on a 2s heartbeat, so poll up to 6s for
        # the delta to land instead of reading once and failing a
        # healthy split.
        proof_kb = 0
        predicted_phone_mb = 0.0
        if use_phone:
            proof_kb = verify_phone_proof(
                config, phone_transport, phone_layers, expected_proof_kb, elapsed_fn=_t)
            if phone_layers > 0:
                predicted_phone_mb = cal.predict_phone_mb(
                    model, phone_layers, total_layers=total_layers,
                    fallback_bytes=model.stat().st_size)
                actual_phone_mb = round(proof_kb / 1024.0, 1) if proof_kb > 0 else 0.0
                if not _any_mock and proof_kb > 0:
                    if cal.record_run(model_name, phone_transport, phone_layers,
                                      predicted_phone_mb, actual_phone_mb):
                        cal_st = cal.calibration_status(model_name, phone_transport)
                        state_note = ("active " + str(cal_st["factor"]) + "x"
                                      if cal_st["applied"]
                                      else "needs >=" + str(cal_st["min_runs"]) + " to apply")
                        print("calibration [" + phone_transport + "]: recorded " +
                              str(predicted_phone_mb) + " MB predicted vs " +
                              str(actual_phone_mb) + " MB actual (" + str(phone_layers) +
                              " layers, " + str(cal_st["samples"]) + "/" +
                              str(cal_st["min_runs"]) + " runs, " + state_note + ").")
        assignments = _actual_assignments(plan, phone_layers, gpu_layers, cpu_layers, total_layers)
        _save_run_json(run_dir, {
            "model": model_name,
            "mode": mode,
            "fit": plan["fit"],
            "total_layers": total_layers,
            "assignments": assignments,
            "ngl": ngl,
            "tensor_split": split_arg,
            "server_args": server_args,
            "phone_layers": phone_layers,
            "expected_proof_kb": expected_proof_kb,
            "predicted_phone_mb": predicted_phone_mb,
            "model_size_gb": round(size_gb, 3),
            "first_tokens": tokens,
            "phone_vm_rss_kb": proof_kb,
            "phone_transport": phone_transport,
            "agent_host": agent_host,
            "agent_pid": agent_pid,
            "spec": spec_on,
            "draft_model": draft_path.name if draft_path else None,
            "phone_temp_c": temp,
            "server_port": server_port,
            "rpc_port": rpc_port,
            "rpc_pid": rpc_pid,
            "llama_pid": llama_pid,
            "run_dir": str(run_dir),
        })
        # Spawn the watchdog BEFORE the final state save and record its
        # PID in that save (audit C3: saving first wiped the old PID and
        # watchdogs multiplied every run).
        watchdog_pid = _spawn_watchdog(config, run_dir, old_watchdog_pid)
        pm.save_state({
            "status": "up",
            "mode": mode,
            "model": model_name,
            "run_dir": str(run_dir),
            "llama_pid": llama_pid,
            "rpc_pid": rpc_pid,
            "phone_transport": phone_transport,
            "agent_host": agent_host,
            "agent_pid": agent_pid,
            "spec": spec_on,
            "draft_model": draft_path.name if draft_path else None,
            "server_port": server_port,
            "server_args": server_args,
            "phone_layers": phone_layers,
            "expected_proof_kb": expected_proof_kb,
            "model_size_gb": round(size_gb, 3),
            "watchdog_pid": watchdog_pid,
            "wake_prior": wake_prior,
            "started": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        try:
            (REPO_ROOT / ".tetherflow-watchdog.json").unlink(missing_ok=True)
        except Exception:
            pass
        print("READY: http://127.0.0.1:" + str(server_port) + " - up log: " + str(run_dir) + " (total " + _t() + ")")
        return {"status": "ready", "model": model_name, "mode": mode, "fit": plan["fit"],
                "total_layers": total_layers,
                "assignments": assignments,
                "phone_layers": phone_layers, "gpu_layers": gpu_layers,
                "cpu_layers": cpu_layers,
                "ngl": ngl, "tensor_split": split_arg, "first_tokens": tokens,
                "phone_vm_rss_kb": proof_kb, "phone_transport": phone_transport,
                "spec": spec_on,
                "draft_model": draft_path.name if draft_path else None,
                "agent_host": agent_host, "agent_pid": agent_pid,
                "phone_temp_c": temp,
                "server_port": server_port, "rpc_port": rpc_port,
                "rpc_pid": rpc_pid, "llama_pid": llama_pid,
                "run_dir": str(run_dir), "url": "http://127.0.0.1:" + str(server_port)}
    except BaseException:
        # Failure-proofing (audit C2): never leave the phone thread
        # running, a spawned server orphaned, or a starting-state behind.
        if _phone_thread is not None and not joined:
            _phone_thread.join(timeout=30)
        if llama_pid:
            pm.stop_pid_tree(llama_pid)
        if use_phone and _phone_out.get("phone_transport") and not _phone_out.get("reused"):
            try:
                if _phone_out.get("phone_transport") == "agent":
                    adb.agent_stop(config)
                else:
                    pid = adb.pidof(config, "rpc-server")
                    if pid:
                        adb.shell(config, "kill " + pid)
            except TFError:
                pass
        if fwd_created is not None:
            try:
                fwd_created.remove()
            except TFError:
                pass
        if wake_prior is not None:
            _wake_lock_restore(config, wake_prior)
        if saved_starting:
            pm.clear_state()
        raise


def do_up(args):
    with _StackLock():
        return _do_up(args)


def do_down(args):
    with _StackLock():
        return _do_down(args)


def cmd_up(args):
    """CLI wrapper: run do_up, return the exit code (0 on success).
    TFError propagates to main(), which prints it and returns 1 — unchanged.
    """
    do_up(args)
    return 0


def _do_down(args):
    """Stop the stack. Returns a dict for the backend / API; the CLI
    wrapper cmd_down returns the exit code. Prints as before, raises
    TFError as before.

    Audit I6: an adb failure no longer strands cleanup, and the state
    file (with the PIDs a retry needs) is cleared only after the ports
    verify free.
    """
    config = _config()
    state = pm.load_state()
    server_port = config["ports"]["llama_server"]
    rpc_port = config["ports"]["rpc_server"]
    # Stop the watchdog before killing servers so it never races shutdown.
    if state and state.get("watchdog_pid"):
        pm.stop_named_process(state["watchdog_pid"], ["python.exe", "pythonw.exe"])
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
    wake_restored = False
    try:
        if adb.device_present(config):
            wake_prior = state.get("wake_prior") if state else None
            if wake_prior is not None and str(wake_prior) not in ("0", "1", "2", "3", "7"):
                wake_prior = "0"
            # One shell call for rpc-server pidof+kill (+ wake-lock restore when saved).
            cmd = 'p=$(pidof rpc-server 2>/dev/null); [ -n "$p" ] && kill $p 2>/dev/null; echo "killed:$p"'
            if wake_prior is not None:
                cmd += "; settings put global stay_on_while_plugged_in " + str(wake_prior)
            out = adb.shell(config, cmd)
            if wake_prior is not None:
                wake_restored = True
            killed_pids = ""
            for ln in out.splitlines():
                if ln.startswith("killed:"):
                    killed_pids = ln.split(":", 1)[1].strip()
            if not killed_pids and out.strip().isdigit():
                killed_pids = out.strip()
            if killed_pids:
                print("stopped rpc-server on the phone (PID " + killed_pids + ").")
            # Agent transport: STOP intent (the agent kills its own
            # process). Also on --force, where state may be missing but
            # an agent could still be holding the port. Warn-not-fail:
            # an unreachable phone must not strand laptop cleanup (I6).
            if (state or {}).get("phone_transport") == "agent" or args.force:
                status = adb.agent_status(config)
                if status and status.get("state") == "running":
                    adb.agent_stop(config)
                    print("stopped TetherFlow Agent on the phone (PID " +
                          str(status.get("pid")) + ").")
    except TFError as e:
        print("warn: could not reach the phone to stop its RPC server (" + e.message + "). Continuing cleanup.")
    try:
        fwd = AdbForward(config, rpc_port)
        print("adb forward: " + fwd.remove())
    except TFError as e:
        print("warn: could not remove adb forward (" + e.message + "). Continuing cleanup.")
    if state and state.get("wake_prior") is not None and not wake_restored:
        _wake_lock_restore(config, state["wake_prior"])
    # Windows WDDM CUDA teardown can take >5s after taskkill /F; wait up to 15s
    # (exits immediately as soon as both ports are free).
    for _ in range(60):
        if not pm.port_in_use(server_port) and not pm.port_in_use(rpc_port):
            break
        time.sleep(0.25)
    if pm.port_in_use(server_port):
        raise TFError("TF-ORCH-005", "Port " + str(server_port) + " still in use after down.",
                      "Run: python tetherflow.py down --force, then retry.")
    if pm.port_in_use(rpc_port):
        raise TFError("TF-ORCH-005", "Port " + str(rpc_port) + " still in use after down.",
                      "run .\\platform-tools\\adb.exe forward --remove-all, then retry.")
    pm.clear_state()
    try:
        (REPO_ROOT / ".tetherflow-watchdog.json").unlink(missing_ok=True)
    except Exception:
        pass
    print("down: clean. Ports " + str(rpc_port) + " + " + str(server_port) + " free.")
    return {"status": "down", "server_port": server_port, "rpc_port": rpc_port}


def cmd_down(args):
    """CLI wrapper: run do_down, return the exit code (0 on success)."""
    do_down(args)
    return 0


def _start_lock_alive():
    lock_path = REPO_ROOT / ".tetherflow-stack.lock"
    if not lock_path.exists():
        return False
    owner = _read_lock_owner(lock_path, wait_fresh=True)
    if owner is None:
        try:
            return (time.time() - lock_path.stat().st_mtime) < 1.0
        except OSError:
            return False
    return bool(pm.pid_alive(owner))


def do_status(args):
    """Show the stack state. Returns a dict for the backend / API; the CLI
    wrapper cmd_status returns the exit code. Prints as before."""
    config = _config()
    state = pm.load_state()
    if state and state.get("status") == "starting":
        # If neither the start lock nor llama-server is alive, the start crashed.
        llama_pid = state.get("llama_pid")
        if _start_lock_alive() or (llama_pid and pm.pid_alive(llama_pid)):
            # Distinct from down: reporting down invited a second Start (C1).
            print("status: starting (model " + str(state.get("model", "?")) + ").")
            cal_info = _calibration_report(state.get("model"), state.get("phone_transport"))
            return {"status": "starting", "model": state.get("model"),
                    "started": state.get("started"), "calibration": cal_info}
        print("status: failed (stale starting state) - model " + str(state.get("model", "?")) + " since " + str(state.get("started", "?")))
        cal_info = _calibration_report(state.get("model"), state.get("phone_transport"))
        return {"status": "failed", "reason": "stale starting state (start process died)",
                "model": state.get("model"), "started": state.get("started"),
                "server_port": state.get("server_port", config["ports"]["llama_server"]),
                "llama_pid": llama_pid, "llama_alive": False,
                "port_listening": False, "health_ok": False,
                "phone_rpc_pid": None, "phone_log_last_line": None,
                "calibration": cal_info}
    if not state or state.get("status") != "up":
        print("status: down (no state file).")
        cal_info = _calibration_report()
        return {"status": "down", "reason": "no state file", "calibration": cal_info}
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
        cal_info = _calibration_report(state.get("model"), state.get("phone_transport"))
        return {"status": "failed", "reason": "stale state: llama-server not running and health check failed",
                "model": state.get("model"), "started": state.get("started"),
                "server_port": server_port, "llama_pid": llama_pid, "llama_alive": alive,
                "port_listening": port_listening, "health_ok": health_ok,
                "phone_rpc_pid": None, "phone_log_last_line": None,
                "calibration": cal_info}
    print("status: up since " + str(state.get("started", "?")) + " - model " + str(state.get("model", "?")))
    print("llama-server PID " + str(llama_pid) + ": " + ("running" if alive else "NOT RUNNING (stale state)"))
    print("port :" + str(server_port) + ": " + ("listening" if port_listening else "free"))
    print("health: " + ("ok" if health_ok else "NOT OK"))
    watchdog_alert = None
    try:
        alert_file = REPO_ROOT / ".tetherflow-watchdog.json"
        if alert_file.exists():
            watchdog_alert = json.loads(alert_file.read_text(encoding="utf-8"))
            print("watchdog: " + str(watchdog_alert.get("message")) +
                  " (" + str(watchdog_alert.get("at")) + ")")
    except Exception:
        watchdog_alert = None
    rpc_pid = None
    phone_log_last = None
    phone_transport = state.get("phone_transport")
    agent_state = None
    agent_proof_mb = None
    try:
        if adb.device_present(config):
            if phone_transport == "agent":
                status = adb.agent_status(config)
                if status:
                    agent_state = status.get("state")
                    rpc_pid = status.get("pid")
                    delta = status.get("proof_delta_kb")
                    if isinstance(delta, int):
                        agent_proof_mb = round(delta / 1024, 1)
                    print("phone transport: agent (state " + str(agent_state) +
                          ", PID " + str(rpc_pid) + ", host " +
                          str(status.get("host")) +
                          (", holds " + str(agent_proof_mb) + " MB"
                           if agent_proof_mb is not None else "") + ")")
                else:
                    print("phone transport: agent (no status file - app not running?)")
            else:
                rpc_pid, phone_log_last = adb.rpc_status(config)
                rpc_pid = rpc_pid or None
                phone_log_last = phone_log_last or None
                if phone_transport:
                    print("phone transport: " + str(phone_transport))
                print("phone rpc-server: " + ("PID " + rpc_pid if rpc_pid else "not running"))
                if phone_log_last:
                    print("phone log (last line): " + phone_log_last)
    except TFError:
        pass
    cal_info = _calibration_report(state.get("model"), phone_transport)
    return {"status": "up", "mode": state.get("mode"), "model": state.get("model"), "started": state.get("started"),
            "server_port": server_port, "llama_pid": llama_pid, "llama_alive": alive,
            "port_listening": port_listening, "health_ok": health_ok,
            "phone_transport": phone_transport, "agent_state": agent_state,
            "agent_host": state.get("agent_host"), "agent_pid": state.get("agent_pid"),
            "agent_proof_mb": agent_proof_mb,
            "phone_rpc_pid": rpc_pid, "phone_log_last_line": phone_log_last,
            "watchdog_alert": watchdog_alert,
            "calibration": cal_info,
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


def _llama_version(exe):
    """llama-server --version text, cached by exe mtime+size (the CUDA
    init behind --version cost 1-3s of every doctor run)."""
    cache_file = REPO_ROOT / ".tetherflow-versioncache.json"
    try:
        st = exe.stat()
        key = {"exe": str(exe), "mtime": st.st_mtime, "size": st.st_size}
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        if all(cached.get(k) == v for k, v in key.items()):
            return cached.get("text", "")
    except Exception:
        key = None
    out = subprocess.run([str(exe), "--version"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=15)
    text = (out.stdout + out.stderr).strip()
    if key:
        try:
            cache_file.write_text(json.dumps({**key, "text": text}), encoding="utf-8")
        except Exception:
            pass
    return text


def _fit_params_check(config, model_path, plan):
    """The planner cross-check that used to block `up` (warn-only, up to
    5-15s on cache miss). Doctor is its home now: same cache file, same
    comparison, WARN on disagreement, planner still wins."""
    ctx = config["planner"]["context_length"]
    ngl = sum(int(a.get("layer_count", 0)) for a in plan.get("assignments", [])
              if a.get("compute") == "gpu")
    cache_file = REPO_ROOT / ".tetherflow-fitcache.json"
    st = model_path.stat() if model_path.exists() else None
    cache_key = f"{model_path}|{st.st_size}|{st.st_mtime}|{ctx}|{ngl}" if st is not None else ""
    cache_data = {}
    try:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            entries = raw.get("entries")
            if isinstance(entries, dict):
                cache_data = entries
                hit = cache_data.get(cache_key)
                if isinstance(hit, dict) and "detail" in hit:
                    return True, hit["detail"], bool(hit.get("warn", False))
            elif (raw.get("model") == str(model_path) and raw.get("size") == st.st_size
                    and raw.get("mtime") == st.st_mtime and raw.get("ctx") == ctx
                    and raw.get("ngl") == ngl):
                return True, "skipped (model unchanged since last OK)", False
    except Exception:
        pass
    fit_exe = REPO_ROOT / "llama.cpp" / pm.fit_params_exe()
    if not fit_exe.exists():
        return True, "llama-fit-params not in llama.cpp/ (optional)", True
    out = subprocess.run(
        [str(fit_exe), "-m", str(model_path), "-c", str(ctx), "-ngl", str(ngl),
         "--cache-type-k", "q8_0", "--cache-type-v", "q8_0",
         "--fit", "off", "--fit-print", "on"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60).stdout
    rows = {}
    for line in out.splitlines():
        m = re.match(r"^(\S+)\s+(\d+)\s+(\d+)\s+(\d+)\s*$", line.strip())
        if m:
            rows[m.group(1)] = [int(x) for x in m.groups()[1:]]
    if not rows:
        return True, "no parseable fit-params output", True
    tool_ctx = sum(v[1] for v in rows.values())
    plan_ctx = float(plan.get("context_gb", 0)) * 1024
    tool_gpu = rows.get("CUDA0", [0, 0, 0])[0]
    plan_gpu = sum(float(a.get("est_ram_gb", 0)) * 1024
                   for a in plan.get("assignments", []) if a.get("compute") == "gpu")
    warns = []
    if plan_ctx > 0 and abs(tool_ctx - plan_ctx) / plan_ctx > 0.5:
        warns.append("KV " + str(round(plan_ctx)) + " vs " + str(tool_ctx) + " MiB")
    if plan_gpu > 0 and abs(tool_gpu - plan_gpu) / plan_gpu > 0.25:
        warns.append("GPU " + str(round(plan_gpu)) + " vs " + str(tool_gpu) + " MiB")
    if warns:
        detail = "disagrees with planner (" + "; ".join(warns) + ") - planner wins"
        warn_flag = True
    else:
        detail = "OK (KV " + str(tool_ctx) + " MiB; GPU " + str(tool_gpu) + " MiB)"
        warn_flag = False
    if cache_key:
        try:
            cache_data[cache_key] = {"detail": detail + " (cached)", "warn": warn_flag}
            # Keep bounded recent entries so alternating models never thrash.
            trimmed = dict(list(cache_data.items())[-12:])
            cache_file.write_text(json.dumps({"entries": trimmed}, indent=2), encoding="utf-8")
        except Exception:
            pass
    return True, detail, warn_flag


def do_doctor(args):
    """Check the whole setup. Returns a dict for the backend / API; the CLI
    wrapper cmd_doctor returns the exit code (1 if any check FAILs, else 0).
    Checks run in parallel (audit speed: sequential doctor was ~5.5s,
    mostly subprocess waits that overlap perfectly) and are state-aware
    (ports busy because the stack is UP is a PASS, not a FAIL)."""
    from concurrent.futures import ThreadPoolExecutor
    config = _config()
    server_port = config["ports"]["llama_server"]
    rpc_port = config["ports"]["rpc_server"]
    state = pm.load_state()
    stack_up = bool(state and state.get("status") == "up")
    model_arg = getattr(args, "model", None) if args else None

    def c_python():
        return sys.version_info >= (3, 11), sys.version.split()[0] + " (needs 3.11+ for tomllib)", False

    def c_config():
        try:
            load_config(str(CONFIG_PATH))
            return True, "tetherflow.toml loads", False
        except Exception as e:
            return False, str(e), False

    def c_adb():
        try:
            out = adb.run_adb(config, ["version"])
            return True, out.splitlines()[0] if out else "adb replies", False
        except TFError as e:
            return False, e.message, False

    def c_phone():
        try:
            devs = adb.devices(config)
            return bool(devs), ", ".join(devs) if devs else "no device", False
        except TFError as e:
            return False, e.message, False

    def c_temp():
        try:
            temp = adb.phone_temp_c(config)
            return temp <= config["phone"]["temp_max_c"], str(temp) + "C", False
        except TFError as e:
            return False, e.message, False

    def c_ports():
        busy = pm.port_in_use(server_port) or pm.port_in_use(rpc_port)
        if busy and stack_up:
            return True, str(server_port) + " + " + str(rpc_port) + " busy (stack is up)", False
        return not busy, (str(server_port) + " + " + str(rpc_port) + " free"
                          if not busy else "a port is busy (stack not up)"), False

    def c_llama():
        exe = REPO_ROOT / "llama.cpp" / pm.llama_server_exe()
        try:
            text = _llama_version(exe)
            return "12887" in text, text[:80] if text else "(no output)", False
        except Exception as e:
            return False, str(e), False

    def c_phone_binary():
        try:
            remote = config["phone"]["remote_path"]
            _local, binary, libs = _local_android_binaries(config)
            lib_glob = "libggml*.so" if all(p.name.startswith("libggml") for p in libs) and libs else "*.so"
            probe = adb.shell(config, "test -f " + remote + " && echo yes || echo no; "
                                      "ls /data/local/tmp/" + lib_glob + " 2>/dev/null | wc -l; "
                                      "cat /data/local/tmp/.tf-build 2>/dev/null || echo none")
            lines = probe.splitlines()
            has_bin = bool(lines and lines[0].strip() == "yes")
            try:
                so_count = int(lines[1].strip()) if len(lines) > 1 else 0
            except ValueError:
                so_count = 0
            stamp = lines[2].strip() if len(lines) > 2 else "none"
            if has_bin and so_count == len(libs) and stamp == "b12887-2":
                return True, "present at " + remote + " (" + str(so_count) + " libs)", False
            return False, "not ready on phone (up will push/refresh)", binary.exists()
        except TFError as e:
            return False, e.message, False

    def c_agent():
        """12th check: can this phone serve RPC, and by which transport?
        Shell bind capability (capability cache, else a live nc probe —
        only while the stack is down, doctor must not disturb a run)
        plus agent app installed/version. WARN when the agent is
        missing but shell works (nothing to install) or when `up` can
        auto-install it; FAIL only when shell is blocked, the agent is
        missing/old, AND the APK is absent from the repo — the one
        combination `up` cannot fix by itself."""
        try:
            devs = adb.devices(config)
            pinned = adb._serial(config)
            if not devs or (pinned and pinned not in devs):
                return True, "no phone attached; transport probed on up", True
            serial = pinned or devs[0]
            entry = _phone_cache_load().get(serial) or {}
            shell_bind = entry.get("shell_bind")
            if shell_bind not in ("ok", "blocked"):
                if stack_up:
                    shell_bind = "unknown (stack up, not probing)"
                else:
                    probe = adb.shell_bind_probe(config)
                    if probe is True:
                        shell_bind = "ok"
                    elif probe is False:
                        shell_bind = "blocked"
                    else:
                        shell_bind = "unknown"
                    if shell_bind in ("ok", "blocked"):
                        _phone_cache_update(serial, shell_bind=shell_bind)
            required = _agent_required_version_code()
            installed = adb.agent_version_code(config)
            agent_ok = installed is not None and (
                required is None or installed >= required)
            if installed is None:
                agent_part = "agent app not installed"
            elif agent_ok:
                agent_part = "agent app versionCode " + str(installed)
                status = adb.agent_status(config)
                if status and status.get("state") == "running":
                    agent_part += " (running, host " + str(status.get("host")) + ")"
            else:
                agent_part = ("agent app versionCode " + str(installed) +
                              " < required " + str(required))
            detail = "shell bind " + str(shell_bind) + "; " + agent_part
            if agent_ok:
                return True, detail, False
            if shell_bind == "ok":
                return True, detail + " (shell works; agent not needed)", True
            if shell_bind == "blocked" and not AGENT_APK_PATH.exists():
                return False, detail + "; agent/TetherFlowAgent.apk missing - up cannot fix this", False
            if shell_bind == "blocked":
                return True, detail + " (up will install/upgrade the agent)", True
            return True, detail + " (will probe on up)", True
        except TFError as e:
            return True, "could not probe: " + e.message, True

    _model_cache = {}
    _model_lock = threading.Lock()

    def _model_and_plan():
        with _model_lock:
            if "value" not in _model_cache:
                m = resolve_model(model_arg) if model_arg else first_model()
                plan = _plan_dict(fit_model(str(m), ctx=config["planner"]["context_length"]))
                _model_cache["value"] = (m, plan)
            return _model_cache["value"]

    def c_model():
        try:
            m, plan = _model_and_plan()
            ok, detail = model_integrity(m)
            if not ok:
                return False, detail, False
            return True, m.name + " (" + plan["fit"] + ", integrity OK)", False
        except TFError as e:
            return False, e.message, False
        except Exception as e:
            return False, str(e), False

    def c_fit_params():
        try:
            m, plan = _model_and_plan()
            return _fit_params_check(config, m, plan)
        except Exception as e:
            return True, "skipped: " + str(e), True

    def c_logs():
        try:
            logs_dir = pm.RUN_ROOT
            logs_dir.mkdir(parents=True, exist_ok=True)
            probe = logs_dir / ".doctor-write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return True, "writable: " + str(logs_dir), False
        except Exception as e:
            return False, str(e), False

    checks = [("python", c_python), ("config", c_config), ("adb", c_adb),
              ("phone", c_phone), ("phone temp", c_temp), ("ports", c_ports),
              ("llama-server", c_llama), ("phone binary", c_phone_binary),
              ("agent app", c_agent),
              ("model", c_model), ("fit-params", c_fit_params), ("logs", c_logs)]
    with ThreadPoolExecutor(max_workers=len(checks)) as pool:
        outcomes = list(pool.map(lambda item: item[1](), checks))
    results = []
    for (name, _fn), (ok, detail, warn) in zip(checks, outcomes):
        results.append((name, "WARN" if warn else ("PASS" if ok else "FAIL"), detail))
    for name, status, detail in results:
        print(status + "  " + name + ": " + detail)
    checked_model = _model_cache["value"][0].name if "value" in _model_cache else None
    cal_info = _calibration_report(checked_model)
    fails = sum(1 for _n, s, _d in results if s == "FAIL")
    warns = sum(1 for _n, s, _d in results if s == "WARN")
    print("doctor: " + str(len(results) - fails - warns) + "/" + str(len(results)) + " PASS" + (", " + str(warns) + " WARN" if warns else ""))
    return {"checks": [{"name": n, "status": s, "detail": d} for n, s, d in results],
            "passed": len(results) - fails - warns, "failed": fails, "warned": warns,
            "total": len(results), "calibration": cal_info}


def cmd_doctor(args):
    """CLI wrapper: run do_doctor, return 1 if any check FAILs, else 0."""
    result = do_doctor(args)
    return 1 if result["failed"] else 0


BENCH_PROMPTS = [
    "Explain quantum entanglement like I am twelve years old.",
    "Write a Python function that returns the nth Fibonacci number, with a one-line explanation.",
    "Tell me a tiny story, under 100 words, about a lighthouse keeper and a storm.",
]


def _bench_one(server_port, prompt, max_tokens):
    """One streamed completion: TTFT, total time, tokens, tok/s."""
    import urllib.request
    body = json.dumps({
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens, "temperature": 0.0, "stream": True,
        "stream_options": {"include_usage": True},
    }).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:" + str(server_port) + "/v1/chat/completions",
        data=body, headers={"Content-Type": "application/json"})
    t0 = time.time()
    first_at = None
    tokens = 0
    draft_n = None
    draft_accepted = None
    try:
        with _urlopen_local(req, timeout=600) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    ev = json.loads(payload)
                except ValueError:
                    continue
                delta = (ev.get("choices") or [{}])[0].get("delta") or {}
                if delta.get("content"):
                    if first_at is None:
                        first_at = time.time()
                    tokens += 1  # fallback if usage chunk never arrives
                usage = ev.get("usage") or {}
                if usage.get("completion_tokens"):
                    tokens = max(tokens, int(usage["completion_tokens"]))
                timings = ev.get("timings") or {}
                if timings.get("draft_n") is not None:
                    draft_n = int(timings["draft_n"])
                    draft_accepted = int(timings.get("draft_n_accepted") or 0)
    except urllib.error.HTTPError as e:
        raise TFError("TF-BENCH-003", "bench got HTTP " + str(e.code) + " from llama-server.",
                      "check logs/*/llama-server.log, then down + up.")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TFError("TF-BENCH-003", "bench lost connection to llama-server: " + str(getattr(e, "reason", e)) + ".",
                      "check phone/server health, then down + up.")
    total = time.time() - t0
    ttft = (first_at - t0) if first_at else total
    gen = max(0.001, total - ttft)
    out = {"ttft_s": round(ttft, 2), "total_s": round(total, 2),
           "tokens": tokens,
           "tok_per_sec": round(tokens / gen, 2) if tokens else 0.0}
    if draft_n is not None:
        out["draft_n"] = draft_n
        out["draft_n_accepted"] = draft_accepted
        out["draft_accept_rate"] = round(draft_accepted / draft_n, 3) if draft_n else None
    return out


def do_bench(args):
    """Benchmark the RUNNING stack (Batch F): fixed prompts, temperature 0,
    TTFT + tok/s per prompt, phone RSS/temp, JSON evidence file.
    Run it once split and once --cpu-only for the comparison judges ask for."""
    config = _config()
    state = pm.load_state()
    if not state or state.get("status") != "up":
        raise TFError("TF-BENCH-001", "stack is not up. Bench measures a running stack.",
                      "Run: python tetherflow.py up --model 3B, then bench.")
    server_port = state.get("server_port", config["ports"]["llama_server"])
    if not _healthy(server_port):
        raise TFError("TF-BENCH-001", "llama-server is not answering /health.",
                      "Run: python tetherflow.py down, then up again.")
    max_tokens = int(getattr(args, "max_tokens", 128) or 128)
    if not (1 <= max_tokens <= 2048):
        raise TFError("TF-BENCH-002", "--max-tokens must be 1-2048.",
                      "rerun with a sane value, e.g. --max-tokens 128")
    results = []
    print("bench: " + str(state.get("model")) + " on :" + str(server_port) +
          " mode=" + str(state.get("mode") or "split") +
          " spec=" + ("on" if state.get("spec") else "off") +
          ", " + str(len(BENCH_PROMPTS)) + " prompts x " + str(max_tokens) + " tokens, temp 0")
    for i, prompt in enumerate(BENCH_PROMPTS, 1):
        r = _bench_one(server_port, prompt, max_tokens)
        r["prompt"] = prompt
        results.append(r)
        print("  " + str(i) + ". " + str(r["tok_per_sec"]) + " tok/s, TTFT " +
              str(r["ttft_s"]) + "s, " + str(r["tokens"]) + " tokens in " + str(r["total_s"]) + "s" +
              (", draft accepted " + str(r["draft_n_accepted"]) + "/" + str(r["draft_n"])
               if r.get("draft_n") is not None else ""))
    rates = sorted(r["tok_per_sec"] for r in results)
    median = rates[len(rates) // 2] if rates else 0.0
    phone = {}
    try:
        transport = state.get("phone_transport")
        if state.get("mode") in ("laptop_only", "cpu_only"):
            phone = {}
        elif transport == "agent":
            st_ag = adb.agent_status(config)
            if st_ag:
                delta = st_ag.get("proof_delta_kb")
                if not isinstance(delta, int):
                    vm = st_ag.get("vmrss_kb")
                    bs = st_ag.get("baseline_kb")
                    delta = (vm - bs) if (isinstance(vm, int) and isinstance(bs, int)) else 0
                t_val = st_ag.get("temp_c")
                if not isinstance(t_val, (int, float)):
                    t_val = adb.phone_temp_c(config)
                phone = {"rss_mb": round(max(0, delta) / 1024, 1),
                         "temp_c": round(float(t_val), 1),
                         "transport": transport}
        elif adb.device_present(config):
            # One combined shell call for shell RSS + battery temp (saves 2 adb spawns).
            raw = adb.shell(config, 'pid=$(pidof rpc-server); '
                                    '[ -n "$pid" ] && grep VmRSS /proc/$pid/status || echo VmRSS: 0 kB; '
                                    'dumpsys battery | grep temperature')
            rss_kb = 0
            temp_c = None
            for ln in raw.splitlines():
                if "VmRSS" in ln:
                    parts = ln.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        rss_kb = int(parts[1])
                elif "temperature" in ln:
                    try:
                        temp_c = int(ln.split(":", 1)[1].strip()) / 10.0
                    except (IndexError, ValueError):
                        pass
            if temp_c is None:
                temp_c = adb.phone_temp_c(config)
            phone = {"rss_mb": round(rss_kb / 1024, 1),
                     "temp_c": temp_c,
                     "transport": transport}
    except TFError:
        phone = {}
    record = {"model": state.get("model"), "mode": state.get("mode") or "split",
              "spec": bool(state.get("spec")),
              "draft_model": state.get("draft_model"),
              "phone_transport": state.get("phone_transport"),
              "started": state.get("started"),
              "run_dir": state.get("run_dir"), "max_tokens": max_tokens,
              "median_tok_per_sec": median, "phone": phone, "results": results,
              "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    out_dir = REPO_ROOT / "bench" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / ("bench-" + time.strftime("%Y%m%d-%H%M%S") + ".json")
    out_file.write_text(json.dumps(record, indent=2), encoding="utf-8")
    print("bench: median " + str(median) + " tok/s" +
          (" | phone holds " + str(phone["rss_mb"]) + " MB, " + str(phone["temp_c"]) + "C"
           if phone else " | phone idle (laptop-only)"))
    print("bench: evidence " + str(out_file))
    return record


def cmd_models(args):
    """List every model TetherFlow can see; --add/--remove folders."""
    from orchestrator import model_registry
    config = _config()
    if getattr(args, "add", None):
        try:
            folder, count = model_registry.add_dir(args.add)
        except ValueError as e:
            raise TFError("TF-PLAN-005", str(e), "pass an existing folder path.")
        print("added folder: " + str(folder) + " (" + str(count) + " .gguf files)")
    if getattr(args, "remove", None):
        model_registry.remove_dir(args.remove)
        print("removed folder: " + str(args.remove))
    dirs = model_registry.search_dirs(config)
    print("searching: " + ", ".join(str(d) for d in dirs))
    files = model_registry.all_model_files(config)
    if not files:
        print("no .gguf models found. Add a folder: python tetherflow.py models --add <folder>")
        return 0
    for f in files:
        print("  " + f.name + "  (" + str(round(f.stat().st_size / 1024 ** 3, 2)) +
              " GB, in " + str(f.parent) + ")")
    return 0


def cmd_bench(args):
    do_bench(args)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tetherflow", description="TetherFlow orchestrator: split LLM inference across laptop + phone.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_up = sub.add_parser("up", help="Start the stack and prove the first token.")
    p_up.add_argument("--model", default="3B", help="Model name or .gguf file (default: 3B).")
    p_up.add_argument("--cpu-only", action="store_true", help="Skip the GPU (laptop CPU only; the phone gets no layers in this build).")
    p_up.add_argument("--force-split", action="store_true", help="Force phone layers even when the model fits the laptop (demo proof).")
    p_up.add_argument("--no-phone", action="store_true", help="Never use the phone; laptop GPU+CPU only (baseline / phone-dead fallback).")
    p_up.add_argument("--dry-run", action="store_true", help="Print the plan + executed split, start nothing.")
    p_up.add_argument("--tensor-split", default=None, help="Override the phone,laptop split fractions, e.g. 0.333,0.667 (calibration). Default: from the planner.")
    p_up.add_argument("--spec", dest="spec", action="store_true", default=None, help="Speculative decoding: 0.5B draft on laptop GPU guesses, target verifies. Default: [spec] enabled in tetherflow.toml.")
    p_up.add_argument("--no-spec", dest="spec", action="store_false", help="Force speculative decoding off for this run.")
    p_up.add_argument("--phone-transport", choices=("auto", "shell", "agent"), default=None, help="How the phone serves RPC: auto (shell first, agent app fallback), shell, or agent. Default: [phone] transport in tetherflow.toml.")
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
    p_doctor.add_argument("--model", default=None, help="Model to fit-check (default: first .gguf in models/).")
    p_doctor.set_defaults(func=cmd_doctor)

    p_models = sub.add_parser("models", help="List models; --add/--remove model folders.")
    p_models.add_argument("--add", default=None, help="Register a folder containing .gguf files.")
    p_models.add_argument("--remove", default=None, help="Unregister a model folder.")
    p_models.set_defaults(func=cmd_models)
    p_bench = sub.add_parser("bench", help="Benchmark the running stack (fixed prompts, JSON evidence).")
    p_bench.add_argument("--max-tokens", type=int, default=128)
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
