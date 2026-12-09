"""Single-pipe log capture that NEVER blocks on data that has not arrived.

Phase 1 (R6 constraint): the previous pump used a blocking ``readline`` on an
anonymous pipe. If a child handed the write end to a grandchild, EOF could be
delayed indefinitely and the pump thread could block forever.

This version polls ``PeekNamedPipe`` and only reads bytes that are already
available, so the pump can always be stopped and can never sit in a read that
waits for future data. It is not overlapped I/O (that belongs to Phase 2 with
the guardian), but it satisfies "never wait for data that has not arrived".
"""
from __future__ import annotations

import ctypes
import msvcrt
import os
import threading
import time
from ctypes import wintypes
from typing import Optional

k32 = ctypes.WinDLL("kernel32", use_last_error=True)

ERROR_BROKEN_PIPE = 109
ERROR_PIPE_NOT_CONNECTED = 233
STILL_ACTIVE = 259

k32.PeekNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                              wintypes.LPVOID, ctypes.POINTER(wintypes.DWORD),
                              ctypes.POINTER(wintypes.DWORD)]
k32.PeekNamedPipe.restype = wintypes.BOOL


class SinglePipeLog:
    """Drain a pipe by polling PeekNamedPipe; never blocks waiting for bytes."""

    def __init__(self, proc, raw_path: str, tail_lines: int = 120,
                 poll_s: float = 0.05):
        # ``proc`` is a Popen-like object; we use its stdout file object.
        self.proc = proc
        self.raw_path = raw_path
        self.poll_s = poll_s
        self._raw = open(raw_path, "ab", buffering=0)
        self._tail = []
        self._tail_max = tail_lines
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._pump, name="sched-logpoll", daemon=True)
        self._error: Optional[str] = None
        self._started = False
        self._fd = None
        self._handle = None
        try:
            self._fd = proc.stdout.fileno()
            self._handle = msvcrt.get_osfhandle(self._fd)
        except Exception as exc:  # pragma: no cover - defensive
            self._error = f"no readable pipe handle: {exc}"

    # -- lifecycle -----------------------------------------------------
    def start(self) -> None:
        if not self._started:
            self._started = True
            self._thread.start()

    def stop(self) -> None:
        """Ask the pump to finish. Never blocks longer than one poll interval."""
        self._stop.set()

    def join(self, timeout: float = 5.0) -> None:
        if self._started:
            self._thread.join(timeout=timeout)

    # -- reading -------------------------------------------------------
    def _available(self) -> int:
        avail = wintypes.DWORD(0)
        ok = k32.PeekNamedPipe(self._handle, None, 0, None,
                               ctypes.byref(avail), None)
        if not ok:
            raise OSError(ctypes.get_last_error(), "PeekNamedPipe failed")
        return int(avail.value)

    def _pump(self) -> None:
        try:
            while not self._stop.is_set():
                if self._handle is None:
                    self._stop.wait(self.poll_s)
                    continue
                try:
                    n = self._available()
                except OSError as exc:
                    code = getattr(exc, "winerror", None) or exc.args[0]
                    if code in (ERROR_BROKEN_PIPE, ERROR_PIPE_NOT_CONNECTED):
                        break
                    self._error = f"peek failed: {exc}"
                    break
                if n <= 0:
                    # Nothing buffered: sleep and re-check. We never issue a
                    # read that would block waiting for future bytes.
                    self._stop.wait(self.poll_s)
                    continue
                try:
                    chunk = os.read(self._fd, min(n, 65536))
                except OSError as exc:
                    code = getattr(exc, "winerror", None) or exc.args[0]
                    if code in (ERROR_BROKEN_PIPE, ERROR_PIPE_NOT_CONNECTED):
                        break
                    self._error = f"read failed: {exc}"
                    break
                if not chunk:
                    break
                with self._lock:
                    self._raw.write(chunk)
                    self._tail.append(chunk)
                    if len(self._tail) > self._tail_max:
                        self._tail = self._tail[-self._tail_max:]
        except Exception as exc:  # pragma: no cover - defensive
            self._error = f"log pump failed: {exc}"
        finally:
            try:
                self._raw.close()
            except Exception:
                pass

    # -- inspection ----------------------------------------------------
    def tail_text(self, n: int = 40) -> str:
        with self._lock:
            chunks = list(self._tail)[-n:]
        out = []
        for raw in chunks:
            out.append(raw.decode("utf-8", "replace").rstrip("\r\n"))
        return "\n".join(out)

    @property
    def pump_error(self) -> Optional[str]:
        return self._error


def tail_of_file(path: str, n: int = 40) -> str:
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return ""
    lines = data.splitlines()[-n:]
    return "\n".join(x.decode("utf-8", "replace") for x in lines)
