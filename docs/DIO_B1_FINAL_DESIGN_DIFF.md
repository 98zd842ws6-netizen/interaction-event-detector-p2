# DIO_B1_FINAL_DESIGN — 修订差异说明 / 风险清单 / 实施与验收顺序

配套文件：`DIO_B1_FINAL_DESIGN.md`（最终设计）。本文是该设计的**差异与结论摘要**，供 C师 快速审阅。
基线：`b1-scheduler-review` @ `bb2635bf371a7c54f9e2dbae2bcc085eadb2bc21`。
本阶段未改项目源码、未改旧五服务、未运行 Tela、未做 GPU 生成、未提交 commit。

---

## 一、D1–D6 逐条差异

### D1 正常退出确认语义

| | 上一版 | 本版 |
| --- | --- | --- |
| 判据 | 子进程 signaled + 退出码 + `ActiveProcesses==0` **+ `WaitForSingleObject(h_job)==WAIT_OBJECT_0`** | **删除** Job signaled 一条；只保留前三项 |
| Job 句柄用途 | 兼作退出证据 | 只用于 `TerminateJobObject`、`QueryInformationJobObject`、`KILL_ON_JOB_CLOSE` 兜底、崩溃清理 |
| 孙进程残留 | 进 `terminating` → 确认 → `failed` | 同左（不变），并明确"确认完成前不得关闭 Job 句柄" |

理由（写进 §7.2）：Job 句柄 signaled 只反映该 Job 的计数状态，不区分"从未创建进程""直系子进程退出码""是否还有进程"。空 Job 在创建后也可能处于 signaled 状态，用它当判据会在**没有任何进程证据时通过**。

### D2 能力探测

| | 上一版 | 本版 |
| --- | --- | --- |
| 探测内容 | 只 `InitializeProcThreadAttributeList`（甚至只取尺寸） | 建临时 Job → 初始化属性列表 → **真的** `UpdateProcThreadAttribute(JOB_LIST)` → **真的** `UpdateProcThreadAttribute(HANDLE_LIST)` → 检查每个返回值与 `GetLastError` → 释放属性列表与临时 Job |
| 探测失败 | `unsupported` + 拒绝任务 | 同左，并明确**不得**回退 `Popen→Assign`、**不得**回退 `CREATE_SUSPENDED→Assign`；`/health` 与诊断接口仍可用 |
| 生产路径 | 未强调 | 明确：**每次创建都必须重做完整属性配置与错误检查**，探测只决定"是否接活" |
| 证据粒度 | 一个 `custody_ok` | 拆成四个独立证据位并落库：`probe_ok` / `spawn_ok` / `membership_at_creation_ok`（三态）/ `control_verified` |

### D3 标准输入与句柄白名单

| | 上一版 | 本版 |
| --- | --- | --- |
| stdin | 未设置 | 显式 `hStdInput = NUL`（`CreateFileW("NUL", GENERIC_READ, …, &sa_inherit, …)`），并加入 `HANDLE_LIST` |
| 白名单内容 | 1 项（管道写端） | 2 项（管道写端 + NUL 读端）；读端、Job 句柄、SQLite/日志/守护者管道句柄全部不继承 |
| 释放顺序 | 概述 | 逐场景表（§4.4）：成功、Job 配置失败、属性失败、创建失败、身份失败、确认成功、确认卡死、崩溃 |
| 日志阻塞 | 未讨论 | 新增规则：确认退出后若 3s 内无 EOF，父进程强制关闭读端并记 `log_drain_forced`；日志不是安全条件，不得因此拒绝确认 |

### D4 崩溃恢复（本轮最大改动，**推翻上一版推理**）

