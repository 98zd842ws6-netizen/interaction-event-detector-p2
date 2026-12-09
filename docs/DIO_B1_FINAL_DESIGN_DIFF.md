# DIO_B1_FINAL_DESIGN — 第三轮修订说明（R4–R8）

配套：`DIO_B1_FINAL_DESIGN.md`（已同步更新到本版）。
基线：`b1-design-review` @ `ef8c2a4`；代码分支 `b1-scheduler-review` @ `bb2635b` **未动**。
本轮只改两份文档；未改 Python 源码、未进 B2、未运行 Tela、未做 GPU 生成、未删除任何既有安全约束。

---

## 一、R4–R8 逐条修订

### R4 — 探测与生产的 HANDLE_LIST 不一致

| | 修订前 | 修订后 |
| --- | --- | --- |
| 探测句柄 | 只有真写端 `[pw]` | 真写端 + **真 NUL 句柄** `[pw, probe_nul]`（2 元素） |
| 组合一致性 | 与生产 `[w, nul]` 不同 | 与生产**逐位一致**：元素个数、顺序、`cbSize=2*sizeof(HANDLE)`、继承标志、`JOB_LIST` 单元素 |
| 清理 | 关 `pr/pw/probe_job` + 属性列表 | 额外 `CloseHandle(probe_nul)`，仍是 `finally` 全清理 |
| 负向对照 | 不可继承句柄（诊断） | 保留，仍只作诊断 |

正文：§5.3（探测流程 + 组合一致性说明）。测试：**T-D2-1、T-D2-3、T-D2-5**；实机：W6（`custody_probe.handle_list` 必须是 `[w,nul]`）。

### R5 — OpenProcess 失败不得一律记 gone

| 判定 | 触发条件 | 能否作为退出证据 |
| --- | --- | --- |
| `gone` | `ERROR_INVALID_PARAMETER(87)`，或 creation_time 相同且退出码非 `STILL_ACTIVE` | 能 |
| `pid_reused` | 打开成功但 creation_time 不同 | 能 |
| `live` | 打开成功、creation_time 相同、仍 `STILL_ACTIVE` | 不能（先终止再重判） |
| `unknown` | `ERROR_ACCESS_DENIED(5)`、其他错误码、`GetProcessTimes` 失败 | **不能** |

硬规则：任一 `unknown` ⇒ 不产出 `cleanup_complete`、不作 `E1`，写 `cleanup_failed(unknown_identity)` 并保留句柄重试。

正文：§8.3（分类表 + 硬规则 + 清理流程 + 权限边界）。测试：**T-D4-15、T-D4-16**；风险：R-19。

### R6 — 同步管道读的阻塞问题

| 项 | 本版答案（方案 A：overlapped） |
| --- | --- |
| `ConnectNamedPipe` 阻塞 | `ConnectNamedPipe(hPipe,&ov)` → `ERROR_IO_PENDING(997)` → 等 `[hConnectEvent, hStopEvent]`；stop 时 `CancelIoEx(hPipe,&ov)`，`GetOverlappedResult` 期望 `ERROR_OPERATION_ABORTED(995)` |
| `ReadFile` 阻塞 | `ReadFile(...,&ovRead)` → `ERROR_IO_PENDING` → 等 `[hReadEvent, hStopEvent]`；stop 时 `CancelIoEx` + 收尾；**不再声称 Peek 能打断阻塞读** |
| `hStopEvent` 关闭保证 | `SetEvent` → 对所有挂起操作 `CancelIoEx` → 等读线程 ≤1s → 成功才 `CloseHandle(hPipe)` |
| 半帧/半 payload | 累积缓冲：<4B 继续等；`L∉[1,65536]` ⇒ `protocol_violation` 断开；<4+L 继续等；**不对未到达字节做精确读取** |
| 断连重听 | `ERROR_BROKEN_PIPE(109)`/`ERROR_PIPE_NOT_CONNECTED(233)`/0 字节 ⇒ 关连接 → `DisconnectNamedPipe` → 重新 `CreateNamedPipeW` → 重新 connect；断连≠死亡 |
| 线程退出失败 | 1s 未退 ⇒ `pipe_degraded`、账本 `pipe_thread_stuck`、停止接命令、**不关 Job 句柄**；主线程清理路径不受影响；调度器按守护者不可用处理 |

正文：§8.2（整节重写，含参数、超时、关闭顺序、证据分级）。测试：**T-D4-13、T-D4-17、T-D4-18、T-D4-19、T-D4-20**；风险：R-23。

### R7 — scheduler_observed 与 E1 严格分离

