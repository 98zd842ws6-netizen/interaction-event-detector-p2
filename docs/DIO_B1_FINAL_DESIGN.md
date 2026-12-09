# DIO_B1_FINAL_DESIGN — Local AI Studio GPU 调度器 B1 第二轮最终实施设计

> 文档性质：**最终实施设计（只读产出）**。本文件替代并废止 `LOCAL_AI_STUDIO_B1_REV2_DESIGN.md` 中与本文冲突的部分。
> 本阶段未修改任何项目源码、未修改旧五服务、未运行真实 Tela、未做 GPU 生成、未提交 commit。
> 代码基线：`98zd842ws6-netizen/interaction-event-detector-p2` · 分支 `b1-scheduler-review` · commit `bb2635bf371a7c54f9e2dbae2bcc085eadb2bc21`。
> 当前状态：R1 已修、R2 主体已建立、**R3 尚未封闭**（仓库里仍是「挂起→入 Job→恢复」）。
> 证据分级：**【文档】**微软文档明确保证 · **【实测】**本机（Windows 11 22631，非管理员）探查结果 · **【推断】**基于机制的设计推断 · **【未验证】**尚未有任何证据。

---

## 0. 本次修订（D1–D6 + 第二轮审后 D2/D4-A..D）与结论

### 0.1 第二轮审查（C师 2026-12-09）后的追加修订

C师 要求优先修订 5 项；本版逐条落实（细节见括号章节）：

| 编号 | 要求 | 本版做法 |
| --- | --- | --- |
| **D2** | 真实可继承句柄能力探测 | 探测改为：建临时 Job → `CreatePipe` 得到**真实可继承写端** → 属性列表 → **真调** `JOB_LIST`（真实 Job 句柄）→ **真调** `HANDLE_LIST`（真实管道句柄）→ 逐调用记录 ret/`GetLastError` → `finally` 删除属性列表并关闭全部句柄；假句柄数组不再被接受为证据。负向对照（不可继承句柄）只作诊断、不作门禁。（§5.3、§5.4） |
| **D4-A** | Guardian 单独崩溃的处理 | 新增「守护者丢失」全流程：检测（只认进程句柄 signaled）→ 空闲/运行中两类处置 → 10s 内重启并 `readopt_job`（重新 `DuplicateHandle` + 重新 `attach_child` + 立即快照）→ 失败则调度器就地确认式终止并写 `scheduler_observed` 证据，在守护者恢复前不接新任务；调度器在同一窗口再崩 ⇒ BLOCKED。（§8.5） |
| **D4-B** | 取消无证据的人工强制恢复 | **删除 `--recovery-ack`**；`BLOCKED` 只有两个机械出口：`E1` 守护者观测到的 `cleanup_complete`、`E2` 可证明的启动纪元变化（重启）。禁止用删账本/改 DB/`taskkill`/时间流逝/命令行声明来解锁。（§8.4、§8.6） |
| **D4-C** | 完整孙进程身份与退出确认 | `known_set`：创建时 `attach_child` + 运行期每 1s `snapshot_processes` + 终止前一次快照；清理时对 `known_set ∪ 当前 PID 列表` 逐项用 `(pid, creation_time)` 校验，区分 `gone` / `live` / `pid_reused`，并如实记录 `exit:"gone|unknown"`（不伪造退出码）。（§8.3） |
| **D4-D** | Guardian 命名管道等待机制 | 明确线程模型（读线程 + 主线程 `WaitForMultipleObjects([hScheduler, hStopEvent], 250ms)` + 命令队列）、overlapped I/O 与 `CancelIoEx` 取消、断连≠死亡、半帧累积、重连与关闭顺序、读线程卡死时 fail closed；选择同步 I/O 的旧方案已被 R6 推翻。（§8.2） |

### 0.1b 第三轮审查（R4–R8）后的修订

C师 第三轮指出 5 处不一致/缺陷，本版逐条落实：

| 编号 | 问题 | 本版做法 | 章节 |
| --- | --- | --- | --- |
| **R4** | D2 探测的 `HANDLE_LIST` 只有 `[pw]`，生产是 `[w, nul]`，两者不一致 | 探测同时创建真实可继承管道写端**和真实可继承 NUL 句柄**，用 2 元素数组调 `HANDLE_LIST`（`JOB_LIST` 用真实 Job 句柄），组合与生产逐位一致；`finally` 关闭两个句柄 + 管道读端 + 属性列表 + 临时 Job；负向对照保留但只作诊断 | §5.3 |
| **R5** | `OpenProcess` 失败一律记 `gone` | 改为四分类：`gone`（仅 `ERROR_INVALID_PARAMETER(87)` 或已确认退出）/ `pid_reused`（creation_time 不同）/ `live` / `unknown`（`ERROR_ACCESS_DENIED`、其他错误、`GetProcessTimes` 失败）；**任一项 unknown ⇒ 不得产出 `E1`**，fail closed；证据结构逐项记录 `result/exit/error` | §8.3 |
| **R6** | 同步 `ReadFile` 无法被 `PeekNamedPipe` 打断 | 改为 **overlapped I/O**（方案 A）：连接/读/写各自 `OVERLAPPED + 事件`，`CancelIoEx` 取消；明确连接阻塞与读阻塞的停止路径、`hStopEvent` 关闭顺序、半帧处理（累积拼帧）、断连重听、读线程卡死时的 fail closed（降级 + 不关句柄）；**删掉"Peek 可打断"的错误描述** | §8.2 |
| **R7** | `scheduler_observed` 被当成 `E1` | `E1` 只认 `guardian_observed`；`scheduler_observed` 仅审计、不解锁；自查后进 **`VERIFY_PENDING`** 并**保留 Job 句柄**，等新守护者 `readopt_job` 独立复核后才写 `guardian_observed` 并关句柄；复核不成 ⇒ `BLOCKED` | §8.4、§8.5、§8.6、§8.7 |
| **R8** | `UTC − GetTickCount64` 会被系统改时间误判 | 弃用墙钟：主层用 `NtQuerySystemInformation(SystemBootEnvironmentInformation)` 的 `BootIdentifier` 比对，备层用 `GetTickCount64` 单调回落（当前 < 上次 − 60s 才可证明重启）；两者都不可用 ⇒ 不自动解锁；改时间不得触发 `E2` | §8.4 |

### 0.1c 第四轮裁定（R3 的所有权定义）

C师 明确：R3 不是"避免子进程在入 Job 前执行"，而是要保证**从诞生到整棵树退出，始终存在连续、可验证的 Job Object 所有权**，并把三件事分开解决：创建原子性、所有权连续性、退出可证明性。本轮据此重写了：

- **§5.1**：生产固定顺序 10 步——`CreateJobObjectW` → 设并读回 `KILL_ON_JOB_CLOSE` → Guardian `DuplicateHandle` 持副本 → Guardian 登记并 **ACK** → **收到 ACK 后才允许创建** → `STARTUPINFOEXW` → `JOB_LIST`+`HANDLE_LIST` → `CreateProcessW(EXTENDED_STARTUPINFO_PRESENT)` 创建即入 Job → 用返回的进程句柄核验 PID/creation_time/`IsProcessInJob`/`ActiveProcesses` → **核验通过才允许 RUNNING**。
- **§5.7**：三条不变式 O1/O2/O3 + 所有权时序图 + Job 托管状态机（与任务状态机分开）。
- **§5.8**：创建边界崩溃窗口 **A–G** 逐个分析（存在哪些进程、谁持句柄、`KILL_ON_JOB_CLOSE` 是否触发、谁确认、能否接新任务、如何进入 `BLOCKED`）。
- **§5.9**：创建边界故障注入测试 **T-R3-10..T-R3-18** 的设计与必记字段。

同时新增账本记录 `spawn_intent`（`CreateProcessW` 之前 fsync），用来区分"从未尝试创建"与"可能已创建"——窗口 C 与窗口 D 的结论差异完全依赖这条 fsync 顺序。

### 0.2 D1–D6 总览

| 编号 | C师 修订要求 | 本文落点 | 对上一版设计的实质改变 |
| --- | --- | --- | --- |
| D1 | 正常退出不得以 Job 句柄 signaled 为条件 | §7.1、§7.2 | **删除** `WaitForSingleObject(h_job)==WAIT_OBJECT_0` 作为正常退出判据；改为子进程 signaled + 退出码 + `ActiveProcesses==0` 三项 |
| D2 | 能力探测必须实际 `UpdateProcThreadAttribute` 两个属性 | §5.3、§5.4 | 探测升级为**真实可继承句柄**形态（见 0.1）；并把「探测成功/创建成功/创建即入 Job/后续受管」拆成四个独立证据位 |
| D3 | 明确 stdin 与句柄白名单 | §5.2、§5.6 | 新增 NUL 输入句柄；HANDLE_LIST 从 1 项变 2 项；新增「日志读取不得永久阻塞」的设计与测试 |
| D4 | 崩溃恢复必须给出旧树退出的**可信证据** | §8 | 上一版「Job 句柄随调度器关闭 → 内核清理 → 直接标记 INTERRUPTED」被**推翻**；本版为守护者持句柄 + 证据账本 + 无证据即 `BLOCKED` + 无人工强制恢复（见 0.1） |
| D5 | 端口归属检查加强（全监听记录、同一句柄、creation_time、watchdog 三项复核） | §9 | 从「单条记录 + PID 相等/IsProcessInJob」升级为「全 v4/v6 记录 + 每 PID 一次 OpenProcess 复用 + PID+creation_time+Job 三项」 |
| D6 | 广告面不公布 serve_infer，但保留明确拒绝原因 | §10 | 明确「广告面 / 受理面」双轨，并给出测试 |

**四个必答问题（详见 §13）**：

1. **是否已解决「调度器崩溃后旧进程树无法确认」？** 设计上已解决：守护进程持有 Job 句柄 + 崩溃后主动终止并写 `guardian_observed` 证据链；但**实现与实机验证尚未进行**，因此当前不宣称已解决。
2. **守护进程也崩了怎么办？** 分两种：守护者单独崩、调度器还活 → 重启守护者并 `readopt_job`（§8.5），失败则进 `VERIFY_PENDING` 等独立复核；两者都崩 → 句柄全部关闭，内核按 `KILL_ON_JOB_CLOSE` 杀树【实测：最后一个句柄关闭才触发】，但**没有观测证据** ⇒ **`BLOCKED`**，只有可证明的启动纪元变化（重启）能自动解锁，不接受人工声明。
3. **是否仍存在生产路径绕过 JobList？** 设计上不存在：生产路径只有 JobList 一条；`suspended_assign` / `Popen` 两条降级为测试专用且被源码级断言禁止；JobList 不可用即拒绝 GPU 任务。
4. **是否存在「未确认进程树退出就释放 GPU 槽」的路径？** 设计上不存在：`_release_slot()` 是唯一释放入口，且要求完整确认；正常退出、取消、超时、serve_stop、崩溃恢复五条路径全部收敛到它。

---

## 1. 总体架构

### 1.1 进程与所有者拓扑

```
                    ┌──────────────────────────────────────────────┐
                    │ guardian（常驻守护，独立进程，先于调度器启动）│
                    │  · 持有每个活动任务的 Job 句柄副本（DupHandle）│
                    │  · 监听命名管道控制通道，记录证据账本         │
                    │  · 以 WaitForSingleObject(调度器进程句柄) 判活 │
                    └───────────▲──────────────────┬───────────────┘
     命名管道（JSON 行，带 seq/ack） │                  │ 调度器死亡时：
                                    │                  │ TerminateJobObject → 逐 PID 确认
┌───────────────────────────────────┴──────┐           │ → 写 cleanup_complete 证据
│ Scheduler（gpuscheduler.py，单实例互斥）  │           ▼
│  FIFO 队列 / 状态机 / HTTP API / watchdog │      custody_ledger.jsonl（fsync + 哈希链）
│  JobProcess（JobList 创建，无 Assign）    │
└───────────────┬───────────────────────────┘
                │ CreateProcessW(EXTENDED_STARTUPINFO_PRESENT, JOB_LIST, HANDLE_LIST)
                ▼
        fake/tela 子进程（在 Job 内，创建即刻）
```

- 调度器与守护者都是**本机同用户进程**，无服务、无安装、无 UAC。
- 单实例：调度器用命名互斥体 `Local\TelaGpuScheduler_v1`，守护者用 `Local\TelaGpuGuardian_v1`【设计】。
- 守护者由调度器首次启动时拉起（`DETACHED_PROCESS`），之后的调度器启动优先连接既有守护者；连接不到就拉起新的【设计】。

### 1.2 为什么需要守护者（D4 的核心）

上一版的恢复推理是：「调度器崩溃 → Job 句柄关闭 → `KILL_ON_JOB_CLOSE` 杀树 → 新调度器把记录标 `INTERRUPTED` 继续跑」。C师 指出它不完整：**数据库里的 `INTERRUPTED` 不是旧树已退出的证据**，而且如果内核清理尚未完成（或根本没触发），新任务就是在一张仍在被旧进程使用的 GPU 上开跑。

本设计的做法：

1. 每个任务的 Job 句柄在**创建子进程之前**就被守护者复制一份持有（`DuplicateHandle`，目标进程 = 守护者）。因此调度器崩溃**不会**导致 `KILL_ON_JOB_CLOSE` 触发——Job 依然存活，**没有任何"看起来像清理完成"的假象**【实测：持有副本时关掉一个句柄，子进程仍活；关闭最后一个句柄才死】。
2. 守护者用**内核事件**（调度器进程句柄 signaled）判定调度器已死，不依赖心跳误判。
3. 调度者对每个 Job 执行 `TerminateJobObject`，然后逐个 PID 用 `JobObjectBasicProcessIdList` + `OpenProcess` + `GetProcessTimes`（creation_time 比对）确认退出，并读 `ActiveProcesses==0`。
4. 确认完成后写一条 `cleanup_complete` 证据记录（含全部读数、时间戳、哈希链），**然后**才关闭句柄。
5. 新调度器启动时**必须**为每条活动记录找到对应证据；找不到 → `RECOVERY_BLOCKED`。

代价与取舍：清理不再"免费"（原本靠内核在进程退出时自动做），现在依赖守护者存活。守护者死亡时内核保护仍在（最后一个句柄关闭 → 杀树），但**没有证据**，因此系统进入阻断而不是假装干净。这是刻意的：**可用性服从"不误放行 GPU 任务"**。

---

## 2. 涉及文件与职责

| 文件 | 状态 | 职责 | 关键点 |
| --- | --- | --- | --- |
| `ui/scheduler/models.py` | 改 | `TaskState` 增加 `TERMINATING`；非终态集合；`TaskRecord` 增字段 | 状态语义单一来源 |
| `ui/scheduler/db.py` | 改 | SQLite 迁移（`user_version` 0→2）、`TERMINATING` 持久化、恢复查询、证据字段 | 迁移失败拒绝启动 |
| `ui/scheduler/jobobject.py` | 大改 | JobList+HandleList 创建、确认原语、`TakeJobHandleForGuardian()`（导出可复制句柄）、`normal_exit_report()`（D1 三项） | 无 `CREATE_SUSPENDED`、无 `AssignProcessToJobObject` 生产调用 |
| `ui/scheduler/guardian.py` | 新增 | 守护进程主循环、命名管道协议、Job 句柄复制与持有、崩溃清理、证据账本写入 | 单实例互斥、`WaitForSingleObject(调度器)` 判活 |
| `ui/scheduler/custody.py` | 新增 | 命名管道客户端（调度器侧）、协议常量、证据记录结构、账本读取与哈希校验 | 超时/重连/失败即 fail closed |
| `ui/scheduler/netinfo.py` | 新增 | 端口 → 监听者 PID（v4/v6、通配地址）、`IsProcessInJob` 归属判定（复用同一句柄） | 只用标准库 + ctypes |
| `ui/scheduler/whitelist.py` | 改 | `IMPLEMENTED_OPERATIONS` 与广告面；`serve_infer` 受理面保留 | 双轨（§10） |
| `ui/scheduler/gpuscheduler.py` | 大改 | 状态机（含 `terminating`）、`_release_slot()` 唯一出口、崩溃恢复状态、端口归属、serve 生命周期 | 五条路径收敛 |
| `ui/scheduler/client.py` | 小改 | `serve_stop` 语义注释；新增 `guardian_state()` 只读查询 | 协议形状不变 |
| `ui/scheduler/timeouts.py` | 小改 | `serve_start`/`serve_stop` 已加；新增 `termination_deadline`、`guardian_cleanup_deadline` 常量 | — |
| `ui/scheduler/tests/revision2_tests.py` | 新增 | D1–D6 全部新测试 | 假进程/假 HTTP |
| `ui/scheduler/tests/guardian_tests.py` | 新增 | 守护者协议、崩溃清理、证据链、`RECOVERY_BLOCKED` | 真实 Job + 假子进程 |
| `LOCAL_AI_STUDIO_B1_JOBOBJECT_DESIGN.md` | 改 | §12 增补 JobList/守护者/TERMINATING/残留风险 | 与本文一致 |
| `start_gpu_scheduler.bat` | 不改（可能加守护者提示行） | 启动入口 | 纯 ASCII |

