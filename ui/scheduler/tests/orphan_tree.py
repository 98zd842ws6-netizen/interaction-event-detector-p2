"""Fake ORPHANING process tree for T-R2-4. NOT Tela, no GPU.

The parent spawns a grandchild (heartbeat writer) and exits immediately with
code 0. The grandchild stays alive inside the same Job Object. The scheduler
must NOT call such a task successful merely because the direct child exited.
"""
import os
import subprocess
import sys
import time

MODE = sys.argv[1] if len(sys.argv) > 1 else "parent"
MARK = sys.argv[2] if len(sys.argv) > 2 else ""

if MODE == "child":
    end = time.time() + 30
    with open(MARK, "a") as f:
        while time.time() < end:
            f.write("g")
            f.flush()
            time.sleep(0.1)
    sys.exit(0)

child = subprocess.Popen(
    [sys.executable, os.path.abspath(__file__), "child", MARK],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
sys.stdout.write(f"ORPHAN_READY grandchild={child.pid}\n")
sys.stdout.flush()
sys.exit(0)
