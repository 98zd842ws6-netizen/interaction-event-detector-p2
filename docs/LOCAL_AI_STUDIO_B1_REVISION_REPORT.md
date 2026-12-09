# Local AI Studio — B1 修订交付说明（R1 / R2 / R3 + serve 生命周期）

> 交付对象：`D:\aipower\tela\ui\scheduler\`（B1 调度器）
> 依据：`README_FOR_DEEPSEEK.md`、`LOCAL_AI_STUDIO_B1_REVISION_PLAN.md`、`LOCAL_AI_STUDIO_B1_JOBOBJECT_DESIGN.md`
> 原则：只改 `ui/scheduler/` 与设计文档 §12；旧五服务零改动；未跑真实 Tela；未进 B2；未提交运行时文件。
> 本轮方案默认值取自 README：`serve_infer` 直接拒绝；`serve_stop` 采用方案 A（入队）。

---

## 1. 分支与 commit

- 仓库：`git@github.com:98zd842ws6-netizen/interaction-event-detector-p2.git`
- 分支：`b1-scheduler-review`（未动 `main`；`main` 远端仍为 `e08b5f9c0d1140d3400b3c93a173e0ed624f7cc1`）
- 推送后远端 `refs/heads/b1-scheduler-review` = `bb2635bf371a7c54f9e2dbae2bcc085eadb2bc21`（已用 `git ls-remote` 核对）

| # | commit | 内容 |
| --- | --- | --- |
| 1 | `02e7142` | 调度器代码：R1 通道分流、R2 终止确认、R3 `CreateProcessW` 严格托管、serve 生命周期 |
| 2 | `6250fbb` | 测试：`tests/revision_tests.py`（T-R1..T-R5）、`tests/orphan_tree.py`、W5 + W2/W4 修订 |
| 3 | `bb2635b` | 设计文档 §12 重写 + `.gitignore` 增加 `tests/revision_results.json` |

提交按「代码 / 测试 / 文档」拆分，而不是按 R1/R2/R3 一题一 commit：`gpuscheduler.py` 与 `jobobject.py` 各自同时承载多个问题的修复，按文件粒度无法在不伪造中间版本的前提下按问题切分。逐题审查请用下表（§2）定位，而不是用 commit 边界。

验证：已用 SHA256 逐个比对「已提交仓库工作区」与「D:\aipower\tela 实际测试目录」，**17/17 文件一致**。

> 环境说明（透明记录）：本机原先没有 git 可执行文件。为完成「提交并推送」这一交付项，本轮下载并解压了**便携版 MinGit 2.56.0.4**（`tools\mingit`，仅解压、未安装到系统、未改 PATH、未改系统配置）。下载走迅雷：`MinGit-2.56.0.4-64-bit.zip`。

---

## 2. 每个问题的改动

### R1 — `serve_infer` 不再被构造成 CLI render

| 文件 | 关键改动 |
| --- | --- |
| `whitelist.py` | 新增 `ExecChannel`（`CLI` / `SERVE_PROCESS` / `HTTP` / `CONTROL`）与 `_OPERATION_CHANNEL` 唯一映射；`BuiltCommand` 增加 `channel` / `http_plan` / `serve_port`；`assert_channel_invariants()` 强制「HTTP 无 argv、进程通道必须有 argv、CONTROL 两者皆空、HTTP 必须有 http_plan」；`validate_and_build()` 改成四分支显式实现，**删除 `else` 兜底**；`serve_infer` 直接 `raise ValidationError("serve_infer HTTP transport not implemented; operation unavailable")` |
| `gpuscheduler.py` | `submit()` 在写 DB 之前拒绝未实现通道（不留永远 `queued` 的记录）；`RunningAttempt.launch()` 按 `built.channel` 分派，`HTTP` 分支**不创建任何子进程**且当前直接失败，绝不落回 CLI；新增 `assert_channel_contract()` 硬断言 `serve_infer => HTTP`，违反时记 `channel_contract_violation` 事件并按 fail closed 处理 |
| `models.py` / `timeouts.py` / `client.py` | 新增 `serve_stop` 的 task_type / 超时项；`client.serve_stop()` 文档改为 202+attempt_id 语义（协议形状不变） |

验收（实测）：`serve_infer` 在任何阶段都不含 `render` 参数、不产生 `tela.exe` 子进程，提交即被拒（T-R1-1 / T-R1-2 / T-R1-3）。

### R2 — 终止必须先确认，再释放 GPU 槽

| 文件 | 关键改动 |
| --- | --- |
| `jobobject.py` | 新增 `TerminationReport`（`confirmed / job_terminate_ok / active_processes / direct_child_exit / error / elapsed_s` + `job_wait / proc_wait / checks`）；进程句柄保留到确认之后（`PROCESS_SET_QUOTA｜PROCESS_TERMINATE｜PROCESS_QUERY_LIMITED_INFORMATION｜PROCESS_SYNCHRONIZE`）；`cancel(timeout_s=8)` 固定顺序：`TerminateJobObject` 查返回值 → Job 句柄 `WaitForSingleObject` → 子进程 `WaitForSingleObject` + `GetExitCodeProcess != STILL_ACTIVE` → `QueryInformationJobObject(JobObjectBasicAccountingInformation)` 读 `ActiveProcesses`，用状态驱动等待（≤50ms 轮询到 deadline），**不用固定 sleep 冒充确认**；任一步失败 `confirmed=False` 并写明卡点；新增 `normal_exit_report()`（正常退出也要 `ActiveProcesses==0`） |
| `gpuscheduler.py` | 唯一释放入口 `_release_slot(att, state, ...)`：只有 `exit_report.confirmed` 才清 `_running` 并 `notify_all()`；未确认则任务 `FAILED`、`error=termination unconfirmed: ...`、记 `termination_unconfirmed` + `slot_held` 事件、**槽保持占用**；`cancel()` / watchdog 取消 / 超时 / 正常完成全部改走它；直接子进程退出但 Job 仍有活跃进程时判 `orphan_processes`，杀掉残留并确认后才释放，任务记 `FAILED`（不认成功） |
| `gpuscheduler.py`（并发细节） | 新增 `att.terminating`：一旦开始终止，watchdog 不再自行按「进程已退出」释放槽，避免绕过注入的终止失败 |

验收（实测）：T-R2-1（取消）与 T-R2-2（超时）都拿到 `job_terminate_ok=True / job_wait=0 / active_processes=0 / direct_child_exit=1`，且下一任务的 `started_at` 晚于上一任务的 `slot_released` 事件时间；T-R2-3 注入 `TerminateJobObject=FALSE` 后任务 `FAILED(termination unconfirmed)`、`_running` 不变、下一任务保持 `queued`。

### R3 — 严格托管（挂起 → 入 Job → 恢复），失败即 fail closed

| 文件 | 关键改动 |
| --- | --- |
| `jobobject.py` | 删除 Toolhelp + `OpenThread` 取线程的路径，改为 `CreateProcessW(CREATE_SUSPENDED｜CREATE_NO_WINDOW｜CREATE_UNICODE_ENVIRONMENT)` 直接拿到 `hThread`：完整 `STARTUPINFOW`（18 字段，`cb=sizeof`）/`PROCESS_INFORMATION`/`SECURITY_ATTRIBUTES`、`STARTF_USESTDHANDLES` 单管道（子端写句柄给 `hStdOutput` 与 `hStdError`，父端读句柄设不可继承，用 `open_osfhandle`+`fdopen` 包成 `proc.stdout` 供现有 `SinglePipeLog` 使用）、UTF-16LE 环境块；顺序固定 `CreateProcessW(SUSPENDED) → CreateJobObjectW → KILL_ON_JOB_CLOSE → 读回 → AssignProcessToJobObject → ResumeThread → GetProcessTimes`；`ResumeThread` 必须 `!=0xFFFFFFFF` 且 `>0`；任一步失败 → `TerminateJobObject` + `TerminateProcess` + `Wait` + 关全部句柄 → `CustodyError`，**绝不 resume、绝不降级**；`_main_thread_id()` 仅作诊断保留，不再被 `start()` 调用 |
| `gpuscheduler.py` | `RunningAttempt.launch()` 显式 `strict_suspend=True` 并断言；非严格路径只留给测试辅助，trace 打 `NONSTRICT` |
| `LOCAL_AI_STUDIO_B1_JOBOBJECT_DESIGN.md` | §12 重写：删除「风险可接受 / 官方模式」表述，改为「严格模式是唯一 GPU 托管模式；创建/入 Job/恢复失败均 fail closed；非严格模式仅测试用、不得承载 GPU 任务」 |

验收（实测）：W5 与 T-R3-1 在 `AssignProcessToJobObject` 钩子处观测到 marker **不存在**、resume 时才恢复、之后才产生输出；T-R3-2 注入 assign=FALSE 后 `ResumeThread` 从未被调用、无 marker、无残留进程。

### 附：serve 生命周期（README §6）

- **`serve_start`**：argv 改为项目里已验证的写法 `--checkpoint / --quant / --lora(可选) / --vram-budget / --listen 127.0.0.1:<port>`（不再用未经证实的 `--port`）；spawn 前用 `port_is_listening()` 检查端口，已有监听者直接拒绝（不接管别人的 serve）；spawn 后 `STARTING` 状态下轮询 `http://127.0.0.1:<port>/health`，就绪条件 `ready == True and status == "ok"`（照抄 `longjob.py:203-209`），deadline 用 `time.monotonic()`，默认 180s，期间进程退出立即失败；**只有健康确认通过才写 `_serve_owner` + session id + 释放推理槽**；超时/早退走 R2 确认式终止，任务 `FAILED`，不留 owner。
- **`serve_stop`（方案 A）**：`/api/serve/stop` 不再直接 `terminate()`，而是提交内部 `CONTROL` 任务到同一个 FIFO，返回 `async + attempt_id`（HTTP 202）；dispatcher 在槽空闲时执行 owner 的确认式终止，**确认成功后才清 owner/session**；watchdog 的 owner 意外退出分支同样补确认，未确认时保留 owner 阻塞后续 GPU 任务。
- `serve_infer` 的前置条件函数 `serve_infer_preconditions()` 已就位（owner 存在 + 健康 + session + 通道），供 B2 接 HTTP 时使用。

