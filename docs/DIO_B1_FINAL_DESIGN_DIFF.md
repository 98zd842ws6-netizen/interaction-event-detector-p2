# DIO_B1_FINAL_DESIGN — 第四轮修订说明（R3：创建时托管的重新理解）

配套：`DIO_B1_FINAL_DESIGN.md`（已同步更新）。
基线：`b1-design-review` @ `ef8c2a4` → 上一版 `3cf23d7`；代码分支 `b1-scheduler-review` @ `bb2635b` **未动**。
本轮只提交 R3 的**状态机、所有权时序图、崩溃窗口表、测试设计**；未改 Python 源码、未运行 Tela、未做 GPU 生成、未进 B2。

---

## 一、R3 的目标被重新定义（三件事分开）

| 子目标 | 含义 | 本设计的落点 |
| --- | --- | --- |
| ① 创建原子性 | 子进程**创建瞬间**就加入目标 Job | `CreateProcessW(EXTENDED_STARTUPINFO_PRESENT)` + `PROC_THREAD_ATTRIBUTE_JOB_LIST`（§5.1 步骤 7-8） |
| ② 所有权连续性 | Guardian 在**创建之前**持有 Job 句柄副本 | `DuplicateHandle` → 账本 `adopt_job` → **ACK** → 才允许创建（§5.1 步骤 3-5、§5.7 O1） |
| ③ 退出可证明性 | 必须确认**整棵树**退出才释放槽 | `known_set` + 四分类判定 + `guardian_observed cleanup_complete`（§8.3、§8.4） |

上一版把这三件事混在"JobList 创建即入 Job"一句话里；C师 指出这是错的：JobList 只解决①，②靠 ACK 门禁，③靠证据链与独立见证人。

---

## 二、生产路径的 10 步（§5.1）

1. `CreateJobObjectW`
2. 设置并**读回** `KILL_ON_JOB_CLOSE`（`LimitFlags == 0x2000`，含 breakaway 位即拒绝）
3. `DuplicateHandle`（Guardian 打开调度器进程，`PROCESS_DUP_HANDLE`）把 Job 句柄副本交给 Guardian
4. Guardian 登记 `job_token`、账本 `adopt_job` + fsync、返回 **ACK**
5. **收到 ACK 才允许创建**；无 ACK ⇒ `failed(custody_no_ack)`，不写 `spawn_intent`、不调 `CreateProcessW`
6. 构造 `STARTUPINFOEXW`（`hStdInput=NUL`、`hStdOutput=hStdError=pipe`、`STARTF_USESTDHANDLES`）
7. `InitializeProcThreadAttributeList` + `JOB_LIST` + `HANDLE_LIST([pw, nul])`；**先 fsync `spawn_intent`**
8. `CreateProcessW`（`EXTENDED_STARTUPINFO_PRESENT|CREATE_NO_WINDOW|CREATE_UNICODE_ENVIRONMENT`）
9. 用 `pi.hProcess` **同一句柄**核验：PID、creation_time、`IsProcessInJob==TRUE`、`ActiveProcesses>=1`
10. 核验通过才允许 `RUNNING`

**禁止**：`CREATE_SUSPENDED → Assign → Resume`、`Popen → Assign`、任何自动降级/绕过 JobList 的路径；JobList 探测失败即拒绝 GPU 任务。

**新增的账本记录 `spawn_intent`**（`CreateProcessW` 之前 fsync）是窗口 C 与 D 结论不同的唯一依据：没有它，"从未尝试创建"与"创建后未记录"无法区分。

---

## 三、所有权不变式与时序（§5.7）

| 不变式 | 内容 | 保证手段 |
| --- | --- | --- |
| O1 | 创建那一刻，Guardian 已持副本 | ACK 门禁 |
| O2 | 创建 → E1 落盘，至少一方持句柄 | S 原句柄 + G 副本 |
| O3 | 句柄只在 E1 之后全关 | `pending_readopt` + 关闭顺序 |

成功路径的持有者时间线：`S`（创建前）→ `S+G`（dup 后、创建前）→ `S+G`（创建及之后）→ `S+G`（E1 之后才关）。Job 维度状态机见 §5.7 表（`JOB_CREATED → ADOPT_PENDING → ADOPTED → SPAWN_INTENT → SPAWNED → VERIFIED → RUNNING → TERMINATING → CLEANED / LOST`），与任务状态机分开维护。

---

## 四、创建边界崩溃窗口 A–G（§5.8）

