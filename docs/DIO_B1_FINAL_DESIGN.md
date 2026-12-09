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
| **D4-A** | Guardian 单独崩溃的处理 | 新增「守护者丢失」全流程：检测（只认进程句柄 signaled）→ 空闲/运行中两类处置 → 10s 内重启并 `adopt_existing`（重新 `DuplicateHandle` + 重新 `attach_child` + 立即快照）→ 失败则调度器就地确认式终止并写 `scheduler_observed` 证据，在守护者恢复前不接新任务；调度器在同一窗口再崩 ⇒ BLOCKED。（§8.5） |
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
| **R7** | `scheduler_observed` 被当成 `E1` | `E1` 只认 `guardian_observed`；`scheduler_observed` 仅审计、不解锁；自查后进 **`VERIFY_PENDING`** 并**保留 Job 句柄**，等新守护者 `adopt_existing` 独立复核后才写 `guardian_observed` 并关句柄；复核不成 ⇒ `BLOCKED` | §8.4、§8.5、§8.6、§8.7 |
| **R8** | `UTC − GetTickCount64` 会被系统改时间误判 | 弃用墙钟：主层用 `NtQuerySystemInformation(SystemBootEnvironmentInformation)` 的 `BootIdentifier` 比对，备层用 `GetTickCount64` 单调回落（当前 < 上次 − 60s 才可证明重启）；两者都不可用 ⇒ 不自动解锁；改时间不得触发 `E2` | §8.4 |

### 0.1c 第四轮裁定（R3 的所有权定义）

C师 明确：R3 不是"避免子进程在入 Job 前执行"，而是要保证**从诞生到整棵树退出，始终存在连续、可验证的 Job Object 所有权**，并把三件事分开解决：创建原子性、所有权连续性、退出可证明性。本轮据此重写了：

- **§5.1**：生产固定顺序（第五轮改为"创建者即持有者"）——Guardian `CreateJobObjectW` → 设并读回 `KILL_ON_JOB_CLOSE` → `spawn_intent` fsync → Guardian `CreateProcessW(JOB_LIST+HANDLE_LIST)` 创建即入 Job → Guardian 自核验 → 把进程句柄/管道读端/Job 副本 dup 给调度器 → 调度器独立复核 → `RUNNING`。
- **§5.7**：三条不变式 O1′/O2/O3 + 所有权时序图 + Job 托管状态机（与任务状态机分开）。
- **§5.8**：崩溃窗口 **W1–W8**（存在哪些进程、谁持句柄、`KILL_ON_JOB_CLOSE` 是否触发、谁确认、能否接新任务、如何进入 `BLOCKED`）。
- **§5.9**：创建边界故障注入测试 **T-R3-10..T-R3-21** 的设计与必记字段。

同时新增账本记录 `spawn_intent`（`CreateProcessW` 之前 fsync），用来区分"从未尝试创建"与"可能已创建"——窗口 W2 与 W3 的结论差异完全依赖这条 fsync 顺序。

### 0.1d 第五轮裁定（创建权归属：Guardian 创建）

C师 指出：ACK 只证明 Guardian **在 ACK 那一刻**持有副本，不能证明 `CreateProcessW` 执行时它仍在；检查与创建之间的竞态无法用"再检查一次"消除。本轮因此重做：

- **§5.1 先比较 A/B 再决策**：A = Guardian 建 Job 并亲自 `CreateProcessW`（创建者即持有者，结构性，无 ACK）；B = Scheduler 创建（ACK 只是承诺，结构上无法闭合）。**采用 A**，并列出 A 的代价（Guardian 变创建者、探测移入 Guardian、句柄交接、W5 之前崩溃只能 BLOCKED）。
- **§5.2–§5.4**：句柄白名单/探测/证据位按 A 重写；探测必须在 Guardian 进程内执行；`membership_at_creation_ok` 统一为"Guardian 主证 + Scheduler 独立复核"三态。
- **§5.7**：O1′ 取代 O1；双持有（G+S）与 Job 维度状态机重写。
- **§5.8**：崩溃窗口改为 **W1–W8**，并给出"C师 列出的六个 ACK 窗口 → A 下对应位置"的映射（ACK 已取消）。
- **§5.9**：边界测试改为 **T-R3-10..T-R3-21**（含交接失败注入）。

### 0.1e 第六轮裁定（句柄交接原子性）

C师 指出：Guardian 用 `DuplicateHandle` 把句柄**推进** Scheduler 时，目标句柄可能在 Scheduler 进程里已存在、而 Scheduler 还不知道它的值；Guardian 此时崩溃，Scheduler 就持有一个"未知句柄"，Job 仍被打开、`KILL_ON_JOB_CLOSE` 不一定触发，且无法枚举/关闭。

本轮处理：

- **§5.1.2 改为拉取式交接**：Guardian 只发源句柄值（`handoff_ready`），由 **Scheduler 自己** `DuplicateHandle` 把 Job/进程/管道读端复制进自身进程；值由 S 自己得到，**结构性消灭"未知句柄"**。
- **§5.7 新增 H1–H6 交接不变式**：目标句柄由持有者自己创建；Guardian 交接期间不关源句柄；S 只认自己 dup 并验证过的句柄；账本不替代所有权证明。
- **§5.8 新增 H1–H8 交接窗口**，逐项对应 C师 列的 7 个窗口（含"部分成功"与"双方同崩"）。
- **§5.9 新增 T-R3-22..T-R3-30**：含"未知句柄不变量"与"账本不能替代所有权"两项专门测试。

### 0.1f 第七轮裁定（E1 两路径统一）

C师 指出 §8.1 `release_job` 与 §8.3 Guardian 清理流程的 E1 条件不一致（一处不要求 `TerminateJobObject`，一处要求其返回 TRUE）。本轮统一：

- **§8.3 重写**：E1 拆成「共同判据 C1–C4」+「路径 A 自然退出」+「路径 B 异常终止」+「关闭与放槽顺序」四节。
  - A：**不调用** `TerminateJobObject`，E1 不要求其返回；证据字段含 `path/child_exit_confirmed/child_exit_code/job_active_processes/job_pid_list_len/items/unknown_count` 等。
  - B：**必须调用**并记录返回值；`FALSE` 且树非空 ⇒ `cleanup_failed` 保留槽；`FALSE` 但树已空 ⇒ 重试至 TRUE 或连续 3 次失败后 `cleanup_failed(terminate_call_failed_tree_empty)`，**不得伪造成功**。
  - 两路径共同：C1 `ActiveProcesses==0`、C2 PID 列表为空、C3 `known_set` 全 `gone/pid_reused` 且无 `unknown`、C4 直系子进程 signaled 且退出码≠259；**不再要求 Job 句柄 signaled**。
- **§8.3.4 关闭顺序**：E1 → 关 G 源句柄 → 关 S 副本 → `_release_slot` → 清 `pending_readopt`；顺序违规视为实现错误。
- 同步：§5.4 增加 `exit_path`/`e1_confirmed`；§5.7 H2 补关闭顺序；§8.1 `release_job` 按 `reason` 分流；§12 F-06/F-07/F-25 重写；§14 新增 T-R3-31..35。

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
2. **守护进程也崩了怎么办？** 分两种：守护者单独崩、调度器还活 → 重启守护者并 `adopt_existing`（§8.5），失败则进 `VERIFY_PENDING` 等独立复核；两者都崩 → 句柄全部关闭，内核按 `KILL_ON_JOB_CLOSE` 杀树【实测：最后一个句柄关闭才触发】，但**没有观测证据** ⇒ **`BLOCKED`**，只有可证明的启动纪元变化（重启）能自动解锁，不接受人工声明。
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
3. 调度器/守护者对每个 Job 走**异常终止路径**（§8.3.3）：执行 `TerminateJobObject` 并记录返回值，然后逐个 PID 用 `JobObjectBasicProcessIdList` + `OpenProcess` + `GetProcessTimes`（creation_time 比对）确认退出，并读 `ActiveProcesses==0`。
4. 确认完成后由守护者写一条 E1（`cleanup_complete{path:"terminated", …}`，含全部读数、时间戳、哈希链），**然后**才关闭句柄。
5. 新调度器启动时**必须**为每条活动记录找到对应证据；找不到 → `RECOVERY_BLOCKED`。

代价与取舍：清理不再"免费"（原本靠内核在进程退出时自动做），现在依赖守护者存活。守护者死亡时内核保护仍在（最后一个句柄关闭 → 杀树），但**没有证据**，因此系统进入阻断而不是假装干净。这是刻意的：**可用性服从"不误放行 GPU 任务"**。

---

## 2. 涉及文件与职责

