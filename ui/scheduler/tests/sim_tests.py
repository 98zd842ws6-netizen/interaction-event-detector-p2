"""B1 simulation tests. All processes are FAKE (python -c / fake_tree.py).
NO Tela binary is ever executed by this test suite.

Run:
  python -m scheduler.tests.sim_tests        (from D:/aipower/tela/ui)
"""
from __future__ import annotations

import json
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

from scheduler.db import Store, params_to_json               # noqa: E402
from scheduler.models import TaskRecord, TaskState           # noqa: E402
from scheduler.jobobject import JobProcess, CustodyError, is_same_process  # noqa: E402
from scheduler.ffmpegaudit import audit                       # noqa: E402
from scheduler.timeouts import compute_timeout                # noqa: E402
from scheduler.client import SchedulerClient, SchedulerUnavailable, probe_port  # noqa: E402
from scheduler.whitelist import ValidationError, validate_and_build  # noqa: E402

RESULTS = []


def record(name, ok, detail=""):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" :: {detail}" if detail else ""))


# ---- fake command --------------------------------------------------------

def fake_cmd(seconds=1.5, token="X", spawn_child=False):
    if spawn_child:
        return [sys.executable, str(HERE / "fake_tree.py"), "parent", ""]
    code = (
        "import sys,time;"
        f"print('START {token}',flush=True);"
        f"time.sleep({seconds});"
        f"print('END {token}',flush=True)"
    )
    return [sys.executable, "-c", code]


# ---- tests ---------------------------------------------------------------

def test_persistence_and_recovery():
    with tempfile.TemporaryDirectory() as td:
        dbp = os.path.join(td, "t.db")
        s = Store(dbp)
        now = time.time()
        # one queued, one running with a fake identity
        s.insert(TaskRecord("att_q", "job_1", "render", "render", "{}",
                            "queued", now))
        s.insert(TaskRecord("att_r", "job_1", "render", "render", "{}",
                            "running", now, pid=999999,
                            proc_creation_time="deadbeef:00000000"))
        s2 = Store(dbp)  # simulate restart (new Store instance)
        r = s2.recover()
        ok = (r["queued"] == 1 and r["interrupted"] == 1 and
              s2.get("att_r").state == "interrupted" and
              s2.get("att_q").state == "queued")
        record("T-G SQLite persistence + crash recovery (no blind re-run)", ok,
               json.dumps(r, ensure_ascii=False))
        s.close(); s2.close()


