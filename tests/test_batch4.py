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

print("test_batch4: ALL " + str(checks) + " PASS")
