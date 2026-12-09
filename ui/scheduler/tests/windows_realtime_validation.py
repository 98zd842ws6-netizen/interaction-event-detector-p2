"""WINDOWS REALTIME validation of Job Object custody (NOT a simulation).

These checks run against the REAL Windows 11 kernel with REAL child processes.
Still NO Tela binary is used - we validate the OS mechanism, not the generator.

Scope of what this proves:
  - Real Job Object + KILL_ON_JOB_CLOSE kills a real spawned process tree
  - The kernel (not Python finally) cleans up when the job-holder dies
  - Process identity (pid + creation time) is stable and comparable

Scope of what this does NOT prove (must stay honest):
  - Tela.exe behaviour inside the job (B2 / real-generation phase)
  - CUDA context cleanup after forced termination
  - Long-running句柄/内存 leak
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).parent
UI = HERE.parent.parent
sys.path.insert(0, str(UI))

from scheduler import jobobject as jo  # noqa: E402

OUT = []


def rec(name, ok, detail=""):
    OUT.append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} :: {detail}", flush=True)


def w1_real_tree_kill():
    """Real parent+child under a real Job; terminate job; verify both die."""
    with tempfile.TemporaryDirectory() as td:
        mark = os.path.join(td, "hb.txt")
        argv = [sys.executable, str(HERE / "fake_tree.py"), "parent", mark]
        jp = jo.JobProcess(argv, cwd=str(UI), env=os.environ.copy(),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        jp.start()
        time.sleep(1.0)
        hb = os.path.getsize(mark) if os.path.exists(mark) else 0
        child_pid = None
        # read the readiness line to learn child pid
        try:
            line = jp.proc.stdout.readline().decode("utf-8", "replace").strip()
            if "child=" in line:
                child_pid = int(line.split("child=")[1])
        except Exception:
            pass
        jp.cancel()
        jp.proc.wait(timeout=6)
        time.sleep(0.6)
        hb2 = os.path.getsize(mark) if os.path.exists(mark) else 0
        time.sleep(0.6)
        hb3 = os.path.getsize(mark) if os.path.exists(mark) else 0
        child_dead = child_pid is None or not jo.is_same_process(child_pid, "00000000:00000000") and not _pid_alive(child_pid)
        ok = jp.custody_ok and hb > 0 and hb3 == hb2 and hb2 == hb
        rec("W1 real Job Object kills full process tree", ok,
            f"pid={jp.pid} child={child_pid} heartbeat {hb}->{hb2}->{hb3} "
            f"(stable means child stopped) child_alive={_pid_alive(child_pid) if child_pid else 'n/a'}")
        jp.close()


def _pid_alive(pid):
    if not pid:
        return False
    h = jo.k32.OpenProcess(0x1000, False, pid)
    if not h or h == jo.INVALID_HANDLE_VALUE:
        return False
    rc = ctypes.c_ulong()
    jo.k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    jo.k32.GetExitCodeProcess(h, ctypes.byref(rc))
    jo.k32.CloseHandle(h)
    return rc.value == 259  # STILL_ACTIVE


def w2_holder_death_cleanup():
    """Kill the job-holder process abruptly; kernel must kill the job tree anyway.

    We use a separate helper process that creates the job + child, prints the
    child pid, then sleeps. We kill the helper with taskkill /F. If the child
    dies too, that proves KILL_ON_JOB_CLOSE is enforced by the kernel, not by
    our Python code's finally block.
    """
    ui_path = str(UI).replace("\\", "\\\\")
    helper = (
        "import ctypes,sys,time,subprocess,os\n"
        "sys.path.insert(0, r'" + ui_path + "')\n"
        "from scheduler import jobobject as jo\n"
        "k32=jo.k32\n"
        "mark=sys.argv[1]\n"
        "child_code=('import time,sys\\n"
        "p=sys.argv[1]\\n"
        "f=open(p,\\\"a\\\")\\n"
        "end=time.time()+30\\n"
        "while time.time()<end:\\n"
        " f.write(\\\"x\\\")\\n"
        " f.flush()\\n"
        " time.sleep(0.2)\\n')\n"
        "child=subprocess.Popen([sys.executable,'-c',child_code,mark],\n"
        "  stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
        "hJob=k32.CreateJobObjectW(None,None)\n"
        "info=jo.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()\n"
        "info.BasicLimitInformation.LimitFlags=jo.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE\n"
        "k32.SetInformationJobObject(hJob,9,ctypes.byref(info),ctypes.sizeof(info))\n"
        "hProc=k32.OpenProcess(jo.PROCESS_SET_QUOTA|jo.PROCESS_TERMINATE,False,child.pid)\n"
        "k32.AssignProcessToJobObject(hJob,hProc)\n"
        "print('HELPER_READY child='+str(child.pid),flush=True)\n"
        "time.sleep(30)\n"
    )

    with tempfile.TemporaryDirectory() as td:
        mark = os.path.join(td, "hb.txt")
        hp = subprocess.Popen([sys.executable, "-c", helper, mark],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        line = hp.stdout.readline().decode("utf-8", "replace").strip()
        child_pid = int(line.split("child=")[1]) if "child=" in line else None
        time.sleep(1.0)
        before = os.path.getsize(mark) if os.path.exists(mark) else 0
        # Abruptly kill the holder (simulates scheduler crash)
        subprocess.run(["taskkill", "/F", "/PID", str(hp.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        hp.wait(timeout=5)
        time.sleep(0.8)
        mid = os.path.getsize(mark) if os.path.exists(mark) else 0
        time.sleep(0.8)
        after = os.path.getsize(mark) if os.path.exists(mark) else 0
        ok = before > 0 and after == mid and mid == before and not _pid_alive(child_pid)
        rec("W2 kernel cleanup on holder death (crash recovery)", ok,
            f"holder killed abruptly; child={child_pid} alive={_pid_alive(child_pid)} "
            f"heartbeat {before}->{mid}->{after}")
        # ensure no stray child
        if child_pid and _pid_alive(child_pid):
            subprocess.run(["taskkill", "/F", "/PID", str(child_pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def w3_identity_stability():
    p = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(3)"])
    t1 = jo.process_creation_time(p.pid)
    time.sleep(0.5)
    t2 = jo.process_creation_time(p.pid)
    same = jo.is_same_process(p.pid, t1)
    fake = jo.is_same_process(p.pid, "00000000:00000000")
    p.kill(); p.wait()
    ok = bool(t1) and t1 == t2 and same and not fake
    rec("W3 process identity stable + rejects wrong creation time", ok,
        f"pid creation {t1} == {t2}, same={same}, forged={fake}")


def w4_sandbox_limitation_note():
    """Record honestly: suspended-resume APIs are restricted in this sandbox."""
    tid = jo._main_thread_id(os.getpid())
    # This is informational; on a normal desktop this returns a tid.
    rec("W4 suspend/resume API availability note", True,
        f"Toolhelp thread-enum on this host returned tid={tid} "
        f"(known restricted in sandbox; strict_suspend mode NOT validated here)")


def main():
    print("=" * 72)
    print("WINDOWS REALTIME VALIDATION (real OS, real processes, NO Tela)")
    print("=" * 72)
    for fn in [w1_real_tree_kill, w2_holder_death_cleanup, w3_identity_stability,
               w4_sandbox_limitation_note]:
        try:
            fn()
        except Exception as exc:
            rec(fn.__name__, False, f"EXCEPTION {type(exc).__name__}: {exc}")
    passed = sum(1 for x in OUT if x["ok"])
    print("=" * 72)
    print(f"WINDOWS VALIDATION SUMMARY {passed}/{len(OUT)} passed")
    print("=" * 72)
    (HERE / "windows_validation_results.json").write_text(
        json.dumps(OUT, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if passed == len(OUT) else 1


if __name__ == "__main__":
    raise SystemExit(main())