**不触碰**：`ui/server.py`、`refjob.py`、`longjob.py`、`windowjob.py`、`colorjob.py`、五个 `.html`、根目录其它 `.bat`、`models/`、`presets/`、`bin/`。

---

## 3. 职责边界与不变量

### 3.1 五条硬不变量（任何改动不得破坏）

1. 同一时刻只有一个 attempt 持有 GPU 槽；`serve` owner 不占推理槽，但 `serve_infer` 请求占槽。
2. `serve_infer` 只有 HTTP 通道，B1 未实现 → 提交即拒，**不创建任何子进程**。
3. GPU 子进程只有在 `custody_mode="joblist"` **且**该次创建成功时才允许运行。
4. 槽释放的必要条件是"整棵 Job 进程树已退出"被**观测到**（且写入证据），而不是"调用了终止函数"。
5. `RECOVERY_BLOCKED` 期间不启动任何 GPU 任务；不得用数据库记录、旧 PID 或旧日志替代退出证据。

**R3 的三条所有权不变式（§5.7 展开）**：O1 子进程创建时 Guardian 已持句柄副本；O2 从创建到 E1 落盘至少一方持句柄；O3 句柄只在 E1 后全部关闭。它们把"创建原子性 / 所有权连续性 / 退出可证明性"三件事分开保证，不得互相替代。

### 3.2 生产路径唯一性

| 路径 | 生产 | 测试 | 说明 |
| --- | --- | --- | --- |
| `CreateProcessW + JOB_LIST + HANDLE_LIST` | ✅ 唯一 | ✅ | §5 |
| `CreateProcessW(CREATE_SUSPENDED) + Assign + Resume` | ❌ 禁止 | ✅ 仅对照 | 源码级断言禁止出现在 `gpuscheduler.py`/`jobobject.py` 生产分支 |
| `Popen + AssignProcessToJobObject` | ❌ 禁止 | ✅ 仅对照 | 同上 |

---

## 4. Windows API 与 ctypes 结构定义

> 所有 API 均显式声明 `argtypes/restype`（64 位句柄截断是致命错误）；所有调用统一走 `_check(ret, name)` 记录 `GetLastError()`。

### 4.1 常量

```python
# 属性与创建标志
PROC_THREAD_ATTRIBUTE_HANDLE_LIST      = 0x00020002   # ProcThreadAttributeHandleList = 2   【文档】
PROC_THREAD_ATTRIBUTE_JOB_LIST         = 0x0002000D   # ProcThreadAttributeJobList   = 13  【文档】
EXTENDED_STARTUPINFO_PRESENT           = 0x00080000                                       【文档】
CREATE_NO_WINDOW                       = 0x08000000
CREATE_UNICODE_ENVIRONMENT             = 0x00000400
CREATE_SUSPENDED                       = 0x00000004   # 生产禁止，仅测试对照
STARTF_USESTDHANDLES                   = 0x00000100
HANDLE_FLAG_INHERIT                    = 0x00000001
HANDLE_FLAG_PROTECT_FROM_CLOSE         = 0x00000002   # 不使用

# Job 限制
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE     = 0x00002000   # 唯一允许的位
JOB_OBJECT_LIMIT_BREAKAWAY_OK          = 0x00000800   # 永不设置
JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK   = 0x00001000   # 永不设置
JobObjectBasicAccountingInformation    = 1
JobObjectBasicProcessIdList            = 3
JobObjectExtendedLimitInformation      = 9

# 进程访问权
PROCESS_TERMINATE                      = 0x0001
PROCESS_SET_QUOTA                      = 0x0100
PROCESS_QUERY_LIMITED_INFORMATION      = 0x1000
PROCESS_SYNCHRONIZE                    = 0x00100000
PROCESS_DUP_HANDLE                     = 0x0040
SYNCHRONIZE                            = 0x00100000
DUPLICATE_SAME_ACCESS                  = 0x00000002

# 等待结果
WAIT_OBJECT_0   = 0x00000000
WAIT_TIMEOUT    = 0x00000102
WAIT_FAILED     = 0xFFFFFFFF
STILL_ACTIVE    = 259

# 端口表
TCP_TABLE_OWNER_PID_LISTENER = 3
AF_INET = 2
AF_INET6 = 23
```

### 4.2 结构体

```python
class SECURITY_ATTRIBUTES(Structure):        # nLength / lpSecurityDescriptor / bInheritHandle
class STARTUPINFOW(Structure):               # 18 字段，cb 必须 = sizeof
class STARTUPINFOEXW(Structure):             # STARTUPINFOW StartupInfo + LPVOID lpAttributeList
class PROCESS_INFORMATION(Structure):        # hProcess / hThread / dwProcessId / dwThreadId
class JOBOBJECT_BASIC_LIMIT_INFORMATION(Structure)
class IO_COUNTERS(Structure)
class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(Structure)   # 用于设置与读回 LimitFlags
class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(Structure) # ActiveProcesses / TotalProcesses
class JOBOBJECT_BASIC_PROCESS_ID_LIST(Structure):       # NumberOfAssignedProcesses / NumberOfProcessIdsInList / ProcessIdList[1]
class MIB_TCPROW_OWNER_PID(Structure)                   # v4 监听记录（含 dwOwningPid）
class MIB_TCP6ROW_OWNER_PID(Structure)                  # v6 监听记录
```

`JOBOBJECT_BASIC_PROCESS_ID_LIST` 是变长结构：先按 `sizeof(header) + 64 * sizeof(ULONG_PTR)` 申请缓冲，读回 `NumberOfProcessIdsInList`；若 `NumberOfAssignedProcesses > 缓冲`，按返回的需要值重试一次【文档】。

### 4.3 每个 API 的参数 / 期望 / 错误处理 / 句柄释放

| API | 关键参数 | 期望 | 失败处理 | 句柄释放 |
| --- | --- | --- | --- | --- |
| `CreateJobObjectW(NULL, NULL)` | 无名 Job | 非空 HANDLE | `CustodyError("CreateJobObjectW err=%d")`，无句柄泄漏 | 失败：无；成功：交给守护者复制后由调度器持有至任务结束 |
| `SetInformationJobObject(hJob, 9, &ext, sizeof)` | `LimitFlags=0x2000` | TRUE | 关闭 Job 后抛错 | 立即关闭 Job |
| `QueryInformationJobObject(hJob, 9, …)` | 读回 | TRUE 且 `LimitFlags == 0x2000` | 不等 → `CustodyError("job flags unexpected 0x%04x")` | 关闭 Job |
| `InitializeProcThreadAttributeList(NULL,2,0,&size)` | 取尺寸 | FALSE 且 `GetLastError()==122` | 其他错误码 → 能力不支持 | 无缓冲 |
| `InitializeProcThreadAttributeList(buf,2,0,&size)` | 初始化 | TRUE | `custody_mode="unsupported"` | 无 |
| `UpdateProcThreadAttribute(list,0,JOB_LIST,&hJob,sizeof(HANDLE),NULL,NULL)` | 加 Job | TRUE | 同上 | `DeleteProcThreadAttributeList` |
| `UpdateProcThreadAttribute(list,0,HANDLE_LIST,&arr,sizeof(arr),NULL,NULL)` | 加句柄数组 | TRUE | 同上 | 同上 |
| `CreateProcessW(exe, cmdline, NULL,NULL, TRUE, flags, env, cwd, &siex, &pi)` | `EXTENDED_STARTUPINFO_PRESENT｜CREATE_NO_WINDOW｜CREATE_UNICODE_ENVIRONMENT` | TRUE | 记录 `err`，关闭管道/Job，`CustodyError` | `pi.hThread` 立即关；`pi.hProcess` 保留到确认 |
| `DeleteProcThreadAttributeList(list)` | 清理 | — | 忽略返回值（文档为 void） | `finally` 必调 |
| `CreatePipe(&r,&w,&sa_inherit,0)` | 匿名管道 | TRUE | `CustodyError` | 失败：无；成功：父端 `w` 创建后即关，`r` 交给 `SinglePipeLog` |
| `SetHandleInformation(r, INHERIT, 0)` | 读端不可继承 | TRUE | 关闭两端口后抛错 | 同上 |
| `CreateFileW("NUL", GENERIC_READ, FILE_SHARE_READ｜WRITE, &sa_inherit, OPEN_EXISTING, 0, NULL)` | stdin | 非 INVALID_HANDLE_VALUE | `CustodyError` | 创建后即关（子进程已继承） |
| `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid)` | 身份/归属 | 非空 | 视为不可验证 → fail closed | 用完即关 |
| `GetProcessTimes(hProc, …)` | creation_time | TRUE | 无身份 → `CustodyError` | — |
| `DuplicateHandle(调度器, hJob, 守护者, &dup, 0, FALSE, DUPLICATE_SAME_ACCESS)` | 守护者持副本 | TRUE | 采纳失败 → 该任务拒绝启动（fail closed） | 守护者关闭副本（任务结束或清理完成） |
| `WaitForSingleObject(hProc, ms)` | 子进程退出 | `WAIT_OBJECT_0` | 超时 → 未确认 | — |
| `GetExitCodeProcess(hProc, &code)` | 退出码 | TRUE 且 `!= 259` | 259 → 未确认 | — |
| `QueryInformationJobObject(hJob, 1, …)` | `ActiveProcesses` | 必须 == 0 | >0 / 查询失败 → 未确认 | — |
| `QueryInformationJobObject(hJob, 3, …)` | PID 列表（崩溃清理用） | TRUE | 失败 → 证据不完整 → BLOCKED | — |
| `TerminateJobObject(hJob, 1)` | 终止整树 | TRUE | FALSE 记录 `err`，降级 `TerminateProcess`，仍不确认 | — |
| `TerminateProcess(hProc, 1)` | 直杀子进程 | TRUE | 记录，不假装成功 | — |
| `WaitForSingleObject(hJob, ms)` | **仅用于崩溃清理的就绪等待**，不作为正常退出证据（D1） | 超时也算继续查 `ActiveProcesses` | — | — |
| `IsProcessInJob(hProc, hJob, &b)` | 归属 | TRUE 且 `b` | FALSE → 归属不符 | 与 `GetProcessTimes` 复用同一句柄 |
| `GetExtendedTcpTable(NULL, &size, FALSE, af, 3, 0)` | 取尺寸 | `ERROR_INSUFFICIENT_BUFFER(122)` | 其他 → 端口归属不可验证 → fail closed | 无 |
| `GetExtendedTcpTable(buf, &size, FALSE, af, 3, 0)` | 取表 | 0 | 非 0 → 同上 | 无 |
| `CreateMutexW(NULL, TRUE, "Local\\TelaGpuScheduler_v1")` | 单实例 | 句柄 + `GetLastError()==183` 表示已存在 | 已存在 → 拒绝启动（不是 BLOCKED） | 进程退出自动释放 |
| `GetCurrentProcessId()` / `GetCurrentProcess()` | 自检 | — | — | — |

### 4.4 句柄释放路径（逐场景）

| 场景 | 必须关闭 |
| --- | --- |
| 成功后正常运行 | `hThread`（创建后立刻）；任务结束/确认后 `hProcess`、`hJob`（调度器侧）、守护者侧 Job 副本、管道读端（转交 `SinglePipeLog` 关闭） |
| Job 配置失败 | `hJob` |
| 属性列表任一步失败 | `DeleteProcThreadAttributeList` + 管道两端 + `hJob` |
| `CreateProcessW` 失败 | 同上 +（无 `hProcess`） |
| 身份读取失败 | `TerminateJobObject` → 等待 → `hProcess` / `hJob` / 管道 |
| 终止确认成功 | `hProcess` → `hJob`（调度器侧）→ 通知守护者 `release` → 守护者关副本 + 记账 |
| 终止确认失败（`TERMINATING` 卡死） | 不关任何句柄（保持可复查）；断电式恢复靠守护者 |
| 调度器崩溃 | 句柄由内核回收；守护者副本仍在 → 守护者负责终止与举证 |

---

## 5. JobList + HandleList 创建流程（D2 / D3 落实）

### 5.1 固定顺序（C师 第四轮裁定：创建原子性 + 所有权连续性 + 退出可证明性）

> 三个目标分开实现，不得混为一谈：
> **① 创建原子性** = 子进程创建瞬间即入 Job（JobList，步骤 8）；
> **② 所有权连续性** = Guardian 在子进程创建**之前**就持有 Job 句柄副本（步骤 3-5 的 ACK 门禁）；
> **③ 退出可证明性** = 整棵树退出由 Guardian 观测并写 `guardian_observed` 证据后才释放槽（§8.3、§8.4）。

```
 1  CreateJobObjectW(NULL, NULL) → hJob
 2  SetInformationJobObject(KILL_ON_JOB_CLOSE)
    QueryInformationJobObject(ExtendedLimit) 读回 → 断言 LimitFlags == 0x2000
    （不得含 BREAKAWAY_OK / SILENT_BREAKAWAY_OK）
 3  Guardian 侧：OpenProcess(PROCESS_DUP_HANDLE, scheduler_pid) →
    DuplicateHandle(scheduler, hJob, guardian, &hJobCopy, 0, FALSE, DUPLICATE_SAME_ACCESS)
    （复制由 Guardian 执行；调度器只提供 pid 与 hJob 数值，不传递继承句柄）
 4  Guardian 登记 job_token，账本写 adopt_job{token, job_limit_flags, adopted_at} + fsync，
    然后回 ACK{token, adopted_at}
 5  **ACK 硬门禁**：收到 ACK 之前，调度器不得创建任何子进程；ACK 超时（5s）/失败/协议不符
    ⇒ 本次 attempt 直接 failed(custody_no_ack)，**不写 spawn_intent、不调用 CreateProcessW**，
    并让 Guardian 关闭该 Job（空 Job，无树）
 6  创建继承资源与 STARTUPINFOEXW：
      CreatePipe(&pr,&pw,&sa_inherit) ; SetHandleInformation(pr, HANDLE_FLAG_INHERIT, 0)
      nul = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ|FILE_SHARE_WRITE,
                        &sa_inherit, OPEN_EXISTING, 0, NULL)
      STARTUPINFOEXW: cb=sizeof, STARTF_USESTDHANDLES, hStdInput=nul,
                      hStdOutput=hStdError=pw, lpAttributeList=buf（步骤 7 填充）
 7  InitializeProcThreadAttributeList(buf, 2, 0, &size)  ← 期望首次 err=122
    UpdateProcThreadAttribute(buf, 0, JOB_LIST,    &hJob,        sizeof(HANDLE))
    UpdateProcThreadAttribute(buf, 0, HANDLE_LIST, (HANDLE[2]){pw, nul}, 2*sizeof(HANDLE))
    **账本写 spawn_intent{attempt_id, token, argv_sha256, at} + fsync**
    （这一步让崩溃恢复能区分"从未尝试创建"与"可能已创建"，见 §5.8）
 8  CreateProcessW(argv[0], cmdline, NULL, NULL, TRUE,
       EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT,
       env, cwd, &siex, &pi)
    **创建即入 Job**。禁止：CREATE_SUSPENDED → Assign → Resume；禁止 Popen → Assign；
    禁止任何自动降级/绕过 JobList 的路径。
 9  用 pi.hProcess **同一个句柄**立即核验（不额外 OpenProcess）：
      a GetProcessId(pi.hProcess) == pi.dwProcessId
      b GetProcessTimes(pi.hProcess) → creation_time（记录）
      c IsProcessInJob(pi.hProcess, hJob) == TRUE
      d QueryInformationJobObject(BasicAccounting).ActiveProcesses ≥ 1
        例外：若子进程已瞬间退出（ActiveProcesses==0 且 GetExitCodeProcess != 259），
        记 spawn_result{exited_at_verify}，核验仍算通过，但任务直接走正常退出确认，
        **不进入 RUNNING**
    任一项失败 ⇒ 立即确认式终止（§7.2 三项）+ 账本记录 + 任务 failed，**不得进入 RUNNING**
10  核验通过后才允许任务进入 RUNNING，并落库：
      attempts.spawn_ok=1、membership_at_creation_ok=1、job_token、pid、creation_time
    账本写 spawn_result{pid, creation_time, job_active, is_in_job} + fsync；
    然后 `guardian.attach_child` + 首次 `snapshot_processes`
```

