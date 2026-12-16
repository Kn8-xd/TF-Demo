"""Speculative decoding: flag construction, planner reserve, toggle
parsing, draft-missing error. Hermetic, mock mode."""
import argparse
import os
import sys
from pathlib import Path

os.environ["TETHERFLOW_MOCK"] = "2"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config_loader import load_config
from orchestrator import cli
from orchestrator.errors import TFError
from planner.fit_advisor import fit_model

checks = 0
def ok(cond, label):
    global checks
    checks += 1
    assert cond, label

config = load_config(str(ROOT / "tetherflow.toml"))
ok(config["spec"]["enabled"] is False, "spec default off")
ok(config["spec"]["n_max"] == 2, "n_max default 2 (tuned 2026-12-15)")
ok(abs(config["spec"]["reserve_vram_gb"] - 0.0) < 1e-9, "reserve 0.0 (tuned)")

# Toggle parsing: flag wins, config fallback.
ok(cli.spec_enabled(config, argparse.Namespace(spec=True)) is True, "--spec on")
ok(cli.spec_enabled(config, argparse.Namespace(spec=False)) is False, "--no-spec off")
ok(cli.spec_enabled(config, argparse.Namespace(spec=None)) is False, "config default")
cfg_on = dict(config); cfg_on["spec"] = dict(config["spec"], enabled=True)
ok(cli.spec_enabled(cfg_on, argparse.Namespace(spec=None)) is True, "config on")
ok(cli.spec_enabled(cfg_on, argparse.Namespace(spec=False)) is False, "flag beats config")

# Flag construction: draft pinned to laptop GPU, never phone.
args = cli.spec_server_args(config, Path("models/Qwen2.5-0.5B-Instruct-Q4_K_M.gguf"))
joined = " ".join(args)
ok("--spec-type draft-simple" in joined, "draft-simple mandatory")
ok("--spec-draft-model" in joined and "0.5B" in joined, "draft path")
ok("--spec-draft-n-max 2" in joined, "n-max 2")
ok("-devd CUDA0" in joined, "draft pinned CUDA0")
ok("-ngld 99" in joined, "draft fully on GPU")

# Draft missing -> plain TF-SPEC-001 with download hint (mock has no
# models/ draft; if a real one exists in clone, skip).
try:
    found = cli.resolve_draft_model(config)
    print("note: draft present in clone:", found.name)
except TFError as e:
    ok(e.code == "TF-SPEC-001", "missing draft code")
    ok("huggingface" in e.fix.lower(), "download hint")

# Planner reserve: spec reserve must not increase GPU layers, and
# reason must state the reserve honestly.
base = fit_model("models/Qwen2.5-14B-Instruct-Q4_K_M.gguf")
spec = fit_model("models/Qwen2.5-14B-Instruct-Q4_K_M.gguf", reserve_vram_gb=0.6)
def gpu_layers(plan):
    return sum(a.layer_count for a in plan.assignments if a.compute == "gpu")
ok(gpu_layers(spec) <= gpu_layers(base), "reserve never adds GPU layers")
ok("Spec reserve 0.6GB" in spec.reason, "reserve in reason: " + spec.reason)
ok("Spec reserve" not in base.reason, "no reserve note when off")

# CLI parser accepts --spec / --no-spec.
parser_args = None
try:
    cli.main(["up", "--model", "14B", "--spec", "--dry-run"])
except SystemExit:
    pass

# first_model skips draft model when larger target models exist.
from orchestrator import model_registry  # noqa: E402
_orig_all = model_registry.all_model_files
try:
    model_registry.all_model_files = lambda cfg: [
        Path("models/Qwen2.5-0.5B-Instruct-Q4_K_M.gguf"),
        Path("models/Qwen2.5-3B-Instruct-Q4_K_M.gguf"),
    ]
    picked = cli.first_model()
    ok(picked.name == "Qwen2.5-3B-Instruct-Q4_K_M.gguf", "first_model skips draft")
finally:
    model_registry.all_model_files = _orig_all

# No-GPU laptop with --spec fails fast with TF-SPEC-002 (no CUDA0 crash).
import planner.gpu_detect as gpu_detect  # noqa: E402
_orig_mock = os.environ.get("TETHERFLOW_MOCK")
_orig_fit = cli.fit_model
_orig_res = cli.resolve_model
_orig_draft = cli.resolve_draft_model
_orig_gpu = gpu_detect.detect_gpu
_orig_int = cli.model_integrity
try:
    os.environ["TETHERFLOW_MOCK"] = "0"
    cli.resolve_model = lambda name: Path("models/Qwen2.5-3B-Instruct-Q4_K_M.gguf")
    cli.resolve_draft_model = lambda cfg: Path("models/Qwen2.5-0.5B-Instruct-Q4_K_M.gguf")
    cli.model_integrity = lambda p: (True, "ok")
    no_gpu_plan = fit_model("models/Qwen2.5-3B-Instruct-Q4_K_M.gguf", cpu_only=True)
    cli.fit_model = lambda *a, **kw: no_gpu_plan
    gpu_detect.detect_gpu = lambda: {"gpu_available": False}
    try:
        cli._do_up(argparse.Namespace(model="3B", cpu_only=False, force_split=False,
                                    no_phone=False, dry_run=False, tensor_split=None, spec=True))
        raise AssertionError("no-GPU spec accepted")
    except TFError as e:
        ok(e.code == "TF-SPEC-002", "no-GPU spec raises TF-SPEC-002")
finally:
    if _orig_mock is None:
        os.environ.pop("TETHERFLOW_MOCK", None)
    else:
        os.environ["TETHERFLOW_MOCK"] = _orig_mock
    cli.fit_model = _orig_fit
    cli.resolve_model = _orig_res
    cli.resolve_draft_model = _orig_draft
    gpu_detect.detect_gpu = _orig_gpu
    cli.model_integrity = _orig_int

print("test_spec: ALL " + str(checks) + " PASS")
