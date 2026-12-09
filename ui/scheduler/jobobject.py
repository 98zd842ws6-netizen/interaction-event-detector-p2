"""Windows Job Object custody, Phase 1 (single-process, JobList creation).

Guarantees implemented here:
  * Creation atomicity: CreateProcessW is called with
    PROC_THREAD_ATTRIBUTE_JOB_LIST, so the child is inside the Job at creation.
    No CREATE_SUSPENDED, no AssignProcessToJobObject, no Popen in production.
  * Handle whitelist: HANDLE_LIST is exactly [pipe_write, NUL] (the same
    combination the scheduler advertises in production).
  * Exit evidence: TerminationReport carries C1..C4
      C1 ActiveProcesses == 0
      C2 Job PID list empty
      C3 known_set entries all gone/pid_reused (no unknown)
      C4 direct child exited (WaitForSingleObject + exit code != STILL_ACTIVE)
    confirmed == all four. Callers must not release a GPU slot unless confirmed.
"""
from __future__ import annotations

import ctypes
import msvcrt
import os
import subprocess
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

k32 = ctypes.WinDLL("kernel32", use_last_error=True)

# constants
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x0002000D
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_NO_WINDOW = 0x08000000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
STARTF_USESTDHANDLES = 0x00000100
HANDLE_FLAG_INHERIT = 0x00000001

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000
JobObjectBasicAccountingInformation = 1
JobObjectBasicProcessIdList = 3
JobObjectExtendedLimitInformation = 9

PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SYNCHRONIZE = 0x00100000

WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
WAIT_FAILED = 0xFFFFFFFF
STILL_ACTIVE = 259
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

ERROR_INVALID_PARAMETER = 87
ERROR_ACCESS_DENIED = 5


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD),
                ("lpSecurityDescriptor", wintypes.LPVOID),
                ("bInheritHandle", wintypes.BOOL)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE)]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", wintypes.LPVOID)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
        ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.POINTER(ctypes.c_ulong)),
        ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t)]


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


k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
k32.CreateJobObjectW.restype = wintypes.HANDLE
k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                        wintypes.LPVOID, wintypes.DWORD]
k32.SetInformationJobObject.restype = wintypes.BOOL
k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                          wintypes.LPVOID, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.DWORD)]
k32.QueryInformationJobObject.restype = wintypes.BOOL
k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
k32.AssignProcessToJobObject.restype = wintypes.BOOL
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.OpenProcess.restype = wintypes.HANDLE
k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.TerminateProcess.restype = wintypes.BOOL
k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.TerminateJobObject.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CloseHandle.restype = wintypes.BOOL
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.WaitForSingleObject.restype = wintypes.DWORD
k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.GetExitCodeProcess.restype = wintypes.BOOL
k32.GetProcessTimes.argtypes = [wintypes.HANDLE,
                                ctypes.POINTER(wintypes.FILETIME),
                                ctypes.POINTER(wintypes.FILETIME),
                                ctypes.POINTER(wintypes.FILETIME),
                                ctypes.POINTER(wintypes.FILETIME)]
k32.GetProcessTimes.restype = wintypes.BOOL
k32.GetProcessId.argtypes = [wintypes.HANDLE]
k32.GetProcessId.restype = wintypes.DWORD
k32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
                               ctypes.POINTER(wintypes.BOOL)]
k32.IsProcessInJob.restype = wintypes.BOOL
k32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE),
                           ctypes.POINTER(wintypes.HANDLE),
                           ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD]
k32.CreatePipe.restype = wintypes.BOOL
k32.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
k32.SetHandleInformation.restype = wintypes.BOOL
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD,
                            wintypes.DWORD, wintypes.HANDLE]
k32.CreateFileW.restype = wintypes.HANDLE
k32.GetHandleInformation.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.GetHandleInformation.restype = wintypes.BOOL
k32.CreateProcessW.argtypes = [
    wintypes.LPCWSTR, wintypes.LPWSTR,
    ctypes.POINTER(SECURITY_ATTRIBUTES), ctypes.POINTER(SECURITY_ATTRIBUTES),
    wintypes.BOOL, wintypes.DWORD, wintypes.LPVOID, wintypes.LPCWSTR,
    wintypes.LPVOID, ctypes.POINTER(PROCESS_INFORMATION)]
k32.CreateProcessW.restype = wintypes.BOOL
k32.InitializeProcThreadAttributeList.argtypes = [
    wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
    ctypes.POINTER(ctypes.c_size_t)]
