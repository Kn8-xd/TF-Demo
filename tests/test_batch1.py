"""Batch 1 regression tests (hermetic, no phone or llama-server required)."""
import http.client
import json
import os
import sys
import tempfile
import threading
import time as real_time
from pathlib import Path

os.environ["TETHERFLOW_MOCK"] = "2"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config_loader import load_config  # noqa: E402
from contracts.models import DeviceStatus  # noqa: E402
from orchestrator import adb, cli, process_manager as pm, watchdog  # noqa: E402
from orchestrator.errors import TFError  # noqa: E402
from orchestrator.transport import AdbForward  # noqa: E402
from planner import calibration as cal  # noqa: E402
from planner.split import plan_split  # noqa: E402

checks = 0


def ok(label):
    global checks
    checks += 1
    print(str(checks) + ". " + label + ": PASS")


# 1. Calibration resolves blocked-shell phone using the same .tetherflow-phone-cache.json path as cli.
assert cal.PHONE_CACHE_PATH == cli.PHONE_CACHE_PATH, (cal.PHONE_CACHE_PATH, cli.PHONE_CACHE_PATH)
tmp = Path(tempfile.mkdtemp())
pc_path = tmp / "pc.json"
orig_cal_pc = cal.PHONE_CACHE_PATH
try:
    cal.PHONE_CACHE_PATH = pc_path
    cli._phone_cache_update("AGENT123", path=pc_path, shell_bind="blocked")
    assert cal.resolve_transport({"phone": {"transport": "auto"}}, serial="AGENT123") == "agent"
finally:
    cal.PHONE_CACHE_PATH = orig_cal_pc
ok("calibration PHONE_CACHE_PATH aligned with cli phone transport cache")


# 2. Planner split accounts for overhead_gb when gpu_layers == 0 (8GB no-GPU safety).
def _dev(dev_id, dtype, usable):
    return DeviceStatus(
        device_id=dev_id, type=dtype, model="m", os="o",
        total_ram_gb=16.0, free_ram_gb=usable + 1.0, usable_ram_gb=usable,
        cpu="cpu", cpu_cores=8, connection="connected", transport="adb",
        last_seen_unix=1700000000, warnings=[],
    )

info_14b_like = {
    "path": "models/fake-14b.gguf",
    "file_size_gb": 8.0, "file_size_bytes": 8 * 1024 ** 3,
    "architecture": "qwen2", "block_count": 20,
    "embedding_length": 4096, "context_length": 32768,
    "feed_forward_length": 11008, "head_count": 32, "head_count_kv": 8,
    "per_layer_gb": [0.35] * 20, "overhead_gb": 1.0, "per_layer_source": "tensors",
}
cfg = {"planner": {"context_length": 2048, "max_phone_share_pct": 50, "gpu_headroom_gb": 1.0}}
# Total layers = 7.0 GB, overhead = 1.0 GB, ctx ~ 0.17 GB -> needs ~8.17 GB CPU RAM.
# With 7.5 GB usable laptop and 0 GPU, must NOT claim fits_laptop!
plan_nogpu = plan_split(info_14b_like, _dev("laptop", "laptop", 7.5), None, {"gpu_available": False}, cfg, ctx=2048)
assert plan_nogpu.fit == "does_not_fit", plan_nogpu
ok("CPU-only split accounts for overhead_gb when gpu_layers == 0")


# 3. Selective Android binary push keeps only libggml*.so + start-rpc.sh checks -c syntax.
with tempfile.TemporaryDirectory() as bd:
    bdir = Path(bd)
    (bdir / "ggml-rpc-server").write_bytes(b"elf")
    (bdir / "libggml.so").write_bytes(b"1")
    (bdir / "libggml-base.so").write_bytes(b"2")
    (bdir / "libggml-rpc.so").write_bytes(b"3")
    (bdir / "libllama-common.so").write_bytes(b"unused")
    (bdir / "libmtmd.so").write_bytes(b"unused")
    cfg_bin = {"paths": {"android_bin_dir": str(bdir)}, "phone": {"rpc_binary_name": "rpc-server"}}
    _d, bin_p, lib_list = cli._local_android_binaries(cfg_bin)
    names = [p.name for p in lib_list]
    assert names == ["libggml-base.so", "libggml-rpc.so", "libggml.so"], names
sh_text = (ROOT / "orchestrator" / "start-rpc.sh").read_text(encoding="utf-8")
assert "LLAMA_CACHE" in sh_text and 'CACHE_ARG="-c"' in sh_text
ok("selective libggml*.so push + start-rpc.sh cache flag")


# 4. AdbForward.is_live() validates both local and remote port; ensure() replaces wrong remote.
orig_fl = adb.forward_list
orig_fr = adb.forward_remove
orig_fa = adb.forward_add
try:
    state = {"forwards": [("tcp:18080", "tcp:50052")], "removed": 0, "added": 0}
    adb.forward_list = lambda _c: list(state["forwards"])
    adb.forward_remove = lambda _c, p: (state.__setitem__("removed", state["removed"] + 1),
                                        state["forwards"].clear())
    adb.forward_add = lambda _c, p: (state.__setitem__("added", state["added"] + 1),
                                     state["forwards"].append(("tcp:" + str(p), "tcp:" + str(p))))
    fwd = AdbForward({}, 18080)
    assert fwd.is_live() is False
    assert fwd.ensure() == "created"
    assert state["removed"] == 1 and state["added"] == 1 and fwd.is_live() is True