| 文件 | 状态 | 职责 | 关键点 |
| --- | --- | --- | --- |
| `ui/scheduler/models.py` | 改 | `TaskState` 增加 `TERMINATING`；非终态集合；`TaskRecord` 增字段 | 状态语义单一来源 |
| `ui/scheduler/db.py` | 改 | SQLite 迁移（`user_version` 0→2）、`TERMINATING` 持久化、恢复查询、证据字段 | 迁移失败拒绝启动 |
| `ui/scheduler/jobobject.py` | 大改（**由 Guardian 进程使用**） | JobList+HandleList 创建与创建即入 Job、`spawn` 句柄交接（进程/管道读端/Job 副本 dup）、`normal_exit_report()`（D1 三项） | Scheduler 不再调用它创建进程；无 `CREATE_SUSPENDED`、无 `AssignProcessToJobObject` 生产调用 |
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

**R3 的所有权不变式（§5.7 展开，方案 A + 拉取式交接）**：H1 目标句柄只由将持有它的进程自己创建；H2 Guardian 从创建到 E1 全程持 Job 句柄、交接期间不关源句柄；H3 Scheduler 只认自己 dup 并验证过的句柄，未 ack 不得 RUNNING；H4 不存在"持有者不知道值"的句柄；H5 部分交接失败由 Scheduler 关已成功副本、Guardian 终止并确认；H6 账本只是里程碑，不替代所有权证明。它们分别对应"创建原子性 / 所有权连续性 / 退出可证明性"，不得互相替代。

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

### 5.1 创建权与句柄交接（方案 A + 拉取式交接，C师 第六轮裁定）

**创建权**：Guardian 建 Job、Guardian 亲自 `CreateProcessW`（创建者即持有者，结构上无 ACK 竞态；见 §5.1.1 的 A/B 对比）。

**交接权**：句柄**只能由将要持有它的进程自己复制**（拉取式 `DuplicateHandle`）。Guardian 绝不调用 `DuplicateHandle` 把句柄"推"进 Scheduler——那正是本轮要补的洞：push 成功时 Scheduler 进程里已存在一个句柄，但它的值只有 Guardian 知道；Guardian 若在"值送达"之前崩溃，Scheduler 就持有一个**自己不知道的句柄**，Job 仍被打开，`KILL_ON_JOB_CLOSE` 不一定触发，而任何一方都无法枚举/关闭它。

#### 5.1.1 创建权：A vs B（沿用第五轮结论）

| 维度 | A：Guardian 创建（采用） | B：Scheduler 创建（弃用） |
| --- | --- | --- |
| 创建瞬间持有者 | Guardian 自己（同一进程、连续调用） | Scheduler；Guardian 的副本依赖 ACK 承诺 |
| 竞态 | 结构性消除 | ACK 与创建之间有无法消除的窗口 |
| 其余（崩溃处置/交接/登记） | 见下文 | 同上但多一个未封闭窗口 |

#### 5.1.2 交接协议（拉取式）

```
 1  G: CreateJobObjectW → SetInformationJobObject(KILL_ON_JOB_CLOSE) → QueryInformationJobObject 读回
      （LimitFlags 必须是 0x2000）
 2  G: 账本 job_created{token, limit_flags, job_handle_value, guardian_pid} + fsync
 3  G: 账本 spawn_intent{token, argv_sha256, at} + fsync
 4  G: 创建管道（写端可继承）+ NUL 句柄
      CreateProcessW(EXTENDED_STARTUPINFO_PRESENT | JOB_LIST=[job] | HANDLE_LIST=[w,nul])
 5  G: 自核验 GetProcessId / GetProcessTimes / IsProcessInJob / ActiveProcesses
 6  G: 账本 spawn_result{pid, creation_time, job_active, is_in_job} + fsync
 7  G: 账本 handoff_ready{token, guardian_pid, job_handle_value, proc_handle_value,
        pipe_handle_value} + fsync，并把同一内容作为 spawn 响应发给 S
      —— 此时 **G 仍持有全部源句柄**，一个都不关
 8  S: OpenProcess(PROCESS_DUP_HANDLE, guardian_pid) → 对 3 个句柄**逐个自己**执行
        DuplicateHandle(guardian, src, self, &dup, 0, FALSE, DUPLICATE_SAME_ACCESS)
      （顺序：Job → 子进程 → 管道读端；任一失败立即关闭已成功的，转步骤 11）
 9  S: 用**自己刚创建**的句柄立即核验：IsProcessInJob(proc, job)==TRUE、
        ActiveProcesses>=1、GetProcessId(proc)==pid、GetProcessTimes(proc)==creation_time
      （子进程已瞬间退出 ⇒ ActiveProcesses==0 且退出码≠259 ⇒ membership=attested_exited）
10  S: 账本 handoff_ack{token, verified:true, dup_handles:3, at} + fsync（经 G 写入）
      → 任务才允许进入 RUNNING
11  S（失败路径）：关闭本次已成功 dup 的句柄 → 不写 ack → 任务 failed(handoff_failed)
      → G 终止该 Job、独立确认、写 cleanup_complete
```

**关键点**：

- 步骤 8-9 中，**每个句柄的值都由 S 自己得到**（`DuplicateHandle` 的 out 参数），不存在"S 持有但不知值"的句柄。
- G 在步骤 7 之后**不关闭任何源句柄**：它的 Job 句柄要保持到 E1（§5.7 H2）；管道写端在创建后按 §5.6 关闭；读端与子进程句柄在收到 `handoff_ack` 后才关（若一直没 ack，G 自身崩溃时随进程消失，而 S 的副本随 S 崩溃消失——两边都不会留下孤儿）。
- **不许用 `handoff_ready`/`handoff_ack` 账本记录代替所有权证明**：账本只记"准备交接/是否 ack"，真正的所有权证据是"持有者对自己句柄的观测"（`IsProcessInJob`/`ActiveProcesses`/`GetExitCodeProcess`）。

#### 5.1.3 失败关闭

步骤 1-11 任一失败 ⇒ 确认式终止 + 关句柄 + 写证据 + 任务 failed；**不自动回退**挂起/Popen；`membership_at_creation_ok == unknown` 时禁止 RUNNING。

### 5.2 句柄清单与归属（拉取式）

| 句柄 | 创建者 | 持有者 | 值由谁知道 | 关闭时机 |
| --- | --- | --- | --- | --- |
| Job 句柄（源） | G | G | G | **E1 落盘后**（全程不早关） |
| Job 句柄（副本） | **S 自己 dup** | S | S | 任务结束且 E1 后；或 S 崩溃（随进程消失） |
| 子进程句柄（源） | G（`pi.hProcess`） | G | G | 收到 `handoff_ack` 后（或 G 崩溃） |
| 子进程句柄（副本） | **S 自己 dup** | S | S | 任务结束；或 S 崩溃 |
| 管道读端（源） | G | G | G | 收到 `handoff_ack` 后（或 G 崩溃） |
| 管道读端（副本） | **S 自己 dup** | S | S | `SinglePipeLog` 结束时 |
| 管道写端 | G | G（仅创建期间） | G | `CreateProcessW` 返回后立即关（子进程已继承） |
| NUL 句柄 | G | G（仅创建期间） | G | 同上 |

**不存在"隐藏持有者"**：任何一方都不允许把句柄推进对方进程；S 侧的每个句柄都是它在步骤 8 里自己创建、自己记下的。

### 5.3 能力探测（Guardian 进程内，真实 `[w, nul]` 两句柄）

探测位置在 **Guardian**（它才是执行 `CreateProcessW` 的进程）；Scheduler 通过 `hello` 读取结论。

```
Guardian 启动时（不创建进程、不触碰 GPU）：
 1 probe_job=CreateJobObjectW ; SetInformationJobObject(KILL_ON_JOB_CLOSE) ; Query 读回
 2 CreatePipe(&pr,&pw,&sa_inherit) ; SetHandleInformation(pr, INHERIT, 0)
 3 probe_nul=CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ|FILE_SHARE_WRITE,
                         &sa_inherit, OPEN_EXISTING, 0, NULL)
 4 InitializeProcThreadAttributeList(NULL,2,0,&size) → 分配 → Initialize(buf,2,0,&size)
 5 UpdateProcThreadAttribute(JOB_LIST, &probe_job, sizeof(HANDLE))
 6 UpdateProcThreadAttribute(HANDLE_LIST, (HANDLE[2]){pw, probe_nul}, 2*sizeof(HANDLE))
 7 记录每个调用 ret/GetLastError；GetHandleInformation 确认两个句柄可继承
 8 （诊断，不作门禁）用不可继承句柄重试 HANDLE_LIST，记录返回码
 finally: DeleteProcThreadAttributeList ; 关闭 probe_nul/pw/pr/probe_job
```

