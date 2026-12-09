# B1 — Windows Job Object 进程树托管：具体实现设计与测试边界

> 提交顺序声明：本文档**先于**任何进程托管代码编写。C师 特别要求「先说明 ctypes/API 实现及 HANDLE 生命周期，不得机械给 Popen 加 CREATE_SUSPENDED 就宣称完成」。  
> 日期：2026-12-09　环境：Windows 11 (10.0.22631) x64，Python 3.11.13（项目 venv）。  
> 本轮性质：B1 实施中。本文只做设计说明 + 只读 API 探测，**未启动任何进程、未运行真实 Tela 生成**。

---

## 0. 结论先行

1. 采用 **每任务一个 Job Object + `KILL_ON_JOB_CLOSE`** 托管整个进程树；不是全局一个 Job，避免取消 A 任务误杀 B 任务。
2. 用 `CREATE_SUSPENDED` 创建进程 → 加入 Job → **显式恢复主线程**，三步缺一不可；只加 `CREATE_SUSPENDED` 不恢复 = 进程永久挂起，等于没启动。
3. `subprocess.Popen` 在 Windows 上**不暴露主线程句柄**，必须额外用 `Toolhelp32Snapshot` 找主线程 ID + `OpenThread + ResumeThread` 才能恢复。这是「机械加 flag」和「真正托管」的分界线。
4. **任何一步失败 → fail closed**：进程绝不进入 RUNNING，绝不启动 GPU 推理；挂起的遗留进程必须被 `TerminateProcess` 清掉。
5. 本机只读 API 探测已通过（见 §2），但这只证明 API 可用，**不等于**进程树托管的实机验证；实机验证边界见 §9。

---

## 1. 设计目标与不变量

| 编号 | 不变量 |
| --- | --- |
| J1 | 每个 GPU 推理 attempt 绑定**唯一一个** Job Object；不同 attempt 的 Job 互不嵌套。 |
| J2 | 进程及其所有后代进程（tela.exe 派生的任何子进程）都在同一个 Job 内。 |
| J3 | Scheduler 崩溃 / 被杀 → OS 关闭 Job 最后一个句柄 → `KILL_ON_JOB_CLOSE` 自动杀死整棵树（内核保证，不依赖 Python 的 finally）。 |
| J4 | 取消单个 attempt → `TerminateJobObject` 只杀该 attempt 的树，不影响其他 attempt（并发=1 时通常无其他，但语义必须正确）。 |
| J5 | 挂起窗口内任何一步失败 → 清理挂起进程 + 任务标记失败；**绝不**把未托管的进程当成可运行任务。 |
| J6 | HANDLE 不泄漏、不继承给子进程（否则子进程持有 Job 句柄会让 J3 失效）。 |

---

## 2. 本机只读取证（API 探测，未启动进程）

脚本：`C:\Users\HP\AppData\Local\Temp\jobobj_api_probe.py`（仅加载 DLL、创建/查询/关闭一个空 Job，无 Popen）。

```
=== API symbols ===
  OK CreateJobObjectW / SetInformationJobObject / QueryInformationJobObject
  OK AssignProcessToJobObject / OpenProcess / OpenThread / ResumeThread
  OK TerminateJobObject / CloseHandle / CreateToolhelp32Snapshot / GetProcessTimes
=== struct sizes ===
  JOBOBJECT_EXTENDED_LIMIT_INFORMATION = 144 bytes
=== create job + set KILL_ON_JOB_CLOSE + query back ===
  hJob = 756  last_error = 0
  SetInformationJobObject = True
  QueryInformationJobObject = True  LimitFlags = 0x2000
  expected KILL_ON_JOB_CLOSE bit = True  bytes_needed = 144
  CloseHandle(hJob) done
=== PROBE OK ===
```

**证明范围**：函数符号存在、结构体布局正确、`KILL_ON_JOB_CLOSE` 位能设置并读回。  
**不证明范围**：进程实际加入 Job、子进程是否继承、终止是否生效——这些必须靠 §9 的实机测试。

---

## 3. 具体 ctypes 实现

### 3.1 常量（WDK 定义，非猜测）

