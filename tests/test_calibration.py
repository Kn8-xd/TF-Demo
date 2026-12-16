"""Planner calibration Phase B tests (hermetic): applied factor (0.9773 + split
boundary flips), insufficient data, [0.9, 1.15] clamp, corrupt cache, shell/agent
transport isolation, split invariance at 1.0, and CLI/proof-gate integration."""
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

from contracts.models import DeviceStatus, SplitAssignment, SplitPlan  # noqa: E402
from orchestrator import adb, cli, process_manager as pm  # noqa: E402
from planner import calibration as cal, fit_advisor  # noqa: E402
from planner.split import plan_split  # noqa: E402

checks = 0
MODEL_NAME = "Qwen2.5-14B-Instruct-Q4_K_M.gguf"


def ok(label):
    global checks
    checks += 1
    print(str(checks) + ". " + label + ": PASS")


def _dev(device_id, dtype, usable_gb, total_gb=16.0):
    return DeviceStatus(
        device_id=device_id, type=dtype, model="mock", os="mock",
        total_ram_gb=total_gb, free_ram_gb=usable_gb + 1.0, usable_ram_gb=usable_gb,
        cpu="mock", cpu_cores=8, temperature_c=None, battery_pct=None, charging=None,
        connection="connected", transport="adb", last_seen_unix=1700000000, warnings=[],
    )


def _synth_info(layers=30, per_layer_gb=0.16, overhead_gb=0.0):
    # Tiny ctx (~0.07 GB) + explicit per-layer GB so boundary split tests are exact.
    return {
        "path": "models/" + MODEL_NAME,
        "file_size_gb": round(layers * per_layer_gb + overhead_gb, 3),
        "file_size_bytes": int((layers * per_layer_gb + overhead_gb) * 1024 ** 3),
        "architecture": "qwen2",
        "block_count": layers,
        "embedding_length": 2048,
        "context_length": 32768,
        "feed_forward_length": 5504,
        "head_count": 16,
        "head_count_kv": 2,
        "file_type": 15,
        "per_layer_gb": [per_layer_gb] * layers,
        "overhead_gb": overhead_gb,
        "per_layer_source": "tensors",
    }


def _cfg():
    return {"planner": {"context_length": 2048, "max_phone_share_pct": 50, "gpu_headroom_gb": 1.0}}


# 1. No data & insufficient data (<3 runs): factor=1.0, applied=False, split unchanged.
tmp = Path(tempfile.mkdtemp())
cache_p = tmp / "cal_insuf.json"
assert cal.load_calibration(cache_p) == {}
st0 = cal.calibration_status(MODEL_NAME, "shell", path=cache_p)
assert st0["samples"] == 0 and st0["applied"] is False and st0["factor"] == 1.0
assert st0["mode"] == "no_data"

assert cal.record_run(MODEL_NAME, "shell", 4, 665.6, 800.0, path=cache_p)
assert cal.record_run(MODEL_NAME, "shell", 4, 665.6, 800.0, path=cache_p)
st2 = cal.calibration_status(MODEL_NAME, "shell", path=cache_p)
assert st2["samples"] == 2 and st2["ready"] is False and st2["applied"] is False and st2["factor"] == 1.0
assert st2["mode"] == "insufficient_data"

info_tight = _synth_info(layers=24, per_layer_gb=0.16)  # 3.84 GB + ~0.05 GB ctx
lap_20 = _dev("laptop", "laptop", 2.2)
phone_175 = _dev("phone1", "phone", 1.75, total_gb=6.0)
no_gpu = {"gpu_available": False}
p_base = plan_split(info_tight, lap_20, phone_175, no_gpu, _cfg(), ctx=2048, calibration=None)
p_insuf = plan_split(info_tight, lap_20, phone_175, no_gpu, _cfg(), ctx=2048, calibration=st2)
assert p_base.fit == "fits_split"
assert p_insuf.fit == p_base.fit and p_insuf.assignments == p_base.assignments
assert p_insuf.total_est_gb == p_base.total_est_gb
ok("no-data & insufficient (<3 runs) keep factor=1.0 & split unchanged")


# 2. Applied calibration: real 14B ratio 0.9773 + threshold boundary flips (1.15x and 0.90x).
cache_real = tmp / "cal_real.json"
for _ in range(3):
    assert cal.record_run(MODEL_NAME, "shell", 4, 665.6, 650.5, path=cache_real)
st_real = cal.calibration_status(MODEL_NAME, "shell", path=cache_real)
assert st_real["samples"] == 3 and st_real["ready"] is True and st_real["applied"] is True
assert abs(st_real["factor"] - 0.9773) < 1e-4 and st_real["clamped"] is False, st_real