**为什么 ACK 必须在创建之前**：只要创建发生在 ACK 之后，就同时得到两个性质：
（a）Guardian 先持有副本，所以调度器在创建瞬间崩溃时，Job 不会因"最后一个句柄关闭"而被内核清理成一个无法取证的现场；
（b）Guardian 的账本在创建前已有 `adopt_job` 记录，恢复时能判断"这个 Job 一定被 Guardian 接管过"。
反过来（先创建再 adopt）会留下一个"进程已在跑、却没有人持有副本"的窗口——那正是 R3 要消灭的东西。

**失败关闭（与 §12 对齐）**：步骤 2 读回不符、步骤 3/4 失败或超时、步骤 6/7 任一调用失败、步骤 9 核验失败、步骤 8 失败 —— 全部走"确认式终止 + 任务 failed"，且**不得**改走挂起/Popen 路径。

### 5.2 句柄白名单（D3）

| 句柄 | 白名单 | 继承属性 | 说明 |
| --- | --- | --- | --- |
| 管道写端 `w` | ✅ | 可继承 | 子进程 stdout/stderr（同一个句柄） |
| NUL 读端 | ✅ | 可继承 | 子进程 stdin，读到 EOF |
| 管道读端 `r` | ❌ | 显式设为不可继承 | 父进程 `SinglePipeLog` 使用 |
| Job 句柄 | ❌ | 默认不可继承 | `bInheritHandles=TRUE` 也不进子进程 |
| SQLite 连接/文件句柄 | ❌ | Python 3.4+ 默认不可继承 | 由 HANDLE_LIST 再兜一层 |
| 日志文件句柄 | ❌ | 同上 | — |
| 守护者管道句柄 | ❌ | `CreateNamedPipeW/CreateFileW` 默认不可继承 | — |

语义：`bInheritHandles=TRUE` + `HANDLE_LIST` ⇒ **只有列表内句柄进子进程**，列表外的可继承句柄一律不继承【实测：未列出的可继承管道写端在子进程内 `WriteFile` 失败；列出者正常】。

**日志读取不阻塞（D3 第 4 项）**：`SinglePipeLog` 读到 EOF 才结束；若子进程把 `w` 又传给孙进程（本机 venv python launcher 就会再起一层【实测】），EOF 可能迟迟不到。规则：

- 只有当「子进程退出确认 + `ActiveProcesses==0`」之后才允许关闭读端；
- 若此时读线程仍在阻塞，等待 `LOG_DRAIN_GRACE = 3s`，仍未 EOF 则父进程主动 `close(r)` 打破阻塞，写事件 `log_drain_forced` 并保留已写入文件的内容；
- 绝不因日志未排空而拒绝确认退出（日志不是安全条件），但**必须**记录该事件。

### 5.3 能力探测（D2：必须使用**真实可继承句柄**）

> 上一版（rev2 设计 §2.5）只做 `InitializeProcThreadAttributeList` 的尺寸查询，甚至用假句柄数组调 `UpdateProcThreadAttribute(HANDLE_LIST)`。这不构成证据：**HANDLE_LIST 的意义是"只继承这几个真实句柄"**，用一个不存在的/不可继承的句柄去调，成功也不能说明生产配置能成立，失败也可能是因为句柄非法而不是特性不可用。本版改为**真实句柄探测**。

**探测流程（不创建任何进程、不触碰 GPU，全部在启动时执行一次）**

```
setup（每一步都记录 ret / GetLastError / 耗时；任一步失败即记录失败点并跳 cleanup）
 1  probe_job = CreateJobObjectW(NULL, NULL)
 2  SetInformationJobObject(probe_job, JobObjectExtendedLimitInformation, KILL_ON_JOB_CLOSE)
 3  QueryInformationJobObject(probe_job, ExtendedLimit) → 断言 LimitFlags == 0x2000
 4  CreatePipe(&pr, &pw, &sa_inherit)                     ← 真实、可继承的写端 pw
 5  SetHandleInformation(pr, HANDLE_FLAG_INHERIT, 0)      ← 读端不可继承
 6  probe_nul = CreateFileW(L"NUL", GENERIC_READ,
        FILE_SHARE_READ|FILE_SHARE_WRITE, &sa_inherit, OPEN_EXISTING, 0, NULL)
                                                          ← 真实、可继承的 stdin 句柄
 7  InitializeProcThreadAttributeList(NULL, 2, 0, &size)  ← 期望 FALSE + err=122
 8  InitializeProcThreadAttributeList(buf, 2, 0, &size)
 9  handles = (HANDLE[2])(pw, probe_nul)                  ← 与生产完全相同的组合 [w, nul]
10  UpdateProcThreadAttribute(buf, 0, JOB_LIST,    &probe_job, sizeof(HANDLE))       ← 真调
11  UpdateProcThreadAttribute(buf, 0, HANDLE_LIST, &handles,   2*sizeof(HANDLE))    ← 真调，两个真实句柄
12  （诊断用，非门禁）GetHandleInformation(pw, …) 与 GetHandleInformation(probe_nul, …)
        确认 HANDLE_FLAG_INHERIT 均已置位
cleanup（finally，任何路径都执行）
 A  DeleteProcThreadAttributeList(buf)
 B  CloseHandle(probe_nul)
 C  CloseHandle(pw) ; CloseHandle(pr)
 D  CloseHandle(probe_job)
```

- **R4：探测的句柄组合必须与生产逐位一致**。生产 `HANDLE_LIST` 是 `[w, nul]`（§5.1 步骤 10、§5.2 表），探测就用 `[pw, probe_nul]` 两个真实句柄；探测只放 `[pw]` 是**错的**——它证明了"单个句柄能用"，却没证明"生产的两句柄组合能用"，而 `HANDLE_LIST` 的入参是一个数组整体（`cbSize` 与元素个数都参与校验），组合不一致时探测成功与生产成功之间没有因果关系。
- **NUL 句柄必须真实创建**：`CreateFileW("NUL", GENERIC_READ, FILE_SHARE_READ|FILE_SHARE_WRITE, &sa_inherit, OPEN_EXISTING, 0, NULL)`，且 `sa_inherit.bInheritHandle = TRUE`；不得用 `INVALID_HANDLE_VALUE`、`NULL` 或伪造常量代替（那正是上一版被否掉的"假句柄"做法）。
- **探测与生产唯一允许的差异**：`lpApplicationName`/命令行（探测不创建进程）。除此之外，Job 限制位、属性顺序、HANDLE_LIST 元素与顺序 `[写端, NUL读端]`、创建标志位，必须完全一致。
- **不创建进程**：探测只用属性列表与 Job 对象；`CreateProcessW` 不属于探测（它的成功由每次创建时的 `spawn_ok` 单独证明，见 §5.4）。
- **清理必须可验证**：探测函数返回前，`probe_nul/pw/pr/probe_job` 必须已关闭、属性列表已删除；若清理抛异常，按探测失败处理（不吞）。
- **负向对照（诊断项，不作门禁）**：用**不可继承**的句柄调 `HANDLE_LIST`，记录返回码（通常 `ERROR_INVALID_PARAMETER(87)`，但不同 Windows 版本可能不同）。该结果只写进 `custody_probe.negative_control` 供诊断，**不影响** `probe_ok`；因为把它当门禁会引入未知的平台差异。
- **重复探测**：`--probe` 子命令可随时只读重跑（无副作用），用于排障；启动时必跑一次。
- **结果判定**：步骤 1-11 全部成功且 cleanup 无异常 ⇒ `custody_mode="joblist"`、`probe_ok=true`。
- **失败判定**：任一失败 ⇒ `custody_mode="unsupported"`，写 `joblist_unsupported{failed_at, api, ret, last_error}` 事件，**拒绝一切 GPU 任务**（`submit` 直接返回错误、不入队、不写 DB、不创建进程）；`/health`、`/api/state`、`/api/operations` 仍可用。**不自动回退** `Popen→Assign`，**不自动回退** `CREATE_SUSPENDED→Assign`。
- **探测 ≠ 生产**：探测只决定"是否接活"，**不代替**每次创建的检查。每次创建仍须完整重做 §5.1 的步骤 7-14，且每个调用的返回值单独判断；`plan_ok`（探测）与 `spawn_ok`（本次创建）是两个独立事实（§5.4）。

> 证据分级：`HANDLE_LIST` 语义、属性列表生命周期、`PIPE`/`NUL` 句柄可继承性属【文档】；"真实句柄 + `[w, nul]` 两元素组合"的启动探测形态尚未在本机跑过（本轮仍只允许改文档）⇒【未验证】，由 T-D2-1..T-D2-5 与 W6 覆盖。上一轮只单独验证过"属性列表 + 两个属性 + 单个真实句柄"能在 `CreateProcessW` 里工作【实测】，既不是探测形态，也不是两句柄组合。


### 5.4 四个必须分开的证据位（D2）

| 证据位 | 含义 | 采集点 | 写库字段 |
| --- | --- | --- | --- |
| `probe_ok`（= `plan_ok`） | **用真实可继承句柄**把 `JOB_LIST` 与 `HANDLE_LIST` 两个属性真的加进属性列表（§5.3） | 启动探测 / `--probe` | 调度器级，`/api/state.custody_probe` |
| `spawn_ok` | `CreateProcessW` 返回 TRUE | 每次创建 | `attempts.spawn_ok` |
| `membership_at_creation_ok` | 创建瞬间进程已在 Job 内（PID 出现在 `BasicProcessIdList`） | 创建后立即查询 | `attempts.membership_at_creation_ok`（三态：True/False/unknown） |
| `control_verified` | 后续确实受该 Job 管理（`TerminateJobObject` 能让其退出） | 任务结束/取消时 | `attempts.control_verified` |

四个位互不替代：

- `probe_ok` 只说明"这台机器上这两个属性能加上"，**不说明**本次进程创建成功；
- `spawn_ok` 只说明"`CreateProcessW` 返回 TRUE"，**不说明**进程在 Job 内（虽然 JobList 语义上必然在，但仍要查）；
- `membership_at_creation_ok` 说明"创建瞬间在 Job 内"（`BasicProcessIdList` 含该 pid），**不说明**后续仍受管；
- `control_verified` 说明"整棵树能被我杀掉"，是唯一能证明"Job 真的在管它"的位。

本机探查已实测：`spawn_ok=True` 且 `membership_at_creation_ok=True`（`ActiveProcesses=1`，未调用 Assign）【实测】。`probe_ok` 的**真实句柄探测形态**尚未跑过（本轮只允许改文档）⇒【未验证】，由 T-D2-1..T-D2-4 与 W6 覆盖。生产实现必须逐次采集这四个位，不得用探测结果替代。

### 5.5 失败路径与 LimitFlags 校验

- 步骤 3 读回 `LimitFlags != 0x2000` ⇒ 拒绝启动（防误带 `BREAKAWAY_OK`/`SILENT_BREAKAWAY_OK`）。
- 断言依据：Job 只有 `KILL_ON_JOB_CLOSE` 时，孙进程 `CREATE_BREAKAWAY_FROM_JOB` **仍留在 Job 内并被杀**；一旦带 `BREAKAWAY_OK`，孙进程真的逃出并存活【实测】。
- 该实验在本机嵌套 Job 环境下完成，**不能直接外推到"无父 Job 的桌面会话"**；文档语义是"未设 `BREAKAWAY_OK` 时请求 breakaway 失败"，但本机观察到的是"创建成功但仍留在 Job 内"【实测 vs 文档差异，见 §12 风险 R-03】。

### 5.6 输入/输出语义

- `hStdInput`：NUL 句柄，子进程读 stdin 得到 EOF，不会等待父进程输入（避免"子进程等输入"型挂起）。
- `hStdOutput = hStdError = w`：单管道，`stderr=STDOUT` 语义不变，`SinglePipeLog` 无需改动。
- 编码：`PYTHONIOENCODING=utf-8` 保持；日志按原始字节落盘。

---

### 5.7 托管所有权时序与不变式（R3 的"连续性"）

**三个不变式（任何时刻都必须成立）**

| 编号 | 不变式 | 由什么保证 |
| --- | --- | --- |
| **O1** | 子进程创建的那一刻，Guardian 已持有该 Job 的句柄副本 | §5.1 步骤 3-5 的 ACK 门禁（先 ACK，后创建） |
| **O2** | 从创建时刻到 `guardian_observed cleanup_complete` 落盘，**至少有一个进程**持有 Job 句柄 | 调度器持原句柄、Guardian 持副本；两者都在时才可能"全部丢失"（窗口 G） |
| **O3** | Job 句柄只在 E1 证据落盘后才全部关闭（崩溃导致的内核回收除外，且回收后按 §5.8 判 BLOCKED） | §8.5 的 `pending_readopt` + 关闭顺序 |

**所有权时序（成功路径）**

```
时间 →
Scheduler: [CreateJob]──[dup 给 G]──[等 ACK]──[spawn_intent]──[CreateProcessW]──[核验]──[RUNNING]
Guardian :              [收到句柄]──[登记+账本 fsync]──[ACK]───────────────────────────────
句柄持有 : S            S+G          S+G            S+G             S+G            S+G
账本     :  —           adopt_job    adopt_job      +spawn_intent   +spawn_result  +snapshots
```

- `S` = 调度器持有原句柄；`G` = Guardian 持有副本。
- 关键点：**从 `CreateProcessW` 返回的那一刻起，S 与 G 同时持有**；G 的持有早于创建（O1）。
- 正常结束时：S 与 G 都在 `cleanup_complete` 之后才关句柄（O3）。

**托管状态机（Job 维度，与任务状态机分开）**

| 状态 | 谁持有句柄 | 账本已有记录 | 允许的下一步 | 崩溃时由谁处理 |
| --- | --- | --- | --- | --- |
| `JOB_CREATED` | S | — | dup 给 G | S 自己（空 Job，直接关） |
| `ADOPT_PENDING` | S（+G 可能已收到） | 可能已有 `adopt_job` | 等 ACK | G（若有记录）；否则 S 关空 Job |
| `ADOPTED` | S + G | `adopt_job` | 写 `spawn_intent` | G：终止空 Job → `cleanup_complete(empty_job)` |
| `SPAWN_INTENT` | S + G | `adopt_job` + `spawn_intent` | `CreateProcessW` | G：终止并确认（可能已有子进程） |
| `SPAWNED` | S + G | + `spawn_result`/`attach_child` | 核验 | G：同上，按当前 PID 列表 |
| `VERIFIED` | S + G | + `spawn_result` | 进入 RUNNING | G：同上 |
| `RUNNING` | S + G | + 周期快照 | 正常退出/取消/超时 | G：§8.3 清理 |
| `TERMINATING` | S + G | + 终止报告 | 确认 → `CLEANED` | G：继续终止并确认 |
| `CLEANED` | 可关 | `guardian_observed cleanup_complete` | 关句柄 | 已无对象 |
| `LOST` | 无（全丢） | 可能有 `spawn_intent` 无 `cleanup_complete` | 只能等 `E2` | 无人可确认 ⇒ `BLOCKED` |

### 5.8 创建边界崩溃窗口 A–G（逐个分析，不允许"理论上不会发生"）

> 列含义：**进程** = 可能存在的子进程；**持有者** = 当时谁持 Job 句柄；**KILL** = 最后一个句柄关闭时 `KILL_ON_JOB_CLOSE` 是否触发；**确认者** = 谁负责证明树已退出；**新任务** = 是否允许恢复接活；**结论** = 恢复后的状态与证据。

