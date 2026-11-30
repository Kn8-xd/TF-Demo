import json
from contracts.models import DeviceStatus, SplitPlan, Metrics

for name, model in [
    ("device_status", DeviceStatus),
    ("split_plan", SplitPlan),
    ("metrics", Metrics),
]:
    schema = model.model_json_schema()
    path = f"contracts/{name}.schema.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(schema, f, indent=2)
    print(f"wrote {path}")

print("PASS: schemas generated")