```python
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE   = 0x00002000   # Job 最后一个句柄关闭时杀掉所有进程
JOB_OBJECT_LIMIT_BREAKAWAY_OK        = 0x00000800   # 本设计不设置：禁止子进程脱离 Job
JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000   # 本设计不设置
JobObjectExtendedLimitInformation    = 9            # Set/Query 的 information class

PROCESS_SET_QUOTA   = 0x0100   # AssignProcessToJobObject 必需
PROCESS_TERMINATE   = 0x0001   # 失败清理必需
THREAD_SUSPEND_RESUME = 0x0002 # ResumeThread 必需的线程权限
TH32CS_SNAPTHREAD   = 0x00000008
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
```

### 3.2 结构体（字段顺序与 Windows SDK 一致，本机探测 144 字节）

```python
class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount",  ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount",   ctypes.c_ulonglong),
        ("WriteTransferCount",  ctypes.c_ulonglong),
        ("OtherTransferCount",  ctypes.c_ulonglong),
    ]

class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
        ("PerJobUserTimeLimit",     wintypes.LARGE_INTEGER),
        ("LimitFlags",              wintypes.DWORD),
        ("MinimumWorkingSetSize",   ctypes.c_size_t),
        ("MaximumWorkingSetSize",   ctypes.c_size_t),
        ("ActiveProcessLimit",      wintypes.DWORD),
        ("Affinity",                ctypes.POINTER(ctypes.c_ulong)),
        ("PriorityClass",           wintypes.DWORD),
        ("SchedulingClass",         wintypes.DWORD),
    ]

class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo",                IO_COUNTERS),
        ("ProcessMemoryLimit",    ctypes.c_size_t),
        ("JobMemoryLimit",        ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed",     ctypes.c_size_t),
    ]

class THREADENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize",            wintypes.DWORD),
        ("cntUsage",          wintypes.DWORD),
        ("th32ThreadID",      wintypes.DWORD),
        ("th32OwnerProcessID",wintypes.DWORD),
        ("tpBasePri",         wintypes.LONG),
        ("tpDeltaPri",        wintypes.LONG),
        ("dwFlags",           wintypes.DWORD),
    ]
```

### 3.3 函数签名（必须显式声明 argtypes/restype，否则 64 位句柄会被截断）

```python
k32 = ctypes.WinDLL("kernel32", use_last_error=True)

k32.CreateJobObjectW.argtypes  = [wintypes.LPVOID, wintypes.LPCWSTR]
k32.CreateJobObjectW.restype   = wintypes.HANDLE
k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                        wintypes.LPVOID, wintypes.DWORD]
k32.SetInformationJobObject.restype  = wintypes.BOOL
k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
        wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
k32.QueryInformationJobObject.restype = wintypes.BOOL
k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
k32.AssignProcessToJobObject.restype  = wintypes.BOOL
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.OpenProcess.restype  = wintypes.HANDLE
k32.OpenThread.argtypes  = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.OpenThread.restype   = wintypes.HANDLE
k32.ResumeThread.argtypes = [wintypes.HANDLE]
k32.ResumeThread.restype  = wintypes.DWORD
k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.TerminateProcess.restype  = wintypes.BOOL
k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.TerminateJobObject.restype  = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CloseHandle.restype  = wintypes.BOOL
k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
k32.CreateToolhelp32Snapshot.restype  = wintypes.HANDLE
k32.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)]
k32.Thread32Next.argtypes  = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)]
k32.GetProcessTimes.argtypes = [wintypes.HANDLE,
    ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
    ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME)]
```

> 64 位坑：若 `restype` 不声明为 `HANDLE`（指针宽），ctypes 默认按 `c_int` 截断句柄 → `AssignProcessToJobObject` 拿到错误句柄静默失败。探测脚本已声明并验证。

---

## 4. 为什么「只给 Popen 加 CREATE_SUSPENDED」不算完成