| 窗口 | 进程 | 持有者 | KILL | 确认者 | 新任务 | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| **A** 创建 Job 前 | 不可能有（创建子进程要求先有 Job 与 ACK） | 无 | 不适用 | 无需 | 允许 | 账本无 `adopt_job`/`spawn_intent` ⇒ 记录标 `interrupted(custody_not_started)` ⇒ `NORMAL` |
| **B** Job 创建后、dup 前 | 不可能有 | 仅 S | 触发（空 Job，无对象） | 无需（无树） | 允许 | 账本无 `adopt_job` ⇒ `interrupted(custody_aborted_before_adopt)` ⇒ `NORMAL` |
| **C** G 收到句柄、ACK 前 | 不可能有（**未 ACK 不许创建**） | S + G | 不触发 | G（清理空 Job → `cleanup_complete(empty_job)`） | E1 落盘后允许 | `interrupted(ledger_cleanup_complete)`；**若 G 也死了**：账本有 `adopt_job`、无 `spawn_intent` ⇒ 可证明"从未尝试创建" ⇒ `interrupted(custody_aborted_before_spawn)` ⇒ `NORMAL`（这是唯一允许"无 E1 也放行"的情形，依据是 fsync 顺序：intent 先于 CreateProcessW） |
| **D** ACK 后、CreateProcessW 前 | 不可能有 | S + G | 不触发 | G（空 Job → `cleanup_complete(empty_job)`） | E1 落盘后允许 | `interrupted(ledger_cleanup_complete)`；**若 G 也死了**：账本有 `spawn_intent`、无 `spawn_result` ⇒ 无法区分"未创建"与"创建后未记"，**不得推断** ⇒ `BLOCKED`（等 `E2`） |
| **E** CreateProcessW 执行期间 | **可能存在**（内核可能已完成创建） | S + G | 不触发 | G：`TerminateJobObject` + 当前 PID 列表 + `ActiveProcesses==0` | E1 落盘后允许 | `interrupted(ledger_cleanup_complete)`，证据含当前 PID 列表（`known_set` 可能为空，但清理会枚举当前列表）；**若 G 也死了** ⇒ `BLOCKED` |
| **F** CreateProcessW 返回后、核验完成前 | 存在且在 Job 内 | S + G | 不触发 | G：同 E，另加 `spawn_result.pid` 逐项判定 | E1 落盘后允许 | 任务不会进入 RUNNING（核验未完成）；`interrupted(ledger_cleanup_complete)` |
| **G** S 与 G 同时崩溃 | 可能存在 | 无（两者句柄都被内核回收） | **触发**（最后句柄关闭；可能真杀树） | **无人** | **不允许** | 有 `spawn_intent` 无 `cleanup_complete` ⇒ `BLOCKED`，`blocked_reason="custody_lost_no_witness"`；只能等 `E2`（可证明重启）。无 `spawn_intent` 时按窗口 C 的例外处理 ⇒ `NORMAL` |

**补充说明（都写死在设计里，不留"理论上"）**

1. **E 的判据不是"`CreateProcessW` 是否返回"**，而是"G 观测到 `ActiveProcesses==0` 且当前 PID 列表为空"；即使创建完成并立即退出，也满足。
2. **G 的 `KILL_ON_JOB_CLOSE` 触发不等于证据**：它只保证内核会杀树，不保证"我们看见了它退出"。因此 G 一律 `BLOCKED`。
3. **窗口 C 的例外需要 fsync 顺序支撑**：`spawn_intent` 必须在 `CreateProcessW` 之前落盘；实现若不满足这一点，窗口 C 的双崩也必须 `BLOCKED`（T-R3-15 会断言这个顺序）。
4. **窗口 D 与"已创建但未记录"不可区分**，所以保守判 `BLOCKED`，不猜。
5. **所有窗口的"允许新任务"都还有第二个前提**：`custody_mode=="joblist"` 且 JobList/HandleList 探测通过（§5.3）。

### 5.9 创建边界故障注入测试设计（T-R3-10..T-R3-18）

所有测试用假进程（`python -c` / `fake_tree.py`），不运行 Tela、不做 GPU 生成；每条记录必须包含：**PID、creation_time、Job `ActiveProcesses`、句柄持有者、最终状态**。

| 编号 | 注入点 | 关键断言 | 必须记录 |
| --- | --- | --- | --- |
| **T-R3-10** | Guardian 不回 ACK（超时/返回错误） | `CreateProcessW` **调用计数 0**；无子进程；账本无 `spawn_intent`；任务 `failed(custody_no_ack)`；Guardian 关空 Job | 有无 PID（应无）、账本记录序列 |
| **T-R3-11** | ACK 后、`CreateProcessW` 前杀调度器 | 无子进程；G 写 `cleanup_complete(empty_job)`；重启后 `interrupted(ledger_cleanup_complete)`；`NORMAL` | G 的 `ActiveProcesses`（0）、PID 列表（空）、句柄持有者（G） |
| **T-R3-12** | `CreateProcessW` 期间杀调度器（在调用前后用钩子注入） | 若已创建：G 终止并确认，`spawn_result` 或当前列表能覆盖该 pid；若无创建：空 Job 证据；重启后 `interrupted`，无孤儿进程 | 子进程 PID/creation_time、G 观测到的 PID 列表、`ActiveProcesses` |
| **T-R3-13** | 创建成功、身份核验前杀调度器 | 任务**不得**出现 `running`；G 写 E1；重启后 `interrupted(ledger_cleanup_complete)`；pid 与 creation_time 在证据里 | 核验四步部分结果、G 的 E1 内容 |
| **T-R3-14** | 只杀 Guardian（任务运行中 / 空闲） | 三分支按 §8.5：readopt 成功 / 重启失败进 `VERIFY_PENDING` / 复核通过才 `NORMAL`；`guardian_lost=true` 期间新任务被拒 | 新旧 G 的 pid、`readopt_job` 记录、`pending_readopt` |
| **T-R3-15** | 杀 Scheduler + Guardian | 有 `spawn_intent` ⇒ `BLOCKED`（无命令能解锁）；无 `spawn_intent` ⇒ 按窗口 C 例外 `NORMAL`；**断言 `spawn_intent` 的 fsync 早于 `CreateProcessW`**（钩子记录顺序） | 账本顺序、`boot_id`、最终状态 |
| **T-R3-16** | JobList 属性失败（`UpdateProcThreadAttribute` 返回 FALSE） | `custody_mode="unsupported"`；`submit` 拒绝 GPU 任务；无进程创建；探测句柄全关 | 失败 API + 错误码、句柄计数 |
| **T-R3-17** | HandleList 属性失败 | 同上；额外断言两个真实句柄（`pw`、`nul`）无泄漏 | 句柄计数、`GetLastError` |
| **T-R3-18** | `CreateProcessW` 返回 FALSE | 无残留进程；管道/NUL/属性列表/Job 句柄全部释放；任务 `failed`；Guardian `release_job` 有记录 | `last_error`、句柄计数、账本记录 |

**共同断言（对 10-18 都成立）**

1. 失败路径**从不**调用 `AssignProcessToJobObject`（生产代码源码级断言 + 运行时调用计数）。
2. 任何"任务进入 RUNNING"的前提是核验四步全过（T-R3-13 反证）。
3. 任何"释放 GPU 槽"的前提是 `guardian_observed cleanup_complete`（或 `E2`）；`scheduler_observed` 不参与。
4. 每个测试结束时无残留 `python` 子进程、无悬挂 Job 句柄（可查询到 `ActiveProcesses==0` 且句柄计数归零）。

> 证据分级：本节的 A–G 与 T-R3-10..18 全部是**设计**，本轮未实现、未运行；实现后由 P1/P3/P5 阶段逐条落地，Windows 实机由 W6–W16 覆盖。**设计通过 ≠ 代码实现 ≠ 模拟测试 ≠ 实机验证**，四者不得相互替代。

## 6. Job Object 进程树管理策略

| 场景 | 策略 |
| --- | --- |
| 正常退出 | 子进程 signaled + 退出码 ≠ 259 + `ActiveProcesses==0`（**不含** Job signaled）→ 判 `success`/`failed` |
| 子进程退出但孙进程残留 | 不判 success → 进 `TERMINATING` → `TerminateJobObject` → 逐 PID 确认 → 判 `failed`（输出不可信） |
| 取消 / 超时 | 进 `TERMINATING` → 确认式终止 |
| 调度器崩溃 | 守护者接管（§8） |
| 守护者崩溃 | 内核按 `KILL_ON_JOB_CLOSE` 杀树【实测：最后句柄关闭触发】；新调度器 → `RECOVERY_BLOCKED` |
| Job 句柄泄漏 | 禁止：每场景有明确关闭点（§4.4）；`/api/state.guardian.jobs` 可核对持有数 |

---

## 7. 状态机

### 7.1 任务状态（持久化）

```
queued ──dispatch──> starting ──launch ok──> running ──┬─ normal exit 三项确认 ─> success
   │                     │                             ├─ 非 0 退出 + 三项确认 ─> failed
   │                     │                             ├─ cancel/timeout ──────> terminating ─┬─ confirmed ─> cancelled
   │                     │                             └─ 孙进程残留 ──────────> terminating ─┴─ confirmed ─> failed
   │                     └── custody fail ──> failed
   └── cancel while queued ─> cancelled

terminating 是非终态：
  · 不参与 queued 重排队
  · request_cancel 对它幂等（不重复发终止）
  · 只有确认完成后才写 pending_terminal_state 并释放槽
```

### 7.2 正常退出的确认（D1）

```
confirmed_normal_exit :=
    WaitForSingleObject(h_process, deadline) == WAIT_OBJECT_0
 && GetExitCodeProcess(h_process) 成功 且 != STILL_ACTIVE(259)
 && QueryInformationJobObject(JobObjectBasicAccounting).ActiveProcesses == 0
```

- **删除**原先的 `WaitForSingleObject(h_job) == WAIT_OBJECT_0` 判据。
- 为什么不能用 Job signaled：Job 句柄的 signaled 语义只反映该 Job 的进程计数状态，它对"直系子进程的退出码""是否曾有进程"都没有区分力；空 Job（或创建后尚未加入进程）也可能处于 signaled 状态，把它当判据会**在没有任何进程证据时通过**。【推断，基于 Job 对象 signaled 语义】
- Job 句柄继续保留用途：`TerminateJobObject`、`QueryInformationJobObject`、`KILL_ON_JOB_CLOSE` 兜底、崩溃清理。

### 7.3 `TERMINATING` 的持久化字段

```sql
ALTER TABLE attempts ADD COLUMN termination_started_at REAL NOT NULL DEFAULT 0;
ALTER TABLE attempts ADD COLUMN termination_deadline_at REAL NOT NULL DEFAULT 0;
ALTER TABLE attempts ADD COLUMN pending_terminal_state TEXT NOT NULL DEFAULT '';
ALTER TABLE attempts ADD COLUMN termination_report TEXT NOT NULL DEFAULT '';    -- JSON
ALTER TABLE attempts ADD COLUMN spawn_ok INTEGER NOT NULL DEFAULT 0;
ALTER TABLE attempts ADD COLUMN membership_at_creation_ok TEXT NOT NULL DEFAULT '';
ALTER TABLE attempts ADD COLUMN control_verified INTEGER NOT NULL DEFAULT 0;
ALTER TABLE attempts ADD COLUMN guardian_token TEXT NOT NULL DEFAULT '';        -- 账本关联
ALTER TABLE attempts ADD COLUMN recovery_state TEXT NOT NULL DEFAULT '';        -- 恢复结论
PRAGMA user_version = 2;
```

规则：进入 `terminating` 与写入上述前四列**同一事务**；watchdog 每次重试写一条 `termination_retry` 事件（含三项读数），不刷屏（deadline 内 1s 一次，之后 10s 一次）。

### 7.4 恢复状态（调度器级）

| 值 | 含义 | GPU 任务 |
| --- | --- | --- |
| `NORMAL` | 无活动残留，或每条活动记录都有 `E1`/`E2` 证据 | 允许 |
| `RECOVERING` | 守护者存活、正在清理旧 Job；或守护者刚重启正在 `readopt_job` | **拒绝**（等待，有超时） |
| `BLOCKED` | 缺证据且无自动路径（唯一出口见 §8.4/§8.6） | **拒绝**（持久，重启才可能自动解除） |
| `VERIFY_PENDING` | 调度器已自查清理，等守护者 `readopt_job` 独立复核（R7） | **拒绝**（等复核；复核失败转 `BLOCKED`） |

附加字段（`/api/state`）：

| 字段 | 取值 | 说明 |
| --- | --- | --- |
| `recovery_evidence` | `ledger_cleanup_complete` / `boot_reset` / `""` | 最近一次恢复用的证据类型 |
| `evidence_quality` | `guardian_observed` / `boot_reset` / `""`（`scheduler_observed` 只进审计，不写这里） | 见 §8.4 证据分级 |
| `guardian_lost` | `true/false` | 守护者丢失（§8.5）：为 true 时**一律不接新 GPU 任务** |
| `blocked_reason` | 文本 | 缺哪类证据 / 哪个 attempt 卡住 |

---

## 8. 调度器崩溃恢复（D4，本轮核心；含 D4-A/B/C/D 修订）

> 本节按 C师 第二轮意见重写：**A** 守护者单独崩溃的处理、**B** 取消无证据的人工强制恢复、**C** 完整孙进程身份与退出确认、**D** 命名管道等待机制。

### 8.1 守护进程协议

命名管道 `\\.\pipe\tela-gpu-custody-v1`（`PIPE_ACCESS_DUPLEX`，单实例；消息 = 4 字节小端长度 + UTF-8 JSON，单帧上限 64 KiB；请求带 `seq`，响应回显 `seq`；`version` 不匹配即判协议不符 → 调度器拒绝接 GPU 任务）。

| 命令 | 发起 | 参数 | 守护者行为 | 响应 |
| --- | --- | --- | --- | --- |
| `hello` | 调度器 | `scheduler_pid`, `creation_time`, `epoch`, `version`, `boot_id`, `uptime` | 记录调度器身份；`OpenProcess(SYNCHRONIZE, scheduler_pid)` 存为 `hScheduler`；比对 `boot_id` 与账本 | `{ok, ledger_tail, guardian_pid, boot_id, uptime, protocol}` |
| `adopt_job` | 调度器 | `attempt_id`, `job_handle`(数值), `job_token` | `OpenProcess(PROCESS_DUP_HANDLE, scheduler_pid)` → `DuplicateHandle` 到自身 → 账本 `adopt_job{token, adopted_at, job_limit_flags}` → fsync | `{ok, adopted:true, evidence_seq}` |
| `attach_child` | 调度器 | `attempt_id`, `pid`, `creation_time` | 记录直系子进程身份；并入 `known_set` | `{ok}` |
| `snapshot_processes` | 调度器 | `attempt_id`, `pids:[{pid, creation_time}]` | 合并进该 attempt 的 `known_set`（见 §8.3），账本 `process_snapshot`（仅在集合变化时写） | `{ok, known_count}` |
| `release_job` | 调度器 | `attempt_id`, `report` | 校验 `ActiveProcesses==0` 且 `known_set` 全部确认；写 `cleanup_complete{by:"scheduler"}`；关副本 | `{ok, evidence_seq}` |
| `readopt_job` | 调度器（守护者重启后） | `attempt_id`, `job_handle`, `job_token` | 同 `adopt_job`，另写 `guardian_readopt` 记录（说明证据链发生过中断） | `{ok, evidence_seq}` |
| `query_job` | 调度器（恢复期/守护者丢失后） | `attempt_id` | 返回 `ActiveProcesses`、`known_set` 逐项存活情况、副本是否仍被持有 | `{ok, active, known:[…], held}` |
| `cleanup_status` | 调度器 | — | 各 attempt 的清理状态与最近一次读数 | `{ok, jobs:[…]}` |
| `heartbeat` | 调度器 | `epoch`, `at` | 仅记录（**判活只靠进程句柄**，心跳不参与生死判定） | `{ok}` |
| `shutdown` | 调度器（正常退出） | `epoch` | 若仍有 `ActiveProcesses>0` 的 Job 则拒绝 | `{ok}` / `{refused, jobs:[…]}` |

超时：单条命令 5s；失败/断连 → 调度器 fail closed（该次创建直接失败，绝不"先跑再说"）。

### 8.2 判活与命名管道等待机制（D4-D / R6：改为 overlapped I/O）

