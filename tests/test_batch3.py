"""Batch 3 regression tests (hermetic: ADB dedup, multi-phone, backend port/cap, keep-alive SSE, watchdog reasons)."""
import http.server
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
import types

os.environ["TETHERFLOW_MOCK"] = "2"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
import backend.app as app_mod  # noqa: E402
import backend.chat as chat_mod  # noqa: E402
from orchestrator import adb, cli, process_manager as pm, watchdog  # noqa: E402
from planner import device_probe  # noqa: E402

checks = 0


def ok(label):
    global checks
    checks += 1
    print(str(checks) + ". " + label + ": PASS")


# 1. _phone_setup (auto) reads adb.agent_status ONCE (not twice when incompatible/not running).
orig_as = adb.agent_status
orig_ps = adb.phone_serial
orig_ap = adb.agent_stop
orig_try = cli._try_shell
orig_pc = cli._phone_cache_load
try:
    calls = {"agent_status": 0, "agent_stop": 0}
    def fake_as(_c):
        calls["agent_status"] += 1
        return {"state": "running", "port": 18080, "ggml_build": "b9999"}
    adb.agent_status = fake_as
    adb.phone_serial = lambda _c: "S123"
    adb.agent_stop = lambda _c: calls.__setitem__("agent_stop", calls["agent_stop"] + 1)
    cli._phone_cache_load = lambda: {}
    cli._try_shell = lambda _c, _s: ({"rpc_pid": "99", "phone_transport": "shell",
                                      "agent_host": None, "agent_pid": None, "reused": False}, False, None)
    res = cli._phone_setup({"ports": {"rpc_server": 18080}}, transport_pref="auto")
    assert res["phone_transport"] == "shell"
    assert calls["agent_status"] == 1, calls
    assert calls["agent_stop"] == 1, calls
finally:
    adb.agent_status = orig_as
    adb.phone_serial = orig_ps
    adb.agent_stop = orig_ap
    cli._try_shell = orig_try
    cli._phone_cache_load = orig_pc
ok("_phone_setup auto reads agent_status once and stops incompatible agent cleanly")


# 2. device_probe.probe_phone checks adb exit code and warns when multiple phones are attached.
tmp_pc = Path(tempfile.mkdtemp()) / "pc.json"
orig_cp = device_probe._cache_path
orig_run = device_probe.subprocess.run
try:
    device_probe._cache_path = lambda: tmp_pc
    # Non-zero `adb devices` exit raises explicit error instead of "No device found".
    device_probe.subprocess.run = lambda *_a, **_kw: types.SimpleNamespace(returncode=1, stdout="", stderr="adb daemon error")
    try:
        device_probe.probe_phone({"devices": {"phone_headroom_gb": 1.0}, "transport": {"adb_path": "adb.exe"}, "phone": {"serial": ""}})
        raise AssertionError("expected TF-ADB-001 on non-zero adb devices")
    except RuntimeError as e:
        assert "adb devices failed" in str(e), e

    # Two ready devices + unpinned serial emits clear multi-phone warning.
    def fake_multi(cmd, **_kw):
        if cmd[-1] == "devices":
            return types.SimpleNamespace(returncode=0, stdout="List of devices attached\nDEV1\tdevice\nDEV2\tdevice\n", stderr="")
        out = "\n".join([
            "MemTotal:        8000000 kB", "MemAvailable:    4500000 kB",
            "__TF_MODEL__", "PhoneOne", "__TF_ANDROID__", "15",
            "__TF_CORES__", "8", "__TF_HW__", "qcom",
            "__TF_BATT__", "temperature: 300", "level: 80", "status: 2",
        ])
        return types.SimpleNamespace(returncode=0, stdout=out, stderr="")
    device_probe.subprocess.run = fake_multi
    st = device_probe.probe_phone({"devices": {"phone_headroom_gb": 1.0}, "transport": {"adb_path": "adb.exe"}, "phone": {"serial": ""}})
    assert any("Multiple phones attached (2)" in w for w in st.warnings), st.warnings
finally:
    device_probe._cache_path = orig_cp
    device_probe.subprocess.run = orig_run
ok("device_probe checks adb devices exit code and warns on multiple phones")


# 3. [ports] backend wires Origin guard + start.bat + chunked POST body limit (413 TF-API-009).
client = TestClient(app_mod.app, raise_server_exceptions=False)
orig_cfg_fn = app_mod._config
try:
    app_mod._config = lambda: {"ports": {"llama_server": 8080, "rpc_server": 18080, "backend": 8005},
                               "planner": {"context_length": 2048}}
    assert client.post("/api/chat/stop", headers={"Origin": "http://127.0.0.1:8005"}).status_code == 200
    r_bad_origin = client.post("/api/chat/stop", headers={"Origin": "http://127.0.0.1:8000"})
    assert r_bad_origin.status_code == 403 and "8005" in r_bad_origin.json()["fix"], r_bad_origin.text
finally:
    app_mod._config = orig_cfg_fn

def _big_chunks():
    for _ in range(10):
        yield b"x" * (64 * 1024)

r_big = client.post("/api/chat", content=_big_chunks())
assert r_big.status_code == 413 and r_big.json()["error"] == "TF-API-009", (r_big.status_code, r_big.text)
assert "TF_PORT" in (ROOT / "start.bat").read_text(encoding="utf-8")
ok("[ports] backend Origin guard, start.bat wiring, and chunked 413 body limit")


# 4. Keep-alive HTTP/1.1 connection reuse + chunked SSE + HTTP 500 + instant cancel_generation().
hang_ev = threading.Event()
release_ev = threading.Event()
srv_stats = {"health": 0, "conn_ids": []}

