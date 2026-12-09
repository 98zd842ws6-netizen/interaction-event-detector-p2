# Local AI Studio — B1 修订第二轮设计（R3 封闭 + 四项加固）

> **性质：只读设计，未改项目代码。** 本轮仅在 DSH 工作区写了 3 个一次性探查脚本（`probe_r3_joblist.py`、`probe_r3_breakaway.py`、`probe_port_owner_job.py`），未触碰 `D:\aipower\tela`、未运行真实 Tela、未做 GPU 生成、未改旧五服务。
> **现状基线**：`b1-scheduler-review` = `bb2635bf371a7c54f9e2dbae2bcc085eadb2bc21`（R1 已修，R2 主体已建立，R3 仍是「挂起→入 Job→恢复」）。
> **等 C师 批复后再动手**。本文末尾列出 5 个必须拍板的决策点。

---

## 0. 结论先行

| 事项 | 本机（Windows 11 22631，非管理员）实测 | 设计取向 |
| --- | --- | --- |
| `PROC_THREAD_ATTRIBUTE_JOB_LIST` | ✅ **可用**。`CreateProcessW` 返回后立刻查询 Job：`ActiveProcesses=1, TotalProcesses=1`，**全程未调用 `AssignProcessToJobObject`**；随后 `TerminateJobObject` 杀掉该子进程 | 用它替换「先创建后入 Job」，**创建即入 Job，删掉挂起/恢复**，创建→托管之间不存在任何时间窗 |
| `PROC_THREAD_ATTRIBUTE_HANDLE_LIST` | ✅ **可用**。两条可继承管道，只把其中一条放进列表：子进程对未列出的那条 `WriteFile` 成功打开失败（`EXCLUDED_WRITE=fail:OSError`），对列出的那条正常写 `STDOUT_OK` | 单管道 + 只列 1 个句柄，其余句柄一律不继承 |
| 孙进程 `CREATE_BREAKAWAY_FROM_JOB` | ⚠️ **取决于 Job 的 LimitFlags**：Job 只有 `KILL_ON_JOB_CLOSE` 时，孙进程请求 breakaway 仍留在 Job 内（`ActiveProcesses` 包含它，`TerminateJobObject` 杀掉它）；一旦 Job 带 `JOB_OBJECT_LIMIT_BREAKAWAY_OK`，孙进程**真的逃出去并存活** | 永不设置 `BREAKAWAY_OK`/`SILENT_BREAKAWAY_OK`，并在创建后**读回校验 LimitFlags 恰好等于 `KILL_ON_JOB_CLOSE`**，不等则拒绝启动 |
| 端口 → 归属 PID（`GetExtendedTcpTable`） | ✅ 可用（IPv4 与 IPv6 都能读） | 用于 serve 归属校验 |
| 端口归属 PID 是否等于子进程 PID | ❌ **不一定**。本机 venv 的 `python.exe` 是 launcher：`CreateProcessW` 返回 pid=1964，实际解释器 `os.getpid()`=36720，监听者是 36720 | 归属校验**不能用 PID 相等**，必须用「监听者进程是否在本次 Job 里」（`IsProcessInJob`）+ 创建时间 |

**R3 的定性**：本轮**不宣称 R3 已彻底解决**。JobList 能消掉「创建→入 Job」这个窗口（这是 C师 指出的核心逃逸面），但完整结论要等实现后用实机注入测试证明；并且在**不支持 JobList 的机器上必须拒绝运行 GPU 任务**，而不是退回挂起模式假装已解决。

---

## 1. 五项需求的落点

| # | 需求 | 落点 | 是否改变对外行为 |
| --- | --- | --- | --- |
| 1 | `PROC_THREAD_ATTRIBUTE_JOB_LIST` + `HANDLE_LIST` | `jobobject.py`（重写托管路径）+ `gpuscheduler.py`（断言/能力位） | 启动路径变；API 形状不变，`/api/state` 多一个 `custody_mode` |
| 2 | 持久化 `TERMINATING` 状态，等待期间不释放槽 | `models.py`、`db.py`（迁移）、`gpuscheduler.py`（状态机/watchdog） | `/api/tasks` 会出现 `terminating`；cancel 可重复调用 |
| 3 | 正常退出也做完整确认 | `jobobject.py::normal_exit_report` + `gpuscheduler.py::_finish_process` | 正常任务多几十毫秒确认开销；孙进程残留会判 FAILED |
| 4 | serve 健康检查加端口 PID / owner 一致性 | `gpuscheduler.py` + 新 `netinfo.py`（或放 jobobject 之外的小模块） | serve_start 更严格；owner 可能因归属不符而失败 |
| 5 | `supported_operations()` 不再公布 `serve_infer` | `whitelist.py` | `/api/operations` 少一项，但请求仍得到明确拒绝原因 |