- 结论经 `hello` 返回：`{custody_mode, probe:{ok, failed_at, error, negative_control, handle_list:["w","nul"]}}`。
- 失败 ⇒ Guardian 拒绝一切 `spawn`，Scheduler 拒绝所有 GPU 任务（不入队、不建进程），`/health` 仍可用；**不降级**。
- 生产与探测唯一差异是命令行；`[w,nul]` 顺序、`cbSize`、继承位、Job 限制位必须逐位一致（T-D2-5）。

### 5.4 证据位（定义统一）

| 证据位 | 谁产生 | 定义 | 落库 |
| --- | --- | --- | --- |
| `probe_ok` | G | §5.3 全流程成功 | `/api/state.custody_probe` |
| `spawn_ok` | G | `CreateProcessW` TRUE | `attempts.spawn_ok` |
| `membership_at_creation_ok` | **G 主证 + S 独立复核** | G 用自己的 Job 句柄查 `IsProcessInJob(child,job)&&ActiveProcesses>=1`；S 用**自己 dup 的**句柄再查同样两项。两者都真 ⇒ `verified`；仅 G 侧真且子进程已退（`ActiveProcesses==0` 且退出码≠259）⇒ `attested_exited`（须带退出码）；任一侧无法执行 ⇒ `unknown` | `attempts.membership_at_creation_ok`（三态） |
| `control_verified` | S | `TerminateJobObject` TRUE 且随后 `ActiveProcesses==0` | `attempts.control_verified` |
| `exit_path` | G | 任务结束方式：`natural_exit`（子进程自然退出，不调 Terminate）或 `terminated`（取消/超时/崩溃/交接失败，必须调 Terminate 且返回 TRUE） | `attempts.exit_path` |
| `e1_confirmed` | G | §8.3.1 的 C1–C4 全真，且路径专属条件满足（自然退出不要求 Terminate 返回；异常终止要求 `terminate_result==true`） | `attempts.e1_confirmed` |

`unknown` 一律禁止进入 RUNNING（`failed(membership_unknown)`）。

### 5.5 失败路径与 LimitFlags 校验

- G 读回 `LimitFlags != 0x2000`（含 breakaway 位）⇒ 拒绝创建，任务 failed。
- 依据：Job 只有 `KILL_ON_JOB_CLOSE` 时孙进程 breakaway 请求仍留在 Job 内；带 `BREAKAWAY_OK` 会真逃出【实测（嵌套 Job 环境）】。
- 失败一律"确认式终止 + 关句柄 + 写证据"，不重试、不换路径。

### 5.6 输入/输出语义

- stdin=`NUL`（G 创建，进白名单）；stdout/stderr=单管道写端（G 创建，进白名单，创建后关闭）。
- 读端：G 持有 → S 在步骤 8 自己 dup → 交给 `SinglePipeLog`（`readline()` 语义不变）。
- S 拿不到读端 ⇒ 该次 spawn 失败（无日志即无输出证据），G 终止并写清理证据。
- 日志 EOF 延迟：确认退出后 3s 无 EOF ⇒ S 强制关读端并记 `log_drain_forced`。

### 5.7 所有权不变式（H1–H6，取代 O1′/O2/O3 中与交接相关的表述）

| 编号 | 不变式 | 保证方式 |
| --- | --- | --- |
| **H1** | **目标句柄只由将持有它的进程自己创建**（拉取式 dup）；任何进程不得把句柄推进另一个进程 | 协议：G 只发源句柄值，S 自己 `DuplicateHandle` |
| **H2** | G 从创建到 E1 落盘全程持有 Job 句柄；交接期间不关源句柄；E1 之后按 §8.3.4 顺序关闭（先 G 源、再 S 副本、最后放槽） | 关闭时机表（§5.2）+ §8.3.4 |
| **H3** | S 只承认"自己 dup 出来并立即验证过"的句柄；未 `handoff_ack` 不得进入 RUNNING | 步骤 9-10 |
| **H4** | 不存在"持有者不知道值"的句柄 | 由 H1 直接推出（每个句柄的创建者=持有者=记录者） |
| **H5** | 部分交接失败：S 关闭已成功的副本 → 不 ack → 报失败；G 终止 + 独立确认 | 步骤 11 |
| **H6** | 账本只记录"意图/结果/里程碑"，**不替代所有权证明**；E1 只来自 G 对自己句柄的观测 | `handoff_ready`/`handoff_ack` 明确标注为非证据 |

**所有权时序（成功路径）**

```
G: CreateJob(limits) → job_created → spawn_intent → CreateProcessW → 自核验
   → spawn_result → handoff_ready(fsync) → 发响应（源句柄值）
S:                                              → 自己 dup ×3 → 自查 → handoff_ack(fsync) → RUNNING
句柄: G 持 job/proc/pipe 源；S 持 3 个副本（值只有 S 知道）
```

### 5.8 崩溃窗口（拉取式交接）：W1–W8 + H1–H8

**创建边界（沿用第五轮）**

| 窗口 | 持有者 | 子进程 | KILL | E1 | 接新任务 | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| W1 请求未达/Guardian 不在 | 无 | 否 | 不适用 | 不需要 | 可 | `interrupted(spawn_not_started)` → NORMAL |
| W2 Job 建好、intent 前 G 崩 | G | 否 | 触发（空 Job） | 不需要 | 可 | `interrupted(custody_aborted_before_spawn)` → NORMAL |
| W3 intent 后、创建前 G 崩 | 无 | 不确定 | 触发 | 不能 | 不可 | `BLOCKED` |
| W4 创建期间 G 崩 | 无 | 可能 | 触发 | 不能 | 不可 | `BLOCKED` |
| W5 创建成功、`handoff_ready` 前 G 崩 | 无 | 是 | 触发 | 不能 | 不可 | `BLOCKED` |
| W6 `handoff_ready` 后、任一 dup 前 G 崩 | G（源仍在，但 G 死） | 是 | 触发 | 不能 | 不可 | `BLOCKED`（S 还没 dup，没有副本） |
| W7 部分 dup 后 G 崩 | G（已死）+ S（部分副本） | 是 | **不触发**（S 持有 Job 副本） | 取决于 S：readopt 成 ⇒ E1；不成 ⇒ 仅 `scheduler_observed` | 复核前不可 | `VERIFY_PENDING` → E1 后 NORMAL；否则 BLOCKED |
| W8 S 与 G 同崩 | 无（S 副本随进程消失） | 可能 | 触发 | 不能 | 不可 | `BLOCKED`；有 intent ⇒ 等 E2 |

**交接边界（本轮新增，逐项对应 C师 列出的 7 个窗口）**

| 编号 | 对应 C师 窗口 | 谁实际持有 Job 句柄 | 未知句柄 | KILL | E1 | 接新任务 | 结论 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **H1** | `DuplicateHandle` 执行前 S 崩 | G | **无**（S 还没 dup） | 不触发 | G 能（S 死后清理） | E1 后 | S 重启读账本 ⇒ `interrupted(handoff_not_started)`；任务 failed |
| **H2** | `DuplicateHandle` 执行中 S 崩 | G | **无**（dup 的句柄属于将死的 S，随进程消失） | 不触发 | G 能 | E1 后 | 同上；**不存在"S 已死但持有未知句柄"** |
| **H3** | dup 成功、目标句柄值登记前 S 崩 | G | **无**（值在 S 手里，S 已死，句柄随进程消失） | 不触发 | G 能 | E1 后 | 同上 |
| **H4** | S 收到句柄、持久化前 S 崩 | G | 无 | 不触发 | G 能 | E1 后 | 同上 |
| **H5** | S 持久化后、发 ack 前 S 崩 | G | 无 | 不触发 | G 能 | E1 后 | 同上；账本无 `handoff_ack`，S 的副本随进程消失 |
| **H6** | G 收到 ack 后、关闭源句柄前 G 崩 | S（副本） | **无** | **不触发**（S 持副本） | S 可 readopt 给新 G 后取得 E1 | 复核前不可 | `VERIFY_PENDING`；新 G `adopt_existing`（同样拉取式）→ E1 → NORMAL；否则 BLOCKED |
| **H7** | 多句柄部分成功 | G + S（部分副本） | **无**（S 知道它 dup 了哪些） | 不触发 | G 能 | 复核前不可 | S 关闭已成功的副本、不 ack ⇒ G 终止 + E1 ⇒ 任务 failed；无残留 |
| **H8** | S 与 G 同崩（含交接期） | 无（副本随进程消失） | **无** | 触发 | 不能 | 不可 | `BLOCKED`（有 intent）；只能等 E2 |

**结论（写死）**

