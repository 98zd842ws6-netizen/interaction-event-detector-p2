"""Fake process tree for Job Object custody testing. NOT Tela, no GPU.

Parent spawns a child which writes a heartbeat file every 0.2s, then both sleep.
If TerminateJobObject works, the heartbeat file stops growing.
"""
import os
import subprocess
import sys
import time

MODE = sys.argv[1] if len(sys.argv) > 1 else "parent"
MARK = sys.argv[2] if len(sys.argv) > 2 else ""

if MODE == "child":
    end = time.time() + 60
    while time.time() < end:
        if MARK:
            with open(MARK, "a") as f:
                f.write("x")
                f.flush()
        time.sleep(0.2)
    sys.exit(0)

# parent
child = subprocess.Popen(
    [sys.executable, os.path.abspath(__file__), "child", MARK],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
# Signal readiness via stdout so the harness can proceed.
sys.stdout.write(f"PARENT_READY pid={os.getpid()} child={child.pid}\n")
sys.stdout.flush()
end = time.time() + 60
while time.time() < end:
    time.sleep(0.5)
child.wait()
sys.exit(0)
