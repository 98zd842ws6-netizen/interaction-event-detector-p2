# DIO_B1_FINAL_DESIGN — 第二轮审后修订说明（D2 / D4-A / D4-B / D4-C / D4-D）

配套：`DIO_B1_FINAL_DESIGN.md`（已同步更新）。
状态：**设计修订，未改代码**；`b1-scheduler-review` 仍为 `bb2635b`；未进 B2、未跑 Tela。
本次只动 `b1-design-review` 文档分支。

---

## 一、逐条修订对照

### D2 — 真实可继承句柄能力探测（原：假句柄/只初始化属性列表）

| | 修订前 | 修订后 |
| --- | --- | --- |
| 探测内容 | 取尺寸 + 初始化属性列表；`HANDLE_LIST` 用**假句柄数组**（甚至不传） | 建临时 Job → `CreatePipe` 得到**真实可继承写端** → 初始化属性列表 → **真调** `JOB_LIST`（真实 Job 句柄）→ **真调** `HANDLE_LIST`（真实管道句柄）→ 每个调用记录 ret/`GetLastError` → `finally` 删除属性列表并关闭全部句柄 |
| 因果关系 | 探测成功≠生产能成功 | 探测复刻生产形态（1 Job 句柄 + 1 可继承管道句柄），两者形态一致 |
| 负向对照 | 无 | 用**不可继承**句柄调 `HANDLE_LIST`，记录返回码，仅作诊断、不作门禁（避免平台差异误判） |
| 清理 | 未明确 | 探测返回前必须 `DeleteProcThreadAttributeList` + 关闭 `pr/pw/probe_job`；清理异常按探测失败处理 |
| 失败行为 | `unsupported` + 拒绝任务 | 不变（拒绝 GPU 任务、不回退、不建进程），并记录失败 API/错误码 |

### D4-A — Guardian 单独崩溃（新增）

新增 §8.5，覆盖四种情况：

| 情况 | 处置 |
| --- | --- |
| 空闲时守护者死 | `guardian_lost=true` → 拒绝新 GPU 任务 → 重启守护者 + `hello` → 成功即恢复 |
| 运行中死，重启+`readopt_job` 成功（≤10s） | 对被托管的每个 Job 重新 `DuplicateHandle` + 重新 `attach_child` + 立即快照；账本写 `guardian_readopt`；证据链连续，继续接活 |
| 运行中死，重启失败 | 调度器就地确认式终止（它仍持 Job 句柄）→ 账本写 `cleanup_complete{by:"scheduler_self"}`（`evidence_quality="scheduler_observed"`）；守护者恢复前不接新任务 |
| 处置窗口中调度器也死 | 无 `cleanup_complete` ⇒ `BLOCKED`（F-15），只能靠 `E2` 重启解锁 |

关键点：守护者重启后**没有任何旧 Job 句柄**，只有调度器还持有句柄时才能 `readopt`。若调度器也死了，无法补证 ⇒ 这是刻意设计（R-16）。

### D4-B — 取消无证据的人工强制恢复

| | 修订前 | 修订后 |
| --- | --- | --- |
| `--recovery-ack` | 存在，操作员声明即可解锁 | **删除** |
| `BLOCKED` 出口 | 人工 ack 或重启 | 只有两个机械出口：`E1` 守护者观测证据、`E2` `boot_epoch` 变化（重启） |
| 禁止路径 | 未明确 | 删账本 / 改 DB / `taskkill` 残留 / 时间流逝 / 命令行声明，**均不得**解除 `BLOCKED`；账本缺失 = `BLOCKED`（"无记录"≠"无进程"） |
| 代价 | 未写明 | 明写：某些崩溃窗口可能要求重启机器；这是以可用性换"不误放行" |

`E2` 的判定：`boot_epoch ≈ 现在 − GetTickCount64()`；重启（含快速启动）epoch 改变；**休眠唤醒 epoch 不变**（不能解锁）。属【文档/推断】，W13/W14 实测。

### D4-C — 完整孙进程身份与退出确认

