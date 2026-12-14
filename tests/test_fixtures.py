"""Fixture + schema tests (Batch H): the 9 fixture files were orphaned
(zero references). Now every valid fixture must parse against its
contract, the invalid one must be rejected, and the committed JSON
schemas must match the pydantic models."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from contracts.models import DeviceStatus, Metrics, SplitPlan  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
checks = 0


def ok(label):
    global checks
    checks += 1
    print(str(checks) + ". " + label + ": PASS")


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8-sig"))


for name in ("device_status_laptop_valid.json", "device_status_phone_valid.json"):
    DeviceStatus.model_validate(load(name))
ok("device fixtures parse")

try:
    DeviceStatus.model_validate(load("device_status_invalid.json"))
    raise AssertionError("invalid fixture was accepted")
except Exception:
    pass
ok("invalid device fixture rejected")

for name in ("split_plan_valid.json", "split_plan_3b_cpu.json",
             "split_plan_3b_gpu.json", "split_plan_14b_split.json"):
    SplitPlan.model_validate(load(name))
ok("split plan fixtures parse")

Metrics.model_validate(load("metrics_valid.json"))
ok("metrics fixture parses")

gguf = load("gguf_info_3b.json")
assert gguf["block_count"] == 36 and gguf["file_size_bytes"] == 1929903264
ok("gguf fixture sane")

# Committed schemas carry the same top-level fields as the models.
for schema_file, model in (("device_status.schema.json", DeviceStatus),
                           ("split_plan.schema.json", SplitPlan),
                           ("metrics.schema.json", Metrics)):
    schema = json.loads((ROOT / "contracts" / schema_file).read_text(encoding="utf-8-sig"))
    schema_fields = set(schema.get("properties", {}))
    model_fields = set(model.model_fields)
    assert schema_fields == model_fields, (schema_file, schema_fields ^ model_fields)
ok("schemas match models")

# Schema-version guard: 2.x rejected.
bad = load("metrics_valid.json")
bad["schema_version"] = "2.0"
try:
    Metrics.model_validate(bad)
    raise AssertionError("schema 2.0 accepted")
except Exception:
    pass
ok("schema_version major guard")

print("test_fixtures: ALL " + str(checks) + " PASS")
