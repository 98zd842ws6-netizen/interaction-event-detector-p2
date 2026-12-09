"""GPU Scheduler core service (B1 + revision).

C师 B1 requirements implemented here:
  1. NO submit(cmd). Structured requests only; scheduler validates and builds argv.
  2. Global FIFO queue, concurrency = 1. Every inference request holds a GPU slot.
     serve is uniquely managed here; CLI fallback is forbidden while serve lives.
     Cancelling one serve inference never kills the shared serve process.
  3. SQLite persistence, crash recovery, identity-aware STARTING/RUNNING handling.
  4. Every process is wrapped in JobProcess (Job Object) before it may run.
  6. Per-type timeouts (see timeouts.py).
  7. fail closed: no direct-Tela path exists in this module or in client.py.
  8. job_id vs attempt_id separated; retries use a new attempt_id via the same FIFO.
  9. Single-pipe stderr=STDOUT logging with raw bytes + error tail.

Revision invariants (see README_FOR_DEEPSEEK.md):
  R1  every attempt is dispatched by its explicit ExecChannel; serve_infer would
      use HTTP only and is rejected while the HTTP transport does not exist.
  R2  the GPU slot is freed by exactly one function, _release_slot(), and only
      after the Job tree exit was OBSERVED (TerminationReport.confirmed).
  R3  JobProcess is always created with strict_suspend=True on this path.
  §6  serve_start only becomes owner after /health says ready && status==ok;
      serve_stop is queued as a control task (plan A) instead of killing inline.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from . import __version__
from .db import Store, params_to_json
from .custody import GuardianClient, GuardianUnavailable
from .jobobject import CustodyError, JobProcess, TerminationReport
from .ledger import Ledger
from .logutil import SinglePipeLog, tail_of_file
from .models import (TaskRecord, TaskRequest, TaskState, TERMINAL_STATES, new_id)
from .timeouts import compute_timeout
from .whitelist import (ExecChannel, LOGS_DIR, PROJECT_ROOT, ValidationError,
                        assert_channel_invariants, validate_and_build,
                        supported_operations)

HOST = "127.0.0.1"
DEFAULT_PORT = 8790

# Fields that would let a caller smuggle an arbitrary command. Hard-rejected.
_FORBIDDEN_FIELDS = {"cmd", "command", "argv", "args", "shell", "exe", "script"}

# serve health policy (mirrors ui/longjob.py:203-209,246)
SERVE_HEALTH_TIMEOUT_S = 180
SERVE_HEALTH_POLL_S = 0.5


# ---- small IO helpers (module level so tests can monkeypatch them) --------

def port_is_listening(host: str, port: int, timeout: float = 0.5) -> bool:
    """True when something already accepts TCP connections on host:port."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def fetch_serve_health(host: str, port: int, timeout: float = 3.0) -> Optional[Dict[str, Any]]:
    """GET /health from a serve process. Returns None when unreachable/invalid."""
    try:
        with urllib.request.urlopen(f"http://{host}:{int(port)}/health",
                                    timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def serve_health_ready(payload: Optional[Dict[str, Any]]) -> bool:
    """Same readiness rule the working long-video path already uses."""
    return bool(payload) and payload.get("ready") is True and payload.get("status") == "ok"


class Scheduler:
    def __init__(self, db_path: str, port: int = DEFAULT_PORT):
        self.port = port
        self.store = Store(db_path)
        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self._queue: deque[TaskRequest] = deque()
        self._running: Optional[RunningAttempt] = None
        self._serve_owner: Optional[RunningAttempt] = None
        self._serve_session_id = ""
        self._stop = threading.Event()
        self._dispatcher = threading.Thread(target=self._dispatch_loop,
                                            name="sched-dispatch", daemon=True)
        self._watchdog = threading.Thread(target=self._watch_loop,
                                          name="sched-watchdog", daemon=True)
        self._guardian: Optional[GuardianClient] = None
        self._guardian_tried = False
        self.ledger = Ledger(os.environ.get("TELA_CUSTODY_LEDGER"))
        active_before = self.store.by_state([TaskState.STARTING, TaskState.RUNNING,
                                             TaskState.TERMINATING])
        missing = [r.attempt_id for r in active_before
                   if not self._ledger_evidence(r.attempt_id)]
        self._recovery_blocked = bool(missing)
        self._blocked_reason = (
            "scheduler restarted with an unresolved attempt and no guardian-verified "
            "exit evidence: " + ", ".join(missing[:5]) if missing else "")
        self._recovery = self.store.recover()
        # Re-queue only QUEUED records; STARTING/RUNNING were marked INTERRUPTED.
        for rec in self.store.by_state([TaskState.QUEUED]):
            try:
                req = TaskRequest(
                    task_type=rec.task_type, operation=rec.operation,
                    params=json.loads(rec.params_json or "{}"),
                    job_id=rec.job_id, attempt_id=rec.attempt_id,
                    requester="recovered",
                )
                self._queue.append(req)
            except Exception:
                pass

    def _ledger_evidence(self, attempt_id: str):
        try:
            if not self.ledger.verify():
                return None
            return self.ledger.cleanup_complete(attempt_id)
        except Exception:
            return None

    def guardian(self) -> Optional[GuardianClient]:
        if self._guardian is not None:
            return self._guardian
        if self._guardian_tried:
            return None
        self._guardian_tried = True
        client = GuardianClient(timeout=5.0)
        if not client.connect():
            import subprocess as _sp
            try:
                _sp.Popen([sys.executable, "-m", "scheduler.guardian"],
                          cwd=str(PROJECT_ROOT / "ui"), env=os.environ.copy(),
                          stdout=_sp.DEVNULL, stderr=_sp.DEVNULL,
                          creationflags=0x08000000)
            except Exception:
                return None
            for _ in range(50):
                if client.connect():
                    break
                time.sleep(0.1)
        if not client.connect():
            return None
        try:
            hello = client.hello(os.getpid())
        except GuardianUnavailable:
            return None
        if not hello.get("ok"):
            return None
        self._guardian = client
        return client

    # ---- public API ------------------------------------------------------

    def start(self) -> None:
        self.guardian()
        self._dispatcher.start()
        self._watchdog.start()

    def shutdown(self) -> None:
        """Stop threads, then terminate every attempt WITH confirmation."""
        self._stop.set()
        with self._cv:
            self._cv.notify_all()
        for t in (self._dispatcher, self._watchdog):
            if t.is_alive() and t is not threading.current_thread():
                t.join(timeout=5.0)
        with self._lock:
            attempts = [a for a in (self._running, self._serve_owner) if a]
        for att in attempts:
            rep = att.exit_report or att.terminate()
            att.exit_report = rep
            self.store.event(att.attempt_id, att.job_id, "shutdown_terminate",
                             rep.summary())
            if rep.confirmed:
                att.close()
            else:
                # Never claim a clean shutdown we could not prove.
                self.store.set_state(att.attempt_id, TaskState.FAILED,
                                     error=f"shutdown: termination unconfirmed: {rep.summary()}",
                                     returncode=-1)
                self.store.event(att.attempt_id, att.job_id,
                                 "shutdown_unconfirmed", rep.summary())
        g = self._guardian
        if g is not None:
            try:
                g.call("shutdown")
            except Exception:
                pass
            g.close()
            self._guardian = None
        self.store.close()

    def submit(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Accept a structured task request. Raw commands are rejected."""
        if not isinstance(body, dict):
            return self._err("body must be a JSON object")
        bad = _FORBIDDEN_FIELDS.intersection(body.keys())
        if bad:
            return self._err(f"forbidden fields (raw command not accepted): {sorted(bad)}")

        try:
            req = TaskRequest.from_dict(body)
        except Exception as exc:
            return self._err(f"invalid request: {exc}")

        if self._recovery_blocked and req.operation in ("render", "serve_start"):
            return self._err("recovery blocked: " + self._blocked_reason)

        try:
            built = validate_and_build(req)
        except ValidationError as exc:
            return self._err(f"validation failed: {exc}")
        except Exception as exc:
            return self._err(f"validation error: {exc}")

        # R1: reject a channel that cannot actually run, before touching the DB,
        # so no permanent "queued" record can be created for it.
        if built.channel is ExecChannel.HTTP:
            return self._err("validation failed: serve_infer HTTP transport not "
                             "implemented; operation unavailable")
        if built.channel is ExecChannel.CONTROL and req.operation != "serve_stop":
            return self._err(f"control channel is reserved; operation rejected: {req.operation}")
        if req.operation == "serve_infer":
            # defensive: validate_and_build already refuses this operation
            return self._err("serve_infer unavailable: HTTP transport not implemented")

        timeout_s = compute_timeout(built.operation, req.params, built.timeout_override)
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        log_path = str(LOGS_DIR / f"sched_{req.attempt_id}.log")

        rec = TaskRecord(
            attempt_id=req.attempt_id, job_id=req.job_id,
            task_type=built.task_type, operation=req.operation,
            params_json=params_to_json(req.params),
            state=TaskState.QUEUED.value, created_at=time.time(),
            log_path=log_path, output_path=built.output_path,
            timeout_s=timeout_s,
        )
        self.store.insert(rec)

        with self._cv:
            self._queue.append(req)
            self._cv.notify_all()

        out = {"ok": True, "attempt_id": req.attempt_id, "job_id": req.job_id,
               "state": "queued", "queue_position": len(self._queue),
               "channel": built.channel.value}
        if built.channel is ExecChannel.CONTROL:
            out["async"] = True
            out["note"] = "control task queued; poll /api/tasks/<attempt_id>"
        return out

    def status(self, attempt_id: str) -> Dict[str, Any]:
        rec = self.store.get(attempt_id)
        if not rec:
            return self._err("unknown attempt_id", code=404)
        d = rec.to_dict()
        d["events"] = self.store.events_for(attempt_id, 20)
        return {"ok": True, "task": d}

    def cancel(self, attempt_id: str) -> Dict[str, Any]:
        rec = self.store.get(attempt_id)
        if not rec:
            return self._err("unknown attempt_id", code=404)
        if not self.store.request_cancel(attempt_id):
            return {"ok": True, "note": "already terminal", "state": rec.state}

        with self._cv:
            # Cancel a queued task: remove from queue, never starts Tela.
            for q_req in list(self._queue):
                if q_req.attempt_id == attempt_id:
                    self._queue.remove(q_req)
                    self.store.set_state(attempt_id, TaskState.CANCELLED,
                                         error="cancelled while queued")
                    self._cv.notify_all()
                    return {"ok": True, "state": "cancelled", "phase": "queued"}

            att = self._running if self._running and self._running.attempt_id == attempt_id else None
            if att:
                # The canceller owns the release from here on; the watchdog must
                # not "helpfully" release the slot while termination is pending.
                att.terminating = True

        if att:
            # R2: terminate, then release ONLY through _release_slot().
            rep = att.terminate()
            ok_release = self._release_slot(
                att, TaskState.CANCELLED, error="cancelled while running",
                returncode=-1)
            return {"ok": True,
                    "state": "cancelled" if ok_release else "failed",
                    "phase": "running",
                    "exit_confirmed": bool(rep and rep.confirmed),
                    "termination": rep.to_dict() if rep else None,
                    "serve_untouched": att.is_serve_infer}

        return {"ok": True, "note": "cancel flag set", "state": "requested"}

    def serve_stop(self) -> Dict[str, Any]:
        """Plan A: queue an internal control task instead of killing inline.

        The control task runs only when the single GPU slot is free, terminates
        the owner with R2 confirmation, and clears owner/session only after that
        confirmation succeeds.
        """
        req = TaskRequest(task_type="serve_stop", operation="serve_stop",
                          params={}, requester="api:serve_stop")
        res = self.submit(req.to_dict())
        if res.get("ok"):
            res["http_status"] = 202
            res["note"] = "serve_stop queued; poll /api/tasks/<attempt_id>"
        return res

    def state(self) -> Dict[str, Any]:
        with self._lock:
            running = self._running
            d = {
                "ok": True,
                "version": __version__,
                "concurrency": 1,
                "queue_length": len(self._queue),
                "queue": [r.attempt_id for r in list(self._queue)[:20]],
                "running": running.summary() if running else None,
                "slot_held_unconfirmed": bool(
                    running and running.released and not running.exit_confirmed),
                "serve_owner": self._serve_owner.summary() if self._serve_owner else None,
                "serve_session_id": self._serve_session_id,
                "recovery": self._recovery,
                "recovery_state": "BLOCKED" if self._recovery_blocked else "NORMAL",
                "gpu_tasks_enabled": not self._recovery_blocked,
                "blocked_reason": self._blocked_reason,
                "supported_operations": supported_operations(),
                "channels": {op: _channel_name(op) for op in supported_operations()},
                "tela_path": str(self._tela_path()),
            }
        return d

    @staticmethod
    def _tela_path() -> Path:
        from .whitelist import TELA_EXE
        return TELA_EXE

    # ---- serve admission ------------------------------------------------

    def _serve_conflict(self, req: TaskRequest) -> bool:
        """CLI fallback is forbidden while a shared serve process is alive.

        serve_infer / serve_stop are never blocked here: serve_infer is refused
        earlier (HTTP transport missing) and serve_stop is a queued control task.
        """
        if not self._serve_owner:
            return False
        if req.operation in ("serve_infer", "serve_stop"):
            return False
        return True  # render / serve_start while serve alive -> reject

    def serve_infer_preconditions(self) -> Tuple[bool, str]:
        """Gate that a future HTTP channel MUST pass before any inference.

        owner exists + owner healthy + session id matches + channel HTTP.
        B1 has no HTTP transport, so this is currently informational only.
        """
        owner = self._serve_owner
        if not owner:
            return False, "no serve owner"
        if not self._serve_session_id:
            return False, "no serve session id"
        port = owner.serve_port or 0
        if not port:
            return False, "serve owner has no port"
        if not serve_health_ready(fetch_serve_health(HOST, port)):
            return False, "serve /health not ready"
        return True, ""

    # ---- dispatch --------------------------------------------------------

    def _dispatch_loop(self) -> None:
        while not self._stop.is_set():
            with self._cv:
                while not self._queue and not self._stop.is_set():
                    self._cv.wait(timeout=0.5)
                if self._stop.is_set():
                    return
                if self._running is not None:
                    self._cv.wait(timeout=0.3)
                    continue

                req = self._queue[0]
                if self._serve_conflict(req):
                    self._queue.popleft()
                    self.store.set_state(req.attempt_id, TaskState.FAILED,
                                         error="serve active: CLI fallback forbidden",
                                         returncode=-1)
                    self._cv.notify_all()
                    continue

                self._queue.popleft()
                att = RunningAttempt(self, req)
                self._running = att

            try:
                ok = att.launch()
            except Exception as exc:            # never let the dispatcher die
                att.launch_error = f"launch exception: {type(exc).__name__}: {exc}"
                att.traceback_text = traceback.format_exc()
                ok = False
                self.store.event(att.attempt_id, att.job_id, "launch_exception",
                                 att.launch_error)

            if not ok:
                self._release_slot(att, TaskState.FAILED,
                                   error=att.launch_error or "launch failed",
                                   returncode=-1)
            elif att.channel is ExecChannel.CONTROL:
                self._finish_control(att)
            elif att.is_serve_start:
                self._finish_serve_start(att)
            # else: a normal process is RUNNING; the watchdog finishes it.

            with self._cv:
                self._cv.notify_all()

    def _finish_control(self, att: "RunningAttempt") -> None:
        """Execute a queued serve_stop control task."""
        with self._lock:
            owner = self._serve_owner
        if owner is None:
            att.exit_report = TerminationReport(
                confirmed=True, mode="normal_exit", job_terminate_ok=None,
                active_processes=0, direct_child_exit=0,
                detail="no serve owner; nothing to stop")
            self.store.event(att.attempt_id, att.job_id, "serve_stop_noop",
                             "no serve owner")
            self._release_slot(att, TaskState.SUCCESS, error="", returncode=0)
            return

        rep = owner.terminate()              # R2 confirmation, not a bare kill
        att.exit_report = rep
        if rep.confirmed:
            with self._cv:
                if self._serve_owner is owner:
                    self._serve_owner = None
                    self._serve_session_id = ""
                self._cv.notify_all()
            self.store.set_state(
                owner.attempt_id, TaskState.FAILED,
                error=f"serve stopped by queued control task {att.attempt_id}",
                returncode=rep.direct_child_exit)
            self.store.event(owner.attempt_id, owner.job_id, "serve_stop_confirmed",
                             rep.summary())
            owner.close()
            self._release_slot(att, TaskState.SUCCESS, error="", returncode=0)
        else:
            self.store.event(owner.attempt_id, owner.job_id,
                             "serve_stop_unconfirmed", rep.summary())
            self._release_slot(
                att, TaskState.FAILED,
                error=f"serve stop unconfirmed: {rep.summary()}", returncode=-1)

    def _finish_serve_start(self, att: "RunningAttempt") -> None:
        """Health-gate the serve owner (§6.1). Owner is set only when ready."""
        if att.exit_report is not None and not att.exit_report.confirmed:
            # launch() already attempted a confirmed termination and failed.
            self._release_slot(att, TaskState.FAILED,
                               error=att.launch_error or "serve launch failed",
                               returncode=-1)
            return

        ok, err = self._await_serve_health(att)
        if ok:
            with self._cv:
                self._serve_owner = att
                self._serve_session_id = new_id("srv_")
                if self._running is att:
                    self._running = None
                att.released = True          # slot handed to the owner role
                self._cv.notify_all()
            self.store.set_state(att.attempt_id, TaskState.RUNNING,
                                 pid=att.jp.pid if att.jp else 0)
            self.store.event(att.attempt_id, att.job_id, "serve_owner_ready",
                             f"port={att.serve_port} session={self._serve_session_id}")
            return

        rep = att.terminate()                # confirmed kill of the half-started serve
        att.exit_report = rep
        self.store.event(att.attempt_id, att.job_id, "serve_not_ready",
                         f"{err}; termination={rep.summary()}")
        self._release_slot(att, TaskState.FAILED,
                           error=f"serve not ready: {err}", returncode=-1)

    def _await_serve_health(self, att: "RunningAttempt") -> Tuple[bool, str]:
        timeout_s = att.health_timeout_s
        deadline = time.monotonic() + timeout_s
        last = ""
        poll = SERVE_HEALTH_POLL_S
        while time.monotonic() < deadline:
            rc = att.poll()
            if rc is not None:
                return False, f"serve process exited during startup (rc={rc})"
            payload = fetch_serve_health(HOST, att.serve_port)
            last = json.dumps(payload, ensure_ascii=False)[:180] if payload else "no response"
            if serve_health_ready(payload):
                return True, ""
            time.sleep(poll)
        return False, f"/health not ready within {timeout_s}s (last={last})"

    # ---- the single slot-release point (R2) -------------------------------

    def _release_slot(self, att: "RunningAttempt", final_state: TaskState,
                      *, error: str = "", returncode: Optional[int] = None) -> bool:
        """The ONLY place that frees the GPU slot.

        Requires an observed, confirmed Job-tree exit. When confirmation is
        missing the task is FAILED and the slot STAYS OCCUPIED: no next task may
        start on a GPU the previous process may still be using.
        """
        with self._cv:
            if att.released:
                return bool(att.exit_confirmed)
            att.released = True

        rep = att.exit_report
        confirmed = bool(rep and rep.confirmed)
        if not confirmed:
            detail = rep.summary() if rep else "no termination report"
            self.store.set_state(
                att.attempt_id, TaskState.FAILED,
                error=(f"termination unconfirmed: {detail}"
                       + (f"; context: {error}" if error else "")),
                returncode=returncode if returncode is not None else -1)
            self.store.event(att.attempt_id, att.job_id,
                             "termination_unconfirmed", detail)
            self.store.event(att.attempt_id, att.job_id, "slot_held",
                             "GPU slot stays occupied: tree exit was not confirmed")
            return False

        g = self.guardian()
        if g is not None:
            try:
                gres = g.release(att.attempt_id, path=rep.path)
                self.store.event(att.attempt_id, att.job_id, "guardian_release",
                                 json.dumps(gres, ensure_ascii=False)[:300])
            except GuardianUnavailable as exc:
                self.store.event(att.attempt_id, att.job_id,
                                 "guardian_release_failed", str(exc)[:200])

        self.store.set_state(att.attempt_id, final_state, error=error,
                             returncode=returncode)
        self.store.event(att.attempt_id, att.job_id, "slot_released", rep.summary())
        with self._cv:
            if self._running is att:
                self._running = None
            self._cv.notify_all()
        att.close()
        return True

    # ---- watchdog --------------------------------------------------------

    def _watch_loop(self) -> None:
        while not self._stop.is_set():
            time.sleep(0.25)
            if self._stop.is_set():
                return

            # (a) the single active inference slot
            with self._lock:
                att = self._running
            if att and not att.released and not att.terminating and att.launch_done:
                rec = self.store.get(att.attempt_id)
                if rec and rec.cancel_requested:
                    att.terminating = True
                    att.terminate()
                    self.store.event(att.attempt_id, att.job_id, "watchdog_cancel",
                                     "cancel_requested observed")
                    self._release_slot(att, TaskState.CANCELLED,
                                       error="cancelled via watchdog", returncode=-1)
                else:
                    att.snapshot_known()
                    rc = att.poll()
                    if rc is None:
                        elapsed = time.time() - att.launched_at
                        if att.timeout_s and elapsed > att.timeout_s:
                            att.terminating = True
                            att.terminate()
                            self._release_slot(
                                att, TaskState.FAILED,
                                error=f"timeout after {att.timeout_s}s",
                                returncode=-1)
                    else:
                        self._finish_process(att, rc)

            # (b) the shared serve process: unexpected exit needs confirmation too
            with self._lock:
                owner = self._serve_owner
            if owner:
                rc = owner.poll()
                if rc is not None:
                    rep = owner.terminate()
                    owner.exit_report = rep
                    if rep.confirmed:
                        with self._cv:
                            if self._serve_owner is owner:
                                self._serve_owner = None
                                self._serve_session_id = ""
                            self._cv.notify_all()
                        self.store.set_state(
                            owner.attempt_id, TaskState.FAILED,
                            error=f"serve process exited unexpectedly (rc={rc}); "
                                  f"tree exit confirmed",
                            returncode=rc)
                        self.store.event(owner.attempt_id, owner.job_id,
                                         "serve_unexpected_exit", rep.summary())
                        owner.close()
                    else:
                        # keep the owner slot blocked: we cannot prove the tree died
                        self.store.set_state(
                            owner.attempt_id, TaskState.FAILED,
                            error=f"serve process exited (rc={rc}); termination "
                                  f"unconfirmed: {rep.summary()}",
                            returncode=rc)
                        self.store.event(owner.attempt_id, owner.job_id,
                                         "serve_stop_unconfirmed", rep.summary())

    def _finish_process(self, att: "RunningAttempt", rc: int) -> None:
        """A process that exited on its own still needs a tree-level check."""
        if att.log:
            att.log.join()
        tail = (att.log.tail_text(30) if att.log else "") or tail_of_file(att.log_path, 30)

        ok_active, n = att.jp.active_processes() if att.jp else (True, 0)
        if not ok_active:
            n = -1
        if n != 0:
            # Drain grace: after the direct child exits, GPU/ffmpeg helpers may
            # still be finishing. Wait (bounded) for the tree to empty before
            # declaring residual processes; the safety rule is unchanged.
            drain_deadline = time.time() + 5.0
            while n != 0 and time.time() < drain_deadline:
                time.sleep(0.2)
                ok_active, n = (att.jp.active_processes()
                                if att.jp else (True, 0))
        if n == 0:
            att.snapshot_known(force=True)
            rep = att.jp.normal_exit_report(att.known_set) if att.jp else TerminationReport(
                confirmed=True, mode="normal_exit", active_processes=0,
                direct_child_exit=rc)
            att.exit_report = rep
            state = TaskState.SUCCESS if rc == 0 else TaskState.FAILED
            error = "" if rc == 0 else f"exit code {rc}; tail: {tail[-500:]}"
            self._release_slot(att, state, error=error, returncode=rc)
            return

        # Direct child gone but grandchildren still alive: fail closed. Kill the
        # leftovers and only release the slot once the tree exit is confirmed.
        rep = att.terminate()
        att.exit_report = rep
        self.store.event(att.attempt_id, att.job_id, "orphan_processes",
                         f"direct child exited rc={rc} but {n} process(es) in job "
                         f"were still active; termination={rep.summary()}")
        self._release_slot(
            att, TaskState.FAILED,
            error=(f"direct child exited rc={rc} while {n} job process(es) remained "
                   f"active; leftovers terminated confirmed={rep.confirmed}; "
                   f"output not trusted. tail: {tail[-300:]}"),
            returncode=rc)

    @staticmethod
    def _err(msg: str, code: int = 400) -> Dict[str, Any]:
        return {"ok": False, "error": msg, "code": code}


def _channel_name(operation: str) -> str:
    from .whitelist import channel_of
    try:
        return channel_of(operation).value
    except ValidationError:
        return "unmapped"


class RunningAttempt:
    """One admitted task with a proven Job Object custody."""

    def __init__(self, sched: Scheduler, req: TaskRequest):
        self.sched = sched
        self.req = req
        self.attempt_id = req.attempt_id
        self.job_id = req.job_id
        self.operation = req.operation
        self.log_path = ""
        self.log: Optional[SinglePipeLog] = None
        self.jp: Optional[JobProcess] = None
        self.launched_at = 0.0
        self.timeout_s = 0
        self.terminated = False
        self.is_serve_infer = req.operation == "serve_infer"
        self.is_serve_start = req.operation == "serve_start"
        self.channel: Optional[ExecChannel] = None
        self.built: Any = None
        self.serve_port = 0
        self.health_timeout_s = SERVE_HEALTH_TIMEOUT_S
        self.exit_report: Optional[TerminationReport] = None
        self.released = False
        self.terminating = False
        self.known_set: Dict[int, str] = {}
        self._last_snapshot = 0.0
        self.witnessed = False
        self.launch_done = False
        self.launch_error = ""
        self.traceback_text = ""

    # -- introspection -----------------------------------------------------
    @property
    def exit_confirmed(self) -> bool:
        return bool(self.exit_report and self.exit_report.confirmed)

    def summary(self) -> Dict[str, Any]:
        return {
            "attempt_id": self.attempt_id, "job_id": self.job_id,
            "operation": self.operation,
            "channel": self.channel.value if self.channel else None,
            "timeout_s": self.timeout_s,
            "pid": self.jp.pid if self.jp else 0,
            "custody_ok": bool(self.jp and self.jp.custody_ok),
            "strict_suspend": bool(self.jp and self.jp.strict_suspend),
            "elapsed_s": round(time.time() - self.launched_at, 1) if self.launched_at else 0,
            "exit_confirmed": self.exit_confirmed,
            "termination": self.exit_report.to_dict() if self.exit_report else None,
            "trace": self.jp.trace if self.jp else [],
        }

    # -- launch ------------------------------------------------------------
    @staticmethod
    def assert_channel_contract(req: TaskRequest, built: Any) -> None:
        """R1 hard assertion: serve_infer may only ever be an HTTP request."""
        if req.operation == "serve_infer" and built.channel is not ExecChannel.HTTP:
            raise AssertionError(
                f"channel contract violated: serve_infer must be HTTP, got {built.channel}")

    def _startup_report(self, reason: str) -> TerminationReport:
        """Report for a launch that never produced a running tree."""
        rep = TerminationReport(mode="startup_failure", confirmed=True,
                                job_terminate_ok=False, active_processes=0,
                                direct_child_exit=None, error=reason,
                                detail=f"startup failure: {reason}")
        self.exit_report = rep
        return rep

    def launch(self) -> bool:
        self.launched_at = time.time()
        try:
            built = validate_and_build(self.req)
        except Exception as exc:
            self.launch_error = f"pre-launch validation: {exc}"
            self._startup_report(self.launch_error)
            return False

        assert_channel_invariants(built)
        self.built = built
        self.channel = built.channel
        try:
            self.assert_channel_contract(self.req, built)
        except AssertionError as exc:
            self.launch_error = str(exc)
            self.sched.store.event(self.attempt_id, self.job_id,
                                   "channel_contract_violation", self.launch_error)
            self._startup_report(self.launch_error)
            return False

        self.timeout_s = compute_timeout(built.operation, self.req.params,
                                         built.timeout_override)

        # ---- control channel: no child process at all -------------------
        if built.channel is ExecChannel.CONTROL:
            self.sched.store.set_state(self.attempt_id, TaskState.STARTING,
                                       timeout_s=self.timeout_s)
            self.launched_at = time.time()
            self.sched.store.event(self.attempt_id, self.job_id, "control_start",
                                   f"operation={self.operation}")
            return True

        if built.channel is ExecChannel.HTTP:
            # Never falls back to CLI. HTTP worker is not implemented in B1.
            self.launch_error = "HTTP channel unavailable: transport not implemented"
            self._startup_report(self.launch_error)
            return False

        self.log_path = str(LOGS_DIR / f"sched_{self.attempt_id}.raw.log")
        Path(self.log_path).parent.mkdir(parents=True, exist_ok=True)
        self.sched.store.set_state(self.attempt_id, TaskState.STARTING,
                                   log_path=self.log_path,
                                   output_path=built.output_path,
                                   timeout_s=self.timeout_s)

        # §6.1: never spawn a serve on a port somebody else already owns.
        if self.is_serve_start:
            self.serve_port = int(built.serve_port or self.req.params.get("port", 8770))
            try:
                self.health_timeout_s = max(5, min(600, int(
                    self.req.params.get("health_timeout_s", SERVE_HEALTH_TIMEOUT_S))))
            except (TypeError, ValueError):
                self.health_timeout_s = SERVE_HEALTH_TIMEOUT_S
            if port_is_listening(HOST, self.serve_port):
                self.launch_error = (f"serve port {self.serve_port} already has a "
                                     "listener; refusing to adopt a foreign serve")
                self.sched.store.event(self.attempt_id, self.job_id,
                                       "serve_port_busy", self.launch_error)
                self._startup_report(self.launch_error)
                return False

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"

        # R3: strict custody only. Single pipe: stdout=PIPE, stderr=STDOUT.
        self.jp = JobProcess(
            argv=built.argv, cwd=str(PROJECT_ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            strict_suspend=True,
        )
        try:
            self.jp.start()   # JobList custody or CustodyError -> fail closed
        except CustodyError as exc:
            rep = self.jp.last_report
            if rep is None:
                rep = self._startup_report(f"custody failed: {exc}")
            rep.error = f"custody failed: {exc}"
            self.exit_report = rep
            self.launch_error = f"custody failed: {exc}"
            self.sched.store.event(self.attempt_id, self.job_id,
                                   "custody_failed", " | ".join(self.jp.trace[-6:]))
            return False

        if not self.jp.membership_verified:
            rep = self.jp.cancel(timeout_s=3.0, known_set=self.known_set)
            self.exit_report = rep
            self.launch_error = "joblist membership not verified at creation"
            return False

        g = self.sched.guardian()
        if g is not None:
            try:
                ad = g.adopt(self.attempt_id, int(self.jp.h_job), self.jp.pid,
                             self.jp.creation_time)
            except GuardianUnavailable as exc:
                ad = {"ok": False, "error": str(exc)}
            if not ad.get("ok"):
                rep = self.jp.cancel(timeout_s=5.0, known_set=self.known_set)
                self.exit_report = rep
                self.launch_error = f"guardian adopt failed: {ad.get('error')}"
                return False
            self.witnessed = True

        if self.exit_report is not None:
            self.jp.close()
            return False

        self.log = SinglePipeLog(self.jp.proc, self.log_path)
        self.log.start()
        self.launched_at = time.time()
        self.sched.store.set_state(self.attempt_id, TaskState.RUNNING,
                                   pid=self.jp.pid,
                                   proc_creation_time=self.jp.creation_time)
        self.sched.store.event(self.attempt_id, self.job_id, "launched",
                               " ".join(self.jp.trace))
        self.launch_done = True
        return True

    # -- observation / termination ----------------------------------------
    def poll(self) -> Optional[int]:
        return self.jp.poll() if self.jp else None

    def snapshot_known(self, force: bool = False) -> None:
        """Record every PID ever seen in the job (R5 C3 input), at most 1/s."""
        if not self.jp:
            return
        now = time.time()
        if not force and (now - self._last_snapshot) < 1.0:
            return
        self._last_snapshot = now
        ok, pids = self.jp.pid_list()
        if not ok:
            return
        for pid in pids:
            if pid not in self.known_set:
                from .jobobject import process_creation_time
                self.known_set[pid] = process_creation_time(pid) or ""

    def terminate(self, timeout_s: float = 8.0) -> TerminationReport:
        """Terminate with confirmation. Idempotent: the first report wins."""
        self.terminating = True
        if self.exit_report is not None:
            return self.exit_report
        self.terminated = True
        if self.jp is not None:
            rep = self.jp.cancel(timeout_s=timeout_s, known_set=self.known_set)
        else:
            rep = TerminationReport(
                confirmed=True, mode="startup_failure", job_terminate_ok=None,
                active_processes=0, direct_child_exit=None,
                detail="no child process was ever created")
        self.exit_report = rep
        return rep

    def close(self) -> None:
        if self.log:
            self.log.stop()
        if self.jp:
            self.jp.close()
        if self.log:
            self.log.join(timeout=2.0)


# ---- HTTP layer -----------------------------------------------------------

INDEX_HTML = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<title>Local AI Studio - 文生视频</title>
<style>
body{font-family:system-ui,Segoe UI,Microsoft YaHei;max-width:860px;margin:32px auto;padding:0 16px;color:#222}
h1{font-size:22px}textarea{width:100%;height:96px;font:inherit;padding:8px}
.row{display:flex;gap:12px;flex-wrap:wrap;margin:10px 0}
label{font-size:13px;color:#555}input,select{font:inherit;padding:4px 6px;width:110px}
button{padding:8px 18px;font:inherit;background:#1a6ee0;color:#fff;border:0;border-radius:6px;cursor:pointer}
button:disabled{background:#999}#status{margin-top:14px;font-size:14px;white-space:pre-wrap}
video{width:100%;margin-top:14px;background:#000;border-radius:6px}
.hint{color:#777;font-size:12px}
</style></head><body>
<h1>Local AI Studio <span class="hint">GPU 调度器 · 文生视频（960x544 / 73 帧 / 4 步 anyflow）</span></h1>
<textarea id="prompt" placeholder="输入提示词，例如：cinematic wide shot, a red fox walking through a snowy pine forest at dawn, mist, warm rim light, film grain">cinematic wide shot, a red fox walking through a snowy pine forest at dawn, mist, warm rim light, shallow depth of field, film grain, 35mm</textarea>
<div class="row">
<label>尺寸 <select id="size"><option>960x544</option><option>768x432</option><option>640x384</option><option>320x192</option></select></label>
<label>帧数 <input id="frames" type="number" value="73" min="1" max="600"></label>
<label>步数 <input id="steps" type="number" value="4" min="1" max="100"></label>
<label>音频 <select id="audio"><option value="generate">generate</option><option value="none">none</option></select></label>
<label>种子 <input id="seed" type="number" value="-1"></label>
</div>
<button id="go">生成</button>
<div id="status">就绪</div>
<video id="player" controls playsinline></video>
<script>
const CKPT="minimax_h3_fl2va_pruned_int8_convrot.safetensors";
const LORA="anyflow2_h3_t2va_33b_4step_bf16.safetensors:1.0:fold";
const $=id=>document.getElementById(id);
async function tick(id){
  const r=await fetch("/api/tasks/"+id); const d=await r.json();
  if(!d.ok){ $("status").textContent="查询失败: "+d.error; return; }
  const t=d.task; $("status").textContent="状态: "+t.state+"  rc="+(t.returncode??"")+(t.error?"\n错误: "+t.error:"");
  if(["success","failed","cancelled","interrupted"].includes(t.state)){
    $("go").disabled=false;
    if(t.state==="success" && t.output_path){
      const name=t.output_path.split(/[\\/]/).pop();
      $("player").src="/files/"+encodeURIComponent(name);
      $("status").textContent+="\n输出: "+t.output_path;
    }
    return;
  }
  setTimeout(()=>tick(id),1500);
}
$("go").onclick=async()=>{
  $("go").disabled=true; $("player").removeAttribute("src"); $("player").load();
  const body={operation:"render",params:{
    checkpoint:CKPT, lora:LORA, sampler:"euler", cfg:1.0, shift:"12/3",
    steps:parseInt($("steps").value), spark:"on", size:$("size").value,
    frames:parseInt($("frames").value), seed:parseInt($("seed").value),
    audio:$("audio").value, vram:"8gb", prompt:$("prompt").value}};
  const r=await fetch("/api/tasks",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  const d=await r.json();
  if(!d.ok){ $("status").textContent="提交被拒: "+d.error; $("go").disabled=false; return; }
  $("status").textContent="已排队: "+d.attempt_id;
  tick(d.attempt_id);
};
</script></body></html>"""

class Handler(BaseHTTPRequestHandler):
    scheduler: Scheduler

    def log_message(self, fmt: str, *args: Any) -> None:
        pass  # keep the console clean; events are in SQLite

    def _send(self, obj: Dict[str, Any], code: int = 200) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read(self) -> Dict[str, Any]:
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n <= 0 or n > 2 * 1024 * 1024:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def _send_bytes(self, data: bytes, ctype: str, code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        p = urlparse(self.path).path
        if p == "/":
            return self._send_bytes(INDEX_HTML.encode("utf-8"),
                                    "text/html; charset=utf-8")
        if p.startswith("/files/"):
            from .whitelist import OUTPUTS_DIR
            name = p[len("/files/"):]
            target = (OUTPUTS_DIR / name).resolve()
            root = OUTPUTS_DIR.resolve()
            if root != target.parent or not target.is_file():
                return self._send({"ok": False, "error": "not found"}, 404)
            ctype = "video/mp4" if target.suffix.lower() == ".mp4" else "application/octet-stream"
            return self._send_bytes(target.read_bytes(), ctype)
        if p == "/health":
            return self._send({"ok": True, "service": "gpu-scheduler",
                               "version": __version__})
        if p == "/api/state":
            return self._send(self.scheduler.state())
        if p.startswith("/api/tasks/"):
            aid = p.rsplit("/", 1)[-1]
            return self._send(self.scheduler.status(aid))
        if p == "/api/operations":
            return self._send({"ok": True, "operations": supported_operations(),
                               "channels": {op: _channel_name(op)
                                            for op in supported_operations()}})
        return self._send({"ok": False, "error": "not found"}, 404)

    def do_POST(self) -> None:
        p = urlparse(self.path).path
        if p == "/api/tasks":
            res = self.scheduler.submit(self._read())
            return self._send(res, 202 if res.get("async") else 200)
        if p.startswith("/api/tasks/") and p.endswith("/cancel"):
            aid = p.split("/")[3]
            return self._send(self.scheduler.cancel(aid))
        if p == "/api/serve/stop":
            res = self.scheduler.serve_stop()
            return self._send(res, int(res.get("http_status") or 200))
        return self._send({"ok": False, "error": "not found"}, 404)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Local GPU inference scheduler")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--db", default=str(Path(PROJECT_ROOT) / "ui" / "scheduler" / "scheduler.db"))
    args = ap.parse_args(argv)

    sched = Scheduler(args.db, args.port)
    handler = type("BoundHandler", (Handler,), {"scheduler": sched})
    server = ThreadingHTTPServer((HOST, args.port), handler)
    sched.start()
    print(f"[scheduler] {HOST}:{args.port}  db={args.db}")
    print(f"[scheduler] {json.dumps(sched.state(), ensure_ascii=False)}")
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        sched.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