---

## 2. R3：JobList + HandleList 的完整设计

### 2.1 常量与结构（本机探测已验证）

```python
PROC_THREAD_ATTRIBUTE_HANDLE_LIST      = 0x00020002   # ProcThreadAttributeHandleList = 2
PROC_THREAD_ATTRIBUTE_JOB_LIST         = 0x0002000D   # ProcThreadAttributeJobList   = 13
EXTENDED_STARTUPINFO_PRESENT           = 0x00080000
CREATE_NO_WINDOW                       = 0x08000000
CREATE_UNICODE_ENVIRONMENT             = 0x00000400
STARTF_USESTDHANDLES                   = 0x00000100
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE     = 0x00002000
JOB_OBJECT_LIMIT_BREAKAWAY_OK          = 0x00000800   # 永不设置
JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK   = 0x00001000   # 永不设置

class STARTUPINFOEXW(Structure):        # STARTUPINFOW + lpAttributeList
class PROCESS_INFORMATION(Structure):   # hProcess/hThread/dwProcessId/dwThreadId

InitializeProcThreadAttributeList(LPVOID, DWORD count, DWORD flags, PSIZE_T size) -> BOOL
UpdateProcThreadAttribute(LPVOID, DWORD flags, DWORD_PTR attr, LPVOID value,
                          SIZE_T cbSize, LPVOID prev, PSIZE_T ret) -> BOOL
DeleteProcThreadAttributeList(LPVOID) -> None
```

### 2.2 固定顺序（严格模式唯一路径）

```
1  CreateJobObjectW
2  SetInformationJobObject(KILL_ON_JOB_CLOSE)           # 绝不带 BREAKAWAY 位
3  QueryInformationJobObject(ExtendedLimitInformation)  # 读回 LimitFlags
   assert LimitFlags == 0x2000 否则 CustodyError("job flags unexpected")
4  CreatePipe(inheritable)                              # 子端写句柄可继承
5  SetHandleInformation(read_end, INHERIT, 0)           # 父端读句柄不可继承
6  InitializeProcThreadAttributeList(NULL,2,0,&size)    # 只取 size（期望 ERROR_INSUFFICIENT_BUFFER）
7  InitializeProcThreadAttributeList(buf,2,0,&size)
8  UpdateProcThreadAttribute(JOB_LIST, &hJob, sizeof(HANDLE))
9  UpdateProcThreadAttribute(HANDLE_LIST, &hWrite, sizeof(HANDLE))   # 只有这一个句柄
10 STARTUPINFOEXW: cb=sizeof, STARTF_USESTDHANDLES, hStdOut=hStdErr=hWrite,
    lpAttributeList=buf
11 CreateProcessW(argv[0], list2cmdline(argv), NULL,NULL, TRUE,
                  EXTENDED_STARTUPINFO_PRESENT|CREATE_NO_WINDOW|CREATE_UNICODE_ENVIRONMENT,
                  env_block, cwd, &siex, &pi)
12 DeleteProcThreadAttributeList(buf)                   # finally，无论成败
13 CloseHandle(hWrite)（父进程侧）, CloseHandle(pi.hThread)
14 GetProcessTimes(pi.hProcess) -> creation_time
15 后置校验：QueryInformationJobObject(BasicAccounting) 读 ActiveProcesses/TotalProcesses
    （子进程可能已经退出，因此只记录、不作为失败条件；真正证明见测试）
16 custody_ok=True；trace 记 "joblist: created inside job (Assign never called)"
```

**没有** `CREATE_SUSPENDED`、**没有** `ResumeThread`、**没有** `AssignProcessToJobObject`。挂起模式不是"再快一点"，而是**换成本轮不建议的生产路径**（见 §2.5）。

### 2.3 失败路径（全部 fail closed，无降级）