---

## 3. 测试与实测输出

运行命令（工作目录 `D:\aipower\tela\ui`，Python `D:\aipower\.venv\Scripts\python.exe` 3.11.13）：

```bat
python -m scheduler.tests.sim_tests
python -m scheduler.tests.sim_tests_extra
python -m scheduler.tests.windows_realtime_validation
python -m scheduler.tests.revision_tests
```

全部为假进程 / 假 HTTP，**未运行真实 Tela、未做任何 GPU 生成**。

### 3.1 基线测试（原有，继续通过）

- `sim_tests`：`SUMMARY 10/10 passed`
- `sim_tests_extra`：`EXTRA SUMMARY 2/2 passed`
- `windows_realtime_validation`：`WINDOWS VALIDATION SUMMARY 5/5 passed`（原 4 项 + 新增 W5）

### 3.2 新增测试（16/16 通过）

```
[PASS] T-R1-1 serve_infer rejected at build time / never a CLI render command :: rejected=True channel_map=http argv=[] error=serve_infer HTTP transport not implemented; operation unavailable
[PASS] T-R1-2 serve_infer / control tasks create NO child process :: serve_infer_resp=validation failed: serve_infer HTTP transport not implemented; operation unavailable jobprocess_ctor_calls=0 serve_stop_state=success
[PASS] T-R1-3 channel invariants hold for all operations (mutation-tested) :: operations=['render', 'serve_infer', 'serve_start', 'serve_stop'] problems=[]
[PASS] T-R2-1 cancel RUNNING: 4x confirmation, next task after release :: confirmed=True term=mode=terminate confirmed=True job_terminate_ok=True job_wait=0 proc_wait=0 active_processes=0 direct_child_exit=1 elapsed=0.000s a2=success released_at=1796815124.6793935 a2_started=1796815124.686927 heartbeat 5->5->5
[PASS] T-R2-2 timeout: FAILED only after confirmed tree exit :: state=failed error=timeout after 0.6s released_at=1796815127.2635398 a2_started=1796815127.2697384 a2=success
[PASS] T-R2-3 TerminateJobObject FALSE -> unconfirmed, slot held, no next task :: exit_confirmed=False state=failed error=termination unconfirmed: mode=terminate confirmed=False job_terminate_ok=False job_wait=258 proc_wait=0 active_processes=0 direct_child_exit slot_held=True a2=queued
[PASS] T-R2-4 grandchild residual: not SUCCESS, leftovers confirmed dead before release :: state=failed error=direct child exited rc=0 while 3 job process(es) remained active; leftovers terminated confirmed=True; output not trusted. tail: ORPHAN_READY grandchild=35932 orphan_event=True heartbeat 2->2
[PASS] T-R3-1 assign happens while suspended; output only after ResumeThread :: assign_calls=1 resume_calls=1 marker@assign=False marker@resume=False grew=6 frozen=6/6 confirmed=True
[PASS] T-R3-2 AssignProcessToJobObject FALSE -> fail closed, no ResumeThread, no marker :: state=failed error=custody failed: AssignProcessToJobObject failed (err=0); process was still suspended and has been terminated resume_calls=0 marker_exists=False pid=36736 alive=False
[PASS] T-R3-3 strict custody is the only scheduler mode (no racy fallback) :: default=True explicit_false=False runtime_strict=True src_has_strict_true=True src_has_false=False
[PASS] T-R4-1 serve owner appears only after /health ready :: owner_before_ready=None became_owner=True health_calls=5 session=True serve_pid_alive=True
[PASS] T-R4-1b serve_stop queued as control task and confirmed :: resp={'ok': True, 'state': 'queued', 'async': True, 'attempt_id': 'att_7866c5b059764490'} owner_after=None pid_alive=False
[PASS] T-R4-1c serve_start refused when the port is already taken :: state=failed error=serve port 6926 already has a listener; refusing to adopt a foreign serve
[PASS] T-R4-2 serve readiness timeout: FAILED, tree terminated, no owner :: state=failed error=serve not ready: /health not ready within 5s (last={"ready": false, "status": "loading"}) owner=None pid=1084 alive=False
[PASS] T-R4-3 serve_stop is serialized: owner intact until infer finishes :: stop_resp_async=True owner_during=True ctrl_during=queued serve_alive_during=True ctrl_after=success owner_after=None serve_alive_after=False
[PASS] T-R5 old five services UNCHANGED (SHA256 vs B1 baseline) :: ui/server.py=cc58724efb6ea601; ui/refjob.py=97dd0728d52e502d; ui/longjob.py=ae67ec66a4df3efe; ui/windowjob.py=54592d4fc2ca13ea; ui/colorjob.py=3404e136af8926e6
REVISION SUMMARY 16/16 passed
```

