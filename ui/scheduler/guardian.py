"""Guardian (Phase 2a): witness + crash cleanup for scheduler-owned Jobs.

Run as a separate process. It owns a named pipe, takes a pulled copy of each
Job handle, and when the scheduler process dies it terminates and verifies the
tree, then writes a `cleanup_complete` record to the ledger.

Honest scope of this increment:
  * The Job is still created by the scheduler (Phase 1). The guardian takes its
    copy immediately after creation, so ownership continuity starts at adopt,
    not at creation. That gap is documented, not hidden.
  * Pipes use PeekNamedPipe polling, not overlapped I/O.
"""
from __future__ import annotations

import ctypes
import json
import os
import struct
import sys
import time
import traceback
from ctypes import wintypes

from .ledger import Ledger

k32 = ctypes.WinDLL("kernel32", use_last_error=True)

PIPE_NAME = r"\\.\pipe\tela-gpu-custody-v1"
ERROR_PIPE_CONNECTED = 535
ERROR_BROKEN_PIPE = 109
ERROR_PIPE_NOT_CONNECTED = 233
PIPE_ACCESS_DUPLEX = 0x00000003
PIPE_TYPE_BYTE = 0x00000000
PIPE_READMODE_BYTE = 0x00000000
PIPE_WAIT = 0x00000000
PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
STILL_ACTIVE = 259
WAIT_OBJECT_0 = 0
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_DUP_HANDLE = 0x0040
PROCESS_SYNCHRONIZE = 0x00100000
DUPLICATE_SAME_ACCESS = 0x0002


class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", wintypes.LARGE_INTEGER),
        ("TotalKernelTime", wintypes.LARGE_INTEGER),
        ("ThisPeriodTotalUserTime", wintypes.LARGE_INTEGER),
        ("ThisPeriodTotalKernelTime", wintypes.LARGE_INTEGER),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD)]


class JOBOBJECT_BASIC_PROCESS_ID_LIST(ctypes.Structure):
    _fields_ = [("NumberOfAssignedProcesses", wintypes.DWORD),
                ("NumberOfProcessIdsInList", wintypes.DWORD),
                ("ProcessIdList", ctypes.c_size_t * 256)]


k32.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.LPVOID]
k32.CreateNamedPipeW.restype = wintypes.HANDLE
k32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
k32.ConnectNamedPipe.restype = wintypes.BOOL
k32.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
k32.DisconnectNamedPipe.restype = wintypes.BOOL
k32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                         ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.ReadFile.restype = wintypes.BOOL
k32.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                          ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.WriteFile.restype = wintypes.BOOL
k32.PeekNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                              wintypes.LPVOID, ctypes.POINTER(wintypes.DWORD),
                              ctypes.POINTER(wintypes.DWORD)]
k32.PeekNamedPipe.restype = wintypes.BOOL
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.OpenProcess.restype = wintypes.HANDLE
k32.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
                                ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
                                wintypes.BOOL, wintypes.DWORD]
k32.DuplicateHandle.restype = wintypes.BOOL
k32.GetCurrentProcess.restype = wintypes.HANDLE
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.WaitForSingleObject.restype = wintypes.DWORD
k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.GetExitCodeProcess.restype = wintypes.BOOL
k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                          wintypes.LPVOID, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.DWORD)]
k32.QueryInformationJobObject.restype = wintypes.BOOL
k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.TerminateJobObject.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CloseHandle.restype = wintypes.BOOL
k32.GetProcessTimes.argtypes = [wintypes.HANDLE,
                                ctypes.POINTER(wintypes.FILETIME),
                                ctypes.POINTER(wintypes.FILETIME),
                                ctypes.POINTER(wintypes.FILETIME),
                                ctypes.POINTER(wintypes.FILETIME)]
k32.GetProcessTimes.restype = wintypes.BOOL


def _close(h):
    if h and h != ctypes.c_void_p(-1).value:
        try:
            k32.CloseHandle(h)
        except Exception:
            pass


def _active(h_job):
    acc = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
    need = wintypes.DWORD(0)
    ok = k32.QueryInformationJobObject(h_job, 1, ctypes.byref(acc),
                                       ctypes.sizeof(acc), ctypes.byref(need))
    return (bool(ok), int(acc.ActiveProcesses))