1. **拉取式交接不存在"未知句柄"**：S 侧句柄一律由 S 自己创建；若 S 在创建后崩溃，句柄随进程销毁，不会让某项 `KILL_ON_JOB_CLOSE` 被永久阻止。
2. **G 在交接期间不关闭源句柄**（H2），因此"G 收到 ack 后、关源句柄前崩"（H6）是唯一会留下"G 死、S 独占"的窗口，且可恢复。
3. **`handoff_ready`/`handoff_ack` 不是所有权证明**；W5/W6 的分界仍以"G 的源句柄是否已随进程消失"与"S 是否已成功 dup"为准，账本仅用于判定"是否出现过 dup 尝试"。
4. W3/W4/W5/W6/W8 与 H8 一律 `BLOCKED`；H1–H5、H7 由 G 的清理产 E1；H6 走 `VERIFY_PENDING`。

### 5.9 故障注入测试（T-R3-10..T-R3-30）

**创建边界**

| 编号 | 注入 | 关键断言 |
| --- | --- | --- |
| T-R3-10 | Guardian 不在/不响应 | `CreateProcessW` 调用 0；无 PID；无 `spawn_intent`；`failed(spawn_unreachable)` |
| T-R3-11 | Job 建好、intent 前杀 G（W2） | 无子进程；`interrupted`；NORMAL |
| T-R3-12 | intent 后、创建前杀 G（W3） | `BLOCKED`；无命令解锁 |
| T-R3-13 | 创建期间杀 G（W4） | `BLOCKED`；断言 intent fsync 早于创建；残留 0 |
| T-R3-14 | 创建成功、`handoff_ready` 前杀 G（W5） | `BLOCKED` |
| T-R3-15 | `handoff_ready` 后、dup 前杀 G（W6） | `BLOCKED`；账本无 `handoff_ack` |

**交接边界（本轮新增）**

| 编号 | 注入 | 关键断言 |
| --- | --- | --- |
| T-R3-22 | dup 前 S 崩（H1） | G 持源句柄；S 重启后 `interrupted(handoff_not_started)`；无孤儿 |
| T-R3-23 | `DuplicateHandle` 调用中 S 崩（H2） | 断言 S 侧无残留句柄（进程内句柄计数归零）；G 清理产 E1 |
| T-R3-24 | dup 成功、登记前 S 崩（H3） | 同上；**断言不存在"S 持有但值未登记"的句柄**（注入句柄表快照对比） |
| T-R3-25 | 登记后、ack 前 S 崩（H4/H5） | 同上；任务 failed；G E1 |
| T-R3-26 | ack 后、G 关源句柄前 G 崩（H6） | S 保留副本；`adopt_existing` 后新 G 独立核验 ⇒ E1 ⇒ NORMAL；不成 ⇒ `VERIFY_PENDING` |
| T-R3-27 | 部分交接（Job 成功、进程句柄失败）（H7） | S 关闭已成功副本；G 终止 + E1；任务 `failed(handoff_partial)`；无残留 |
| T-R3-28 | S 与 G 交接期同崩（H8） | `BLOCKED`；只有 E2 能解 |
| T-R3-29 | **未知句柄不变量** | 注入"G 不发送 handoff_ready 直接崩溃"：断言 S 进程内**不存在**任何 Job 句柄（句柄值扫描/计数）；随后关闭 G 的最后句柄，`KILL_ON_JOB_CLOSE` **确实触发** |
| T-R3-30 | **账本不能替代所有权** | 伪造 `handoff_ack` 记录但 S 实际没有句柄 ⇒ 恢复流程必须不认（`VERIFY_PENDING`/`BLOCKED`），且任务不得进 RUNNING |

**共同断言（T-R3-10..30）**：失败路径从不 `AssignProcessToJobObject`；进 RUNNING 必须 `membership ∈ {verified, attested_exited}` 且 `handoff_ack` 已落盘；释放槽必须先有 `guardian_observed` E1（或 E2）；每条记录 PID、creation_time、`ActiveProcesses`、**句柄持有者与句柄值来源**、最终状态；结束无残留进程与悬挂句柄。

## 6. Job Object 进程树管理策略

| 场景 | 策略 |
| --- | --- |
| 正常退出 | 子进程 signaled + 退出码 ≠ 259 + `ActiveProcesses==0`（**不含** Job signaled）→ 判 `success`/`failed` |
| 子进程退出但孙进程残留 | 不判 success、不得写 `path="natural_exit"` 的 E1 → 进 `TERMINATING` → 走异常终止路径（§8.3.3）→ 逐 PID 确认 → 判 `failed`（输出不可信） |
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
| `RECOVERING` | 守护者存活、正在清理旧 Job；或守护者刚重启正在 `adopt_existing` | **拒绝**（等待，有超时） |
| `BLOCKED` | 缺证据且无自动路径（唯一出口见 §8.4/§8.6） | **拒绝**（持久，重启才可能自动解除） |
| `VERIFY_PENDING` | 调度器已自查清理，等守护者 `adopt_existing` 独立复核（R7） | **拒绝**（等复核；复核失败转 `BLOCKED`） |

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
| `hello` | 调度器 | `scheduler_pid`, `creation_time`, `epoch`, `version`, `boot_id`, `uptime` | 记录调度器身份；`OpenProcess(SYNCHRONIZE, scheduler_pid)` 存为 `hScheduler`；比对 `boot_id` 与账本；**返回自身能力探测结果** | `{ok, ledger_tail, guardian_pid, boot_id, uptime, custody_mode, probe{…}, protocol}` |
| `job_create` | 调度器 | `attempt_id`, `job_token` | 由 Guardian `CreateJobObjectW` + 设并读回 `KILL_ON_JOB_CLOSE`（§5.1）；账本 `job_created{token, limit_flags, job_handle_value, guardian_pid}` + fsync | `{ok, token, limit_flags}` |
| `spawn` | 调度器 | `attempt_id`, `token`, `argv`, `cwd`, `env` | Guardian：`spawn_intent` fsync → `CreateProcessW`（`JOB_LIST`+`HANDLE_LIST`）→ 自核验 → `spawn_result` + `handoff_ready{job/proc/pipe 源句柄值}` fsync → 响应；**不执行 DuplicateHandle** | `{ok, pid, creation_time, job_active, is_in_job, src:{job,proc,pipe}, guardian_pid}` |
| `handoff_ack` | 调度器 | `attempt_id`, `verified:true`, `dup_handles:3` | Guardian 核对自己仍持有源句柄、账本无冲突 → 账本 `handoff_ack` + fsync；**ack 之后**才允许调度器进入 RUNNING（由调度器自身逻辑保证） | `{ok, evidence_seq}` |
| `attach_child` | 调度器 | `attempt_id`, `pid`, `creation_time` | 并入 `known_set`（Guardian 侧同时已登记） | `{ok}` |
| `snapshot_processes` | 调度器 | `attempt_id`, `pids:[{pid, creation_time}]` | 合并进 `known_set`（§8.3）；集合变化才写账本 | `{ok, known_count}` |
| `release_job` | 调度器（**仅请求，不下结论**） | `attempt_id`, `reason`, `child_exit_code` | Guardian **独立核验** §8.3.1 的 C1–C4；路径由 `reason` 决定：`normal_exit` ⇒ 不调用 Terminate、不要求其返回；其余 ⇒ 必须调用并记录返回值，`false` 时按 §8.3.3 重试或 `cleanup_failed`。核验通过后**自己**写 E1（`cleanup_complete{evidence:"guardian_observed", path}`）；**不接受调度器提供的任何结论** | `{ok, evidence_seq, path}` |
| `adopt_existing` | 调度器（守护者重启后） | `attempt_id`, `job_token`, `scheduler_pid`, `src_job_handle` | **新 Guardian 自己** `OpenProcess(PROCESS_DUP_HANDLE, scheduler_pid)` → `DuplicateHandle` 到自身（拉取式，值由新 G 得到）→ 账本 `guardian_readopt` + fsync | `{ok, evidence_seq}` |
| `query_job` | 调度器（恢复期/守护者丢失后） | `attempt_id` | 返回 `ActiveProcesses`、`known_set` 逐项判定、句柄是否仍被持有 | `{ok, active, known:[…], held}` |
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


### 8.3 清理与 E1 证据：正常退出 / 异常终止两条路径（C师 第七轮统一）

> 上一版两处判据不一致：§8.1 `release_job` 只要求 `ActiveProcesses==0` + `known_set` 确认 + `unknown==0`；§8.3 清理流程还额外要求 `TerminateJobObject` 返回 TRUE。本节统一为：
> **E1 的充分必要条件是"整棵树已可证明为空"；`TerminateJobObject` 是否调用、返回什么，是路径相关字段，而不是通用门槛。**

**身份采集（`known_set`）**

