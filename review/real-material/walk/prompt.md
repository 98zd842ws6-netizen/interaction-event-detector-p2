# 动作提示词（v0 原型）

> 由 `Tools/PromptComposer.swift` 从 `review/real-material/walk` 的事件层输出生成。
> 所有事件均为 **candidate**，阈值未标定（uncalibrated），不是接触/拥抱等语义判定。

**摘要**：两人在 8.7 秒内保持近距离 1 段，间距在约 1.07 到 0.94 个身位之间变化，部分事件的最近部位涉及手部。

## 一、素材概况

- 时长 8.72 s，采样间隔约 0.249 s，其中双人有效帧 36 帧
- pairKey：1-2
- 画面连续性：全程两人同框
- 单人平均关键点质量：0.706（0~1，越低越不可信）

## 二、动作时间线（候选事件，按时间排序）

1. **0.24–0.72s**（0.48s，3 帧，1-2）：处于近距离，期间间距最小约 0.94 个身位；最近的身体部位是 右手腕—左手腕（几乎贴合）；手部参与了这一段的最近距离

说明：`approach` / `separation` 是距离趋势（非递增 / 非递减且变化量 ≥0.30 身位、跨度 ≥0.40s）；
`proximity_candidate` 是「最近身体部位 ≤0.15 身位」的候选状态，**不等于接触**。

## 三、可粘贴的提示词（中文）

```text
画面中有两名人形，采样覆盖约 8.7 秒。
在 0.24 至 0.72 秒之间，两人维持在近距离状态，最近处约 0.94 个身位。
本分析未检出接触候选事件；以上只描述可观测的靠近、保持距离与分开，不构成接触事实。
```

## 四、Description (English)

```text
Two figures are visible in the shot, spanning about 8.7 seconds.
Between 0.24s and 0.72s they stay in close proximity, with a minimum gap of about 0.94 torso lengths.
No contact candidate event was detected in this analysis; only observable approaching, holding distance and parting are described.
```

## 五、证据与限制

| 事件 | 类型 | 时段 | 间距最小/最大（身位） | 最近部位 | 手部 | 质量 | 关闭原因 |
|---|---|---|---|---|---|---|---|
| EP000001 | proximity_candidate | 0.24–0.72 | 0.94 / 1.07 | rightWrist\|leftWrist | 是 | normal | threshold |

- 全部事件 `level=candidate`，`uncalibrated=true`：阈值未经真值标定。
- 距离单位是躯干长度（身位），不是米；同一画面里不同人的躯干长度可能不同。
- `proximity_candidate` 与 `possible_contact` 都是候选状态，**不能读作接触**。
- 未做任何语义动作识别：不判断拥抱、推搡、拉扯、握手。
- 本段未检出接触候选事件；提示词不包含接触描述。
