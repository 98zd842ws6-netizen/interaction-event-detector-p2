# DIO_B1_FINAL_DESIGN — 第六轮修订说明（R3 句柄交接原子性）

配套：`DIO_B1_FINAL_DESIGN.md`（已同步更新）。
基线：`b1-design-review` @ `7351e29`；代码分支 `b1-scheduler-review` @ `bb2635b` **未动**。
本轮只改两份文档；未改 Python、未进 B2、未运行 Tela、未做 GPU 生成、未顺手重构其他章节。

---

## 一、C师 指出的洞（本轮要补的）

push 式交接：Guardian `DuplicateHandle` 把句柄复制**到 Scheduler 进程**。

1. `DuplicateHandle` 已在 Scheduler 进程创建目标句柄；
2. Guardian 尚未把目标句柄**值**交给 Scheduler；
3. Guardian 崩溃。

结果：Scheduler 持有一个**自己不知道值的句柄** ⇒ Job 仍被打开 ⇒ `KILL_ON_JOB_CLOSE` 不一定触发；双方都无法枚举/关闭它。因此 W5/W6 的分界不能只凭 `handoff` 账本记录。

---

## 二、A/B 比较（§5.1.2）

| 维度 | A：push（Guardian dup 到 Scheduler） | B：pull（Scheduler 自己 dup） |
| --- | --- | --- |
| 目标句柄由谁创建 | Guardian | **Scheduler** |
| 谁知道目标句柄值 | Guardian（S 只在收到消息后才知道） | **Scheduler（dup 的 out 参数）** |
| dup 前崩溃 | G 持有；S 无副本 | G 持有；S 无副本 |
| dup 成功后、值登记前崩溃 | **S 持有未知句柄（本轮的洞）** | 句柄属于 S，S 自己知道；崩溃后随进程销毁 |
| 部分成功 | G 需推断哪些成功 | S 确切知道自己 dup 了哪些 |
| G 何时可关源句柄 | 收到 S 确认后（仍可能有未知句柄未登记） | **全程不关，直到 E1** |
| 未知句柄是否可能出现 | **可能** | **不可能**（创建者=持有者=记录者） |

**选择 B（拉取式）**。理由：H4 由结构保证，而不是靠"再确认一次"。

---

## 三、交接协议（§5.1.2）

```
G: CreateJob → job_created(fsync, 含 job_handle_value) → spawn_intent(fsync)
 → CreateProcessW(JobList) → 自核验 → spawn_result(fsync)
 → handoff_ready{guardian_pid, job/proc/pipe 源句柄值}(fsync) → 响应（源句柄值）
S: OpenProcess(PROCESS_DUP_HANDLE, G) → 自己 dup Job → 自己 dup 子进程 → 自己 dup 管道读端
 → 用自己刚创建的句柄自查（IsProcessInJob / ActiveProcesses / PID / creation_time）
 → 失败：关闭已成功副本、不 ack、任务 failed
 → 成功：handoff_ack(fsync) → RUNNING
G: 收到 ack 后只关 proc/pipe 源句柄；**Job 源句柄保留到 E1**
```

`adopt_existing` 也改为拉取式：新 Guardian 自己从 Scheduler 进程 dup。

---

## 四、交接不变式（§5.7，H1–H6）

| 编号 | 要求 |
| --- | --- |
| H1 | 目标句柄只由将持有它的进程自己创建（拉取式）；禁止 push |
| H2 | Guardian 从创建到 E1 全程持 Job 句柄，交接期间不关源句柄 |
| H3 | Scheduler 只承认自己 dup 并立即验证过的句柄；未 ack 不得 RUNNING |
| H4 | 不存在"持有者不知道值"的句柄 |
| H5 | 部分交接失败：S 关已成功副本 → 不 ack → G 终止并确认 |
| H6 | 账本只记录意图/结果/里程碑，**不替代所有权证明**；E1 只来自 G 对自己句柄的观测 |

---

## 五、新增崩溃窗口表（§5.8，H1–H8 对应 C师 的 7 个窗口）