| 时机 | 采集者 | 内容 |
| --- | --- | --- |
| 创建进程后立即 | G（`spawn` 内）→ 并入 | 直系子进程 `(pid, creation_time)` |
| 运行期间每 1s | S（watchdog 顺带）→ `snapshot_processes` | `BasicProcessIdList` 全量 PID + 每个 PID 的 `creation_time` |
| 发起终止前 | S | 同上一行（确保终止瞬间的集合被看到） |
| 清理时 | G 自己 | 当前 `BasicProcessIdList`，与 `known_set` 合并 |

**逐项判定（R5，两路径共用）**

| 观察 | 判定 | 可否作为"已退出"证据 |
| --- | --- | --- |
| `OpenProcess` NULL + `ERROR_INVALID_PARAMETER(87)` | `gone` | 可 |
| `OpenProcess` NULL + `ERROR_ACCESS_DENIED(5)` | `unknown` | **不可** |
| 其他错误 / `GetProcessTimes` 失败 | `unknown` | 不可 |
| 打开成功、creation_time 相同、仍 `STILL_ACTIVE` | `live` | 不可（需终止后重判） |
| 打开成功、creation_time 不同 | `pid_reused` | 可 |
| 打开成功、creation_time 相同、退出码≠259 | `gone`（附退出码） | 可 |

#### 8.3.1 两路径共同的 E1 判据（全部为真才允许 E1）

| # | 判据 | 采集方式 |
| --- | --- | --- |
| C1 | `QueryInformationJobObject(BasicAccounting).ActiveProcesses == 0` | G 用自己的 Job 句柄，查询必须成功 |
| C2 | `QueryInformationJobObject(BasicProcessIdList)` 列表长度 == 0 | 同上 |
| C3 | `known_set` 每项 `result ∈ {gone, pid_reused}` 且 `unknown_count == 0` | 逐项四分类（上表） |
| C4 | 直系子进程：`WaitForSingleObject(hProc)` == `WAIT_OBJECT_0` **且** `GetExitCodeProcess != STILL_ACTIVE` | G 持有的 `pi.hProcess` |

- **不再要求 Job 句柄 signaled**（D1 已删除该条件）；Job 句柄仅用于 C1/C2 查询与终止。
- **C4 的 `not_applicable`**：仅当"从未创建过子进程"（账本有 `job_created`、无 `spawn_intent`）时允许；此时 C4 记 `not_applicable`，但 C1–C3 仍必须全真，且 E1 的 `path` 只能是 `terminated`（对空 Job 的终止调用必须返回 TRUE）。若 `spawn_intent` 存在，C4 不得记 `not_applicable`。
- C1 与 C2 缺一不可：C1 是计数，C2 是枚举；单靠 C3 不能证明"没有从未被看见的孙进程"。

#### 8.3.2 路径 A：正常退出（子进程自然结束）

- **不调用 `TerminateJobObject`**（`terminate_job_called=false`）；E1 **不要求**该调用返回 TRUE。
- 触发条件：S 观测到子进程退出（`WaitForSingleObject` 有信号）→ 立即请求 G 做独立核验（`release_job{reason:"normal_exit", child_exit_code}`），G 用**自己的**句柄复核 C1–C4。
- E1 完整字段（`path="natural_exit"`）：

```json
{
  "attempt_id": "...", "token": "...", "evidence": "guardian_observed",
  "path": "natural_exit",
  "terminate_job_called": false, "terminate_result": null, "terminate_error": "",
  "child_exit_confirmed": true, "child_exit_code": 0,
  "job_active_processes": 0, "job_pid_list_len": 0,
  "items": [{"pid": 1234, "creation_time": "...", "role": "direct_child",
             "result": "gone", "exit": 0, "error": ""}],
  "unknown_count": 0, "job_limit_flags": "0x2000",
  "guardian_pid": 4321, "boot_id": "...", "at": 1796815000.0,
  "prev_hash": "...", "hash": "..."
}
```

- **如何证明没有残留孙进程**：C1（计数为 0）+ C2（枚举为空）+ C3（每个见过的 PID 都 `gone`/`pid_reused`）。三者同时成立；不靠"子进程退出码为 0"推断。
- **何时允许关句柄/释放槽**：E1 落盘（fsync）之后，按 §8.3.4 的顺序关闭并释放。

#### 8.3.3 路径 B：异常终止（取消 / 超时 / serve_stop / 调度器崩溃 / 交接失败 / 正常退出但残留）

- **必须调用 `TerminateJobObject`** 并记录 `ret` 与 `GetLastError()`。
- 判定规则（C师 第七轮第 4 点）：

| 情况 | 处理 |
| --- | --- |
| `ret == TRUE` 且 C1–C4 全真 | 写 E1（`path="terminated"`） |
| `ret == FALSE` 且树**非空**（C1 或 C2 不满足） | `cleanup_failed{reason:"terminate_failed", terminate_error, active:N}`；保留句柄与槽；每 30s 重试；**不得写 E1** |
| `ret == FALSE` 但树**已空**（C1–C4 全真） | **不得直接判成功**：重试 `TerminateJobObject`（对空 Job 终止应返回 TRUE）；连续 3 次仍 FALSE ⇒ `cleanup_failed{reason:"terminate_call_failed_tree_empty"}`，保留句柄与槽，不释放；`ret` 一旦为 TRUE 且 C1–C4 仍真，才写 E1 |

- E1 完整字段（`path="terminated"`）：

```json
{
  "attempt_id": "...", "token": "...", "evidence": "guardian_observed",
  "path": "terminated",
  "terminate_job_called": true, "terminate_result": true, "terminate_error": "",
  "terminate_elapsed_s": 0.031, "terminate_attempts": 1,
  "child_exit_confirmed": true, "child_exit_code": 1,
  "job_active_processes": 0, "job_pid_list_len": 0,
  "items": [ ... ], "unknown_count": 0, "job_limit_flags": "0x2000",
  "guardian_pid": 4321, "boot_id": "...", "at": 1796815000.0,
  "prev_hash": "...", "hash": "..."
}
```

- `unknown` 的处理（两路径一致）：任一 `unknown` ⇒ 不得 E1，写 `cleanup_failed{reason:"unknown_identity"}`，保留句柄与槽（fail closed）。
- 失败时**不提前释放**：`TERMINATING` 期间槽由 `_running` 持有；`cleanup_failed` 后继续重试，绝不因为"已经调过终止"就放行。

#### 8.3.4 句柄关闭与 GPU 槽释放顺序（两路径相同，违规视为实现错误）

```
1  G 写 E1（含 path 字段）+ fsync
2  G 关闭 Job 源句柄（以及 proc/pipe 源句柄，若仍在）
3  S 关闭自己 dup 的 Job 副本、子进程副本、管道读端
4  S 调 _release_slot() 释放 GPU 槽，写 slot_released 事件
5  S 清 pending_readopt（若该 attempt 曾进入 VERIFY_PENDING）
```

- **顺序不可交换**：先放槽后关句柄、或先关句柄后 E1，都会让"槽已释放但树未证明退出"，属实现错误；测试（T-R3-35）用事件时间戳断言 1<2<3<4。
- 若第 2/3 步关闭失败（句柄无效/重复关闭）⇒ 记录 `close_error`，仍按顺序推进；但第 1 步缺失时不得进入第 4 步。

### 8.4 新调度器的恢复判定（R7：E1 只认守护者观测；R8：可靠启动纪元）

**E1 只允许 `guardian_observed`**

| 证据 | 产生者 | 能否解锁 `BLOCKED` | 内容 |
| --- | --- | --- | --- |
| `E1 ledger_cleanup_complete`（`path` 必填） | **只能是守护者**（`guardian_observed`） | 能 | **两路径都要求** C1 `ActiveProcesses==0`、C2 PID 列表为空、C3 逐 PID 四分类无 `unknown`、C4 子进程 signaled 且退出码≠259（无子进程时为 `not_applicable`，见 §8.3.1）；**路径专属**：`path="natural_exit"` 时 `terminate_job_called=false`、`terminate_result=null`、不要求 Terminate 返回；`path="terminated"` 时 `terminate_job_called=true`、`terminate_result=true`、含 `terminate_error`、`terminate_attempts`、`terminate_elapsed_s`；另含 `guardian_pid`、`boot_id`、`at`、`prev_hash`、`hash` |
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
| 有任务运行、且**调度器已持 Job 副本**（W7/H6），重启守护者成功（≤10s） | 新 Guardian 用 `adopt_existing` **自己**从调度器进程拉取副本（`DuplicateHandle` 到新 G，值由新 G 得到）+ `attach_child` + 立即 `snapshot_processes`；成功 ⇒ 账本 `guardian_readopt`，`guardian_lost=false`，**恢复接活** |
| 有任务运行、重启守护者失败（>10s） | `guardian_lost=true` → 拒绝新 GPU 任务 → 调度器**自己**确认式终止（它持 Job 句柄）→ 账本写 `cleanup_self_reported{by:"scheduler", evidence:"scheduler_observed"}`（**审计，不是 `cleanup_complete`、更不是 E1**）→ 任务 `failed(guardian_lost)` → 状态进 **`VERIFY_PENDING`**：**保持该 Job 句柄不关**，等新守护者 `adopt_existing` 并**独立**复核；复核通过 ⇒ 守护者自己写 `guardian_observed cleanup_complete` ⇒ 才允许 `NORMAL` 与关闭句柄 |
| 有任务运行、但**调度器还没拿到副本**（W4/W5） | 调度器无从接管：Job 句柄随 Guardian 死亡而关闭 → 内核 KILL；无见证 ⇒ 直接 `BLOCKED`（不尝试 readopt） |
| 调度器在处置/等待复核期间也崩溃 | 没有 `guardian_observed` ⇒ 下次启动 **`BLOCKED`**，只能靠 `E2` |

