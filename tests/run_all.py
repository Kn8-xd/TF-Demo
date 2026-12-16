"""Run the whole hermetic suite: python tests/run_all.py

Every test runs in mock mode in its own process. Nothing here touches
a live stack, a phone, or llama-server — safe during rehearsal.
"""
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = [
    "tests/test_config_keys.py",
    "tests/test_module1.py",
    "tests/test_module2.py",
    "tests/test_fixtures.py",
    "tests/test_split_math.py",
    "tests/test_module5.py",
    "tests/test_module6.py",
    "tests/test_agent_transport.py",
    "tests/test_spec.py",
    "tests/test_watchdog.py",
    "tests/test_calibration.py",
    "tests/test_batch1.py",
    "tests/test_batch2.py",
    "tests/test_batch3.py",
    "tests/test_batch4.py",
]

failed = []
t0 = time.time()
for test in TESTS:
    start = time.time()
    r = subprocess.run([sys.executable, test], cwd=ROOT,
                       capture_output=True, text=True)
    dt = time.time() - start
    last = (r.stdout.strip().splitlines() or ["(no output)"])[-1]
    status = "PASS" if r.returncode == 0 else "FAIL"
    print(status + "  " + test + "  (" + str(round(dt, 1)) + "s)  " + last)
    if r.returncode != 0:
        failed.append(test)
        print(r.stdout)
        print(r.stderr[-3000:])

print("run_all: " + str(len(TESTS) - len(failed)) + "/" + str(len(TESTS)) +
      " files PASS in " + str(round(time.time() - t0, 1)) + "s")
sys.exit(1 if failed else 0)
