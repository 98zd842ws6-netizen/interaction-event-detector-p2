"""B1 revision tests: T-R1-1 .. T-R4-3 + T-R5.

All processes are FAKE (python -c / fake_tree.py / orphan_tree.py). No Tela
binary is ever executed, no GPU work is done. HTTP is a fake local server.

Run (from D:/aipower/tela/ui):
  D:\\aipower\\.venv\\Scripts\\python.exe -m scheduler.tests.revision_tests
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).parent
UI = HERE.parent.parent
sys.path.insert(0, str(UI))

import scheduler.gpuscheduler as gs               # noqa: E402
import scheduler.jobobject as jo                  # noqa: E402
import scheduler.whitelist as wl                  # noqa: E402
from scheduler.models import TaskRequest, TaskState            # noqa: E402
from scheduler.whitelist import (BuiltCommand, ExecChannel,    # noqa: E402
                                  ValidationError, assert_channel_invariants,
                                  channel_of, supported_operations,
                                  validate_and_build)

RESULTS = []
SERVE = [18901]          # per-test serve port counter
REAL_BUILD = gs.validate_and_build       # unpatched builder, kept for delegation


def record(name, ok, detail=""):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:600]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" :: {detail}" if detail else ""),
          flush=True)


def wait_until(pred, timeout=30.0, interval=0.05):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


# ---- fake commands (never Tela) ------------------------------------------

def sleeper(seconds=3.0):
    return [sys.executable, "-c",
            f"import time;print('GO',flush=True);time.sleep({seconds})"]


def beat_writer(mark, seconds=6.0, every=0.1):
    code = (
        "import sys,time\n"
        f"f=open(r'{mark}','a')\n"
        f"end=time.time()+{seconds}\n"
        "while time.time()<end:\n"
        " f.write('x'); f.flush(); time.sleep(0.1)\n"
    )
    return [sys.executable, "-c", code]


def marker_once(mark):
    code = (f"open(r'{mark}','w').write('ran')\n"
            "import time;time.sleep(3)\n")
    return [sys.executable, "-c", code]


def cli_built(req, argv):
    return BuiltCommand(argv=argv, task_type=req.task_type,
                        operation=req.operation,
                        output_path=str(wl.OUTPUTS_DIR / f"fake_{req.attempt_id}.mp4"),
                        channel=ExecChannel.CLI)


def serve_builder(port, serve_seconds=25.0, render_seconds=2.0):
    """Fake builder: fake serve process on `port`, fake render, real control."""
    def b(req):
        if req.operation == "serve_start":
            return BuiltCommand(argv=sleeper(serve_seconds), task_type=req.task_type,
                                operation=req.operation, output_path="",
                                channel=ExecChannel.SERVE_PROCESS, serve_port=port)
        if req.operation == "render":
            return cli_built(req, sleeper(render_seconds))
        return REAL_BUILD(req)     # serve_stop etc. must stay the real builder
    return b


def patch_builder(fn):
    """Patch the builder the scheduler actually calls (module-level name)."""
    old = gs.validate_and_build
    gs.validate_and_build = fn
    return old


def restore_builder(old):
    gs.validate_and_build = old


# ---- k32 proxy: spy / fault-inject real Win32 calls ----------------------

class K32Proxy:
    """Delegates to the real kernel32, but overrides chosen entry points."""

    def __init__(self, real, overrides=None):
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "_ov", overrides or {})
        object.__setattr__(self, "calls", {})

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        calls = object.__getattribute__(self, "calls")
        calls[name] = calls.get(name, 0) + 1
        ov = object.__getattribute__(self, "_ov")
        if name in ov:
            return ov[name]
        return getattr(object.__getattribute__(self, "_real"), name)


def install_k32(overrides):
    real = jo.k32
    proxy = K32Proxy(real, overrides)
    jo.k32 = proxy
    return proxy


def restore_k32():
    jo.k32 = _REAL_K32


_REAL_K32 = jo.k32


def pid_alive(pid):
    if not pid:
        return False
    h = jo.k32.OpenProcess(0x1000, False, int(pid))
    if not h or h == jo.INVALID_HANDLE_VALUE:
        return False
    import ctypes
    rc = ctypes.c_ulong()
    ok = jo.k32.GetExitCodeProcess(h, ctypes.byref(rc))
    jo.k32.CloseHandle(h)
    return bool(ok) and rc.value == 259


def new_sched(db_dir, name="s.db"):
    s = gs.Scheduler(os.path.join(db_dir, name), port=0)
    s.start()
    time.sleep(0.15)
    return s


def task(s, aid):
    return s.store.get(aid)


def event_time(s, aid, name):
    for e in s.store.events_for(aid, 100):
        if e["event"] == name:
            return e["at"]
    return None


# ---- fake /health server -------------------------------------------------

def start_health_server(ready_after=0):
    """ready_after=N means the first N calls return ready=false."""
    state = {"calls": 0}

    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            if self.path != "/health":
                self.send_error(404)
                return
            state["calls"] += 1
            ready = state["calls"] > ready_after
            body = json.dumps({"ready": ready,
                               "status": "ok" if ready else "loading"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port, state


# ---- T-R1 ----------------------------------------------------------------

def t_r1_1_serve_infer_build():
    """serve_infer must never produce a CLI render command."""
    req = TaskRequest(task_type="serve_infer", operation="serve_infer",
                      params={"prompt": "x", "frames": 5, "size": "640x384"})
    rejected, msg, ch = False, "", None
    try:
        built = validate_and_build(req)
        ch = built.channel
        argv = built.argv
    except ValidationError as exc:
        rejected = True
        msg = str(exc)
        argv = []
    else:
        msg = "unexpectedly built"
    # channel mapping itself must be HTTP, never CLI
    ch_map = channel_of("serve_infer")
    ok = (rejected and "HTTP transport not implemented" in msg
          and ch_map is ExecChannel.HTTP
          and "render" not in msg.lower().split("unavailable")[0])
    record("T-R1-1 serve_infer rejected at build time / never a CLI render command",
           ok, f"rejected={rejected} channel_map={ch_map.value} argv={argv} "
               f"error={msg}")


def t_r1_2_serve_infer_no_process():
    """Submitting serve_infer must not construct any JobProcess."""
    construct_calls = {"n": 0}
    real_jp = gs.JobProcess

    class NoProcess(real_jp):
        def __init__(self, *a, **k):
            construct_calls["n"] += 1
            raise AssertionError("JobProcess must not be constructed for serve_infer")

    gs.JobProcess = NoProcess
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            s = new_sched(td)
            r = s.submit({"operation": "serve_infer", "params": {"prompt": "x"}})
            # a control task also must not spawn a process
            r2 = s.submit({"operation": "serve_stop", "params": {}})
            wait_until(lambda: (task(s, r2["attempt_id"]).state
                                if r2.get("ok") else True) in ("success", "failed"),
                       timeout=10)
            ok = (not r.get("ok") and construct_calls["n"] == 0
                  and r2.get("ok") and task(s, r2["attempt_id"]).state == "success")
            record("T-R1-2 serve_infer / control tasks create NO child process", ok,
                   f"serve_infer_resp={r.get('error')} jobprocess_ctor_calls="
                   f"{construct_calls['n']} serve_stop_state="
                   f"{task(s, r2['attempt_id']).state if r2.get('ok') else 'n/a'}")
            s.shutdown()
    finally:
        gs.JobProcess = real_jp


def t_r1_3_channel_invariants():
    """Every operation declares a channel, and argv/http_plan agree with it."""
    problems = []
    for op in supported_operations():
        ch = channel_of(op)
        params = {}
        if op in ("render", "serve_start"):
            params = {"checkpoint": "minimax_h3_fl2va_pruned_int8_convrot.safetensors"}
        if op == "render":
            params["prompt"] = "x"
        req = TaskRequest(task_type="", operation=op, params=params)
        try:
            built = validate_and_build(req)
            assert_channel_invariants(built)
            if built.channel is not ch:
                problems.append(f"{op}: built channel {built.channel} != mapping {ch}")
        except ValidationError as exc:
            if op != "serve_infer":
                problems.append(f"{op}: unexpected rejection {exc}")
    # mutation checks: the invariants must actually bite
    for bad, label in (
        (BuiltCommand(argv=["x"], task_type="t", operation="o", output_path="",
                      channel=ExecChannel.HTTP), "HTTP with argv"),
        (BuiltCommand(argv=[], task_type="t", operation="o", output_path="",
                      channel=ExecChannel.CLI), "CLI without argv"),
        (BuiltCommand(argv=[], task_type="t", operation="o", output_path="",
                      channel=ExecChannel.CONTROL, http_plan={"x": 1}),
         "control with http_plan"),
    ):
        try:
            assert_channel_invariants(bad)
            problems.append(f"invariant not enforced: {label}")
        except ValidationError:
            pass
    ok = not problems
    record("T-R1-3 channel invariants hold for all operations (mutation-tested)",
           ok, f"operations={supported_operations()} problems={problems}")


# ---- T-R2 ----------------------------------------------------------------

def t_r2_1_cancel_running_then_next():
    """Cancel a running tree: four-fold confirmation before the next task runs."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        mark = os.path.join(td, "hb.txt")

        def builder(req):
            if req.params.get("prompt") == "x":
                return cli_built(req, [sys.executable, str(HERE / "fake_tree.py"),
                                       "parent", mark])
            return cli_built(req, sleeper(1.0))

        orig = patch_builder(builder)
        s = None
        try:
            s = new_sched(td)
            a1 = s.submit({"operation": "render", "params": {"prompt": "x"}})["attempt_id"]
            a2 = s.submit({"operation": "render", "params": {"prompt": "y"}})["attempt_id"]
            assert wait_until(lambda: task(s, a1).state == "running", 15)
            time.sleep(1.0)
            hb_before = os.path.getsize(mark) if os.path.exists(mark) else 0
            cr = s.cancel(a1)
            term = cr.get("termination") or {}
            hb_mid = os.path.getsize(mark) if os.path.exists(mark) else 0
            time.sleep(0.8)
            hb_after = os.path.getsize(mark) if os.path.exists(mark) else 0
            assert wait_until(lambda: task(s, a2).state in ("success", "failed"), 25)
            rec2 = task(s, a2)
            released_at = event_time(s, a1, "slot_released")
            ok = (cr.get("exit_confirmed") is True
                  and term.get("job_terminate_ok") is True
                  and term.get("job_wait") == 0
                  and term.get("active_processes") == 0
                  and term.get("direct_child_exit") not in (None, 259)
                  and rec2.state == "success"
                  and released_at is not None
                  and rec2.started_at >= released_at
                  and hb_mid == hb_after)
            record("T-R2-1 cancel RUNNING: 4x confirmation, next task after release",
                   ok, f"confirmed={cr.get('exit_confirmed')} term={term.get('detail')} "
                       f"a2={rec2.state} released_at={released_at} "
                       f"a2_started={rec2.started_at} heartbeat {hb_before}->"
                       f"{hb_mid}->{hb_after}")
        finally:
            if s:
                s.shutdown()
            restore_builder(orig)


