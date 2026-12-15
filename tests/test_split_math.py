"""Execution-split math tests (Batch H): the Batch A semantics that
decide what llama-server actually runs. Pure functions, no hardware."""
import os
import sys
from pathlib import Path

os.environ["TETHERFLOW_MOCK"] = "1"  # phone_free_gb faked, no adb
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from orchestrator.cli import execution_split, model_integrity  # noqa: E402

CONFIG = {"planner": {"max_phone_share_pct": 50}}
MODEL = ROOT / "tetherflow.toml"  # any real file; size only caps forced layers
checks = 0


def ok(label):
    global checks
    checks += 1
    print(str(checks) + ". " + label + ": PASS")


def plan(gpu, cpu, phone):
    assignments = []
    if gpu:
        assignments.append({"device": "laptop", "compute": "gpu", "layer_count": gpu})
    if cpu:
        assignments.append({"device": "laptop", "compute": "cpu", "layer_count": cpu})
    if phone:
        assignments.append({"device": "phone", "compute": "phone", "layer_count": phone})
    return {"assignments": assignments}


# 14B-like: GPU 25 / CPU 11 / phone 12 -> ngl 37, split phone-first.
ph, gp, cp, ngl, split = execution_split(plan(25, 11, 12), 48, MODEL, CONFIG)
assert (ph, gp, cp, ngl) == (12, 25, 11, 37), (ph, gp, cp, ngl)
assert split == ["--tensor-split", "0.324324,0.675676"], split
ok("14B three-way split")

# 3B all-GPU: forced phone layers so the run crosses USB.
ph, gp, cp, ngl, split = execution_split(plan(36, 0, 0), 36, MODEL, CONFIG)
assert ph == 3 and gp == 33 and cp == 0 and ngl == 36, (ph, gp, cp, ngl)
assert split == ["--tensor-split", "0.083333,0.916667"], split
ok("3B forced demo split")

# CPU + phone only (no GPU laptop): split 1,0.
ph, gp, cp, ngl, split = execution_split(plan(0, 20, 10), 30, MODEL, CONFIG)
assert (ph, gp, cp, ngl) == (10, 0, 20, 10)  # ngl = offloaded only
assert split == ["--tensor-split", "1,0"], split
ok("cpu+phone split")

# Layer conservation across shapes.
for gpu, cpu, phone in [(10, 10, 10), (0, 36, 0), (48, 0, 0), (5, 30, 13)]:
    total = gpu + cpu + phone
    ph, gp, cp, ngl, split = execution_split(plan(gpu, cpu, phone), total, MODEL, CONFIG)
    assert ph + gp + cp == total, (gpu, cpu, phone, ph, gp, cp)
    assert ngl == gp + ph
ok("layer conservation")

# Auto laptop-only: fits-laptop plan with force_split=False keeps
# phone at 0 (native speed); force_split=True forces proof layers.
ph, gp, cp, ngl, split = execution_split(plan(33, 3, 0), 36, MODEL, CONFIG, force_split=False)
assert (ph, gp, cp, ngl) == (0, 33, 3, 33), (ph, gp, cp, ngl)
ph2, gp2, cp2, ngl2, _ = execution_split(plan(33, 3, 0), 36, MODEL, CONFIG, force_split=True)
assert ph2 == 3 and ph2 + gp2 + cp2 == 36, (ph2, gp2, cp2)
ok("auto laptop-only vs force-split")

# Integrity: non-GGUF rejected, missing file rejected.
ok_flag, detail = model_integrity(MODEL)
assert not ok_flag and "GGUF" in detail
ok_flag, _ = model_integrity(ROOT / "nope.gguf")
assert not ok_flag
ok("model integrity rejects bad files")

print("test_split_math: ALL " + str(checks) + " PASS")