| 编号 | 对应 C师 窗口 | 实际持有 Job 句柄 | 未知句柄 | KILL | E1 | 接新任务 | 结论 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| H1 | dup 执行前 S 崩 | G | 无 | 不触发 | G 能 | E1 后 | `interrupted(handoff_not_started)` |
| H2 | dup 执行中 S 崩 | G | 无（句柄随将死进程销毁） | 不触发 | G 能 | E1 后 | 同上 |
| H3 | dup 成功、登记前 S 崩 | G | 无 | 不触发 | G 能 | E1 后 | 同上 |
| H4 | S 收到句柄、持久化前崩 | G | 无 | 不触发 | G 能 | E1 后 | 同上 |
| H5 | S 持久化后、发 ack 前崩 | G | 无 | 不触发 | G 能 | E1 后 | 同上 |
| H6 | G 收到 ack 后、关源句柄前 G 崩 | S（副本） | 无 | **不触发** | S 可 `adopt_existing` 后取得 | 复核前不可 | `VERIFY_PENDING` → E1 后 NORMAL；否则 BLOCKED |
| H7 | 多句柄部分成功 | G + S（部分） | 无 | 不触发 | G 能 | 复核前不可 | S 关已成功副本、不 ack；G 终止 + E1；`failed(handoff_partial)` |
| H8 | S 与 G 同崩 | 无 | 无 | 触发 | 不能 | 不可 | `BLOCKED`（有 intent） |

创建边界 W1–W8 同步更新：W6 改为"`handoff_ready` 后、任一 dup 前 G 崩 ⇒ BLOCKED"；W7 改为"部分 dup 后 G 崩 ⇒ S 有副本 ⇒ `VERIFY_PENDING`"。

---

## 六、新增测试（T-R3-22..T-R3-30，§5.9）

| 编号 | 注入 | 断言要点 |
| --- | --- | --- |
| T-R3-22 | dup 前 S 崩（H1） | G 持源；S 重启 `interrupted`；无孤儿 |
| T-R3-23 | dup 调用中 S 崩（H2） | S 进程内无残留句柄；G E1 |
| T-R3-24 | dup 成功、登记前 S 崩（H3） | 无"S 持有但值未登记"句柄；G E1 |
| T-R3-25 | 登记后、ack 前 S 崩（H4/H5） | 无 ack 记录；G E1；任务 failed |
| T-R3-26 | ack 后 G 关源句柄前 G 崩（H6） | S 保留副本；新 G 拉取 + 独立核验 ⇒ E1；否则 `VERIFY_PENDING` |
| T-R3-27 | 部分交接失败（H7） | S 关已成功副本；G E1；`failed(handoff_partial)` |
| T-R3-28 | 交接期双崩（H8） | `BLOCKED`；仅 E2 可解 |
| T-R3-29 | **未知句柄不变量** | G 不发 `handoff_ready` 即崩 ⇒ S 内无 Job 句柄；关 G 最后句柄后 KILL **确实触发** |
| T-R3-30 | **账本≠所有权** | 伪造 `handoff_ack` 但 S 无句柄 ⇒ 不认、不得 RUNNING |

共同断言：不得用账本记录替代实际句柄所有权；未完成交接不得 RUNNING；交接失败不释放槽（除非有 E1）；每条记录 PID、creation_time、`ActiveProcesses`、句柄持有者与句柄值来源、最终状态。

---

## 七、尚未实现 / 尚未实测（明确标注）

| 项 | 状态 |
| --- | --- |
| 拉取式交接协议（`handoff_ready`/`handoff_ack`/pull dup） | **仅设计**，未实现 |
| `DuplicateHandle` 跨进程拉取的实际权限/错误码分布 | **未实测**（同用户假设，R-28） |
| "S 进程内无未知 Job 句柄"的检测方法（句柄表计数/扫描） | **仅设计**；T-R3-29 需在实现后验证 |
| KILL_ON_JOB_CLOSE 在"关最后一个已知句柄"时确实触发 | 曾实测（同进程 `DuplicateHandle` 场景）；**跨进程形态未实测** |
| 创建的窗口 W1–W8 / 交接窗口 H1–H8 | **仅设计**，未运行 |
| 真实 Tela 在托管下的行为 | 未验证（B2） |

**不宣称 R3 已解决。** 设计、代码实现、模拟测试、Windows 实机验证四类证据互不替代；本轮只推进了第一类。

---

## 八、章节索引

| 内容 | 章节 |
| --- | --- |
| 第六轮摘要 | §0.1e |
| A/B 比较、拉取式协议步骤、失败关闭 | §5.1 |
| 句柄清单与值来源 | §5.2 |
| 探测（Guardian 内） | §5.3 |
| 证据位（membership 三态） | §5.4 |
| H1–H6 不变式与时序 | §5.7 |
| W1–W8 + H1–H8 窗口表 | §5.8 |
| T-R3-10..30 | §5.9 |
| 协议（`spawn` 只回源句柄值、`handoff_ack`、`adopt_existing` 拉取式） | §8.1 |
| 守护者丢失处置（含"未拿到副本即 BLOCKED"） | §8.5 |
| 失败关闭 F-27..F-29 | §12 |
| 风险 R-28..R-30 | §16 |
| 实施阶段 P3 | §17 |
