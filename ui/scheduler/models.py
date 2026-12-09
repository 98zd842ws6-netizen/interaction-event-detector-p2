"""Data structures for the GPU scheduler.

B1: self-contained, no import from the five existing web services.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:16]


class TaskType(str, Enum):
    RENDER = "render"                # tela render via CLI (Popen)
    SERVE = "serve"                  # tela serve process session
    SERVE_INFER = "serve_infer"      # one inference request against a served model
    SERVE_STOP = "serve_stop"        # scheduler-internal control task (no process)


class TaskState(str, Enum):
    QUEUED = "queued"
    STARTING = "starting"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TERMINATING = "terminating"     # non-terminal: waiting for confirmed tree exit
    INTERRUPTED = "interrupted"      # set on recovery when process identity no longer valid


TERMINAL_STATES = {
    TaskState.SUCCESS,
    TaskState.FAILED,
    TaskState.CANCELLED,
    TaskState.INTERRUPTED,
}


@dataclass
class TaskRequest:
    """Structured task request.

    C师 requirement 1: the scheduler does NOT accept a raw command string.
    A caller submits operation + typed params; the scheduler validates and
    constructs the Tela argv itself.
    """

    task_type: str
    operation: str
    params: Dict[str, Any] = field(default_factory=dict)
    job_id: str = ""                 # business job id (long video = one job)
    attempt_id: str = ""             # each inference attempt; retry = NEW attempt_id
    requester: str = ""              # informational: which web service submitted
    requested_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        if not self.job_id:
            self.job_id = new_id("job_")
        if not self.attempt_id:
            self.attempt_id = new_id("att_")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_type": self.task_type,
            "operation": self.operation,
            "params": self.params,
            "job_id": self.job_id,
            "attempt_id": self.attempt_id,
            "requester": self.requester,
            "requested_at": self.requested_at,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "TaskRequest":
        return cls(
            task_type=str(d.get("task_type", "")),
            operation=str(d.get("operation", "")),
            params=dict(d.get("params") or {}),
            job_id=str(d.get("job_id") or ""),
            attempt_id=str(d.get("attempt_id") or ""),
            requester=str(d.get("requester") or ""),
            requested_at=float(d.get("requested_at") or time.time()),
        )


@dataclass
class TaskRecord:
    """Persisted task record (one row per attempt_id)."""

    attempt_id: str
    job_id: str
    task_type: str
    operation: str
    params_json: str
    state: str
    created_at: float
    started_at: float = 0.0
    finished_at: float = 0.0
    log_path: str = ""
    output_path: str = ""
    returncode: int | None = None
    error: str = ""
    pid: int = 0
    proc_creation_time: str = ""
    timeout_s: int = 0
    cancel_requested: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "job_id": self.job_id,
            "task_type": self.task_type,
            "operation": self.operation,
            "state": self.state,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "log_path": self.log_path,
            "output_path": self.output_path,
            "returncode": self.returncode,
            "error": self.error,
            "pid": self.pid,
            "proc_creation_time": self.proc_creation_time,
            "timeout_s": self.timeout_s,
            "cancel_requested": bool(self.cancel_requested),
        }
