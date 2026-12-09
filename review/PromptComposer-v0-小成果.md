# PromptComposer v0 — 小成果实例（MVP 7 第一步）

## 1. 这一步做了什么

只做了一件事：**把已有的事件层输出翻译成可直接复制给 AI 视频生成软件的提示词**。

- 新增 `Tools/PromptComposer.swift`：独立命令行工具，只读 `frames.csv` + `events_p2.csv`（缺失时回退 `events.csv`）。
- 新增 `review/prompt_composer_check.py`：最小回归检查，27 条断言。
- 新增两份真实素材的可复制样本：`review/real-material/park/prompt.md`、`review/real-material/walk/prompt.md`。
- **未改动**事件检测器、姿态/跟踪模块、App target、任何冻结文件；未接入 GUI。

## 2. 复现命令（在仓库根目录执行）

```bash
swiftc -O -o /tmp/ia_prompt_composer Tools/PromptComposer.swift
/tmp/ia_prompt_composer review/real-material/park review/real-material/park/prompt.md
/tmp/ia_prompt_composer review/real-material/walk review/real-material/walk/prompt.md
python3 review/prompt_composer_check.py

# 事件层冻结回归（注意：必须用当前源码重新编译，不要复用 /tmp 旧二进制）
swiftc -O -o /tmp/ia_event_detector_p2f_current Tools/InteractionEventDetector.swift
BIN=/tmp/ia_event_detector_p2f_current python3 review/ia_p2_suite.py
```

## 3. 实测结果

| 项目 | 结果 |
|---|---|
| `swiftc Tools/PromptComposer.swift` | 0 error / 0 warning |
| park 样本 | 2 条 `approach` 候选事件，2216 字符 |
| walk 样本 | 1 条 `proximity_candidate` 候选事件，1474 字符 |
| 提示词回归 `prompt_composer_check.py` | `CHECKS=27 FAILS=0` |
| 事件层回归 `ia_p2_suite.py`（当前源码编译） | `TOTAL=180 FAILS=0` |
| 重复运行同一输入 | 输出逐字节一致 |
| 事件层 CSV | 未重新生成、未改动 |

说明：直接执行 `python3 review/ia_p2_suite.py` 会读到 `/tmp/ia_event_detector_p2f` 的旧二进制并出现 19 条失败；这不是源码回归，必须用 `BIN=` 指向当前编译产物。

## 4. 样本：park 中文可粘贴提示词

```text
画面中有两名人形，采样覆盖约 8.0 秒。
从 1.00 秒起，两人开始短促靠近，间距由约 2.67 个身位收窄到约 2.35 个身位，幅度可见，持续约 0.48 秒，最接近的部位是左手腕—右肘。
从 3.72 秒起，两人开始匀速靠近，间距由约 1.91 个身位收窄到约 1.39 个身位，幅度可见，持续约 0.76 秒，最接近的部位是左手腕—右肩。
需要说明的是，过程中有 13 帧画面里只剩一人，两人并非全程同框。
本分析未检出接触候选事件；以上只描述可观测的靠近、保持距离与分开，不构成接触事实。
```

## 5. 语义边界（v0 硬约束，已写进自检）

- 只出现「靠近 / 保持近距离 / 分开」等可观测描述；不输出拥抱、推搡、握手、打斗等语义判定。
- 不把 `proximity_candidate` 或 `possible_contact` 说成接触；所有事件均为 candidate、uncalibrated。
- 距离单位是**躯干长度（身位）**，不是米或像素。
- 单人帧、无人帧、多人物帧与时间缺口必须写进提示词，不假装两人全程同框。
- 内部 `pairKey` 不进入可粘贴提示词，只留在证据表。

## 6. 尚未做 / 尚未验

- 未做人工质量评估：提示词是否真的更适合 AI 视频生成软件，需 C 师与用户判断。
- 未接入 App，无 GUI 复制按钮。
- 未做单人动作描述（当前只覆盖双人关系事件）。
- 未做语义动作识别、真值标定、接触判定。
- 未覆盖交叉/遮挡场景；阈值未标定。