W5（真实内核）：

```
[PASS] W5 strict custody: suspended at assign, runs only after resume, termination confirmed :: assign_calls=1 resume_calls=1 marker@assign=False marker@resume=False marker_after_resume=True first_line='MARK_WRITTEN' report=[mode=terminate confirmed=True job_terminate_ok=True job_wait=0 proc_wait=0 active_processes=0 direct_child_exit=1 elapsed=0.016s] checks={'job_terminate_ok': True, 'job_signaled': True, 'child_exited': True, 'no_active_processes': True}
```

### 3.3 对既有测试的改动（不是删除，必须说明）

- `windows_realtime_validation.py` 新增 W5；W4 的说明文字更新（Toolhelp 仍受限，但严格路径已不依赖它）。
- **W2 判定条件修正**：原断言要求 `mid == before`（kill 前后心跳字节数完全相同）。子进程每 0.2s 写一次，`taskkill` 启动期间可能正好写入一次，因此该断言在 B1 后连续 3 次实测均为 `5->6->6`（子进程确实已死 `alive=False`）。现改为「kill 之后心跳冻结（`mid == after`）+ 子进程已死 + `before > 0`」，并在输出里明确写出宽容原因。这不是放宽托管证明，而是去掉一个与托管无关的计时竞态。该失败在改动前后都能复现，与 R1/R2/R3 代码无关。

