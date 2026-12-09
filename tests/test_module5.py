"""Module 5 full test: all backend endpoints via TestClient, mock mode.
Run from the repo root with the venv active. Plain script (not pytest).
14 checks. Needs httpx (pip install httpx).
Mock modes (P1-7):
- TETHERFLOW_MOCK=2 (default): fast mock. do_up returns a canned ready
  dict right after the fit gate, no server is started, so the whole
  suite runs in seconds.
- TETHERFLOW_MOCK=1: the mock start (check 7) still starts a real
  laptop-only llama-server and loads the 3B model, so it takes ~30-60s.
  Poll up to 120s. Run it this way once in a while to prove the real
  start still works: $env:TETHERFLOW_MOCK="1"; python tests/test_module5.py
Doctor runs BEFORE the start (check 6): its ports check needs 8080/50052
free, so it must run while the stack is down.
"""
import os
# P1-7: default to the fast mock ("2") unless the caller already set
# a mode (e.g. "1" for the real-start verification run). Use `or`
# (not .get's default) because the shell var can linger as an empty
# string after `$env:TETHERFLOW_MOCK=""`, and "" is not a valid mode.
_MOCK_MODE = os.environ.get("TETHERFLOW_MOCK") or "2"
os.environ["TETHERFLOW_MOCK"] = _MOCK_MODE

import sys
import time
sys.path.insert(0, ".")

from fastapi.testclient import TestClient
from backend.app import app
from contracts.models import DeviceStatus, Metrics

client = TestClient(app)


def poll_job_ready(timeout_s=120):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        st = client.get("/api/status").json()
        job = st.get("job")
        if job and job.get("status") == "failed":
            raise AssertionError("job FAILED: " + str(job.get("error")))
        if job and job.get("status") == "ready":
            return job
        time.sleep(0.5)
    st = client.get("/api/status").json()
    raise AssertionError("job did not finish in " + str(timeout_s) + "s: " + str(st.get("job")))


# 0. ensure clean state (stop is idempotent; ignore its body here)
client.post("/api/stop")

# 1. health
r = client.get("/api/health")
assert r.status_code == 200, r.text
assert r.json()["status"] == "ok", r.json()
print("1. health: PASS")

# 2. status down
r = client.get("/api/status")
assert r.status_code == 200, r.text
assert r.json()["status"] == "down", r.json()
assert "job" in r.json(), r.json()
print("2. status down: PASS")

# 3. devices (mock: 2 devices, validate shape)
r = client.get("/api/devices")
assert r.status_code == 200, r.text
devs = r.json()
assert isinstance(devs, list) and len(devs) == 2, devs
assert devs[0]["type"] == "laptop" and devs[1]["type"] == "phone", devs
assert all("device_id" in d and "total_ram_gb" in d for d in devs), devs
print("3. devices: PASS (2 mock devices)")

# 4. fit 3B
r = client.get("/api/fit", params={"model": "3B"})
assert r.status_code == 200, r.text
plan = r.json()
assert plan["total_layers"] == 36 and "fit" in plan and "assignments" in plan, plan
print("4. fit 3B: PASS (fit=" + plan["fit"] + ", 36 layers)")

# 5. plan POST
r = client.post("/api/plan", json={"model": "3B"})
assert r.status_code == 200, r.text
assert "fit" in r.json(), r.json()
print("5. plan POST: PASS")

# 6. doctor (real checks; needs the phone connected for 10/10).
# Runs BEFORE the start: its ports check needs 8080/50052 free.
r = client.get("/api/doctor")
assert r.status_code == 200, r.text
d = r.json()
assert d["total"] == 10 and d["passed"] == 10, d
print("6. doctor: PASS (10/10)")

# 7. start -> 202, poll ready, second start -> 409
r = client.post("/api/start", json={"model": "3B"})
assert r.status_code == 202, (r.status_code, r.text)
job_id = r.json()["job_id"]
r2 = client.post("/api/start", json={"model": "3B"})
assert r2.status_code == 409 and r2.json()["error"] == "TF-API-002", (r2.status_code, r2.text)
job = poll_job_ready()
assert job["job_id"] == job_id and job["status"] == "ready", job
assert job.get("result") and job["result"].get("status") == "ready", job
print("7. start -> ready + second start 409: PASS")

# 8. metrics (mock, validate shape)
r = client.get("/api/metrics")
assert r.status_code == 200, r.text
m = r.json()
assert m["mode"] == "mock" and m["tokens_per_sec"] == 4.5, m
assert "per_device" in m and "status" in m, m
print("8. metrics: PASS (mock, 4.5 tok/s)")

# 9. chat mock
r = client.post("/api/chat", json={"message": "What is the capital of France?"})
assert r.status_code == 200, (r.status_code, r.text)
assert "[mock]" in r.json().get("reply", ""), r.json()
print("9. chat mock: PASS")

# 10. free-ram dry-run only (never closes anything)
r = client.post("/api/free-ram", json={"dry_run": True})
assert r.status_code == 200, (r.status_code, r.text)
assert r.json().get("closed") is False and r.json().get("dry_run") is True, r.json()
print("10. free-ram dry-run: PASS")

# 11. stop -> down
r = client.post("/api/stop")
assert r.status_code == 200, (r.status_code, r.text)
assert r.json().get("status") == "down", r.json()
print("11. stop: PASS (down)")

# 12. chat when down (mock off) -> 503 TF-API-001
os.environ["TETHERFLOW_MOCK"] = ""
r = client.post("/api/chat", json={"message": "hi"})
assert r.status_code == 503, (r.status_code, r.text)
assert r.json().get("error") in ("TF-API-001", "TF-API-005"), r.json()
print("12. chat when down: PASS (503 " + r.json()["error"] + ")")
os.environ["TETHERFLOW_MOCK"] = _MOCK_MODE

# 13. bad body -> 422
r = client.post("/api/chat", json={})
assert r.status_code == 422, (r.status_code, r.text)
print("13. bad body: PASS (422)")

# 14. every response validates against the contracts
devs = client.get("/api/devices").json()
for d in devs:
    DeviceStatus.model_validate(d)
m = client.get("/api/metrics").json()
Metrics.model_validate(m)
print("14. contract validation: PASS (DeviceStatus + Metrics parse)")

print("test_module5: ALL 14 PASS")