| | 修订前 | 修订后 |
| --- | --- | --- |
| 身份采集 | 只记直系子进程（`attach_child`） | `known_set`：创建时 + **运行期每 1s** `snapshot_processes` + **终止前一次**快照；集合变化才写账本 |
| 清理核对 | 当前 PID 列表逐项 | `known_set ∪ 当前列表` 逐项 `(pid, creation_time)` 校验，区分 `gone` / `live` / `pid_reused` |
| 退出码 | 只读直系子进程 | 直系子进程能读就读；其余如实记 `exit:"gone|unknown"`，**不伪造** |
| 覆盖边界 | 未说明 | 明确：极短命进程可能未被快照见过，但存活覆盖仍完整（最终 `ActiveProcesses==0` + 空 PID 列表）；`known_set` 只用于身份证据 |
| 活锁 | 未说明 | 持续派生新子进程时 20s deadline 到点记 `cleanup_failed`，槽与 Job 保持占用 |

### D4-D — Guardian 命名管道等待机制

新增 §8.2，明确：

- **线程模型**：1 个阻塞读线程/连接（`ReadFile` 收帧 → 队列）+ 主线程 `WaitForMultipleObjects([hScheduler, hStopEvent], 250ms)` + 命令行处理；写响应在连接锁内由主线程完成。
- **管道参数**：`PIPE_ACCESS_DUPLEX`、`PIPE_TYPE_BYTE|PIPE_READMODE_BYTE|PIPE_WAIT|PIPE_REJECT_REMOTE_CLIENTS`、单实例、64 KiB 缓冲。
- **连接**：`ConnectNamedPipe` 在读线程阻塞；`ERROR_PIPE_CONNECTED` 视为已连上。
- **断连 ≠ 死亡**：`ERROR_BROKEN_PIPE` 只重开监听；**只有 `hScheduler` signaled 才判死**。
- **可中断读**：`PeekNamedPipe` 每秒检查一次，保证 `hStopEvent` 1s 内生效。
- **帧校验**：4 字节小端长度、上限 64 KiB、`version` 不匹配即拒绝。
- **超时表**：命令 5s、写 5s、判活轮询 250ms、心跳 5s（30s 无心跳只记 `scheduler_stalled`，不杀任务）。
- **关闭顺序**：停接活 → 等确认 → `shutdown` → 守护者确认无活动 Job → 关管道/副本/fsync。
- **为何不用 overlapped I/O**：单连接低消息量，同步读线程更可证明"不会漏看退出"；代价是每连接一线程（只有 1 个调度器连接）。

---

## 二、文档章节变更索引

| 章节 | 变更 |
| --- | --- |
| §0.1 | 新增「第二轮审后修订」摘要表（D2/D4-A..D） |
| §5.3 | 重写：真实句柄探测流程 + 负向对照 + 清理 + 证据分级 |
| §5.4 | 明确四个证据位互不替代；`probe_ok` 标注【未验证】 |
| §7.4 | 新增 `recovery_evidence` / `evidence_quality` / `guardian_lost` / `blocked_reason` |
| §8.1 | 协议扩到 10 条命令（新增 `snapshot_processes`、`readopt_job`；`hello` 增 `boot_epoch`） |
| §8.2 | 新增：管道等待机制（D4-D） |
| §8.3 | 重写：`known_set` + 逐项核对 + 覆盖边界（D4-C） |
| §8.4 | 重写：证据只有 `E1`/`E2` 两类 + 质量分级 + `boot_epoch` 计算 |
| §8.5 | 新增：守护者单独崩溃四情况（D4-A） |
| §8.6 | 重写：删除 `--recovery-ack`，禁止路径清单（D4-B） |
| §8.7 | 矩阵扩到 10 行（含守护者先死、重启、休眠） |
| §10.1 | `/api/state` 增 6 个字段 |
| §11 | 新增 4 列（`guardian_epoch`/`evidence_quality`/`recovery_evidence`/`known_set_json`） |
| §12 | 新增 F-14/F-15/F-16 |
| §13 | Q2 重写为「守护者单独崩 / 双崩」两支 |
| §14 | 新增测试扩到 26 项（新增 T-D2-3、T-D4-7..14） |
| §15 | W9 改判据（不再有 ack）；新增 W9b/W9c/W13/W14 |
| §16 | 风险扩到 R-17（新增 R-13..R-17） |
| §17/§18 | 拆出 P5（D4-A readopt），验收加"无 `--recovery-ack`"静态断言 |
| 附录 A | 新增「本轮没有做的探查」表（不伪造） |

