"""Config key validation (Module 4 fix pass, audit item 19)."""

import sys
import tempfile
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config_loader import load_config

BASE = textwrap.dedent("""\
    [devices]
    laptop_headroom_gb = 1.5
    phone_headroom_gb = 1.0
    [planner]
    context_length = 2048
    [phone]
    temp_warn_c = 45
    temp_max_c = 50
    remote_path = "/data/local/tmp/rpc-server"
    rpc_binary_name = "rpc-server"
    [ports]
    llama_server = 8080
    rpc_server = 50052
    [paths]
    models_dir = "models"
    android_bin_dir = "android/bin"
    [transport]
    adb_path = "platform-tools/adb.exe"
    """)


def _write(text):
    f = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False, encoding="utf-8")
    f.write(text)
    f.close()
    return f.name


def _expect_reject(text, label):
    path = _write(text)
    try:
        load_config(path)
    except ValueError as e:
        assert "TF-CONFIG-001" in str(e), label + ": wrong error: " + str(e)
        print(label + ": PASS (" + str(e) + ")")
    else:
        raise AssertionError(label + ": bad config was accepted")
    finally:
        Path(path).unlink(missing_ok=True)


# 1. Valid minimal config loads
path = _write(BASE)
try:
    cfg = load_config(path)
    assert cfg["transport"]["adb_path"] == "platform-tools/adb.exe"
    print("1. valid minimal config loads: PASS")
finally:
    Path(path).unlink(missing_ok=True)

# 2. Empty adb_path rejected
_expect_reject(BASE.replace('adb_path = "platform-tools/adb.exe"', 'adb_path = ""'), "2. empty adb_path rejected")

# 3. Missing paths key rejected
_expect_reject(BASE.replace('models_dir = "models"\n', ""), "3. missing models_dir rejected")

# 4. Relative remote_path rejected
_expect_reject(BASE.replace('"/data/local/tmp/rpc-server"', '"data/local/tmp/rpc-server"'), "4. relative remote_path rejected")

# 5. Missing [devices] section raises TF-CONFIG-001 (not bare KeyError)
_expect_reject(BASE.replace("[devices]\nlaptop_headroom_gb = 1.5\nphone_headroom_gb = 1.0\n", ""), "5. missing [devices] rejected")

# 6. Fallback [spec] defaults match tuned values (n_max=2, reserve_vram_gb=0.0)
assert cfg["spec"]["n_max"] == 2 and cfg["spec"]["reserve_vram_gb"] == 0.0, cfg["spec"]
print("6. tuned spec fallback defaults: PASS")

print("test_config_keys: 6/6 PASS")