| 问题 | 说明 |
| --- | --- |
| 进程永久挂起 | `CREATE_SUSPENDED` 启动的主线程处于挂起态，不 `ResumeThread` 就永远不会执行 main，GPU 任务不会跑。 |
| 拿不到线程句柄 | Windows 版 `subprocess.Popen` 只暴露 `proc._handle`（进程句柄），**不保存主线程句柄**；`ResumeThread` 需要线程句柄。 |
| 线程 ID 从哪来 | 必须用 `CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)` 遍历 `THREADENTRY32`，按 `th32OwnerProcessID == pid` 找到主线程，再 `OpenThread(THREAD_SUSPEND_RESUME, False, tid)`。 |
| 逃逸窗口 | 不加挂起就 `AssignProcessToJobObject`，进程可能已在窗口期内 spawn 子进程，该子进程不在 Job 里 → 取消时杀不干净。挂起消除这个窗口。 |
| 句柄生命周期 | 漏关 `hSnapshot`/`hThread`/`hProcess` 会泄漏；若把 Job 句柄设为可继承并被子进程持有，Scheduler 崩溃后 Job 不销毁，`KILL_ON_JOB_CLOSE` 永不触发。 |

---

## 5. HANDLE 生命周期（谁创建、谁持有、何时关闭）

| HANDLE | 创建方式 | 持有者 | 关闭时机 | 不变量 |
| --- | --- | --- | --- | --- |
| `hJob` | `CreateJobObjectW(None, None)` | Scheduler 的 attempt 对象（全局字典按 attempt_id 存） | attempt 终结（success/failed/cancelled）后 `CloseHandle`；Scheduler 退出时兜底全关 | **不可继承**（默认）；只 Scheduler 持有 → 崩溃时引用计数归零 |
| `hProcess` | `OpenProcess(PROCESS_SET_QUOTA\|PROCESS_TERMINATE, False, pid)` | 临时的启动函数栈 | `AssignProcessToJobObject` 成功后立即 `CloseHandle`；失败时先 `TerminateProcess` 再关 | `bInheritHandle=False` |
| `hThread` | `OpenThread(THREAD_SUSPEND_RESUME, False, tid)` | 临时的启动函数栈 | `ResumeThread` 成功后立即 `CloseHandle` | 失败时进程仍在挂起，必须走失败清理 |
| `hSnapshot` | `CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)` | 临时的启动函数栈 | 找到 tid 后立即 `CloseHandle`（无论成败） | 用 `try/finally` 保证关闭 |
| `Popen._handle` | `subprocess.Popen` 内部创建 | Popen 对象 | 由 `proc.wait()/kill()` 管理 | 不重复 CloseHandle，避免 double-free |

**关键**：`hJob` 是唯一长期句柄；其余三个都是启动阶段的临时句柄，生命周期不超过一次 `start()` 调用。

### 5.1 进程创建时间（身份核查用）

`OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)` → `GetProcessTimes` 取 `CreationTime`（FILETIME）。与 PID 一起存 SQLite；恢复时 PID 可能复用，必须比对创建时间才能认定「还是那个进程」。句柄用完即关。

---

## 6. 完整启动序列（每步失败即 fail closed）

```
1.  CreateJobObjectW(None, None)                    → hJob
     失败：任务 failed，不启动
2.  SetInformationJobObject(hJob, class=9, LimitFlags=KILL_ON_JOB_CLOSE)
     失败：CloseHandle(hJob)，任务 failed，不启动
3.  QueryInformationJobObject 读回校验 KILL_ON_JOB_CLOSE 位
     读回不含该位：CloseHandle(hJob)，任务 failed，不启动（防止设置静默失效）
4.  Popen(cmd, shell=False, creationflags=CREATE_SUSPENDED | CREATE_NO_WINDOW,
          stdout=PIPE, stderr=STDOUT, ...)          → proc（主线程挂起）
     失败：CloseHandle(hJob)，任务 failed
5.  OpenProcess(PROCESS_SET_QUOTA|PROCESS_TERMINATE, False, proc.pid) → hProcess
     失败：proc.kill() + wait，CloseHandle(hJob)，任务 failed
6.  AssignProcessToJobObject(hJob, hProcess)        必须成功
     失败：proc.kill() + wait（清掉挂起进程），CloseHandle(hProcess/hJob)，任务 failed
7.  CloseHandle(hProcess)                           临时句柄关闭
8.  CreateToolhelp32Snapshot → 遍历 THREADENTRY32 找 th32OwnerProcessID == proc.pid 的主线程 tid
     CloseHandle(hSnapshot)
     找不到 tid：TerminateJobObject(hJob, 1) + proc.wait，CloseHandle(hJob)，任务 failed
9.  OpenThread(THREAD_SUSPEND_RESUME, False, tid) → hThread
     失败：TerminateJobObject(hJob, 1) + proc.wait，CloseHandle(hJob)，任务 failed
10. ResumeThread(hThread)   返回值必须 != 0xFFFFFFFF 且 > 0
     失败：TerminateJobObject(hJob, 1) + proc.wait，CloseHandle(hThread/hJob)，任务 failed
11. CloseHandle(hThread)
12. GetProcessTimes 记录 pid + creation_time → 写入 SQLite（状态 STARTING→RUNNING）
13. 单管道逐行读 stdout（stderr=STDOUT），daemon 读日志线程；主循环监控 returncode + 超时
14. 终结：success/failed/cancelled → TerminateJobObject（仅强制时）/ CloseHandle(hJob) / 写 SQLite / 释放 GPU 槽位 / 唤醒队首
```