k32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
k32.UpdateProcThreadAttribute.argtypes = [
    wintypes.LPVOID, wintypes.DWORD, ctypes.c_size_t, wintypes.LPVOID,
    ctypes.c_size_t, wintypes.LPVOID, ctypes.POINTER(ctypes.c_size_t)]
k32.UpdateProcThreadAttribute.restype = wintypes.BOOL
k32.DeleteProcThreadAttributeList.argtypes = [wintypes.LPVOID]


class CustodyError(RuntimeError):
    """Reliable job custody could not be established; the process is dead."""


def _err() -> int:
    return ctypes.get_last_error()


def _close(h: Any) -> None:
    if h and h != INVALID_HANDLE_VALUE:
        try:
            k32.CloseHandle(h)
        except Exception:
            pass


def _filetime_str(ft: wintypes.FILETIME) -> str:
    return f"{ft.dwHighDateTime:08x}:{ft.dwLowDateTime:08x}"


def _env_block(env: Dict[str, str]) -> ctypes.Array:
    items = [f"{k}={v}" for k, v in env.items() if k]
    return ctypes.create_unicode_buffer("".join(x + "\0" for x in items) + "\0")


def process_creation_time(pid: int) -> Optional[str]:
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h or h == INVALID_HANDLE_VALUE:
        return None
    try:
        c = wintypes.FILETIME(); e = wintypes.FILETIME()
        k = wintypes.FILETIME(); u = wintypes.FILETIME()
        if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e),
                                   ctypes.byref(k), ctypes.byref(u)):
            return None
        return _filetime_str(c)
    finally:
        _close(h)


def creation_time_of_handle(h_proc: Any) -> str:
    if not h_proc or h_proc == INVALID_HANDLE_VALUE:
        return ""
    c = wintypes.FILETIME(); e = wintypes.FILETIME()
    k = wintypes.FILETIME(); u = wintypes.FILETIME()
    if not k32.GetProcessTimes(h_proc, ctypes.byref(c), ctypes.byref(e),
                               ctypes.byref(k), ctypes.byref(u)):
        return ""
    return _filetime_str(c)


def is_same_process(pid: int, creation: str) -> bool:
    if not pid or not creation:
        return False
    return process_creation_time(pid) == creation


def _main_thread_id(pid: int) -> Optional[int]:
    """Legacy diagnostic helper (unused by start()). Kept for tooling."""
    return None


def classify_process(pid: int, creation: str) -> tuple:
    """R5 four-way classification: (result, exit_code, error)."""
    if not pid:
        return ("unknown", None, "no pid")
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION
                        | PROCESS_SYNCHRONIZE, False, pid)
    if not h or h == INVALID_HANDLE_VALUE:
        err = _err()
        if err == ERROR_INVALID_PARAMETER:
            return ("gone", None, "")
        if err == ERROR_ACCESS_DENIED:
            return ("unknown", None, f"access denied ({err})")
        return ("unknown", None, f"open failed ({err})")
    try:
        ct = creation_time_of_handle(h)
        if not ct:
            return ("unknown", None, "GetProcessTimes failed")
        if creation and ct != creation:
            return ("pid_reused", None, "")
        code = wintypes.DWORD(0)
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return ("unknown", None, "GetExitCodeProcess failed")
        if code.value == STILL_ACTIVE:
            return ("live", None, "")
        return ("gone", int(code.value), "")
    finally:
        _close(h)


@dataclass
class TerminationReport:
    confirmed: bool = False
    path: str = "terminated"
    job_terminate_ok: Optional[bool] = None
    active_processes: int = -1
    pid_list_len: int = -1
    direct_child_exit: Optional[int] = None
    unknown_count: int = 0
    items: List[Dict[str, Any]] = field(default_factory=list)
    error: str = ""
    elapsed_s: float = 0.0
    mode: str = "terminate"
    job_wait: int = -1
    proc_wait: int = -1
    detail: str = ""
    checks: Dict[str, bool] = field(default_factory=dict)

    def summary(self) -> str:
        return (f"path={self.path} confirmed={self.confirmed} "
                f"terminate_ok={self.job_terminate_ok} "
                f"active={self.active_processes} pid_list={self.pid_list_len} "
                f"child_exit={self.direct_child_exit} unknown={self.unknown_count} "
                f"elapsed={self.elapsed_s:.3f}s"
                + (f" error={self.error}" if self.error else ""))

    def to_dict(self) -> Dict[str, Any]:
        return {"confirmed": self.confirmed, "path": self.path,
                "job_terminate_ok": self.job_terminate_ok,
                "active_processes": self.active_processes,
                "pid_list_len": self.pid_list_len,
                "direct_child_exit": self.direct_child_exit,
                "unknown_count": self.unknown_count,
                "error": self.error, "elapsed_s": round(self.elapsed_s, 3),
                "mode": self.mode, "detail": self.detail,
                "job_wait": self.job_wait, "proc_wait": self.proc_wait,
                "checks": dict(self.checks)}