def t_r2_2_timeout_path():
    """Timeout also releases only after the same confirmation."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        orig = patch_builder(lambda req: cli_built(req, sleeper(6.0)))
        try:
            s = new_sched(td)
            a1 = s.submit({"operation": "render", "params": {"prompt": "x"}})["attempt_id"]
            a2 = s.submit({"operation": "render", "params": {"prompt": "y"}})["attempt_id"]
            assert wait_until(lambda: task(s, a1).state == "running", 15)
            with s._lock:
                s._running.timeout_s = 0.6
            assert wait_until(lambda: task(s, a1).state == "failed", 25)
            rec1 = task(s, a1)
            assert wait_until(lambda: task(s, a2).state in ("success", "failed"), 30)
            rec2 = task(s, a2)
            released_at = event_time(s, a1, "slot_released")
            ok = ("timeout after" in rec1.error and rec1.state == "failed"
                  and released_at is not None
                  and rec2.started_at >= released_at
                  and event_time(s, a1, "termination_unconfirmed") is None)
            record("T-R2-2 timeout: FAILED only after confirmed tree exit", ok,
                   f"state={rec1.state} error={rec1.error[:120]} "
                   f"released_at={released_at} a2_started={rec2.started_at} "
                   f"a2={rec2.state}")
            s.shutdown()
        finally:
            restore_builder(orig)


def t_r2_3_terminate_failure_injection():
    """TerminateJobObject returning FALSE must hold the slot (fail closed)."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        real_terminate = jo.k32.TerminateJobObject
        install_k32({"TerminateJobObject": lambda h, c: 0})
        orig = patch_builder(lambda req: cli_built(req, sleeper(6.0)))
        s = None
        try:
            s = new_sched(td)
            a1 = s.submit({"operation": "render", "params": {"prompt": "x"}})["attempt_id"]
            a2 = s.submit({"operation": "render", "params": {"prompt": "y"}})["attempt_id"]
            assert wait_until(lambda: task(s, a1).state == "running", 15)
            with s._lock:
                att = s._running
            cr = s.cancel(a1)
            rec1 = task(s, a1)
            time.sleep(1.5)
            rec2 = task(s, a2)
            ok = (cr.get("exit_confirmed") is False
                  and rec1.state == "failed"
                  and "termination unconfirmed" in rec1.error
                  and s._running is att
                  and rec2.state == "queued")
            record("T-R2-3 TerminateJobObject FALSE -> unconfirmed, slot held, no "
                   "next task", ok,
                   f"exit_confirmed={cr.get('exit_confirmed')} state={rec1.state} "
                   f"error={rec1.error[:140]} slot_held={s._running is att} "
                   f"a2={rec2.state}")
            # cleanup: the direct child was killed by the TerminateProcess fallback
            att.jp.close()
        finally:
            restore_builder(orig)
            restore_k32()
            if s:
                s.shutdown()
            jo.k32.TerminateJobObject = real_terminate


