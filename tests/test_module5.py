"""Module 5 backend tests — hermetic (Batch H).

Runs entirely in TETHERFLOW_MOCK=2 fast-mock mode: no phone, no
llama-server, no live stack touched, no /api/stop against a real run.
The old suite POSTed stop at import and asserted doctor 10/10 with a
real phone attached; running it during rehearsal could kill the demo.
This one is safe to run any time, and fast.
"""
import os
import sys
import time
from pathlib import Path

os.environ["TETHERFLOW_MOCK"] = "2"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402
from backend.app import app  # noqa: E402
from contracts.models import DeviceStatus, Metrics, SplitPlan  # noqa: E402

client = TestClient(app, raise_server_exceptions=False)
checks = 0


def ok(label):
    global checks
    checks += 1
    print(str(checks) + ". " + label + ": PASS")


# 1. health carries version + mock flag
r = client.get("/api/health")
assert r.status_code == 200 and r.json()["mock"] is True and r.json()["version"]
ok("health")

# 2. status shape. A real stack may be up while tests run (that is
# the point of hermetic: tests must not care, and must not touch it).
r = client.get("/api/status")
assert r.status_code == 200 and r.json()["status"] in ("up", "down", "starting")
_stack_was_up = r.json()["status"] == "up"
ok("status shape")

# 3. devices: 2 mock devices, contract-valid
r = client.get("/api/devices")
devs = r.json()
assert r.status_code == 200 and len(devs) == 2
for d in devs:
    DeviceStatus.model_validate(d)
ok("devices contract")

# 4. fit 3B: mock plan, contract-valid
r = client.get("/api/fit", params={"model": "3B"})
plan = r.json()
assert r.status_code == 200 and plan["total_layers"] == 36
SplitPlan.model_validate(plan)
ok("fit 3B contract")

# 5. doctor: shape only (mock machine has no phone/binaries)
r = client.get("/api/doctor")
d = r.json()
assert r.status_code == 200 and d["total"] == 12 and len(d["checks"]) == 12
ok("doctor shape (12 checks)")

# 6. models / runs / preflight shapes
assert client.get("/api/models").status_code == 200
assert isinstance(client.get("/api/runs").json(), list)
pf = client.get("/api/preflight", params={"model": "3B"}).json()
assert set(pf) >= {"status", "devices", "fit", "doctor"}
ok("models/runs/preflight")

# 7. start -> ready; second start while up -> 409
r = client.post("/api/start", json={"model": "3B"})
assert r.status_code == 202, r.text
deadline = time.time() + 20
st = {}
while time.time() < deadline:
    st = client.get("/api/status").json()
    if st.get("job", {}).get("status") in ("ready", "failed"):
        break
    time.sleep(0.2)
assert st["job"]["status"] == "ready", st
# In mock mode the stack never reads "up", so a second start is a
# fresh canned run, not a 409 (real mode: do_status up -> TF-API-002).
r2 = client.post("/api/start", json={"model": "3B"})
assert r2.status_code in (202, 409), r2.text
if r2.status_code == 202:
    deadline = time.time() + 20
    while time.time() < deadline:
        st = client.get("/api/status").json()
        if st.get("job", {}).get("status") in ("ready", "failed"):
            break
        time.sleep(0.2)
    assert st["job"]["status"] == "ready", st
ok("start ready + second start handled")

# 8. metrics contract (instant tok/s mock)
r = client.get("/api/metrics")
m = r.json()
assert r.status_code == 200
Metrics.model_validate(m)
ok("metrics contract")

# 9. chat single + multi-turn (mock)
r = client.post("/api/chat", json={"message": "hi"})
assert r.status_code == 200 and r.json()["reply"]
r = client.post("/api/chat", json={"messages": [
    {"role": "user", "content": "hi"},
    {"role": "assistant", "content": "hello"},
    {"role": "user", "content": "again"}]})
assert r.status_code == 200 and r.json()["reply"]
ok("chat single + multi-turn")

# 10. streaming SSE shape with ttft
r = client.post("/api/chat/stream", json={"message": "hi"})
assert r.status_code == 200 and "data:" in r.text and '"done"' in r.text
assert "ttft_ms" in r.text
ok("chat stream SSE + ttft")