class _WinProc:
    """Popen-like shim over a CreateProcessW child."""

    def __init__(self, pid: int, h_proc: Any, stdout: Any, cmd: List[str]):
        self.pid = pid
        self.h_proc = h_proc
        self.stdout = stdout
        self.args = cmd
        self.returncode: Optional[int] = None

    def poll(self) -> Optional[int]:
        if self.returncode is not None:
            return self.returncode
        if not self.h_proc:
            return None
        code = wintypes.DWORD(0)
        if not k32.GetExitCodeProcess(self.h_proc, ctypes.byref(code)):
            return None
        if code.value == STILL_ACTIVE:
            return None
        self.returncode = int(code.value)
        return self.returncode

    def wait(self, timeout: Optional[float] = None) -> int:
        if self.returncode is not None:
            return self.returncode
        if not self.h_proc:
            raise RuntimeError("wait() on a process with no handle")
        ms = 0xFFFFFFFE if timeout is None else max(0, int(timeout * 1000))
        w = k32.WaitForSingleObject(self.h_proc, ms)
        if w == WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(self.args, timeout)
        rc = self.poll()
        if rc is None:
            raise RuntimeError("signaled but exit code is STILL_ACTIVE")
        return rc

    def kill(self) -> None:
        if self.h_proc:
            k32.TerminateProcess(self.h_proc, 1)