**Job 句柄关闭顺序（R7 第 7 条，必须按此实现）**

```
调度器自查终止成功
  → 不关 hJob（保留在 pending_readopt 集合里）
  → 账本写 cleanup_self_reported（审计，非 E1）
  → 状态 VERIFY_PENDING（不接活）
  → 新守护者 adopt_existing(hJob)（调度器把句柄 dup 给新 Guardian）
  → 守护者独立复核：ActiveProcesses==0 + known_set 逐项 gone/pid_reused + unknown==0
  → 守护者自己写 guardian_observed cleanup_complete
  → 这时才允许：调度器关 hJob、清 pending_readopt、recovery_state=NORMAL
若复核失败或守护者再也起不来 → 句柄不关、状态保持 VERIFY_PENDING/BLOCKED，等 E2
```

**为什么需要 `adopt_existing`**：守护者重启后没有任何旧 Job 句柄（内核对象随旧守护者退出而关闭）。只有调度器仍持有副本时，才能把句柄 dup 给新守护者重建证据链。若调度器也已死，句柄全部消失 → 内核按 `KILL_ON_JOB_CLOSE` 清理【实测：最后句柄关闭才触发】→ 但**无证据** ⇒ `BLOCKED`。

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
| adopt 后、创建进程前 | 活 | adopt 有、无 child | `query_job`：`ActiveProcesses==0`、`known_set` 空 ⇒ 守护者写 E1（`path="terminated"`，C4 记 `not_applicable`，见 §8.3.1）⇒ `NORMAL` |
| 运行中（正常渲染） | 活 | adopt + child + snapshots | 子进程自然退出且 C1–C4 全真 ⇒ `path="natural_exit"` E1（**不调 Terminate**）⇒ `NORMAL`；有残留 ⇒ 转 §8.3.3 |
| `TERMINATING` 中 | 活 | adopt + child + 终止重试 | 守护者继续终止，`terminate_result==true` 且 C1–C4 ⇒ `path="terminated"` E1 ⇒ `NORMAL`（不猜 `cancelled`） |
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
- 执行时走**异常终止路径**（§8.3.3）：`TerminateJobObject` 返回 TRUE 且 C1–C4 全真、写出 `path="terminated"` 的 E1 后，**才清 owner/session**；`FALSE` 或确认不全则进 `terminating`，owner 保留，槽不释放。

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
- 账本记录类型（顺序即语义，缺一条即视为不完整）：`job_created` → `spawn_intent` → `spawn_result` → `handoff_ready` → `handoff_ack` → `process_snapshot`（变更时）→ `cleanup_complete` / `cleanup_failed`；`guardian_readopt` 表示证据链中断后重建（§8.5）；`cleanup_self_reported` 是调度器自查的审计记录（**不是 E1**）。`spawn_intent` 必须 fsync 在 `CreateProcessW` 之前，这是窗口 W2/W3 判定的唯一依据（F-23）。

---

## 12. 失败关闭规则（总表）

| # | 条件 | 动作 |
| --- | --- | --- |
| F-01 | `custody_mode != "joblist"` | 拒绝全部 GPU 任务（不入队、不建进程），`/health` 可用 |
| F-02 | 属性列表/属性任一调用失败（含真实句柄探测失败） | 本次创建失败，`CustodyError`，任务 `failed` |
| F-03 | `LimitFlags != 0x2000` | 拒绝启动该 Job |
| F-04 | `CreateProcessW` 失败 | 清理句柄，任务 `failed`，无残留 |
| F-05 | Guardian `job_create`/`spawn` 失败或无响应 | 本次创建失败（**不创建进程**）；`spawn_intent` 若已写则保留并解释为"未创建"需有 `spawn_result` 缺失 + Guardian 存活证据 |
| F-06 | 正常退出时 C1–C4 任一不满足（含 `unknown>0`、PID 列表非空） | 不得写 E1；转异常终止路径（§8.3.3）；不判 success |
| F-07 | 异常终止后 `TerminateJobObject` 返回 FALSE 且树非空，或树已空但重试 3 次仍 FALSE | `cleanup_failed`；**槽与句柄都保留**；任务 `failed(termination unconfirmed)`；事件 `slot_held`；不得伪造 E1 |
| F-08 | `recovery_state != NORMAL` | 拒绝 GPU 任务（`RECOVERING` 拒绝并等待；`BLOCKED` 持久拒绝） |
| F-09 | 账本缺失/哈希链断/被删改 | `BLOCKED`（**"无记录"不等于"无进程"**） |
| F-10 | 端口归属不符且已 owner | 关闭推理入口，保留现场，审计事件 |
| F-11 | 端口归属不符且未 owner | 不设 owner，终止本次 serve，任务 `failed` |
| F-12 | `serve_infer` 提交 | 拒绝，明确原因，不建进程 |
| F-13 | 调度器不可达（旧五服务侧） | `client.py` 抛 `SchedulerUnavailable`，绝不直连 Tela |
| F-14 | `guardian_lost=true` | 不接新 GPU 任务；已有任务按 §8.5 处置；直到 `adopt_existing` 成功 |
| F-15 | 守护者未恢复且调度器再次崩溃 | 下次启动 `BLOCKED`（无第二见证人） |
| F-16 | 人为删账本/改 DB/`taskkill` 后试图继续 | 不解除 `BLOCKED`；只有 `E1`/`E2` 能解除 |
| F-17 | `known_set` 中存在 `unknown`（拒绝访问 / `GetProcessTimes` 失败 / 其他错误） | 不得产出 `cleanup_complete`；`cleanup_failed(unknown_identity)`；保持 `BLOCKED`/`VERIFY_PENDING` |
| F-18 | 只有 `scheduler_observed` 记录 | 不解锁；进 `VERIFY_PENDING`；必须等守护者独立复核 |
| F-19 | `VERIFY_PENDING` 期间守护者无法复核 | 转 `BLOCKED`；**不关闭**待复核的 Job 句柄 |
| F-20 | `BootIdentifier` 不可读且 `uptime` 无法证明重启 | `E2` 不可用；保持 `BLOCKED`（`boot_identity_unavailable`） |
| F-21 | 墙钟被调整（前调/后调） | 不影响 `E2` 判定；不得因改时间解锁 |
| F-22 | Guardian 不在/不响应 `spawn`（未建 Job 或未写 `spawn_intent`） | 不写 `spawn_intent`、不创建进程；任务 `failed(spawn_unreachable)`；账本无 `job_created` 时可直接判 NORMAL（W1） |
| F-23 | `spawn_intent` 未在 `CreateProcessW` 之前 fsync 成功 | 本次创建失败（不得先创建后记账）；该顺序是 W2/W3 判定的唯一依据 |
| F-24 | 创建后核验（PID/creation_time/`IsProcessInJob`/`ActiveProcesses`）任一项失败 | 确认式终止 + 任务 `failed`；**不得进入 RUNNING**；不得重试为挂起/Popen 路径 |
| F-25 | **句柄交接失败**（进程句柄/管道读端/Job 副本任一 dup 失败） | 走异常终止路径（§8.3.3）：`TerminateJobObject` 返回 TRUE **且** C1–C4 全真后才写 `path="terminated"` 的 E1；**E1 落盘前不释放 GPU 槽**；任务 `failed(handoff_failed)`；**任一条件不满足 ⇒ `cleanup_failed`，保留句柄与槽**；无子进程残留 |
| F-26 | `membership_at_creation_ok == unknown`（Guardian 与调度器两侧无法确证） | 任务 `failed(membership_unknown)`，不得进入 RUNNING |
| F-27 | 任何进程尝试把句柄"推"进另一进程（push 式 dup） | 协议层拒绝；只允许拉取式（目标持有者自己 `DuplicateHandle`） |
| F-28 | 交接部分成功（job 成功、proc/pipe 失败） | S 关闭已成功副本、不写 ack；G 终止 + E1；任务 `failed(handoff_partial)` |
| F-29 | 账本出现 `handoff_ack` 但 S 实际无句柄（伪造/错序） | 不认；任务不得 RUNNING；恢复走 `VERIFY_PENDING`/`BLOCKED`；账本不替代所有权证明 |