finally:
    adb.forward_list = orig_fl
    adb.forward_remove = orig_fr
    adb.forward_add = orig_fa
ok("AdbForward validates remote port and replaces stale forward")


# 5. Watchdog clock-skew protection: stale timestamp + valid seq on 1st poll seeds seq cleanly.
orig_as = adb.agent_status
try:
    skewed = int(real_time.time() * 1000) - 120000
    adb.agent_status = lambda _c: {"state": "running", "port": 18080, "heartbeat_seq": 5, "updated_at_ms": skewed}
    is_ok, seq = watchdog._agent_ok({}, 18080, None)
    assert is_ok is True and seq == 5
    # Same seq still stale on 2nd poll -> fails cleanly.
    is_ok2, seq2 = watchdog._agent_ok({}, 18080, seq)
    assert is_ok2 is False and seq2 == 5
    # Advanced seq on 2nd poll -> stays healthy despite clock skew.
    adb.agent_status = lambda _c: {"state": "running", "port": 18080, "heartbeat_seq": 6, "updated_at_ms": skewed}
    is_ok3, seq3 = watchdog._agent_ok({}, 18080, seq)
    assert is_ok3 is True and seq3 == 6
finally:
    adb.agent_status = orig_as
ok("watchdog agent clock-skew first-poll guard")


# 6. Loopback proxy bypass works even when HTTP_PROXY points at a dead port.
class _Handler:
    pass
import http.server  # noqa: E402
class _HealthHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"status":"ok"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *_a):
        pass

srv = http.server.HTTPServer(("127.0.0.1", 0), _HealthHandler)
port = srv.server_address[1]
t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
t_srv.start()
orig_proxy = os.environ.get("HTTP_PROXY")
orig_lower = os.environ.get("http_proxy")
try:
    os.environ["HTTP_PROXY"] = "http://127.0.0.1:9"
    os.environ["http_proxy"] = "http://127.0.0.1:9"
    assert cli._healthy(port) is True
finally:
    srv.shutdown()
    srv.server_close()
    for k, old in (("HTTP_PROXY", orig_proxy), ("http_proxy", orig_lower)):
        if old is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = old
ok("loopback _healthy bypasses broken HTTP_PROXY")


# 7. Backend: concurrent /api/chat/stream returns HTTP 409 TF-API-008 + 409 mapping + completion_tokens.
from fastapi.testclient import TestClient  # noqa: E402
import backend.app as app_mod  # noqa: E402
import backend.chat as chat_mod  # noqa: E402

client = TestClient(app_mod.app, raise_server_exceptions=False)
st_409, b_409 = app_mod._tf_error_response(TFError("TF-ORCH-017", "mismatch", "down"))
assert st_409 == 409 and b_409["error"] == "TF-ORCH-017"
orig_mock = chat_mod.is_mock
try:
    chat_mod.is_mock = lambda: False
    chat_mod._gen_lock.acquire()
    r_busy = client.post("/api/chat/stream", json={"message": "hi"})
    assert r_busy.status_code == 409 and r_busy.json()["error"] == "TF-API-008", (r_busy.status_code, r_busy.text)
finally:
    if chat_mod._gen_lock.locked():
        chat_mod._gen_lock.release()
    chat_mod.is_mock = orig_mock

# Stream parser reports completion_tokens (not prompt+completion) and draft stats.
orig_stack = chat_mod._stack_model
orig_open = chat_mod._urlopen_local
class _FakeResp:
    def __init__(self, lines):
        self._lines = lines
    def __enter__(self):
        return iter(self._lines)
    def __exit__(self, *_a):
        return False

try:
    chat_mod.is_mock = lambda: False
    chat_mod._stack_model = lambda: "14B"
    chat_mod._urlopen_local = lambda _req, timeout=120: _FakeResp([
        b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n',
        b'data: {"usage":{"prompt_tokens":50,"completion_tokens":3,"total_tokens":53},"timings":{"draft_n":10,"draft_n_accepted":7}}\n',
        b'data: [DONE]\n',
    ])
    events = list(chat_mod._chat_stream_locked("hi", 16, 0.0, None))
    done_ev = [e for e in events if e.get("done")][0]
    assert done_ev["tokens"] == 3 and done_ev["draft_n"] == 10 and done_ev["draft_n_accepted"] == 7, done_ev
finally:
    chat_mod.is_mock = orig_mock
    chat_mod._stack_model = orig_stack
    chat_mod._urlopen_local = orig_open
ok("backend 409 TF-API-008 stream lock + completion_tokens + draft stats")


# 8. Config validation rejects bools, NaN, and missing ports.
base_toml = (ROOT / "tetherflow.toml").read_text(encoding="utf-8")
for label, needle, repl in [
    ("bool headroom", "laptop_headroom_gb = 1.5", "laptop_headroom_gb = true"),
    ("nan p_min", "p_min = 0.0", "p_min = nan"),
    ("bad rpc_cache", "rpc_cache = true", 'rpc_cache = "yes"'),
    ("missing rpc_server", "rpc_server = 18080\n", ""),
]:
    p_cfg = tmp / "bad.toml"
    p_cfg.write_text(base_toml.replace(needle, repl), encoding="utf-8")
    try:
        load_config(str(p_cfg))
        raise AssertionError(label + " was accepted")
    except ValueError as e:
        assert "TF-CONFIG-001" in str(e), (label, e)
ok("config_loader strict bool/NaN/ports/rpc_cache validation")

print("test_batch1: ALL " + str(checks) + " PASS")