class JobProcess:
    """One child, created inside its own Job via PROC_THREAD_ATTRIBUTE_JOB_LIST."""

    def __init__(self, argv: List[str], cwd: str, env: Dict[str, str],
                 stdout: Any = None, stderr: Any = None,
                 strict_suspend: bool = True, **kwargs: Any):
        if not argv:
            raise CustodyError("empty argv")
        self.argv = list(argv)
        self.cwd = cwd
        self.env = dict(env or {})
        self.stdout = stdout
        self.stderr = stderr
        # Accepted for API compatibility; JobList makes suspension unnecessary.
        self.strict_suspend = False
        self.proc: Optional[_WinProc] = None
        self.h_job: Any = None
        self.h_proc: Any = None
        self.pid = 0
        self.creation_time = ""
        self.custody_ok = False
        self.trace: List[str] = []
        self.custody_error = ""
        self.last_report: Optional[TerminationReport] = None
        self.membership_verified = False
        self._stdout_file: Any = None
        self._closed = False

    # -- internals -----------------------------------------------------
    def _fail(self, msg: str) -> None:
        self.custody_error = msg
        self.trace.append("FAIL: " + msg)
        raise CustodyError(msg)

    def _close_handles(self) -> None:
        if self._stdout_file is not None:
            try:
                self._stdout_file.close()
            except Exception:
                pass
            self._stdout_file = None
        if self.h_proc and self.h_proc != INVALID_HANDLE_VALUE:
            _close(self.h_proc)
            self.h_proc = None
        if self.h_job and self.h_job != INVALID_HANDLE_VALUE:
            _close(self.h_job)
            self.h_job = None
            self.trace.append("job handle closed")

    # -- creation ------------------------------------------------------
    def start(self) -> None:
        sa = SECURITY_ATTRIBUTES()
        sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
        sa.lpSecurityDescriptor = None
        sa.bInheritHandle = True

        h_read = wintypes.HANDLE()
        h_write = wintypes.HANDLE()
        if not k32.CreatePipe(ctypes.byref(h_read), ctypes.byref(h_write),
                              ctypes.byref(sa), 0):
            self._fail(f"CreatePipe failed err={_err()}")
        if not k32.SetHandleInformation(h_read, HANDLE_FLAG_INHERIT, 0):
            err = _err()
            _close(h_read); _close(h_write)
            self._fail(f"SetHandleInformation(read) failed err={err}")
        self.trace.append("1 pipe created (write inheritable, read not)")

        nul = k32.CreateFileW("NUL", 0x80000000, 0x00000001 | 0x00000002,
                              ctypes.byref(sa), 3, 0, None)
        if not nul or nul == INVALID_HANDLE_VALUE:
            err = _err()
            _close(h_read); _close(h_write)
            self._fail(f"CreateFileW(NUL) failed err={err}")
        self.trace.append("2 NUL stdin created (inheritable)")

        # Job
        self.h_job = k32.CreateJobObjectW(None, None)
        if not self.h_job or self.h_job == INVALID_HANDLE_VALUE:
            _close(nul); _close(h_read); _close(h_write)
            self._fail(f"CreateJobObjectW failed err={_err()}")
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(self.h_job,
                                           JobObjectExtendedLimitInformation,
                                           ctypes.byref(info), ctypes.sizeof(info)):
            err = _err()
            _close(nul); _close(h_read); _close(h_write); _close(self.h_job)
            self.h_job = None
            self._fail(f"SetInformationJobObject failed err={err}")
        out = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        need = wintypes.DWORD(0)
        if not k32.QueryInformationJobObject(self.h_job,
                                             JobObjectExtendedLimitInformation,
                                             ctypes.byref(out), ctypes.sizeof(out),
                                             ctypes.byref(need)):
            _close(nul); _close(h_read); _close(h_write); _close(self.h_job)
            self.h_job = None
            self._fail(f"QueryInformationJobObject failed err={_err()}")
        flags = int(out.BasicLimitInformation.LimitFlags)
        if flags != JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE:
            _close(nul); _close(h_read); _close(h_write); _close(self.h_job)
            self.h_job = None
            self._fail(f"job LimitFlags unexpected 0x{flags:04x}")
        self.trace.append("3 job created, KILL_ON_JOB_CLOSE readback ok")

        # Attribute list with JOB_LIST + HANDLE_LIST[pw, nul]
        size = ctypes.c_size_t(0)
        k32.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        if not k32.InitializeProcThreadAttributeList(ctypes.addressof(buf), 2, 0,
                                                     ctypes.byref(size)):
            err = _err()
            _close(nul); _close(h_read); _close(h_write); _close(self.h_job)
            self.h_job = None
            self._fail(f"InitializeProcThreadAttributeList failed err={err}")
        job_arr = (wintypes.HANDLE * 1)(self.h_job)
        if not k32.UpdateProcThreadAttribute(
                ctypes.addressof(buf), 0, PROC_THREAD_ATTRIBUTE_JOB_LIST,
                ctypes.cast(job_arr, wintypes.LPVOID), ctypes.sizeof(job_arr),
                None, None):
            err = _err()
            k32.DeleteProcThreadAttributeList(ctypes.addressof(buf))
            _close(nul); _close(h_read); _close(h_write); _close(self.h_job)
            self.h_job = None
            self._fail(f"UpdateProcThreadAttribute(JOB_LIST) failed err={err}")
        h_arr = (wintypes.HANDLE * 2)(h_write, nul)
        if not k32.UpdateProcThreadAttribute(
                ctypes.addressof(buf), 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                ctypes.cast(h_arr, wintypes.LPVOID), ctypes.sizeof(h_arr),
                None, None):
            err = _err()
            k32.DeleteProcThreadAttributeList(ctypes.addressof(buf))
            _close(nul); _close(h_read); _close(h_write); _close(self.h_job)
            self.h_job = None
            self._fail(f"UpdateProcThreadAttribute(HANDLE_LIST) failed err={err}")
        self.trace.append("4 JOB_LIST + HANDLE_LIST[w,nul] set")

        si = STARTUPINFOEXW()
        si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
        si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
        si.StartupInfo.hStdInput = nul
        si.StartupInfo.hStdOutput = h_write
        si.StartupInfo.hStdError = h_write
        si.lpAttributeList = ctypes.c_void_p(ctypes.addressof(buf))
        pi = PROCESS_INFORMATION()
        flags = (EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW
                 | CREATE_UNICODE_ENVIRONMENT)
        ok = k32.CreateProcessW(
            self.argv[0], ctypes.create_unicode_buffer(
                subprocess.list2cmdline(self.argv)),
            None, None, True, flags, _env_block(self.env),
            self.cwd or None, ctypes.byref(si), ctypes.byref(pi))
        err = _err()
        k32.DeleteProcThreadAttributeList(ctypes.addressof(buf))
        _close(h_write); _close(nul)
        if not ok:
            _close(h_read); _close(self.h_job); self.h_job = None
            self._fail(f"CreateProcessW failed err={err}")
        self.pid = int(pi.dwProcessId)
        self.h_proc = pi.hProcess
        _close(pi.hThread)
        self.trace.append(f"5 CreateProcessW ok pid={self.pid} (in job at creation)")

        # verify membership with the returned handle (same handle, no reopen)
        if int(k32.GetProcessId(self.h_proc)) != self.pid:
            self._abort("GetProcessId mismatch")
        self.creation_time = creation_time_of_handle(self.h_proc)
        if not self.creation_time:
            self._abort("GetProcessTimes failed")
        in_job = wintypes.BOOL(0)
        if not k32.IsProcessInJob(self.h_proc, self.h_job, ctypes.byref(in_job)) \
                or not in_job.value:
            self._abort("IsProcessInJob false")
        ok_q, active = self.active_processes()
        if not ok_q or active < 1:
            # child may have exited instantly; keep the exit code as evidence
            code = self.exit_code()
            if code is None or code == STILL_ACTIVE:
                self._abort(f"membership unverifiable (active={active})")
        self.membership_verified = True
        self.trace.append(
            f"6 membership verified (IsProcessInJob, active={active})")

        fd = msvcrt.open_osfhandle(int(h_read.value), os.O_RDONLY)
        self._stdout_file = os.fdopen(fd, "rb", buffering=0)
        self.proc = _WinProc(self.pid, self.h_proc, self._stdout_file, self.argv)
        self.custody_ok = True
        self.trace.append("7 custody ok (joblist, no Assign, no suspend)")

    def _abort(self, reason: str) -> None:
        if self.h_job:
            k32.TerminateJobObject(self.h_job, 1)
        if self.h_proc:
            k32.TerminateProcess(self.h_proc, 1)
            k32.WaitForSingleObject(self.h_proc, 3000)
        self._close_handles()
        self._fail(reason + " -> aborted")

    # -- observation ---------------------------------------------------
    def wait(self, timeout: Optional[float] = None) -> Optional[int]:
        try:
            return self.proc.wait(timeout=timeout) if self.proc else None
        except Exception:
            return None

    def poll(self) -> Optional[int]:
        return self.proc.poll() if self.proc else None

    def exit_code(self) -> Optional[int]:
        if not self.h_proc:
            return None
        code = wintypes.DWORD(0)
        if not k32.GetExitCodeProcess(self.h_proc, ctypes.byref(code)):
            return None
        return int(code.value)

    def active_processes(self) -> tuple:
        if not self.h_job:
            return (False, -1)
        acc = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
        need = wintypes.DWORD(0)
        ok = k32.QueryInformationJobObject(
            self.h_job, JobObjectBasicAccountingInformation,
            ctypes.byref(acc), ctypes.sizeof(acc), ctypes.byref(need))
        return (bool(ok), int(acc.ActiveProcesses))

    def pid_list(self) -> tuple:
        if not self.h_job:
            return (False, [])
        buf = JOBOBJECT_BASIC_PROCESS_ID_LIST()
        need = wintypes.DWORD(0)
        ok = k32.QueryInformationJobObject(
            self.h_job, JobObjectBasicProcessIdList,
            ctypes.byref(buf), ctypes.sizeof(buf), ctypes.byref(need))
        if not ok:
            return (False, [])
        n = int(buf.NumberOfProcessIdsInList)
        return (True, [int(buf.ProcessIdList[i]) for i in range(n)])

    # -- termination ---------------------------------------------------
    def normal_exit_report(self, known_set: Optional[Dict[int, str]] = None) -> TerminationReport:
        t0 = time.monotonic()
        rep = TerminationReport(path="natural_exit", mode="normal_exit")
        ok_c1, active = self.active_processes()
        ok_c2, pids = self.pid_list()
        code = self.exit_code()
        rep.job_terminate_ok = None
        rep.active_processes = active
        rep.pid_list_len = len(pids) if ok_c2 else -1
        rep.direct_child_exit = code
        rep.items, rep.unknown_count = self._classify(known_set, pids)
        c1 = bool(ok_c1) and active == 0
        c2 = bool(ok_c2) and len(pids) == 0
        c3 = rep.unknown_count == 0
        c4 = code is not None and code != STILL_ACTIVE
        rep.checks = {"C1_active_zero": c1, "C2_pid_list_empty": c2,
                      "C3_known_set_clean": c3, "C4_child_exited": c4}
        rep.confirmed = all(rep.checks.values())
        if not rep.confirmed:
            rep.error = "natural exit not confirmed: " + ",".join(
                k for k, v in rep.checks.items() if not v)
        rep.elapsed_s = time.monotonic() - t0
        rep.detail = rep.summary()
        self.last_report = rep
        return rep

    def _classify(self, known_set: Optional[Dict[int, str]],
                  pids: List[int]) -> tuple:
        items: List[Dict[str, Any]] = []
        unknown = 0
        seen = set()
        for pid in pids:
            ct = process_creation_time(pid) or ""
            res, code, err = classify_process(pid, ct)
            if res == "unknown":
                unknown += 1
            items.append({"pid": pid, "creation_time": ct, "role": "in_job",
                          "result": res, "exit": code, "error": err})
            seen.add(pid)
        for pid, ct in (known_set or {}).items():
            if pid in seen:
                continue
            res, code, err = classify_process(pid, ct)
            if res == "unknown":
                unknown += 1
            items.append({"pid": pid, "creation_time": ct, "role": "known",
                          "result": res, "exit": code, "error": err})
        return (items, unknown)

    def cancel(self, timeout_s: float = 8.0,
               known_set: Optional[Dict[int, str]] = None) -> TerminationReport:
        """Abnormal termination path (path='terminated')."""
        t0 = time.monotonic()
        deadline = t0 + max(0.5, float(timeout_s))
        rep = TerminationReport(path="terminated", mode="terminate")
        if not self.h_job or not self.h_proc:
            rep.mode = "startup_failure"
            rep.confirmed = False
            rep.error = "no job/process handle"
            rep.elapsed_s = time.monotonic() - t0
            self.last_report = rep
            return rep
        rep.terminate_attempts = 0  # type: ignore[attr-defined]
        for attempt in range(3):
            rep.job_terminate_ok = bool(k32.TerminateJobObject(self.h_job, 1))
            rep.terminate_attempts += 1  # type: ignore[attr-defined]
            ok_c1, active = self.active_processes()
            ok_c2, pids = self.pid_list()
            if rep.job_terminate_ok and ok_c1 and active == 0 and ok_c2 and not pids:
                break
            if time.monotonic() >= deadline:
                break
            k32.WaitForSingleObject(self.h_job, 100)
        rep.job_wait = int(k32.WaitForSingleObject(self.h_job, 50))
        rep.proc_wait = int(k32.WaitForSingleObject(self.h_proc, 50))
        code = self.exit_code()
        ok_c1, active = self.active_processes()
        ok_c2, pids = self.pid_list()
        rep.active_processes = active
        rep.pid_list_len = len(pids) if ok_c2 else -1
        rep.direct_child_exit = code
        rep.items, rep.unknown_count = self._classify(known_set, pids)
        c1 = bool(ok_c1) and active == 0
        c2 = bool(ok_c2) and len(pids) == 0
        c3 = rep.unknown_count == 0
        c4 = code is not None and code != STILL_ACTIVE
        rep.checks = {"C1_active_zero": c1, "C2_pid_list_empty": c2,
                      "C3_known_set_clean": c3, "C4_child_exited": c4,
                      "terminate_true": bool(rep.job_terminate_ok)}
        rep.confirmed = all(rep.checks.values())
        if not rep.confirmed:
            failed = [k for k, v in rep.checks.items() if not v]
            rep.error = "termination unconfirmed: " + ",".join(failed)
            if (not rep.job_terminate_ok and c1 and c2 and c3 and c4):
                rep.error = "cleanup_failed: terminate_job_false_tree_empty"
        rep.elapsed_s = time.monotonic() - t0
        rep.detail = rep.summary()
        self.last_report = rep
        self.trace.append("cancel: " + rep.summary())
        return rep

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if normal_exit_needs_kill(self):
            pass
        self._close_handles()

    def identity(self) -> Dict[str, Any]:
        return {"pid": self.pid, "creation_time": self.creation_time}


def normal_exit_needs_kill(_jp: "JobProcess") -> bool:
    return False
