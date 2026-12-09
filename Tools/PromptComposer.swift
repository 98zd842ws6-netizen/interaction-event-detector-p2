import Foundation

// InteractionAnalyzer — 提示词生成原型 v0（MVP 7 的第一步）
//
// 独立 CLI，只读事件层输出，不修改任何冻结模块、不写 App、不依赖 Xcode target。
//
// 用法：PromptComposer <eventDir> [outputFile]
//   eventDir 需含 frames.csv 与 events_p2.csv（events.csv 作兜底）
//   省略 outputFile 时打印到 stdout
//
// 只做一件事：把"测量 + 候选事件"翻译成可直接粘贴给 AI 视频生成软件的描述。
//
// 硬纪律（与项目冻结语义一致）：
//   1) 只用 靠近 / 维持近距离 / 分开 这类可观测描述，不出现 拥抱、推搡、握手、打斗 等语义判定。
//   2) 所有事件都是 candidate，uncalibrated=true，必须在输出里如实标注。
//   3) 数据缺口（单人帧、无人帧、timeGap）必须写进提示词，不能假装两人全程同框。
//   4) 距离单位是"躯干长度"（身位），不是米、不是像素。

// MARK: - CSV

func parseCSV(_ text: String) -> [[String]] {
    var rows: [[String]] = []
    var field = ""
    var row: [String] = []
    var inQuotes = false
    let chars = Array(text.replacingOccurrences(of: "\r\n", with: "\n"))
    var i = 0
    while i < chars.count {
        let c = chars[i]
        if inQuotes {
            if c == "\"" {
                if i + 1 < chars.count, chars[i + 1] == "\"" { field.append("\""); i += 1 }
                else { inQuotes = false }
            } else { field.append(c) }
        } else {
            switch c {
            case "\"": inQuotes = true
            case ",": row.append(field); field = ""
            case "\n":
                row.append(field); field = ""
                if !(row.count == 1 && row[0].isEmpty) { rows.append(row) }
                row = []
            default: field.append(c)
            }
        }
        i += 1
    }
    if !field.isEmpty || !row.isEmpty { row.append(field); rows.append(row) }
    return rows
}

func readTable(_ path: String) -> [[String: String]]? {
    guard let text = try? String(contentsOfFile: path, encoding: .utf8) else { return nil }
    let rows = parseCSV(text)
    guard rows.count >= 2 else { return nil }
    let header = rows[0].map { $0.trimmingCharacters(in: .whitespaces) }
    return rows.dropFirst().map { r in
        var d: [String: String] = [:]
        for (idx, key) in header.enumerated() where idx < r.count { d[key] = r[idx] }
        return d
    }
}

func d(_ row: [String: String], _ key: String) -> Double? {
    guard let s = row[key], let v = Double(s) else { return nil }
    return v
}

func fmt(_ v: Double, _ digits: Int = 2) -> String {
    String(format: "%.\(digits)f", v)
}

// MARK: - 模型

struct FrameRow {
    let time: Double
    let pairKey: String
    let status: String
    let normDistance: Double?
    let minBodyJointNorm: Double?
    let proximity: Bool
    let quality: Double?
}

struct EventRow {
    let id: String
    let pairKey: String
    let type: String
    let start: Double
    let end: Double
    let frames: Int
    let distMin: Double?
    let distMean: Double?
    let distMax: Double?
    let jointMin: Double?
    let nearestJoint: String
    let handInvolved: Bool
    let qualityLevel: String
    let closeReason: String
    let level: String
    let uncalibrated: Bool
}

// MARK: - 语义映射（v0，阈值写死且只影响措辞，不改任何事件判定）

/// 距离变化幅度 → 措辞
func amplitudeWord(_ delta: Double) -> String {
    if delta >= 0.80 { return "明显" }
    if delta >= 0.30 { return "可见" }
    return "轻微"
}

/// 事件时长 → 措辞
func paceWord(_ duration: Double) -> String {
    if duration >= 1.50 { return "缓慢" }
    if duration >= 0.50 { return "匀速" }
    return "短促"
}

