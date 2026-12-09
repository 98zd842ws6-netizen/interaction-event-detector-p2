"""GPU Scheduler core service.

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
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import threading
import time
import traceback
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from . import __version__
from .db import Store, params_to_json
from .jobobject import CustodyError, JobProcess
from .logutil import SinglePipeLog, tail_of_file
from .models import (TaskRecord, TaskRequest, TaskState, TERMINAL_STATES, new_id)
from .timeouts import compute_timeout
from .whitelist import (LOGS_DIR, PROJECT_ROOT, ValidationError,
                        validate_and_build, supported_operations)

HOST = "127.0.0.1"
DEFAULT_PORT = 8790

# Fields that would let a caller smuggle an arbitrary command. Hard-rejected.
_FORBIDDEN_FIELDS = {"cmd", "command", "argv", "args", "shell", "exe", "script"}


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

    # ---- public API ------------------------------------------------------

    def start(self) -> None:
        self._dispatcher.start()
        self._watchdog.start()

    def shutdown(self) -> None:
        self._stop.set()
        with self._cv:
            self._cv.notify_all()
        # Terminate anything still under custody.
        for att in [self._running, self._serve_owner]:
            if att:
                att.terminate()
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

        try:
            built = validate_and_build(req)
        except ValidationError as exc:
            return self._err(f"validation failed: {exc}")
        except Exception as exc:
            return self._err(f"validation error: {exc}")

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

        return {"ok": True, "attempt_id": req.attempt_id, "job_id": req.job_id,
                "state": "queued", "queue_position": len(self._queue)}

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
                # Cancel the RUNNING attempt's own process tree ONLY.
                # If this is a serve inference, the shared serve is untouched.
                att.terminate()
                self.store.set_state(attempt_id, TaskState.CANCELLED,
                                     error="cancelled while running", returncode=-1)
                self._running = None
                self._cv.notify_all()
                return {"ok": True, "state": "cancelled", "phase": "running",
                        "serve_untouched": att.is_serve_infer}

        return {"ok": True, "note": "cancel flag set", "state": "requested"}

    def serve_stop(self) -> Dict[str, Any]:
        """Stop the shared serve process (only way to kill it)."""
        with self._lock:
            att = self._serve_owner
            self._serve_owner = None
            self._serve_session_id = ""
        if att:
            att.terminate()
            self.store.event(att.attempt_id, att.job_id, "serve_stop", "owner stopped")
        return {"ok": True, "stopped": bool(att)}

    def state(self) -> Dict[str, Any]:
        with self._lock:
            d = {
                "ok": True,
                "version": __version__,
                "concurrency": 1,
                "queue_length": len(self._queue),
                "queue": [r.attempt_id for r in list(self._queue)[:20]],
                "running": self._running.summary() if self._running else None,
                "serve_owner": self._serve_owner.summary() if self._serve_owner else None,
                "recovery": self._recovery,
                "supported_operations": supported_operations(),
                "tela_path": str(self._tela_path()),
            }
        return d

    @staticmethod
    def _tela_path() -> Path:
        from .whitelist import TELA_EXE
        return TELA_EXE

    # ---- dispatch --------------------------------------------------------

    def _serve_conflict(self, req: TaskRequest) -> bool:
        """CLI fallback is forbidden while a shared serve process is alive."""
        if not self._serve_owner:
            return False
        if req.operation in ("serve_infer", "serve_stop"):
            return False
        return True  # render / serve_start while serve alive -> reject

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

                req = self._queue.popleft()
                att = RunningAttempt(self, req)
                self._running = att

            ok = att.launch()
            with self._cv:
                if not ok:
                    if self._running is att:
                        self._running = None
                elif att.is_serve_start:
                    # serve is a long-lived process: move it to owner role and
                    # release the single inference slot immediately. Its actual
                    # inference requests are separate queued serve_infer tasks.
                    self._serve_owner = att
                    self._serve_session_id = new_id("srv_")
                    self._running = None
                self._cv.notify_all()

    def _watch_loop(self) -> None:
        while not self._stop.is_set():
            time.sleep(0.25)

            # (a) watch the single active inference slot
            with self._lock:
                att = self._running
            if att:
                rec = self.store.get(att.attempt_id)
                if rec and rec.cancel_requested and not att.terminated:
                    att.terminate()
                    self.store.set_state(att.attempt_id, TaskState.CANCELLED,
                                         error="cancelled via watchdog", returncode=-1)
                    with self._cv:
                        if self._running is att:
                            self._running = None
                        self._cv.notify_all()
                    att.close()
                    continue

                rc = att.poll()
                if rc is None:
                    elapsed = time.time() - att.launched_at
                    if elapsed > att.timeout_s:
                        att.terminate()
                        self.store.set_state(att.attempt_id, TaskState.FAILED,
                                             error=f"timeout after {att.timeout_s}s",
                                             returncode=-1)
                        with self._cv:
                            if self._running is att:
                                self._running = None
                            self._cv.notify_all()
                        att.close()
                    continue

                # process finished
                if att.log:
                    att.log.join()
                tail = (att.log.tail_text(30) if att.log else "") or tail_of_file(att.log_path, 30)
                state = TaskState.SUCCESS if rc == 0 else TaskState.FAILED
                self.store.set_state(att.attempt_id, state, returncode=rc,
                                     error="" if rc == 0 else f"exit code {rc}; tail: {tail[-500:]}")
                with self._cv:
                    if self._running is att:
                        self._running = None
                    self._cv.notify_all()
                att.close()

            # (b) watch the shared serve process for unexpected exit
            with self._lock:
                owner = self._serve_owner
            if owner:
                src = owner.poll()
                if src is not None:
                    self.store.event(owner.attempt_id, owner.job_id,
                                     "serve_unexpected_exit", f"rc={src}")
                    with self._cv:
                        if self._serve_owner is owner:
                            self._serve_owner = None
                            self._serve_session_id = ""
                        self._cv.notify_all()
                    owner.close()

    @staticmethod
    def _err(msg: str, code: int = 400) -> Dict[str, Any]:
        return {"ok": False, "error": msg, "code": code}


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

    def summary(self) -> Dict[str, Any]:
        base = {
            "attempt_id": self.attempt_id, "job_id": self.job_id,
            "operation": self.operation, "timeout_s": self.timeout_s,
            "pid": self.jp.pid if self.jp else 0,
            "custody_ok": bool(self.jp and self.jp.custody_ok),
            "elapsed_s": round(time.time() - self.launched_at, 1) if self.launched_at else 0,
            "trace": self.jp.trace if self.jp else [],
        }
        return base

    def launch(self) -> bool:
        import subprocess
        try:
            built = validate_and_build(self.req)
        except Exception as exc:
            self.sched.store.set_state(self.attempt_id, TaskState.FAILED,
                                       error=f"pre-launch validation: {exc}", returncode=-1)
            return False

        self.timeout_s = compute_timeout(built.operation, self.req.params,
                                         built.timeout_override)
        self.log_path = str(LOGS_DIR / f"sched_{self.attempt_id}.raw.log")
        Path(self.log_path).parent.mkdir(parents=True, exist_ok=True)

        self.sched.store.set_state(self.attempt_id, TaskState.STARTING,
                                   log_path=self.log_path, output_path=built.output_path,
                                   timeout_s=self.timeout_s)

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"

        # Single pipe: stdout=PIPE, stderr=STDOUT. No second pipe -> no deadlock.
        self.jp = JobProcess(
            argv=built.argv, cwd=str(PROJECT_ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        try:
            self.jp.start()   # establishes custody or raises -> fail closed
        except CustodyError as exc:
            self.jp.close()
            self.sched.store.set_state(self.attempt_id, TaskState.FAILED,
                                       error=f"custody failed: {exc}", returncode=-1,
                                       pid=self.jp.pid,
                                       proc_creation_time=self.jp.creation_time)
            return False

        self.log = SinglePipeLog(self.jp.proc, self.log_path)
        self.log.start()
        self.launched_at = time.time()
        self.sched.store.set_state(self.attempt_id, TaskState.RUNNING,
                                   pid=self.jp.pid,
                                   proc_creation_time=self.jp.creation_time)
        self.sched.store.event(self.attempt_id, self.job_id, "launched",
                               " ".join(self.jp.trace))
        return True

    def poll(self) -> Optional[int]:
        return self.jp.poll() if self.jp else None

    def terminate(self) -> None:
        if self.terminated:
            return
        self.terminated = True
        if self.jp:
            self.jp.cancel()

    def close(self) -> None:
        if self.jp:
            self.jp.close()


# ---- HTTP layer -----------------------------------------------------------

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

    def do_GET(self) -> None:
        p = urlparse(self.path).path
        if p == "/health":
            return self._send({"ok": True, "service": "gpu-scheduler",
                               "version": __version__})
        if p == "/api/state":
            return self._send(self.scheduler.state())
        if p.startswith("/api/tasks/"):
            aid = p.rsplit("/", 1)[-1]
            return self._send(self.scheduler.status(aid))
        if p == "/api/operations":
            return self._send({"ok": True, "operations": supported_operations()})
        return self._send({"ok": False, "error": "not found"}, 404)

    def do_POST(self) -> None:
        p = urlparse(self.path).path
        if p == "/api/tasks":
            return self._send(self.scheduler.submit(self._read()))
        if p.startswith("/api/tasks/") and p.endswith("/cancel"):
            aid = p.split("/")[3]
            return self._send(self.scheduler.cancel(aid))
        if p == "/api/serve/stop":
            return self._send(self.scheduler.serve_stop())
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
