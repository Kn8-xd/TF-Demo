import json
from contracts.models import DeviceStatus, SplitPlan, Metrics

ok = True
for name, model in [
    ("device_status", DeviceStatus),
    ("split_plan", SplitPlan),
    ("metrics", Metrics),
]:
    expected = model.model_json_schema()
    path = f"contracts/{name}.schema.json"
    with open(path, encoding="utf-8") as f:
        actual = json.load(f)
    if expected == actual:
        print(f"{name}: in sync")
    else:
        print(f"{name}: OUT OF SYNC - run python gen_schemas.py")
        ok = False

if ok:
    print("PASS: schemas in sync")
else:
    raise SystemExit("FAIL: schemas out of sync")