/// 最近身体部位之间的距离（躯干长度）→ 措辞
func jointProximityWord(_ v: Double?) -> String {
    guard let v else { return "距离未知" }
    if v <= 0.30 { return "几乎贴合" }
    if v <= 0.60 { return "非常接近" }
    if v <= 1.00 { return "明显接近" }
    return "尚有一段距离"
}

func eventTypeZH(_ t: String) -> String {
    switch t {
    case "approach": return "靠近"
    case "separation": return "分开"
    case "proximity_candidate": return "处于近距离"
    case "possible_contact": return "近距离接触候选"
    case "sustained_proximity_candidate": return "持续保持近距离"
    case "proximity_candidate_ended": return "近距离状态结束"
    default: return t
    }
}

func eventTypeEN(_ t: String) -> String {
    switch t {
    case "approach": return "moves closer"
    case "separation": return "moves apart"
    case "proximity_candidate": return "stays close"
    case "possible_contact": return "possible contact"
    case "sustained_proximity_candidate": return "keeps close proximity"
    case "proximity_candidate_ended": return "close proximity ends"
    default: return t
    }
}

/// 关节名中文化，只做标签翻译，不做语义推断
func jointZH(_ name: String) -> String {
    let map: [String: String] = [
        "nose": "鼻", "neck": "颈", "root": "躯干根",
        "leftShoulder": "左肩", "rightShoulder": "右肩",
        "leftElbow": "左肘", "rightElbow": "右肘",
        "leftWrist": "左手腕", "rightWrist": "右手腕",
        "leftHip": "左髋", "rightHip": "右髋",
        "leftKnee": "左膝", "rightKnee": "右膝",
        "leftAnkle": "左踝", "rightAnkle": "右踝",
        "leftEye": "左眼", "rightEye": "右眼",
        "leftEar": "左耳", "rightEar": "右耳"
    ]
    return name.split(separator: "|").map { map[String($0)] ?? String($0) }.joined(separator: "—")
}

// MARK: - 主流程

let args = CommandLine.arguments
guard args.count >= 2 else {
    print("用法: PromptComposer <eventDir> [outputFile]")
    print("  eventDir 需含 frames.csv 与 events_p2.csv（events.csv 作兜底）")
    exit(2)
}
let dir = args[1].hasSuffix("/") ? String(args[1].dropLast()) : args[1]

guard let frameTable = readTable("\(dir)/frames.csv") else {
    print("ERROR=无法读取 \(dir)/frames.csv")
    exit(1)
}
let eventPath = FileManager.default.fileExists(atPath: "\(dir)/events_p2.csv")
    ? "\(dir)/events_p2.csv" : "\(dir)/events.csv"
guard let eventTable = readTable(eventPath) else {
    print("ERROR=无法读取事件表（events_p2.csv / events.csv）")
    exit(1)
}

let frames: [FrameRow] = frameTable.compactMap { r in
    guard let t = d(r, "actualTime") else { return nil }
    return FrameRow(
        time: t,
        pairKey: r["pairKey"] ?? "",
        status: r["status"] ?? "",
        normDistance: d(r, "normDistance"),
        minBodyJointNorm: d(r, "minBodyJointNorm"),
        proximity: (r["proximityCandidate"] ?? "").lowercased() == "true",
        quality: d(r, "qualityA")
    )
}

let events: [EventRow] = eventTable.compactMap { r in
    guard let type = r["eventType"], let start = d(r, "startActualTime"),
          let end = d(r, "endActualTime") else { return nil }
    guard ["approach", "separation", "proximity_candidate",
           "possible_contact", "sustained_proximity_candidate",
           "proximity_candidate_ended"].contains(type) else { return nil }
    return EventRow(
        id: r["eventId"] ?? "",
        pairKey: r["pairKey"] ?? "",
        type: type,
        start: start,
        end: end,
        frames: Int(d(r, "frames") ?? 0),
        distMin: d(r, "normDistanceMin"),
        distMean: d(r, "normDistanceMean"),
        distMax: d(r, "normDistanceMax"),
        jointMin: d(r, "minBodyJointNormMin"),
        nearestJoint: r["nearestJointPair"] ?? "",
        handInvolved: (r["handInvolved"] ?? "").lowercased() == "true",
        qualityLevel: r["dataQualityLevel"] ?? "",
        closeReason: r["closeReason"] ?? "",
        level: r["level"] ?? "",
        uncalibrated: (r["uncalibrated"] ?? "").lowercased() == "true"
    )
}.sorted { $0.start < $1.start }
let contactCandidates = events.filter { $0.type == "possible_contact" }