---

## 4. 旧五服务 SHA256（必须 UNCHANGED）

| 文件 | SHA256（实测，全长） | 与 B1 基线前16位 | 状态 |
| --- | --- | --- | --- |
| `ui/server.py` | `cc58724efb6ea601935bca801d5218a7aed578d111e4ffe9c56504e41bb22ad3` | `cc58724efb6ea601` | UNCHANGED |
| `ui/refjob.py` | `97dd0728d52e502d520cf227549a004599e83a8226f991a6064380061f028fa5` | `97dd0728d52e502d` | UNCHANGED |
| `ui/longjob.py` | `ae67ec66a4df3efe9b40bc51536977c314b869174e7f86eb4084f4c279fbbf7d` | `ae67ec66a4df3efe` | UNCHANGED |
| `ui/windowjob.py` | `54592d4fc2ca13eaeafa30b225292030726dfad50b18ec285b8997f7fbdfab24` | `54592d4fc2ca13ea` | UNCHANGED |
| `ui/colorjob.py` | `3404e136af8926e6ffd7cdbceabacd54486d42b98cd27389dd940c07af8fed4a` | `3404e136af8926e6` | UNCHANGED |
| `start_gpu_scheduler.bat` | `536da999a3ad26c0a1b6b5ae7c1be0623655f22fa156126f89492490352e67d1` | `536da999a3ad26c0` | UNCHANGED |