> **上一版是错的**：上一版写"`PeekNamedPipe` 每 1s 检查一次，以便 `hStopEvent` 能在 1s 内打断"。`PeekNamedPipe` 只能查询"当前有多少字节可读"，**无法中断已经进入阻塞状态的同步 `ReadFile`**；同理，同步 `ConnectNamedPipe` 一旦阻塞也没有可中断点。因此本版按 R6 的方案 A 改为 **overlapped I/O**（每个挂起操作都有自己的事件与 `CancelIoEx` 取消路径）。

**线程与句柄模型**

| 角色 | 内容 |
| --- | --- |
| 管道句柄 | `CreateNamedPipeW(..., PIPE_ACCESS_DUPLEX \| FILE_FLAG_OVERLAPPED, ...)`；所有 I/O 必须带 `OVERLAPPED` |
| 每个挂起操作 | 一个手动重置事件（`CreateEventW(NULL, TRUE, FALSE, NULL)`）：`hConnectEvent` / `hReadEvent` / `hWriteEvent` |
| 读线程 | 每连接 1 个：`ConnectNamedPipe` → 循环 `ReadFile`；只负责"收字节 + 拼帧 + 入队"，不做业务 |
| 主线程 | `WaitForMultipleObjects([hScheduler, hStopEvent], FALSE, 250ms)` + 消费命令队列 + 处理 `cleanup_retry` |
| 写 | 主线程在连接锁内做 overlapped `WriteFile` + 等 `hWriteEvent`（5s 超时） |

**停止语义（R6 要求逐项回答）**

| 问题 | 机制 |
| --- | --- |
| `ConnectNamedPipe` 阻塞时如何停止 | `ConnectNamedPipe(hPipe,&ov)` 返回 FALSE 且 `GetLastError()==ERROR_IO_PENDING(997)`；读线程用 `WaitForMultipleObjects([hConnectEvent, hStopEvent], 250ms)`；收到 stop ⇒ `CancelIoEx(hPipe,&ov)` ⇒ `GetOverlappedResult(...,TRUE)` 期望 FALSE + `ERROR_OPERATION_ABORTED(995)` |
| `ReadFile` 阻塞时如何停止 | 同上：`ReadFile` 返回 `ERROR_IO_PENDING` 后等 `[hReadEvent, hStopEvent]`；收到 stop ⇒ `CancelIoEx(hPipe,&ovRead)` ⇒ `GetOverlappedResult` 收尾；**不存在"靠 Peek 打断"的路径** |
| `hStopEvent` 如何保证关闭流程完成 | stop 顺序固定：`SetEvent(hStop)` → 对**每个**挂起操作 `CancelIoEx`（连接/读/写）→ `WaitForSingleObject(读线程, 1000ms)` → 成功则 `CloseHandle(hPipe)`；失败进入下一行的"degraded" |
| 读线程退出失败怎么办（fail closed） | 等待 1s 仍不退出 ⇒ 标记 `pipe_degraded=true`、账本写 `pipe_thread_stuck`、**停止接受任何新命令**、**保持所有 Job 句柄不关闭**（绝不能为了收线程而关句柄，那会触发内核杀树、丢掉取证能力）；同时 `degraded` 上报给调度器，调度器按"守护者不可用"处理（不接新 GPU 任务）。清理路径不依赖管道，仍可在主线程执行（见 §8.3） |
| 发送端只发半个帧头或半个 payload | 读线程维护**累积缓冲**：不足 4 字节则继续等下一批字节；读到长度 `L` 后校验 `1 ≤ L ≤ 65536`，非法 ⇒ 断连 + 事件 `protocol_violation`；不足 `4+L` 字节则继续累积。**不对尚未到达的字节发起"精确读取"**，因此不存在"永远等不到的那几个字节"把线程钉死 |
| 断连后如何重新监听 | `ReadFile` 完成且 `GetOverlappedResult` 返回 0 字节 / `ERROR_BROKEN_PIPE(109)` / `ERROR_PIPE_NOT_CONNECTED(233)` ⇒ 关闭连接与事件 → `DisconnectNamedPipe` → 重新 `CreateNamedPipeW` → 重新 `ConnectNamedPipe`；**断连不等于调度器死亡**（调度器重启/管道重置都会断连），判死只看 `hScheduler` signaled |

**管道参数**

```
CreateNamedPipeW(L"\\\\.\\pipe\\tela-gpu-custody-v1",
                 PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED,
                 PIPE_TYPE_BYTE|PIPE_READMODE_BYTE|PIPE_REJECT_REMOTE_CLIENTS,
                 1, 65536, 65536, 0, NULL)
```

- 读缓冲 8192B；单次 `ReadFile` 只提交一个缓冲，字节按到达顺序累积拼帧。
- 写失败 `ERROR_BROKEN_PIPE`/`ERROR_NO_DATA` ⇒ 关连接重听；写 5s 超时 ⇒ `CancelIoEx` + 关连接 + 事件 `write_timeout`。

**判活（唯一可信来源）**

- 守护者在 `hello` 时 `OpenProcess(SYNCHRONIZE, scheduler_pid)`，并**用 `GetProcessTimes` 记录 creation_time**；此后只认 `WaitForSingleObject(hScheduler)` 的 signaled。
- 若 `OpenProcess` 失败（权限/进程已消失）→ `hello` 失败，调度器按 fail closed 处理（不能接 GPU 任务）。
- 判活不看心跳、不看管道、不看磁盘时间戳。心跳只用于诊断：调度器每 5s 发一次；30s 无心跳 → 写 `scheduler_stalled` 事件（**不杀任务**）。

**关闭顺序（正常退出）**

```
调度器：停止接活 → 等当前任务确认结束 → 发 shutdown → 守护者确认无 ActiveProcesses>0 → 关管道
守护者：收到 shutdown 且无活动 Job → SetEvent(hStop) → CancelIoEx × N → 等读线程 ≤1s
        → 关连接/事件/所有 Job 副本 → fsync 账本 → 退出
异常：调度器直接退出 → 守护者靠 hScheduler signaled 触发 §8.3（与管道状态无关）
```

> 证据分级：overlapped I/O、`CancelIoEx`、`ERROR_OPERATION_ABORTED`、`FILE_FLAG_OVERLAPPED` 语义属【文档】；本组合（overlapped connect+read+write、取消、重听、线程卡死降级）**尚未在本机验证**（本轮只允许改文档）⇒【未验证】，由 T-D4-13/16/17/18/19 覆盖。


### 8.3 调度器死亡后的清理（D4-C / R5：身份分类不得一律记 gone）

**身份采集（`known_set`）**

| 时机 | 采集者 | 内容 |
| --- | --- | --- |
| 创建进程后立即 | 调度器 → `attach_child` | 直系子进程 `(pid, creation_time)` |
| 运行期间每 1s | 调度器（watchdog 顺带）→ `snapshot_processes` | `JobObjectBasicProcessIdList` 全量 PID + 每个 PID 的 `creation_time`（`OpenProcess(QUERY_LIMITED)`） |
| 发起终止前 | 调度器 | 同上一行（确保终止瞬间的集合被看到） |
| 守护者清理时 | 守护者自己 | 当前 `BasicProcessIdList`，与 `known_set` 合并 |

只有"集合变化"时才写账本（`process_snapshot`），避免每秒刷盘。

**逐项判定：`OpenProcess` 失败不得一律记 `gone`（R5）**

对 `known_set ∪ 当前 PID 列表` 的每个 `(pid, creation_time)`：

| 观察 | 判定 | 能否作为「该进程已退出」的证据 |
| --- | --- | --- |
| `OpenProcess` 返回 NULL，`GetLastError()==ERROR_INVALID_PARAMETER(87)` | `gone` | 能（该 PID 当前未分配给任何进程） |
| `OpenProcess` 返回 NULL，`GetLastError()==ERROR_ACCESS_DENIED(5)` | `unknown` | 不能（进程存在但打不开，身份无法确认） |
| `OpenProcess` 返回 NULL，其他错误码 | `unknown`（记 `error`） | 不能 |
| 打开成功，`GetProcessTimes` 失败 | `unknown`（记 `error`） | 不能 |
| 打开成功 + creation_time 相同 + `GetExitCodeProcess==STILL_ACTIVE` | `live` | 不能（需 `TerminateProcess` 后重判） |
| 打开成功 + creation_time **不同** | `pid_reused` | 能（原进程已不在，PID 被别的进程复用） |
| 打开成功 + creation_time 相同 + 退出码 `!= STILL_ACTIVE` | `gone`（附退出码） | 能 |

**硬规则**：`known_set` 中只要有一项为 `unknown`，就**不得**产出 `cleanup_complete`、**不得**作为 `E1` 使用 ⇒ 写 `cleanup_failed{reason:"unknown_identity", unknown:[{pid, creation_time, error}]}`，保留句柄重试（fail closed）。

**清理流程（守护者，调度器死亡后）**

```
1  对每个 adopted 且未 release 的 Job：
   a  TerminateJobObject(hJob, 1) → 记录 ret + GetLastError
   b  读当前 BasicProcessIdList（可能为空）
   c  known_set ∪ 当前列表，逐项按上表判定，得到
        items = [{pid, creation_time, role, result, exit, error}]
   d  对仍为 live 的项 TerminateProcess(h,1)，1s 后重新判定
   e  循环（≤ CLEANUP_DEADLINE=20s）直到：
        TerminateJobObject 返回 TRUE
        且 当前 PID 列表为空
        且 ActiveProcesses==0
        且 所有已知项 result ∈ {gone, pid_reused}
        且 unknown_count == 0
   f  退出码：直系子进程（若句柄仍在）读 GetExitCodeProcess；
        其余进程能读到就读，读不到如实记 exit:"gone|unknown"（不伪造数字）
   g  成功 ⇒ 账本 cleanup_complete{
        attempt_id, token, evidence:"guardian_observed",
        terminate_ok, active_after:0, items:[…], unknown_count:0,
        elapsed_s, guardian_pid, boot_id, prev_hash, hash
      } → fsync → CloseHandle(副本)
     失败 ⇒ 账本 cleanup_failed{
        reason, last_error, active_after:N, unknown_count:M, items:[…]
      }；**不关句柄**，每 30s 重试；重试成功再写 cleanup_complete
2  写 guardian_idle；继续服务新调度器
```

**覆盖边界（必须写明）**

- `known_set` 只能覆盖"被看到过"的进程。若某个孙进程在两次快照之间**创建又退出**，它可能从未出现在 `known_set` 里——但它退出后不可能仍在运行，而最终判据是「`ActiveProcesses==0` 且当前 PID 列表为空」，因此**存活覆盖是完整的**；`known_set` 用于"身份与退出证据"，不用于"存活穷举"。
- 1s 快照粒度意味着：一个存活时间 <1s 且**在清理时仍活**的进程不可能漏掉（它会在清理时的当前列表里被看到）。
- 若进程持续派生新子进程（活锁），20s deadline 到点即记 `cleanup_failed`，槽与 Job 保持占用，交给 `E2`（重启）路径（§8.6）。
- **权限边界**：若某个进程以更高权限运行，导致 `OpenProcess` 一律 `ERROR_ACCESS_DENIED`，该 attempt 会一直 `cleanup_failed(unknown_identity)` ⇒ 永远不能产出 `E1` ⇒ 只能靠 `E2` 恢复。这是**有意**的 fail closed（见 R-19）。

> 证据分级：`ERROR_INVALID_PARAMETER` 表示 PID 不存在、`ERROR_ACCESS_DENIED` 表示存在但拒绝访问，属【文档】；本机实际错误码分布【未验证】，由 T-D4-15 覆盖。

### 8.4 新调度器的恢复判定（R7：E1 只认守护者观测；R8：可靠启动纪元）

**E1 只允许 `guardian_observed`**

| 证据 | 产生者 | 能否解锁 `BLOCKED` | 内容 |
| --- | --- | --- | --- |
| `E1 ledger_cleanup_complete` | **只能是守护者**（`guardian_observed`） | 能 | 终止返回值、逐 PID 身份分类、`ActiveProcesses==0`、`unknown_count==0`、哈希链 |
| `E2 boot_reset` | 调度器启动时自动比对 | 能（仅当"可证明重启"） | 见下节 |
| `scheduler_observed` | 调度器自己 | **不能**（仅审计记录，不是 E1） | 见 §8.5：调度器自查后只能进 `VERIFY_PENDING`，等守护者独立复核 |

**R8：`boot_epoch` 不能用「UTC − GetTickCount64」**

上一版的算法受系统时间调整影响：把时钟往前/后拨，都会让"算出来的开机时刻"变化，从而**在没有重启的情况下误判 `E2`**——那等于用一次改时间就解锁了 `BLOCKED`，是安全漏洞。本版改为**启动纪元（boot identity）**，分两层：

| 层 | 方案 | 判据 | 证据级别 |
| --- | --- | --- | --- |
| 主 | `NtQuerySystemInformation(SystemBootEnvironmentInformation=0x5A)` → `SYSTEM_BOOT_ENVIRONMENT_INFORMATION{BootIdentifier: GUID, FirmwareType, BootFlags}` | `BootIdentifier` 与账本记录**不相等** ⇒ 重启过；相等 ⇒ 同一次启动 | 【未验证：该结构属 WDK/内部文档，本机未实测】 |
| 备 | `GetTickCount64()` 单调性 | 账本记录最后 `uptime`（秒）；当前 `uptime` **小于** `last_uptime − 60s` ⇒ 可证明重启过（单调计数只能归零） | 【文档：GetTickCount64 自启动起单调递增，含睡眠时间】 |

**硬规则**

1. **绝不使用墙钟（UTC）做判定**：无论系统时间被前调还是后调，都**不得**触发 `E2`（T-D4-23）。
2. 主层不可用且备层无法证明重启（当前 `uptime ≥ last_uptime`）⇒ **`E2` 不可用**，保持 `BLOCKED`（T-D4-25）。
3. 休眠/唤醒：`BootIdentifier` 不变、`uptime` 继续累加 ⇒ **不是重启**，不解锁（T-D4-24 / W14）。
4. 快速启动（Fast Startup）：新 `BootIdentifier` ⇒ 判为重启；但必须由 W13 实测确认"快速启动后旧进程确实不存在"，否则把快速启动从 `E2` 适用范围剔除（宁可更保守）。
5. `BootIdentifier` 读取失败（NTSTATUS 非 0）⇒ 只走备层；两层都不可用 ⇒ `BLOCKED`，并把 `boot_identity_unavailable` 写进 `blocked_reason`。

**判定流程**

```
启动 → 单实例互斥 → 读账本（哈希链）→ 计算当前 boot_identity（主层→备层）
→ 对 DB 中 state ∈ {starting, running, terminating} 的每条记录：
   E1：账本 cleanup_complete[attempt_id].token == attempts.guardian_token
        且 evidence == "guardian_observed" 且 哈希链完整
        且 逐项复核仍成立（pid+creation_time 不再存活 / unknown_count==0）
        → interrupted(recovery_evidence="ledger_cleanup_complete")
   否则若 E2 可用 且 boot_identity 与账本最后纪元明确不同
        → interrupted(recovery_evidence="boot_reset")
   否则若 守护者存活 且 query_job 显示 ActiveProcesses==0 且 known_set 全灭 且 unknown_count==0
        → 要求守护者补写 guardian_observed cleanup_complete（≤5s）→ 同 E1
   否则若 守护者存活 且 ActiveProcesses>0
        → RECOVERING：要求守护者终止并确认（≤25s）→ 成功则 E1；失败 → BLOCKED
   否则
        → BLOCKED（reason 写明缺哪类证据：E1 缺失 / E2 不可用 / 有 unknown）
```

- 全部活动记录拿到证据后才置 `NORMAL`。
- 恢复状态新增 `VERIFY_PENDING`（R7）：调度器已自查清理、等守护者独立复核；此状态**等同不允许接活**（`gpu_tasks_enabled=false`），但不算终态 `BLOCKED`（有明确的自动出口：守护者复核通过）。

### 8.5 守护者单独崩溃（D4-A / R7：自查不等于证据）

**检测**（调度器侧）：`hello` 时 `OpenProcess(SYNCHRONIZE, guardian_pid)`；每 1s `WaitForSingleObject(hGuardian, 0)`；命令写失败/超时（5s）算疑似。**只有进程句柄 signaled 才判死亡**，管道断开不算。