// ---- 素材概况 ----
let okFrames = frames.filter { $0.status == "ok" }
let singleFrames = frames.filter { $0.status == "gap_single" }
let emptyFrames = frames.filter { $0.status == "gap_empty" }
let multiFrames = frames.filter { $0.status == "multi_person" }
let duration = frames.map(\.time).max() ?? 0
let pairKeys = Array(Set(okFrames.map(\.pairKey))).sorted()
let dt = frames.count >= 2 ? (frames.map(\.time).max()! - frames.map(\.time).min()!) / Double(max(1, frames.count - 1)) : 0
let qualityMean = okFrames.compactMap(\.quality).reduce(0, +) / Double(max(1, okFrames.compactMap(\.quality).count))

// ---- 文本拼装 ----
var out: [String] = []
out.append("# 动作提示词（v0 原型）")
out.append("")
out.append("> 由 `Tools/PromptComposer.swift` 从 `\(dir)` 的事件层输出生成。")
out.append("> 所有事件均为 **candidate**，阈值未标定（uncalibrated），不是接触/拥抱等语义判定。")
out.append("")

// 一句话摘要
var headline: [String] = []
if events.isEmpty {
    headline.append("整段未检测到可描述的两人互动事件")
} else {
    let approaches = events.filter { $0.type == "approach" }
    let separations = events.filter { $0.type == "separation" }
    let closeStates = events.filter { $0.type == "proximity_candidate" || $0.type == "sustained_proximity_candidate" }
    var parts: [String] = []
    if !approaches.isEmpty { parts.append("相互靠近 \(approaches.count) 次") }
    if !separations.isEmpty { parts.append("分开 \(separations.count) 次") }
    if !closeStates.isEmpty { parts.append("保持近距离 \(closeStates.count) 段") }
    headline.append("两人在 \(fmt(duration, 1)) 秒内" + parts.joined(separator: "、"))
    if let globalMin = events.compactMap(\.distMin).min(), let globalMax = events.compactMap(\.distMax).max() {
        headline.append("，间距在约 \(fmt(globalMax)) 到 \(fmt(globalMin)) 个身位之间变化")
    }
    if events.contains(where: { $0.handInvolved }) { headline.append("，部分事件的最近部位涉及手部") }
}
out.append("**摘要**：" + headline.joined() + "。")
out.append("")

// 素材
out.append("## 一、素材概况")
out.append("")
out.append("- 时长 \(fmt(duration)) s，采样间隔约 \(fmt(dt, 3)) s，其中双人有效帧 \(okFrames.count) 帧")
out.append("- pairKey：\(pairKeys.isEmpty ? "无" : pairKeys.joined(separator: "、"))")
var gaps: [String] = []
if !singleFrames.isEmpty { gaps.append("只有 1 人 \(singleFrames.count) 帧") }
if !emptyFrames.isEmpty { gaps.append("无人 \(emptyFrames.count) 帧") }
if !multiFrames.isEmpty { gaps.append("多于 2 人 \(multiFrames.count) 帧") }
if gaps.isEmpty {
    out.append("- 画面连续性：全程两人同框")
} else {
    out.append("- 画面连续性：**不是全程两人同框**（" + gaps.joined(separator: "，") + "），提示词中已如实保留该缺口")
}
out.append("- 单人平均关键点质量：\(fmt(qualityMean, 3))（0~1，越低越不可信）")
out.append("")

