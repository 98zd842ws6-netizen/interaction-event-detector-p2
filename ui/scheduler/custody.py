"""Client for the custody guardian (Phase 2a).

The scheduler opens the named pipe, says hello, adopts a Job handle by letting
the *guardian* pull a copy from the scheduler process (pull-based, H1), and
receives status. The guardian owns the witness copy and cleans up if the
scheduler dies.
"""
from __future__ import annotations

import ctypes
import json
import struct
import threading
import time
from ctypes import wintypes

k32 = ctypes.WinDLL("kernel32", use_last_error=True)

PIPE_NAME = r"\\.\pipe\tela-gpu-custody-v1"
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3

k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                            wintypes.HANDLE]
k32.CreateFileW.restype = wintypes.HANDLE
k32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
k32.WaitNamedPipeW.restype = wintypes.BOOL
k32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                         ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.ReadFile.restype = wintypes.BOOL
k32.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                          ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.WriteFile.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CloseHandle.restype = wintypes.BOOL
k32.PeekNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                              wintypes.LPVOID, ctypes.POINTER(wintypes.DWORD),
                              ctypes.POINTER(wintypes.DWORD)]
k32.PeekNamedPipe.restype = wintypes.BOOL


class GuardianUnavailable(RuntimeError):
    """Guardian missing or unresponsive: the caller must fail closed."""


class GuardianClient:
    def __init__(self, timeout: float = 5.0):
        self.timeout = timeout
        self.h = None
        self.seq = 0
        self._lock = threading.RLock()

    # -- transport -----------------------------------------------------
    def connect(self) -> bool:
        if self.h:
            return True
        if not k32.WaitNamedPipeW(PIPE_NAME, 2000):
            return False
        h = k32.CreateFileW(PIPE_NAME, GENERIC_READ | GENERIC_WRITE, 0, None,
                            OPEN_EXISTING, 0, None)
        if not h or h == ctypes.c_void_p(-1).value:
            return False
        self.h = h
        return True

    def close(self) -> None:
        if self.h:
            try:
                k32.CloseHandle(self.h)
            except Exception:
                pass
            self.h = None

    def _write(self, obj) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        written = wintypes.DWORD(0)
        if not k32.WriteFile(self.h, struct.pack("<I", len(data)), 4,
                             ctypes.byref(written), None):
            raise GuardianUnavailable("write header failed")
        if not k32.WriteFile(self.h, data, len(data), ctypes.byref(written), None):
            raise GuardianUnavailable("write body failed")

    def _read(self):
        deadline = time.time() + self.timeout
        head = b""
        while len(head) < 4 and time.time() < deadline:
            avail = wintypes.DWORD(0)
            if not k32.PeekNamedPipe(self.h, None, 0, None,
                                     ctypes.byref(avail), None):
                raise GuardianUnavailable("peek failed")
            if avail.value == 0:
                time.sleep(0.01)
                continue
            n = min(int(avail.value), 4 - len(head))
            buf = ctypes.create_string_buffer(n)
            got = wintypes.DWORD(0)
            if not k32.ReadFile(self.h, buf, n, ctypes.byref(got), None):
                raise GuardianUnavailable("read header failed")
            head += buf.raw[:got.value]
        if len(head) < 4:
            raise GuardianUnavailable("response timeout")
        (size,) = struct.unpack("<I", head)
        data = b""
        while len(data) < size and time.time() < deadline:
            avail = wintypes.DWORD(0)
            k32.PeekNamedPipe(self.h, None, 0, None, ctypes.byref(avail), None)
            if avail.value == 0:
                time.sleep(0.01)
                continue
            n = min(int(avail.value), size - len(data))
            buf = ctypes.create_string_buffer(n)
            got = wintypes.DWORD(0)
            if not k32.ReadFile(self.h, buf, n, ctypes.byref(got), None):
                raise GuardianUnavailable("read body failed")
            data += buf.raw[:got.value]
        if len(data) < size:
            raise GuardianUnavailable("response truncated")
        return json.loads(data.decode("utf-8"))

    def call(self, cmd: str, **args):
        with self._lock:
            return self._call_locked(cmd, args)

    def _call_locked(self, cmd, args):
        if not self.connect():
            raise GuardianUnavailable("guardian pipe unavailable")
        self.seq += 1
        req = {"cmd": cmd, "seq": self.seq}
        req.update(args)
        self._write(req)
        resp = self._read()
        if resp.get("seq") is not None and resp["seq"] != self.seq:
            raise GuardianUnavailable("seq mismatch")
        return resp

    # -- API -----------------------------------------------------------
    def hello(self, scheduler_pid: int, creation_time: str = "") -> dict:
        return self.call("hello", scheduler_pid=int(scheduler_pid),
                         creation_time=creation_time)

    def adopt(self, attempt_id: str, job_handle: int, child_pid: int,
              creation_time: str = "") -> dict:
        return self.call("adopt", attempt_id=attempt_id,
                         job_handle=int(job_handle), child_pid=int(child_pid),
                         creation_time=creation_time)

    def release(self, attempt_id: str, path: str = "terminated") -> dict:
        return self.call("release", attempt_id=attempt_id, path=path)

    def status(self) -> dict:
        return self.call("status")
