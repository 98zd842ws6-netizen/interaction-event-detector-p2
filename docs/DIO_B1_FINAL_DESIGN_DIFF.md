# DIO_B1_FINAL_DESIGN — 第七轮修订说明（E1：正常退出与异常终止统一）

配套：`DIO_B1_FINAL_DESIGN.md`（已同步更新）。
基线：`b1-design-review` @ `d090ed8`；代码分支 `b1-scheduler-review` @ `bb2635b` **未动**。
本轮只改两份文档；未改 Python、未跑 Tela、未进 B2、未扩大设计范围。

---

## 一、问题：两处 E1 判据不一致

| 位置 | 旧要求 |
| --- | --- |
| §8.1 `release_job` | `ActiveProcesses==0` + `known_set` 全部确认 + `unknown==0` |
| §8.3 清理流程 | 上述条件 **再加** `TerminateJobObject` 返回 TRUE |

正常退出的任务根本不该调用 `TerminateJobObject`，所以按 §8.3 永远拿不到 E1；按 §8.1 又可能在异常终止时漏掉"终止调用是否真的成功"。

---

## 二、统一后的 E1（§8.3）

### 2.1 共同判据（两条路径都必须满足）

| 编号 | 判据 |
| --- | --- |
| C1 | `QueryInformationJobObject(BasicAccounting).ActiveProcesses == 0`（查询成功） |
| C2 | `QueryInformationJobObject(BasicProcessIdList)` 列表长度 == 0 |
| C3 | `known_set` 每项 `result ∈ {gone, pid_reused}`，`unknown_count == 0` |
| C4 | 直系子进程 `WaitForSingleObject(hProc)==WAIT_OBJECT_0` 且 `GetExitCodeProcess != STILL_ACTIVE` |

- **不再要求 Job 句柄 signaled**（D1 已删除该条件）。
- C1 与 C2 缺一不可：C1 是计数，C2 是枚举；C3 用于"见过的每个进程"的身份确认，不能单独证明"没有从未见过的孙进程"。

### 2.2 路径 A：正常退出

| 问题 | 答案 |
| --- | --- |
| 是否调用 `TerminateJobObject` | **否** |
| E1 是否要求其返回 TRUE | **否**（压根没调用，字段为 `terminate_job_called=false, terminate_result=null`） |
| E1 完整字段 | `path="natural_exit"`、`evidence="guardian_observed"`、`child_exit_confirmed`、`child_exit_code`、`job_active_processes=0`、`job_pid_list_len=0`、`items[]`（逐 PID 四分类）、`unknown_count=0`、`job_limit_flags`、`guardian_pid`、`boot_id`、`at`、`prev_hash`、`hash` |
| 如何证明没有残留孙进程 | C1 + C2 + C3 三者同时；**不靠**"子进程退出码为 0"推断 |
| 何时允许关句柄/释放槽 | E1 落盘（fsync）之后，按 §8.3.4 顺序 |

### 2.3 路径 B：异常终止（取消/超时/serve_stop/调度器崩溃/交接失败/正常退出但残留）

| 情况 | 处理 |
| --- | --- |
| `TerminateJobObject` TRUE 且 C1–C4 全真 | 写 E1（`path="terminated"`, `terminate_result=true`） |
| FALSE 且树非空 | `cleanup_failed{terminate_failed}`；**保留句柄与槽**；每 30s 重试；不写 E1 |
| FALSE 但树已空 | **不得伪造成功**：重试（对空 Job 终止应返回 TRUE）；连续 3 次仍 FALSE ⇒ `cleanup_failed{terminate_call_failed_tree_empty}`；槽与句柄保留；`ret` 变 TRUE 且 C1–C4 仍真才写 E1 |

- 字段在 A 的基础上增加 `terminate_job_called=true`、`terminate_result`、`terminate_error`、`terminate_elapsed_s`、`terminate_attempts`。
- `unknown` 一旦出现，两条路径都不得写 E1（`cleanup_failed{unknown_identity}`），句柄与槽保留。

### 2.4 关闭与释放顺序（两路径相同）

```
E1 落盘 → 关 G 的 Job 源句柄（及 proc/pipe 源）→ 关 S 的副本 → _release_slot → 清 pending_readopt
```

顺序违规（先放槽后关句柄、或先关句柄后 E1）一律视为实现错误；T-R3-35 用事件时间戳断言。

---

## 三、同步修订点（C师 要求逐项）

