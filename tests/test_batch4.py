"""Batch 4 regression tests (hermetic: UI polish/sync, dead code removal, CRLF & state hygiene)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

checks = 0


def ok(label):
    global checks
    checks += 1
    print(str(checks) + ". " + label + ": PASS")


# 1. HTML synced byte-for-byte, Stop button calls /api/chat/stop, heroCanvas throttled, dead CSS/vars removed.
static_html = (ROOT / "backend" / "static" / "index.html").read_text(encoding="utf-8")
front_html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
assert static_html == front_html, "frontend/index.html drifted from backend/static/index.html"
assert "/api/chat/stop" in static_html
assert 'document.querySelector(".overlay.open")' in static_html
for dead in (".fit-dot", ".seg button", "lastMetrics", "pf.phone"):
    assert dead not in static_html, "dead symbol returned: " + dead
ok("dashboard HTML sync, /api/chat/stop wiring, canvas cap, dead symbol cleanup")

# 2. mock/mock_devices retains live helpers and drops dead split_plan/metrics helpers.
from mock import mock_devices  # noqa: E402
assert callable(mock_devices.get_mock_devices) and callable(mock_devices.get_mock_devices_chaos)
assert not hasattr(mock_devices, "get_mock_split_plan")
assert not hasattr(mock_devices, "get_mock_metrics")
ok("mock_devices cleaned of dead helpers")

# 3. start.bat uses Windows CRLF line endings; .tetherflow-model-dirs.json has no stale temp paths.
bat_bytes = (ROOT / "start.bat").read_bytes()
assert b"\r\n" in bat_bytes and b"\n" not in bat_bytes.replace(b"\r\n", b"")
dirs_file = ROOT / ".tetherflow-model-dirs.json"
if dirs_file.exists():
    dirs = json.loads(dirs_file.read_text(encoding="utf-8")).get("dirs", [])
    assert all(Path(d).exists() for d in dirs), dirs
ok("start.bat CRLF line endings + model-dirs clean")

# 4. Chunk (a) orchestrator fixes: first_token handles TimeoutError -> TF-ORCH-009,
# unused socket removed, model_registry.save_dirs uses PID/tid tmp, timeout 1 bind probe.
from orchestrator import adb, cli, model_registry  # noqa: E402
from orchestrator.errors import TFError  # noqa: E402
import inspect, tempfile  # noqa: E402

assert "socket" not in vars(cli)
orig_open = cli._urlopen_local
try:
    cli._urlopen_local = lambda _r, timeout=60: (_ for _ in ()).throw(TimeoutError("slow prefill"))
    try:
        cli.first_token(18999)
        raise AssertionError("expected TF-ORCH-009 on TimeoutError")
    except TFError as e:
        assert e.code == "TF-ORCH-009", e
finally:
    cli._urlopen_local = orig_open

orig_reg = model_registry.REGISTRY_FILE
with tempfile.TemporaryDirectory() as td:
    model_registry.REGISTRY_FILE = Path(td) / "dirs.json"
    try:
        model_registry.save_dirs([td])
        assert json.loads(model_registry.REGISTRY_FILE.read_text(encoding="utf-8"))["dirs"] == [td]
    finally:
        model_registry.REGISTRY_FILE = orig_reg
assert "timeout 1 toybox nc" in inspect.getsource(adb.shell_bind_probe)
ok("chunk (a) orchestrator fixes: first_token TimeoutError, atomic registry, timeout 1 probe")

# 5. Chunk (b) planner fixes: phone=None never falls into fits_split,
# gguf_reader single-flights same path, gpu_detect single-flights cold probes.
import threading, time  # noqa: E402
from contracts.models import DeviceStatus  # noqa: E402
from planner import gguf_reader, gpu_detect, split as split_mod  # noqa: E402

fake_laptop = DeviceStatus(
    device_id="laptop", type="laptop", model="m", os="o",
    total_ram_gb=16.0, free_ram_gb=4.0, usable_ram_gb=2.5,
    cpu="cpu", cpu_cores=8, connection="connected", transport="adb",
    last_seen_unix=1700000000, warnings=[],
)
# GPU takes 8 layers (3.2 GB of 3.7 GB usable VRAM, leaving 0.5 GB slack),
# CPU needs 4 * 0.65 + 0.17 KV = 2.77 GB > 2.5 GB laptop_usable -> must be does_not_fit!
edge_info = {
    "path": "models/edge.gguf",
    "file_size_gb": 5.8, "file_size_bytes": int(5.8 * 1024 ** 3),
    "architecture": "qwen2", "block_count": 12,
    "embedding_length": 4096, "context_length": 32768,
    "feed_forward_length": 11008, "head_count": 32, "head_count_kv": 8,
    "per_layer_gb": [0.4] * 8 + [0.65] * 4, "overhead_gb": 0.0,
    "per_layer_source": "tensors",
}
edge_gpu = {"gpu_available": True, "gpu_name": "RTX", "gpu_vram_free_gb": 4.7}
edge_cfg = {"planner": {"context_length": 2048, "max_phone_share_pct": 50, "gpu_headroom_gb": 1.0}}
res_edge = split_mod.plan_split(edge_info, fake_laptop, None, edge_gpu, edge_cfg, ctx=2048)
assert res_edge.fit == "does_not_fit", res_edge

with tempfile.TemporaryDirectory() as td:
    gp = Path(td) / "dummy.gguf"
    gp.write_bytes(b"GGUF" + b"\0" * 64)
    orig_reader = gguf_reader.GGUFReader
    orig_cache_path = gguf_reader._cache_path
    parse_calls = {"n": 0}
    class _FakeReader:
        def __init__(self, _p):
            parse_calls["n"] += 1
            time.sleep(0.05)
            self.fields = {}
            self.tensors = []
        def get_field(self, name):
            vals = {"general.architecture": "qwen2", "qwen2.block_count": 4,
                    "qwen2.embedding_length": 1024, "qwen2.context_length": 2048,
                    "qwen2.feed_forward_length": 2048, "qwen2.attention.head_count": 8,
                    "qwen2.attention.head_count_kv": 2, "general.file_type": 15}
            if name not in vals:
                return None
            return type("F", (), {"value": vals[name], "parts": [vals[name]]})()
    try:
        gguf_reader.GGUFReader = _FakeReader
        gguf_reader._cache_path = lambda: Path(td) / "gcache.json"
        out_parses = []
        threads = [threading.Thread(target=lambda: out_parses.append(gguf_reader.read_gguf_info(str(gp)))) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=3)
        assert len(out_parses) == 2 and parse_calls["n"] == 1, parse_calls
    finally:
        gguf_reader.GGUFReader = orig_reader
        gguf_reader._cache_path = orig_cache_path

orig_gpu_uncached = gpu_detect._detect_gpu_uncached
gpu_detect._cache["at"] = 0.0
gpu_detect._cache["value"] = None
gpu_calls = {"n": 0}
try:
    def _slow_gpu():
        gpu_calls["n"] += 1
        time.sleep(0.05)
        return {"gpu_available": False, "gpu_name": None, "gpu_vram_total_gb": None, "gpu_vram_free_gb": None}
    gpu_detect._detect_gpu_uncached = _slow_gpu
    threads = [threading.Thread(target=gpu_detect.detect_gpu) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=3)
    assert gpu_calls["n"] == 1, gpu_calls
finally:
    gpu_detect._detect_gpu_uncached = orig_gpu_uncached
    gpu_detect._cache["at"] = 0.0
    gpu_detect._cache["value"] = None
ok("chunk (b) planner fixes: phone=None fit guard, GGUF + GPU single-flight")

# 6. Chunk (c) backend fixes: unstarted chat_stream().close() releases _gen_lock,
# chat_reply prefers completion_tokens, telemetry uses httpx pooling, dead opener removed.
from fastapi.testclient import TestClient  # noqa: E402
import backend.app as app_mod  # noqa: E402
import backend.chat as chat_mod  # noqa: E402
import backend.telemetry as tel_mod  # noqa: E402

assert not hasattr(chat_mod, "_DIRECT_OPENER")
orig_mock = chat_mod.is_mock
orig_open = chat_mod._urlopen_local
orig_stack = chat_mod._stack_model
try:
    chat_mod.is_mock = lambda: False
    s = chat_mod.chat_stream("hi", 8, 0.0)
    assert chat_mod._gen_lock.locked() is True
    s.close()  # close WITHOUT ever calling next(s)!
    assert chat_mod._gen_lock.locked() is False

    chat_mod._stack_model = lambda: "14B"
    class _ReplyResp:
        def __enter__(self):
            return self
        def __exit__(self, *_a):
            return False
        def read(self):
            return b'{"choices":[{"message":{"content":"ok"}}],"usage":{"prompt_tokens":20,"completion_tokens":4,"total_tokens":24}}'
    chat_mod._urlopen_local = lambda _r, timeout=60: _ReplyResp()
    rep = chat_mod.chat_reply("hi", 8, 0.0)
    assert rep["tokens"] == 4, rep
finally:
    chat_mod.is_mock = orig_mock
    chat_mod._urlopen_local = orig_open
    chat_mod._stack_model = orig_stack

with TestClient(app_mod.app):
    _ = tel_mod._get_client()
assert chat_mod._http_client is None and tel_mod._http_client is None
ok("chunk (c) backend fixes: unstarted stream unlock, reply tokens, lifespan cleanup")

# 7. Chunk (d) frontend+docs fixes: dynamic palette model sub, originHost/Port, trailing SSE flush.
assert "sub: () => selectedModel" in static_html
assert "if (buf.trim() && !consumeSse(buf)) return;" in static_html
assert '"Cannot reach the backend on " + originHost' in static_html
planner_readme = (ROOT / "planner" / "README.md").read_text(encoding="utf-8")
assert "blk.<n>.*" in planner_readme and "file_size / layers average in v1." not in planner_readme
ok("chunk (d) frontend+docs fixes verified")

print("test_batch4: ALL " + str(checks) + " PASS")
