"""Planner calibration Phase A tests (hermetic): no-data, insufficient-data,
clamp [0.9, 1.15], corrupt cache handling, shell vs agent separation, and
observe-only CLI integration (--dry-run, up recording, status, doctor)."""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["TETHERFLOW_MOCK"] = "2"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from contracts.models import SplitAssignment, SplitPlan  # noqa: E402
from orchestrator import adb, cli, process_manager as pm  # noqa: E402
from planner import calibration as cal  # noqa: E402

checks = 0
MODEL_NAME = "Qwen2.5-14B-Instruct-Q4_K_M.gguf"


def ok(label):
    global checks
    checks += 1
    print(str(checks) + ". " + label + ": PASS")


def _fake_split_plan(model_path, layers=48, gpu_layers=24, cpu_layers=20, phone_layers=4):
    assignments = [
        SplitAssignment(device="laptop", device_id="laptop", layer_start=0,
                        layer_end=gpu_layers - 1, layer_count=gpu_layers,
                        est_ram_gb=4.4, compute="gpu"),
        SplitAssignment(device="laptop", device_id="laptop", layer_start=gpu_layers,
                        layer_end=gpu_layers + cpu_layers - 1, layer_count=cpu_layers,
                        est_ram_gb=3.25, compute="cpu"),
        SplitAssignment(device="phone", device_id="MOCKPHONE01",
                        layer_start=gpu_layers + cpu_layers, layer_end=layers - 1,
                        layer_count=phone_layers, est_ram_gb=0.635, compute="phone"),
    ]
    return SplitPlan(
        model_name=Path(model_path).name,
        model_path=str(model_path),
        model_size_gb=8.285,
        total_layers=layers,
        hidden_size=5120,
        fit="fits_split",
        assignments=assignments,
        context_gb=0.38,
        total_est_gb=8.665,
        reason="Fits split (test).",
        warnings=[],
        calibration=None,
        created_at_unix=1700000000,
    )


def _fake_laptop_plan(model_path, layers=48, gpu_layers=24, cpu_layers=24):
    assignments = [
        SplitAssignment(device="laptop", device_id="laptop", layer_start=0,
                        layer_end=gpu_layers - 1, layer_count=gpu_layers,
                        est_ram_gb=4.4, compute="gpu"),
        SplitAssignment(device="laptop", device_id="laptop", layer_start=gpu_layers,
                        layer_end=layers - 1, layer_count=cpu_layers,
                        est_ram_gb=3.9, compute="cpu"),
    ]
    return SplitPlan(
        model_name=Path(model_path).name,
        model_path=str(model_path),
        model_size_gb=8.3,
        total_layers=layers,
        hidden_size=5120,
        fit="fits_laptop",
        assignments=assignments,
        context_gb=0.38,
        total_est_gb=8.68,
        reason="Fits laptop (test).",
        warnings=[],
        calibration=None,
        created_at_unix=1700000000,
    )


# 1. No data: missing cache -> clean defaults, observe-only, factor=1.0, applied=False.
tmp = Path(tempfile.mkdtemp())
cache_p = tmp / "cal_missing.json"
assert cal.load_calibration(cache_p) == {}
assert cal.summarize_all(cache_p) == []
st0 = cal.calibration_status(MODEL_NAME, "shell", path=cache_p)
assert st0["samples"] == 0 and st0["ready"] is False
assert st0["raw_factor"] is None and st0["factor"] == 1.0
assert st0["clamped"] is False and st0["applied"] is False and st0["mode"] == "observe_only"
ok("no-data calibration defaults")


# 2. Insufficient data (< 3 runs): raw_factor computed, yet factor stays 1.0 & ready=False.
cache_insuf = tmp / "cal_insuf.json"
assert cal.record_run(MODEL_NAME, "shell", 4, 650.0, 682.5, path=cache_insuf) is True
assert cal.record_run(MODEL_NAME, "shell", 4, 650.0, 715.0, path=cache_insuf) is True
st1 = cal.calibration_status(MODEL_NAME, "shell", path=cache_insuf)
assert st1["samples"] == 2 and st1["min_runs"] == 3 and st1["ready"] is False
assert st1["raw_factor"] is not None and abs(st1["raw_factor"] - 1.075) < 1e-3, st1
assert st1["factor"] == 1.0 and st1["applied"] is False
ok("insufficient-data (<3 runs) stays at 1.0x preview")