| 失败点 | 处理 | 任务状态 |
| --- | --- | --- |
| 步骤 3 LimitFlags 读回不符 | 关闭 Job、抛 `CustodyError("job flags unexpected: 0x…")` | `FAILED`，未创建进程 |
| 步骤 6-9 属性列表初始化/更新失败（含 OS 不支持 → `ERROR_INVALID_PARAMETER` 87） | 关闭 Job、关闭管道、置 `custody_mode="unsupported"`、写事件 `joblist_unsupported`、抛 `CustodyError` | `FAILED`；**此后所有 GPU 进程任务在 submit 阶段被拒** |
| 步骤 11 `CreateProcessW` 失败 | 关闭全部句柄 → `CustodyError(err)` | `FAILED`，无残留 |
| 步骤 14 身份读取失败 | `TerminateJobObject` + 确认 + 关句柄 → `CustodyError` | `FAILED` |
| 进程创建成功但后置查询失败 | 不判失败（子进程可能已退出），只记录 trace | 交给正常退出确认流程 |

### 2.4 句柄继承策略（HANDLE_LIST 的用途）

- `bInheritHandles=TRUE` 但**只列 1 个句柄**（管道写端）。
- 因此：调度器自己的 SQLite 文件句柄、Job 句柄、日志文件句柄、父端读句柄，**都不会进子进程**。探测已验证「未列出的可继承句柄确实没被继承」。
- 注意本机发现：venv 的 `python.exe` 是 launcher，会再起一层真实解释器；**launcher 会把收到的句柄再传给孙子**（继承标志随句柄走）。这不影响安全性，但影响「谁是端口属主」（见 §5）。

### 2.5 能力检测与「不支持」策略

- **启动时**：执行一次 `InitializeProcThreadAttributeList(NULL,…)` + 分配 + 初始化（**不创建进程**），失败即 `custody_mode="unsupported"`，写事件，`/api/state` 暴露原因。
- **不支持时**：`submit` 对 `render` / `serve_start` 直接返回拒绝（`503` 语义的 body，`error="custody unsupported: PROC_THREAD_ATTRIBUTE_JOB_LIST unavailable"`），**不入队、不写 DB**；调度器仍可提供 `/health`、`/api/state` 供诊断。
- **不做**「自动退回 `Popen` + Assign」：那正是 C师 说的"把未封闭窗口当已解决"。
- 是否保留 `suspended_assign` 作为**测试专用**路径（trace 打 `NONPRODUCTION`，生产断言禁止）：建议保留（便于对照实验），但由 `JobProcess(custody_mode="suspended_assign")` 显式指定，默认永不用于生产。

### 2.6 残留风险（若 JobList 不可用）

若目标机器不支持 JobList 而我们仍要运行（本项目**不会**这么做，只是把话说清楚）：

- 若退回 `Popen` 先运行后入 Job → **创建到入 Job 之间存在真实逃逸窗口**，此时不能声称 R3 已解决；
- 若退回「挂起→入 Job→恢复」→ 窗口在用户态代码层面被消除（挂起进程不执行用户代码），但仍有**内核/注入类**风险面（外部注入、AV shim、父进程被调试等），且 `AssignProcessToJobObject` 失败必须杀进程；
- 两种退回方式都必须在 `/api/state` 明示 `custody_mode`，并在交付文档中写明「R3 未封闭」。

---

## 3. 持久化 `TERMINATING` 状态

### 3.1 状态机

```
queued → starting → running ─┬─→ terminating ─→ cancelled   (取消/超时/serve_stop)
                             │                 └→ failed     (终止确认失败或残留进程)
                             ├─→ success        (正常退出 + 完整确认)
                             └─→ failed         (进程非 0 退出 + 完整确认)

terminating 是「非终态」：不可被 request_cancel 视为已结束，也不进入 recover 的 queued 重排队。
```

### 3.2 数据模型改动（SQLite，兼容旧库）

```sql
ALTER TABLE attempts ADD COLUMN termination_started_at REAL NOT NULL DEFAULT 0;
ALTER TABLE attempts ADD COLUMN termination_deadline_at REAL NOT NULL DEFAULT 0;
ALTER TABLE attempts ADD COLUMN pending_terminal_state TEXT NOT NULL DEFAULT '';
ALTER TABLE attempts ADD COLUMN termination_report TEXT NOT NULL DEFAULT '';   -- JSON
PRAGMA user_version = 1;
```