p_scaled = plan_split(info_tight, lap_20, phone_175, no_gpu, _cfg(), ctx=2048, calibration=st_real)
assert p_scaled.fit == "fits_split" and p_scaled.calibration["applied"] is True
raw_ph_gb = [a for a in p_base.assignments if a.compute == "phone"][0].est_ram_gb
cal_ph_gb = [a for a in p_scaled.assignments if a.compute == "phone"][0].est_ram_gb
assert abs(cal_ph_gb - round(raw_ph_gb * st_real["factor"], 2)) < 0.02, (raw_ph_gb, cal_ph_gb)
assert "0.9773x" in p_scaled.reason

# 1.15x upward calibration flips tight split -> does_not_fit (avoids phone OOM).
cal_115 = {"model": MODEL_NAME, "transport": "shell", "samples": 3, "min_runs": 3,
           "ready": True, "raw_factor": 1.25, "factor": 1.15, "clamped": True, "applied": True}
p_oom = plan_split(info_tight, lap_20, phone_175, no_gpu, _cfg(), ctx=2048, calibration=cal_115)
assert p_oom.fit == "does_not_fit" and "1.15x" in p_oom.reason, p_oom

# 0.90x downward calibration rescues borderline fits_split when raw 1.0x overflows.
info_border = _synth_info(layers=24, per_layer_gb=0.18)  # 4.32 GB total
lap_25 = _dev("laptop", "laptop", 2.55)
phone_172 = _dev("phone1", "phone", 1.72, total_gb=6.0)
p_raw_no = plan_split(info_border, lap_25, phone_172, no_gpu, _cfg(), ctx=2048, calibration=None)
assert p_raw_no.fit == "does_not_fit"
cal_090 = {"model": MODEL_NAME, "transport": "shell", "samples": 3, "min_runs": 3,
           "ready": True, "raw_factor": 0.80, "factor": 0.9, "clamped": True, "applied": True}
p_cal_yes = plan_split(info_border, lap_25, phone_172, no_gpu, _cfg(), ctx=2048, calibration=cal_090)
assert p_cal_yes.fit == "fits_split", p_cal_yes
ok("applied factor (0.9773x scaling + 1.15x/0.90x boundary split shifts)")


# 3. Clamp [0.9, 1.15] + median outlier resistance + corrupt cache resilience.
cache_clamp = tmp / "cal_clamp.json"
for act in (72.0, 78.0, 80.0):
    assert cal.record_run("low.gguf", "shell", 4, 100.0, act, path=cache_clamp)
st_low = cal.calibration_status("low.gguf", "shell", path=cache_clamp)
assert st_low["raw_factor"] == 0.78 and st_low["factor"] == 0.9 and st_low["clamped"] and st_low["applied"]

for act in (125.0, 135.0, 140.0):
    assert cal.record_run("high.gguf", "shell", 4, 100.0, act, path=cache_clamp)
st_high = cal.calibration_status("high.gguf", "shell", path=cache_clamp)
assert st_high["raw_factor"] == 1.35 and st_high["factor"] == 1.15 and st_high["clamped"] and st_high["applied"]

for act in (98.0, 104.0, 140.0):
    assert cal.record_run("med.gguf", "shell", 4, 100.0, act, path=cache_clamp)
st_med = cal.calibration_status("med.gguf", "shell", path=cache_clamp)
assert st_med["factor"] == 1.04 and not st_med["clamped"] and st_med["applied"]

cache_bad = tmp / "cal_corrupt.json"
cache_bad.write_text("{broken json", encoding="utf-8")
assert cal.load_calibration(cache_bad) == {}
assert cal.calibration_status(MODEL_NAME, "shell", path=cache_bad)["factor"] == 1.0
cache_bad.write_text(json.dumps({
    MODEL_NAME: {"shell": ["junk", {"phone_layers": True, "predicted_mb": 100, "actual_mb": 100},
                           {"phone_layers": 4, "predicted_mb": 100, "actual_mb": 110}]}
}), encoding="utf-8")
assert cal.calibration_status(MODEL_NAME, "shell", path=cache_bad)["samples"] == 1
assert cal.calibration_status(MODEL_NAME, "shell", path=cache_bad)["applied"] is False
ok("clamp [0.9, 1.15] + median outlier resistance + corrupt cache resilience")


# 4. Split invariance at factor=1.0 (0 runs vs 2 runs vs 3 runs with 1.000 ratio).
cache_unit = tmp / "cal_unit.json"
for _ in range(3):
    assert cal.record_run(MODEL_NAME, "shell", 4, 650.0, 650.0, path=cache_unit)