修订后的 `ui/scheduler/` SHA256（供 C师 对照远端文件）：

```
3b0ae10e27c99da0ed977235f3014b645ceecd39e164bb7a8134306a4b22bbf3  ui/scheduler/__init__.py
5d8ef487eef8498889dbc51343dd96d556ca926f8fac1fe2829e3cfa18d5cf76  ui/scheduler/client.py
08f52e32e0a457716d4d47c0ccde212a150ad9c59df1b49945bb268f7db87a87  ui/scheduler/gpuscheduler.py
d36fb937fa5249e2e3dfdb3ebb00e99768540369a0c31ed5eeeb53a0adaa8214  ui/scheduler/jobobject.py
4fbe96909ccfc6f65602fc8afdf2e4b82f5c42eb3bee775dbd85f055253c83c3  ui/scheduler/models.py
c536197699b63df2de57ab4fb909839e7aa4b7dc4a7221981190ce22c6d9a9b1  ui/scheduler/timeouts.py
95e250536c90a521e8ea65c697e920d0d698d22d1d195cba5445ffa7da93b7d0  ui/scheduler/whitelist.py
90b1a06575f6ac71fb91a719ec2dfdb4521e5d7e8adcb4de8230e12d204e8146  ui/scheduler/tests/orphan_tree.py
f27a371d486078ad315fe0f9980c43e88b91e07d8786a5d987a72da92bb29396  ui/scheduler/tests/revision_tests.py
1c0c5c43039255ec4f54a112d6509d3ee0c68a3bb03ec54056c46843257efdb8  ui/scheduler/tests/windows_realtime_validation.py
（db.py / ffmpegaudit.py / logutil.py / fake_tree.py / sim_tests.py / sim_tests_extra.py 未改，哈希同 B1）
```

运行时文件未提交：`git ls-files` 中无 `.db/.db-shm/.db-wal/.log/.pyc/__pycache__/tests/*results*.json`。