迁移方式：读 `PRAGMA user_version`，0 → 逐条 `ALTER TABLE`（用 `PRAGMA table_info` 判重），成功后写 `user_version=1`；失败即拒绝启动（不带着半迁移的库跑）。

### 3.3 运行时规则

- 进入 `terminating` 时（同一次 DB 写）：`termination_started_at=now`、`termination_deadline_at=now+deadline`（默认 8s）、`pending_terminal_state` = 最终要写的状态（`cancelled`/`failed`）、`termination_report` 先存当次报告的 JSON。
- **槽不释放**：`_running` 保持指向该 attempt；dispatcher 依然被 `_running is not None` 挡住；`/api/state.slot_held_unconfirmed=true`。
- watchdog 每轮对 `terminating` 的 attempt **重新确认**（不重新发终止）：读 Job 句柄是否 signaled、`ActiveProcesses`、直接子进程 `GetExitCodeProcess`；全满足 → 写 `pending_terminal_state`、`slot_released` 事件、释放槽。
- 重试节奏：deadline 内每 1s；之后每 10s（不无限刷日志，每次写一条 `termination_retry`，含当前三项读数）。
- `cancel()` 对 `terminating` 幂等：直接返回当前状态 + 最近一次报告，不重复发终止。
- 崩溃恢复：启动时 `state='terminating'` → 标 `interrupted`，`error="scheduler restarted while terminating; job handle lost; kernel KILL_ON_JOB_CLOSE removed the tree (evidence: W2)"`，并写事件 `recover_terminating`。**依据**：Job 句柄随进程消失 → 内核按 `KILL_ON_JOB_CLOSE` 清理整棵树（这条在 W2 已实测）。
- **liveness**：不提供自动强制释放；操作员路径 = 停调度器（内核杀树）→ 重启 → 该任务变 `interrupted`。理由：任何"相信它死了所以放手"的捷径都会重新引入 R2 的洞。

---

## 4. 正常退出也做完整确认

当前 `normal_exit_report()` 已查「子进程退出 + ActiveProcesses==0」，缺 **Job 句柄 signaled** 这一项。改为三项齐全：

```
rc = GetExitCodeProcess(h_proc)                     # != STILL_ACTIVE
w  = WaitForSingleObject(h_job, min(5s, 剩余预算))  # 期望 WAIT_OBJECT_0
n  = ActiveProcesses                                # 期望 0
confirmed = (rc != 259) and (w == 0) and (n == 0)
```

- 三项全真 → `success`（rc=0）或 `failed`（rc≠0），释放槽，**之后**才 `CloseHandle(h_job)`。
- 有任一不成立（典型：直接子进程退出但孙进程还在写文件）→ **不判 success**：进入 `terminating`，发 `TerminateJobObject`，确认后写 `failed`，`error="direct child exited rc=X while N job process(es) remained active; output not trusted"`；确认不了 → `failed(termination unconfirmed)` 且槽继续占住。
- 顺序要求：**确认完成前不得关闭 Job 句柄**（提前关会触发 `KILL_ON_JOB_CLOSE`，等于偷偷杀掉还在写输出的孙进程，且没有观测记录）。

---

## 5. serve 健康检查增加「端口属主 = 本次 Job 内的进程」

### 5.1 探测得到的关键事实

- `GetExtendedTcpTable(TCP_TABLE_OWNER_PID_LISTENER)` 在本机可用（IPv4/IPv6 均可读），能拿到 `127.0.0.1:<port>` 的 `dwOwningPid`。
- **端口属主不一定是直接子进程 PID**：本机 venv 的 `python.exe` 是 launcher（`CreateProcessW` 得 pid=1964，真实解释器 pid=36720，端口属主=36720）。
- 但**端口属主确实在本次 Job 里**：`IsProcessInJob(OpenProcess(36720), h_job) == True`。
- `TERMINATING` 之外还有一层价值：如果端口被**别的进程**占着，`IsProcessInJob` 会返回 False，这是比 PID 相等更可靠的判据。

### 5.2 校验设计

```
就绪判定扩展为四步（缺一不可）：
  1) /health 返回 ready==true 且 status=="ok"
  2) listening_pid = GetExtendedTcpTable(127.0.0.1, port)
  3) in_job = IsProcessInJob(OpenProcess(listening_pid, QUERY_LIMITED), h_job)
  4) 记录 serve_port_pid + 该进程 creation_time 到 owner 记录
  任一失败 -> 不设 owner；对已启动的 serve 走 §4 的确认式终止；任务 FAILED
            error="serve port <p> is owned by pid <x> which is not inside the serve job"
```