| 情况 | 处置 |
| --- | --- |
| 空闲时守护者死 | `guardian_lost=true` → 拒绝新 GPU 任务 → 重启守护者 + `hello` → 成功则恢复；失败则保持拒绝 |
| 有任务运行，重启守护者成功（≤10s） | 对新守护者 `readopt_job`（重新 `DuplicateHandle`）+ 重新 `attach_child` + 立即 `snapshot_processes`；成功 ⇒ 账本 `guardian_readopt`，`guardian_lost=false`，**恢复接活**（证据链连续） |
| 有任务运行，重启守护者失败（>10s） | `guardian_lost=true` → 拒绝新 GPU 任务 → 调度器**自己**确认式终止（它仍持 Job 句柄）→ 账本写 `cleanup_complete{by:"scheduler_self", evidence:"scheduler_observed"}`（**审计，不是 E1**）→ 任务 `failed(guardian_lost)` → 状态进 **`VERIFY_PENDING`**：**保持该 Job 句柄不关**，等新守护者 `readopt_job` 并独立复核；复核通过 ⇒ 守护者写 `guardian_observed cleanup_complete` ⇒ 才允许 `NORMAL` 与关闭句柄 |
| 调度器在处置/等待复核期间也崩溃 | 没有 `guardian_observed` ⇒ 下次启动 **`BLOCKED`**，只能靠 `E2` |

**Job 句柄关闭顺序（R7 第 7 条，必须按此实现）**

```
调度器自查终止成功
  → 不关 hJob（保留在 pending_readopt 集合里）
  → 账本写 scheduler_observed（审计）
  → 状态 VERIFY_PENDING（不接活）
  → 新守护者 readopt_job(hJob)
  → 守护者独立复核：ActiveProcesses==0 + known_set 逐项 gone/pid_reused + unknown==0
  → 守护者写 guardian_observed cleanup_complete
  → 这时才允许：调度器关 hJob、清 pending_readopt、recovery_state=NORMAL
若复核失败或守护者再也起不来 → 句柄不关、状态保持 VERIFY_PENDING/BLOCKED，等 E2
```

**为什么要 `readopt_job`**：守护者重启后没有任何旧 Job 句柄（内核对象随旧守护者退出而关闭）。只有调度器仍持有句柄时才能重新 `DuplicateHandle`。若调度器也已死，句柄全部消失 → 内核按 `KILL_ON_JOB_CLOSE` 清理【实测：最后句柄关闭才触发】→ 但**无证据** ⇒ `BLOCKED`。

**为什么 `scheduler_observed` 不能当 E1**：调度器既是执行者又是见证人。它可以在"自己认为已清理"时出错或崩溃在半途，而没有第二个进程能证明它当时看到的是真的。因此自查记录只作审计，必须由新守护者**独立**核对同一份 `known_set` 与 Job 状态后，才产生 `E1`。

### 8.6 取消无证据的人工强制恢复（D4-B）

**删除**上一版的 `--recovery-ack`：不存在"操作员声明成功即放行"的路径。

**允许的命令行（均只读）**：`--doctor`（打印账本尾、token、`cleanup_complete` 情况、`known_set` 逐项判定、`boot_identity` 与 `uptime`、`guardian_lost`、`BLOCKED` 原因）、`--probe`（只读重跑 §5.3 探测）。

**`BLOCKED` 的出口只有两个**

1. `E1`：**守护者**完成清理并写 `guardian_observed cleanup_complete`（含 `VERIFY_PENDING` 的独立复核）。
2. `E2`：可证明的启动纪元变化（重启）——主层 `BootIdentifier` 不同，或备层 `uptime` 明确回落。

**明确禁止**：命令行/环境变量声明已清理；删账本；改 `scheduler.db`；删 WAL；`taskkill` 残留后自动放行；以"时间过去很久"为依据。账本缺失或哈希链断裂 ⇒ `BLOCKED`（"没有记录"≠"没有进程"）。

**`scheduler_observed` 不是出口**：它只进审计，永远不能单独把 `BLOCKED` 变成 `NORMAL`（R7）。

**`VERIFY_PENDING` 也不是出口**：它只是"等守护者复核"的中间态，期间不接活；演不下去就转 `BLOCKED`。

**代价（如实写进 UI 与 README）**：某些崩溃窗口可能要求重启机器才能继续跑 GPU 任务；权限更高的残留进程可能让 `E1` 永远不可得，只能靠重启。这是用可用性换"不误放行"。

### 8.7 恢复场景矩阵

| 崩溃/异常点 | 守护者 | 账本 | 新调度器结论 |
| --- | --- | --- | --- |
| 创建 Job 后、adopt 前 | 活/死 | 无 adopt 记录 | 无进程 ⇒ 标 `interrupted(custody_not_adopted)`，`NORMAL` |
| adopt 后、创建进程前 | 活 | adopt 有、无 child | `query_job`：`ActiveProcesses==0`、`known_set` 空 ⇒ `guardian_observed cleanup_complete(empty_job)` ⇒ `NORMAL` |
| 运行中（正常渲染） | 活 | adopt + child + snapshots | 守护者终止并逐项确认（无 unknown）⇒ `E1` ⇒ `NORMAL` |
| `TERMINATING` 中 | 活 | adopt + child + 终止重试 | 守护者继续终止并确认 ⇒ `E1` ⇒ `NORMAL`（不猜 `cancelled`） |
| 运行中，守护者先死，调度器成功自查终止 | 死 | 只有 `scheduler_observed` | **`VERIFY_PENDING`**：不接活；新守护者复核通过后才 `NORMAL`；复核不了 ⇒ `BLOCKED` |
| 运行中，守护者先死，调度器在自查/等待期再崩 | 死 | 无 `guardian_observed` | **`BLOCKED`**，只能等 `E2` |
| 任意点，两者都死 | 死 | 无 | **`BLOCKED`**；只能等 `E2` |
| 任意点 | 死 | `guardian_observed cleanup_complete` 存在 | 校验哈希链 + 逐项复核 ⇒ `NORMAL` |
| 账本损坏/截断/缺失 | 任意 | 哈希链断或无文件 | **`BLOCKED`** |
| 机器重启 / 快速启动 | 任意 | `BootIdentifier` 不同 | `E2` ⇒ 各活动记录 `interrupted(boot_reset)` ⇒ `NORMAL`（快速启动待 W13 确认） |
| 休眠唤醒 | 任意 | `BootIdentifier` 相同、`uptime` 继续 | **不成立** ⇒ 保持原状态 |
| 系统时间被前调/后调（未重启） | 任意 | 刻意不使用墙钟 | **不触发 `E2`** ⇒ 保持原状态（T-D4-23） |
| `BootIdentifier` 不可读且 `uptime` 无法证明重启 | 任意 | E2 不可用 | **`BLOCKED`**，`blocked_reason="boot_identity_unavailable"` |


## 9. serve 生命周期（含 D5 端口归属）

### 9.1 `serve_start`

```
1  检查 custody_mode；BLOCKED/unsupported ⇒ 拒绝
2  whitelist 校验 argv（--checkpoint/--quant/--lora/--vram-budget/--listen 127.0.0.1:<port>）
3  port_is_listening(127.0.0.1, port) 已有监听者 ⇒ 拒绝（不接管他人 serve）
4  JobList 创建 serve 进程（持槽：state=running，仍在 _running 上）
5  轮询 /health（ready==true 且 status=="ok"），deadline 180s（可配，最小 5s）
   期间子进程退出 ⇒ 确认式终止 → failed
6  端口归属校验（D5，§9.3）：
    a 列出该端口的全部监听记录（IPv4 + IPv6，含 127.0.0.1 / ::1 / 0.0.0.0 / ::）
    b 每个监听 PID：OpenProcess(QUERY_LIMITED|SYNCHRONIZE) 一次，用**同一句柄**做
       GetProcessTimes + IsProcessInJob(pid, hJob)
    c 要求：所有监听者都在本 Job 内，且每个 PID 的 creation_time 记录入库
    d 记录 serve_port_pid / serve_port_pid_creation / serve_port_addrs
7  仅当 5 + 6 全部通过 ⇒ `_serve_owner=att`、生成 session id、释放推理槽、写事件 serve_owner_ready
8  watchdog 每 5s 复查 §9.3 三项（PID、creation_time、Job 归属）
```

### 9.2 `serve_stop`（FIFO 控制任务，保留既有裁定）

- 提交内部 `CONTROL` 任务入同一队列，返回 `202 + attempt_id`。
- 排在所有前序 GPU 任务之后，后续任务也排在它之后（FIFO 语义不变）。
- 执行时先做确认式终止（§7.2 的三项 + `TerminateJobObject` 返回值），**确认成功后才清 owner/session**；失败则进 `terminating`，owner 保留，槽不释放。

### 9.3 端口归属检查细则（D5）

- **枚举**：`GetExtendedTcpTable(TCP_TABLE_OWNER_PID_LISTENER, AF_INET)` 与 `AF_INET6` 各一次；只取 `dwLocalPort == port` 的行。
- **地址判定**：允许 `127.0.0.1`；出现 `0.0.0.0` 或 `::` 通配监听时，**只有**当该监听者也在本 Job 内才允许（否则视为冲突）。
- **归属判定**：`IsProcessInJob(hProc, hJob)` 必须 TRUE；同时记录 `(pid, creation_time)`。
- **PID 复用防护**：复查时若同一 PID 的 creation_time 变了 ⇒ 视为不同进程 ⇒ 归属失败。
- **不符时**：
  - 若尚未成为 owner ⇒ 不设 owner；对已启动的 serve 进程做确认式终止；任务 `failed`；事件 `serve_port_owner_mismatch`。
  - 若已是 owner ⇒ **关闭推理入口**（`serve_infer_preconditions()` 返回 false）、写审计事件、**保留现场不自动杀**、`serve_owner` 继续存在但标记 `unhealthy`。
  - 任何时候都不允许 `render` 绕过调度器直连 GPU。
- **能力边界（必须明说）**：`IsProcessInJob` 只能证明"该端口属主属于本 Job"，**不能**证明它就是预期的那个服务进程，也**不能**防止同一 Job 内的其他进程抢占端口。

---

## 10. API 对外行为（D6）

### 10.1 广告面 / 受理面

```python
_OPERATION_CHANNEL = {          # 受理面：内部映射，保留 serve_infer 以给出精确拒绝
    "render": ExecChannel.CLI,
    "serve_start": ExecChannel.SERVE_PROCESS,
    "serve_infer": ExecChannel.HTTP,
    "serve_stop": ExecChannel.CONTROL,
}
IMPLEMENTED_OPERATIONS = ("render", "serve_start", "serve_stop")   # 广告面
```

- `supported_operations()` 返回 `IMPLEMENTED_OPERATIONS`。
- `/api/operations` → `{"operations": ["render","serve_start","serve_stop"], "unavailable": {"serve_infer": "HTTP transport not implemented"}}`。
- 提交 `serve_infer` → `ok=false`，`error="serve_infer HTTP transport not implemented; operation unavailable"`（**不是**"未知操作"）。
- `/api/state` 增字段：`custody_mode`、`custody_probe{ok, api, error, negative_control, handle_list:[w,nul]}`、`recovery_state`、`recovery_evidence`、`evidence_quality`、`guardian_lost`、`blocked_reason`、`gpu_tasks_enabled`、`guardian{connected,pid,ledger_tail,boot_id,degraded}`、`pending_readopt`（R7：仍保留 Job 句柄等复核的 attempt 列表）、`serve_owner.unhealthy`。

### 10.2 任务状态可见性

- `/api/tasks/<id>` 在 `terminating` 时返回：`state="terminating"`、`termination{started_at, deadline_at, last_report}`、`slot_held=true`。
- 新增只读 `GET /api/custody` → 返回证据位（`spawn_ok`/`membership_at_creation_ok`/`control_verified`/`guardian_token`）、`known_set` 计数、账本尾号与哈希链状态、`boot_epoch`，供 C师 审查与诊断。

---

## 11. SQLite 兼容迁移

```python
SCHEMA_VERSION = 2
def migrate(conn):
    v = conn.execute("PRAGMA user_version").fetchone()[0]
    if v > SCHEMA_VERSION: raise RuntimeError("database from a newer version")
    if v < 1:   # 第一轮：terminating 四列
        for col, ddl in [...]: add_column_if_missing(conn, "attempts", col, ddl)
    if v < 2:   # 第二轮：证据位 + guardian_token/epoch + 恢复证据
        for col, ddl in [...]: add_column_if_missing(conn, "attempts", col, ddl)
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
```

第二轮新增列：

```sql
ALTER TABLE attempts ADD COLUMN guardian_epoch TEXT NOT NULL DEFAULT '';      -- 账本关联的守护者纪元
ALTER TABLE attempts ADD COLUMN evidence_quality TEXT NOT NULL DEFAULT '';    -- guardian_observed / boot_reset（scheduler_observed 只进审计）
ALTER TABLE attempts ADD COLUMN recovery_evidence TEXT NOT NULL DEFAULT '';   -- ledger_cleanup_complete / boot_reset
ALTER TABLE attempts ADD COLUMN known_set_json TEXT NOT NULL DEFAULT '';      -- 运行期快照留档（只读诊断用）
ALTER TABLE attempts ADD COLUMN boot_id TEXT NOT NULL DEFAULT '';             -- R8：启动纪元标识（账本同源）
ALTER TABLE attempts ADD COLUMN pending_readopt INTEGER NOT NULL DEFAULT 0;   -- R7：句柄保留、等守护者独立复核
```

`pending_readopt=1` 的记录必须在**守护者写 `guardian_observed cleanup_complete` 之后**才允许清零并关闭 Job 句柄（§8.5）；进程重启后发现 `pending_readopt=1` 且无 `E1` ⇒ `BLOCKED`。

- `add_column_if_missing` 用 `PRAGMA table_info(attempts)` 判重（可重复执行）。
- 迁移在**单事务**内完成；任一步失败 ⇒ 回滚 + 拒绝启动（`RuntimeError`，退出码非 0），不带着半迁移库运行。
- 旧库（`user_version=0`）升级后，历史记录的 `membership_at_creation_ok` 为空串（未知），不影响历史查询。
- 账本文件 `ui/scheduler/custody_ledger.jsonl` 是**运行时文件**，加入 `.gitignore`，不提交；记账本尾号同时存 `custody_ledger.seq`（原子替换写）。
- 账本记录类型（顺序即语义，缺一条即视为不完整）：`adopt_job` → `spawn_intent` → `spawn_result` → `process_snapshot`（变更时）→ `cleanup_complete` / `cleanup_failed`；`guardian_readopt` 表示证据链中断后重建（§8.5）。`spawn_intent` 必须 fsync 在 `CreateProcessW` 之前，这是窗口 C/D 判定的唯一依据（F-23）。

---

## 12. 失败关闭规则（总表）

