"""Windows Job Object process-tree custody (B1 revision R2 + R3).

Design: LOCAL_AI_STUDIO_B1_JOBOBJECT_DESIGN.md §12 (as revised).

Two hard invariants enforced here:

R3 - a GPU process may only run after custody is proven:
    CreateProcessW(SUSPENDED) -> CreateJobObjectW -> KILL_ON_JOB_CLOSE ->
    readback -> AssignProcessToJobObject -> ResumeThread -> identity.
    Any failure => the process is terminated and CustodyError is raised.
    There is NO silent downgrade to the racy "start first, join later" mode.

R2 - termination is a report, not a fire-and-forget call:
    TerminateJobObject return value, Job handle signal, ActiveProcesses == 0 and
    the direct child's GetExitCodeProcess ( != STILL_ACTIVE ) are all checked.
    The process handle stays open until confirmation, so the caller can verify.

The strict mode is the ONLY mode used by the scheduler. ``strict_suspend=False``
exists solely for test helpers and tags its trace lines with ``NONSTRICT``.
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

# ---- constants ------------------------------------------------------------
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000
JobObjectBasicAccountingInformation = 1
JobObjectExtendedLimitInformation = 9

PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SYNCHRONIZE = 0x00100000
THREAD_SUSPEND_RESUME = 0x0002

TH32CS_SNAPTHREAD = 0x00000008
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
STARTF_USESTDHANDLES = 0x00000100
HANDLE_FLAG_INHERIT = 0x00000001

WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
WAIT_FAILED = 0xFFFFFFFF
STILL_ACTIVE = 259


# ---- structures -----------------------------------------------------------

class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


class STARTUPINFOW(ctypes.Structure):
    """Full STARTUPINFOW (18 fields). Truncating this breaks CreateProcessW."""
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
        ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.POINTER(ctypes.c_ulong)),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", wintypes.LARGE_INTEGER),
        ("TotalKernelTime", wintypes.LARGE_INTEGER),
        ("ThisPeriodTotalUserTime", wintypes.LARGE_INTEGER),
        ("ThisPeriodTotalKernelTime", wintypes.LARGE_INTEGER),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    ]


class THREADENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ThreadID", wintypes.DWORD),
        ("th32OwnerProcessID", wintypes.DWORD),
        ("tpBasePri", wintypes.LONG),
        ("tpDeltaPri", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
    ]


# ---- prototypes (explicit, or 64-bit handles get truncated) ----------------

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
k32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.OpenThread.restype = wintypes.HANDLE
k32.ResumeThread.argtypes = [wintypes.HANDLE]
k32.ResumeThread.restype = wintypes.DWORD
k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.TerminateProcess.restype = wintypes.BOOL
k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.TerminateJobObject.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CloseHandle.restype = wintypes.BOOL
k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
k32.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)]
k32.Thread32First.restype = wintypes.BOOL
k32.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)]
k32.Thread32Next.restype = wintypes.BOOL
k32.GetProcessTimes.argtypes = [wintypes.HANDLE,
                                ctypes.POINTER(wintypes.FILETIME),
                                ctypes.POINTER(wintypes.FILETIME),
                                ctypes.POINTER(wintypes.FILETIME),
                                ctypes.POINTER(wintypes.FILETIME)]
k32.GetProcessTimes.restype = wintypes.BOOL
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.WaitForSingleObject.restype = wintypes.DWORD
k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.GetExitCodeProcess.restype = wintypes.BOOL
k32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE),
                           ctypes.POINTER(wintypes.HANDLE),
                           ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD]
k32.CreatePipe.restype = wintypes.BOOL
k32.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
k32.SetHandleInformation.restype = wintypes.BOOL
k32.CreateProcessW.argtypes = [
    wintypes.LPCWSTR, wintypes.LPWSTR,
    ctypes.POINTER(SECURITY_ATTRIBUTES), ctypes.POINTER(SECURITY_ATTRIBUTES),
    wintypes.BOOL, wintypes.DWORD, wintypes.LPVOID, wintypes.LPCWSTR,
    ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION),
]
k32.CreateProcessW.restype = wintypes.BOOL


class CustodyError(RuntimeError):
    """Raised when reliable job-object custody cannot be established."""


# ---- helpers --------------------------------------------------------------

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


def _ms(seconds: float) -> int:
    if seconds <= 0:
        return 0
    return int(min(seconds * 1000.0, 0xFFFFFFFE))


def _env_block(env: Dict[str, str]) -> ctypes.Array:
    """UTF-16LE environment block: KEY=VALUE\\0 ... \\0"""
    items = [f"{k}={v}" for k, v in env.items() if k]
    return ctypes.create_unicode_buffer("".join(x + "\0" for x in items) + "\0")


def process_creation_time(pid: int) -> Optional[str]:
    """Read a process creation timestamp for identity verification."""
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


def is_same_process(pid: int, creation: str) -> bool:
    """PID alone is unsafe (reuse). Compare creation time as well."""
    if not pid or not creation:
        return False
    return process_creation_time(pid) == creation


def creation_time_of_handle(h_proc: Any) -> str:
    """Identity of an already-open process handle (no extra OpenProcess)."""
    if not h_proc or h_proc == INVALID_HANDLE_VALUE:
        return ""
    c = wintypes.FILETIME(); e = wintypes.FILETIME()
    k = wintypes.FILETIME(); u = wintypes.FILETIME()
    if not k32.GetProcessTimes(h_proc, ctypes.byref(c), ctypes.byref(e),
                               ctypes.byref(k), ctypes.byref(u)):
        return ""
    return _filetime_str(c)


def _main_thread_id(pid: int) -> Optional[int]:
    """LEGACY helper (Toolhelp). Not used by start(); kept for diagnostics.

    On this host Thread32First fails with ERROR_NO_MORE_FILES (err 18), which is
    exactly why the strict path uses the thread handle from CreateProcessW.
    """
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return None
    try:
        entry = THREADENTRY32()
        entry.dwSize = ctypes.sizeof(THREADENTRY32)
        if not k32.Thread32First(snap, ctypes.byref(entry)):
            return None
        while True:
            if entry.th32OwnerProcessID == pid:
                return int(entry.th32ThreadID)
            if not k32.Thread32Next(snap, ctypes.byref(entry)):
                break
        return None
    finally:
        _close(snap)


# ---- termination report ---------------------------------------------------

@dataclass
class TerminationReport:
    """Evidence collected while (and after) terminating a Job's process tree.

    ``confirmed`` is True only when ALL of the following were observed:
      * TerminateJobObject returned TRUE (or the process had already exited and
        the job was empty for a normal exit);
      * the Job handle became signaled (WAIT_OBJECT_0);
      * ActiveProcesses == 0 read back from the Job;
      * the direct child's exit code is not STILL_ACTIVE (259).
    """
    confirmed: bool = False
    job_terminate_ok: Optional[bool] = None
    active_processes: int = -1
    direct_child_exit: Optional[int] = None
    error: str = ""
    elapsed_s: float = 0.0
    mode: str = "terminate"          # terminate | normal_exit | startup_failure
    job_wait: int = -1
    proc_wait: int = -1
    detail: str = ""
    checks: Dict[str, bool] = field(default_factory=dict)

    def summary(self) -> str:
        return (
            f"mode={self.mode} confirmed={self.confirmed} "
            f"job_terminate_ok={self.job_terminate_ok} "
            f"job_wait={self.job_wait} proc_wait={self.proc_wait} "
            f"active_processes={self.active_processes} "
            f"direct_child_exit={self.direct_child_exit} "
            f"elapsed={self.elapsed_s:.3f}s"
            + (f" error={self.error}" if self.error else "")
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "confirmed": self.confirmed,
            "job_terminate_ok": self.job_terminate_ok,
            "active_processes": self.active_processes,
            "direct_child_exit": self.direct_child_exit,
            "error": self.error,
            "elapsed_s": round(self.elapsed_s, 3),
            "mode": self.mode,
            "job_wait": self.job_wait,
            "proc_wait": self.proc_wait,
            "detail": self.detail,
        }


class _WinProc:
    """Minimal Popen-compatible shim over a CreateProcessW child.

    SinglePipeLog only needs ``proc.stdout.readline()``; the scheduler needs
    ``pid`` / ``poll()`` / ``wait()``. Both work here without subprocess.Popen.
    """

    def __init__(self, pid: int, h_proc: Any, stdout: Any, cmd: List[str]):
        self.pid = pid
        self.h_proc = h_proc
        self.stdout = stdout
        self.args = cmd
        self.returncode: Optional[int] = None
        self._closed = False

    # -- state ---------------------------------------------------------
    def poll(self) -> Optional[int]:
        if self.returncode is not None:
            return self.returncode
        if not self.h_proc:
            return self.returncode
        code = wintypes.DWORD()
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
        if timeout is None:
            k32.WaitForSingleObject(self.h_proc, 0xFFFFFFFE)
        else:
            w = k32.WaitForSingleObject(self.h_proc, _ms(timeout))
            if w == WAIT_TIMEOUT:
                raise subprocess.TimeoutExpired(self.args, timeout)
        rc = self.poll()
        if rc is None:
            raise RuntimeError("process handle signaled but exit code is STILL_ACTIVE")
        return rc

    def kill(self) -> None:
        if self.h_proc:
            k32.TerminateProcess(self.h_proc, 1)


class JobProcess:
    """One process under one Job Object with KILL_ON_JOB_CLOSE.

    Usage:
        jp = JobProcess(argv, cwd=..., env=..., stdout=PIPE, stderr=STDOUT)
        jp.start()        # establishes strict custody or raises CustodyError
        ... read jp.proc.stdout ...
        report = jp.cancel()   # TerminationReport with four-fold confirmation
        jp.close()
    """

    def __init__(self, argv: List[str], cwd: str, env: Dict[str, str],
                 stdout: Any = None, stderr: Any = None,
                 strict_suspend: bool = True):
        if not argv:
            raise CustodyError("empty argv: refusing to start a process")
        self.argv = list(argv)
        self.cwd = cwd
        self.env = dict(env or {})
        self.stdout = stdout
        self.stderr = stderr
        self.strict_suspend = strict_suspend
        self.proc: Optional[_WinProc] = None
        self.h_job: Any = None
        self.h_proc: Any = None
        self.pid = 0
        self.creation_time = ""
        self.custody_ok = False
        self.suspend_used = False
        self.trace: List[str] = []
        self.custody_error = ""
        self._stdout_file: Any = None
        self._closed = False
        self.last_report: Optional[TerminationReport] = None

    # -- internals -----------------------------------------------------
    def _fail(self, msg: str) -> None:
        self.custody_error = msg
        self.trace.append("FAIL: " + msg)
        raise CustodyError(msg)

    def _cleanup_failed_start(self, reason: str) -> None:
        """Best-effort kill + close on the failure path, WITH a report.

        Never claims success: the report is confirmed only when the direct child
        is provably not STILL_ACTIVE and the job reports zero active processes.
        """
        t0 = time.monotonic()
        deadline = t0 + 3.0
        rep = TerminationReport(mode="startup_failure")
        if self.h_job and self.h_job != INVALID_HANDLE_VALUE:
            rep.job_terminate_ok = bool(k32.TerminateJobObject(self.h_job, 1))
        if self.h_proc and self.h_proc != INVALID_HANDLE_VALUE:
            k32.TerminateProcess(self.h_proc, 1)
            rep.proc_wait = int(k32.WaitForSingleObject(self.h_proc, 3000))
            rep.direct_child_exit = self.exit_code()
        n = self.active_processes()
        while n != 0 and n != -1 and time.monotonic() < deadline:
            k32.WaitForSingleObject(self.h_job,
                                    _ms(min(0.05, max(0.0, deadline - time.monotonic()))))
            n = self.active_processes()
        rep.active_processes = n
        if not self.h_proc and not self.h_job:
            rep.active_processes = 0
            rep.confirmed = True          # nothing was ever created
        else:
            rep.confirmed = (rep.direct_child_exit is not None
                             and rep.direct_child_exit != STILL_ACTIVE
                             and rep.active_processes == 0)
        rep.error = f"custody aborted: {reason}"
        rep.elapsed_s = time.monotonic() - t0
        rep.detail = rep.summary()
        self.last_report = rep
        self.trace.append(f"abort/{reason}: " + rep.summary())
        self._close_handles()
        self.trace.append(f"abort/{reason}: handles closed")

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

    # -- public API ----------------------------------------------------
    def start(self) -> None:
        if self.strict_suspend:
            self._start_strict()
        else:
            self._start_nonstrict()

    def _create_job(self) -> None:
        self.h_job = k32.CreateJobObjectW(None, None)
        if not self.h_job or self.h_job == INVALID_HANDLE_VALUE:
            self._fail(f"CreateJobObjectW failed (err={_err()})")
        self.trace.append("job created")

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(self.h_job,
                                           JobObjectExtendedLimitInformation,
                                           ctypes.byref(info), ctypes.sizeof(info)):
            self._fail(f"SetInformationJobObject failed (err={_err()})")
        self.trace.append("KILL_ON_JOB_CLOSE set")

        out = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        need = wintypes.DWORD()
        if not k32.QueryInformationJobObject(self.h_job,
                                             JobObjectExtendedLimitInformation,
                                             ctypes.byref(out), ctypes.sizeof(out),
                                             ctypes.byref(need)):
            self._fail(f"QueryInformationJobObject failed (err={_err()})")
        if not (out.BasicLimitInformation.LimitFlags
                & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE):
            self._fail("KILL_ON_JOB_CLOSE readback missing")
        self.trace.append("readback verified")

    def _start_strict(self) -> None:
        """CreateProcessW(SUSPENDED) -> Job -> ResumeThread. No race window."""
        # 1. single pipe: child writes, parent reads
        sa = SECURITY_ATTRIBUTES()
        sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
        sa.lpSecurityDescriptor = None
        sa.bInheritHandle = True
        h_read = wintypes.HANDLE()
        h_write = wintypes.HANDLE()
        if not k32.CreatePipe(ctypes.byref(h_read), ctypes.byref(h_write),
                              ctypes.byref(sa), 0):
            self._fail(f"CreatePipe failed (err={_err()})")
        if not k32.SetHandleInformation(h_read, HANDLE_FLAG_INHERIT, 0):
            _close(h_read); _close(h_write)
            self._fail(f"SetHandleInformation(read) failed (err={_err()})")
        self.trace.append("1 anonymous pipe created (read end non-inheritable)")

        cmdline = subprocess.list2cmdline(self.argv)
        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(STARTUPINFOW)
        si.dwFlags = STARTF_USESTDHANDLES
        si.hStdInput = None
        si.hStdOutput = h_write
        si.hStdError = h_write          # single pipe: stderr merged into stdout
        pi = PROCESS_INFORMATION()
        flags = (CREATE_SUSPENDED | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT)

        ok = k32.CreateProcessW(
            self.argv[0], ctypes.create_unicode_buffer(cmdline),
            None, None, True, flags, _env_block(self.env),
            self.cwd or None, ctypes.byref(si), ctypes.byref(pi),
        )
        if not ok:
            err = _err()
            _close(h_read); _close(h_write)
            self._fail(f"CreateProcessW failed (err={err})")
        _close(h_write)                 # parent must not hold the write end
        self.pid = int(pi.dwProcessId)
        self.h_proc = pi.hProcess
        self.trace.append(f"2 created SUSPENDED pid={self.pid} "
                          f"(thread={int(pi.dwThreadId)})")

        # 3. job with KILL_ON_JOB_CLOSE
        try:
            self._create_job()
        except CustodyError:
            # the child is suspended and not yet in any job: kill it explicitly
            self._cleanup_failed_start("job setup failed")
            raise

        # 4. assign while still suspended
        if not k32.AssignProcessToJobObject(self.h_job, self.h_proc):
            err = _err()
            _close(pi.hThread)
            _close(h_read)
            self.proc = _WinProc(self.pid, self.h_proc, None, self.argv)
            self._cleanup_failed_start(f"AssignProcessToJobObject err={err}")
            self._fail(f"AssignProcessToJobObject failed (err={err}); "
                       "process was still suspended and has been terminated")
        self.trace.append("3 assigned to job while suspended")

        # 5. resume the primary thread (handle came from CreateProcessW)
        prev = int(k32.ResumeThread(pi.hThread))
        err = _err()
        _close(pi.hThread)
        if prev == WAIT_FAILED or prev == 0:
            _close(h_read)
            self.proc = _WinProc(self.pid, self.h_proc, None, self.argv)
            self._cleanup_failed_start(f"ResumeThread ret={prev}")
            self._fail(f"ResumeThread failed (ret={prev}, err={err})")
        self.suspend_used = True
        self.trace.append(f"4 resume -> prev_suspend_count={prev} (>0 means the "
                          "process really was suspended)")

        # 6. wrap the read end as proc.stdout for SinglePipeLog
        fd = msvcrt.open_osfhandle(int(h_read.value), os.O_RDONLY)
        self._stdout_file = os.fdopen(fd, "rb", buffering=0)
        self.proc = _WinProc(self.pid, self.h_proc, self._stdout_file, self.argv)

        # 7. identity
        self.creation_time = creation_time_of_handle(self.h_proc)
        if not self.creation_time:
            self._cleanup_failed_start("GetProcessTimes failed")
            self._fail("GetProcessTimes failed for identity record")
        self.trace.append(f"5 identity recorded {self.creation_time}")

        self.custody_ok = True
        self.trace.append("6 CUSTODY OK (strict): suspended -> job -> resumed")

    def _start_nonstrict(self) -> None:
        """TEST-ONLY racy mode (start first, join later). Never used by the scheduler."""
        self.trace.append("NONSTRICT: race window exists between create and assign")
        self._create_job()
        flags = CREATE_NO_WINDOW
        try:
            self.proc = subprocess.Popen(
                self.argv, cwd=self.cwd or None, env=self.env,
                shell=False, creationflags=flags,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
        except Exception as exc:
            self._fail(f"Popen failed: {exc}")
        self.pid = int(self.proc.pid)
        self.trace.append(f"NONSTRICT spawned pid={self.pid}")

        self.h_proc = k32.OpenProcess(
            PROCESS_SET_QUOTA | PROCESS_TERMINATE
            | PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
            False, self.pid)
        if not self.h_proc or self.h_proc == INVALID_HANDLE_VALUE:
            self._kill_bare("OpenProcess failed")
            self._fail(f"OpenProcess failed (err={_err()})")
        if not k32.AssignProcessToJobObject(self.h_job, self.h_proc):
            err = _err()
            self._kill_bare("AssignProcessToJobObject failed")
            self._cleanup_failed_start(f"assign err={err}")
            self._fail(f"AssignProcessToJobObject failed (err={err})")
        self.trace.append("NONSTRICT assigned to job")
        self.creation_time = creation_time_of_handle(self.h_proc)
        if not self.creation_time:
            self._kill_bare("GetProcessTimes failed")
            self._fail("GetProcessTimes failed for identity record")
        self.custody_ok = True
        self.trace.append("NONSTRICT custody ok (not GPU-safe)")

    def _kill_bare(self, reason: str) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.kill()
                self.proc.wait(timeout=5)
            except Exception:
                pass
        self.trace.append(f"kill_bare/{reason}")

    # -- observation ---------------------------------------------------
    def wait(self, timeout: Optional[float] = None) -> Optional[int]:
        try:
            return self.proc.wait(timeout=timeout) if self.proc else None
        except Exception:
            return None

    def poll(self) -> Optional[int]:
        return self.proc.poll() if self.proc else None

    def exit_code(self) -> Optional[int]:
        """Read the direct child exit code; None if unknown, 259 if still active."""
        if not self.h_proc:
            return None
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(self.h_proc, ctypes.byref(code)):
            return None
        return int(code.value)

    def active_processes(self) -> int:
        """Live process count inside this Job. -1 when it cannot be read."""
        if not self.h_job or self.h_job == INVALID_HANDLE_VALUE:
            return -1
        acc = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
        need = wintypes.DWORD()
        if not k32.QueryInformationJobObject(
                self.h_job, JobObjectBasicAccountingInformation,
                ctypes.byref(acc), ctypes.sizeof(acc), ctypes.byref(need)):
            return -1
        return int(acc.ActiveProcesses)

    def job_signaled(self, timeout_s: float = 0.0) -> int:
        if not self.h_job:
            return WAIT_FAILED
        return int(k32.WaitForSingleObject(self.h_job, _ms(timeout_s)))

    # -- termination ---------------------------------------------------
    def cancel(self, timeout_s: float = 8.0) -> TerminationReport:
        """Terminate the whole Job tree and CONFIRM it. Returns the evidence."""
        t0 = time.monotonic()
        deadline = t0 + max(0.5, float(timeout_s))
        rep = TerminationReport(mode="terminate")

        if not self.h_job or self.h_job == INVALID_HANDLE_VALUE or not self.h_proc:
            # Nothing was created (or handles are gone): only the direct child
            # can be checked, and only if we still hold its handle.
            rep.mode = "startup_failure"
            if self.h_proc:
                k32.TerminateProcess(self.h_proc, 1)
                rep.proc_wait = int(k32.WaitForSingleObject(
                    self.h_proc, _ms(timeout_s)))
                rep.direct_child_exit = self.exit_code()
            rep.active_processes = 0 if rep.direct_child_exit is not None else -1
            rep.confirmed = bool(
                rep.direct_child_exit is not None
                and rep.direct_child_exit != STILL_ACTIVE)
            rep.elapsed_s = time.monotonic() - t0
            if not rep.confirmed and not rep.error:
                rep.error = "no job/process handle; cannot verify the tree"
            self.last_report = rep
            self.trace.append("cancel: " + rep.summary())
            return rep

        # 1. TerminateJobObject - return value is checked, not discarded.
        rep.job_terminate_ok = bool(k32.TerminateJobObject(self.h_job, 1))
        if not rep.job_terminate_ok:
            rep.error = f"TerminateJobObject returned FALSE (err={_err()})"
            # Degrade to TerminateProcess for the direct child, but do NOT
            # pretend the job termination succeeded.
            if not k32.TerminateProcess(self.h_proc, 1):
                rep.error += f"; TerminateProcess also FALSE (err={_err()})"
            self.trace.append("cancel: TerminateJobObject FAILED -> fallback "
                              "TerminateProcess(direct child)")

        # 2. Job handle must become signaled (all processes exited).
        rep.job_wait = int(k32.WaitForSingleObject(
            self.h_job, _ms(deadline - time.monotonic())))

        # 3. Direct child must be really finished.
        rep.proc_wait = int(k32.WaitForSingleObject(
            self.h_proc, _ms(deadline - time.monotonic())))
        rep.direct_child_exit = self.exit_code()

        # 4. ActiveProcesses must reach 0 (state-driven wait, no fixed sleep).
        n = self.active_processes()
        while n != 0 and time.monotonic() < deadline:
            k32.WaitForSingleObject(self.h_job,
                                    _ms(min(0.05, max(0.0, deadline - time.monotonic()))))
            n = self.active_processes()
        rep.active_processes = n

        rep.checks = {
            "job_terminate_ok": rep.job_terminate_ok,
            "job_signaled": rep.job_wait == WAIT_OBJECT_0,
            "child_exited": (rep.direct_child_exit is not None
                             and rep.direct_child_exit != STILL_ACTIVE),
            "no_active_processes": rep.active_processes == 0,
        }
        rep.confirmed = all(rep.checks.values())
        if not rep.confirmed:
            failed = [k for k, v in rep.checks.items() if not v]
            rep.error = (rep.error + "; " if rep.error else "") + \
                "unconfirmed: " + ",".join(failed)
        rep.elapsed_s = time.monotonic() - t0
        rep.detail = rep.summary()
        self.last_report = rep
        self.trace.append("cancel: " + rep.summary())
        return rep

    def normal_exit_report(self) -> TerminationReport:
        """Confirmation for a process that exited on its own.

        The direct child being gone is NOT enough: the Job must also report zero
        active processes, otherwise grandchildren are still running.
        """
        t0 = time.monotonic()
        rc = self.exit_code()
        n = self.active_processes()
        rep = TerminationReport(mode="normal_exit", direct_child_exit=rc,
                               active_processes=n,
                               job_terminate_ok=None)
        rep.checks = {
            "child_exited": rc is not None and rc != STILL_ACTIVE,
            "no_active_processes": n == 0,
        }
        rep.confirmed = all(rep.checks.values())
        if not rep.confirmed:
            rep.error = "unconfirmed: " + ",".join(
                k for k, v in rep.checks.items() if not v)
        rep.elapsed_s = time.monotonic() - t0
        rep.detail = rep.summary()
        self.last_report = rep
        return rep

    def close(self) -> None:
        """Close handles. If the tree is still alive, KILL_ON_JOB_CLOSE fires."""
        if self._closed:
            return
        self._closed = True
        if (self.h_job and self.h_job != INVALID_HANDLE_VALUE
                and not self.custody_ok):
            k32.TerminateJobObject(self.h_job, 1)
        self._close_handles()

    def identity(self) -> Dict[str, Any]:
        return {"pid": self.pid, "creation_time": self.creation_time}
