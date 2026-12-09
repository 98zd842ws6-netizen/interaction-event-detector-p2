# 给 C師 的实况总结：tela 真实形态 vs 我当前的 B1 成品

> 性质：**只读调研 + 实况汇报**。未修改五个服务、五个 BAT、presets、models。
> 触发原因：我用 320×192 / 480×288 跑通了链路，但那是"验证片"，不是这个项目真实的产品画质。晨宝要求先把项目读明白再说。

---

## 0. 一句话结论

这个项目的真实形态是：**五个独立 HTTP 服务（7861–7865）+ 五个双击 BAT + 四份 preset + 一个 0.5.18 的 tela 引擎**，生成质量靠"**LoRA 四步/八步 + 960×544 + 73 帧 + 长视频分窗 + 音频生成**"这套参数组合撑起来；
我的 B1 成品目前只支持这套参数里的**一小部分**，默认尺寸还只有 640×384，所以它能"跑通"，但**还还原不了真实出片**。

---

## 1. 项目真实形态（本地为准）

### 1.1 GitHub 上有什么、没有什么

| 检查项 | 结果 |
| --- | --- |
| 仓库 | `98zd842ws6-netizen/interaction-event-detector-p2` |
| 分支 | `main`、`b1-scheduler-review`（`bb2635b`）、`b1-design-review`（`2bce90f`）、`b1-impl`（`7766286`） |
| `main` 内容 | 只有 `LICENSE`、`README.md`、`Tools/`、`review/` |
| 五个服务 / BAT / presets | **不在任何分支里**（`git ls-tree` 全仓扫描无 `*.bat`、无 `server.py/longjob/refjob/windowjob/colorjob`） |

结论：**GitHub 上这个仓库是另一条线（P2 事件识别）**，tela 应用本体只存在本机 `D:\aipower\tela`。这一点此前没人明确说过。

### 1.2 本地结构

```
D:\aipower\tela\
├─ bin\tela.exe                     0.5.18 (abi v5, CUDA 13.4)
├─ models\                          3 个 INT8 checkpoint + 1 个 int4 文本编码器 + VAE
├─ presets\                         anyflow2-t2va / anyflow2-ref2va / default / viggle-remake
├─ ui\server.py     (7861)          主控制台：文生图/文生视频/图生视频
├─ ui\longjob.py    (7862)          长视频（分段+拼接）
├─ ui\windowjob.py  (7863)          长镜头（首帧+窗口）
├─ ui\refjob.py     (7864)          锁人物（参考图）
├─ ui\colorjob.py   (7865)          稳色长视频
├─ 启动控制台.bat / 长视频.bat / 长镜头.bat / 锁人物.bat / 稳色长视频.bat
└─ start_gpu_scheduler.bat          我加的调度器入口（8790）
```

### 1.3 双击 BAT 的真实行为

五个 BAT 结构一致：

1. `cd /d %~dp0`；
2. `netstat` 查自己的端口（7861–7865），已监听就只开浏览器、退出；
3. 依次尝试 `D:\aipower\.venv\Scripts\python.exe` → workbuddy 3.13 → Python311 → `python`；
4. `"%PY%" ui\<service>.py`，退出后 `pause`。

长视频/长镜头/稳色三个服务内部**再起一个 `tela serve` 在 8770**（三份代码几乎一样，`SERVE_PORT = 8770` 硬编码）——这就是历史审计里说的"8770 冲突"。

---

## 2. 真实生成参数（以 `ui/server.py:150-260` 为准）

### 2.1 尺寸与帧数

| 项 | 真实规则 |
| --- | --- |
| 默认尺寸 | **960×544**（`snap32` 对齐 32） |
| 上限 | 视频 `1400²`、图片 `4400²`，超了直接报"8G 显存扛不住" |
| 默认帧数 | **73**；按秒数时 `17k+5`；`>141` 帧自动加窗口 |

### 2.2 四档速度（LoRA 决定质量与步数）

| 模式 | 真实参数 |
| --- | --- |
| 4 步 anyflow T2V | `--lora anyflow2_h3_t2va_33b_4step_bf16:1.0:fold --sampler euler --cfg 1.0 --shift 12/3 --steps 4 --spark on` |
| 4 步 anyflow ref | 换成 `anyflow2_h3_ref2va…` + ref checkpoint |
| 2 步 pi-H3 | `--lora none --sampler piflow --steps 2 --shift 12/3 --spark on --dwd-adapter pi_h3_1_5_*_4step…` |
| 8 步 turbo | `--lora minimax_h3_fl2v_turbo_8step…:1.0 --sampler euler --cfg 1.0 --shift 6/3 --knots 1.0,0.976…0.0` |
| 兜底 | `--lora none --sampler euler --cfg 1.0 --shift 12/3 --steps 25` |

### 2.3 其它真实参数