| # | 条件 | 动作 |
| --- | --- | --- |
| F-01 | `custody_mode != "joblist"` | 拒绝全部 GPU 任务（不入队、不建进程），`/health` 可用 |
| F-02 | 属性列表/属性任一调用失败（含真实句柄探测失败） | 本次创建失败，`CustodyError`，任务 `failed` |
| F-03 | `LimitFlags != 0x2000` | 拒绝启动该 Job |
| F-04 | `CreateProcessW` 失败 | 清理句柄，任务 `failed`，无残留 |
| F-05 | 守护者 `adopt_job` 失败/超时 | 本次创建失败（**不创建进程**） |
| F-06 | 正常退出三项确认不全 | 进 `terminating`，不判 success |
| F-07 | 终止确认失败 | 槽不释放，任务 `failed(termination unconfirmed)`，事件 `slot_held` |
| F-08 | `recovery_state != NORMAL` | 拒绝 GPU 任务（`RECOVERING` 拒绝并等待；`BLOCKED` 持久拒绝） |
| F-09 | 账本缺失/哈希链断/被删改 | `BLOCKED`（**"无记录"不等于"无进程"**） |
| F-10 | 端口归属不符且已 owner | 关闭推理入口，保留现场，审计事件 |
| F-11 | 端口归属不符且未 owner | 不设 owner，终止本次 serve，任务 `failed` |
| F-12 | `serve_infer` 提交 | 拒绝，明确原因，不建进程 |
| F-13 | 调度器不可达（旧五服务侧） | `client.py` 抛 `SchedulerUnavailable`，绝不直连 Tela |
| F-14 | `guardian_lost=true` | 不接新 GPU 任务；已有任务按 §8.5 处置；直到 `readopt_job` 成功 |
| F-15 | 守护者未恢复且调度器再次崩溃 | 下次启动 `BLOCKED`（无第二见证人） |
| F-16 | 人为删账本/改 DB/`taskkill` 后试图继续 | 不解除 `BLOCKED`；只有 `E1`/`E2` 能解除 |
| F-17 | `known_set` 中存在 `unknown`（拒绝访问 / `GetProcessTimes` 失败 / 其他错误） | 不得产出 `cleanup_complete`；`cleanup_failed(unknown_identity)`；保持 `BLOCKED`/`VERIFY_PENDING` |
| F-18 | 只有 `scheduler_observed` 记录 | 不解锁；进 `VERIFY_PENDING`；必须等守护者独立复核 |
| F-19 | `VERIFY_PENDING` 期间守护者无法复核 | 转 `BLOCKED`；**不关闭**待复核的 Job 句柄 |
| F-20 | `BootIdentifier` 不可读且 `uptime` 无法证明重启 | `E2` 不可用；保持 `BLOCKED`（`boot_identity_unavailable`） |
| F-21 | 墙钟被调整（前调/后调） | 不影响 `E2` 判定；不得因改时间解锁 |
| F-22 | Guardian 未 ACK（超时/失败/协议不符） | **不写 `spawn_intent`、不调用 `CreateProcessW`**；任务 `failed(custody_no_ack)`；Guardian 关空 Job |
| F-23 | `spawn_intent` 未在 `CreateProcessW` 之前 fsync 成功 | 本次创建失败（不得先创建后记账）；该顺序是窗口 C/D 判定的唯一依据 |
| F-24 | 创建后核验（PID/creation_time/`IsProcessInJob`/`ActiveProcesses`）任一项失败 | 确认式终止 + 任务 `failed`；**不得进入 RUNNING**；不得重试为挂起/Popen 路径 |

---

## 13. 必答问题（重述结论）

**Q1 是否已解决"调度器崩溃后旧进程树无法确认"？**
设计层面：是。证据链只能由守护者产生（`cleanup_complete` 含 `TerminateJobObject` 返回值、逐 PID 四分类身份判定且 `unknown_count==0`、`ActiveProcesses==0`、哈希链）；新调度器必须凭 `E1`（或 `E2` 重启证据）才恢复调度，`scheduler_observed` 不算证据，无证据即 `BLOCKED`。
**但现在不能宣称已解决**：本轮是设计，护栏代码与实机验证都还没做；仓库当前仍是有缺陷的版本。

**Q2 守护进程也崩了怎么保证不误放行？**
分两种（§8.5）：① **只崩守护者、调度器还活** → 调度器 10s 内重启守护者并 `readopt_job`（重新 `DuplicateHandle` + 重新 `attach_child` + 立即快照），成功则证据链连续、继续接活；失败则调度器就地确认式终止，但只能写 `scheduler_observed`（**不是 `E1`**）⇒ 进 `VERIFY_PENDING`、**保留 Job 句柄**、不接新任务，等新守护者独立复核后才 `NORMAL`。② **两者都崩** → 句柄全部关闭，内核按 `KILL_ON_JOB_CLOSE` 杀树【实测：最后一个句柄关闭才触发】，但**没有观测证据** ⇒ `BLOCKED`，没有任何命令行/改库/删账本能解锁；只有可证明的启动纪元变化（重启，`E2`）或守护者补写 `guardian_observed` 证据（`E1`）能解除。

**Q3 是否还有生产路径绕过 JobList？**
没有。生产创建只有 §5.1 一条；`suspended_assign`、`Popen` 两条仅测试可用，且 `T-R3-8` 做源码级断言（生产文件不得出现 `CREATE_SUSPENDED`/`AssignProcessToJobObject`/`ResumeThread`）。JobList 不可用时拒绝任务而不是换路。

**Q4 是否存在未确认退出就释放槽的路径？**
没有。`_release_slot()` 是唯一释放入口，要求 `exit_confirmed`；五条路径（正常退出/取消/超时/serve_stop/恢复）全部走它；`terminating` 期间槽显式保留；失败则 `failed(termination unconfirmed)` + 事件 `slot_held`。

---

## 14. 测试矩阵（保留原有全部；新增 59 项）

### 14.1 保留（不得删除、不得弱化）

`sim_tests` 10 项、`sim_tests_extra` 2 项、`windows_realtime_validation` 5 项、`revision_tests` 16 项。

其中 **T-R3-1**（挂起→入 Job→恢复）在第二轮要改写为「JobList 创建即入 Job」的等价断言：断言 `spawn 后 ActiveProcesses>=1` 且**从未调用** `AssignProcessToJobObject`、`ResumeThread` 调用次数为 0。**改写不是删除**，并在测试名里标 `[rewritten for JobList]`。

### 14.2 新增

| 编号 | 对应要求 | 断言 |
| --- | --- | --- |
| T-D2-1 | 探测成功（真实句柄） | 属性列表 + `JOB_LIST`（真实 Job 句柄）+ `HANDLE_LIST`（**真实管道写端 + 真实 NUL 句柄，2 元素**）全成功 ⇒ `custody_mode="joblist"`、`probe_ok=true`；探测后四个句柄 + 属性列表全部已释放（`GetHandleInformation` 失败/`INVALID` 双证） |
| T-D2-2 | 探测失败 | monkeypatch `UpdateProcThreadAttribute(JOB_LIST)` 返回 FALSE ⇒ `unsupported`、`submit` 拒绝 GPU 任务、无进程创建、探测句柄无泄漏 |
| T-D2-3 | 探测不得用假句柄 | 静态/行为断言：探测实现里 `HANDLE_LIST` 的 `lpValue` 指向真实 `CreatePipe` 写端**和真实 `CreateFileW("NUL")` 句柄**；不得出现空数组、单元素数组或伪造常量 |
| T-D2-4 | 生产重做检查 | monkeypatch 生产路径的属性调用失败 ⇒ 该任务 `failed`，且**不是**用 `probe_ok` 放行 |
| T-D2-5 | **R4** 探测与生产句柄列表逐位一致 | 对比探测与生产两处的 `HANDLE_LIST`：元素个数（2）、顺序（写端在前、NUL 在后）、`cbSize = 2*sizeof(HANDLE)`、两个句柄的 `HANDLE_FLAG_INHERIT` 均为 1；`JOB_LIST` 均为 1 个真实 Job 句柄；除命令行外其余属性/标志位完全相同 |
| T-R3-4 | 创建即入 Job | `CreateProcessW` 返回后 `ActiveProcesses>=1`、`BasicProcessIdList` 含该 pid、`AssignProcessToJobObject` 调用计数 == 0 |
| T-R3-5 | HandleList 限制继承 | 未列入的可继承句柄在子进程内不可用；列出的可用 |
| T-R3-6 | breakaway 不可逃逸 | 孙进程请求 `CREATE_BREAKAWAY_FROM_JOB` 后仍在 Job 内，`TerminateJobObject` 后不存活；Job `LimitFlags==0x2000` |
| T-R3-7 | stdin/stdout/stderr | 子进程读到 stdin 立即 EOF；stdout/stderr 都能被父进程收到 |
| T-R3-8 | 生产无降级路径 | 源码扫描：`gpuscheduler.py`/`jobobject.py` 生产分支无 `CREATE_SUSPENDED`/`AssignProcessToJobObject`/`ResumeThread` |
| T-R3-9 | 日志不永久阻塞 | 子进程把管道写端传给孙进程后退出 ⇒ 父进程在 grace 内打破阻塞，事件 `log_drain_forced`，任务仍能完成确认 |
| T-D1-1 | 正常退出三项确认 | 三项读数全部写入报告；人为让 `ActiveProcesses` 非 0 ⇒ 不判 success |
| T-D1-2 | 孙进程残留不判 SUCCESS | 直系子进程 rc=0 但孙进程在写文件 ⇒ `terminating`→确认→`failed`，输出标记不可信 |
| T-D1-3 | 不得提前关 Job 句柄 | 确认完成前 `hJob` 仍可查询（注入断言） |
| T-D3-1..4 | 由 T-R3-5/T-R3-7/T-R3-9 覆盖 | — |
| T-D4-1 | 守护者 adopt 后持有副本 | 关闭调度器侧句柄（模拟崩溃前）树仍活；守护者终止后树死、证据写入 |
| T-D4-2 | 崩溃 → 证据 → 恢复 | 强杀调度器 ⇒ 守护者清理并写 `cleanup_complete` ⇒ 新调度器 `NORMAL` + `interrupted(ledger_cleanup_complete)` |
| T-D4-3 | 双崩溃 → `BLOCKED` | 同时强杀调度器与守护者 ⇒ 账本无证据 ⇒ `BLOCKED`、`submit` 拒绝、无进程创建 |
| T-D4-4 | 账本哈希链断裂 | 篡改一行 ⇒ `BLOCKED` |
| T-D4-5 | PID 复用防护 | 伪造 `(pid, creation_time)` 不匹配 ⇒ 不认证据 |
| T-D4-6 | 清理完成后才恢复 | 守护者清理耗时 2s：期间提交 GPU 任务被拒；证据落盘后才 `NORMAL` |
| T-D4-7 | **D4-A** 守护者单独崩溃（空闲） | 杀守护者：`guardian_lost=true`、新任务被拒；重启守护者 + `hello` 成功 ⇒ 恢复接活，账本有 `guardian_restarted` |
| T-D4-8 | **D4-A** 守护者单独崩溃（运行中）且 `readopt` 成功 | 任务继续跑完并正常确认；账本有 `guardian_readopt`；`evidence_quality` 仍为 `guardian_observed` |
| T-D4-9 | **D4-A/R7** 守护者单独崩溃且重启失败 | 调度器就地确认式终止 ⇒ 账本只有 `scheduler_observed`（审计） ⇒ 状态 `VERIFY_PENDING`、`hJob` 保留、新任务被拒；守护者恢复并独立复核后才 `NORMAL` |
| T-D4-10 | **D4-B** 无人工强制恢复 | 源码/CLI 断言：不存在 `--recovery-ack`；删账本、改 DB、`taskkill` 残留后 `recovery_state` 仍 `BLOCKED`；只有 `E1`/`E2` 能转 `NORMAL` |
| T-D4-11 | **D4-C** 孙进程身份完整 | 假进程树：父 + 2 个孙（不同 creation_time）⇒ `known_set` 覆盖全部；清理报告逐项 `result`；`exit` 为 `gone/unknown` 时不伪造数字 |
| T-D4-12 | **D4-C** 快照节奏 | 运行 3s 内 `snapshot_processes` ≥3 次；集合变化才写账本 |
| T-D4-13 | **D4-D** 管道机制 | 断连（杀掉管道对端但进程仍活）不触发清理；进程句柄 signaled 才触发；`shutdown` 拒绝在 `ActiveProcesses>0` 时通过 |
| T-D4-14 | **D4-B/E2** 重启纪元 | 注入 `boot_identity` 变化 ⇒ 自动 `interrupted(boot_reset)` + `NORMAL`；注入"仅休眠"（`BootIdentifier` 不变、`uptime` 继续）⇒ **不**解锁 |
| T-D4-15 | **R5** OpenProcess 四分类 | 注入四种返回：`ERROR_INVALID_PARAMETER` ⇒ `gone`；`ERROR_ACCESS_DENIED` ⇒ `unknown`；creation_time 不同 ⇒ `pid_reused`；`GetProcessTimes` 失败 ⇒ `unknown`；并断言 `unknown_count>0` 时**不产出** `cleanup_complete` |
| T-D4-16 | **R5** unknown 即 fail closed | 一个 attempt 中混入 1 个 `unknown` ⇒ 账本只有 `cleanup_failed(unknown_identity)`；`E1` 不可用；保持 `BLOCKED`/`VERIFY_PENDING` |
| T-D4-17 | **R6** 连接阻塞可停止 | 未连接时发 stop ⇒ `ConnectNamedPipe` 的 `CancelIoEx` 生效，读线程 1s 内退出，`GetOverlappedResult` 得到 `ERROR_OPERATION_ABORTED` |
| T-D4-18 | **R6** 读阻塞可停止 | 连接后对端不发数据即发 stop ⇒ 读线程 1s 内退出；**断言实现中没有"靠 Peek 打断阻塞读"的代码路径**（源码扫描 `PeekNamedPipe` 不得用于取消） |
| T-D4-19 | **R6** 半帧与重听 | 对端只发 2 字节帧头后静默 ⇒ 守护者不崩、不越界、等到完整帧；只发半个 payload 后断开 ⇒ 丢弃该帧、重新监听、不产生半条命令 |
| T-D4-20 | **R6** 读线程卡死 fail closed | 注入"线程不退出" ⇒ `degraded=true`、账本 `pipe_thread_stuck`、**Job 句柄不被关闭**、调度器不再接活；守护者主线程仍能完成崩溃清理 |
| T-D4-21 | **R7** scheduler_observed 不解锁 | 只有 `scheduler_observed` 的账本 ⇒ 新调度器 `VERIFY_PENDING`（不是 `NORMAL`）；`submit` 拒绝；`gpu_tasks_enabled=false` |
| T-D4-22 | **R7** 保留句柄直到复核 | 自查终止后 `hJob` 仍可查询（`ActiveProcesses` 可读）；新守护者 `readopt_job` 成功并写 `guardian_observed` 后，`hJob` 才被关闭（断言语柄有效性时间点） |
| T-D4-23 | **R8** 改时间不触发 E2 | 注入系统时间前调 1 小时 / 后调 1 小时（模拟 `GetSystemTime` 跳变）⇒ `boot_identity` 与 `uptime` 都不变 ⇒ **不**解锁，保持原状态 |
| T-D4-24 | **R8** 休眠不触发 E2 | 注入 `BootIdentifier` 相同 + `uptime` 增长 ⇒ 不触发；`BLOCKED` 不被误解除 |
| T-D4-25 | **R8** uptime 无法证明重启 | 注入"当前 `uptime` ≥ 上次记录"（无法区分重启）⇒ `E2` 不可用，保持 `BLOCKED` |
| T-D4-26 | **R8** boot 标识不可读 | 注入 `NtQuerySystemInformation` 失败且 uptime 不回落 ⇒ `blocked_reason="boot_identity_unavailable"`，不自动解锁 |
| T-R3-10 | **R3/ACK 门禁** | Guardian 不回 ACK ⇒ `CreateProcessW` 调用计数 0、无 PID、账本无 `spawn_intent`、任务 `failed(custody_no_ack)` |
| T-R3-11 | **R3/窗口 D** | ACK 后、创建前杀调度器 ⇒ G 写 `cleanup_complete(empty_job)`；重启 `interrupted`；无孤儿进程 |
| T-R3-12 | **R3/窗口 E** | `CreateProcessW` 期间杀调度器 ⇒ G 按当前 PID 列表终止并确认；重启 `interrupted`；无残留 |
| T-R3-13 | **R3/窗口 F** | 创建成功、核验前杀调度器 ⇒ 任务从未 `running`；G 的 E1 含该 pid/creation_time |
| T-R3-14 | **R3/§8.5** | 只杀 Guardian ⇒ readopt 成功 / `VERIFY_PENDING` / 复核后才 `NORMAL`；期间新任务被拒 |
| T-R3-15 | **R3/窗口 G** | 双杀 ⇒ 有 `spawn_intent` 即 `BLOCKED`（无命令能解锁）；无 intent ⇒ 按窗口 C 例外；断言 intent fsync 早于 `CreateProcessW` |
| T-R3-16 | **R3/JobList 失败** | 属性失败 ⇒ `unsupported`、拒绝 GPU 任务、无进程、探测句柄全关 |
| T-R3-17 | **R3/HandleList 失败** | 同上 + 两个真实句柄（`pw`/`nul`）无泄漏 |
| T-R3-18 | **R3/创建失败** | `CreateProcessW` FALSE ⇒ 无残留、句柄全释放、任务 `failed`、Guardian `release_job` 有记录 |
| T-R2-5 | `TERMINATING` 持久化 | 进入后重开 DB：状态为 `terminating`，四列有值 |
| T-R2-6 | `TERMINATING` 期间不启动下一任务 | 槽占用、下一任务保持 `queued`；延迟确认后释放并写 `pending_terminal_state` |
| T-R2-7 | 终止失败槽不释放 | 注入 `TerminateJobObject=FALSE` ⇒ `failed(termination unconfirmed)`、`slot_held=true` |
| T-R4-7 | 端口被外部进程占用 | 外部进程监听同端口且 `/health` 伪装就绪 ⇒ 不设 owner、任务 `failed`、原因写明 |
| T-R4-8 | launcher 场景 | 子进程的孙进程监听端口但在本 Job 内 ⇒ 正确识别并允许成为 owner |
| T-R4-9 | PID 复用 | 同 PID 的 creation_time 变化 ⇒ 归属失败、推理入口关闭 |
| T-R4-10 | watchdog 端口变化 | 运行中端口属主换成外部进程 ⇒ `serve_infer_preconditions=false`、审计事件、serve 不被杀 |
| T-R4-11 | serve_stop FIFO | 前序任务未完成时 stop 保持 `queued`；它完成前后续 `render` 不得越过；确认后才清 owner |
| T-R1-4 | 广告面 | `/api/operations` 与 `/api/state.supported_operations` 均不含 `serve_infer`；提交仍返回「HTTP 未实现」 |
| T-R5-2 | 旧服务不变 | 五个 `.py` SHA256 仍为 B1 基线（前 16 位比对） |