| 位置 | 改动 |
| --- | --- |
| §5.4 证据位 | 新增 `exit_path`（`natural_exit`/`terminated`）与 `e1_confirmed`（C1–C4 + 路径条件） |
| §5.7 H2 | 补"E1 之后按 §8.3.4 顺序关闭（先 G 源、再 S 副本、最后放槽）" |
| §8.1 `release_job` | 按 `reason` 分流：`normal_exit` 不调用 Terminate、不要求其返回；其余必须调用并记录；核验 C1–C4 后由 G 自己写 E1 |
| §8.3 | 整节重写为 8.3.1 共同判据 / 8.3.2 路径 A / 8.3.3 路径 B / 8.3.4 顺序 |
| §12 F-06 | 改为"C1–C4 任一不满足 ⇒ 不写 E1，转异常终止路径" |
| §12 F-07 | 改为"FALSE 且树非空，或树空但重试 3 次仍 FALSE ⇒ `cleanup_failed`，槽与句柄保留，不得伪造 E1" |
| §12 F-25 | 交接失败走异常终止路径：Terminate TRUE + C1–C4 全真才写 E1 |
| §14 | 新增 T-R3-31..T-R3-35 |

---

## 四、新增测试（§14）

| 编号 | 断言 |
| --- | --- |
| T-R3-31 | 自然退出、无孙进程 ⇒ 取得 E1（`path=natural_exit`, `terminate_job_called=false`） |
| T-R3-32 | 自然退出但孙进程残留 ⇒ **不得** E1；转异常终止，确认后按 path=terminated 写 E1 |
| T-R3-33 | 取消/超时终止成功 ⇒ `terminate_result=true` + C1–C4 ⇒ 取得 E1 |
| T-R3-34 | Terminate 返回 FALSE 但树已空 ⇒ 不得伪造成功；重试至 TRUE 才 E1；3 次失败 ⇒ `cleanup_failed` 且槽/句柄保留 |
| T-R3-35 | 两路径都断言顺序：`E1 < 关 G 源 < 关 S 副本 < slot_released` |

---

## 五、尚未实现 / 尚未实测

| 项 | 状态 |
| --- | --- |
| C1–C4 代码实现与 E1 字段落库 | 未实现 |
| `TerminateJobObject` 对空 Job 返回 TRUE 的行为 | 文档语义；**本轮未实测** |
| 连续 3 次 FALSE 的重试策略 | 仅设计 |
| 自然退出无孙进程 / 有孙进程两条实机路径 | 仅设计 |
| 事件顺序（E1 < 关源 < 关副本 < 放槽） | 仅设计 |

**不宣称 R3 已解决**：设计、代码、模拟测试、实机验证四类证据互不替代；本轮只推进第一类。

---

## 六、章节索引

| 内容 | 章节 |
| --- | --- |
| 第七轮摘要 | §0.1f |
| 创建/交接（前两轮） | §5.1–§5.9 |
| 证据位（含 `exit_path`/`e1_confirmed`） | §5.4 |
| H2 关闭顺序 | §5.7 |
| E1 共同判据 / A / B / 顺序 | §8.3.1–§8.3.4 |
| `release_job` 分流 | §8.1 |
| 失败关闭 F-06/F-07/F-25 | §12 |
| 测试 T-R3-31..35 | §14 |

---

## 八、本轮（E1 全文一致性）改动

### 8.1 §8.4 的 E1 证据表

原件只有"终止返回值、逐 PID 分类、ActiveProcesses==0、unknown==0、哈希链"，没有区分路径。现改为：

- `E1 ledger_cleanup_complete`（**`path` 必填**）：两路径都要求 C1–C4；`path="natural_exit"` 记 `terminate_job_called=false`、`terminate_result=null`、不要求 Terminate 返回；`path="terminated"` 记 `terminate_job_called=true`、`terminate_result=true`、`terminate_error`、`terminate_attempts`、`terminate_elapsed_s`；共同字段含 `guardian_pid`、`boot_id`、`at`、`prev_hash`、`hash`。
- `scheduler_observed` 行保持不变（不是 E1）。

### 8.2 §13 Q1

重写为三条：E1 必须带路径标识；自然退出不要求 Terminate 返回；异常终止必须返回 TRUE。并明确两路径都要 C1–C4 与完整身份核验（含 `unknown_count==0`）。

### 8.3 §8.3.1 增补 C4 的 `not_applicable`

"从未创建过子进程"（有 `job_created`、无 `spawn_intent`）时 C4 可记 `not_applicable`，但 C1–C3 仍须全真，且 `path` 只能是 `terminated`（空 Job 的终止调用必须返回 TRUE）；`spawn_intent` 存在时不得用 `not_applicable`。