**注意第 3 步**：设置后立即读回校验，避免「API 返回 True 但标志没生效」的静默失败。  
**注意第 6 步的嵌套 Job 场景**：若 Scheduler 自身运行在一个未开启 `JOB_OBJECT_LIMIT_ALLOW_NESTED_JOBS` 的父 Job 里，`AssignProcessToJobObject` 会返回 `ERROR_ACCESS_DENIED`（5）。此时按 fail closed 处理——**不启动 GPU 任务**，并在日志里明确指出需要调整 Scheduler 的启动环境。这条也解释了为何不能把「能起进程」当成「已托管」。

---

## 7. 进程树托管与子进程逃逸

- `KILL_ON_JOB_CLOSE`：Job 最后一个句柄关闭时，系统向 Job 中所有进程发 `TerminateProcess`。
- 子进程继承：Windows 上进程创建时，若父在 Job 中且 Job/父未声明 breakaway，子进程自动加入同一个 Job。本设计**不设置** `BREAKAWAY_OK` / `SILENT_BREAKAWAY_OK`，也不给子进程 `CREATE_BREAKAWAY_FROM_JOB` → tela 派生的子进程留在 Job 内。
- `CREATE_SUSPENDED` 保证「先入 Job 再执行」，消除子进程在入 Job 前生成导致的逃逸窗口。
- 取消：调 `TerminateJobObject(hJob, 1)` 一次杀整树；**不**逐个 `proc.kill()`（那样杀不到孙进程）。
- 崩溃：Scheduler 进程被杀 → OS 内核关闭其所有句柄 → `hJob` 引用计数归零 → `KILL_ON_JOB_CLOSE` 触发（内核行为，无需 Python finally 执行）。

---

## 8. 与 serve 模式的关系（C师 要求 2）

设计层面记录（实现细节在 B1 代码中）：

1. **serve 进程本身**由 Scheduler 在 `:8790` 侧唯一持有 Job 与生命周期；旧的 `ensure_server/stop_server` 归 Scheduler 管。
2. serve 进程**启动成功不等于获得 GPU 槽位**；每个实际推理请求（HTTP 提交到 serve 的 `/v1/...`）都要单独向 Scheduler 申请一个 GPU 槽位（attempt），在该请求持有槽位期间计入全局并发=1。
3. **serve 存活时禁止启动 CLI fallback**（Scheduler 维护 `serve_owner` 状态；有活跃 serve 时 CLI 请求直接拒绝或排队等待 serve 释放）。
4. 取消单个 serve 推理请求：只终止该请求对应的 attempt Job，**不终止共享 serve 进程本身**；只有取消整个 serve 会话时才 `TerminateJobObject(serve_job)`。

> 边界声明：B1 不接入旧服务，不启动真实 serve。以上为设计与代码内的实现契约，真实 serve 行为验证属于 B2 / 实机验证范畴。

---

## 9. 测试边界：模拟通过 ≠ 实机通过（C师 特别要求如实区分）

### 9.1 B1 会做的**模拟进程测试**（假进程，绝不调用 tela.exe）

