"""Exit-cleanup tests: closing the console must free the GPU.

No Tela and no GPU inference here: the fake child sleeps and writes a marker, so
we can prove the process tree dies and the Job is empty on exit paths.

Run: python -m scheduler.tests.exit_cleanup_tests
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).parent
UI = HERE.parent.parent
sys.path.insert(0, str(UI))

import scheduler.gpuscheduler as gs          # noqa: E402
import scheduler.jobobject as jo             # noqa: E402
from scheduler.whitelist import BuiltCommand, ExecChannel  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

RES = []


def rec(name, ok, detail=""):
    RES.append({"name": name, "ok": bool(ok), "detail": str(detail)[:600]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} :: {detail}", flush=True)


def wait_until(pred, timeout=20.0, interval=0.05):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def pid_alive(pid):
    h = jo.k32.OpenProcess(0x1000, False, int(pid))
    if not h:
        return False
    rc = wintypes.DWORD(0)
    jo.k32.GetExitCodeProcess(h, ctypes.byref(rc))
    jo.k32.CloseHandle(h)
    return rc.value == 259


def fake_builder(tag: str):
    def _b(req):
        code = (f"import time,sys\nprint('GO-{tag}',flush=True)\ntime.sleep(30)\n")
        return BuiltCommand(argv=[sys.executable, "-c", code],
                            task_type=req.task_type, operation=req.operation,
                            output_path="", channel=ExecChannel.CLI)
    return _b


def test_emergency_stop_kills_tree():
    """emergency_stop() terminates the running job and leaves no process."""
    orig = gs.validate_and_build
    gs.validate_and_build = fake_builder("stop")
    s = None
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            s = gs.Scheduler(os.path.join(td, "s.db"), 0)
            s.start()
            aid = s.submit({"operation": "render",
                            "params": {"prompt": "x"}})["attempt_id"]
            assert wait_until(lambda: s.store.get(aid).state == "running", 20)
            pid = s.store.get(aid).pid
            s.emergency_stop("test")
            time.sleep(0.6)
            events = [e["event"] for e in s.store.events_for(aid, 20)]
            ok = not pid_alive(pid) and "console_exit_cleanup" in events
            rec("E-1 emergency_stop kills the child tree immediately", ok,
                f"pid={pid} alive={pid_alive(pid)} events={events[-4:]}")
    finally:
        gs.validate_and_build = orig
        if s:
            s.shutdown()


def test_job_handle_close_kills_children():
    """Even without a handler, closing the last job handle must kill the tree."""
    code = "import time;print('GO',flush=True);time.sleep(30)"
    jp = jo.JobProcess([sys.executable, "-c", code], cwd=str(UI),
                       env=os.environ.copy())
    jp.start()
    jp.proc.stdout.readline()
    pid = jp.pid
    # close our handle; the guard copy is not involved in this test
    jp.close()
    gone = wait_until(lambda: not pid_alive(pid), 8)
    rec("E-2 last job handle close kills the child (KILL_ON_JOB_CLOSE)", gone,
        f"pid={pid} alive_after={pid_alive(pid)}")


def test_killed_scheduler_frees_children():
    """A hard-killed scheduler process must not leave the fake child running."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        pidfile = os.path.join(td, "child.pid")
        pid_posix = Path(pidfile).as_posix()
        script = (
            "import os,sys,time\n"
            f"sys.path.insert(0, r'{UI}')\n"
            "import scheduler.gpuscheduler as gs\n"
            "from scheduler.whitelist import BuiltCommand, ExecChannel\n"
            "def fake(req):\n"
            "    code=('import os,pathlib,time;"
            f"pathlib.Path(r\"{pid_posix}\").write_text(str(os.getpid()));"
            "print(\"CHILD\",flush=True);time.sleep(60)')\n"
            "    return BuiltCommand(argv=[sys.executable,'-c',code],"
            "task_type=req.task_type,operation=req.operation,"
            "output_path='',channel=ExecChannel.CLI)\n"
            "gs.validate_and_build=fake\n"
            f"db=os.path.join(r'{td}','x.db')\n"
            "s=gs.Scheduler(db,0); s.start(); time.sleep(1)\n"
            "s.submit({'operation':'render','params':{'prompt':'x'}})\n"
            "time.sleep(60)\n"
        )
        proc = subprocess.Popen([sys.executable, "-c", script], cwd=str(UI),
                                env=os.environ.copy(),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True)
        child_pid = 0
        try:
            got = wait_until(lambda: os.path.exists(pidfile), 30)
            if got:
                child_pid = int(Path(pidfile).read_text(encoding="utf-8").strip())
            subprocess.run(["taskkill", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            proc.wait(timeout=10)
            dead = wait_until(lambda: not pid_alive(child_pid), 15) if child_pid else False
            rec("E-3 hard-killed scheduler leaves no live child",
                bool(child_pid) and dead,
                f"child={child_pid} alive={pid_alive(child_pid) if child_pid else 'n/a'}")
        finally:
            if proc.poll() is None:
                proc.kill()
            if child_pid:
                subprocess.run(["taskkill", "/F", "/PID", str(child_pid)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    print("=" * 74)
    print("EXIT CLEANUP TESTS (fake children, no GPU inference)")
    print("=" * 74)
    for fn in (test_emergency_stop_kills_tree,
               test_job_handle_close_kills_children,
               test_killed_scheduler_frees_children):
        try:
            fn()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            rec(fn.__name__, False, f"EXCEPTION {type(exc).__name__}: {exc}")
    passed = sum(1 for x in RES if x["ok"])
    print("=" * 74)
    print(f"EXIT CLEANUP SUMMARY {passed}/{len(RES)} passed")
    (HERE / "exit_cleanup_results.json").write_text(
        json.dumps(RES, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if passed == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