| | 上一版 | 本版 |
| --- | --- | --- |
| 推理 | 调度器崩溃 → Job 句柄关闭 → 内核 `KILL_ON_JOB_CLOSE` 杀树 → 新调度器标 `INTERRUPTED` 继续 | 该推理**不成立**：`INTERRUPTED` 不是退出证据 |
| 机制 | 无守护者 | **守护进程持有 Job 句柄副本**（`DuplicateHandle`）→ 调度器崩溃时内核**不会**杀树（没有假象）→ 守护者按进程句柄判死 → `TerminateJobObject` → 逐 PID `creation_time` 复核 + `ActiveProcesses==0` → 写 `cleanup_complete` 证据 → 关副本 |
| 新调度器 | 直接恢复 | 必须凭证据恢复：`cleanup_complete` + 哈希链 + PID 复核；否则 `RECOVERY_BLOCKED` |
| 守护者崩溃 | 未定义 | 内核保护仍在（最后句柄关闭才杀树【实测】），但**无证据** ⇒ `RECOVERY_BLOCKED`；只能人工 ack（审计写明"未观测"） |
| 新增状态 | — | `recovery_state ∈ {NORMAL, RECOVERING, BLOCKED}` + `gpu_tasks_enabled` |
| 新增协议 | — | 命名管道 7 条命令（hello / adopt_job / attach_child / release_job / query_job / cleanup_status / heartbeat），5s 超时，失败 fail closed |
| 新增证据 | — | `custody_ledger.jsonl`（fsync + 哈希链），记录终止返回值、逐 PID 身份与退出、`ActiveProcesses`、守护者身份、boot_time |

关键实测支撑：`DuplicateHandle` 副本存在时关掉一个句柄，子进程仍活；**关闭最后一个句柄**才死【实测】。因此"守护者持有副本"确实能让树在调度器崩溃后存活到被显式清理——而不是靠内核在崩溃瞬间静默处理。

### D5 serve 端口归属

| | 上一版 | 本版 |
| --- | --- | --- |
| 枚举 | 单次 `GetExtendedTcpTable`（IPv4 为主） | IPv4 + IPv6 两张表，按端口取**全部**监听记录（含 `0.0.0.0`/`::` 通配） |
| 判定 | `IsProcessInJob`（或 PID 相等） | 每个监听 PID：**一次** `OpenProcess(QUERY_LIMITED|SYNCHRONIZE)`，用**同一句柄**做 `GetProcessTimes` + `IsProcessInJob` |
| 复用防护 | 未提 | 存 `(pid, creation_time)`；watchdog 复查时三项同时比对（PID、creation_time、Job 归属） |
| 不符处理 | 不设 owner | 未 owner：不设 owner + 终止本次 serve；已 owner：**关闭推理入口 + 审计事件 + 保留现场不自动杀** |
| 能力边界 | 未明说 | 明说：`IsProcessInJob` 只能证明"属主属于本 Job"，不能证明它就是预期服务进程，也不能防同 Job 内抢绑 |

### D6 广告面

| | 上一版 | 本版 |
| --- | --- | --- |
| `supported_operations()` | 含 `serve_infer` | 只返回 `IMPLEMENTED_OPERATIONS = ("render","serve_start","serve_stop")` |
| 拒绝原因 | `serve_infer` 可能得到"未实现"或"未知操作" | 受理面保留内部映射，提交 `serve_infer` 必返回 `"serve_infer HTTP transport not implemented; operation unavailable"` |
| `/api/operations` | 只有列表 | 列表 + `unavailable{"serve_infer": "HTTP transport not implemented"}` |

---

## 二、测试编号变化（防止审阅时对不上）

| 上一版编号 | 本版编号 | 内容 |
| --- | --- | --- |
| T-R2-5..8 | T-D1-1、T-D1-2、T-D1-3、T-R2-5..7 | 正常退出确认独立为 T-D1-*；`TERMINATING` 持久化留 T-R2-5..7 |
| T-R3-7（不支持探测） | T-D2-1/T-D2-2/T-D2-3 | 拆成"探测成功/探测失败/生产重做检查"三项 |
| T-R3-4..6 | T-R3-4..6（不变） | JobList 创建即入 Job / HandleList / breakaway |
| T-R3-8（无降级） | T-R3-8（不变） | 源码级断言 |
| T-R3-9 | T-R3-9（新增） | 日志不永久阻塞（D3 第 4 项） |
| T-R4-4..6 | T-R4-7..10 | 端口占用 / launcher / PID 复用 / watchdog 变化 |
| — | T-D4-1..6 | 守护者与崩溃恢复六项 |
| — | T-R4-11 | serve_stop FIFO 顺序 |
| T-R1-4 | T-R1-4（不变） | 广告面 |

