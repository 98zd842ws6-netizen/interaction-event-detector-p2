# 真实素材回归基线

补齐此前缺失的「真实素材冻结回归」：四组旧素材的 `frames.csv` 输入目录已随 `/tmp` 清理消失，这里用仍存在的两个视频重新导出并固化，作为后续真实素材回归的基线。

## 素材与指纹

| 目录 | 视频 | sha256 |
|---|---|---|
| `park/` | 双人公园场景，1920×1080 | `33c5c007378f825a170e03a5b267133d625b448b4aedb49f932dba85f35d347f` |
| `walk/` | 双人行走场景，1280×720 | `6c5172c0e0f5ea5958f27717ddc836e8d0c5ca91587990492ec9a01161757759` |

视频本身不入库（体积 5.1MB / 2.7MB），只保留指纹以便核对是否为同一素材。

## 生成方式（可复现）

```bash
# 导出器：PairRelationAnalyzer（冻结模块，未改动）
swiftc -O Tools/PairRelationAnalyzer.swift \
          InteractionAnalyzer/Utilities/PoseTracker.swift \
          InteractionAnalyzer/Utilities/PoseAnalyzer.swift \
          InteractionAnalyzer/Utilities/PoseOverlayRenderer.swift \
          -o /tmp/ia_pair_export

/tmp/ia_pair_export <video.mp4> 4 /tmp/real_park 0    # 4 FPS，pngCount=0
/tmp/ia_pair_export <video.mp4> 4 /tmp/real_walk 0
```

导出后取 `frames.csv` / `windows.csv` / `windows_overview.csv` 入库。

## 当前基线结果

| 素材 | 帧数 | pairKey | 事件（`events.csv`） |
|---|---|---|---|
| `park/` | 33 行（20 ok + 13 gap_single） | 仅 `1-2` | `approach 1-2 1.000~1.480 frames=3 close=threshold`；`approach 1-2 3.720~4.480 frames=4 close=gap` |
| `walk/` | 36 行（全 ok） | 仅 `1-2` | `proximity_candidate 1-2 0.240~0.720 frames=3 close=threshold` |

P2 接触类事件：两个素材均为 **0 条**（`possible_contact` / `sustained` / `ended` 全 0），与之前一致。

## 用途与限制

- **用途**：`events.csv/json`、`events_p2.csv/json` 为冻结基线，改动算法后应逐字节比对。
- **限制 1**：两个素材都只有单一 `pairKey`（`1-2`），**不经过 pairChanged 路径**，因此不能用它验证 P1-03 的跨片段隔离；P1-03 只有合成用例覆盖。
- **限制 2**：素材只有两人、无交叉遮挡、无接触，接触类事件仍为 0 条。真实视频的接触类事件至今**没有任何真实素材覆盖**。
- 上述两点是能力缺口，不是本次改动引入的问题。

## 校验方式

```bash
swiftc -O Tools/InteractionEventDetector.swift -o /tmp/ia_det
/tmp/ia_det review/real-material/park /tmp/out_park
diff review/real-material/park/events_p2.csv /tmp/out_park/events_p2.csv
```

P1-03 修复前后（`ea6a714` vs `c0f72a9`）跑本目录：8 个输出文件（2 素材 × 4 文件）**逐字节相同**，说明修复未改变真实素材上的行为。
