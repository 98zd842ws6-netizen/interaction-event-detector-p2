# DIO_B1_FINAL_DESIGN — 第五轮修订说明（R3 创建权归属 A/B 与崩溃窗口）

配套：`DIO_B1_FINAL_DESIGN.md`（已同步更新）。
基线：`b1-design-review` @ `49e54ba`；代码分支 `b1-scheduler-review` @ `bb2635b` **未动**。
本轮只改两份文档；未改 Python 源码、未进 B2、未运行 Tela、未做 GPU 生成。

---

## 一、C师 阻断问题的处理

C师 指出：ACK 只证明 Guardian **在 ACK 那一刻**持有副本；Guardian 在 ACK 后、`CreateProcessW` 前崩溃时，Scheduler 仍会创建——**O1 不成立**，而且"每秒检查 / ACK 超时 / ACK 后立即检查"都消灭不了检查与动作之间的竞态。

**处理：承认该竞态不可用检查消除，直接改变创建权归属。** §5.1 先做 A/B 对比，结论是 **A（Guardian 创建）**：

- 创建者与持有者是同一个进程、同一段连续调用：`CreateJobObjectW`（Guardian）→ 设/读回限制 → Guardian 自己 `CreateProcessW(JOB_LIST)`，中间不释放句柄、不依赖任何 ACK/许可。
- **ACK 这一步被整个删掉**：不再有"先许可、后创建"的窗口，因为创建本身就在持有者手里发生。
- 代价如实列出：Guardian 变创建者（`jobobject.py` 由 Guardian 使用）、能力探测必须移入 Guardian、创建后要把进程句柄/管道读端/Job 副本 dup 给调度器、W5 之前崩溃只能 `BLOCKED`。

方案 B 保留在对比表里，但明确不作为实现选择：它无法把"创建瞬间有第二见证人"从事后检查变成结构事实。

---

## 二、A 方案的创建时序（§5.7）

```
G: CreateJob + limits(readback) → spawn_intent(fsync) → CreateProcessW(JobList)
 → 自核验(PID / creation_time / IsProcessInJob / ActiveProcesses)
 → dup(进程句柄, 管道读端, Job 副本) 给 S → spawn_result + handoff(fsync) → 响应
S: 收到副本 → 独立复核(同样四项) → RUNNING
```

不变式改为：
- **O1′**：创建瞬间持有者 = 创建者 = Guardian（结构性）；
- **O2**：创建成功后 S+G 各持一份，任一方存活 Job 即存活；
- **O3**：句柄只在 `guardian_observed` E1 落盘后才全部关闭。

---

## 三、崩溃窗口表（§5.8，交付要求）

| 窗口 | 持有者 | 子进程 | KILL 触发 | 有 E1 | 接新任务 | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| W1 请求未达/Guardian 不在 | 无 | 否 | 不适用 | 不需要 | 可 | `interrupted(spawn_not_started)` → NORMAL |
| W2 Job 建好、intent 前崩 | G | 否 | 触发（空 Job） | 不需要 | 可 | `interrupted(custody_aborted_before_spawn)` → NORMAL |
| W3 intent 后、创建前崩 | 无 | 不确定 | 触发（空 Job） | 不能 | 不可 | `BLOCKED(spawn_intent_without_result)` |
| W4 创建期间崩 | 无 | 可能 | 触发 | 不能 | 不可 | `BLOCKED` |
| W5 创建成功、交接前崩 | 无 | 是 | 触发 | 不能 | 不可 | `BLOCKED` |
| W6 交接后、响应前崩 | G + S | 是 | 不触发 | readopt 成 ⇒ 可 | 复核前不可 | `VERIFY_PENDING` → E1 后 NORMAL；否则 BLOCKED |
| W7 运行中崩 | G + S | 是 | 不触发 | 同上 | 同上 | 同上 |
| W8 双崩 | 无 | 可能 | 触发 | 不能 | 不可 | `BLOCKED`；只能等 E2 |

**C师 列出的六个 ACK 窗口 → A 下的位置**（ACK 已取消）：

| C师 原窗口 | A 下对应 |
| --- | --- |
| ACK 发送后 Guardian 立即崩溃 | W1/W2（尚无 intent ⇒ 可证明未创建 ⇒ NORMAL） |
| Scheduler 收到 ACK 后 Guardian 崩溃 | W3（有 intent、无 result ⇒ BLOCKED） |
| `CreateProcessW` 调用前 Guardian 崩溃 | W3 |
| `CreateProcessW` 正在执行时 Guardian 崩溃 | W4 |
| `CreateProcessW` 成功后、身份核验前 Guardian 崩溃 | W5（未交接）/ W6（已交接） |
| Scheduler 与 Guardian 同时崩溃 | W8 |

**写死的判据**：W5/W6 的分界是 `handoff` 账本记录；W3/W4/W5/W8 一律 `BLOCKED`（KILL 触发不等于有人看见树退出）；W6/W7 的恢复要求 Scheduler **保留** Job 句柄直到新 Guardian 独立核验，期间崩溃则退化为 W8；W2 的"可证明未创建"依赖 `spawn_intent` 的 fsync 顺序。