---

## 13. 必答问题（重述结论）

**Q1 是否已解决"调度器崩溃后旧进程树无法确认"？**
设计层面：是。证据链只能由守护者产生，且 **E1 必须带路径标识**（§8.3）：
- 两路径共同：C1 `ActiveProcesses==0`、C2 PID 列表为空、C3 逐 PID 四分类且 `unknown_count==0`、C4 子进程 signaled 且退出码≠259（无子进程时 `not_applicable`）；
- `path="natural_exit"`：**不调用** `TerminateJobObject`，记录 `terminate_job_called=false`、`terminate_result=null`，**不要求**其返回值；
- `path="terminated"`：**必须调用** `TerminateJobObject` 且记录 `terminate_result=true`、错误码与重试信息（`terminate_error`/`terminate_attempts`/`terminate_elapsed_s`），`FALSE` 时不得写 E1（§8.3.3）。
新调度器必须凭 `E1`（或 `E2` 重启证据）才恢复调度，`scheduler_observed` 不算证据，无证据即 `BLOCKED`。
**但现在不能宣称已解决**：本轮是设计，护栏代码与实机验证都还没做；仓库当前仍是有缺陷的版本。

**Q2 守护进程也崩了怎么保证不误放行？**
分两种（§8.5）：① **只崩守护者、调度器还活** → 调度器 10s 内重启守护者并 `adopt_existing`（重新 `DuplicateHandle` + 重新 `attach_child` + 立即快照），成功则证据链连续、继续接活；失败则调度器就地确认式终止，但只能写 `scheduler_observed`（**不是 `E1`**）⇒ 进 `VERIFY_PENDING`、**保留 Job 句柄**、不接新任务，等新守护者独立复核后才 `NORMAL`。② **两者都崩** → 句柄全部关闭，内核按 `KILL_ON_JOB_CLOSE` 杀树【实测：最后一个句柄关闭才触发】，但**没有观测证据** ⇒ `BLOCKED`，没有任何命令行/改库/删账本能解锁；只有可证明的启动纪元变化（重启，`E2`）或守护者补写 `guardian_observed` 证据（`E1`）能解除。

**Q3 是否还有生产路径绕过 JobList？**
没有。生产创建只有 §5.1 一条；`suspended_assign`、`Popen` 两条仅测试可用，且 `T-R3-8` 做源码级断言（生产文件不得出现 `CREATE_SUSPENDED`/`AssignProcessToJobObject`/`ResumeThread`）。JobList 不可用时拒绝任务而不是换路。

**Q4 是否存在未确认退出就释放槽的路径？**
没有。`_release_slot()` 是唯一释放入口，要求 `exit_confirmed`；五条路径（正常退出/取消/超时/serve_stop/恢复）全部走它；`terminating` 期间槽显式保留；失败则 `failed(termination unconfirmed)` + 事件 `slot_held`。

---