- 保留 `port_is_listening()` 的 spawn 前检查（防抢占）。
- watchdog 每 5s 复查：属主 PID 变了吗？还在 Job 里吗？不满足 → 写 `serve_port_owner_mismatch` 事件，`serve_infer_preconditions()` 直接返回 false（推理入口关门），**默认不自动杀 serve**（保留现场给诊断）——这一条是决策点（见 §9）。
- IPv6：同时查 IPv4/IPv6 表；若 `::1` 或 `0.0.0.0` 上有同端口监听者且不属于本 Job → 视为占用冲突，拒绝。

---

## 6. `supported_operations()` 不再公布 `serve_infer`

两个概念要分开：

- **广告面**（`/api/operations`、`/api/state.supported_operations`）= **已实现**：`render`、`serve_start`、`serve_stop`。
- **受理面**：`serve_infer` 仍保留内部通道映射（HTTP），这样请求得到的是**精确原因** `"serve_infer HTTP transport not implemented; operation unavailable"`，而不是含糊的 `"operation not in whitelist"`。
- 实现：新增 `IMPLEMENTED_OPERATIONS`；`supported_operations()` 返回它；`/api/operations` 附 `"unavailable": {"serve_infer": "HTTP transport not implemented"}` 供 B2 对照。
- 影响：`sim_tests` 的 T-I/T-H 打印文案变化（断言仍成立，T-H 直接构造 `TaskRequest` 不依赖广告面）；新增 T-R1-4 断言广告面不含 `serve_infer` 且提交仍有明确拒绝原因。

---

## 7. 改动清单与规模

| 文件 | 改动 | 预估 |
| --- | --- | --- |
| `ui/scheduler/jobobject.py` | STARTUPINFOEX/属性列表/JobList+HandleList 路径；`custody_mode`；正常退出加 Job signaled；删除挂起路径（降为测试专用） | ~250 行改动 |
| `ui/scheduler/gpuscheduler.py` | attempt 状态机加 `terminating`；`_release_slot` 改为「确认后才终态」；watchdog 重试；端口属主校验；`custody_mode` 能力位 | ~180 行 |
| `ui/scheduler/db.py` | schema 迁移（user_version 1 → 4 列）；`recover()` 处理 `terminating` | ~60 行 |
| `ui/scheduler/models.py` | `TaskState.TERMINATING`（+ 非终态集合说明） | ~5 行 |
| `ui/scheduler/whitelist.py` | `IMPLEMENTED_OPERATIONS` / `supported_operations()` 语义 | ~20 行 |
| 新 `ui/scheduler/netinfo.py` | `listening_pid_for_port()`（GetExtendedTcpTable，IPv4/IPv6） | ~90 行（新文件） |
| `ui/scheduler/tests/revision2_tests.py` | 新增 T-R3-4..8、T-R2-5..8、T-R4-4..6、T-R1-4 | ~450 行（新文件） |
| `LOCAL_AI_STUDIO_B1_JOBOBJECT_DESIGN.md` | §12 增补：JobList 为唯一生产托管、句柄白名单、TERMINATING、残留风险 | ~60 行 |

---

## 8. 测试计划（全部假进程 / 假 HTTP，不跑 Tela）