def _pids(h_job):
    buf = JOBOBJECT_BASIC_PROCESS_ID_LIST()
    need = wintypes.DWORD(0)
    ok = k32.QueryInformationJobObject(h_job, 3, ctypes.byref(buf),
                                       ctypes.sizeof(buf), ctypes.byref(need))
    if not ok:
        return (False, [])
    n = int(buf.NumberOfProcessIdsInList)
    return (True, [int(buf.ProcessIdList[i]) for i in range(n)])


def _alive(pid):
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return False
    try:
        code = wintypes.DWORD(0)
        k32.GetExitCodeProcess(h, ctypes.byref(code))
        return code.value == STILL_ACTIVE
    finally:
        _close(h)


def _read_frame(h_pipe, timeout_s=5.0):
    deadline = time.time() + timeout_s
    buf = b""
    while len(buf) < 4 and time.time() < deadline:
        avail = wintypes.DWORD(0)
        if not k32.PeekNamedPipe(h_pipe, None, 0, None, ctypes.byref(avail), None):
            return False
        if avail.value == 0:
            time.sleep(0.02)
            continue
        n = min(int(avail.value), 4 - len(buf))
        chunk = ctypes.create_string_buffer(n)
        got = wintypes.DWORD(0)
        if not k32.ReadFile(h_pipe, chunk, n, ctypes.byref(got), None) or not got.value:
            return False
        buf += chunk.raw[:got.value]
    if len(buf) < 4:
        return None
    (size,) = struct.unpack("<I", buf)
    if size <= 0 or size > 65536:
        return None
    data = b""
    while len(data) < size and time.time() < deadline:
        avail = wintypes.DWORD(0)
        k32.PeekNamedPipe(h_pipe, None, 0, None, ctypes.byref(avail), None)
        if avail.value == 0:
            time.sleep(0.02)
            continue
        n = min(int(avail.value), size - len(data))
        chunk = ctypes.create_string_buffer(n)
        got = wintypes.DWORD(0)
        if not k32.ReadFile(h_pipe, chunk, n, ctypes.byref(got), None) or not got.value:
            return False
        data += chunk.raw[:got.value]
    try:
        return json.loads(data.decode("utf-8"))
    except ValueError:
        return None


def _write_frame(h_pipe, obj):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    head = struct.pack("<I", len(data))
    written = wintypes.DWORD(0)
    if not k32.WriteFile(h_pipe, head, 4, ctypes.byref(written), None):
        return False
    if not k32.WriteFile(h_pipe, data, len(data), ctypes.byref(written), None):
        return False
    return True