---

## 三、仍未解决的风险清单（本轮视角）

| 编号 | 风险 | 级别 | 状态 |
| --- | --- | --- | --- |
| R-01 | 嵌套 Job 环境，breakaway/句柄结论不能外推到桌面双击 | 高 | 需 W6–W14 真机重跑 |
| R-02 | JobList 仅 Win10 1607+ | 中 | 不支持即拒绝任务 |
| R-03 | 文档与实测对 breakaway 表现不一致 | 中 | 按"仍在 Job 内"设计 |
| R-04 | 双崩溃无观测证据 | 高 | 只能重启解锁（D4-B 的代价） |
| R-05 | `boot_epoch` 语义（快速启动/休眠）待实测 | 中 | W13/W14；若不符则剔除该场景 |
| R-06 | 同 Job 内抢端口是盲区 | 中 | 文档明示 |
| R-07 | `TERMINATING` 崩溃后只能记 `interrupted` | 低 | 不猜意图 |
| R-08 | 日志 EOF 延迟 | 低 | grace 3s 强关 |
| R-09 | 账本被删/改 | 中 | 哈希链断 ⇒ `BLOCKED` |
| R-10 | 同用户恶意互杀 | 中 | 非安全边界 |
| R-11 | 真实 Tela 未验证 | 高 | B2 范围 |
| R-12 | `ActiveProcesses` 抖动 | 低 | 宁可不确认 |
| R-13 | `scheduler_observed` 无独立见证 | 中 | 仅用于守护者已死场景 |
| R-14 | 守护者丢失期间调度器再崩 | 高 | 进 `BLOCKED` |
| R-15 | 极短命进程可能未被快照见过 | 低 | 存活覆盖仍完整 |
| R-16 | 守护者重启后 readopt 依赖调度器存活 | 中 | 刻意设计 |
| R-17 | 设计未实现，仓库仍是旧版 | 高 | 不宣称 R3 已解决 |
| R-18 | 探测/管道/readopt 均未在本机验证（本轮禁止写代码） | 高 | 由 T-D2-*/T-D4-*/W6–W14 覆盖 |

---

## 四、实施与验收顺序（更新）

**实施**：P1 jobobject（JobList/HandleList/stdio/真实句柄探测/四证据位/D1）→ P2 db（迁移 v2 + TERMINATING + 证据列）→ P3 guardian+custody（管道、adopt/attach/snapshot/release、known_set、账本）→ P4 scheduler（E1/E2 恢复、BLOCKED、删 ack、`_release_slot` 收敛）→ P5 scheduler（D4-A 丢失处置 + readopt）→ P6 netinfo + serve 端口归属 + stop FIFO → P7 广告面 → P8 文档 → P9 全量回归（33 + 26）→ P10 实机 W6–W14。

**验收**：静态断言（含"无 `--recovery-ack`"、"探测用真实句柄"）→ 单元（D1/D2/D3）→ 崩溃（§8.7 十行矩阵 + D4-A 三分支 + 账本完整性 + 无人工解锁）→ serve → 回归 → 实机 → 交付。

---

## 五、四个必答问题（本轮结论）

1. **是否已解决"调度器崩溃后旧进程树无法确认"？**
   设计上：是（`E1` 守护者证据 / `E2` 重启证据，二选一；其余一律 `BLOCKED`）。
   **现在仍不宣称已解决**：代码未实现、W8/W9 未跑；仓库 `bb2635b` 仍是"挂起→Assign"。
2. **守护进程也崩了怎么保证不误放行？**
   只崩守护者、调度器活 → 10s 内 readopt，失败则就地确认并降级为 `scheduler_observed`，且不再接新任务；两者都崩 → `BLOCKED`，无任何人工声明通道，只有重启（`E2`）能自动解除。
3. **是否仍有生产路径绕过 JobList？**
   没有。生产创建唯一；两条降级路径仅测试可用 + 源码级断言；JobList 不可用即拒绝任务。
4. **是否存在未确认退出就释放槽的路径？**
   没有。`_release_slot()` 唯一出口，要求完整确认；五条路径全部收敛；`terminating` 期间槽显式保留。