| 编号 | 断言 | 依据 |
| --- | --- | --- |
| T-R3-4 | JobList 创建后**未调用 AssignProcessToJobObject**，Job `ActiveProcesses>=1`，`TerminateJobObject` 能杀掉子进程 | 探查 A 已预演 |
| T-R3-5 | 未列入 HANDLE_LIST 的可继承句柄在子进程内不可用；列出的句柄可用 | 探查 B 已预演 |
| T-R3-6 | Job 内孙进程请求 `CREATE_BREAKAWAY_FROM_JOB` 后仍在 Job 内，`TerminateJobObject` 后不存活；并断言 Job `LimitFlags == 0x2000` | 探查 3 已预演 |
| T-R3-7 | 注入「属性列表初始化失败」→ `custody_mode=unsupported`、submit 拒绝 GPU 任务、无进程创建 | 能力检测 |
| T-R3-8 | 生产路径源码级断言：无 `CREATE_SUSPENDED`、无 `AssignProcessToJobObject`、无 `ResumeThread` | 防回退 |
| T-R2-5 | 进入 `terminating` 后断电式重开：DB 中状态为 `terminating`（未完成），恢复后变 `interrupted`，槽不再被该记录占用 | 持久化 |
| T-R2-6 | `terminating` 期间 `_running` 不变、下一任务不启动；延迟 1s 后树才真正退出 → 迟到的确认能把槽释放并写终态 | 槽不早放 |
| T-R2-7 | 正常退出但孙进程仍在写文件 → 不判 success，terminating→确认→failed | §4 |
| T-R2-8 | 正常退出确认三项齐全（rc≠259、Job signaled、ActiveProcesses==0）才 success | §4 |
| T-R4-4 | 端口被本 Job 之外的进程占用（/health 伪装就绪）→ 不设 owner、任务 FAILED、原因写明 | §5 |
| T-R4-5 | 端口属主是子进程的**孙进程**（launcher 场景）但在本 Job 内 → 允许成为 owner | 探查 4 |
| T-R4-6 | owner 在运行中端口属主变化 → `serve_infer` 前置条件为 false，事件写出 | §5.2 |
| T-R1-4 | `/api/operations` 不含 `serve_infer`；提交 `serve_infer` 仍返回「HTTP 未实现」而非「未知操作」 | §6 |

原有 10+2+5 项必须继续通过；`revision_tests.py` 的 16 项中与挂起路径强相关的（T-R3-1）需改写为「JobList 创建即入 Job」的等价断言，**不删除**。

---

## 9. 需要 C师 拍板的 5 个决策点

1. **JobList 不可用时的行为**：建议 **拒绝所有 GPU 任务**（fail closed），保留 `suspended_assign` 仅作测试对照；不接受「自动退回挂起模式继续跑」。
2. **`terminating` 卡死的处置**：建议 **不提供强制释放 API**，只允许「停调度器 → 内核杀树 → 重启 → interrupted」这条依赖内核保证的路径。若你要求运维可用性，可加一个需显式 `--force` 且写审计事件的接口（需要额外说明它的风险）。
3. **serve 端口属主不符时**：建议 **不自动杀 serve**，只关门（`serve_infer_preconditions=false`）+ 事件 + `serve_owner` 保留供诊断；另可选「确认式终止并清 owner」。
4. **是否保留 `CREATE_SUSPENDED`**：建议 **不再使用**（JobList 已保证创建即入 Job，少一个 `ResumeThread` 失败面，也少一个"挂起进程被外部恢复"的边角）。
5. **正常退出但孙进程残留的最终状态**：建议 `failed`（输出不可信），而不是 `success` + 警告。

---

## 10. 不宣称清单（本轮/下轮都不能说的话）

- 不宣称「R3 已彻底解决」：JobList 只封闭创建窗口；一旦目标机器不支持或实现有 bug，必须按 §2.6 明示残留风险。
- 不宣称真实 `tela.exe` 在 JobList 托管下的行为已验证（仍未跑 Tela）。
- 不宣称 `TERMINATING` 覆盖了所有内核卡死场景（例如 Job 句柄被外部持有导致 `ActiveProcesses` 长期非 0 时，只能靠运维停机）。
- 不宣称 serve 端口归属校验能防住「同 Job 内被注入的进程抢绑端口」——`IsProcessInJob` 只能证明"在我们 Job 里"，不能证明"是我们期望的那个进程"。
- 不宣称旧五服务接入（B2）。

---

## 11. 本轮产出物（只读）

| 文件 | 用途 |
| --- | --- |
| `LOCAL_AI_STUDIO_B1_REV2_DESIGN.md` | 本设计 |
| `probe_r3_joblist.py` | 探查 A/B（JobList 创建即入 Job、HandleList 排除未列出句柄） |
| `probe_r3_breakaway.py` | 探查 C（BREAKAWAY_OK 有无对孙进程逃逸的影响） |
| `probe_port_owner_job.py` | 探查 D（端口属主 PID ≠ 直接子进程 PID，但属主在 Job 内） |

三项探查的原始输出见下方附录（本轮不写入项目目录，也不提交到仓库）。

---

## 附录 A：探查原始输出

### A.1 `probe_r3_joblist.py`（OS build 10.0.22631）

