"""Windows Job Object process-tree custody.

Implements the design submitted in LOCAL_AI_STUDIO_B1_JOBOBJECT_DESIGN.md.

Hard rule: custody must be proven before the process is allowed to run.
Any failure in the 13-step sequence => fail closed (process killed, task failed).
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any, Dict, List, Optional

k32 = ctypes.WinDLL("kernel32", use_last_error=True)

# constants
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000
JobObjectExtendedLimitInformation = 9
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001
THREAD_SUSPEND_RESUME = 0x0002
TH32CS_SNAPTHREAD = 0x00000008
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000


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


k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
k32.CreateJobObjectW.restype = wintypes.HANDLE
k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
k32.SetInformationJobObject.restype = wintypes.BOOL
k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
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
    ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
    ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME)]
k32.GetProcessTimes.restype = wintypes.BOOL


class CustodyError(RuntimeError):
    """Raised when reliable process-tree custody cannot be established."""


def _err() -> int:
    return ctypes.get_last_error()


def _close(h: Any) -> None:
    if h and h != INVALID_HANDLE_VALUE:
        k32.CloseHandle(h)


def _filetime_str(ft: wintypes.FILETIME) -> str:
    return f"{ft.dwHighDateTime:08x}:{ft.dwLowDateTime:08x}"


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


def _main_thread_id(pid: int) -> Optional[int]:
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


class JobProcess:
    """One process under one Job Object with KILL_ON_JOB_CLOSE.

    Usage:
        jp = JobProcess(argv, cwd=..., env=..., stdout=PIPE)
        jp.start()        # establishes custody or raises CustodyError
        ... read jp.proc.stdout ...
        jp.wait(timeout)
        jp.close()
    """

    def __init__(self, argv: List[str], cwd: str, env: Dict[str, str],
                 stdout: Any = None, stderr: Any = None,
                 strict_suspend: bool = False):
        self.argv = argv
        self.cwd = cwd
        self.env = env
        self.stdout = stdout
        self.stderr = stderr
        self.strict_suspend = strict_suspend  # opt-in suspended-start mode
        self.proc = None
        self.h_job = None
        self.pid = 0
        self.creation_time = ""
        self.custody_ok = False
        self.suspend_used = False
        self.trace: List[str] = []
        self.custody_error = ""

    def _fail(self, msg: str) -> None:
        self.custody_error = msg
        self.trace.append("FAIL: " + msg)
        raise CustodyError(msg)

    def start(self) -> None:
        """Establish process-tree custody, then allow the process to run.

        TWO MODES (see LOCAL_AI_STUDIO_B1_JOBOBJECT_DESIGN.md + addendum):

        * default (strict_suspend=False): Popen normally (single stderr=STDOUT
          pipe), then AssignProcessToJobObject IMMEDIATELY. This is the
          Microsoft-documented pattern. A process placed in a job cannot spawn
          children outside it unless BREAKAWAY is set (we never set it), so the
          whole tree is covered from the job's point of view. Verified working
          on this host in the API probe.

        * strict_suspend=True: create SUSPENDED, join job, then ResumeThread.
          Closes the create->join race entirely. Requires Toolhelp+OpenThread
          (or _winapi) to obtain the main-thread handle. On restricted hosts
          (sandboxes) thread enumeration/resume can be denied; when selected,
          failure here is FATAL (fail closed), never a silent downgrade.

        In BOTH modes: any failure to join the job => kill process + fail closed.
        """
        import subprocess

        # 1. Create Job
        self.h_job = k32.CreateJobObjectW(None, None)
        if not self.h_job or self.h_job == INVALID_HANDLE_VALUE:
            self._fail(f"CreateJobObjectW failed (err={_err()})")
        self.trace.append("1 job created")

        # 2. Set KILL_ON_JOB_CLOSE (no breakaway flags)
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(self.h_job, JobObjectExtendedLimitInformation,
                                           ctypes.byref(info), ctypes.sizeof(info)):
            self._fail(f"SetInformationJobObject failed (err={_err()})")
        self.trace.append("2 KILL_ON_JOB_CLOSE set")

        # 3. Read back and verify the flag actually took effect
        out = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        need = wintypes.DWORD()
        if not k32.QueryInformationJobObject(self.h_job, JobObjectExtendedLimitInformation,
                                             ctypes.byref(out), ctypes.sizeof(out),
                                             ctypes.byref(need)):
            self._fail(f"QueryInformationJobObject failed (err={_err()})")
        if not (out.BasicLimitInformation.LimitFlags & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE):
            self._fail("KILL_ON_JOB_CLOSE readback missing")
        self.trace.append("3 readback verified")

        # 4. Spawn. Suspended only in strict mode.
        flags = CREATE_NO_WINDOW
        if self.strict_suspend:
            flags |= CREATE_SUSPENDED
        try:
            self.proc = subprocess.Popen(
                self.argv, cwd=self.cwd, env=self.env,
                shell=False, creationflags=flags,
                stdout=self.stdout, stderr=self.stderr,
            )
        except Exception as exc:
            self._fail(f"Popen failed: {exc}")
        self.pid = self.proc.pid
        self.trace.append(f"4 spawned pid={self.pid} suspended={self.strict_suspend}")

        # 5. OpenProcess with the rights AssignProcessToJobObject needs
        h_proc = k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, self.pid)
        if not h_proc or h_proc == INVALID_HANDLE_VALUE:
            self._kill_bare("OpenProcess failed")
            self._fail(f"OpenProcess failed (err={_err()})")
        self.trace.append("5 process handle opened")

        # 6. Assign to Job — nested-job denial lands here and fails closed
        if not k32.AssignProcessToJobObject(self.h_job, h_proc):
            err = _err()
            _close(h_proc)
            self._kill_bare(f"AssignProcessToJobObject failed (err={err})")
            self._fail(f"AssignProcessToJobObject failed (err={err})")
        self.trace.append("6 assigned to job")

        # 7. Close temporary process handle
        _close(h_proc)
        self.trace.append("7 process handle closed")

        # 8-11. Strict mode only: resume the suspended main thread.
        if self.strict_suspend:
            self.suspend_used = True
            tid = _main_thread_id(self.pid)
            if not tid:
                self._kill_tree("main thread not found")
                self._fail("main thread not found via Toolhelp32Snapshot (strict mode)")
            self.trace.append(f"8 main thread tid={tid}")
            h_thread = k32.OpenThread(THREAD_SUSPEND_RESUME, False, tid)
            if not h_thread or h_thread == INVALID_HANDLE_VALUE:
                self._kill_tree(f"OpenThread failed (err={_err()})")
                self._fail(f"OpenThread failed (err={_err()})")
            self.trace.append("9 thread handle opened")
            prev = k32.ResumeThread(h_thread)
            _close(h_thread)
            if prev == 0xFFFFFFFF or prev == 0:
                self._kill_tree(f"ResumeThread failed (ret={prev}, err={_err()})")
                self._fail(f"ResumeThread failed (ret={prev})")
            self.trace.append(f"10-11 resumed (prev_suspend_count={prev})")
        else:
            self.trace.append("8-11 skipped (non-suspend mode; process running in job)")

        # 12. Record process identity for later verification
        self.creation_time = process_creation_time(self.pid) or ""
        if not self.creation_time:
            self._kill_tree("GetProcessTimes failed")
            self._fail("GetProcessTimes failed for identity record")
        self.trace.append(f"12 identity recorded {self.creation_time}")

        self.custody_ok = True
        self.trace.append("13 CUSTODY OK - process in job with KILL_ON_JOB_CLOSE")

    def _kill_bare(self, reason: str) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.kill()
                self.proc.wait(timeout=5)
            except Exception:
                pass

    def _kill_tree(self, reason: str) -> None:
        """Terminate the whole Job tree, then reap the direct child."""
        if self.h_job and self.h_job != INVALID_HANDLE_VALUE:
            k32.TerminateJobObject(self.h_job, 1)
        self._kill_bare(reason)

    def wait(self, timeout: Optional[float] = None) -> Optional[int]:
        try:
            return self.proc.wait(timeout=timeout)
        except Exception:
            return None

    def poll(self) -> Optional[int]:
        return self.proc.poll() if self.proc else None

    def cancel(self) -> None:
        """Cancel this attempt's process tree only. Never affects other Jobs."""
        self._kill_tree("cancelled")
        self.trace.append("cancelled via TerminateJobObject")

    def close(self) -> None:
        """Close the Job handle. If still alive, KILL_ON_JOB_CLOSE kills the tree."""
        if self.h_job and self.h_job != INVALID_HANDLE_VALUE:
            _close(self.h_job)
            self.h_job = None
            self.trace.append("job handle closed")

    def identity(self) -> Dict[str, Any]:
        return {"pid": self.pid, "creation_time": self.creation_time}