所有测试使用假进程 / 假 HTTP / 系统 API 注入，不运行真实 Tela，不做 GPU 生成。

---

## 15. Windows 桌面实机验证步骤（下一阶段执行，本阶段不做）

| 步骤 | 操作 | 通过判据 |
| --- | --- | --- |
| W6 | 启动调度器（正常桌面会话，非本沙箱） | `custody_mode=="joblist"`、`custody_probe.ok==true`、`negative_control` 有记录 |
| W7 | 提交 1 个假渲染任务 | 创建瞬间 `ActiveProcesses>=1`；`AssignProcessToJobObject` 计数 0；任务 `success` |
| W8 | 任务运行中 `taskkill /F` 调度器 | 守护者 20s 内写 `cleanup_complete`；`tasklist` 查不到该 fake 进程；重启 → `NORMAL`、`interrupted(ledger_cleanup_complete)` |
| W9 | 任务运行中同时 `taskkill /F` 调度器与守护者 | 重启 → `BLOCKED`、`gpu_tasks_enabled=false`、`submit` 被拒；**不存在任何命令行开关能解锁**；重启机器 → 自动 `interrupted(boot_reset)` → `NORMAL` |
| W9b | **D4-A**：任务运行中只杀守护者 | 调度器 10s 内重启守护者并 `readopt_job` 成功；任务继续并 `success`；账本有 `guardian_readopt`；`evidence_quality` 保持 `guardian_observed` |
| W9c | **R7**：杀守护者并禁止其重启，直到调度器自查完成 | 调度器就地终止任务 ⇒ 只有 `scheduler_observed` 审计 ⇒ 状态 `VERIFY_PENDING`、`gpu_tasks_enabled=false`、**`hJob` 仍可查询**；恢复守护者后 `readopt_job` 独立复核 ⇒ 写 `guardian_observed` ⇒ 才 `NORMAL` 并关句柄 |
| W10 | serve_start（假 `/health` 服务） | 健康 + 端口归属通过才成为 owner；owner 期间 `serve_infer` 仍被拒 |
| W11 | 运行中外部进程抢占端口（换绑） | watchdog ≤5s 内关闭推理入口、写审计事件、serve 进程不被杀 |
| W12 | 连续 3 个任务 + 中途取消/超时各一次 | 每次都在 `slot_released` 事件之后下一任务才 `running`；无 `slot_held` 残留 |
| **W13** | 正常重启机器 / 快速启动重启 | `BootIdentifier` 变化被识别、活动记录自动 `interrupted(boot_reset)`；**并确认**快速启动后旧 fake 进程确实不存在（若不成立，把快速启动从 `E2` 适用范围剔除） |
| **W14** | 休眠 → 唤醒（不重启） | `BootIdentifier` 不变、`uptime` 继续增长；`BLOCKED` 不被误解除；`_running` 槽状态不变 |
| **W15** | **R8**：未重启时手工向前/向后调整系统时间 | `boot_identity` 与 `uptime` 判定均不受影响；`BLOCKED` 不被解锁；`E2` 不触发（记录调时前后的 `boot_identity`） |
| **W16** | **R8**：`BootIdentifier` 读取失败（受限账户/模拟） | `blocked_reason="boot_identity_unavailable"`；仅当 `uptime` 明确回落才允许 `E2`，否则保持 `BLOCKED` |

每步都要保存：`/api/state`、`/api/custody`、账本尾部、`tasklist` 快照、事件表导出。

---

## 16. 无法保证的边界与残留风险

| 编号 | 风险 | 级别 | 说明与处置 |
| --- | --- | --- | --- |
| R-01 | 本机是嵌套 Job 环境（DSH 会话本身在 Job 内） | 高 | breakaway/句柄实测结论不能直接外推到"双击 bat 无父 Job"；W6-W16 必须在真实桌面会话重跑 |
| R-02 | `PROC_THREAD_ATTRIBUTE_JOB_LIST` 属 Win10 1607+ 特性 | 中 | 老系统/被策略禁用时 `custody_mode=unsupported` → 拒绝任务；不降级 |
| R-03 | 文档说"未设 BREAKAWAY_OK 时请求 breakaway 会失败"，本机观察到"创建成功但仍在 Job 内" | 中 | 两种表现都"未逃逸"，但必须按"仍在 Job 内"设计（不依赖错误码），并保留 T-R3-6 |
| R-04 | 双崩溃后没有任何观测证据 | 高 | 只能靠 `E2`（重启）解锁；**故意不接受人工声明**（D4-B）。代价是可能要重启机器 |
| R-05 | 启动纪元判定（`BootIdentifier` / `uptime`）尚未实测 | 中 | 主层 `NtQuerySystemInformation` 属 WDK/内部文档，可能不可用；备层仅在 `uptime` 明确回落时成立；两者不可用 ⇒ 保持 `BLOCKED`。W13/W14/W15/W16 实测 |
| R-06 | `IsProcessInJob` 不能区分"同 Job 内其他进程抢占端口" | 中 | 文档明示；同一 Job 内被注入的进程仍是盲区 |
| R-07 | `TERMINATING` 期间崩溃后的最终状态 | 低 | 一律写 `interrupted`（附证据），不尝试还原 `cancelled` |
| R-08 | 孙进程持有日志管道写端导致 EOF 延迟 | 低 | grace 3s 后强制关读端，事件 `log_drain_forced`；不影响退出确认 |
| R-09 | 账本被删除/篡改 | 中 | 哈希链断裂或文件缺失 ⇒ `BLOCKED`；无跳过开关 |
| R-10 | 守护者与调度器同用户互杀（恶意进程） | 中 | 不是安全边界，只解决"崩溃后确认"；同用户恶意代码不在威胁模型内 |
| R-11 | 未在真实 Tela 上验证（CUDA 上下文、显存释放） | 高 | 属 B2；本轮及下轮都不声称 |
| R-12 | `ActiveProcesses` 读数抖动 | 低 | 确认循环有 deadline 与多次读数；宁可不确认 |
| **R-13** | `scheduler_observed` 没有独立见证人 | 中 | **不是 `E1`**：只进审计；自查后仅进 `VERIFY_PENDING`，必须由新守护者独立复核才产生 `E1`（R7） |
| **R-14** | 守护者丢失期间若调度器再崩，任务无法取证 | 高 | 设计上进入 `BLOCKED`（F-15）；只能重启 |
| **R-15** | 1s 快照粒度：极短命进程可能未被 `known_set` 见过 | 低 | 存活覆盖仍完整（最终 `ActiveProcesses==0` + 空 PID 列表）；`known_set` 只用于身份证据 |
| **R-16** | 守护者重启后 `readopt_job` 依赖调度器仍持有句柄 | 中 | 若调度器已死则无法 readopt ⇒ `BLOCKED`；这是刻意设计 |
| **R-17** | 本版设计尚未实现，仓库仍是"挂起→Assign"版本 | 高 | 明确不宣称 R3 已解决；等 C师 批准后按 §17 实施 |
| **R-19** | 权限更高的残留进程会让 `OpenProcess` 一律 `ACCESS_DENIED`（R5） | 中 | 该 attempt 永远得不到 `E1` ⇒ 只能靠 `E2`（重启）；有意 fail closed |
| **R-20** | `NtQuerySystemInformation(SystemBootEnvironmentInformation)` 属非 Win32 正式 API（R8） | 中 | 可能不可用/结构随版本变化；不可用则只走 `uptime` 备层，两层都不成立即 `BLOCKED` |
| **R-21** | `uptime` 备层的"短会话"盲区（R8） | 中 | 若重启后新会话 `uptime` 已超过上次记录，则**无法证明**重启 ⇒ 不自动解锁（安全方向的漏判） |
| **R-22** | `BootIdentifier` 相等但机器做过"快速启动恢复"之外的休眠迁移 | 低 | 休眠不改变 `BootIdentifier`、进程保留 ⇒ 不解锁是正确行为；文档已写明 |
| **R-23** | overlapped 管道实现复杂（R6） | 中 | 取消/关闭/重听路径多，易出竞态；用 T-D4-13/16/17/18/19/20 覆盖，未全部通过前不视为可信 |
| **R-24** | `VERIFY_PENDING` 期间如果守护者迟迟不出现（R7） | 中 | 该状态不接活、句柄不关；演不下去转 `BLOCKED`，最终靠重启 |
| **R-25** | ACK 门禁增加了"创建前一次 IPC 往返"（R3） | 中 | 每次创建多 1 次管道往返（目标 <50ms）；Guardian 不可用时任务直接失败，不降级 |
| **R-26** | 窗口 C 的"无 E1 也放行"只靠 `spawn_intent` 的 fsync 顺序 | 高 | 若实现未保证顺序，该例外不成立；T-R3-15 会断言顺序，未通过前不得启用该例外 |
| **R-27** | 窗口 E 中"创建期间崩溃"的内核行为未实测 | 中 | 设计只依赖"已创建则必在 Job 内"，不依赖创建是否完成；由 T-R3-12 覆盖 |

---

## 17. 实施顺序（C师 批准后执行，按阶段提交）

| 阶段 | 内容 | 提交粒度 | 完成判据 |
| --- | --- | --- | --- |
| P0 | 设计定稿（本文件）+ C师 批复 | 不提交代码 | 批复记录 |
| P1 | `jobobject.py`：JobList + HandleList + NUL stdin + 四项证据位 + **真实句柄能力探测（R4：`[w, nul]` 两句柄）** + D1 三项确认 + **§5.1 的 10 步顺序（含 ACK 门禁与创建后核验）**；删除生产挂起路径 | 1 个 commit | T-D2-1..5、T-R3-4..8、T-R3-10、T-R3-13、T-R3-16..18、T-D1-1..3 绿 |
| P2 | `db.py`/`models.py`：迁移 v2 + `TERMINATING` 持久化 + `known_set_json`/`evidence_quality`/`boot_id` 列 | 1 个 commit | T-R2-5/6/7 绿；旧库迁移演练 |
| P3 | `guardian.py` + `custody.py`：**overlapped 管道（R6）**、adopt/**ACK（§5.1 步骤 4-5）**、`spawn_intent` 落盘、attach/snapshot/release、**四分类身份判定（R5）**、账本哈希链 | 1 个 commit | T-D4-1/4/5/6/11/12/13/15..20、T-R3-11/12/15 绿 |
| P4 | `gpuscheduler.py`：恢复判定（**E1 仅 guardian_observed**、**E2 boot identity（R8）**）、`RECOVERY_BLOCKED`、**删除 `--recovery-ack`**（D4-B）、`_release_slot` 收敛、`/api/custody` | 1 个 commit | T-D4-3/10/21..26 绿；BLOCKED 全路径拒绝 |
| P5 | `gpuscheduler.py`：守护者丢失处置与 `readopt_job`（D4-A）+ **`VERIFY_PENDING` 与句柄保留（R7）** + `guardian_lost` 门禁 | 1 个 commit | T-D4-7/8/9/22 绿 |
| P6 | `netinfo.py` + serve 端口归属（D5）+ `serve_stop` FIFO 复核 | 1 个 commit | T-R4-7..11 绿 |
| P7 | `whitelist.py` 广告面（D6）+ `client.py` 注释 | 1 个 commit | T-R1-4 绿 |
| P8 | 文档 §12 增补 + 交付说明 | 1 个 commit | 文档与代码一致 |
| P9 | 全量回归（原有 33 项 + 新增 50 项） | — | 全绿，无删测 |
| P10 | 实机验证 W6–W16（真实桌面会话，含 W13/W14 重启与休眠、W15 改时间、W16 boot 标识不可读） | — | 全通过或明确记录失败项 |

> 顺序刻意把 D4-A（readopt）放在恢复判定之后：先保证"没有证据不放行"，再谈"恢复可用性"。

## 18. 验收顺序

1. 静态：源码级断言（无 `CREATE_SUSPENDED`/`Assign`/`ResumeThread`；**无 `--recovery-ack`**）、`LimitFlags` 唯一性、无 `serve_infer` 广告、探测使用真实可继承句柄。
2. 单元：D1 三项确认、D2 四证据位 + 真实句柄探测、D3 句柄/stdio/日志。
3. 崩溃：D4 场景矩阵（§8.7）+ 守护者单独崩溃三分支（§8.5）+ 账本完整性 + 无人工解锁路径。
4. serve：D5 五项 + `serve_stop` FIFO。
5. 回归：原有 33 项全绿。
6. 实机：W6–W16（含 `boot identity` / `uptime` 的重启、休眠、改时间、标识不可读判定）。
7. 交付：commit 清单 + 测试原文 + 旧服务 SHA256 + 残留风险（本文 §16）。

---

## 附录 A：本机探查记录（支撑本文的实测部分）

| 探查 | 结果摘要 | 支撑结论 |
| --- | --- | --- |
| JobList 创建即入 Job | `CreateProcessW` 返回后 `ActiveProcesses=1, TotalProcesses=1`，全程未调 `AssignProcessToJobObject`，`TerminateJobObject` 杀之 | §5.1、§5.4、T-R3-4 |
| HandleList 限制继承 | 未列出的可继承管道写端在子进程内 `WriteFile` 失败；列出的正常 | §5.2、T-R3-5 |
| breakaway | Job `LimitFlags=0x2000` 时孙进程请求 breakaway 仍留在 Job 内并被杀；`LimitFlags=0x2800` 时逃出且存活 | §5.5、T-R3-6、R-03 |
| 端口 → PID | `GetExtendedTcpTable` v4/v6 均可读；但 venv launcher 使"端口属主 PID ≠ 创建返回 PID" | §9.3、T-R4-8 |
| Job 句柄生命周期 | `DuplicateHandle` 出副本后关闭原句柄，子进程仍活（`ActiveProcesses=2`）；关闭最后一个句柄后子进程死 | §8.1、§8.5、T-D4-1 |

**本轮没有做的探查（不伪造）**：

| 探查 | 状态 | 原因 |
| --- | --- | --- |
| 真实可继承句柄形态的启动探测（D2） | 【未验证】 | 本轮只允许改文档；T-D2-1..4 覆盖 |
| 跨进程 `DuplicateHandle` + 守护者持副本（D4） | 【未验证】 | 需写 guardian 代码；P3/T-D4-1 覆盖 |
| 命名管道阻塞读 + `WaitForMultipleObjects` 组合（D4-D） | 【未验证】 | 同上；T-D4-13 覆盖 |
| `boot identity` 在重启/快速启动/休眠/改时间下的行为（E2） | 【未验证，文档语义待实测】 | W13/W14/W15/W16 覆盖 |
| 守护者单独死亡时 `readopt_job` 的时序（D4-A） | 【未验证】 | T-D4-7/8/9/22 与 W9b/W9c 覆盖 |
| overlapped 管道的取消/关闭/重听（R6） | 【未验证】 | T-D4-17/18/19/20 覆盖 |
| `OpenProcess` 在受保护进程上的错误码分布（R5） | 【未验证】 | T-D4-15/16 覆盖 |

> 以上均为单机单时刻观测；`DuplicateHandle` 副本语义与 `KILL_ON_JOB_CLOSE` 的"最后句柄"行为属微软文档明确保证【文档】，本机只做了同进程内验证【实测】；跨进程复制与崩溃时序仍属【未验证】，由 P3/P4 与 W8/W9 覆盖。
