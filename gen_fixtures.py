import json
from pathlib import Path
from mock.mock_devices import get_mock_devices, get_mock_split_plan, get_mock_metrics

out = Path("tests/fixtures")
out.mkdir(parents=True, exist_ok=True)
laptop, phone = get_mock_devices()
plan = get_mock_split_plan()
metrics = get_mock_metrics()

def write(name, obj):
    p = out / name
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2)
    print(f"wrote {p}")

write("device_status_laptop_valid.json", laptop.model_dump())
write("device_status_phone_valid.json", phone.model_dump())
write("split_plan_valid.json", plan.model_dump())
write("metrics_valid.json", metrics.model_dump())
bad = laptop.model_dump()
del bad["free_ram_gb"]
write("device_status_invalid.json", bad)
print("PASS: fixtures generated")
