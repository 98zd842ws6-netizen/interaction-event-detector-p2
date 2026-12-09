"""Phase 2b integration tests: scheduler <-> guardian, ledger recovery gating."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).parent
UI = HERE.parent.parent
sys.path.insert(0, str(UI))

import scheduler.gpuscheduler as gs           # noqa: E402
from scheduler.ledger import Ledger           # noqa: E402
from scheduler.models import TaskRecord       # noqa: E402
from scheduler.whitelist import BuiltCommand, ExecChannel  # noqa: E402

RES = []


def rec(name, ok, detail=""):
    RES.append({"name": name, "ok": bool(ok), "detail": str(detail)[:600]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} :: {detail}", flush=True)


def wait_until(pred, timeout=25.0, interval=0.05):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def fake_builder(seconds=0.8):
    def _b(req):
        code = f"import time;print('GO',flush=True);time.sleep({seconds})"
        return BuiltCommand(argv=[sys.executable, "-c", code],
                            task_type=req.task_type, operation=req.operation,
                            output_path="", channel=ExecChannel.CLI)
    return _b


def test_scheduler_adopts_and_releases(ledger_path):
    os.environ["TELA_CUSTODY_LEDGER"] = ledger_path
    orig = gs.validate_and_build
    gs.validate_and_build = fake_builder(0.8)
    s = None
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            s = gs.Scheduler(os.path.join(td, "s.db"), 0)
            s.start()
            assert wait_until(lambda: s._guardian is not None, 15)
            aid = s.submit({"operation": "render",
                            "params": {"prompt": "x"}})["attempt_id"]
            done = wait_until(
                lambda: s.store.get(aid).state in ("success", "failed"), 25)
            kinds = [r["kind"] for r in s.ledger.read_all()]
            rec1 = s.store.get(aid)
            events = [e["event"] for e in s.store.events_for(aid, 20)]
            ok = (done and rec1.state == "success"
                  and "adopt_job" in kinds and "cleanup_complete" in kinds
                  and s.ledger.verify() and "guardian_release" in events)
            rec("I1 scheduler adopts via guardian and release writes E1", ok,
                f"state={rec1.state} kinds={kinds} verify={s.ledger.verify()}")
    finally:
        gs.validate_and_build = orig
        if s:
            s.shutdown()


def _seed_running(db, attempt_id, ledger_path=None, evidence=False):
    from scheduler.db import Store
    st = Store(db)
    st.insert(TaskRecord(attempt_id, "job_x", "render", "render", "{}",
                         "running", time.time(), pid=999999,
                         proc_creation_time="dead:beef"))
    st.close()
    if evidence:
        Ledger(ledger_path).append("cleanup_complete", attempt_id,
                                   path="terminated",
                                   evidence="guardian_observed",
                                   active_after=0, guardian_pid=1)


def test_restart_with_evidence_is_normal(ledger_path):
    os.environ["TELA_CUSTODY_LEDGER"] = ledger_path
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        db = os.path.join(td, "s.db")
        _seed_running(db, "att_ok", ledger_path, evidence=True)
        s = gs.Scheduler(db, 0)
        try:
            st = s.state()
            ok = (st.get("recovery_state") == "NORMAL"
                  and st.get("gpu_tasks_enabled") is True
                  and s.store.get("att_ok").state == "interrupted")
            rec("I2 restart with guardian evidence -> NORMAL + interrupted", ok,
                f"recovery_state={st.get('recovery_state')} "
                f"task={s.store.get('att_ok').state}")
        finally:
            s.store.close()


def test_restart_without_evidence_is_blocked(ledger_path):
    os.environ["TELA_CUSTODY_LEDGER"] = ledger_path + ".none"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        db = os.path.join(td, "s.db")
        _seed_running(db, "att_bad")
        s = gs.Scheduler(db, 0)
        try:
            st = s.state()
            sub = s.submit({"operation": "render", "params": {"prompt": "x"}})
            ok = (st.get("recovery_state") == "BLOCKED"
                  and st.get("gpu_tasks_enabled") is False
                  and not sub.get("ok")
                  and "recovery blocked" in (sub.get("error") or ""))
            rec("I3 restart without evidence -> BLOCKED and submits rejected",
                ok, f"recovery_state={st.get('recovery_state')} "
                    f"submit_error={(sub.get('error') or '')[:80]}")
        finally:
            s.store.close()


def main():
    print("=" * 74)
    print("INTEGRATION TESTS (Phase 2b) - scheduler <-> guardian")
    print("=" * 74)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        ledger_path = os.path.join(td, "ledger.jsonl")
        for fn in (test_scheduler_adopts_and_releases,
                   test_restart_with_evidence_is_normal,
                   test_restart_without_evidence_is_blocked):
            try:
                fn(ledger_path)
            except Exception as exc:
                import traceback
                traceback.print_exc()
                rec(fn.__name__, False, f"EXCEPTION {type(exc).__name__}: {exc}")
    p = sum(1 for x in RES if x["ok"])
    print("=" * 74)
    print(f"INTEGRATION SUMMARY {p}/{len(RES)} passed")
    (HERE / "integration_results.json").write_text(
        json.dumps(RES, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if p == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