st_unit = cal.calibration_status(MODEL_NAME, "shell", path=cache_unit)
assert st_unit["applied"] is True and st_unit["factor"] == 1.0
p_unit = plan_split(info_tight, lap_20, phone_175, no_gpu, _cfg(), ctx=2048, calibration=st_unit)
assert p_unit.fit == p_base.fit
assert p_unit.assignments == p_base.assignments
assert p_unit.total_est_gb == p_base.total_est_gb
ok("split invariance when calibration factor is 1.0")


# 5. Transport isolation (shell vs agent) via fit_advisor + resolve_transport.
cache_iso = tmp / "cal_iso.json"
phone_cache = tmp / "phonecache.json"
phone_cache.write_text(json.dumps({
    "SHELL_DEV": {"shell_bind": "ok"},
    "AGENT_DEV": {"shell_bind": "blocked"},
}), encoding="utf-8")
assert cal.resolve_transport({"phone": {"transport": "auto"}}, serial="SHELL_DEV", phone_cache_path=phone_cache) == "shell"
assert cal.resolve_transport({"phone": {"transport": "auto"}}, serial="AGENT_DEV", phone_cache_path=phone_cache) == "agent"
assert cal.resolve_transport({"phone": {"transport": "auto"}}, serial="AGENT_DEV", pref="shell", phone_cache_path=phone_cache) == "shell"

for _ in range(3):
    cal.record_run("Qwen2.5-14B-Instruct-Q4_K_M.gguf", "shell", 4, 665.6, 650.5, path=cache_iso)
cal.record_run("Qwen2.5-14B-Instruct-Q4_K_M.gguf", "agent", 4, 665.6, 800.0, path=cache_iso)

orig_env_mock = os.environ.get("TETHERFLOW_MOCK")
try:
    os.environ["TETHERFLOW_MOCK"] = "2"
    p_shell = fit_advisor.fit_model("models/" + MODEL_NAME, transport="shell", calibration_path=cache_iso)
    p_agent = fit_advisor.fit_model("models/" + MODEL_NAME, transport="agent", calibration_path=cache_iso)
    assert p_shell.calibration["transport"] == "shell" and p_shell.calibration["applied"] is True
    assert abs(p_shell.calibration["factor"] - 0.9773) < 1e-4
    assert p_agent.calibration["transport"] == "agent" and p_agent.calibration["applied"] is False
    assert p_agent.calibration["factor"] == 1.0
finally:
    if orig_env_mock is None:
        os.environ.pop("TETHERFLOW_MOCK", None)
    else:
        os.environ["TETHERFLOW_MOCK"] = orig_env_mock
ok("shell/agent isolation across fit_model & resolve_transport")