| | 修订前 | 修订后 |
| --- | --- | --- |
| E1 来源 | 守护者**或**调度器自查 | **只能是守护者**（`guardian_observed`） |
| `scheduler_observed` | 曾被当 E1，可直接 `NORMAL` | 只进审计，**永不单独解锁** |
| 自查后的状态 | 直接 `NORMAL` | **`VERIFY_PENDING`**（不接活、不算终态） |
| Job 句柄 | 自查后关闭 | **保留到守护者独立复核通过**（`pending_readopt=1`） |
| 复核通过 | 无此步骤 | 新守护者 `readopt_job` → 独立核对 `known_set`/`ActiveProcesses`/`unknown==0` → 写 `guardian_observed` → 才允许关句柄并 `NORMAL` |
| 复核失败/守护者不来 | — | 保持 `VERIFY_PENDING`/转 `BLOCKED`，等 `E2` |

正文：§8.4（证据表 + 判定流程）、§8.5（四情况 + 句柄关闭顺序 + 为什么自查不算证据）、§8.6（明确 scheduler_observed 不是出口）、§8.7（矩阵新增两行）、§7.4（新增 `VERIFY_PENDING`）、§10.1（`pending_readopt`）、§11（`pending_readopt` 列）、§12（F-18/F-19）。测试：**T-D4-9、T-D4-21、T-D4-22**；实机：**W9c**；风险：R-13、R-14、R-24。

### R8 — E2 启动纪元可信性

| | 修订前 | 修订后 |
| --- | --- | --- |
| 算法 | `boot_epoch ≈ UTC − GetTickCount64()` | **不用墙钟**。主层 `BootIdentifier`（`NtQuerySystemInformation(SystemBootEnvironmentInformation=0x5A)`）比对；备层 `uptime` **单调回落**（当前 < 上次 − 60s 才可证明重启） |
| 改时间影响 | 前调/后调都可能误判 `E2` | **不得**因改时间触发 `E2`（T-D4-23 / W15） |
| 无法确认 | 仍按算出的 epoch 判 | **`E2` 不可用** ⇒ 保持 `BLOCKED`（R-20/R-21，W16） |
| 休眠 | epoch 不变 ⇒ 不解锁 | 同（`BootIdentifier` 不变、`uptime` 继续） |
| 快速启动 | 推断"epoch 变化" | 判为重启，但**必须** W13 确认旧进程确实不存在；不成立则从 `E2` 剔除该场景 |

正文：§8.4（R8 小节 + 判定流程）、§8.7（两行矩阵）、§12（F-20/F-21）。测试：**T-D4-23、T-D4-24、T-D4-25、T-D4-26**；实机：**W13、W14、W15、W16**；风险：R-20、R-21、R-22。

---

## 二、章节与测试对照总表（交付要求 4）

| 项 | 正文章节 | 新增/改写测试 | 实机步骤 |
| --- | --- | --- | --- |
| R4 | §5.3 | T-D2-1、T-D2-3、**T-D2-5** | W6 |
| R5 | §8.3 | **T-D4-15、T-D4-16** | W8/W9 观察 error 码 |
| R6 | §8.2 | T-D4-13、**T-D4-17..T-D4-20** | W9/W9c 断连场景 |
| R7 | §8.4、§8.5、§8.6、§8.7、§7.4、§10.1、§11、§12 | **T-D4-21、T-D4-22**（另 T-D4-9 改写） | **W9c** |
| R8 | §8.4、§8.7、§12 | **T-D4-23..T-D4-26**（T-D4-14 改写） | **W13、W14、W15、W16** |

---

## 三、哪些已实机验证 / 哪些仍只是设计（交付要求 5）

| 事实 | 状态 | 证据 |
| --- | --- | --- |
| JobList 创建即入 Job（`ActiveProcesses=1`，未调 Assign） | **已实测**（本机，嵌套 Job 环境） | 上一轮探查 A；T-R3-4 待固化 |
| HandleList 排除未列出句柄 | **已实测**（单句柄场景） | 上一轮探查 B；**两句柄组合未见**（R4 正是补这个） |
| Job 只有 `KILL_ON_JOB_CLOSE` 时 breakaway 请求不逃逸 | **已实测**（嵌套 Job 环境） | 上一轮探查 3 |
| 最后句柄关闭才触发 `KILL_ON_JOB_CLOSE` | **已实测**（同进程内 `DuplicateHandle`） | 上一轮探查 5；**跨进程复制未测** |
| 端口 → 归属 PID（含 launcher 多层） | **已实测** | 上一轮探查 4 |
| 真实句柄探测（`[w,nul]` 两句柄） | **仅设计** | 本轮禁止写代码；T-D2-1/5、W6 |
| 四分类 `OpenProcess` 判定 | **仅设计**（错误码语义属文档） | T-D4-15/16 |
| overlapped 管道（取消/关闭/重听/半帧/降级） | **仅设计** | T-D4-17..20 |
| 守护者持副本 + 崩溃清理 + 账本 | **仅设计**（句柄语义实测，跨进程未测） | T-D4-1/2/3、W8 |
| `scheduler_observed` → `VERIFY_PENDING` 流程 | **仅设计** | T-D4-9/21/22、W9c |
| `BootIdentifier` / `uptime` 判定 | **仅设计**（`GetTickCount64` 单调属文档） | T-D4-23..26、W13..W16 |
| 真实 Tela 在托管下的行为 | **未验证**（B2 范围） | 不声称 |