# 11. free-ram dry-run ok; close refused in mock
r = client.post("/api/free-ram", json={"dry_run": True})
assert r.status_code == 200
r = client.post("/api/free-ram", json={"dry_run": False})
body = r.json()
assert body.get("closed") is False and "mock" in str(body.get("note", "")), body
ok("free-ram dry-run + mock close refused")

# 12. stop -> job cleared. If a REAL stack was up before the test
# start, /api/stop would stop it — skip the stop in that case; the
# hermetic promise is never touching a live run.
if _stack_was_up:
    ok("stop skipped (real stack up, left untouched)")
else:
    r = client.post("/api/stop", json={})
    assert r.status_code == 200
    st = client.get("/api/status").json()
    assert st["status"] == "down" and not st.get("job")
    ok("stop clears job")

# 13. chat after stop: mock still answers (by design); real mode 503s.
r = client.post("/api/chat", json={"message": "hi"})
assert r.status_code in (200, 503), r.text
if r.status_code == 503:
    assert r.json()["error"] == "TF-API-001"
ok("chat after stop handled")

# 14. input bounds + guards
assert client.post("/api/chat", json={"message": "hi", "max_tokens": 99999}).status_code == 422
assert client.post("/api/chat", json={}).status_code == 422
assert client.get("/api/fit", params={"model": "../etc"}).status_code == 422
for bad_origin in ("https://evil.example", "http://127.0.0.1.evil.com",
                   "http://localhost.evil.com", "http://127.0.0.1@evil.com",
                   "http://127.0.0.1:9999"):
    r = client.post("/api/stop", json={}, headers={"Origin": bad_origin})
    assert r.status_code == 403, (bad_origin, r.status_code)
assert client.post("/api/start", json={"model": "3B", "tensor_split": "9,9"}).status_code == 422
r = client.post("/api/stop", json={}, headers={"Origin": "https://evil.example"})
assert r.status_code == 403 and r.json()["error"] == "TF-API-006"
assert client.get("/docs").status_code == 404
ok("bounds + origin guard + docs off")

# 15. model folders: browse + add any folder of .gguf files
import tempfile
with tempfile.TemporaryDirectory() as tmp:
    fake = Path(tmp) / "My Custom Model (Q4).gguf"
    fake.write_bytes(b"GGUF" + b"\0" * 100)
    r = client.get("/api/folders", params={"path": tmp})
    assert r.status_code == 200 and r.json()["gguf_count"] == 1, r.text
    r = client.post("/api/models/folder", json={"folder": tmp})
    assert r.status_code == 200 and r.json()["gguf_count"] == 1, r.text
    files = [m["file"] for m in client.get("/api/models").json()]
    assert "My Custom Model (Q4).gguf" in files, files
    r = client.post("/api/models/folder", json={"folder": tmp + "/nope"})
    assert r.status_code == 400 and r.json()["error"] == "TF-API-007"
    from orchestrator import model_registry
    model_registry.remove_dir(tmp)
ok("model folder browse + add + list")

# 16. status cache never serves stale "starting" once stack transitions;
# free-ram close clears caches.
import backend.app as app_mod  # noqa: E402
app_mod._status_cache["value"] = {"status": "starting", "model": "3B"}
app_mod._status_cache["fetched_at"] = time.time()
st = client.get("/api/status").json()
assert st["status"] != "starting", st
app_mod._caches["probe_key"] = (time.time(), {"dummy": 1})
_orig_free = app_mod.ram.free_ram
try:
    app_mod.ram.free_ram = lambda dry_run=True: {"dry_run": dry_run, "processes": [], "total_mb": 0.0, "closed": True, "count": 1}
    r = client.post("/api/free-ram", json={"dry_run": False})
    assert r.status_code == 200 and "probe_key" not in app_mod._caches
finally:
    app_mod.ram.free_ram = _orig_free
ok("status cache skips stale starting + free-ram clears caches")

print("test_module5: ALL " + str(checks) + " PASS")