| 测试 | 方法 | 能证明 |
| --- | --- | --- |
| T-A 挂起/恢复 | `python -c` 假进程 + 完整 13 步序列 | 主线程能被恢复、命令确实执行 |
| T-B 进程树托管 | 假父进程 spawn 假子进程，`TerminateJobObject` | 父子都被杀死（无残留） |
| T-C 崩溃自动清理 | 杀掉「Scheduler 测试进程」，检查假子进程是否随之死亡 | `KILL_ON_JOB_CLOSE` 内核机制生效 |
| T-D fail closed | 故意让 `AssignProcessToJobObject` 失败（嵌套 Job 场景模拟） | 不进入 RUNNING、挂起进程被清理 |
| T-E 取消不误杀 | 两个独立 Job，取消其一 | 另一不受影响 |
| T-F FIFO/并发=1 | 提交 3 个假任务，观察启动顺序与重叠 | 严格 FIFO、任意时刻 ≤1 |
| T-G 持久化与恢复 | 写 SQLite → 杀 Scheduler → 重启 | 状态恢复、STARTING/RUNNING 不盲目重跑 |
| T-H serve/CLI 互斥 | 模拟 serve_owner 状态 | serve 存活时 CLI 被拒 |

### 9.2 B1 **不做**的实机验证（明确列为未完成）

| 项目 | 原因 |
| --- | --- |
| 真实 `tela.exe` 在 Job 内是否正常出片 | C师 禁止运行真实 Tela 生成 |
| `tela.exe` 是否声明 breakaway / 是否派生 GPU 子进程 | 同上，且需二进制/运行时取证 |
| CUDA 上下文在 Job 强制终止后是否干净释放 | 需真实推理 + 显存观测 |
| 长时间运行的句柄/内存泄漏 | 需长时间真实任务 |
| 8770 常驻 serve 的真实归属与互斥 | B2 接入后才可验证 |

**结论口径**：B1 报告只会声称「模拟进程测试通过 + Windows 实机 Job Object 机制验证通过（用假进程）」，绝不声称「真实 Tela 生成在调度下通过」。

---

## 10. fail closed 总清单（任何一条不满足即禁止启动 GPU 任务）

- Job 创建 / 设置 / 读回校验失败 → 禁启。
- Popen / OpenProcess / AssignProcessToJobObject / OpenThread / ResumeThread 任一失败 → 禁启 + 清理。
- 找不到主线程 tid → 禁启 + 清理。
- SQLite 无法打开 / 无法写入任务记录 → 禁启（无持久化不运行）。
- Scheduler 自身被 Job 嵌套限制导致 assign 失败 → 禁启 + 明确日志。
- 客户端探测 `:8790` 不可用 → 客户端 fail closed，五个服务**不得**回退直连 Tela。

---

## 11. 设计审阅要点（请 C师 确认后再进行进程托管代码）

1. 「每任务一个 Job」而非「全局一个 Job」是否符合取消粒度要求？
2. `CREATE_SUSPENDED + Toolhelp 找主线程 + ResumeThread` 是否为可接受的托管实现路径？
3. 第 3 步读回校验、第 6 步嵌套 Job fail closed 是否足够？
4. §9.2 的实机验证缺口是否可以接受为 B1 的「未完成事项」？

> 本文档提交后即开始 B1 代码编写；若 C师 对上述任意点有异议，代码可回滚重做（新增文件，不影响旧服务）。

---

## 12. 实施期修正记录（B1 修订后重写）

> 本节在 B1 三阻断问题修订（R1/R2/R3）之后重写。
> **作废声明**：修订前的 §12.2 曾把「`Popen` 先运行、随后 `AssignProcessToJobObject`」描述为「微软官方模式 / 风险可接受」。该表述**不再成立**——创建到入 Job 之间存在真实竞态窗口（进程可在此窗口内派生子进程、打开 GPU），不能称为完全可靠托管。现行实现见 §12.2。

### 12.1 环境事实（本机实测，Windows 11 22631，非管理员会话）

