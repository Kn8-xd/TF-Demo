import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from contracts.models import DeviceStatus, SplitPlan, SplitAssignment, Metrics, PerDeviceMetric
from mock.mock_devices import get_mock_devices, get_mock_devices_chaos
from pydantic import ValidationError
import time

now = int(time.time())

# 1. Mock + chaos both validate
for d in get_mock_devices() + get_mock_devices_chaos():
    assert isinstance(d, DeviceStatus)
    assert d.schema_version == "1.0"
print("1. mock + chaos DeviceStatus: PASS")

# 2. SplitPlan validates
plan = SplitPlan(
    model_name="Qwen2.5-24B-Instruct-Q4_K_M.gguf",
    model_path="models/Qwen2.5-24B-Instruct-Q4_K_M.gguf",
    model_size_gb=14.0,
    total_layers=32,
    hidden_size=5120,
    fit="fits_split",
    assignments=[
        SplitAssignment(device="laptop", device_id="laptop", layer_start=0, layer_end=19, layer_count=20, est_ram_gb=8.75),
        SplitAssignment(device="phone", device_id="RZ8N92ZKWHV", layer_start=20, layer_end=31, layer_count=12, est_ram_gb=5.25),
    ],
    context_gb=0.5,
    total_est_gb=14.5,
    reason="24B needs 14GB, pooled usable is 13.17GB at ctx 2048 - tight, test fit first",
    warnings=["Phone will throttle if temp > 45C"],
    created_at_unix=now,
)
assert sum(a.layer_count for a in plan.assignments) == plan.total_layers
print("2. SplitPlan layers sum to total: PASS")

# 3. Metrics validates
m = Metrics(
    run_id="test-001",
    timestamp_unix=now,
    model_name="Qwen2.5-24B-Instruct-Q4_K_M.gguf",
    mode="mock",
    tokens_per_sec=3.5,
    time_to_first_token_ms=5200,
    total_tokens=42,
    elapsed_ms=12000,
    link_latency_ms=113.9,
    link_type="mock",
    per_device=[
        PerDeviceMetric(device_id="laptop", ram_used_gb=8.75, ram_peak_gb=9.0, temp_c=None, layer_count=20),
        PerDeviceMetric(device_id="RZ8N92ZKWHV", ram_used_gb=5.25, ram_peak_gb=5.4, temp_c=48.5, layer_count=12),
    ],
    status="running",
    error=None,
)
print("3. Metrics: PASS")

# 4. Bad data must fail
try:
    DeviceStatus(device_id="laptop", type="laptop")
    print("4. FAIL: bad data should not validate")
except ValidationError:
    print("4. Bad data correctly rejected: PASS")

print("PASS: Module 1 exit check")