## 14. 测试矩阵（保留原有全部；新增 76 项）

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
| T-D4-2 | 崩溃 → 证据 → 恢复 | 强杀调度器 ⇒ 守护者清理并写 E1（`path="terminated"`）⇒ 新调度器 `NORMAL` + `interrupted(ledger_cleanup_complete)` |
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
| T-D4-22 | **R7** 保留句柄直到复核 | 自查终止后 `hJob` 仍可查询（`ActiveProcesses` 可读）；新守护者 `adopt_existing` 成功并写 `guardian_observed` 后，`hJob` 才被关闭（断言语柄有效性时间点） |
| T-D4-23 | **R8** 改时间不触发 E2 | 注入系统时间前调 1 小时 / 后调 1 小时（模拟 `GetSystemTime` 跳变）⇒ `boot_identity` 与 `uptime` 都不变 ⇒ **不**解锁，保持原状态 |
| T-D4-24 | **R8** 休眠不触发 E2 | 注入 `BootIdentifier` 相同 + `uptime` 增长 ⇒ 不触发；`BLOCKED` 不被误解除 |
| T-D4-25 | **R8** uptime 无法证明重启 | 注入"当前 `uptime` ≥ 上次记录"（无法区分重启）⇒ `E2` 不可用，保持 `BLOCKED` |
| T-D4-26 | **R8** boot 标识不可读 | 注入 `NtQuerySystemInformation` 失败且 uptime 不回落 ⇒ `blocked_reason="boot_identity_unavailable"`，不自动解锁 |
| T-R3-10 | **R3/W1** spawn 未达 | Guardian 不在/不响应 ⇒ `CreateProcessW` 调用 0、无 PID、无 `spawn_intent`、`failed(spawn_unreachable)` |
| T-R3-11 | **R3/W2** 建 Job 后、intent 前崩 | 无子进程；重启 `interrupted(custody_aborted_before_spawn)`；NORMAL |
| T-R3-12 | **R3/W3** intent 后、创建前崩 | `BLOCKED(spawn_intent_without_result)`；无命令可解锁 |
| T-R3-13 | **R3/W4** 创建期间崩 | `BLOCKED`；断言 `spawn_intent` fsync 早于 `CreateProcessW`；内核 KILL 后残留 0 |
| T-R3-14 | **R3/W5** 创建后、交接前崩 | `BLOCKED`；账本有 `spawn_result`、无 `handoff_ready`/`handoff_ack` |
| T-R3-15 | **R3/W6** 交接后、响应前崩 | S 保留句柄；readopt 成 ⇒ E1 ⇒ NORMAL；不成 ⇒ `VERIFY_PENDING` |
| T-R3-16 | **R3/W7** 运行中崩 Guardian | 同上；期间新任务被拒；`pending_readopt=1` |
| T-R3-17 | **R3/W8** 双崩 | 有 intent ⇒ `BLOCKED`；无 intent ⇒ W2 处理 |
| T-R3-18 | **R3/JobList 失败** | Guardian 侧属性失败 ⇒ `unsupported`、拒绝 GPU 任务、无进程、句柄全关 |
| T-R3-19 | **R3/HandleList 失败** | 同上 + `pw`/`nul` 无泄漏 |
| T-R3-20 | **R3/创建失败** | `CreateProcessW` FALSE ⇒ 无残留、句柄全释放、`failed`、Guardian 写 E1（`path="terminated"`, C4=`not_applicable`） |
| T-R3-21 | **R3/交接失败 → 异常终止路径** | 分别注入 Job 副本、子进程句柄、管道读端三处 dup 失败，逐一断言：① `TerminateJobObject` 返回 **TRUE**；② C1–C4 全部满足（C1 `ActiveProcesses==0`、C2 PID 列表为空、C3 逐项 `gone/pid_reused` 且 `unknown==0`、C4 子进程 signaled 且退出码≠259）；③ Guardian 写入 **`path="terminated"`** 的 E1；④ **E1 落盘前不得 `slot_released`**（事件顺序断言）；⑤ 任务 `failed(handoff_failed)`、账本有 `handoff_failed` 与 `handoff_ok=false`。**反向断言**：注入 `TerminateJobObject=FALSE` ⇒ 不得写 E1，必须 `cleanup_failed`，句柄与 GPU 槽全部保留（`slot_held=true`） |
| T-R3-22 | **R3/H1** dup 前 S 崩 | G 持源句柄；S 重启 `interrupted(handoff_not_started)`；无孤儿 |
| T-R3-23 | **R3/H2** dup 调用中 S 崩 | S 进程内无残留句柄（计数归零）；G 清理产 E1 |
| T-R3-24 | **R3/H3** dup 成功、登记前 S 崩 | 不存在"S 持有但值未登记"的句柄；G E1 |
| T-R3-25 | **R3/H4/H5** 登记后、ack 前 S 崩 | 同上；任务 failed；G E1；账本无 `handoff_ack` |
| T-R3-26 | **R3/H6** ack 后、G 关源句柄前 G 崩 | S 保留副本；新 G `adopt_existing` 拉取 + 独立核验 ⇒ E1 ⇒ NORMAL；不成 ⇒ `VERIFY_PENDING` |
| T-R3-27 | **R3/H7** 部分交接（Job 成功、进程句柄失败） | S 关已成功副本、不 ack；G 终止 + E1；`failed(handoff_partial)`；无残留 |
| T-R3-28 | **R3/H8** 交接期双崩 | `BLOCKED`；只有 E2 能解 |
| T-R3-29 | **R3/未知句柄不变量** | G 不发 `handoff_ready` 即崩 ⇒ S 进程内**无** Job 句柄；关闭 G 最后句柄后 `KILL_ON_JOB_CLOSE` **确实触发** |
| T-R3-30 | **R3/账本≠所有权** | 伪造 `handoff_ack` 但 S 无句柄 ⇒ 不认；不得 RUNNING；`VERIFY_PENDING`/`BLOCKED` |
| T-R3-31 | **E1/A 自然退出无孙进程** | 子进程正常退出、`ActiveProcesses==0`、PID 列表空、`known_set` 全 `gone` ⇒ 取得 E1（`path="natural_exit"`, `terminate_job_called=false`） |
| T-R3-32 | **E1/A 自然退出但有孙进程** | 直系子进程 rc=0 但孙进程仍在 ⇒ C2/C1 不满足 ⇒ **不得**写 E1；转异常终止；确认后按 B 路径写 E1 |
| T-R3-33 | **E1/B 异常终止成功** | 取消/超时 ⇒ `terminate_result==true` + C1–C4 ⇒ 取得 E1（`path="terminated"`） |
| T-R3-34 | **E1/B 终止返回 FALSE 但树已空** | 不得伪造成功：重试至 TRUE 才 E1；连续 3 次 FALSE ⇒ `cleanup_failed(terminate_call_failed_tree_empty)`，槽与句柄保留 |
| T-R3-35 | **E1/顺序** | 两路径都断言事件时间戳 `E1 < 关 G 源 < 关 S 副本 < slot_released`；先放槽后关句柄视为失败 |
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
| W8 | 任务运行中 `taskkill /F` 调度器 | 守护者 20s 内写 E1（`path="terminated"`）；`tasklist` 查不到该 fake 进程；重启 → `NORMAL`、`interrupted(ledger_cleanup_complete)` |
| W9 | 任务运行中同时 `taskkill /F` 调度器与守护者 | 重启 → `BLOCKED`、`gpu_tasks_enabled=false`、`submit` 被拒；**不存在任何命令行开关能解锁**；重启机器 → 自动 `interrupted(boot_reset)` → `NORMAL` |
| W9b | **D4-A**：任务运行中只杀守护者 | 调度器 10s 内重启守护者并 `adopt_existing` 成功；任务继续并 `success`；账本有 `guardian_readopt`；`evidence_quality` 保持 `guardian_observed` |
| W9c | **R7**：杀守护者并禁止其重启，直到调度器自查完成 | 调度器就地终止任务 ⇒ 只有 `scheduler_observed` 审计 ⇒ 状态 `VERIFY_PENDING`、`gpu_tasks_enabled=false`、**`hJob` 仍可查询**；恢复守护者后 `adopt_existing` 独立复核 ⇒ 写 `guardian_observed` ⇒ 才 `NORMAL` 并关句柄 |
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
| **R-16** | 守护者重启后 `adopt_existing` 依赖调度器仍持有句柄 | 中 | 若调度器已死则无法 readopt ⇒ `BLOCKED`；这是刻意设计 |
| **R-17** | 本版设计尚未实现，仓库仍是"挂起→Assign"版本 | 高 | 明确不宣称 R3 已解决；等 C师 批准后按 §17 实施 |
| **R-19** | 权限更高的残留进程会让 `OpenProcess` 一律 `ACCESS_DENIED`（R5） | 中 | 该 attempt 永远得不到 `E1` ⇒ 只能靠 `E2`（重启）；有意 fail closed |
| **R-20** | `NtQuerySystemInformation(SystemBootEnvironmentInformation)` 属非 Win32 正式 API（R8） | 中 | 可能不可用/结构随版本变化；不可用则只走 `uptime` 备层，两层都不成立即 `BLOCKED` |
| **R-21** | `uptime` 备层的"短会话"盲区（R8） | 中 | 若重启后新会话 `uptime` 已超过上次记录，则**无法证明**重启 ⇒ 不自动解锁（安全方向的漏判） |
| **R-22** | `BootIdentifier` 相等但机器做过"快速启动恢复"之外的休眠迁移 | 低 | 休眠不改变 `BootIdentifier`、进程保留 ⇒ 不解锁是正确行为；文档已写明 |
| **R-23** | overlapped 管道实现复杂（R6） | 中 | 取消/关闭/重听路径多，易出竞态；用 T-D4-13/16/17/18/19/20 覆盖，未全部通过前不视为可信 |
| **R-24** | `VERIFY_PENDING` 期间如果守护者迟迟不出现（R7） | 中 | 该状态不接活、句柄不关；演不下去转 `BLOCKED`，最终靠重启 |
| **R-25** | Guardian 成为创建者带来的集中风险（R3/A） | 高 | Guardian 需正确处理 argv/env/管道/句柄交接；任何一处 bug 都可能影响创建。用 T-R3-10..21 与 W6–W16 覆盖，未全绿前不接真实任务 |
| **R-26** | 窗口 W2 的"无 E1 也放行"只靠 `spawn_intent` 的 fsync 顺序 | 高 | 若实现未保证顺序，该例外不成立；T-R3-13/17 会断言顺序，未通过前不得启用该例外 |
| **R-27** | 窗口 W4 中"创建期间崩溃"的内核行为未实测 | 中 | 设计只依赖"已创建则必在 Job 内"，不依赖创建是否完成；由 T-R3-13 覆盖 |
| **R-28** | 拉取式交接要求双方都能 `OpenProcess(PROCESS_DUP_HANDLE)`（R3/H1） | 中 | 同用户下通常成立；若被安全策略拒绝 ⇒ 交接失败、任务 failed，不降级 |
| **R-29** | 源句柄值通过管道传递，同用户进程可见（R3/H1） | 低 | 同用户威胁模型不在范围内（R-10）；不声称防恶意同用户 |
| **R-30** | 拉取式让 S 成为"第二持有者"，G 死后 Job 不会自动被内核清理（R3/H6） | 中 | 这是恢复能力的前提；代价是必须走 `VERIFY_PENDING`/`adopt_existing`，不能靠内核静默清理 |

---

## 17. 实施顺序（C师 批准后执行，按阶段提交）

| 阶段 | 内容 | 提交粒度 | 完成判据 |
| --- | --- | --- | --- |
| P0 | 设计定稿（本文件）+ C师 批复 | 不提交代码 | 批复记录 |
| P1 | `jobobject.py`（Guardian 侧）：JobList + HandleList + NUL stdin + 真实句柄探测（`[w,nul]`）+ §5.1 创建顺序与自核验 + 句柄交接 + D1 三项确认；删除生产挂起路径 | 1 个 commit | T-D2-1..5、T-R3-4..8、T-R3-10/13/18..21、T-D1-1..3 绿 |
| P2 | `db.py`/`models.py`：迁移 v2 + `TERMINATING` 持久化 + `known_set_json`/`evidence_quality`/`boot_id` 列 | 1 个 commit | T-R2-5/6/7 绿；旧库迁移演练 |
| P3 | `guardian.py` + `custody.py`：**overlapped 管道（R6）**、`job_create`/`spawn`（Guardian 创建）、`spawn_intent`/`spawn_result`/`handoff_ready`/`handoff_ack` 落盘、**拉取式交接（H1–H6）**、`release_job` 独立核验、**四分类身份判定（R5）**、账本哈希链 | 1 个 commit | T-D4-1/4/5/6/11/12/13/15..20、T-R3-11/12/14/15/21 绿 |
| P4 | `gpuscheduler.py`：恢复判定（**E1 仅 guardian_observed**、**E2 boot identity（R8）**）、`RECOVERY_BLOCKED`、**删除 `--recovery-ack`**（D4-B）、`_release_slot` 收敛、`/api/custody` | 1 个 commit | T-D4-3/10/21..26 绿；BLOCKED 全路径拒绝 |
| P5 | `gpuscheduler.py`：守护者丢失处置与 `adopt_existing`（D4-A）+ **`VERIFY_PENDING` 与句柄保留（R7）** + `guardian_lost` 门禁 | 1 个 commit | T-D4-7/8/9/22 绿 |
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
| 守护者单独死亡时 `adopt_existing` 的时序（D4-A） | 【未验证】 | T-D4-7/8/9/22 与 W9b/W9c 覆盖 |
| overlapped 管道的取消/关闭/重听（R6） | 【未验证】 | T-D4-17/18/19/20 覆盖 |
| `OpenProcess` 在受保护进程上的错误码分布（R5） | 【未验证】 | T-D4-15/16 覆盖 |

> 以上均为单机单时刻观测；`DuplicateHandle` 副本语义与 `KILL_ON_JOB_CLOSE` 的"最后句柄"行为属微软文档明确保证【文档】，本机只做了同进程内验证【实测】；跨进程复制与崩溃时序仍属【未验证】，由 P3/P4 与 W8/W9 覆盖。