---

## 5. 仍未验证 / 不敢声称

1. **真实 `tela.exe` 在严格托管下的行为**（CUDA 上下文释放、8GB 显存的真实占用、长时间跑的视频内存增长）——属 B2，本轮一次都没跑。
2. **CUDA 上下文在 `TerminateJobObject` 强杀后的清理**——没有真实 GPU 进程参与，不声称已清理。
3. **「桌面双击 bat」这一具体会话**没有专门复测；本轮全部是真实 Windows 内核 + 真实进程（只有被托管的子进程是假进程），但没有在真实生成场景下再验证一次。
4. **`serve` 的 `/health` 真实响应**只按 `longjob.py:203-209` 的既有逻辑实现，本轮用假 HTTP server 验证；没有启动真实 `tela serve`（不跑 Tela 的硬约束）。
5. **`serve_infer` 的 HTTP 推理链路**没有实现（B1 范围外），因此该 operation 当前必然被拒；B2 接入时需要补齐 `http_plan` 与持槽逻辑。
6. **多进程同时提交的真实竞争**没有做压测；并发=1 由状态机与单槽保证，但只在假进程下验证过 FIFO 顺序。
7. **严格模式下 `CreateProcessW` 的失败面**（例如目标被安全软件拦截、命令行超长）只覆盖了「文件不存在」「assign=FALSE」两类注入。

---

## 6. fail closed 实际触发记录（本轮实测触发过的路径）

| 触发点 | 触发方式 | 结果 |
| --- | --- | --- |
| `serve_infer` 提交 | 直接提交 | `ValidationError: serve_infer HTTP transport not implemented; operation unavailable`，不入库、不入队 |
| 通道不变量 | 构造 `HTTP + argv` / `CLI 无 argv` / `CONTROL + http_plan` | 全部被 `assert_channel_invariants()` 拒绝（T-R1-3 变异测试） |
| `CreateProcessW` 失败 | 不存在的可执行文件 | `CustodyError: CreateProcessW failed (err=2)`，任务 FAILED，无进程 |
| `AssignProcessToJobObject` FALSE | 注入 | `CustodyError`，`ResumeThread` 从未调用，无 marker，无残留进程 |
| `TerminateJobObject` FALSE | 注入 | 任务 `FAILED(termination unconfirmed)`，GPU 槽不释放，下一任务不启动 |
| 直接子进程退出但 Job 仍有活跃进程 | 孤儿树假进程 | 任务 `FAILED`（不认成功），残留被终止且确认后才释放槽 |
| serve 端口被占用 | 预置监听者 | 任务 FAILED，原因写入 `error`，不接管、不重试 |
| serve 健康超时 | `/health` 永不 ready | 任务 FAILED，进程树确认终止，`serve_owner` 为空 |
| serve_stop 终止未确认 | 同上机制 | owner 不清空、后续 GPU 任务被阻塞，事件 `serve_stop_unconfirmed` |

---

## 7. 验收 checklist（README §9）

- [x] `serve_infer` 任何路径都不构造 `tela render`；HTTP 未实现时提交被拒
- [x] 取消/超时后 `TerminateJobObject` 返回值被检查、Job 句柄有信号、`ActiveProcesses == 0`、直接子进程非 `STILL_ACTIVE`
- [x] 确认失败时槽不释放、任务 `FAILED(termination unconfirmed)`、下一任务不启动
- [x] GPU 子进程只在 `CREATE_SUSPENDED → 入 Job → ResumeThread` 全部成功后运行
- [x] 严格模式失败即 fail closed，无静默降级
- [x] `serve_start` 健康就绪后才成为 owner；`serve_stop` 不绕过调度状态机（入队 + 确认后清 owner）
- [x] 旧五个服务 SHA256 全部未变
- [x] 未运行真实 Tela；未进入 B2
- [x] 未提交任何运行时文件
- [x] 新增测试 16/16 通过，原有测试 10/10 + 2/2 + 5/5 通过（W5 为新增项）