class _SSEHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        srv_stats["health"] += 1
        srv_stats["conn_ids"].append(id(self.connection))
        body = b'{"status":"ok"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        ln = int(self.headers.get("Content-Length") or "0")
        req = json.loads(self.rfile.read(ln).decode("utf-8"))
        srv_stats["conn_ids"].append(id(self.connection))
        prompt = req["messages"][0]["content"]
        if prompt == "err500":
            body = b'{"error":"boom"}'
            self.send_response(500)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if prompt == "hang":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            hang_ev.set()
            release_ev.wait(timeout=5)
            return
        # Valid chunked SSE stream over the SAME kept-alive TCP socket as /health.
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        chunks = [
            b'data: {"choices":[{"delta":{"content":"Ok"}}]}\n\n',
            b'data: {"usage":{"completion_tokens":1},"timings":{"draft_n":2,"draft_n_accepted":1}}\n\n',
            b'data: [DONE]\n\n',
        ]
        for ch in chunks:
            self.wfile.write((hex(len(ch))[2:] + "\r\n").encode("ascii") + ch + b"\r\n")
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    def log_message(self, *_a):
        pass

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SSEHandler)
srv_port = srv.server_address[1]
t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
t_srv.start()

orig_mock = chat_mod.is_mock
orig_load = pm.load_state
try:
    chat_mod.is_mock = lambda: False
    pm.load_state = lambda: {"status": "up", "model": "14B", "server_port": srv_port}
    # 4a: /health + chunked SSE stream reuse the kept-alive socket cleanly.
    evs = list(chat_mod.chat_stream("hi", 8, 0.0))
    done_evs = [e for e in evs if e.get("done")]
    assert len(done_evs) == 1 and done_evs[0]["tokens"] == 1 and done_evs[0]["draft_n_accepted"] == 1, evs
    assert srv_stats["conn_ids"][0] == srv_stats["conn_ids"][1], srv_stats["conn_ids"]

    # 4b: HTTP 500 surfaces TF-API-005 cleanly.
    try:
        list(chat_mod.chat_stream("err500", 8, 0.0))
        raise AssertionError("expected TF-API-005 on HTTP 500")
    except Exception as e:
        assert "HTTP 500" in str(e), e

    # 4c: /api/chat/stop aborts a hung stream immediately.
    stream_err = []
    def _run_hang():
        try:
            list(chat_mod.chat_stream("hang", 8, 0.0))
        except Exception as e:
            stream_err.append(str(e))
    t_hang = threading.Thread(target=_run_hang, daemon=True)
    t_hang.start()
    assert hang_ev.wait(timeout=3)
    t0 = time.time()
    r_stop = client.post("/api/chat/stop")
    assert r_stop.status_code == 200 and r_stop.json()["stopped"] is True
    t_hang.join(timeout=3)
    dt = time.time() - t0
    assert not t_hang.is_alive() and dt < 2.5, dt
finally:
    release_ev.set()
    chat_mod.close_client()
    chat_mod.is_mock = orig_mock
    pm.load_state = orig_load
    srv.shutdown()
    srv.server_close()
ok("backend keep-alive HTTP/1.1 reuse, chunked SSE, 500 error, and fast /api/chat/stop")


# 5. Watchdog writes specific failure reason ("phone disconnected over USB/ADB") + lock check.
with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    run_dir = tmp / "run_unplug"
    run_dir.mkdir()
    orig_alert = watchdog.ALERT_PATH
    orig_lock = watchdog.LOCK_PATH
    orig_state = pm.STATE_FILE
    orig_cfg = watchdog.load_config
    orig_time = watchdog.time
    orig_pid_alive = pm.pid_alive
    orig_hlth = watchdog._healthy
    orig_rpc = adb.rpc_server_running
    orig_dp = adb.device_present
    try:
        watchdog.ALERT_PATH = tmp / "alert.json"
        watchdog.LOCK_PATH = tmp / "lock"
        pm.STATE_FILE = tmp / "state.json"
        pm.save_state({"status": "up", "mode": "split", "phone_transport": "shell",
                       "llama_pid": 111, "server_port": 18995, "run_dir": str(run_dir)})
        watchdog.load_config = lambda _p: {"ports": {"llama_server": 18995, "rpc_server": 18996}, "phone": {}}
        clock = {"t": 1000.0}
        def _adv_sleep(s):
            clock["t"] += max(0.01, float(s))
        watchdog.time = types.SimpleNamespace(time=lambda: clock["t"], sleep=_adv_sleep, strftime=time.strftime)
        pm.pid_alive = lambda _pid: True
        watchdog._healthy = lambda _p: True
        adb.rpc_server_running = lambda _c: ""
        adb.device_present = lambda _c: False

        # Fresh empty lock blocks recovery cleanly.
        watchdog.LOCK_PATH.write_text("", encoding="utf-8")
        assert watchdog._lock_held() is True
        watchdog.LOCK_PATH.unlink()

        rc = watchdog.main()
        assert rc == 1 and watchdog.ALERT_PATH.exists()
        alert = json.loads(watchdog.ALERT_PATH.read_text(encoding="utf-8"))
        assert "phone disconnected over USB/ADB" in alert["message"], alert
    finally:
        watchdog.ALERT_PATH = orig_alert
        watchdog.LOCK_PATH = orig_lock
        pm.STATE_FILE = orig_state
        watchdog.load_config = orig_cfg
        watchdog.time = orig_time
        pm.pid_alive = orig_pid_alive
        watchdog._healthy = orig_hlth
        adb.rpc_server_running = orig_rpc
        adb.device_present = orig_dp
ok("watchdog records specific failure reason on unplug and fresh empty lock")

print("test_batch3: ALL " + str(checks) + " PASS")