def t_r2_4_orphan_grandchild():
    """Direct child exited rc=0 but the Job still had an active process."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        mark = os.path.join(td, "hb.txt")
        orig = patch_builder(lambda req: cli_built(
            req, [sys.executable, str(HERE / "orphan_tree.py"), "parent", mark]))
        try:
            s = new_sched(td)
            a1 = s.submit({"operation": "render", "params": {"prompt": "x"}})["attempt_id"]
            assert wait_until(lambda: task(s, a1).state in
                              ("success", "failed", "cancelled"), 25)
            rec1 = task(s, a1)
            hb1 = os.path.getsize(mark) if os.path.exists(mark) else 0
            time.sleep(0.8)
            hb2 = os.path.getsize(mark) if os.path.exists(mark) else 0
            orphan_evt = event_time(s, a1, "orphan_processes")
            ok = (rec1.state == "failed"
                  and "remained active" in rec1.error
                  and orphan_evt is not None
                  and hb1 > 0 and hb1 == hb2)
            record("T-R2-4 grandchild residual: not SUCCESS, leftovers confirmed "
                   "dead before release", ok,
                   f"state={rec1.state} error={rec1.error[:160]} "
                   f"orphan_event={orphan_evt is not None} heartbeat {hb1}->{hb2}")
            s.shutdown()
        finally:
            restore_builder(orig)


# ---- T-R3 ----------------------------------------------------------------

def t_r3_1_suspended_then_resume():
    """marker must not exist when assign/resume happen; visible only after."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        mark = os.path.join(td, "marker.txt")
        spy = {"marker_at_assign": None, "marker_at_resume": None,
               "assign_calls": 0, "resume_calls": 0}
        real_assign = jo.k32.AssignProcessToJobObject
        real_resume = jo.k32.ResumeThread

        def assign_hook(h_job, h_proc):
            spy["assign_calls"] += 1
            spy["marker_at_assign"] = os.path.exists(mark)
            return real_assign(h_job, h_proc)

        def resume_hook(h_thread):
            spy["resume_calls"] += 1
            spy["marker_at_resume"] = os.path.exists(mark)
            return real_resume(h_thread)

        install_k32({"AssignProcessToJobObject": assign_hook,
                     "ResumeThread": resume_hook})
        orig = patch_builder(lambda req: cli_built(req, beat_writer(mark, 6.0)))
        try:
            s = new_sched(td)
            a1 = s.submit({"operation": "render", "params": {"prompt": "x"}})["attempt_id"]
            assert wait_until(lambda: task(s, a1).state == "running", 15)
            time.sleep(0.6)
            grew = os.path.getsize(mark) if os.path.exists(mark) else 0
            cr = s.cancel(a1)
            time.sleep(0.5)
            frozen1 = os.path.getsize(mark) if os.path.exists(mark) else 0
            time.sleep(0.6)
            frozen2 = os.path.getsize(mark) if os.path.exists(mark) else 0
            ok = (spy["assign_calls"] == 1 and spy["resume_calls"] == 1
                  and spy["marker_at_assign"] is False
                  and spy["marker_at_resume"] is False
                  and grew > 0 and frozen1 == frozen2
                  and cr.get("exit_confirmed") is True)
            record("T-R3-1 assign happens while suspended; output only after "
                   "ResumeThread", ok,
                   f"assign_calls={spy['assign_calls']} resume_calls="
                   f"{spy['resume_calls']} marker@assign={spy['marker_at_assign']} "
                   f"marker@resume={spy['marker_at_resume']} grew={grew} "
                   f"frozen={frozen1}/{frozen2} confirmed={cr.get('exit_confirmed')}")
            s.shutdown()
        finally:
            restore_builder(orig)
            restore_k32()


