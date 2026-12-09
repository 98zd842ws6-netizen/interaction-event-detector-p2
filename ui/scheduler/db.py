"""SQLite persistence, crash recovery and process identity checks.

C师 requirements 3 & 8:
  - SQLite persistence of every attempt (job_id vs attempt_id separated)
  - state recovery after crash; STARTING/RUNNING are NEVER blindly re-run
  - process identity check (pid + creation time) before trusting a live record
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .models import TaskRecord, TaskState
from .jobobject import is_same_process


SCHEMA = """
CREATE TABLE IF NOT EXISTS attempts (
    attempt_id        TEXT PRIMARY KEY,
    job_id            TEXT NOT NULL,
    task_type         TEXT NOT NULL,
    operation         TEXT NOT NULL,
    params_json       TEXT NOT NULL,
    state             TEXT NOT NULL,
    created_at        REAL NOT NULL,
    started_at        REAL NOT NULL DEFAULT 0,
    finished_at       REAL NOT NULL DEFAULT 0,
    log_path          TEXT NOT NULL DEFAULT '',
    output_path       TEXT NOT NULL DEFAULT '',
    returncode        INTEGER,
    error             TEXT NOT NULL DEFAULT '',
    pid               INTEGER NOT NULL DEFAULT 0,
    proc_creation_time TEXT NOT NULL DEFAULT '',
    timeout_s         INTEGER NOT NULL DEFAULT 0,
    cancel_requested  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_attempts_state ON attempts(state);
CREATE INDEX IF NOT EXISTS idx_attempts_job ON attempts(job_id);

CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at        REAL NOT NULL,
    attempt_id TEXT NOT NULL,
    job_id     TEXT NOT NULL DEFAULT '',
    event      TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT ''
);
"""


class Store:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()
        # WAL: readers never block the scheduler's writes; atomic on crash.
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")

    # ---- writes ----------------------------------------------------------

    def insert(self, rec: TaskRecord) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT OR REPLACE INTO attempts
                   (attempt_id, job_id, task_type, operation, params_json, state,
                    created_at, started_at, finished_at, log_path, output_path,
                    returncode, error, pid, proc_creation_time, timeout_s, cancel_requested)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (rec.attempt_id, rec.job_id, rec.task_type, rec.operation,
                 rec.params_json, rec.state, rec.created_at, rec.started_at,
                 rec.finished_at, rec.log_path, rec.output_path, rec.returncode,
                 rec.error, rec.pid, rec.proc_creation_time, rec.timeout_s,
                 rec.cancel_requested),
            )
            self._conn.commit()
        self.event(rec.attempt_id, rec.job_id, "insert", rec.state)

    def update(self, attempt_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._conn.execute(
                f"UPDATE attempts SET {cols} WHERE attempt_id=?",
                tuple(fields.values()) + (attempt_id,),
            )
            self._conn.commit()

    def set_state(self, attempt_id: str, state: TaskState, **extra: Any) -> None:
        data: Dict[str, Any] = {"state": state.value}
        if state in (TaskState.RUNNING, TaskState.STARTING) and "started_at" not in extra:
            data["started_at"] = time.time()
        if state in (TaskState.SUCCESS, TaskState.FAILED,
                     TaskState.CANCELLED, TaskState.INTERRUPTED):
            data["finished_at"] = time.time()
        data.update(extra)
        self.update(attempt_id, **data)
        self.event(attempt_id, "", "state", state.value)

    def request_cancel(self, attempt_id: str) -> bool:
        rec = self.get(attempt_id)
        if not rec or rec.state in ("success", "failed", "cancelled", "interrupted"):
            return False
        self.update(attempt_id, cancel_requested=1)
        self.event(attempt_id, rec.job_id, "cancel_requested", rec.state)
        return True

    def event(self, attempt_id: str, job_id: str, event: str, detail: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO events (at, attempt_id, job_id, event, detail) VALUES (?,?,?,?,?)",
                (time.time(), attempt_id, job_id, event, detail),
            )
            self._conn.commit()

    # ---- reads -----------------------------------------------------------

    def get(self, attempt_id: str) -> Optional[TaskRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)
            ).fetchone()
        return self._row_to_rec(row) if row else None

    def all(self, limit: int = 500) -> List[TaskRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM attempts ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_rec(r) for r in rows]

    def by_state(self, states: Iterable[TaskState]) -> List[TaskRecord]:
        vals = [s.value for s in states]
        marks = ",".join("?" for _ in vals)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM attempts WHERE state IN ({marks}) ORDER BY created_at",
                tuple(vals),
            ).fetchall()
        return [self._row_to_rec(r) for r in rows]

    def active(self) -> List[TaskRecord]:
        return self.by_state([TaskState.QUEUED, TaskState.STARTING, TaskState.RUNNING])

    def events_for(self, attempt_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE attempt_id=? ORDER BY id DESC LIMIT ?",
                (attempt_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- recovery --------------------------------------------------------

    def recover(self) -> Dict[str, Any]:
        """Crash recovery.

        Rules:
          - queued: kept (never started a process, safe to re-queue)
          - starting/running: process identity checked. If the pid is gone or
            its creation time differs -> mark INTERRUPTED. NEVER auto re-run.
          - cancel_requested on a recovered running task -> INTERRUPTED as well.
        """
        result = {"queued": 0, "interrupted": 0, "kept_running": 0, "details": []}
        for rec in self.by_state([TaskState.QUEUED, TaskState.STARTING,
                                  TaskState.RUNNING, TaskState.TERMINATING]):
            if rec.state == TaskState.QUEUED:
                result["queued"] += 1
                self.event(rec.attempt_id, rec.job_id, "recover", "queued kept")
                continue

            same = bool(rec.pid and is_same_process(rec.pid, rec.proc_creation_time))
            if same and not rec.cancel_requested:
                # Process still exists. We do NOT take over custody: the old
                # Job handle belongs to the dead scheduler and is gone.
                result["kept_running"] += 1
                result["details"].append(
                    f"{rec.attempt_id}: pid {rec.pid} alive but custody lost -> INTERRUPTED"
                )
                self.set_state(rec.attempt_id, TaskState.INTERRUPTED,
                               error="scheduler restarted; custody handle lost",
                               returncode=-1)
                result["interrupted"] += 1
            else:
                result["details"].append(
                    f"{rec.attempt_id}: pid {rec.pid} identity mismatch/dead -> INTERRUPTED"
                )
                self.set_state(rec.attempt_id, TaskState.INTERRUPTED,
                               error="process identity gone at recovery",
                               returncode=-1)
                result["interrupted"] += 1
        return result

    # ---- helpers ---------------------------------------------------------

    @staticmethod
    def _row_to_rec(row: sqlite3.Row) -> TaskRecord:
        d = dict(row)
        rc = d.get("returncode")
        return TaskRecord(
            attempt_id=d["attempt_id"], job_id=d["job_id"],
            task_type=d["task_type"], operation=d["operation"],
            params_json=d["params_json"], state=d["state"],
            created_at=d["created_at"], started_at=d["started_at"],
            finished_at=d["finished_at"], log_path=d["log_path"],
            output_path=d["output_path"],
            returncode=None if rc is None else int(rc),
            error=d["error"], pid=int(d["pid"]),
            proc_creation_time=d["proc_creation_time"],
            timeout_s=int(d["timeout_s"]),
            cancel_requested=int(d["cancel_requested"]),
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def export(self) -> Dict[str, Any]:
        return {
            "attempts": [r.to_dict() for r in self.all()],
            "events_count": len(self.all()),
        }


def params_to_json(params: Dict[str, Any]) -> str:
    return json.dumps(params, ensure_ascii=False, sort_keys=True)