- 参考图：`--ref <path>:0.92mp`（不是 0.5mp）；
- 首/尾帧：`--first-frame` / `--last-frame`；
- 长视频/长镜头：`--window-frames 141 --window-overlap 39 --window-blend warmup:4:5`；
- 音频：默认 `generate`，并往 prompt 里追加 `overall_soundscape: … No background music. non_diegetic_music: N/A`；
- 显存：`--vram-budget 8gb`；
- serve：`--checkpoint … --quant dit=int8 --quant vae-video-dec=int8 [--lora …] --vram-budget 8gb --listen 127.0.0.1:8770`。

### 2.4 presets 的坑

`presets/anyflow2-t2va.txt` 只有 lora/sampler/cfg/shift/steps/spark；`presets/default.txt` 指向的 `Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors` **本机不存在**。
`server.py` 里有一句明确注释：**"显式写全参数，绕开 presets/anyflow2-t2va.txt 里不存在的 checkpoint 名"**——也就是说 preset 目前不能直接拿来用，参数必须像 server.py 那样显式摊开。

---

## 3. 我此前成品的偏差（对照真实用法）

| 维度 | 真实项目 | 我的 B1 成品（`b1-impl`） |
| --- | --- | --- |
| 默认尺寸 | 960×544 | 640×384（实际测试用了 320×192 / 480×288） |
| 默认帧数 | 73 | 未设默认（测试用 5 / 16 帧） |
| LoRA | `file:1.0:fold` 四档，含 turbo8 / pi2 | 只支持 `file[:strength]`，**无 `:fold`、无 dwd-adapter** |
| sampler 白名单 | lcm/euler/piflow/res_multistep/er_sde/euler_ancestral/dpmpp_2m/_sde/dpmpp_3m_sde | 只有 5 个，缺 lcm/er_sde/euler_ancestral 等 |
| 音频 | 默认 `generate` + 音景提示 | 只允许 `none/off/silent` |
| 窗口长视频 | `window-frames/overlap/blend` | **完全不支持** |
| 参考图 | `:0.92mp` | 硬编码 `:0.5mp` |
| preset | 目录存在（但当前不可直接用） | 不支持 |
| 图生图/图片模式 | `--image-vae auto`、`frames=1` | 不支持 |
| 五服务接入 | 五个入口 | 未接（B2） |

**结论**：我的调度器现在能证明"任务能托管、能出片、退出有证据"，但**参数表达力只覆盖真实用法的子集**，所以产出的是"链路验证片"，不是这个项目日常出的那种片子。

---

## 4. 真实跑过的实证（不是纸上）

| 任务 | 结果 |
| --- | --- |
| 320×192 / 5 帧 | 成功，33.5s，`rc=0`，mp4 5 帧 H.264 |
| 480×288 / 16 帧（Tela 输出 22 帧） | 成功，433KB |
| 证据链 | `slot_released path=natural_exit confirmed=True`；`guardian_release {confirmed:true,kind:cleanup_complete}`；账本 120 条哈希链验证通过 |

真实生成还暴露并修掉了两个 bug（`b1-impl@7766286`）：

1. **残留判定太急**：直系子进程 `rc=0` 退出瞬间 Job 里还有 2 个进程（收尾），被误判 FAILED，片其实已写出 → 加 5s drain grace；
2. **launch/watchdog 竞态**：`_running` 先挂上、watchdog 看到 `launched_at=0` 立即超时取消 → 加 `launch_done` 门、launch 开始即设 `launched_at`。

---

## 5. 要变成"真产品"必须补的

1. **参数层对齐 `server.py` 的构参逻辑**：lora（含 `:fold`）、sampler 全集、knots、spark、dwd-adapter、window-*、audio generate+音景、ref 0.92mp、image-vae、first/last-frame。
2. **默认值对齐**：960×544、73 帧、8gb、audio generate。
3. **serve 单实例**：8770 只能有一个人持有；长视频/长镜头/稳色三份重复代码要收敛（B2 的前提）。
4. **长视频分窗 + ffmpeg 拼接/抽帧**：这些是 CPU 后处理，不进 GPU 队列，但要接进调度器的任务模型。
5. **五服务接入**（B2）：五个入口改走 `client.py`，fail closed。
6. **画质档位**：把"4 步 anyflow / 8 步 turbo / 2 步 pi2"做成白名单枚举，而不是让调用方随便传。

---

## 6. 需要 C師 表态的三件事

1. **参数层重构范围**：是否允许把 `server.py` 里的"模式→参数"逻辑抽成 `ui/scheduler/params.py`（共享构参），B2 时五个服务都调它？这算不算"改旧服务"？
2. **默认档位**：调度器默认按真实值（960×544 / 73 帧）还是保留低配档给 8G 卡做兜底？
3. **serve 归属**：8770 由调度器单点持有（我方案 A）还是三服务各起（现状冲突）？这决定 B2 能不能做。