// 时间线
out.append("## 二、动作时间线（候选事件，按时间排序）")
out.append("")
if events.isEmpty {
    out.append("无事件。")
} else {
    for (i, e) in events.enumerated() {
        let dur = e.end - e.start
        var line = "\(i + 1). **\(fmt(e.start))–\(fmt(e.end))s**（\(fmt(dur))s，\(e.frames) 帧，\(e.pairKey)）：\(eventTypeZH(e.type))"
        switch e.type {
        case "approach":
            if let hi = e.distMax, let lo = e.distMin {
                line += "，间距由约 \(fmt(hi)) 收窄到约 \(fmt(lo)) 个身位（\(amplitudeWord(hi - lo))、\(paceWord(dur))）"
            }
        case "separation":
            if let hi = e.distMax, let lo = e.distMin {
                line += "，间距由约 \(fmt(lo)) 拉开到约 \(fmt(hi)) 个身位（\(amplitudeWord(hi - lo))、\(paceWord(dur))）"
            }
        case "proximity_candidate", "possible_contact", "sustained_proximity_candidate":
            if let lo = e.distMin {
                line += "，期间间距最小约 \(fmt(lo)) 个身位"
            }
        default:
            break
        }
        if !e.nearestJoint.isEmpty {
            line += "；最近的身体部位是 \(jointZH(e.nearestJoint))（\(jointProximityWord(e.jointMin))）"
        }
        if e.handInvolved { line += "；手部参与了这一段的最近距离" }
        if e.closeReason == "gap" { line += "；随后画面出现数据缺口" }
        if e.qualityLevel != "normal" { line += "；**数据质量 \(e.qualityLevel)**，该段可信度下降" }
        out.append(line)
    }
    out.append("")
    out.append("说明：`approach` / `separation` 是距离趋势（非递增 / 非递减且变化量 ≥0.30 身位、跨度 ≥0.40s）；")
    out.append("`proximity_candidate` 是「最近身体部位 ≤0.15 身位」的候选状态，**不等于接触**。")
}
out.append("")

// 中文提示词
out.append("## 三、可粘贴的提示词（中文）")
out.append("")
out.append("```text")
var zh: [String] = []
zh.append("画面中有两名人形，采样覆盖约 \(fmt(duration, 1)) 秒。")
if events.isEmpty {
    zh.append("整段两人没有明显的相互靠近或分开趋势，基本保持各自位置。")
} else {
    for e in events {
        let dur = e.end - e.start
        switch e.type {
        case "approach":
            var s = "从 \(fmt(e.start)) 秒起，两人开始\(paceWord(dur))靠近"
            if let hi = e.distMax, let lo = e.distMin {
                s += "，间距由约 \(fmt(hi)) 个身位收窄到约 \(fmt(lo)) 个身位，幅度\(amplitudeWord(hi - lo))"
            }
            s += "，持续约 \(fmt(dur)) 秒"
            if !e.nearestJoint.isEmpty { s += "，最接近的部位是\(jointZH(e.nearestJoint))" }
            zh.append(s + "。")
        case "separation":
            var s = "到 \(fmt(e.start)) 秒，两人开始分开"
            if let hi = e.distMax, let lo = e.distMin {
                s += "，间距从约 \(fmt(lo)) 拉大到约 \(fmt(hi)) 个身位"
            }
            zh.append(s + "。")
        case "proximity_candidate", "possible_contact":
            var s = "在 \(fmt(e.start)) 至 \(fmt(e.end)) 秒之间，两人维持在近距离状态"
            if let lo = e.distMin { s += "，最近处约 \(fmt(lo)) 个身位" }
            zh.append(s + "。")
        case "sustained_proximity_candidate":
            zh.append("这段近距离状态持续了约 \(fmt(dur)) 秒（\(fmt(e.start))–\(fmt(e.end)) 秒）。")
        case "proximity_candidate_ended":
            zh.append("到 \(fmt(e.end)) 秒，近距离状态结束。")
        default:
            break
        }
    }
}
if !singleFrames.isEmpty {
    zh.append("需要说明的是，过程中有 \(singleFrames.count) 帧画面里只剩一人，两人并非全程同框。")
}
if contactCandidates.isEmpty {
    zh.append("本分析未检出接触候选事件；以上只描述可观测的靠近、保持距离与分开，不构成接触事实。")
} else {
    zh.append("本分析检出 \(contactCandidates.count) 条接触候选事件，阈值未经标定，不能读作接触事实；以上只描述可观测的距离变化。")
}
out.append(contentsOf: zh)
out.append("```")
out.append("")

