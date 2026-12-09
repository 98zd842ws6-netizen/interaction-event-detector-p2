"""Fail-closed client for the GPU scheduler.

B2 will import this module from the five web services. Rules:
  - submit() only accepts structured requests (operation + params), never a cmd.
  - If the scheduler is unreachable/unhealthy, EVERY call raises
    SchedulerUnavailable. There is deliberately NO fallback that launches Tela
    directly. C师 requirement 7: fail closed, no bypass.
"""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from .models import TaskRequest

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8790
_TIMEOUT = 3.0


class SchedulerUnavailable(RuntimeError):
    """Raised when the scheduler cannot be reached or answers unhealthy.

    Callers MUST surface this to the user. They must NOT fall back to Popen.
    """


class SchedulerClient:
    def __init__(self, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                 timeout: float = _TIMEOUT):
        self.base = f"http://{host}:{port}"
        self.timeout = timeout

    # ---- transport -------------------------------------------------------

    def _get(self, path: str) -> Dict[str, Any]:
        try:
            with urllib.request.urlopen(self.base + path, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
            raise SchedulerUnavailable(
                f"scheduler unreachable at {self.base}: {exc}. "
                "Refusing to run Tela directly (fail closed)."
            ) from exc

    def _post(self, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
            raise SchedulerUnavailable(
                f"scheduler unreachable at {self.base}: {exc}. "
                "Refusing to run Tela directly (fail closed)."
            ) from exc

    # ---- public API ------------------------------------------------------

    def health(self) -> bool:
        """Probe availability. Raises SchedulerUnavailable when down."""
        d = self._get("/health")
        if not d.get("ok"):
            raise SchedulerUnavailable("scheduler health check returned not-ok")
        return True

    def submit(self, operation: str, params: Dict[str, Any],
               job_id: str = "", attempt_id: str = "",
               requester: str = "") -> Dict[str, Any]:
        """Submit a STRUCTURED task. No command string parameter exists."""
        req = TaskRequest(
            task_type="", operation=operation, params=params,
            job_id=job_id, attempt_id=attempt_id, requester=requester,
        )
        d = self._post("/api/tasks", req.to_dict())
        if not d.get("ok"):
            # validation / policy rejection: surface it, do NOT run locally
            raise SchedulerUnavailable(f"task rejected by scheduler: {d.get('error')}")
        return d

    def status(self, attempt_id: str) -> Dict[str, Any]:
        d = self._get(f"/api/tasks/{attempt_id}")
        if not d.get("ok"):
            raise SchedulerUnavailable(f"status error: {d.get('error')}")
        return d["task"]

    def wait(self, attempt_id: str, poll: float = 0.5,
             timeout: Optional[float] = None, on_tick=None) -> Dict[str, Any]:
        """Poll until terminal. Always fails closed if the scheduler vanishes."""
        started = time.time()
        while True:
            st = self.status(attempt_id)
            if on_tick:
                on_tick(st)
            if st.get("state") in ("success", "failed", "cancelled", "interrupted"):
                return st
            if timeout is not None and (time.time() - started) > timeout:
                raise SchedulerUnavailable("wait timeout while scheduler still alive")
            time.sleep(poll)

    def cancel(self, attempt_id: str) -> Dict[str, Any]:
        return self._post(f"/api/tasks/{attempt_id}/cancel", {})

    def serve_stop(self) -> Dict[str, Any]:
        """Queue a serve_stop CONTROL task (plan A) instead of killing inline.

        The response is 202-shaped: {"ok": True, "state": "queued",
        "attempt_id": ..., "async": True}. The scheduler stops the owner only
        when the single GPU slot is free, and only after the termination is
        confirmed. Poll status(attempt_id) for the outcome.
        """
        return self._post("/api/serve/stop", {})

    def state(self) -> Dict[str, Any]:
        return self._get("/api/state")


def probe_port(host: str, port: int, timeout: float = 0.5) -> bool:
    """Lightweight TCP probe used by tests and launch scripts."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