### 8.4 全文扫描结果（`E1` / `cleanup_complete` / `TerminateJobObject`）

发现并修正 6 处"把异常终止条件套到自然退出"或反向的描述：

| 位置 | 原文问题 | 修正 |
| --- | --- | --- |
| §1.2 步骤 3-4 | "调度者对每个 Job 执行 TerminateJobObject…写 cleanup_complete" 未区分路径 | 标注为异常终止路径（§8.3.3），E1 写 `path="terminated"` |
| §6 进程树策略表 | "子进程退出但孙进程残留 → TerminateJobObject → 判 failed" 未说明不得写 natural_exit E1 | 补"不得写 `path="natural_exit"` 的 E1，转 §8.3.3" |
| §8.7 两行 | "运行中（正常渲染）…守护者终止…⇒ NORMAL" 把自然退出写成终止 | 改为自然退出且 C1–C4 ⇒ `path="natural_exit"`（不调 Terminate）；有残留 → §8.3.3 |
| §9.2 serve_stop | 引用"§7.2 的三项 + TerminateJobObject 返回值"（§7.2 是正常退出） | 改为走 §8.3.3，写 `path="terminated"` 的 E1 后才清 owner |
| §11 账本类型 | 仍写 `handoff`（上一轮已拆成 `handoff_ready`/`handoff_ack`） | 改为 `handoff_ready` → `handoff_ack` |
| §14 T-R3-20 / T-D4-2 / W8 | 写 `cleanup_complete(no_child)` 等未带 path | 补 `path="terminated"`（空 Job 场景 C4=`not_applicable`） |

扫描结论：修正后，全文没有任何"自然退出要求 Terminate 返回 TRUE"或"异常终止不记录 Terminate 结果"的表述；`TerminateJobObject` 的每一处出现都能对应到 §8.3.2（明确不调用）或 §8.3.3（必须调用）之一。

### 8.5 未实现 / 未实测（沿用）

E1 字段落库、C4 的 `not_applicable` 分支、空 Job 上 Terminate 返回 TRUE 的行为、两条自然退出路径、顺序断言——全部仅设计。
---

## 九、本轮（T-R3-21 对齐异常终止路径）改动

### 9.1 §14 T-R3-21 重写

原行只写"dup 失败 ⇒ Guardian 终止并写 `cleanup_complete`"，没有约束终止返回值、C1–C4、路径标识与槽释放顺序。现改为逐条断言：

1. `TerminateJobObject` 返回 **TRUE**；
2. C1–C4 全部满足（C1 `ActiveProcesses==0`、C2 PID 列表为空、C3 逐项 `gone/pid_reused` 且 `unknown==0`、C4 子进程 signaled 且退出码≠259）；
3. Guardian 写 **`path="terminated"`** 的 E1；
4. **E1 落盘前不得 `slot_released`**（事件顺序断言）；
5. 任务 `failed(handoff_failed)`，账本有 `handoff_failed` 与 `handoff_ok=false`；
6. 反向注入 `TerminateJobObject=FALSE` ⇒ 不得写 E1，必须 `cleanup_failed`，**句柄与槽全部保留**（`slot_held=true`）。

注入点覆盖三处 dup：Job 副本、子进程句柄、管道读端（而不是只测一处）。

### 9.2 §12 F-25 同步

补两点与 T-R3-21 对齐：E1 必须是 `path="terminated"`；**任一条件不满足 ⇒ `cleanup_failed`，保留句柄与槽**（原行只说"未取得 E1 前不放槽"，没有明确失败归类）。

### 9.3 一致性核对

| 对照项 | §8.3.3 | T-R3-21 | F-25 | 结论 |
| --- | --- | --- | --- | --- |
| 交接失败属于异常终止路径 | 标题中已列 | 是 | 是 | 一致 |
| Terminate 必须 TRUE | `ret == TRUE` 才写 E1 | 是 | 是 | 一致 |
| C1–C4 必须全真 | 是 | 是 | 是 | 一致 |
| E1 带 `path="terminated"` | 是 | 是 | 是 | 一致 |
| E1 前不放槽 | §8.3.4 顺序 | 是 | 是 | 一致 |
| 失败归类 `cleanup_failed` 且保留 | 是 | 是（反向断言） | 是 | 一致 |

未实现 / 未实测：本条测试仍只是设计；三处 dup 注入与事件顺序断言要等实现后才能跑。