// 英文提示词
out.append("## 四、Description (English)")
out.append("")
out.append("```text")
var en: [String] = []
en.append("Two figures are visible in the shot, spanning about \(fmt(duration, 1)) seconds.")
if events.isEmpty {
    en.append("They show no clear tendency to move closer or apart and keep their positions.")
} else {
    for e in events {
        let dur = e.end - e.start
        switch e.type {
        case "approach":
            var s = "From \(fmt(e.start))s they approach each other"
            if let hi = e.distMax, let lo = e.distMin {
                s += ", the gap narrowing from about \(fmt(hi)) to \(fmt(lo)) torso lengths"
            }
            s += " over about \(fmt(dur))s"
            if !e.nearestJoint.isEmpty { s += ", with the closest body parts being \(e.nearestJoint.replacingOccurrences(of: "|", with: " and "))" }
            en.append(s + ".")
        case "separation":
            var s = "From \(fmt(e.start))s they move apart"
            if let hi = e.distMax, let lo = e.distMin { s += ", the gap widening from about \(fmt(lo)) to \(fmt(hi)) torso lengths" }
            en.append(s + ".")
        case "proximity_candidate", "possible_contact":
            var s = "Between \(fmt(e.start))s and \(fmt(e.end))s they stay in close proximity"
            if let lo = e.distMin { s += ", with a minimum gap of about \(fmt(lo)) torso lengths" }
            en.append(s + ".")
        case "sustained_proximity_candidate":
            en.append("This close proximity holds for about \(fmt(dur))s (\(fmt(e.start))-\(fmt(e.end))s).")
        case "proximity_candidate_ended":
            en.append("The close proximity ends around \(fmt(e.end))s.")
        default:
            break
        }
    }
}
if !singleFrames.isEmpty {
    en.append("Note that only one person is visible in \(singleFrames.count) sampled frames, so the two are not on screen together the whole time.")
}
if contactCandidates.isEmpty {
    en.append("No contact candidate event was detected in this analysis; only observable approaching, holding distance and parting are described.")
} else {
    en.append("This analysis detected \(contactCandidates.count) uncalibrated contact candidate event(s); they are not evidence of physical contact. Only observable distance changes are described.")
}
out.append(contentsOf: en)
out.append("```")
out.append("")

// 证据与限制
out.append("## 五、证据与限制")
out.append("")
out.append("| 事件 | 类型 | 时段 | 间距最小/最大（身位） | 最近部位 | 手部 | 质量 | 关闭原因 |")
out.append("|---|---|---|---|---|---|---|---|")
for e in events {
    let jointCell = e.nearestJoint.isEmpty ? "-" : e.nearestJoint.replacingOccurrences(of: "|", with: "\\|")
    out.append("| \(e.id) | \(e.type) | \(fmt(e.start))–\(fmt(e.end)) | \(e.distMin.map { fmt($0) } ?? "-") / \(e.distMax.map { fmt($0) } ?? "-") | \(jointCell) | \(e.handInvolved ? "是" : "否") | \(e.qualityLevel) | \(e.closeReason) |")
}
out.append("")
out.append("- 全部事件 `level=\(events.first?.level ?? "candidate")`，`uncalibrated=\(events.contains { $0.uncalibrated })`：阈值未经真值标定。")
out.append("- 距离单位是躯干长度（身位），不是米；同一画面里不同人的躯干长度可能不同。")
out.append("- `proximity_candidate` 与 `possible_contact` 都是候选状态，**不能读作接触**。")
out.append("- 未做任何语义动作识别：不判断拥抱、推搡、拉扯、握手。")
if contactCandidates.isEmpty {
    out.append("- 本段未检出接触候选事件；提示词不包含接触描述。")
} else {
    out.append("- 本段检出 \(contactCandidates.count) 条 `possible_contact` 候选事件，仍为未标定候选，不等于接触。")
}

let text = out.joined(separator: "\n") + "\n"
if args.count >= 3 {
    do {
        try text.write(toFile: args[2], atomically: true, encoding: .utf8)
        print("promptFile=\(args[2])")
        print("events=\(events.count) chars=\(text.count)")
        print("RESULT=DONE")
    } catch {
        print("ERROR=写入失败 \(error.localizedDescription)")
        exit(1)
    }
} else {
    print(text)
}