# 3. Bounded clamping [0.9, 1.15] + median outlier tolerance + GGUF tensor prediction.
cache_clamp = tmp / "cal_clamp.json"
# Low clamp -> 0.72, 0.78, 0.80 => raw 0.78 -> clamped to 0.9
for act in (72.0, 78.0, 80.0):
    assert cal.record_run("low_model.gguf", "shell", 4, 100.0, act, path=cache_clamp)
st_low = cal.calibration_status("low_model.gguf", "shell", path=cache_clamp)
assert st_low["samples"] == 3 and st_low["ready"] is True
assert st_low["raw_factor"] == 0.78 and st_low["factor"] == 0.9 and st_low["clamped"] is True

# High clamp -> 1.25, 1.35, 1.40 => raw 1.35 -> clamped to 1.15
for act in (125.0, 135.0, 140.0):
    assert cal.record_run("high_model.gguf", "shell", 4, 100.0, act, path=cache_clamp)
st_high = cal.calibration_status("high_model.gguf", "shell", path=cache_clamp)
assert st_high["samples"] == 3 and st_high["ready"] is True
assert st_high["raw_factor"] == 1.35 and st_high["factor"] == 1.15 and st_high["clamped"] is True

# In-bounds median with outlier -> 0.98, 1.04, 1.40 => median 1.04 (unclamped)
for act in (98.0, 104.0, 140.0):
    assert cal.record_run("med_model.gguf", "shell", 4, 100.0, act, path=cache_clamp)
st_med = cal.calibration_status("med_model.gguf", "shell", path=cache_clamp)
assert st_med["raw_factor"] == 1.04 and st_med["factor"] == 1.04 and st_med["clamped"] is False

# GGUF per-layer tensor prediction ignores laptop overhead & handles average fallback cleanly.
per_layer_gb = [0.16] * 44 + [0.165] * 4
assert abs(cal.predict_phone_mb(None, 4, per_layer_gb=per_layer_gb) - 675.8) < 0.2
assert abs(cal.predict_phone_mb(None, 4, total_layers=48, fallback_bytes=48 * 1024 * 1024 * 100) - 400.0) < 0.1
ok("clamp [0.9, 1.15] + median outlier resistance + per-layer MB prediction")


# 4. Corrupt cache resilience: truncated JSON, wrong JSON root type, bad entries skipped,
#    non-bool/finite checks, and self-healing write.
cache_corrupt = tmp / "cal_corrupt.json"
cache_corrupt.write_text("{truncated bad json", encoding="utf-8")
assert cal.load_calibration(cache_corrupt) == {}
assert cal.calibration_status(MODEL_NAME, "shell", path=cache_corrupt)["samples"] == 0

cache_corrupt.write_text("[1, 2, 3]", encoding="utf-8")
assert cal.load_calibration(cache_corrupt) == {}
assert cal.record_run(MODEL_NAME, "shell", 4, 650.0, 670.0, path=cache_corrupt) is True
assert cal.calibration_status(MODEL_NAME, "shell", path=cache_corrupt)["samples"] == 1