def t_r3_2_assign_failure():
    """Assign FALSE: never resumed, no marker, CustodyError, task FAILED."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        mark = os.path.join(td, "marker.txt")
        spy = {"resume_calls": 0, "assign_calls": 0}
        real_resume = jo.k32.ResumeThread

        def resume_hook(h_thread):
            spy["resume_calls"] += 1
            return real_resume(h_thread)

        install_k32({"AssignProcessToJobObject": lambda h_job, h_proc: 0,
                     "ResumeThread": resume_hook})
        created = []
        real_jp = gs.JobProcess

        class Spy(real_jp):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                created.append(self)

        gs.JobProcess = Spy
        orig = patch_builder(lambda req: cli_built(req, marker_once(mark)))
        try:
            s = new_sched(td)
            a1 = s.submit({"operation": "render", "params": {"prompt": "x"}})["attempt_id"]
            assert wait_until(lambda: task(s, a1).state in ("failed", "success"), 20)
            rec1 = task(s, a1)
            pid = created[0].pid if created else 0
            time.sleep(0.4)
            ok = (rec1.state == "failed" and "custody failed" in rec1.error
                  and spy["resume_calls"] == 0
                  and not os.path.exists(mark)
                  and not pid_alive(pid))
            record("T-R3-2 AssignProcessToJobObject FALSE -> fail closed, no "
                   "ResumeThread, no marker", ok,
                   f"state={rec1.state} error={rec1.error[:150]} "
                   f"resume_calls={spy['resume_calls']} marker_exists="
                   f"{os.path.exists(mark)} pid={pid} alive={pid_alive(pid)}")
            s.shutdown()
        finally:
            restore_builder(orig)
            gs.JobProcess = real_jp
            restore_k32()


def t_r3_3_no_racy_fallback():
    """Production path is strict; the racy mode must not appear in the scheduler."""
    src = (Path(gs.__file__)).read_text(encoding="utf-8")
    default_ok = jo.JobProcess(["x"], cwd="", env={}).strict_suspend is True
    bad_default = jo.JobProcess(["x"], cwd="", env={}, strict_suspend=False).strict_suspend
    created = []
    real_jp = gs.JobProcess

    class Spy(real_jp):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            created.append(self)

    gs.JobProcess = Spy
    orig = patch_builder(lambda req: cli_built(req, sleeper(2.0)))
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            s = new_sched(td)
            a1 = s.submit({"operation": "render", "params": {"prompt": "x"}})["attempt_id"]
            assert wait_until(lambda: task(s, a1).state == "running", 15)
            runtime_strict = bool(created) and all(p.strict_suspend is True for p in created)
            ok = (default_ok and bad_default is False and runtime_strict
                  and "strict_suspend=True" in src
                  and "strict_suspend=False" not in src
                  and "NONSTRICT" not in src)
            record("T-R3-3 strict custody is the only scheduler mode (no racy "
                   "fallback)", ok,
                   f"default={default_ok} explicit_false={bad_default} "
                   f"runtime_strict={runtime_strict} "
                   f"src_has_strict_true={'strict_suspend=True' in src} "
                   f"src_has_false={'strict_suspend=False' in src}")
            s.shutdown()
    finally:
        restore_builder(orig)
        gs.JobProcess = real_jp


# ---- T-R4 ----------------------------------------------------------------

def t_r4_1_serve_readiness_gate():
    """Owner is set only after /health says ready && status==ok."""
    srv, port, state = start_health_server(ready_after=4)
    real_listen = gs.port_is_listening
    gs.port_is_listening = lambda *a, **k: False

    builder = serve_builder(port, serve_seconds=25.0)

    orig = patch_builder(builder)
    s = None
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            s = new_sched(td)
            a1 = s.submit({"operation": "serve_start",
                           "params": {"health_timeout_s": 30}})["attempt_id"]
            time.sleep(0.7)   # health still false
            owner_early = s.state().get("serve_owner")
            progressed = wait_until(lambda: s.state().get("serve_owner") is not None, 30)
            st = s.state()
            owner = st.get("serve_owner") or {}
            alive = pid_alive(owner.get("pid"))
            ok = (owner_early is None and progressed and st.get("serve_session_id")
                  and owner.get("operation") == "serve_start" and alive
                  and state["calls"] >= 5)
            record("T-R4-1 serve owner appears only after /health ready", ok,
                   f"owner_before_ready={owner_early} became_owner={progressed} "
                   f"health_calls={state['calls']} session={bool(st.get('serve_session_id'))} "
                   f"serve_pid_alive={alive}")

            # stop it through the queued control task (plan A)
            r = s.serve_stop()
            wait_until(lambda: s.state().get("serve_owner") is None, 25)
            after = s.state()
            ok2 = (r.get("ok") and r.get("async") and after.get("serve_owner") is None
                   and not pid_alive(owner.get("pid")))
            record("T-R4-1b serve_stop queued as control task and confirmed", ok2,
                   f"resp={ {k: r.get(k) for k in ('ok','state','async','attempt_id')} } "
                   f"owner_after={after.get('serve_owner')} pid_alive="
                   f"{pid_alive(owner.get('pid'))}")
            s.shutdown()
            s = None

        # port already taken -> refuse, never adopt a foreign serve
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td2:
            gs.port_is_listening = lambda *a, **k: True
            orig2 = patch_builder(builder)
            try:
                s = new_sched(td2)
                a2 = s.submit({"operation": "serve_start",
                               "params": {"health_timeout_s": 10}})["attempt_id"]
                wait_until(lambda: task(s, a2).state == "failed", 15)
                rec = task(s, a2)
                okp = ("already has a listener" in rec.error
                       and s.state().get("serve_owner") is None)
                record("T-R4-1c serve_start refused when the port is already taken",
                       okp, f"state={rec.state} error={rec.error[:140]}")
            finally:
                restore_builder(orig2)
                if s:
                    s.shutdown()
    finally:
        if s:
            s.shutdown()
        restore_builder(orig)
        gs.port_is_listening = real_listen
        srv.shutdown()
        srv.server_close()


def t_r4_2_serve_readiness_timeout():
    """/health never ready: task FAILED, tree confirmed dead, no owner."""
    srv, port, state = start_health_server(ready_after=10 ** 6)
    real_listen = gs.port_is_listening
    gs.port_is_listening = lambda *a, **k: False
    created = []
    real_jp = gs.JobProcess

    class Spy(real_jp):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            created.append(self)

    def builder(req):
        if req.operation == "serve_start":
            return BuiltCommand(argv=sleeper(30.0), task_type=req.task_type,
                                operation=req.operation, output_path="",
                                channel=ExecChannel.SERVE_PROCESS, serve_port=port)
        return REAL_BUILD(req)

    gs.JobProcess = Spy
    orig = patch_builder(builder)
    s = None
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            s = new_sched(td)
            a1 = s.submit({"operation": "serve_start",
                           "params": {"health_timeout_s": 5}})["attempt_id"]
            wait_until(lambda: task(s, a1).state == "failed", 25)
            rec = task(s, a1)
            pid = created[0].pid if created else 0
            time.sleep(0.3)
            ok = (rec.state == "failed" and "serve not ready" in rec.error
                  and s.state().get("serve_owner") is None
                  and not pid_alive(pid))
            record("T-R4-2 serve readiness timeout: FAILED, tree terminated, no owner",
                   ok, f"state={rec.state} error={rec.error[:160]} "
                       f"owner={s.state().get('serve_owner')} pid={pid} "
                       f"alive={pid_alive(pid)}")
            s.shutdown()
            s = None
    finally:
        if s:
            s.shutdown()
        restore_builder(orig)
        gs.JobProcess = real_jp
        gs.port_is_listening = real_listen
        srv.shutdown()
        srv.server_close()


def t_r4_3_serve_stop_serial():
    """serve_stop while the slot is busy: owner survives until the queue drains."""
    srv, port, state = start_health_server(ready_after=0)
    real_listen = gs.port_is_listening
    gs.port_is_listening = lambda *a, **k: False

    def builder(req):
        if req.operation == "serve_start":
            return BuiltCommand(argv=sleeper(30.0), task_type=req.task_type,
                                operation=req.operation, output_path="",
                                channel=ExecChannel.SERVE_PROCESS, serve_port=port)
        if req.operation == "render":
            return cli_built(req, sleeper(2.5))
        return REAL_BUILD(req)

    orig = patch_builder(builder)
    s = None
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            s = new_sched(td)
            a_srv = s.submit({"operation": "serve_start",
                              "params": {"health_timeout_s": 20}})["attempt_id"]
            assert wait_until(lambda: s.state().get("serve_owner") is not None, 25)
            owner_pid = (s.state().get("serve_owner") or {}).get("pid")

            # Simulate the future HTTP serve_infer holding the GPU slot: B1
            # refuses serve_infer at submit, so the conflict predicate is the
            # only thing standing between a render and a live serve owner.
            real_conflict = s._serve_conflict
            s._serve_conflict = lambda req: False
            a_busy = s.submit({"operation": "render",
                               "params": {"prompt": "busy"}})["attempt_id"]
            assert wait_until(lambda: task(s, a_busy).state == "running", 15)

            r = s.serve_stop()
            ctrl_id = r.get("attempt_id")
            time.sleep(0.4)
            owner_during = s.state().get("serve_owner")
            ctrl_during = task(s, ctrl_id).state if ctrl_id else None
            alive_during = pid_alive(owner_pid)
            assert wait_until(lambda: task(s, a_busy).state in ("success", "failed"), 30)
            assert wait_until(lambda: task(s, ctrl_id).state in ("success", "failed"), 30)
            ctrl_after = task(s, ctrl_id).state
            owner_after = s.state().get("serve_owner")
            alive_after = pid_alive(owner_pid)
            s._serve_conflict = real_conflict
            ok = (r.get("ok") and r.get("async")
                  and owner_during is not None and ctrl_during == "queued"
                  and alive_during
                  and ctrl_after == "success"
                  and owner_after is None and not alive_after)
            record("T-R4-3 serve_stop is serialized: owner intact until infer "
                   "finishes", ok,
                   f"stop_resp_async={r.get('async')} owner_during={bool(owner_during)} "
                   f"ctrl_during={ctrl_during} serve_alive_during={alive_during} "
                   f"ctrl_after={ctrl_after} owner_after={owner_after} "
                   f"serve_alive_after={alive_after}")
            s.shutdown()
            s = None
    finally:
        if s:
            s.shutdown()
        restore_builder(orig)
        gs.port_is_listening = real_listen
        srv.shutdown()
        srv.server_close()


# ---- T-R5 ----------------------------------------------------------------

OLD_SERVICES_BASELINE_SHA16 = {
    "ui/server.py": "cc58724efb6ea601",
    "ui/refjob.py": "97dd0728d52e502d",
    "ui/longjob.py": "ae67ec66a4df3efe",
    "ui/windowjob.py": "54592d4fc2ca13ea",
    "ui/colorjob.py": "3404e136af8926e6",
}


def t_r5_old_services_unchanged():
    rows, bad = [], []
    for rel, base in OLD_SERVICES_BASELINE_SHA16.items():
        p = Path(UI).parent / rel
        if not p.is_file():
            bad.append(f"{rel}: missing")
            continue
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        same = h[:16] == base
        rows.append(f"{rel}={h[:16]}{'' if same else ' != ' + base}")
        if not same:
            bad.append(f"{rel}: {h[:16]} != {base}")
    record("T-R5 old five services UNCHANGED (SHA256 vs B1 baseline)", not bad,
           "; ".join(rows) if not bad else "; ".join(bad))


# ---- runner --------------------------------------------------------------

def main():
    print("=" * 78)
    print("B1 REVISION TESTS (T-R1..T-R5) - fake processes only, NO Tela, NO GPU")
    print("=" * 78)
    for fn in [
        t_r1_1_serve_infer_build,
        t_r1_2_serve_infer_no_process,
        t_r1_3_channel_invariants,
        t_r2_1_cancel_running_then_next,
        t_r2_2_timeout_path,
        t_r2_3_terminate_failure_injection,
        t_r2_4_orphan_grandchild,
        t_r3_1_suspended_then_resume,
        t_r3_2_assign_failure,
        t_r3_3_no_racy_fallback,
        t_r4_1_serve_readiness_gate,
        t_r4_2_serve_readiness_timeout,
        t_r4_3_serve_stop_serial,
        t_r5_old_services_unchanged,
    ]:
        t0 = time.time()
        try:
            fn()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            record(fn.__name__, False, f"EXCEPTION {type(exc).__name__}: {exc}")
        print(f"    ({time.time() - t0:.1f}s)", flush=True)
    passed = sum(1 for r in RESULTS if r["ok"])
    print("=" * 78)
    print(f"REVISION SUMMARY {passed}/{len(RESULTS)} passed")
    print("=" * 78)
    out = HERE / "revision_results.json"
    out.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2), encoding="utf-8")
    print("results ->", out)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