---

## 四、仍未解决的风险清单

| 编号 | 风险 | 级别 | 处置 |
| --- | --- | --- | --- |
| R-01 | 本机嵌套 Job，结论不能直接外推桌面双击场景 | 高 | W6–W16 真机重跑 |
| R-02 | JobList 需 Win10 1607+ | 中 | 不支持即拒绝任务 |
| R-03 | 文档 vs 实测的 breakaway 表现差异 | 中 | 按"仍在 Job 内"设计 |
| R-04 | 双崩溃无观测证据 | 高 | 只能重启解锁（D4-B 代价） |
| R-05 | 启动纪元方案未实测 | 中 | W13–W16；不可用即 `BLOCKED` |
| R-06 | 同 Job 内抢端口是盲区 | 中 | 文档明示 |
| R-07 | `TERMINATING` 崩溃后只记 `interrupted` | 低 | 不猜意图 |
| R-08 | 日志 EOF 延迟 | 低 | grace 3s 强关 |
| R-09 | 账本被删/改 | 中 | 哈希链断即 `BLOCKED` |
| R-10 | 同用户恶意互杀 | 中 | 非安全边界 |
| R-11 | 真实 Tela 未验证 | 高 | B2 |
| R-12 | `ActiveProcesses` 抖动 | 低 | 宁可不确认 |
| R-13 | `scheduler_observed` 无独立见证 | 中 | 不是 E1；只进 `VERIFY_PENDING` |
| R-14 | 守护者丢失期再崩 | 高 | `BLOCKED` |
| R-15 | 快照粒度漏极短命进程 | 低 | 存活覆盖仍完整 |
| R-16 | readopt 依赖调度器存活 | 中 | 刻意设计 |
| R-17 | 设计未实现，仓库仍是旧版 | 高 | 不宣称 R3 已解决 |
| R-18 | 本轮所有新机制未在本机跑过 | 高 | 由 T-D2-5/T-D4-15..26/W6–W16 覆盖 |
| R-19 | 高权限残留进程 ⇒ 永久 `unknown` ⇒ 只能重启 | 中 | 有意 fail closed |
| R-20 | `SystemBootEnvironmentInformation` 非正式 Win32 API | 中 | 不可用走 `uptime` 备层 |
| R-21 | `uptime` 短会话盲区（重启但无法证明） | 中 | 不自动解锁（安全方向漏判） |
| R-22 | 休眠保留进程、`BootIdentifier` 不变 | 低 | 不解锁是正确行为 |
| R-23 | overlapped 管道实现复杂、竞态多 | 中 | T-D4-17..20 未全绿前不视为可信 |
| R-24 | `VERIFY_PENDING` 长期悬置 | 中 | 不接活、句柄不关；最终 `BLOCKED` |

---

## 五、实施与验收顺序

**实施**：P1 jobobject（JobList/HandleList/`[w,nul]` 探测/D1）→ P2 db（迁移 + `boot_id` + `pending_readopt`）→ P3 guardian（overlapped 管道 + 四分类 + 账本）→ P4 scheduler（E1 仅 guardian、E2 boot identity、BLOCKED、删 ack）→ P5 scheduler（readopt + `VERIFY_PENDING` + 句柄保留）→ P6 serve → P7 广告面 → P8 文档 → P9 全量回归（33 + 50）→ P10 实机 W6–W16。

**验收**：静态断言（无 `CREATE_SUSPENDED`/`Assign`/`ResumeThread`、无 `--recovery-ack`、探测为两句柄真实句柄、无"Peek 打断阻塞读"）→ 单元（D1/D2/D3）→ 崩溃（§8.7 矩阵 + R5 四分类 + R6 取消/半帧/降级 + R7 `VERIFY_PENDING`）→ serve → 回归 → 实机 W6–W16 → 交付。

---

## 六、明确不宣称

- **不宣称 R3 已解决**：本轮仍是设计；仓库 `b1-scheduler-review` @ `bb2635b` 仍是"挂起→Assign→Resume"版本，逃逸窗口按 C师 判断仍存在。
- 不宣称真实 Tela 在 JobList 托管下已验证（属 B2）。
- 不宣称 `scheduler_observed` 能替代独立见证。
- 不宣称 `BootIdentifier` 在所有 Windows 版本/账户下都可用。