# Mixed valid + corrupt items in the same transport list -> malformed entries ignored cleanly.
cache_mixed = tmp / "cal_mixed.json"
cache_mixed.write_text(json.dumps({
    MODEL_NAME: {
        "shell": [
            "bad-item",
            {"phone_layers": 0, "predicted_mb": 100, "actual_mb": 100},
            {"phone_layers": True, "predicted_mb": 100, "actual_mb": 100},
            {"phone_layers": 4, "predicted_mb": -10, "actual_mb": 600},
            {"phone_layers": 4, "predicted_mb": True, "actual_mb": 600},
            {"phone_layers": 4, "predicted_mb": 650.0, "actual_mb": 676.0},
            {"phone_layers": 4, "predicted_mb": 650.0, "actual_mb": 682.5},
            {"phone_layers": 4, "predicted_mb": 650.0, "actual_mb": 689.0},
        ],
        "agent": "not-a-list",
    }
}), encoding="utf-8")
st_mixed = cal.calibration_status(MODEL_NAME, "shell", path=cache_mixed)
assert st_mixed["samples"] == 3 and st_mixed["ready"] is True
assert abs(st_mixed["factor"] - 1.05) < 1e-3, st_mixed
assert cal.calibration_status(MODEL_NAME, "agent", path=cache_mixed)["samples"] == 0
assert cal.record_run(MODEL_NAME, "unknown", 4, 650.0, 650.0, path=cache_mixed) is False
assert cal.record_run(MODEL_NAME, "shell", 0, 650.0, 650.0, path=cache_mixed) is False
ok("corrupt cache handling + input validation")


# 5. Strict shell/agent separation: never mix shell VmRSS with agent proof_delta.
cache_sep = tmp / "cal_sep.json"
for act in (728.0, 728.0, 728.0):  # ratio 1.12 on shell
    assert cal.record_run(MODEL_NAME, "shell", 4, 650.0, act, path=cache_sep)
assert cal.calibration_status(MODEL_NAME, "shell", path=cache_sep)["ready"] is True
assert cal.calibration_status(MODEL_NAME, "agent", path=cache_sep)["samples"] == 0
assert cal.calibration_status(MODEL_NAME, "agent", path=cache_sep)["ready"] is False

# Add 1 agent run (0.92), then 2 more -> raw 0.90 -> clamped/bounded 0.90; shell untouched!
assert cal.record_run(MODEL_NAME, "agent", 4, 650.0, 598.0, path=cache_sep)
st_ag1 = cal.calibration_status(MODEL_NAME, "agent", path=cache_sep)
assert st_ag1["samples"] == 1 and st_ag1["ready"] is False and st_ag1["factor"] == 1.0
for act in (585.0, 552.5):  # 0.90, 0.85 -> median 0.90
    assert cal.record_run(MODEL_NAME, "agent", 4, 650.0, act, path=cache_sep)
st_sh = cal.calibration_status(MODEL_NAME, "shell", path=cache_sep)
st_ag = cal.calibration_status(MODEL_NAME, "agent", path=cache_sep)
assert st_sh["samples"] == 3 and st_sh["factor"] == 1.12, st_sh
assert st_ag["samples"] == 3 and st_ag["factor"] == 0.9, st_ag
ok("shell/agent calibration strictly separated")