**没有删除任何既有测试**；T-R3-1 改写（不是删除），在测试名标 `[rewritten for JobList]`。

---

## 三、仍未解决的风险清单

| 编号 | 风险 | 级别 | 现状 |
| --- | --- | --- | --- |
| R-01 | 本机处于嵌套 Job，breakaway 与句柄语义不能直接外推到"无父 Job 的桌面会话" | 高 | 设计已标注；需 W6-W12 在真实桌面重跑 |
| R-02 | JobList 是 Win10 1607+ 特性，老系统/策略禁用时不可用 | 中 | `unsupported` → 拒绝任务，不降级 |
| R-03 | 文档（未设 `BREAKAWAY_OK` → 请求 breakaway 失败）与本机观测（创建成功但仍在 Job 内）不一致 | 中 | 按"仍在 Job 内"设计，不依赖错误码 |
| R-04 | 守护者崩溃后无观测证据 | 高 | `RECOVERY_BLOCKED` + 人工 ack；有意以可用性换安全 |
| R-05 | 人工 ack 依赖文档语义（未观测） | 高 | 审计事件如实写 `kernel_kill_on_job_close_unobserved` |
| R-06 | 同 Job 内的其他进程抢占端口是盲区 | 中 | 文档明示，不声称能防 |
| R-07 | `TERMINATING` 期间崩溃后最终状态只能记 `interrupted` | 低 | 不猜用户意图 |
| R-08 | 孙进程持日志管道写端导致 EOF 延迟 | 低 | grace 3s 强制关读端 + 事件 |
| R-09 | 账本被删除/篡改 | 中 | 哈希链断裂 → `BLOCKED`，无跳过开关 |
| R-10 | 同用户恶意进程互杀（非安全边界） | 中 | 不在威胁模型内，明确声明 |
| R-11 | 真实 Tela 在托管下的 CUDA/显存行为未验证 | 高 | 属 B2，不声称 |
| R-12 | 跨进程 `DuplicateHandle` 与崩溃时序未在本机验证 | 高 | 属【未验证】，由 P3/P4 与 W8/W9 覆盖 |
| R-13 | 未实现前，仓库仍是"挂起→Assign"版本，逃逸窗口仍存在 | 高 | 明确不宣称 R3 已解决 |

---

## 四、实施顺序与验收顺序

**实施**（C师 批准后，每阶段一个 commit）：P1 jobobject（JobList/HandleList/stdio/四证据位/D1）→ P2 db/models（迁移 v2 + TERMINATING）→ P3 guardian/custody（协议、清理、账本）→ P4 gpuscheduler（恢复判定、BLOCKED、`_release_slot` 收敛）→ P5 netinfo + serve 端口归属 + stop FIFO → P6 广告面 → P7 文档 → P8 全量回归 → P9 实机 W6-W12。

**验收**：静态断言 → D1/D2/D3 单元 → D4 五场景矩阵 + 账本完整性 → D5 五项 + stop FIFO → 原有 33 项回归 → 实机 W6-W12 → 交付（commit 清单、测试原文、旧服务 SHA256、残留风险）。

---

## 五、四个必答问题（结论）

1. **是否已解决"调度器崩溃后旧进程树无法确认"？**
   设计已解决（守护者持句柄 + 主动清理 + 证据链 + 无证据即 BLOCKED）；**实现与实机验证未做，所以现在仍不能宣称已解决**，仓库当前版本仍是未封闭的 R3。
2. **守护进程也崩了怎么保证不误放行？**
   最后句柄关闭触发内核 `KILL_ON_JOB_CLOSE`【实测】，但无证据 ⇒ 新调度器 `RECOVERY_BLOCKED`，拒绝所有 GPU 任务；只能人工 ack，且审计写明"依赖文档保证、未观测"。
3. **是否仍有生产路径绕过 JobList？**
   没有。生产创建唯一；`suspended_assign`/`Popen` 仅测试可用，T-R3-8 做源码级断言。
4. **是否存在未确认退出就释放槽的路径？**
   没有。`_release_slot()` 唯一出口且要求完整确认；`terminating` 期间槽显式保留；五条路径全部收敛；未确认即 `failed(termination unconfirmed)` + `slot_held` 事件。