class Guardian:
    def __init__(self, ledger_path=None):
        self.ledger = Ledger(ledger_path or os.environ.get("TELA_CUSTODY_LEDGER"))
        self.jobs = {}          # attempt_id -> dict(h_job, pid, creation, adopted_at)
        self.h_scheduler = None
        self.scheduler_pid = 0
        self.stop = False

    # -- cleanup -------------------------------------------------------
    def cleanup_job(self, attempt_id, path="terminated"):
        job = self.jobs.get(attempt_id)
        if not job:
            return None
        h_job = job["h_job"]
        t0 = time.time()
        ok_a0, active0 = _active(h_job)
        terminate_ok = None
        if active0 > 0:
            terminate_ok = bool(k32.TerminateJobObject(h_job, 1))
        ok_a, active = _active(h_job)
        ok_p, pids = _pids(h_job)
        items = []
        for pid in pids:
            items.append({"pid": pid, "alive": _alive(pid)})
            k32.WaitForSingleObject(h_job, 100)
        ok_a, active = _active(h_job)
        ok_p, pids = _pids(h_job)
        elapsed = time.time() - t0
        terminate_gate = True if terminate_ok is None else terminate_ok
        confirmed = bool(terminate_gate and ok_a and active == 0 and ok_p and not pids)
        kind = "cleanup_complete" if confirmed else "cleanup_failed"
        self.ledger.append(kind, attempt_id, path=path,
                           evidence="guardian_observed",
                           terminate_ok=terminate_ok,
                           active_after=active, pid_list_len=len(pids),
                           items=items, elapsed_s=round(elapsed, 3),
                           guardian_pid=os.getpid())
        _close(h_job)
        self.jobs.pop(attempt_id, None)
        return {"confirmed": confirmed, "kind": kind}

    def cleanup_all(self):
        out = []
        for attempt_id in list(self.jobs):
            out.append(self.cleanup_job(attempt_id))
        return out

    # -- commands ------------------------------------------------------
    def handle(self, req):
        cmd = req.get("cmd")
        if cmd == "hello":
            pid = int(req.get("scheduler_pid") or 0)
            self.scheduler_pid = pid
            h = k32.OpenProcess(PROCESS_SYNCHRONIZE | PROCESS_DUP_HANDLE, False, pid)
            self.h_scheduler = h if h else None
            self.ledger.append("guardian_hello", "", scheduler_pid=pid,
                               ok=bool(h), guardian_pid=os.getpid())
            return {"ok": True, "guardian_pid": os.getpid(),
                    "ledger_tail": self.ledger.tail, "scheduler_seen": bool(h)}
        if cmd == "adopt":
            attempt_id = str(req.get("attempt_id"))
            h_src = int(req.get("job_handle") or 0)
            pid = int(req.get("child_pid") or 0)
            creation = str(req.get("creation_time") or "")
            if not self.h_scheduler:
                return {"ok": False, "error": "no scheduler handle"}
            dup = wintypes.HANDLE()
            ok = k32.DuplicateHandle(self.h_scheduler, h_src,
                                     k32.GetCurrentProcess(), ctypes.byref(dup),
                                     0, False, DUPLICATE_SAME_ACCESS)
            if not ok:
                return {"ok": False, "error": f"dup failed err={ctypes.get_last_error()}"}
            ok_a, active = _active(dup)
            self.jobs[attempt_id] = {"h_job": dup, "child_pid": pid,
                                     "creation_time": creation,
                                     "adopted_at": time.time()}
            self.ledger.append("adopt_job", attempt_id, child_pid=pid,
                               creation_time=creation, active=active,
                               guardian_pid=os.getpid())
            return {"ok": True, "active": active, "ledger_seq": self.ledger.tail["seq"]}
        if cmd == "status":
            return {"ok": True, "jobs": list(self.jobs),
                    "ledger_tail": self.ledger.tail,
                    "scheduler_alive": self._scheduler_alive()}
        if cmd == "release":
            attempt_id = str(req.get("attempt_id"))
            res = self.cleanup_job(attempt_id, path=str(req.get("path") or "terminated"))
            return {"ok": bool(res), "result": res}
        if cmd == "shutdown":
            if self.jobs:
                return {"ok": False, "error": "jobs still active",
                        "jobs": list(self.jobs)}
            self.stop = True
            self.ledger.append("guardian_shutdown", "")
            return {"ok": True}
        return {"ok": False, "error": f"unknown cmd {cmd!r}"}

    def _scheduler_alive(self):
        if not self.h_scheduler:
            return False
        return k32.WaitForSingleObject(self.h_scheduler, 0) != WAIT_OBJECT_0

    # -- main loop -----------------------------------------------------
    def serve(self):
        pipe = k32.CreateNamedPipeW(PIPE_NAME, PIPE_ACCESS_DUPLEX,
                                    PIPE_TYPE_BYTE | PIPE_READMODE_BYTE
                                    | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
                                    1, 65536, 65536, 0, None)
        if not pipe or pipe == ctypes.c_void_p(-1).value:
            raise SystemExit(f"CreateNamedPipeW failed err={ctypes.get_last_error()}")
        try:
            connected = bool(k32.ConnectNamedPipe(pipe, None))
            err = ctypes.get_last_error()
            if not connected and err != ERROR_PIPE_CONNECTED:
                raise SystemExit(f"ConnectNamedPipe failed err={err}")
            last_check = 0.0
            while not self.stop:
                if self.h_scheduler and not self._scheduler_alive():
                    self.ledger.append("scheduler_died", "",
                                       guardian_pid=os.getpid(),
                                       jobs=list(self.jobs))
                    self.cleanup_all()
                    break
                req = _read_frame(pipe, timeout_s=0.3)
                if req is False:
                    # client disconnected (scheduler exited or was killed)
                    self.ledger.append("client_disconnected", "",
                                       guardian_pid=os.getpid(),
                                       jobs=list(self.jobs))
                    self.cleanup_all()
                    break
                if req is None:
                    if time.time() - last_check > 0.25:
                        last_check = time.time()
                    continue
                try:
                    resp = self.handle(req)
                except Exception as exc:
                    resp = {"ok": False,
                            "error": f"{type(exc).__name__}: {exc}"}
                    self.ledger.append("guardian_error", "",
                                       detail=traceback.format_exc()[-800:])
                resp = dict(resp)
                resp["seq"] = req.get("seq")
                if not _write_frame(pipe, resp):
                    break
        finally:
            self.cleanup_all()
            _close(pipe)
            if self.h_scheduler:
                _close(self.h_scheduler)


def main():
    g = Guardian()
    g.serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