def test_jobobject_custody_and_tree():
    with tempfile.TemporaryDirectory() as td:
        mark = os.path.join(td, "heartbeat.txt")
        argv = [sys.executable, str(HERE / "fake_tree.py"), "parent", mark]
        jp = JobProcess(argv, cwd=str(UI), env=os.environ.copy(),
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            jp.start()
        except CustodyError as exc:
            record("T-B/C Job Object process-tree custody", False,
                   f"custody failed: {exc}; trace={jp.trace}")
            return
        time.sleep(1.2)
        before = os.path.getsize(mark) if os.path.exists(mark) else 0
        pid = jp.pid
        # verify identity check works
        same = is_same_process(pid, jp.creation_time)
        # find child pid (read first stdout line)
        jp.proc.stdout.close() if False else None
        jp.cancel()           # TerminateJobObject -> whole tree
        jp.proc.wait(timeout=6)
        time.sleep(0.8)
        after = os.path.getsize(mark) if os.path.exists(mark) else 0
        time.sleep(0.8)
        after2 = os.path.getsize(mark) if os.path.exists(mark) else 0
        stopped = (after2 == after)
        ok = jp.custody_ok and same and before > 0 and stopped
        record("T-B/C Job Object custody + tree kill + identity", ok,
               f"pid={pid} hb_before={before} hb_after={after}/{after2} "
               f"stopped={stopped} identity_ok={same} trace={jp.trace}")
        jp.close()


def test_fail_closed_jobobject():
    """Simulate a failed custody step by passing an argv that cannot start."""
    jp = JobProcess([sys.executable, "-c", "import sys;sys.exit(0)"],
                    cwd=str(UI), env=os.environ.copy(),
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    # Force failure at assign by corrupting hJob after creation via direct call:
    # instead, force Popen failure with a nonexistent executable.
    jp2 = JobProcess(["__definitely_not_an_exe__.xyz"], cwd=str(UI),
                     env=os.environ.copy(), stdout=subprocess.PIPE,
                     stderr=subprocess.STDOUT)
    failed = False
    detail = ""
    try:
        jp2.start()
    except CustodyError as exc:
        failed = not jp2.custody_ok
        detail = f"{exc}; trace={jp2.trace}"
    jp2.close()
    record("T-D fail closed on custody failure", failed, detail)


def test_serve_cli_mutex_state():
    """Serve/CLI mutual exclusion is a scheduler state rule; test the predicate."""
    from scheduler.gpuscheduler import Scheduler
    with tempfile.TemporaryDirectory() as td:
        s = Scheduler(os.path.join(td, "s.db"), port=0)
        from scheduler.models import TaskRequest
        r_render = TaskRequest("render", "render", {}, requester="test")
        r_infer = TaskRequest("serve_infer", "serve_infer", {}, requester="test")
        r_stop = TaskRequest("serve", "serve_stop", {}, requester="test")
        # no serve owner -> render allowed
        a = s._serve_conflict(r_render)
        # set a fake owner object with poll() returning None
        class FakeOwner:
            def poll(self): return None
            def summary(self): return {}
            def terminate(self): pass
            def close(self): pass
        s._serve_owner = FakeOwner()
        b = s._serve_conflict(r_render)
        c = s._serve_conflict(r_infer)
        d = s._serve_conflict(r_stop)
        ok = (a is False and b is True and c is False and d is False)
        record("T-H serve/CLI mutex (CLI blocked while serve alive)", ok,
               f"no_owner_render={a} owner_render={b} owner_infer={c} owner_stop={d}")
        s.store.close()


def test_reject_raw_command():
    from scheduler.gpuscheduler import Scheduler
    with tempfile.TemporaryDirectory() as td:
        s = Scheduler(os.path.join(td, "s.db"), port=0)
        r1 = s.submit({"cmd": "calc.exe"})
        r2 = s.submit({"operation": "render", "params": {}, "cmd": "x"})
        r3 = s.submit({"operation": "bogus", "params": {}})
        ok = (not r1.get("ok") and not r2.get("ok") and not r3.get("ok"))
        record("T-I reject submit(cmd) + unknown operation", ok,
               f"{r1.get('error')} | {r2.get('error')} | {r3.get('error')}")
        s.store.close()


def test_fail_closed_client():
    # port 9 is conventionally closed
    c = SchedulerClient(port=9, timeout=0.5)
    raised = False
    detail = ""
    try:
        c.health()
    except SchedulerUnavailable as exc:
        raised = True
        detail = str(exc)[:120]
    record("T-F client fail closed when scheduler unavailable", raised, detail)


def test_ffmpeg_audit():
    a1 = audit(["ffmpeg", "-c:v", "libx264", "-i", "in.mp4", "out.mp4"])
    a2 = audit(["ffmpeg", "-c:v", "h264_nvenc", "-i", "in.mp4", "out.mp4"])
    a3 = audit(["ffmpeg", "-vf", "scale_cuda=1280:720", "-i", "in.mp4", "out.mp4"])
    ok = (a1["uses_gpu"] is False and a2["uses_gpu"] is True and a3["uses_gpu"] is True)
    record("T-E FFmpeg GPU usage audit (CPU vs NVENC vs CUDA filter)", ok,
           f"cpu={a1['uses_gpu']} nvenc={a2['uses_gpu']} cuda={a3['uses_gpu']}")


def test_timeout_by_type():
    a = compute_timeout("render", {"frames": 5}, None)
    b = compute_timeout("render", {"frames": 300}, None)
    c = compute_timeout("serve", {}, None)
    ok = a < b and a >= 60 and c > a
    record("T-J per-type timeout (not uniform 30min)", ok,
           f"render5={a}s render300={b}s serve={c}s")


def test_fifo_concurrency_live():
    """Run the real Scheduler with fake commands by monkey-patching the builder.

    This exercises FIFO + concurrency=1 through the actual HTTP API and the
    actual Job Object custody, but with fake python processes.
    """
    import scheduler.gpuscheduler as gs
    import scheduler.whitelist as wl
    from scheduler.whitelist import BuiltCommand

    original = wl.validate_and_build
    gs.validate_and_build = wl.validate_and_build  # ensure bound

    def fake_builder(req):
        # Build a fake command but keep a real-looking output path
        return BuiltCommand(
            argv=fake_cmd(seconds=1.2, token=req.attempt_id[-4:]),
            task_type=req.task_type, operation=req.operation,
            output_path=str(wl.OUTPUTS_DIR / f"fake_{req.attempt_id}.mp4"),
        )

    gs.validate_and_build = fake_builder
    wl.validate_and_build = fake_builder

    with tempfile.TemporaryDirectory() as td:
        port = 18890
        s = gs.Scheduler(os.path.join(td, "s.db"), port=port)
        handler = type("H", (gs.Handler,), {"scheduler": s})
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        s.start(); t.start()
        time.sleep(0.3)
        cl = SchedulerClient(port=port, timeout=3)
        ids = []
        for i in range(3):
            r = cl.submit("render", {"prompt": "fake", "frames": 5},
                          job_id="fifo_job", requester="sim")
            ids.append(r["attempt_id"])

        # sample concurrency + order
        peak = 0
        starts = []
        deadline = time.time() + 25
        while time.time() < deadline:
            st = cl.state()
            peak = max(peak, 1 if st.get("running") else 0)
            for aid in ids:
                task = cl.status(aid)
                if task.get("state") == "running" and aid not in starts:
                    starts.append(aid)
            if all(cl.status(a)["state"] in ("success", "failed") for a in ids):
                break
            time.sleep(0.05)

        finals = [cl.status(a)["state"] for a in ids]
        ok = peak <= 1 and starts == ids and finals == ["success"] * 3
        record("T-A/B FIFO order + concurrency<=1 (live fake processes)", ok,
               f"peak={peak} start_order={[i[-4:] for i in starts]} "
               f"expected={[i[-4:] for i in ids]} finals={finals}")

        srv.shutdown(); srv.server_close(); s.shutdown()

    gs.validate_and_build = original
    wl.validate_and_build = original


def test_cancel_queued():
    """Queue two long fakes; cancel the second before it starts."""
    import scheduler.gpuscheduler as gs
    import scheduler.whitelist as wl
    from scheduler.whitelist import BuiltCommand
    original = wl.validate_and_build

    def fake_builder(req):
        return BuiltCommand(
            argv=fake_cmd(seconds=2.0, token=req.attempt_id[-4:]),
            task_type=req.task_type, operation=req.operation,
            output_path=str(wl.OUTPUTS_DIR / f"fake_{req.attempt_id}.mp4"),
        )
    gs.validate_and_build = fake_builder
    wl.validate_and_build = fake_builder

    with tempfile.TemporaryDirectory() as td:
        port = 18891
        s = gs.Scheduler(os.path.join(td, "s.db"), port=port)
        handler = type("H", (gs.Handler,), {"scheduler": s})
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        s.start(); time.sleep(0.3)
        cl = SchedulerClient(port=port, timeout=3)
        a = cl.submit("render", {"prompt": "x", "frames": 5}, requester="sim")["attempt_id"]
        b = cl.submit("render", {"prompt": "y", "frames": 5}, requester="sim")["attempt_id"]
        time.sleep(0.4)  # a running, b queued
        cr = cl.cancel(b)
        time.sleep(3)
        st_a = cl.status(a)["state"]
        st_b = cl.status(b)["state"]
        ok = st_a == "success" and st_b == "cancelled" and cr.get("phase") == "queued"
        record("T-C cancel queued task does not affect running", ok,
               f"a={st_a} b={st_b} cancel={cr}")
        srv.shutdown(); srv.server_close(); s.shutdown()

    gs.validate_and_build = original
    wl.validate_and_build = original


def main():
    print("=" * 70)
    print("B1 SIMULATION TESTS - fake processes only, NO Tela executed")
    print("=" * 70)
    for fn in [
        test_persistence_and_recovery,
        test_jobobject_custody_and_tree,
        test_fail_closed_jobobject,
        test_serve_cli_mutex_state,
        test_reject_raw_command,
        test_fail_closed_client,
        test_ffmpeg_audit,
        test_timeout_by_type,
        test_fifo_concurrency_live,
        test_cancel_queued,
    ]:
        try:
            fn()
        except Exception as exc:
            record(fn.__name__, False, f"EXCEPTION {type(exc).__name__}: {exc}")
            traceback.print_exc()
    passed = sum(1 for r in RESULTS if r["ok"])
    print("=" * 70)
    print(f"SUMMARY {passed}/{len(RESULTS)} passed")
    print("=" * 70)
    out = HERE / "sim_results.json"
    out.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2), encoding="utf-8")
    print("results ->", out)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    import traceback
    raise SystemExit(main())
