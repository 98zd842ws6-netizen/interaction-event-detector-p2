# 动作提示词（v0 原型）

> 由 `Tools/PromptComposer.swift` 从 `review/real-material/park` 的事件层输出生成。
> 所有事件均为 **candidate**，阈值未标定（uncalibrated），不是接触/拥抱等语义判定。

**摘要**：两人在 8.0 秒内相互靠近 2 次，间距在约 2.67 到 1.39 个身位之间变化，部分事件的最近部位涉及手部。

## 一、素材概况

- 时长 8.00 s，采样间隔约 0.250 s，其中双人有效帧 20 帧
- pairKey：1-2
- 画面连续性：**不是全程两人同框**（只有 1 人 13 帧），提示词中已如实保留该缺口
- 单人平均关键点质量：0.629（0~1，越低越不可信）

## 二、动作时间线（候选事件，按时间排序）

1. **1.00–1.48s**（0.48s，3 帧，1-2）：靠近，间距由约 2.67 收窄到约 2.35 个身位（可见、短促）；最近的身体部位是 左手腕—右肘（尚有一段距离）；手部参与了这一段的最近距离
2. **3.72–4.48s**（0.76s，4 帧，1-2）：靠近，间距由约 1.91 收窄到约 1.39 个身位（可见、匀速）；最近的身体部位是 左手腕—右肩（几乎贴合）；手部参与了这一段的最近距离；随后画面出现数据缺口

说明：`approach` / `separation` 是距离趋势（非递增 / 非递减且变化量 ≥0.30 身位、跨度 ≥0.40s）；
`proximity_candidate` 是「最近身体部位 ≤0.15 身位」的候选状态，**不等于接触**。

## 三、可粘贴的提示词（中文）

```text
画面中有两名人形，采样覆盖约 8.0 秒。
从 1.00 秒起，两人开始短促靠近，间距由约 2.67 个身位收窄到约 2.35 个身位，幅度可见，持续约 0.48 秒，最接近的部位是左手腕—右肘。
从 3.72 秒起，两人开始匀速靠近，间距由约 1.91 个身位收窄到约 1.39 个身位，幅度可见，持续约 0.76 秒，最接近的部位是左手腕—右肩。
需要说明的是，过程中有 13 帧画面里只剩一人，两人并非全程同框。
本分析未检出接触候选事件；以上只描述可观测的靠近、保持距离与分开，不构成接触事实。
```

## 四、Description (English)

```text
Two figures are visible in the shot, spanning about 8.0 seconds.
From 1.00s they approach each other, the gap narrowing from about 2.67 to 2.35 torso lengths over about 0.48s, with the closest body parts being leftWrist and rightElbow.
From 3.72s they approach each other, the gap narrowing from about 1.91 to 1.39 torso lengths over about 0.76s, with the closest body parts being leftWrist and rightShoulder.
Note that only one person is visible in 13 sampled frames, so the two are not on screen together the whole time.
No contact candidate event was detected in this analysis; only observable approaching, holding distance and parting are described.
```

## 五、证据与限制

| 事件 | 类型 | 时段 | 间距最小/最大（身位） | 最近部位 | 手部 | 质量 | 关闭原因 |
|---|---|---|---|---|---|---|---|
| EP000001 | approach | 1.00–1.48 | 2.35 / 2.67 | leftWrist\|rightElbow | 是 | normal | threshold |
| EP000002 | approach | 3.72–4.48 | 1.39 / 1.91 | leftWrist\|rightShoulder | 是 | normal | gap |

- 全部事件 `level=candidate`，`uncalibrated=true`：阈值未经真值标定。
- 距离单位是躯干长度（身位），不是米；同一画面里不同人的躯干长度可能不同。
- `proximity_candidate` 与 `possible_contact` 都是候选状态，**不能读作接触**。
- 未做任何语义动作识别：不判断拥抱、推搡、拉扯、握手。
- 本段未检出接触候选事件；提示词不包含接触描述。
