"""Module 6 dashboard tests (Batch H): the single-file frontend is
served, self-contained (offline), and carries the demo-critical UI."""
import os
import re
import sys
from pathlib import Path

os.environ["TETHERFLOW_MOCK"] = "2"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from backend.app import app  # noqa: E402

client = TestClient(app, raise_server_exceptions=False)
checks = 0


def ok(label):
    global checks
    checks += 1
    print(str(checks) + ". " + label + ": PASS")


r = client.get("/")
assert r.status_code == 200 and "TetherFlow" in r.text
html = r.text
ok("dashboard served")

# Offline law: no external resources (CDN/fonts/scripts).
externals = re.findall(r'(?:src|href)\s*=\s*"https?://[^"]+"', html)
assert not externals, externals
ok("no external resources (offline-safe)")

# Demo-critical controls exist.
for element_id in ("btnStart", "btnStop", "btnDemo", "btnPresenter",
                   "btnStopGen", "staleBanner", "chatInput",
                   "pQuestion", "btnPStart", "btnPStop", "modelSelect",
                   "btnAddFolder", "folderOverlay", "folderList", "btnFolderUse"):
    assert 'id="' + element_id + '"' in html, element_id
ok("demo controls present")

# Every $("id") the JS touches exists in the DOM.
used = set(re.findall(r'\$\("([A-Za-z0-9_]+)"\)', html))
defined = set(re.findall(r'id="([A-Za-z0-9_]+)"', html))
missing = used - defined
assert not missing, missing
ok("all " + str(len(used)) + " JS element ids resolve")

# Honest presenter + multi-turn wiring present in shipped JS.
assert "Planned:" in html and "messages: chatHistory" in html
ok("presenter honesty + multi-turn wired")

# Batch 1 regressions: btnSpec not trapped in btnForceSplit, WARN not red FAIL,
# 12 checks label, and frontend/ copy stays in sync with backend/static/.
assert (ROOT / "frontend" / "index.html").read_bytes() == (
    ROOT / "backend" / "static" / "index.html").read_bytes(), "frontend/index.html out of sync"
force_idx = html.index('$("btnForceSplit").addEventListener')
spec_fn_idx = html.index("function renderSpec()")
force_end_idx = html.index("renderForceSplit();", force_idx)
assert spec_fn_idx > force_end_idx, "renderSpec nested inside btnForceSplit handler"
assert "doc.failed === 0" in html and "d.failed === 0" in html
assert "11 checks" not in html
ok("btnSpec scope + doctor WARN + 12 checks + frontend sync")

print("test_module6: ALL " + str(checks) + " PASS")
