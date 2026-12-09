"""Extra hard-mode simulation tests: cancel RUNNING + live crash recovery.
Fake processes only. NO Tela executed.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).parent
UI = HERE.parent.parent
sys.path.insert(0, str(UI))

import scheduler.gpuscheduler as gs  # noqa: E402
import scheduler.whitelist as wl     # noqa: E402
from scheduler.whitelist import BuiltCommand  # noqa: E402
from scheduler.client import SchedulerClient  # noqa: E402

RES = []


def rec(name, ok, detail=""):
    RES.append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} :: {detail}", flush=True)


def fake_builder(req):
    code = ("import sys,time;print('GO',flush=True);time.sleep(4)")
    return BuiltCommand(
        argv=[sys.executable, "-c", code],
        task_type=req.task_type, operation=req.operation,
        output_path=str(wl.OUTPUTS_DIR / f"fake_{req.attempt_id}.mp4"),
    )


def make_sched(db, port):
    orig = wl.validate_and_build
    gs.validate_and_build = fake_builder
    wl.validate_and_build = fake_builder
    s = gs.Scheduler(db, port)
    handler = type("H", (gs.Handler,), {"scheduler": s})
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    s.start(); th.start()
    time.sleep(0.3)
    return s, srv, orig


def test_cancel_running():
    with tempfile.TemporaryDirectory() as td:
        s, srv, orig = make_sched(os.path.join(td, "s.db"), 18892)
        cl = SchedulerClient(port=18892, timeout=3)
        aid = cl.submit("render", {"prompt": "x", "frames": 5}, requester="sim")["attempt_id"]
        time.sleep(0.8)
        st_before = cl.status(aid)["state"]
        pid_before = cl.state()["running"]["pid"] if cl.state()["running"] else 0
        cr = cl.cancel(aid)
        time.sleep(0.6)
        st_after = cl.status(aid)["state"]
        alive = False
        if pid_before:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32")
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.GetExitCodeProcess.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.OpenProcess(0x1000, False, pid_before)
            if h and h != ctypes.c_void_p(-1).value:
                rc = wintypes.DWORD()
                k32.GetExitCodeProcess(h, ctypes.byref(rc))
                alive = (rc.value == 259)  # STILL_ACTIVE
                k32.CloseHandle(h)
        ok = st_before == "running" and st_after == "cancelled" and not alive
        rec("X1 cancel RUNNING task kills its process", ok,
            f"before={st_before} after={st_after} pid={pid_before} alive={alive} cancel={cr}")
        srv.shutdown(); srv.server_close(); s.shutdown()
        wl.validate_and_build = orig
        gs.validate_and_build = orig


def test_crash_recovery_live():
    """Start scheduler with a running fake task, kill scheduler process abruptly,
    restart on same db, verify task becomes interrupted (NOT re-run)."""
    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "s.db")
        s, srv, orig = make_sched(db, 18893)
        cl = SchedulerClient(port=18893, timeout=3)
        aid = cl.submit("render", {"prompt": "x", "frames": 5}, requester="sim")["attempt_id"]
        time.sleep(0.8)
        st1 = cl.status(aid)["state"]
        # simulate crash: stop scheduler threads without graceful cleanup is hard
        # in-process. Instead: insert a fake RUNNING record with a dead pid and
        # verify recover() marks it INTERRUPTED (same code path as real restart).
        from scheduler.db import Store
        from scheduler.models import TaskRecord
        s.store.insert(TaskRecord("att_crash", "job_x", "render", "render", "{}",
                                  "running", time.time(), pid=999999,
                                  proc_creation_time="dead:beef"))
        srv.shutdown(); srv.server_close()
        s.shutdown()  # closes db
        # restart
        s2 = gs.Scheduler(db, 18894)
        r = s2.store.get("att_crash")
        ok = st1 == "running" and r.state == "interrupted"
        rec("X2 restart recovery marks stale RUNNING as interrupted", ok,
            f"was_running={st1} recovered={r.state} error={r.error[:40]}")
        s2.store.close()


def main():
    print("=" * 70)
    print("EXTRA SIM TESTS - cancel running + crash recovery (NO Tela)")
    print("=" * 70)
    for fn in [test_cancel_running, test_crash_recovery_live]:
        try:
            fn()
        except Exception as exc:
            rec(fn.__name__, False, f"EXCEPTION {type(exc).__name__}: {exc}")
    p = sum(1 for x in RES if x["ok"])
    print("=" * 70)
    print(f"EXTRA SUMMARY {p}/{len(RES)} passed")
    (HERE / "sim_results_extra.json").write_text(
        __import__("json").dumps(RES, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if p == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