```
=== A: JOB_LIST creation-time membership (no Assign call) ===
  created pid=13864; IMMEDIATELY after CreateProcessW, without any AssignProcessToJobObject:
  query_ok=True ActiveProcesses=1 TotalProcesses=1 child_exit=259 (259=still running)
  child stdout: b'A_ALIVE\r\n'
  TerminateJobObject=True child_exit_after=1 (non-259 proves the child really was inside this job)
=== B: HANDLE_LIST restricts inheritance ===
  child output: EXCLUDED_WRITE=fail:OSError | STDOUT_OK
=== C: child CREATE_BREAKAWAY_FROM_JOB attempt ===
  child output: BREAKAWAY=allowed rc=0
=== SUMMARY ===
  A joblist_membership_at_creation = True
  B handle_list_excludes_unlisted  = True
  C breakaway_denied               = False      <-- 注意：rc=0 只说明 spawn 调用成功，
                                                    并不等于逃出 Job。见 A.2 的定量结果。
```

### A.2 `probe_r3_breakaway.py`（同一台机器）

```
probe process itself inside a job?  True        <-- 本机 DSH 会话本身在 Job 里（嵌套 Job）
[1 joblist, normal grandchild] joblist=True breakaway_flag=0 job_LimitFlags=0x2000
    (BREAKAWAY_OK=False, SILENT=False) grandchild_pid=34096 job_ActiveProcesses_after_1.5s=5
    TotalProcesses=5 grandchild_alive_after_TerminateJobObject=False
[2 joblist, breakaway grandchild] joblist=True breakaway_flag=1 job_LimitFlags=0x2000
    (BREAKAWAY_OK=False, SILENT=False) grandchild_pid=4460 job_ActiveProcesses_after_1.5s=5
    TotalProcesses=5 grandchild_alive_after_TerminateJobObject=False
[3 assign-path, breakaway grandchild] joblist=False breakaway_flag=1 job_LimitFlags=0x2000
    grandchild_pid=34720 job_ActiveProcesses_after_1.5s=5
    grandchild_alive_after_TerminateJobObject=False
[4 joblist, job has BREAKAWAY_OK] joblist=True breakaway_flag=1 job_LimitFlags=0x2800
    (BREAKAWAY_OK=True, SILENT=False) grandchild_pid=5020 job_ActiveProcesses_after_1.5s=3
    TotalProcesses=3 grandchild_alive_after_TerminateJobObject=True
```

解读：

- 只有 `[4]`（Job 带 `BREAKAWAY_OK`）孙进程真的逃出去并存活；`[2]/[3]` 请求了 breakaway 但 Job 不允许，孙进程仍在 Job 内、被 `TerminateJobObject` 杀掉。
- 因此「Job 不带 breakaway 位」是逃逸防线的**必要条件**，必须写进创建路径并读回校验（§2.2 步骤 3）。
- 本机处于嵌套 Job 环境（会话本身在 Job 里），上述数字不能直接外推到「无父 Job 的桌面双击场景」；该场景下文档语义是「请求 breakaway 直接失败」，但本轮**没有**在无父 Job 环境实测，故不宣称。

### A.3 `probe_port_owner_job.py`

```
child says: CHILD_PID=36720 PORT=3960
CreateProcessW pid: 1964 child os.getpid: 36720
port 3960 owner pid: 36720
port owner is direct child: True; port owner inside OUR job: True; direct child inside OUR job: True
```

配套的 `probe_port_pid.py`（普通 Popen 子进程）输出：

```
our listener 127.0.0.1:3949 pid=37012 -> table hits=[{'addr': '127.0.0.1', 'port': 3949, 'pid': 37012}]
child listener 127.0.0.1:3950 child_pid=22268 -> table hits=[{'addr': '127.0.0.1', 'port': 3950, 'pid': 34092}]
  owner_pid_matches_child=False owner_pid_matches_us=False
ipv6 listener [::1]:3952 pid=37012 -> hits=[{'addr': '00000000000000000000000000000001', 'port': 3952, 'pid': 37012}]
```

解读：`GetExtendedTcpTable` 本身工作正常（自己绑的端口能查到自己 PID），但本机 venv 的 `python.exe` 是 launcher，真实监听进程是孙进程，所以「端口属主 PID == 直接子进程 PID」这个判据会误判。设计据此改为 `IsProcessInJob` 判据（§5.2）。

