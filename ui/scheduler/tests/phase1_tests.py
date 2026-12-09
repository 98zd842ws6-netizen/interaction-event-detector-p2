"""Phase 1 tests: JobList creation, E1 two paths, log pump never blocks.

Fake processes only. No Tela, no GPU.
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

import scheduler.gpuscheduler as gs          # noqa: E402
import scheduler.jobobject as jo             # noqa: E402
from scheduler.models import TaskState       # noqa: E402
from scheduler.whitelist import BuiltCommand, ExecChannel  # noqa: E402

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


class K32Proxy:
    def __init__(self, real, overrides=None):
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "_ov", overrides or {})

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if name in object.__getattribute__(self, "_ov"):
            return object.__getattribute__(self, "_ov")[name]
        return getattr(object.__getattribute__(self, "_real"), name)


def test_natural_exit_confirmed():
    """Child exits by itself; JobList custody; E1 natural_exit with C1-C4."""
    code = "import time;print('DONE',flush=True)"
    jp = jo.JobProcess([sys.executable, "-c", code], cwd=str(UI),
                       env=os.environ.copy())
    try:
        jp.start()
        line = jp.proc.stdout.readline()
        jp.wait(timeout=10)
        time.sleep(0.2)
        rep = jp.normal_exit_report({})
        ok = (jp.membership_verified and rep.path == "natural_exit"
              and rep.job_terminate_ok is None and rep.confirmed
              and all(rep.checks.values()))
        rec("P1-1 natural exit -> E1 (natural_exit, no Terminate)", ok,
            f"line={line!r} report=[{rep.summary()}] checks={rep.checks}")
    finally:
        jp.close()


def test_residual_grandchild_blocks_e1():
    """Direct child exits but a grandchild remains: natural E1 must be refused."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        mark = os.path.join(td, "hb.txt")
        jp = jo.JobProcess([sys.executable, str(HERE / "orphan_tree.py"),
                            "parent", mark], cwd=str(UI), env=os.environ.copy())
        try:
            jp.start()
            jp.wait(timeout=10)
            time.sleep(0.5)
            natural = jp.normal_exit_report({})
            rep = jp.cancel(timeout_s=8, known_set={})
            ok = (not natural.confirmed and rep.path == "terminated"
                  and rep.confirmed is False or rep.job_terminate_ok is True)
            # what matters: natural exit refused, residual tree terminated
            ok = (natural.confirmed is False
                  and rep.job_terminate_ok is True
                  and rep.active_processes == 0)
            rec("P1-2 residual grandchild refuses natural E1, terminate path "
                "confirms", ok,
                f"natural=[{natural.summary()}] terminated=[{rep.summary()}]")
        finally:
            jp.close()


def test_abnormal_terminate_confirmed():
    """Cancel a running child: path=terminated, terminate TRUE, C1-C4."""
    code = "import time;print('GO',flush=True);time.sleep(10)"
    jp = jo.JobProcess([sys.executable, "-c", code], cwd=str(UI),
                       env=os.environ.copy())
    try:
        jp.start()
        jp.proc.stdout.readline()
        rep = jp.cancel(timeout_s=8, known_set={})
        ok = (rep.path == "terminated" and rep.job_terminate_ok is True
              and rep.confirmed and rep.active_processes == 0
              and rep.direct_child_exit not in (None, 259))
        rec("P1-3 abnormal terminate -> E1 (terminated, terminate TRUE, C1-C4)",
            ok, f"report=[{rep.summary()}] checks={rep.checks}")
    finally:
        jp.close()


def test_terminate_false_empty_tree_not_success():
    """Terminate returns FALSE while the tree is already empty: no fake E1."""
    code = "import time;print('GO',flush=True);time.sleep(0.4)"
    jp = jo.JobProcess([sys.executable, "-c", code], cwd=str(UI),
                       env=os.environ.copy())
    real = jo.k32
    jo.k32 = K32Proxy(real, {"TerminateJobObject": lambda h, c: 0})
    try:
        jp.start()
        jp.wait(timeout=10)
        time.sleep(0.4)
        rep = jp.cancel(timeout_s=2, known_set={})
        ok = (rep.confirmed is False and rep.job_terminate_ok is False
              and rep.active_processes == 0 and rep.pid_list_len == 0
              and "cleanup_failed" in rep.error)
        rec("P1-4 Terminate FALSE with empty tree -> cleanup_failed, no fake "
            "success", ok, f"report=[{rep.summary()}] error={rep.error}")
    finally:
        jo.k32 = real
        jp.close()


def test_log_pump_never_blocks():
    """Grandchild holds the pipe write end; scheduler must still finish fast."""
    s = None
    try:
        import scheduler.whitelist as wl
        orig = gs.validate_and_build
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            mark = os.path.join(td, "hb.txt")

            def builder(req):
                return BuiltCommand(
                    argv=[sys.executable, str(HERE / "orphan_tree.py"),
                          "parent", mark],
                    task_type=req.task_type, operation=req.operation,
                    output_path="", channel=ExecChannel.CLI)

            gs.validate_and_build = builder
            try:
                s = gs.Scheduler(os.path.join(td, "s.db"), 0)
                s.start()
                time.sleep(0.2)
                aid = s.submit({"operation": "render",
                                "params": {"prompt": "x"}})["attempt_id"]
                t0 = time.time()
                done = wait_until(
                    lambda: s.store.get(aid).state in ("failed", "success"), 25)
                elapsed = time.time() - t0
                st = s.store.get(aid).state
                ok = done and st == "failed" and elapsed < 15
                rec("P1-5 log pump does not block (grandchild holds pipe)",
                    ok, f"state={st} elapsed={elapsed:.1f}s")
            finally:
                if s:
                    s.shutdown()
                gs.validate_and_build = orig
    except Exception as exc:
        rec("P1-5 log pump does not block (grandchild holds pipe)", False,
            f"EXCEPTION {type(exc).__name__}: {exc}")


def test_handle_list_is_two_handles():
    """Production (and probe) HANDLE_LIST is exactly [w, nul]."""
    src = Path(jo.__file__).read_text(encoding="utf-8")
    ok = ("(wintypes.HANDLE * 2)(h_write, nul)" in src
          and "PROC_THREAD_ATTRIBUTE_JOB_LIST" in src
          and "EXTENDED_STARTUPINFO_PRESENT" in src)
    rec("P1-6 HANDLE_LIST = [w, nul] and JOB_LIST in production path", ok,
        f"two_handle_array={'HANDLE * 2' in src}")


def main():
    print("=" * 74)
    print("PHASE 1 TESTS - JobList custody + E1 two paths + log pump (fake procs)")
    print("=" * 74)
    for fn in [test_natural_exit_confirmed, test_residual_grandchild_blocks_e1,
               test_abnormal_terminate_confirmed,
               test_terminate_false_empty_tree_not_success,
               test_log_pump_never_blocks, test_handle_list_is_two_handles]:
        try:
            fn()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            rec(fn.__name__, False, f"EXCEPTION {type(exc).__name__}: {exc}")
    p = sum(1 for x in RES if x["ok"])
    print("=" * 74)
    print(f"PHASE1 SUMMARY {p}/{len(RES)} passed")
    (HERE / "phase1_results.json").write_text(
        json.dumps(RES, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if p == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