---

## 四、两处一致性修正（C师 第四节）

### 4.1 `membership_at_creation_ok` 的定义统一

§5.1 与 §5.4 现在用同一句话定义：**Guardian 主证 + Scheduler 独立复核**。两者都用各自持有的 Job 句柄执行 `IsProcessInJob(child, job)==TRUE` 且 `ActiveProcesses>=1`；三态：

| 值 | 条件 |
| --- | --- |
| `verified` | Guardian 与 Scheduler 两侧都为真 |
| `attested_exited` | Guardian 侧为真，但子进程已瞬间退出（`ActiveProcesses==0` 且退出码≠259），必须带退出码 |
| `unknown` | 任一侧无法执行/失败 ⇒ 任务 `failed(membership_unknown)`，**不得进入 RUNNING** |

### 4.2 `release_job` 不再接受调度器的结论

- 旧版 `release_job` 带 `report`，并可能写 `cleanup_complete{by:"scheduler"}` —— 这违反"Guardian 必须独立核验"。
- 新版：`release_job{attempt_id, reason}` 只是**请求**；Guardian 自己查 `ActiveProcesses==0` + `known_set` 逐项四分类（无 `unknown`）后，**自己**写 `cleanup_complete{evidence:"guardian_observed"}`。
- 调度器自查终止只能写 `cleanup_self_reported{by:"scheduler", evidence:"scheduler_observed"}`，它是审计记录，**不是** `cleanup_complete`，**不是 E1**，不解锁 `BLOCKED`。
- 与 R7 的关系：`scheduler_observed` 仅用于"Guardian 已死、就地终止"这一路径，并强制进入 `VERIFY_PENDING`。

---

## 五、测试设计（§5.9，T-R3-10..T-R3-21）

| 编号 | 注入 |
| --- | --- |
| T-R3-10 | Guardian 不在/不响应 `spawn`（无子进程、无 intent） |
| T-R3-11 | Job 建好、intent 前杀 G（W2） |
| T-R3-12 | intent 后、创建前杀 G（W3）⇒ BLOCKED |
| T-R3-13 | 创建期间杀 G（W4）⇒ BLOCKED；断言 intent fsync 早于创建 |
| T-R3-14 | 创建成功、交接前杀 G（W5）⇒ BLOCKED |
| T-R3-15 | 交接后、响应前杀 G（W6）⇒ readopt / VERIFY_PENDING |
| T-R3-16 | 运行中杀 G（W7） |
| T-R3-17 | 双杀（W8） |
| T-R3-18 | Guardian 侧 `JOB_LIST` 失败 |
| T-R3-19 | Guardian 侧 `HANDLE_LIST` 失败 |
| T-R3-20 | `CreateProcessW` 返回 FALSE |
| T-R3-21 | 句柄交接失败（进程句柄/管道读端/Job 副本任一 dup 失败） |

每条记录：PID、creation_time、Job `ActiveProcesses`、句柄持有者、最终状态；共同断言：失败路径从不 `AssignProcessToJobObject`、进 RUNNING 必须先过 membership、释放槽必须先有 E1、结束无残留进程与悬挂句柄。

---

## 六、四种证据状态（不得互相替代）

| 证据 | 状态 |
| --- | --- |
| 设计（本轮） | ✅ A/B 对比、W1–W8、测试设计、两处一致性修正完成 |
| 代码实现 | ❌ 未开始；仓库 `bb2635b` 仍是 `CREATE_SUSPENDED → Assign → Resume` |
| 模拟测试 | ❌ 未编写、未运行 |
| Windows 实机验证 | ❌ 未运行 |

**不宣称 R3 已解决。** C师 的五个验收条件（源码用 JOB_LIST / Guardian 创建前持有 / 边界注入全过 / 实机通过 / 无降级路径）在代码层目前一条都不满足。

---

## 七、章节索引

| 内容 | 章节 |
| --- | --- |
| 第五轮摘要与决策 | §0.1d |
| A vs B 对比、决策、A 的代价 | §5.1 |
| 句柄白名单（Guardian 权威持有） | §5.2 |
| 探测（在 Guardian 内、真实 `[w,nul]`） | §5.3 |
| 证据位（membership 统一定义） | §5.4 |
| O1′/O2/O3、时序、Job 状态机 | §5.7 |
| 崩溃窗口 W1–W8 + ACK 映射 | §5.8 |
| 测试 T-R3-10..21 | §5.9 |
| 协议（`job_create`/`spawn`/`release_job` 独立核验/`adopt_existing`） | §8.1 |
| 守护者丢失处置（含"未拿到副本 ⇒ 直接 BLOCKED"） | §8.5 |
| 失败关闭 F-22..F-26 | §12 |
| 风险 R-25..R-27（A 的集中风险、fsync 顺序、创建期崩溃） | §16 |
| 实施阶段 P1/P3（Guardian 创建） | §17 |