# 6. CLI integration: dry-run/status/doctor show applied factor, proof gate & raw recording intact.
def t_cli_integration():
    cli_tmp = Path(tempfile.mkdtemp())
    model_file = cli_tmp / MODEL_NAME
    model_file.write_bytes(b"GGUF" + b"\0" * (48 * 1024 * 1024))
    exe_file = cli_tmp / "llama.cpp" / pm.llama_server_exe()
    exe_file.parent.mkdir(parents=True, exist_ok=True)
    exe_file.write_text("", encoding="utf-8")

    orig_cal_path = cal.DEFAULT_PATH
    orig_phone_cache = cal.PHONE_CACHE_PATH
    orig_state = pm.STATE_FILE
    orig_run_root = pm.RUN_ROOT
    orig_repo = cli.REPO_ROOT
    orig_res_model = cli.resolve_model
    orig_first_model = cli.first_model
    orig_cfg = cli._config
    orig_int = cli.model_integrity
    orig_free = adb.phone_free_gb
    orig_fit = cli.fit_model
    try:
        cal.DEFAULT_PATH = cli_tmp / "calibration.json"
        cal.PHONE_CACHE_PATH = cli_tmp / "phonecache.json"
        pm.STATE_FILE = cli_tmp / "state.json"
        pm.RUN_ROOT = cli_tmp / "logs"
        cli.REPO_ROOT = cli_tmp
        cli.resolve_model = lambda _m: model_file
        cli.first_model = lambda: model_file
        cli._config = lambda: {
            "planner": {"context_length": 2048, "max_phone_share_pct": 50, "gpu_headroom_gb": 1.0},
            "ports": {"llama_server": 18990, "rpc_server": 18991, "backend": 8000},
            "phone": {"transport": "auto", "temp_warn_c": 45, "temp_max_c": 50,
                      "remote_path": "/data/local/tmp/rpc-server", "rpc_binary_name": "rpc-server"},
            "paths": {"android_bin_dir": "llama-android/llama-b12887", "models_dir": str(cli_tmp)},
            "spec": {"enabled": False, "device": "CUDA0", "n_max": 2, "reserve_vram_gb": 0.0},
            "transport": {"adb_path": "platform-tools/adb.exe"},
        }
        cli.model_integrity = lambda _p: (True, "ok")
        adb.phone_free_gb = lambda _cfg: 4.5

        lap, ph, gp = fit_advisor._mock_devices()
        mock_info = _synth_info(layers=48, per_layer_gb=0.1625, overhead_gb=0.7)
        mock_info["path"] = str(model_file)
        cli.fit_model = lambda mp, ctx=2048, cpu_only=False, reserve_vram_gb=0.0, transport=None: plan_split(
            mock_info, lap, ph, gp, cli._config(), ctx=ctx, reserve_vram_gb=reserve_vram_gb,
            calibration=cal.calibration_status(
                Path(mp).name, cal.resolve_transport(cli._config(), pref=transport)
            ),
        )

        # Seed 3 real-ratio shell runs (0.9773) and 1 agent run (insufficient).
        for _ in range(3):
            cal.record_run(MODEL_NAME, "shell", 4, 665.6, 650.5)
        cal.record_run(MODEL_NAME, "agent", 4, 665.6, 617.5)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            dr = cli._do_up(argparse.Namespace(
                model=MODEL_NAME, cpu_only=False, force_split=True, no_phone=False,
                dry_run=True, tensor_split=None, spec=False, phone_transport="auto"))
        out = buf.getvalue()
        assert "applied 0.9773x" in out and "[shell]" in out
        assert "1/3 runs" in out and "[agent]" in out
        assert dr["calibration"]["shell"]["applied"] is True
        assert dr["calibration"]["agent"]["applied"] is False

        # Live split _do_up: verify proof gate STILL enforces raw >=50% threshold (not scaled),
        # and successful run records raw predicted_mb (4.0 MB on test file) + logs active factor.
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
            cli._phone_setup_worker = lambda _cfg, out_d, _pref: out_d.update({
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
            cli._spawn_watchdog = lambda _c, _r, _o=None: 8888

            # Proof gate unchanged: expects >= 50% of 4096 KB (= 2048 KB), fails at 1500 KB even when calibrated.
            adb.phone_proof_rss_kb = lambda _cfg, _tr: 1500
            try:
                cli._do_up(argparse.Namespace(
                    model=MODEL_NAME, cpu_only=False, force_split=True, no_phone=False,
                    dry_run=False, tensor_split=None, spec=False, phone_transport="shell"))
                raise AssertionError("proof gate should have raised TF-ORCH-016")
            except cli.TFError as e:
                assert e.code == "TF-ORCH-016", e

            # Passing proof succeeds and records sample #4; status + doctor display applied 0.9773x.
            adb.phone_proof_rss_kb = lambda _cfg, _tr: 4096
            res = cli._do_up(argparse.Namespace(
                model=MODEL_NAME, cpu_only=False, force_split=True, no_phone=False,
                dry_run=False, tensor_split=None, spec=False, phone_transport="shell"))
            assert res["status"] == "ready"
            assert cal.calibration_status(MODEL_NAME, "shell")["samples"] == 4

            cli.pm.pid_alive = lambda pid: pid == 7777
            cli._healthy = lambda _p: True
            adb.device_present = lambda _cfg: False
            adb.MOCK = True

            buf_st = io.StringIO()
            with contextlib.redirect_stdout(buf_st):
                st_dict = cli.do_status(None)
            assert st_dict["calibration"]["active"]["applied"] is True
            assert "applied 0.9773x" in buf_st.getvalue()

            buf_doc = io.StringIO()
            with contextlib.redirect_stdout(buf_doc):
                doc = cli.do_doctor(argparse.Namespace(model=MODEL_NAME))
            assert doc["total"] == 12 and len(doc["checks"]) == 12
            assert doc["calibration"]["by_transport"]["shell"]["applied"] is True
            assert "applied 0.9773x" in buf_doc.getvalue()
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
        cal.PHONE_CACHE_PATH = orig_phone_cache
        pm.STATE_FILE = orig_state
        pm.RUN_ROOT = orig_run_root
        cli.REPO_ROOT = orig_repo
        cli.resolve_model = orig_res_model
        cli.first_model = orig_first_model
        cli._config = orig_cfg
        cli.model_integrity = orig_int
        adb.phone_free_gb = orig_free
        cli.fit_model = orig_fit


t_cli_integration()
ok("CLI (--dry-run/status/doctor show applied factor, proof gate unchanged)")

print("test_calibration: ALL " + str(checks) + " PASS")
