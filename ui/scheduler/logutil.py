"""Single-pipe log capture.

C师 requirement 9:
  - keep stderr=STDOUT with ONE pipe, read line by line in a daemon thread
  - also persist the raw bytes verbatim and keep an in-memory error tail
  - never create two pipes (that is the classic Popen deadlock)
"""
from __future__ import annotations

import collections
import os
import threading
from typing import Optional


class SinglePipeLog:
    """Drain proc.stdout (which has stderr merged into it) in one daemon thread."""

    def __init__(self, proc, raw_path: str, tail_lines: int = 120):
        self.proc = proc
        self.raw_path = raw_path
        self._raw = open(raw_path, "ab", buffering=0)
        self._tail = collections.deque(maxlen=tail_lines)
        self._lock = threading.Lock()
        self._thread = threading.Thread(
            target=self._pump, name="sched-logpump", daemon=True
        )
        self._error: Optional[str] = None
        self._started = False

    def start(self) -> None:
        if not self._started:
            self._started = True
            self._thread.start()

    def _pump(self) -> None:
        try:
            for line in iter(self.proc.stdout.readline, b""):
                try:
                    with self._lock:
                        self._raw.write(line)
                        self._tail.append(line)
                except Exception as exc:  # pragma: no cover - defensive
                    self._error = f"log write failed: {exc}"
        except Exception as exc:  # pragma: no cover - defensive
            self._error = f"log pump failed: {exc}"
        finally:
            try:
                self._raw.close()
            except Exception:
                pass

    def tail_text(self, n: int = 40) -> str:
        with self._lock:
            lines = list(self._tail)[-n:]
        out = []
        for raw in lines:
            try:
                out.append(raw.decode("utf-8", "replace").rstrip("\r\n"))
            except Exception:
                out.append(repr(raw))
        return "\n".join(out)

    def join(self, timeout: float = 5.0) -> None:
        if self._started:
            self._thread.join(timeout=timeout)

    @property
    def pump_error(self) -> Optional[str]:
        return self._error


def tail_of_file(path: str, n: int = 40) -> str:
    """Read the last n lines from a raw log file (used after process exit)."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return ""
    lines = data.splitlines()[-n:]
    return "\n".join(x.decode("utf-8", "replace") for x in lines)