---

## 7. 未验证 / 风险

- 960×544 / 73 帧 / 长视频分窗在本机**没跑过**（只跑到 480×288）；
- 桌面双击 BAT 的真实会话没跑过（当前都在沙箱里）；
- Job 仍由调度器创建，Guardian 是 adopt 后才持副本（创建瞬间无第二见证人）；
- 真实 Tela 在锁定部署下的 CUDA/显存长时行为未测。

---

## 8. 追加实证（按真实参数跑的成品片）

按 `server.py` 的 4 步 anyflow 组合，通过调度器跑了一条**真实规格**：

| 项 | 值 |
| --- | --- |
| 尺寸/帧数 | **960×544 / 73 帧**（真实默认） |
| 参数 | `--lora anyflow2_h3_t2va_33b_4step:1.0:fold --sampler euler --cfg 1.0 --shift 12/3 --steps 4 --spark on --vram-budget 8gb` |
| 结果 | 成功，37.4s，1.25MB，H.264 |
| 显存 | 峰值 6340MiB / 8187MiB（`qkv_chunk=ON`） |
| 证据 | `slot_released path=natural_exit confirmed=True` + `guardian_release cleanup_complete` |

结论修正：**调度器的参数层已经能表达真实四步组合**（`:fold` 是支持的），但默认值、音频、窗口长视频、ref 0.92mp、preset、dwd 仍然缺。
下一步优先级：默认值对齐 960×544/73 + 音频 generate → 再补 window/ref/dwd → 再接五服务。
---

## 9. 我的困惑（请 C師 直接回答，不要客气）

> 这些是我读代码和跑生成后**真的没想明白**的地方，不是客套问题。

### 9.1 关于仓库

1. **产品本体为什么不在 GitHub 上？** 仓库只有 P2 识别和我的调度器；五个服务、五个 BAT、presets、ui/*.html 都只在本机。是有意不公开，还是漏了？如果要做"多人可维护"，这些代码应该进哪里？
2. 如果我把 `ui/` 五个服务提进仓库，**是否等于擅自扩大公开范围**？我不敢动。

### 9.2 关于 preset 与模型命名

3. `presets/default.txt` 写的是 `Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors`，`anyflow2-ref2va.txt` 也写同名 checkpoint，**本机根本没有这些文件**；`default.txt` 还引用了 `pika_h3_flex_ref2va_v1_bf16.safetensors`，也不存在。
   这是历史遗留、还是模型被改名了？**preset 到底还算不算"官方用法"？**
4. `server.py` 的注释说"绕开 presets 里不存在的 checkpoint 名"，说明作者自己也知道。那我做调度器时**该以 preset 为准，还是以 server.py 的显式参数为准？**

### 9.3 关于五个服务与重叠

5. **长视频/长镜头/稳色三个服务 87–96% 代码重复**，且都硬编码 `tela serve` 8770。这是有意的"各自独立"，还是当初复制粘贴？B2 要接调度器时，是**三个都保留**，还是先合并成一个再接？
6. 8770 的归属：真实使用中到底是哪个服务在用？三个人同时双击 BAT 时是不是必然打架？我没敢实测（怕打断你正在用的服务）。

### 9.4 关于画质与显存

7. 真实默认是 **960×544 / 73 帧**，我实测峰值 6340MiB / 8187MiB，**余量只有 1.8GB**。如果再叠 `--ref 0.92mp` 或长视频窗口，会不会 OOM？我**没敢**在真实使用时段跑这种组合。
8. 8 步 turbo 和 2 步 pi2 我只读了参数、**没实际跑过**；它们和 4 步 anyflow 的画质差异、显存差异，我没有数据。

### 9.5 关于"成品"的定义

9. 你说的"成品"，是指：
   - a) 调度器 + 五个现有网页都能用（B2 全量接入）；
   - b) 一个**统一的新网页**，把五种模式收到一起；
   - c) 只要命令行/API 能稳定出片，界面以后再说？
   我现在的成品只有 API + 调度器，**没有界面**，这可能不是你要的"成品"。
10. "先生成视频"这条线，**是否允许我继续占用 GPU 跑测试**？我每次跑都会让这台机器忙 30 秒到几分钟；如果你在同时用网页，会互相抢卡。

### 9.6 关于流程

11. C师 的规矩是"设计批准前不动代码"，但你让我"先做成品"。我现在的做法是：**代码只进 `b1-impl`，不碰 C师 的 `b1-scheduler-review`**。这个折中他认可吗？如果不认可，我应该把 `b1-impl` 全部回退成设计文档吗？
12. 设计文档已经到第八轮，C师 还没给"设计通过"的可勾选标准。我需要一个**停止条件**，否则我会一直改文档而不是改产品。