| API | 结果 | 证据 |
| --- | --- | --- |
| `CreateProcessW(CREATE_SUSPENDED)` | ✅ 成功，进程挂起后不执行用户代码 | W5 / T-R3-1：入 Job 时 marker 不存在 |
| `AssignProcessToJobObject`（挂起态） | ✅ 返回 TRUE | W5：`marker@assign=False` |
| `ResumeThread`（线程句柄来自 `CreateProcessW`） | ✅ 返回前挂起计数 1，进程随后运行 | W5：`prev=1`，之后才写出 marker |
| `TerminateJobObject` + 四重确认 | ✅ 全部可观测 | W5：job_terminate_ok=True、job_wait=0、active=0、exit≠259 |
| `CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD)` + `Thread32First` | ❌ 返回 err 18，枚举 0 个线程 | W4（该辅助函数已不再被 `start()` 使用） |
| `NtResumeProcess` | ❌ 返回 `0xC0000022` (STATUS_ACCESS_DENIED) | B1 期探测 |

**结论**：原设计依赖的 Toolhelp 取线程句柄这条路在本机不可用，但 `CreateProcessW` 直接返回主线程句柄，因此**严格挂起模式本身可以在本机真正实现**——不需要放弃严格模式，只需要换实现路径（由 `_winapi` 探测得到验证）。

### 12.2 决策：严格模式是唯一 GPU 托管模式（fail closed，不降级）

`jobobject.py::JobProcess.start()` 只有一个生产路径，顺序固定：

```
CreateProcessW(CREATE_SUSPENDED | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT)
  → CreateJobObjectW
  → SetInformationJobObject(KILL_ON_JOB_CLOSE)
  → QueryInformationJobObject 读回校验
  → AssignProcessToJobObject(hJob, hProcess)      # 此时进程仍挂起
  → ResumeThread(hThread)                         # 必须是来自 CreateProcessW 的句柄
  → GetProcessTimes 记录身份 → custody_ok = True
```

- 任一步失败：`TerminateJobObject` + `TerminateProcess` + `WaitForSingleObject` + 关闭全部句柄 → 抛 `CustodyError`，任务 `FAILED`。**绝不 resume、绝不降级为非挂起模式、绝不继续调度下一任务。**
- 原 `Toolhelp32Snapshot → OpenThread → ResumeThread` 路径已删除；`_main_thread_id()` 仅作为诊断辅助保留，不被 `start()` 调用。
- `strict_suspend` 默认 `True`；`gpuscheduler.py` 的 `RunningAttempt.launch()` 显式传 `strict_suspend=True` 并断言。非严格模式只允许测试辅助代码显式开启（trace 打 `NONSTRICT`），生产路径禁用。

### 12.3 诚实声明

- 严格模式在本机**已端到端实测通过**（W5 / T-R3-1 / T-R3-2）：挂起期间无用户代码输出、入 Job 后才恢复、入 Job 失败则永不恢复且无残留进程。
- **未验证**：真实 `tela.exe` 在 Job 托管下的 CUDA 上下文释放、长时间运行的内存/句柄表现。这些属于 B2 / 实机生成阶段，本轮不做、不声称。
- 「桌面双击 bat」的具体会话未专门复测；但本轮全部验证都是**真实 Windows 内核 + 真实进程**（只有被托管的子进程是假进程），不是模拟。

### 12.4 实机验证补强（见 `tests/windows_realtime_validation.py`）

- **W1**：真实父+子进程在 Job 中，`TerminateJobObject` → 子进程死亡（`child_alive=False`），心跳停止。
- **W2**：用 `taskkill /F` 强杀托管者模拟崩溃 → 子进程被内核自动清理（`alive=False`），心跳冻结。**内核级证据**，不依赖 Python finally。
  - 计时说明：子进程每 0.2s 写一次心跳，`taskkill` 启动期间可能恰好写入一次；因此判定标准是「kill 之后心跳冻结（mid==after）+ 子进程已死」，而不是「字节数完全不变」。
- **W3**：进程创建时间身份稳定，伪造的 creation time 被拒绝。
- **W4**：如实记录 Toolhelp 线程枚举在本机受限；并说明严格路径已改用 `CreateProcessW` 的线程句柄，不再依赖它。
- **W5**：严格托管端到端——`marker@assign=False`、`marker@resume=False`、resume 后才出现输出、`cancel()` 返回四重确认报告。

结论：进程树托管、崩溃清理、严格挂起托管三项，均在**真实 Windows 内核 + 真实进程**上验证；**真实 Tela 生成在托管下的行为仍属 B2**，本轮未测、不声称。