# 6. CLI integration: --dry-run factor preview (no split change!), up recording (non-mock),
#    status display, and doctor display preserving 12/12 checks.
def t_cli_integration():
    cli_tmp = Path(tempfile.mkdtemp())
    model_file = cli_tmp / MODEL_NAME
    model_file.write_bytes(b"GGUF" + b"\0" * (48 * 1024 * 1024))
    exe_file = cli_tmp / "llama.cpp" / pm.llama_server_exe()
    exe_file.parent.mkdir(parents=True, exist_ok=True)
    exe_file.write_text("", encoding="utf-8")

    orig_cal_path = cal.DEFAULT_PATH
    orig_state = pm.STATE_FILE
    orig_run_root = pm.RUN_ROOT
    orig_repo = cli.REPO_ROOT
    orig_res_model = cli.resolve_model
    orig_first_model = cli.first_model
    orig_fit = cli.fit_model
    orig_cfg = cli._config
    orig_int = cli.model_integrity
    orig_free = adb.phone_free_gb
    try:
        cal.DEFAULT_PATH = cli_tmp / "calibration.json"
        pm.STATE_FILE = cli_tmp / "state.json"
        pm.RUN_ROOT = cli_tmp / "logs"
        cli.REPO_ROOT = cli_tmp
        cli.resolve_model = lambda _m: model_file
        cli.first_model = lambda: model_file
        cli._config = lambda: {
            "planner": {"context_length": 2048, "max_phone_share_pct": 50},
            "ports": {"llama_server": 18990, "rpc_server": 18991, "backend": 8000},
            "phone": {"transport": "auto", "temp_warn_c": 45, "temp_max_c": 50,
                      "remote_path": "/data/local/tmp/rpc-server", "rpc_binary_name": "rpc-server"},
            "paths": {"android_bin_dir": "llama-android/llama-b12887", "models_dir": str(cli_tmp)},
            "spec": {"enabled": False, "device": "CUDA0", "n_max": 2, "reserve_vram_gb": 0.0},
            "transport": {"adb_path": "platform-tools/adb.exe"},
        }
        cli.model_integrity = lambda _p: (True, "ok")
        adb.phone_free_gb = lambda _cfg: 4.5
        base_split_plan = _fake_split_plan(model_file)
        cli.fit_model = lambda *a, **kw: base_split_plan

        # 6a. --dry-run with NO calibration data.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            dr0 = cli._do_up(argparse.Namespace(
                model=MODEL_NAME, cpu_only=False, force_split=True, no_phone=False,
                dry_run=True, tensor_split=None, spec=False, phone_transport="auto"))
        out0 = buf.getvalue()
        assert dr0["status"] == "dry_run" and "observe-only" in out0
        assert dr0["calibration"]["shell"]["factor"] == 1.0
        assert dr0["calibration"]["agent"]["factor"] == 1.0

        # 6b. Seed 3 high shell runs (1.30x -> clamped 1.15x) + 1 agent run (0.95x -> 1.0x),
        #     verify --dry-run shows BOTH separately AND leaves split/assignments identical!
        for _ in range(3):
            cal.record_run(MODEL_NAME, "shell", 4, 650.0, 845.0)
        cal.record_run(MODEL_NAME, "agent", 4, 650.0, 617.5)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            dr1 = cli._do_up(argparse.Namespace(
                model=MODEL_NAME, cpu_only=False, force_split=True, no_phone=False,
                dry_run=True, tensor_split=None, spec=False, phone_transport="auto"))
        out1 = buf.getvalue()
        assert dr1["assignments"] == dr0["assignments"]  # Phase A MUST NOT alter split!
        assert "would apply 1.15x" in out1 and "[shell]" in out1
        assert "1/3 runs" in out1 and "[agent]" in out1
        assert dr1["calibration"]["shell"]["clamped"] is True
        assert dr1["calibration"]["agent"]["ready"] is False

        # --phone-transport shell vs agent flags inspect only that transport.
        buf_ag = io.StringIO()
        with contextlib.redirect_stdout(buf_ag):
            dr_ag = cli._do_up(argparse.Namespace(
                model=MODEL_NAME, cpu_only=False, force_split=True, no_phone=False,
                dry_run=True, tensor_split=None, spec=False, phone_transport="agent"))
        assert list(dr_ag["calibration"].keys()) == ["agent"], dr_ag["calibration"]
        assert "1.15x" not in buf_ag.getvalue()

        # 6c. Live non-mock split _do_up records observed sample into calibration cache & run.json.
        orig_mock_env = os.environ.get("TETHERFLOW_MOCK")
        orig_adb_mock = adb.MOCK
        orig_dev_issue = adb.device_issue
        orig_temp = adb.phone_temp_c
        orig_wake = cli._wake_lock_on
        orig_worker = cli._phone_setup_worker
        orig_fwd = cli.AdbForward
        orig_port = cli.pm.port_in_use
        orig_start_llama = cli.pm.start_llama_server
        orig_wh = cli.wait_health
        orig_ft = cli.first_token
        orig_rss = adb.phone_proof_rss_kb
        orig_wd = cli._spawn_watchdog
        orig_pid_alive = cli.pm.pid_alive
        orig_healthy = cli._healthy
        orig_dev_present = adb.device_present
        try:
            os.environ["TETHERFLOW_MOCK"] = "0"
            adb.MOCK = False
            adb.device_issue = lambda _cfg: None
            adb.phone_temp_c = lambda _cfg: 31.0
            cli._wake_lock_on = lambda _cfg: None
            cli._phone_setup_worker = lambda _cfg, out, _pref: out.update({
                "phone_transport": "shell", "rpc_pid": "4321",
                "agent_host": None, "agent_pid": None, "reused": False,
            })

            class _FakeFwd:
                def __init__(self, _c, _p):
                    pass

                def is_live(self):
                    return True

                def ensure(self):
                    return "created"

                def remove(self):
                    return "removed"

            cli.AdbForward = _FakeFwd
            cli.pm.port_in_use = lambda p, timeout=1: (p == 18991)
            cli.pm.start_llama_server = lambda _e, _a, _l: 7777
            cli.wait_health = lambda *a, **kw: True
            cli.first_token = lambda _p: "Paris."
            adb.phone_proof_rss_kb = lambda _cfg, tr: 4096 * 40  # ~160 MB (> 50% of 4MB test file)
            cli._spawn_watchdog = lambda _c, _r, _o=None: 8888

            res = cli._do_up(argparse.Namespace(
                model=MODEL_NAME, cpu_only=False, force_split=False, no_phone=False,
                dry_run=False, tensor_split=None, spec=False, phone_transport="shell"))
            assert res["status"] == "ready"
            st_after = cal.calibration_status(MODEL_NAME, "shell")
            assert st_after["samples"] == 4, st_after
            run_json = json.loads((Path(res["run_dir"]) / "run.json").read_text(encoding="utf-8"))
            assert run_json["predicted_phone_mb"] > 0 and run_json["phone_vm_rss_kb"] == 4096 * 40

            # 6d. do_status (down and up) + do_doctor show calibration & keep 12 checks!
            buf_st_up = io.StringIO()
            cli.pm.pid_alive = lambda pid: pid == 7777
            cli._healthy = lambda _p: True
            adb.device_present = lambda _cfg: False
            adb.MOCK = True
            with contextlib.redirect_stdout(buf_st_up):
                st_dict = cli.do_status(None)
            assert st_dict["status"] == "up" and "calibration" in st_dict
            assert "calibration (observe-only):" in buf_st_up.getvalue()

            pm.clear_state()
            buf_st_dn = io.StringIO()
            with contextlib.redirect_stdout(buf_st_dn):
                st_dn = cli.do_status(None)
            assert st_dn["status"] == "down" and "calibration" in st_dn
            assert "calibration (observe-only):" in buf_st_dn.getvalue()

            buf_doc = io.StringIO()
            with contextlib.redirect_stdout(buf_doc):
                doc = cli.do_doctor(argparse.Namespace(model=MODEL_NAME))
            assert doc["total"] == 12 and len(doc["checks"]) == 12, doc
            assert "calibration" in doc and doc["calibration"]["model"] == MODEL_NAME
            assert "calibration (observe-only):" in buf_doc.getvalue()
        finally:
            if orig_mock_env is None:
                os.environ.pop("TETHERFLOW_MOCK", None)
            else:
                os.environ["TETHERFLOW_MOCK"] = orig_mock_env
            adb.MOCK = orig_adb_mock
            adb.device_issue = orig_dev_issue
            adb.phone_temp_c = orig_temp
            cli._wake_lock_on = orig_wake
            cli._phone_setup_worker = orig_worker
            cli.AdbForward = orig_fwd
            cli.pm.port_in_use = orig_port
            cli.pm.start_llama_server = orig_start_llama
            cli.wait_health = orig_wh
            cli.first_token = orig_ft
            adb.phone_proof_rss_kb = orig_rss
            cli._spawn_watchdog = orig_wd
            cli.pm.pid_alive = orig_pid_alive
            cli._healthy = orig_healthy
            adb.device_present = orig_dev_present
    finally:
        cal.DEFAULT_PATH = orig_cal_path
        pm.STATE_FILE = orig_state
        pm.RUN_ROOT = orig_run_root
        cli.REPO_ROOT = orig_repo
        cli.resolve_model = orig_res_model
        cli.first_model = orig_first_model
        cli.fit_model = orig_fit
        cli._config = orig_cfg
        cli.model_integrity = orig_int
        adb.phone_free_gb = orig_free


t_cli_integration()
ok("CLI integration (--dry-run, up record, status, doctor 12 checks)")

print("test_calibration: ALL " + str(checks) + " PASS")