| 窗口 | 可能存在子进程 | 持句柄 | `KILL_ON_JOB_CLOSE` | 谁确认 | 可否接新任务 | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| A 创建 Job 前 | 否 | 无 | 不适用 | 无需 | 可 | `interrupted(custody_not_started)` → `NORMAL` |
| B Job 创建后、dup 前 | 否 | S | 触发（空 Job） | 无需 | 可 | `interrupted(custody_aborted_before_adopt)` → `NORMAL` |
| C G 收到句柄、ACK 前 | **否**（无 ACK 不许创建） | S+G | 不触发 | G（空 Job → E1） | E1 后 | `interrupted`；**双崩**：有 `adopt_job` 无 `spawn_intent` ⇒ 可证明未创建 ⇒ `NORMAL`（唯一"无 E1 也放行"的例外） |
| D ACK 后、创建前 | 否 | S+G | 不触发 | G（空 Job → E1） | E1 后 | `interrupted`；**双崩**：有 `spawn_intent` 无 `spawn_result` ⇒ 不可区分 ⇒ `BLOCKED` |
| E 创建期间 | **可能** | S+G | 不触发 | G（终止 + 当前 PID 列表 + `ActiveProcesses==0`） | E1 后 | `interrupted`；双崩 ⇒ `BLOCKED` |
| F 创建后、核验前 | 是（在 Job 内） | S+G | 不触发 | G（同 E，另加 `spawn_result.pid` 逐项） | E1 后 | 任务不会 `running`；`interrupted`；双崩 ⇒ `BLOCKED` |
| G S 与 G 同时崩 | 可能 | 无 | **触发**（最后句柄关闭） | 无人 | **不可** | 有 `spawn_intent` ⇒ `BLOCKED(custody_lost_no_witness)`，只能等 `E2` |

补充（不留给"理论上"）：E 的判据是 G 观测到的 `ActiveProcesses==0` + 空 PID 列表；G 的 `KILL` 触发不等于证据；C 的例外依赖 `spawn_intent` fsync 顺序，实现不满足则该例外作废。

---

## 五、测试设计（§5.9，T-R3-10..T-R3-18）

| 编号 | 注入 | 断言要点 |
| --- | --- | --- |
| T-R3-10 | G 不回 ACK | `CreateProcessW` 调用 0、无 PID、无 `spawn_intent`、`failed(custody_no_ack)` |
| T-R3-11 | ACK 后、创建前杀 S | G 写 `cleanup_complete(empty_job)`；重启 `interrupted`；无孤儿 |
| T-R3-12 | `CreateProcessW` 期间杀 S | 已创建则 G 按当前列表确认；未创建则空 Job 证据；无残留 |
| T-R3-13 | 创建后、核验前杀 S | 任务从未 `running`；E1 含该 pid/creation_time |
| T-R3-14 | 只杀 G | readopt 成功 / `VERIFY_PENDING` / 复核后才 `NORMAL`；期间拒新任务 |
| T-R3-15 | 双杀 | 有 `spawn_intent` ⇒ `BLOCKED`（无命令解锁）；无 intent ⇒ C 例外；断言 intent fsync 早于创建 |
| T-R3-16 | `JOB_LIST` 属性失败 | `unsupported`、拒绝任务、无进程、句柄全关 |
| T-R3-17 | `HANDLE_LIST` 属性失败 | 同上 + `pw`/`nul` 无泄漏 |
| T-R3-18 | `CreateProcessW` FALSE | 无残留、句柄全释放、`failed`、`release_job` 有记录 |

每条测试必须记录：**PID、creation_time、Job `ActiveProcesses`、句柄持有者、最终状态**。共同断言：失败路径从不调用 `AssignProcessToJobObject`；进入 `RUNNING` 必须先过核验四步；释放槽必须先有 `guardian_observed` E1（或 `E2`）；测试结束无残留进程与悬挂句柄。

---

## 六、四种证据不能互相替代（C师 验收原则）

| 证据类型 | 当前状态 |
| --- | --- |
| 设计（本文件） | ✅ 本轮完成（A–G、时序、状态机、测试设计） |
| 代码实现 | ❌ 未开始；仓库 `bb2635b` 仍是 `CREATE_SUSPENDED → Assign → Resume` |
| 模拟测试（T-R3-10..18 等） | ❌ 未编写、未运行 |
| Windows 实机验证（W6–W16） | ❌ 未运行 |

**明确不宣称 R3 已解决**：上面四行只有第一行成立。C师 给出的"可宣布解决"五条件（生产源码确实用 JOB_LIST；Guardian 创建前持句柄；边界故障注入全过；实机验证过；无生产降级路径）目前**一条都不满足于代码层**。

---

## 七、章节索引

| 内容 | 章节 |
| --- | --- |
| R3 目标三分与第四轮摘要 | §0.1c |
| 生产 10 步 + ACK 门禁 + 核验 | §5.1 |
| 句柄白名单 / 探测 / 证据位 | §5.2–§5.4 |
| O1–O3 不变式、所有权时序、Job 状态机 | §5.7 |
| 崩溃窗口 A–G | §5.8 |
| 边界测试 T-R3-10..18 | §5.9 |
| E1/E2 判定、BLOCKED、VERIFY_PENDING | §8.4–§8.6 |
| 失败关闭 F-22..F-24 | §12 |
| 风险 R-25..R-27 | §16 |
| 实施顺序 P1/P3 更新 | §17 |
