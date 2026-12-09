"""Guardian tests (Phase 2a): adopt, witness, crash cleanup, ledger chain.

Fake processes only. No Tela, no GPU.
"""
from __future__ import annotations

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

import scheduler.jobobject as jo          # noqa: E402
from scheduler.custody import GuardianClient, GuardianUnavailable  # noqa: E402
from scheduler.ledger import Ledger       # noqa: E402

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
    import ctypes
    from ctypes import wintypes
    h = jo.k32.OpenProcess(0x1000, False, int(pid))
    if not h:
        return False
    rc = wintypes.DWORD(0)
    jo.k32.GetExitCodeProcess(h, ctypes.byref(rc))
    jo.k32.CloseHandle(h)
    return rc.value == 259


def test_protocol_and_release(ledger_path):
    """Start guardian, hello, adopt a live fake job, release it."""
    guardian = subprocess.Popen(
        [sys.executable, "-m", "scheduler.guardian"], cwd=str(UI),
        env={**os.environ, "TELA_CUSTODY_LEDGER": ledger_path},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        c = GuardianClient(timeout=5)
        connected = wait_until(c.connect, 15)
        hello = c.hello(os.getpid()) if connected else {}
        code = "import time;print('G',flush=True);time.sleep(20)"
        jp = jo.JobProcess([sys.executable, "-c", code], cwd=str(UI),
                           env=os.environ.copy())
        jp.start()
        jp.proc.stdout.readline()
        ad = c.adopt("att_proto", int(jp.h_job), jp.pid, jp.creation_time)
        st = c.status()
        rel = c.release("att_proto")
        time.sleep(0.5)
        led = Ledger(ledger_path)
        recs = [r["kind"] for r in led.read_all()]
        ok = (connected and hello.get("ok") and ad.get("ok")
              and "att_proto" in (st.get("jobs") or [])
              and rel.get("ok") and rel["result"]["confirmed"]
              and led.verify()
              and "adopt_job" in recs and "cleanup_complete" in recs)
        rec("G1 guardian protocol: hello/adopt/status/release + ledger",
            ok, f"connected={connected} adopt={ad.get('ok')} "
                f"release={rel.get('result')} kinds={recs}")
        jp.close()
        try:
            c.call("shutdown")
        except Exception:
            pass
    finally:
        guardian.terminate()
        try:
            guardian.wait(timeout=5)
        except Exception:
            pass


HELPER = r"""
import os, sys, time, traceback
sys.path.insert(0, r"{ui}")
OUT = os.environ["TELA_HELPER_OUT"]
def log(line):
    with open(OUT, "a", encoding="utf-8") as f:
        f.write(line + "\n")
        f.flush()
        os.fsync(f.fileno())
try:
    from scheduler.jobobject import JobProcess
    from scheduler.custody import GuardianClient
    code = "import time;print('H',flush=True);time.sleep(60)"
    jp = JobProcess([sys.executable, "-c", code], cwd=r"{ui}", env=os.environ.copy())
    jp.start()
    jp.proc.stdout.readline()
    c = GuardianClient()
    ok = False
    for _ in range(100):
        try:
            if c.connect():
                c.hello(os.getpid())
                ok = True
                break
        except Exception:
            pass
        time.sleep(0.1)
    if not ok:
        log("GUARDIAN_UNAVAILABLE")
        sys.exit(1)
    a = c.adopt("att_crash", int(jp.h_job), jp.pid, jp.creation_time)
    log("ADOPTED %s %d" % (bool(a.get("ok")), jp.pid))
    time.sleep(60)
except Exception:
    log("EXC " + traceback.format_exc().replace(chr(10), " | "))
    sys.exit(1)
"""


def test_crash_cleanup(ledger_path):
    """Kill the scheduler-side helper; guardian must terminate and write E1."""
    guardian = subprocess.Popen(
        [sys.executable, "-m", "scheduler.guardian"], cwd=str(UI),
        env={**os.environ, "TELA_CUSTODY_LEDGER": ledger_path},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    helper = None
    try:
        script = HELPER.format(ui=str(UI).replace("\\", "\\\\"))
        out_path = os.path.join(tempfile.mkdtemp(), "helper.out")
        env = {**os.environ, "TELA_HELPER_OUT": out_path}
        helper = subprocess.Popen([sys.executable, "-c", script], cwd=str(UI),
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, env=env)
        child_pid = 0
        adopted_ok = False
        first = ""
        deadline = time.time() + 15
        while time.time() < deadline:
            time.sleep(0.1)
            if not os.path.exists(out_path):
                continue
            text = Path(out_path).read_text(encoding="utf-8").strip()
            if not text:
                continue
            first = text
            for ln in text.splitlines():
                parts = ln.split()
                if len(parts) >= 3 and parts[0] == "ADOPTED":
                    adopted_ok = parts[1] == "True"
                    child_pid = int(parts[2])
                    break
            if adopted_ok:
                break
        subprocess.run(["taskkill", "/F", "/PID", str(helper.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        helper.wait(timeout=10)
        time.sleep(0.4)
        led = Ledger(ledger_path)
        done = wait_until(
            lambda: any(r.get("kind") == "cleanup_complete"
                        and r.get("attempt_id") == "att_crash"
                        for r in led.read_all()), 20)
        time.sleep(0.5)
        alive = pid_alive(child_pid) if child_pid else True
        ok = (adopted_ok and done and not alive)
        rec("G2 scheduler crash -> guardian terminates tree, writes E1",
            ok, f"adopted={adopted_ok} child={child_pid} alive_after={alive} "
                f"ledger_verified={led.verify()} first_line={first!r}")
    finally:
        if helper and helper.poll() is None:
            helper.kill()
        guardian.terminate()
        try:
            guardian.wait(timeout=5)
        except Exception:
            pass


def test_ledger_tamper_detected(ledger_path):
    """The ledger hash chain must notice a modified record."""
    led = Ledger(ledger_path)
    ok_before = led.verify()
    lines = Path(ledger_path).read_text(encoding="utf-8").splitlines()
    if not lines:
        rec("G3 ledger hash chain tamper detection", False, "empty ledger")
        return
    rec0 = json.loads(lines[0])
    rec0["kind"] = "tampered"
    lines[0] = json.dumps(rec0, ensure_ascii=False, sort_keys=True)
    Path(ledger_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok_after = Ledger(ledger_path).verify()
    rec("G3 ledger hash chain tamper detection", ok_before and not ok_after,
        f"before={ok_before} after_tamper={ok_after}")


def main():
    print("=" * 74)
    print("GUARDIAN TESTS (Phase 2a) - fake processes only")
    print("=" * 74)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        ledger_path = os.path.join(td, "ledger.jsonl")
        for fn in (test_protocol_and_release, test_crash_cleanup,
                   test_ledger_tamper_detected):
            try:
                fn(ledger_path)
            except Exception as exc:
                import traceback
                traceback.print_exc()
                rec(fn.__name__, False, f"EXCEPTION {type(exc).__name__}: {exc}")
    p = sum(1 for x in RES if x["ok"])
    print("=" * 74)
    print(f"GUARDIAN SUMMARY {p}/{len(RES)} passed")
    (HERE / "guardian_results.json").write_text(
        json.dumps(RES, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if p == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
