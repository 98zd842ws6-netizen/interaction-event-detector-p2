import Foundation

// InteractionAnalyzer — 双人互动事件识别 P1
//
// 独立 CLI，不加入 Xcode target，不修改 project.pbxproj，不依赖任何已冻结模块的源码。
// 只读三份 CSV（frames / windows / windows_overview），输出 events.csv / events.json。
//
// 用法：InteractionEventDetector <inputDir> [outputDir]
//   inputDir 需含 frames.csv、windows.csv、windows_overview.csv
//   省略 outputDir 时写到 inputDir。
//
// P1 只实现：approach / proximity_candidate / separation
// 不实现任何 contact 类事件（possible_contact / sustained / ended 均留给 P2）。
// 不做冷却、去抖、suppressed 统计（P3）。

// MARK: - 基础类型

enum EventType: String, CaseIterable {
    case approach
    case proximityCandidate = "proximity_candidate"
    case separation
    // P2 新增（声明在 P1 三类之后，保持 P1 视图的枚举顺序不变）
    case possibleContact = "possible_contact"
    case sustainedProximityCandidate = "sustained_proximity_candidate"
    case proximityCandidateEnded = "proximity_candidate_ended"

    /// P1 冻结的三类。P1 视图的遍历一律用它，避免新增类型改变 P1 输出字节。
    static let p1Cases: [EventType] = [.approach, .proximityCandidate, .separation]

    var isP2Contact: Bool {
        switch self {
        case .approach, .proximityCandidate, .separation:
            return false
        case .possibleContact, .sustainedProximityCandidate, .proximityCandidateEnded:
            return true
        }
    }
}

enum CloseReason: String {
    case threshold
    case gap
    case timeGap = "timeGap"
    case pairChanged
    case dataEnd
    case upgraded          // P1 预期 0，仅占位
}

struct FrameRowLite {
    let rowIndex: Int
    let requestedTime: Double
    let actualTime: Double
    let pairKey: String
    let idA: Int
    let idB: Int
    let status: String
    let normDistance: Double?
    let minBodyJointNorm: Double?
    let minBodyJointPair: String?
    let qualityA: Double?
    let qualityB: Double?
    let proximity: Bool?
    var generation: Int
}

struct WindowRowLite {
    let pairKey: String
    let startRequested: Double
    let endRequested: Double
    let pairCoverage: Double
    let dataInsufficient: Bool
}

struct ProducedEvent {
    let eventId: String
    let pairKey: String
    let type: EventType
    let level: String
    let isStageRecord: Bool
    let closeReason: CloseReason
    let parentEventId: String?
    let supersededBy: String?
    let startActualTime: Double
    let endActualTime: Double
    let startRequestedTime: Double
    let endRequestedTime: Double
    let participantA: Int
    let participantB: Int
    let nearestJointPair: String?
    let jointPairCounts: [(String, Int)]
    let handInvolved: Bool?
    let handInvolvedFrames: Int
    let frames: Int
    let actualDuration: Double
    let nominalDuration: Double
    let normMin: Double?
    let normMean: Double?
    let normMax: Double?
    let minBodyNormMin: Double?
    let minBodyNormMean: Double?
    let qualityCoverage: Double
    let unavailableWeight: Double
    let weightedInsufficient: Double
    let insufficientWindows: Int
    let dataQualityLevel: String
    let gapFrames: Int
    let duplicatesDropped: Int
    let outOfOrderDropped: Int
    let breakpoints: Int
    let enterThreshold: Double
    let exitThreshold: Double
    let enterMinPoints: Int
    let exitMinPoints: Int
    let minActualDuration: Double
    let thresholdVersion: String

    // ---- P2 新增字段（P1 三类事件取默认值，不写入 P1 视图）----
    let p2EventId: String
    let isBoundary: Bool
    let exitConfirmFrames: Int
    let exitConfirmAtActual: Double?
    let exitConfirmAtRequested: Double?
    let exitReason: String?
    let exitFailures: [String]
    let exitConfirmPoints: [ExitPoint]
    let degradedGeometryPoints: Int
}

// MARK: - CSV 读取

func readText(_ path: String) -> String? {
    try? String(contentsOfFile: path, encoding: .utf8)
}

func splitCSVLine(_ line: String) -> [String] {
    // 本项目的 CSV 不含引号包裹字段（关节对使用 "|"、路径不写入 CSV），直接按逗号切分。
    line.split(separator: ",", omittingEmptySubsequences: false).map(String.init)
}

struct CSVTable {
    let header: [String]
    let rows: [[String]]

    func index(_ name: String) -> Int? { header.firstIndex(of: name) }

    func value(_ row: [String], _ name: String) -> String {
        guard let i = index(name), i < row.count else { return "" }
        return row[i].trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

func parseCSV(_ text: String) -> CSVTable? {
    // CRLF 在 Swift 中是单个 Character（"\r\n"），直接用 split(separator: "\n") 无法切分，
    // 会把握手行当成一行。这里先规范化换行，兼容 LF / CRLF / CR。
    let normalized = text
        .replacingOccurrences(of: "\r\n", with: "\n")
        .replacingOccurrences(of: "\r", with: "\n")
    let lines = normalized.split(separator: "\n", omittingEmptySubsequences: true).map(String.init)
    guard let first = lines.first else { return nil }
    let header = splitCSVLine(first)
    let rows = lines.dropFirst().map { splitCSVLine($0) }
    return CSVTable(header: header, rows: rows)
}

func toDouble(_ s: String) -> Double? {
    let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !t.isEmpty else { return nil }
    return Double(t)
}

func toInt(_ s: String) -> Int? {
    let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !t.isEmpty else { return nil }
    return Int(t)
}

func toBool(_ s: String) -> Bool? {
    switch s.trimmingCharacters(in: .whitespaces) {
    case "true": return true
    case "false": return false
    default: return nil
    }
}

// MARK: - 状态机

/// 名义采样间隔（与 PairRelationAnalyzer 默认 4FPS 一致）。仅用于把点数换算为名义时长。
/// 可通过环境变量 EVENT_NOMINAL_DT 覆盖（合法区间 0.05~2.0 秒），未设置时保持 0.25 —— 默认路径行为不变。
var nominalDt: Double = 0.25

/// 从环境读取并校验 nominalDt；返回是否发生了覆盖。
func applyNominalDtOverride() -> Bool {
    guard let raw = ProcessInfo.processInfo.environment["EVENT_NOMINAL_DT"],
          let v = Double(raw), v.isFinite, v >= 0.05, v <= 2.0 else { return false }
    nominalDt = v
    return true
}

// MARK: - P2 基础：时长、阈值、判定

/// 名义时长 = (点数 - 1) × dt。纯函数，便于单元断言。
func nominalDuration(pointCount: Int, dt: Double = nominalDt) -> Double {
    Double(max(1, pointCount - 1)) * dt
}

/// 名义关系推导值：0.8 × 名义时长（3 点 -> 0.40，4 点 -> 0.60，5 点 -> 0.80）。
/// 注意：**它不是判定门槛**，只用于文档与自检；判定一律用下面三个固定常量。
/// 原因（v3 §7.2）：P2 的创建/升级点数是语义固定的 3 与 5，
/// 门槛若跟着 dt 或点数漂移，会出现"采样率一变、语义就变"和"越晚升级要求越久"两种荒谬结果。
func minRequiredDuration(pointCount: Int, dt: Double = nominalDt) -> Double {
    0.8 * nominalDuration(pointCount: pointCount, dt: dt)
}

/// 固定判定门槛（已批准，不随 nominalDt 配置、也不随点数增长而改变）。
let possibleCreateMinDuration: Double = 0.40   // 创建 possible：连续进入 >= 3 点且 >= 0.40s
let sustainedUpgradeMinDuration: Double = 0.80 // 升级 sustained：连续进入 >= 5 点且 >= 0.80s
let endedMinDuration: Double = 0.20            // ended：连续 2 点且 >= 0.20s

struct ThresholdSet {
    let enter: Double
    let exit: Double
    let enterMinPoints: Int
    let exitMinPoints: Int
    /// "point" = 单点距离阈值；"cumulative" = 累计变化量（approach / separation）
    let kind: String
}

/// 按事件类型显式映射，穷举 switch，不设 default：
/// 新增类型时编译器会强制补全，避免静默取到别的类型的阈值。
func thresholds(for type: EventType) -> ThresholdSet {
    switch type {
    case .approach:
        return ThresholdSet(enter: 0.30, exit: 0.05, enterMinPoints: 3,
                            exitMinPoints: 2, kind: "cumulative")
    case .separation:
        return ThresholdSet(enter: 0.30, exit: 0.05, enterMinPoints: 3,
                            exitMinPoints: 2, kind: "cumulative")
    case .proximityCandidate:
        return ThresholdSet(enter: 0.15, exit: 0.15, enterMinPoints: 3,
                            exitMinPoints: 2, kind: "point")
    case .possibleContact:
        return ThresholdSet(enter: 0.10, exit: 0.15, enterMinPoints: 3,
                            exitMinPoints: 2, kind: "point")
    case .sustainedProximityCandidate:
        return ThresholdSet(enter: 0.10, exit: 0.15, enterMinPoints: 5,
                            exitMinPoints: 2, kind: "point")
    case .proximityCandidateEnded:
        return ThresholdSet(enter: 0.20, exit: 0.20, enterMinPoints: 2,
                            exitMinPoints: 0, kind: "point")
    }
}

/// 退出确认的单个点，写入 JSON evidence.exitConfirmPoints。
struct ExitPoint {
    let actual: Double
    let requested: Double
    let distance: Double?
    let proximity: Bool?
    let qualityA: Double?
    let qualityB: Double?
}

/// 退出确认证据。exitConfirmAt* 表示最后一个退出确认点。
struct ExitEvidence {
    let frames: Int
    let atActual: Double?
    let atRequested: Double?
    /// 关闭原因：distance 优先于 proximity；只有 quality 失败时为 nil（质量不是关闭原因）。
    let reason: String?
    let failures: [String]
    let points: [ExitPoint]
}

enum StagePhase {
    case accumulating
    case possible
    case sustained
}

/// possible_contact 与 sustained_proximity_candidate 共用的唯一阶段链。
struct StageChain {
    var generation: Int
    var phase: StagePhase

    /// 当前"进入连续段"的首点；进入条件失败后由下一个进入点重置。
    var entryRunStart: Int
    /// 创建 possible 时固化，之后永不改变（保证升级沿用同一起点）。
    var eventStartIndex: Int?

    /// 只由 entry 条件累积；entry 失败即归零。
    var consecutiveEntry: Int
    /// 连续"维持不满足"点数；维持满足即归零。
    var badRun: Int

    /// 最后一个 entry 满足点（证据）。
    var lastEntryIndex: Int
    /// 最后一个 continuation 满足点（事件 end 用它，体现迟滞语义）。
    var lastContinuationIndex: Int

    var possibleId: String?
    var sustainedId: String?
    /// possible 创建所在的点索引。升级要求 index > 本值，保证阶段记录至少占 1 帧，
    /// 避免"同一帧先创建再升级"produce 出 start==end 的退化阶段记录。
    var createdAtIndex: Int?
}

/// ended 观察窗。count 初值可能为 1（由退出确认点尾部证据初始化）。
struct EndedWindow {
    var sustainedId: String
    var startIndex: Int?
    var count: Int
}

// ---- 四层判定 ----

func entryGeometryCondition(_ p: FrameRowLite) -> Bool {
    guard let d = p.minBodyJointNorm else { return false }
    guard d <= 0.10 else { return false }
    guard p.proximity == true else { return false }
    return true
}

func continuationGeometryCondition(_ p: FrameRowLite) -> Bool {
    guard let d = p.minBodyJointNorm else { return false }
    guard d <= 0.15 else { return false }
    guard p.proximity == true else { return false }
    return true
}

func qualityEligiblePoint(_ p: FrameRowLite) -> Bool {
    guard let qa = p.qualityA, let qb = p.qualityB else { return false }
    return qa >= 0.5 && qb >= 0.5
}

/// 事件级质量：窗口覆盖门槛。区间一律用 requestedTime（Q3 裁定）。
func qualityEligibleEvent(
    points: [FrameRowLite],
    startIndex: Int,
    endIndex: Int,
    pairKey: String,
    windows: [WindowRowLite]
) -> Bool {
    guard startIndex >= 0, endIndex < points.count, startIndex <= endIndex else { return false }
    let q = computeQuality(
        startRequested: points[startIndex].requestedTime,
        endRequested: points[endIndex].requestedTime,
        pairKey: pairKey,
        windows: windows
    )
    if q.coverage < 0.5 { return false }
    if q.unavailable > 0.001 { return false }
    if q.insufficientWeight > 0.34 { return false }
    return true
}

/// ended 的单点合格判定：质量合格 + 距离可测 + > 0.20。
func endedQualifies(_ p: FrameRowLite) -> Bool {
    guard qualityEligiblePoint(p) else { return false }
    guard let d = p.minBodyJointNorm else { return false }
    return d > 0.20
}

struct MachineSpec {
    let type: EventType
    let enterConsecutive: Int   // proximity: 3；approach/separation: 1（窗口判定已含 3 点）
    let windowSpan: Int         // proximity: 1；approach/separation: 3
    let exitConsecutive: Int
}

let machineSpecs: [MachineSpec] = [
    MachineSpec(type: .proximityCandidate, enterConsecutive: 3, windowSpan: 1, exitConsecutive: 2),
    MachineSpec(type: .approach, enterConsecutive: 1, windowSpan: 3, exitConsecutive: 2),
    MachineSpec(type: .separation, enterConsecutive: 1, windowSpan: 3, exitConsecutive: 2)
]

struct ActiveEvent {
    var startIndex: Int
    var lastOKIndex: Int
}

struct PairState {
    var pairKey: String
    var points: [FrameRowLite] = []
    var generation: Int = 0
    var lastAccepted: FrameRowLite?
    var machines: [EventType: Bool] = [:]      // true = active（P1 只有 boolean 状态）
    var active: [EventType: ActiveEvent] = [:]
    var consecutiveOK: [EventType: Int] = [:]
    var consecutiveBad: [EventType: Int] = [:]
    var lastEventEndIndex: [EventType: Int] = [:]   // 用于防止同一段被重复切分
    var produced: [ProducedEvent] = []

    // ---- P2：接触类阶段链与 ended 观察窗 ----
    var chain: StageChain?
    var endedWindow: EndedWindow?
    /// 防御性断言用：新链起点必须晚于上一段接触链的 end，否则报 CONSISTENCY_ERROR。
    var lastContactEndIndex: Int?
}

// MARK: - 判定

func evaluate(
    type: EventType,
    points: [FrameRowLite],
    index i: Int,
    events: [ProducedEvent],
    pairKey: String
) -> Bool {
    switch type {
    case .proximityCandidate:
        // 单点属性；"连续 3 点"由 MachineSpec.enterConsecutive 保证。
        return points[i].proximity == true

    case .approach:
        guard i >= 2 else { return false }
        let p0 = points[i - 2], p1 = points[i - 1], p2 = points[i]
        guard p0.generation == p1.generation, p1.generation == p2.generation else { return false }
        guard let d0 = p0.normDistance, let d1 = p1.normDistance, let d2 = p2.normDistance else { return false }
        guard d0 >= d1, d1 >= d2 else { return false }                 // 非递增
        guard d0 - d2 >= 0.30 - 1e-9 else { return false }
        guard p2.actualTime - p0.actualTime >= 0.40 - 1e-9 else { return false }
        return true

    case .separation:
        guard i >= 2 else { return false }
        let p0 = points[i - 2], p1 = points[i - 1], p2 = points[i]
        guard p0.generation == p1.generation, p1.generation == p2.generation else { return false }
        guard let d0 = p0.normDistance, let d1 = p1.normDistance, let d2 = p2.normDistance else { return false }
        guard d0 <= d1, d1 <= d2 else { return false }                 // 非递减
        guard d2 - d0 >= 0.30 - 1e-9 else { return false }
        guard p2.actualTime - p0.actualTime >= 0.40 - 1e-9 else { return false }
        // 2s 内必须存在同一 pairKey 的 approach 或 proximity_candidate
        let recent = events.contains { e in
            e.pairKey == pairKey
                && (e.type == .approach || e.type == .proximityCandidate)
                && e.endActualTime >= p2.actualTime - 2.0
        }
        return recent

    case .possibleContact, .sustainedProximityCandidate, .proximityCandidateEnded:
        // P2 接触类不走 P1 的 evaluate 路径，由 StageChain 单独推进。
        return false
    }
}

// MARK: - 质量与统计

func computeQuality(
    startRequested: Double,
    endRequested: Double,
    pairKey: String,
    windows: [WindowRowLite]
) -> (coverage: Double, unavailable: Double, insufficientWeight: Double, insufficientWindows: Int) {
    let span = endRequested - startRequested
    guard span > 1e-9 else { return (0, 1, 0, 0) }

    var weighted = 0.0
    var insuffWeight = 0.0
    var covered = 0.0
    var insuffCount = 0

    for w in windows where w.pairKey == pairKey {
        let overlap = max(0.0, min(endRequested, w.endRequested) - max(startRequested, w.startRequested))
        guard overlap > 1e-12 else { continue }
        let weight = overlap / span
        weighted += weight * w.pairCoverage
        covered += weight
        if w.dataInsufficient {
            insuffWeight += weight
            insuffCount += 1
        }
    }

    let unavailable = max(0.0, 1.0 - min(1.0, covered))
    return (weighted, unavailable, insuffWeight, insuffCount)
}

func stats(_ values: [Double]) -> (Double?, Double?, Double?) {
    let finite = values.filter { $0.isFinite }
    guard !finite.isEmpty else { return (nil, nil, nil) }
    return (finite.min(), finite.reduce(0, +) / Double(finite.count), finite.max())
}

// MARK: - 输出格式化

func f4(_ v: Double?) -> String {
    guard let v, v.isFinite else { return "" }
    return String(format: "%.4f", v)
}

func f3(_ v: Double) -> String {
    guard v.isFinite else { return "0.000" }
    return String(format: "%.3f", v)
}

func jnum(_ v: Double?, _ digits: Int = 4) -> String {
    guard let v, v.isFinite else { return "null" }
    return String(format: "%.\(digits)f", v)
}

func jstr(_ v: String?) -> String {
    guard let v else { return "null" }
    let escaped = v
        .replacingOccurrences(of: "\\", with: "\\\\")
        .replacingOccurrences(of: "\"", with: "\\\"")
    return "\"\(escaped)\""
}

func jbool(_ v: Bool?) -> String {
    guard let v else { return "null" }
    return v ? "true" : "false"
}

/// 手写 JSON：固定小数位与键顺序，保证两次运行字节一致、数值可读。
func makeJSON(_ events: [ProducedEvent], stats: [String: Int]) -> String {
    var out = "{\n"
    out += "  \"schemaVersion\": \"p1-v0.5\",\n"

    out += "  \"counts\": {\n"
    let sortedKeys = stats.keys.sorted()
    for (i, key) in sortedKeys.enumerated() {
        let comma = i == sortedKeys.count - 1 ? "" : ","
        out += "    \"\(key)\": \(stats[key] ?? 0)\(comma)\n"
    }
    out += "  },\n"

    out += "  \"events\": [\n"
    for (i, e) in events.enumerated() {
        out += "    {\n"
        out += "      \"eventId\": \"\(e.eventId)\",\n"
        out += "      \"pairKey\": \"\(e.pairKey)\",\n"
        out += "      \"eventType\": \"\(e.type.rawValue)\",\n"
        out += "      \"level\": \"\(e.level)\",\n"
        out += "      \"isStageRecord\": \(e.isStageRecord ? "true" : "false"),\n"
        out += "      \"closeReason\": \"\(e.closeReason.rawValue)\",\n"
        out += "      \"parentEventId\": \(jstr(e.parentEventId)),\n"
        out += "      \"supersededBy\": \(jstr(e.supersededBy)),\n"
        out += "      \"startActualTime\": \(jnum(e.startActualTime, 3)),\n"
        out += "      \"endActualTime\": \(jnum(e.endActualTime, 3)),\n"
        out += "      \"startRequestedTime\": \(jnum(e.startRequestedTime, 3)),\n"
        out += "      \"endRequestedTime\": \(jnum(e.endRequestedTime, 3)),\n"
        out += "      \"participantA\": \(e.participantA),\n"
        out += "      \"participantB\": \(e.participantB),\n"
        out += "      \"actorTrackId\": null,\n"
        out += "      \"targetTrackId\": null,\n"
        out += "      \"nearestJointPair\": \(jstr(e.nearestJointPair)),\n"
        out += "      \"handInvolved\": \(jbool(e.handInvolved)),\n"
        out += "      \"handInvolvedFrames\": \(e.handInvolvedFrames),\n"
        out += "      \"frames\": \(e.frames),\n"
        out += "      \"actualDuration\": \(jnum(e.actualDuration)),\n"
        out += "      \"nominalDuration\": \(jnum(e.nominalDuration)),\n"
        out += "      \"minBodyJointPairCounts\": ["
        out += e.jointPairCounts.map { "{\"pair\": \"\($0.0)\", \"count\": \($0.1)}" }
            .joined(separator: ", ")
        out += "],\n"

        out += "      \"evidence\": {\n"
        out += "        \"enterMinPoints\": \(e.enterMinPoints),\n"
        out += "        \"exitMinPoints\": \(e.exitMinPoints),\n"
        out += "        \"minActualDuration\": \(jnum(e.minActualDuration, 2)),\n"
        out += "        \"normDistanceMin\": \(jnum(e.normMin)),\n"
        out += "        \"normDistanceMean\": \(jnum(e.normMean)),\n"
        out += "        \"normDistanceMax\": \(jnum(e.normMax)),\n"
        out += "        \"minBodyJointNormMin\": \(jnum(e.minBodyNormMin)),\n"
        out += "        \"minBodyJointNormMean\": \(jnum(e.minBodyNormMean)),\n"
        out += "        \"enterThreshold\": \(jnum(e.enterThreshold, 2)),\n"
        out += "        \"exitThreshold\": \(jnum(e.exitThreshold, 2)),\n"
        out += "        \"thresholdVersion\": \"\(e.thresholdVersion)\",\n"
        out += "        \"uncalibrated\": true,\n"
        out += "        \"gapFrames\": \(e.gapFrames),\n"
        out += "        \"duplicatesDropped\": \(e.duplicatesDropped),\n"
        out += "        \"outOfOrderDropped\": \(e.outOfOrderDropped),\n"
        out += "        \"breakpoints\": \(e.breakpoints)\n"
        out += "      },\n"

        out += "      \"dataQuality\": {\n"
        out += "        \"level\": \"\(e.dataQualityLevel)\",\n"
        out += "        \"qualityCoverage\": \(jnum(e.qualityCoverage, 3)),\n"
        out += "        \"unavailableWeight\": \(jnum(e.unavailableWeight, 3)),\n"
        out += "        \"weightedInsufficient\": \(jnum(e.weightedInsufficient, 3)),\n"
        out += "        \"insufficientWindows\": \(e.insufficientWindows)\n"
        out += "      }\n"

        let comma = i == events.count - 1 ? "" : ","
        out += "    }\(comma)\n"
    }
    out += "  ]\n"
    out += "}\n"
    return out
}

// MARK: - P2 JSON 输出

/// P2 视图 JSON：新增 isBoundary / exitConfirm* / exitFailures / exitConfirmPoints / degradedGeometryPoints。
func makeP2JSON(_ events: [ProducedEvent], stats: [String: Int]) -> String {
    var out = "{\n"
    out += "  \"schemaVersion\": \"p2-v0.5\",\n"

    out += "  \"counts\": {\n"
    let sortedKeys = stats.keys.sorted()
    for (i, key) in sortedKeys.enumerated() {
        let comma = i == sortedKeys.count - 1 ? "" : ","
        out += "    \"\(key)\": \(stats[key] ?? 0)\(comma)\n"
    }
    out += "  },\n"

    out += "  \"events\": [\n"
    for (i, e) in events.enumerated() {
        out += "    {\n"
        out += "      \"eventId\": \"\(e.p2EventId)\",\n"
        out += "      \"pairKey\": \"\(e.pairKey)\",\n"
        out += "      \"eventType\": \"\(e.type.rawValue)\",\n"
        out += "      \"level\": \"\(e.level)\",\n"
        out += "      \"isStageRecord\": \(e.isStageRecord ? "true" : "false"),\n"
        out += "      \"isBoundary\": \(e.isBoundary ? "true" : "false"),\n"
        out += "      \"closeReason\": \"\(e.closeReason.rawValue)\",\n"
        out += "      \"parentEventId\": \(jstr(e.parentEventId)),\n"
        out += "      \"supersededBy\": \(jstr(e.supersededBy)),\n"
        out += "      \"startActualTime\": \(jnum(e.startActualTime, 3)),\n"
        out += "      \"endActualTime\": \(jnum(e.endActualTime, 3)),\n"
        out += "      \"startRequestedTime\": \(jnum(e.startRequestedTime, 3)),\n"
        out += "      \"endRequestedTime\": \(jnum(e.endRequestedTime, 3)),\n"
        out += "      \"participantA\": \(e.participantA),\n"
        out += "      \"participantB\": \(e.participantB),\n"
        out += "      \"actorTrackId\": null,\n"
        out += "      \"targetTrackId\": null,\n"
        out += "      \"nearestJointPair\": \(jstr(e.nearestJointPair)),\n"
        out += "      \"handInvolved\": \(jbool(e.handInvolved)),\n"
        out += "      \"handInvolvedFrames\": \(e.handInvolvedFrames),\n"
        out += "      \"degradedGeometryPoints\": \(e.degradedGeometryPoints),\n"
        out += "      \"frames\": \(e.frames),\n"
        out += "      \"actualDuration\": \(jnum(e.actualDuration)),\n"
        out += "      \"nominalDuration\": \(jnum(e.nominalDuration)),\n"
        out += "      \"minBodyJointPairCounts\": ["
        out += e.jointPairCounts.map { "{\"pair\": \"\($0.0)\", \"count\": \($0.1)}" }
            .joined(separator: ", ")
        out += "],\n"

        out += "      \"exitConfirm\": {\n"
        out += "        \"frames\": \(e.exitConfirmFrames),\n"
        out += "        \"atActualTime\": \(jnum(e.exitConfirmAtActual, 3)),\n"
        out += "        \"atRequestedTime\": \(jnum(e.exitConfirmAtRequested, 3)),\n"
        out += "        \"reason\": \(jstr(e.exitReason)),\n"
        out += "        \"failures\": ["
        out += e.exitFailures.map { "\"\($0)\"" }.joined(separator: ", ")
        out += "],\n"
        out += "        \"points\": ["
        out += e.exitConfirmPoints.map { p in
            "{\"actualTime\": \(jnum(p.actual, 3)), \"requestedTime\": \(jnum(p.requested, 3)), "
                + "\"distance\": \(jnum(p.distance)), \"proximity\": \(jbool(p.proximity)), "
                + "\"qualityA\": \(jnum(p.qualityA)), \"qualityB\": \(jnum(p.qualityB))}"
        }.joined(separator: ", ")
        out += "]\n"
        out += "      },\n"

        out += "      \"evidence\": {\n"
        out += "        \"enterMinPoints\": \(e.enterMinPoints),\n"
        out += "        \"exitMinPoints\": \(e.exitMinPoints),\n"
        out += "        \"minActualDuration\": \(jnum(e.minActualDuration, 2)),\n"
        out += "        \"normDistanceMin\": \(jnum(e.normMin)),\n"
        out += "        \"normDistanceMean\": \(jnum(e.normMean)),\n"
        out += "        \"normDistanceMax\": \(jnum(e.normMax)),\n"
        out += "        \"minBodyJointNormMin\": \(jnum(e.minBodyNormMin)),\n"
        out += "        \"minBodyJointNormMean\": \(jnum(e.minBodyNormMean)),\n"
        out += "        \"enterThreshold\": \(jnum(e.enterThreshold, 2)),\n"
        out += "        \"exitThreshold\": \(jnum(e.exitThreshold, 2)),\n"
        out += "        \"thresholdVersion\": \"\(e.thresholdVersion)\",\n"
        out += "        \"uncalibrated\": true,\n"
        out += "        \"gapFrames\": \(e.gapFrames),\n"
        out += "        \"duplicatesDropped\": \(e.duplicatesDropped),\n"
        out += "        \"outOfOrderDropped\": \(e.outOfOrderDropped),\n"
        out += "        \"breakpoints\": \(e.breakpoints)\n"
        out += "      },\n"

        out += "      \"dataQuality\": {\n"
        out += "        \"level\": \"\(e.dataQualityLevel)\",\n"
        out += "        \"qualityCoverage\": \(jnum(e.qualityCoverage, 3)),\n"
        out += "        \"unavailableWeight\": \(jnum(e.unavailableWeight, 3)),\n"
        out += "        \"weightedInsufficient\": \(jnum(e.weightedInsufficient, 3)),\n"
        out += "        \"insufficientWindows\": \(e.insufficientWindows)\n"
        out += "      }\n"

        let comma = i == events.count - 1 ? "" : ","
        out += "    }\(comma)\n"
    }
    out += "  ]\n"
    out += "}\n"
    return out
}

// MARK: - 事件组装

func buildEvent(
    eventId: String,
    pairKey: String,
    type: EventType,
    closeReason: CloseReason,
    points: [FrameRowLite],
    startIndex: Int,
    endIndex: Int,
    windows: [WindowRowLite],
    dt: Double,
    duplicates: Int,
    outOfOrder: Int,
    breakpoints: Int,
    // P2 可选参数：P1 的三处调用不传，保持行为与字节不变
    p2EventId: String = "",
    isStageRecord: Bool = false,
    parentEventId: String? = nil,
    supersededBy: String? = nil,
    isBoundary: Bool = false,
    exit: ExitEvidence? = nil,
    minRequiredOverride: Double? = nil
) -> ProducedEvent {
    let start = points[startIndex]
    let end = points[endIndex]
    let slice = Array(points[startIndex...endIndex])

    var pairCounts: [String: Int] = [:]
    var handFrames = 0
    var validJointFrames = 0
    for p in slice {
        if let pair = p.minBodyJointPair, !pair.isEmpty {
            validJointFrames += 1
            pairCounts[pair, default: 0] += 1
            if pair.contains("Wrist") { handFrames += 1 }
        }
    }
    let sortedPairs = pairCounts.sorted { a, b in
        a.value == b.value ? a.key < b.key : a.value > b.value
    }
    let top3 = Array(sortedPairs.prefix(3)).map { ($0.key, $0.value) }
    let handInvolved: Bool? = validJointFrames == 0 ? nil : (handFrames > 0)

    let norms = slice.compactMap { $0.normDistance }
    let normStats = stats(norms)
    let bodyNorms = slice.compactMap { $0.minBodyJointNorm }
    let bodyStats = stats(bodyNorms)

    let quality = computeQuality(
        startRequested: start.requestedTime,
        endRequested: end.requestedTime,
        pairKey: pairKey,
        windows: windows
    )
    // P1 不跨 gap 拼接，事件内 gapFrames 恒为 0；保留变量以便 low 判定与字段同源。
    let gapFramesValue = 0

    let lowQuality = quality.coverage < 0.5
        || quality.unavailable > 0.001
        || quality.insufficientWeight > 0.34
        || gapFramesValue > 0

    let nominal = Double(max(1, endIndex - startIndex)) * dt
    let actual = end.actualTime - start.actualTime

    // 阈值按类型显式映射（穷举 switch，无 default）。
    // P1 三类取到的值与原有三元表达式完全一致，故 P1 输出字节不变。
    let th = thresholds(for: type)

    // 低质量但仍计入几何连续的帧数（仅接触类有意义，P1 类恒 0）。
    var degraded = 0
    if type.isP2Contact {
        for p in slice where continuationGeometryCondition(p) && !qualityEligiblePoint(p) {
            degraded += 1
        }
    }

    return ProducedEvent(
        eventId: eventId,
        pairKey: pairKey,
        type: type,
        level: "candidate",
        isStageRecord: isStageRecord,
        closeReason: closeReason,
        parentEventId: parentEventId,
        supersededBy: supersededBy,
        startActualTime: start.actualTime,
        endActualTime: end.actualTime,
        startRequestedTime: start.requestedTime,
        endRequestedTime: end.requestedTime,
        participantA: start.idA,
        participantB: start.idB,
        nearestJointPair: top3.first?.0,
        jointPairCounts: top3,
        handInvolved: handInvolved,
        handInvolvedFrames: handFrames,
        frames: endIndex - startIndex + 1,
        actualDuration: actual,
        nominalDuration: nominal,
        normMin: normStats.0,
        normMean: normStats.1,
        normMax: normStats.2,
        minBodyNormMin: bodyStats.0,
        minBodyNormMean: bodyStats.1,
        qualityCoverage: quality.coverage,
        unavailableWeight: quality.unavailable,
        weightedInsufficient: quality.insufficientWeight,
        insufficientWindows: quality.insufficientWindows,
        dataQualityLevel: lowQuality ? "low" : "normal",
        gapFrames: gapFramesValue,
        duplicatesDropped: duplicates,
        outOfOrderDropped: outOfOrder,
        breakpoints: breakpoints,
        enterThreshold: th.enter,
        exitThreshold: th.exit,
        enterMinPoints: th.enterMinPoints,
        exitMinPoints: th.exitMinPoints,
        minActualDuration: minRequiredOverride ?? (0.8 * nominal),
        thresholdVersion: type.isP2Contact ? "p2-v0.5" : "p1-v0.5",
        p2EventId: p2EventId,
        isBoundary: isBoundary,
        exitConfirmFrames: exit?.frames ?? 0,
        exitConfirmAtActual: exit?.atActual,
        exitConfirmAtRequested: exit?.atRequested,
        exitReason: exit?.reason,
        exitFailures: exit?.failures ?? [],
        exitConfirmPoints: exit?.points ?? [],
        degradedGeometryPoints: degraded
    )
}

// MARK: - P2 阶段链引擎

/// 扫描级统计，写进接触类事件的证据字段（与 P1 同名同源）。
struct ScanStats {
    let duplicates: Int
    let outOfOrder: Int
    let breakpoints: Int
}

/// 退出确认证据：确认点 = points[lastContinuationIndex+1 ... confirmEndIndex]。
func makeExitEvidence(
    points: [FrameRowLite],
    lastContinuationIndex: Int,
    confirmEndIndex: Int
) -> ExitEvidence {
    let from = lastContinuationIndex + 1
    var pts: [FrameRowLite] = []
    if from <= confirmEndIndex, from >= 0, from < points.count {
        let end = min(confirmEndIndex, points.count - 1)
        if from <= end { pts = Array(points[from...end]) }
    }
    // 汇总"全部"确认点的失败条件：只看最后一点会丢掉前面点已经出现的证据。
    // 输出顺序固定 distance -> proximity -> quality，与出现先后无关。
    var hadDistance = false
    var hadProximity = false
    var hadQuality = false
    for p in pts {
        if (p.minBodyJointNorm ?? .infinity) > 0.15 { hadDistance = true }
        if p.proximity != true { hadProximity = true }
        if !qualityEligiblePoint(p) { hadQuality = true }
    }
    var failures: [String] = []
    if hadDistance { failures.append("distance") }
    if hadProximity { failures.append("proximity") }
    if hadQuality { failures.append("quality") }

    // exitReason 单值：distance 优先于 proximity；
    // 只有 quality 失败时不得凭空生成 distance/proximity，故为 nil。
    let reason: String?
    if hadDistance {
        reason = "distance"
    } else if hadProximity {
        reason = "proximity"
    } else {
        reason = nil
    }
    let last = pts.last
    let exitPoints = pts.map {
        ExitPoint(actual: $0.actualTime, requested: $0.requestedTime,
                  distance: $0.minBodyJointNorm, proximity: $0.proximity,
                  qualityA: $0.qualityA, qualityB: $0.qualityB)
    }
    return ExitEvidence(frames: pts.count,
                        atActual: last?.actualTime,
                        atRequested: last?.requestedTime,
                        reason: reason, failures: failures, points: exitPoints)
}

func makePossibleRecord(
    chain: StageChain,
    s: PairState,
    reason: CloseReason,
    confirmEndIndex: Int,
    stats: ScanStats,
    windows: [WindowRowLite],
    id: String,
    supersededBy: String?,
    endIndexOverride: Int? = nil,
    includeExitEvidence: Bool = true
) -> ProducedEvent? {
    guard let startIdx = chain.eventStartIndex else { return nil }
    // 升级时 possible 的 end 必须取升级前一点（endIndexOverride），不能含升级点
    let endIdx = endIndexOverride ?? chain.lastContinuationIndex
    guard endIdx >= startIdx, endIdx < s.points.count else { return nil }
    // 只有"有效点满足退出条件"（threshold）才存在退出确认点；
    // upgraded 是阶段边界，gap/timeGap/pairChanged/dataEnd 是数据中断，三者都不得伪造退出证据。
    let exit: ExitEvidence? = (reason == .threshold && includeExitEvidence)
        ? makeExitEvidence(points: s.points,
                           lastContinuationIndex: chain.lastContinuationIndex,
                           confirmEndIndex: confirmEndIndex)
        : nil
    return buildEvent(
        eventId: "", pairKey: s.pairKey, type: .possibleContact,
        closeReason: reason, points: s.points, startIndex: startIdx, endIndex: endIdx,
        windows: windows, dt: nominalDt,
        duplicates: stats.duplicates, outOfOrder: stats.outOfOrder,
        breakpoints: stats.breakpoints,
        p2EventId: id, isStageRecord: supersededBy != nil,
        parentEventId: nil, supersededBy: supersededBy, exit: exit,
        minRequiredOverride: possibleCreateMinDuration
    )
}

func makeSustainedRecord(
    chain: StageChain,
    s: PairState,
    reason: CloseReason,
    confirmEndIndex: Int,
    stats: ScanStats,
    windows: [WindowRowLite],
    id: String
) -> ProducedEvent? {
    guard let startIdx = chain.eventStartIndex else { return nil }
    let endIdx = chain.lastContinuationIndex
    guard endIdx >= startIdx, endIdx < s.points.count else { return nil }
    // 同上：只有 threshold 才有退出确认点
    let exit: ExitEvidence? = (reason == .threshold)
        ? makeExitEvidence(points: s.points,
                           lastContinuationIndex: chain.lastContinuationIndex,
                           confirmEndIndex: confirmEndIndex)
        : nil
    return buildEvent(
        eventId: "", pairKey: s.pairKey, type: .sustainedProximityCandidate,
        closeReason: reason, points: s.points, startIndex: startIdx, endIndex: endIdx,
        windows: windows, dt: nominalDt,
        duplicates: stats.duplicates, outOfOrder: stats.outOfOrder,
        breakpoints: stats.breakpoints,
        p2EventId: id, isStageRecord: false,
        parentEventId: chain.possibleId, supersededBy: nil,
        exit: exit,
        minRequiredOverride: sustainedUpgradeMinDuration
    )
}

func makeEndedRecord(
    s: PairState,
    startIndex: Int,
    endIndex: Int,
    sustainedId: String,
    stats: ScanStats,
    windows: [WindowRowLite],
    id: String
) -> ProducedEvent? {
    guard startIndex >= 0, endIndex >= startIndex, endIndex < s.points.count else { return nil }
    return buildEvent(
        eventId: "", pairKey: s.pairKey, type: .proximityCandidateEnded,
        closeReason: .threshold, points: s.points, startIndex: startIndex, endIndex: endIndex,
        windows: windows, dt: nominalDt,
        duplicates: stats.duplicates, outOfOrder: stats.outOfOrder,
        breakpoints: stats.breakpoints,
        p2EventId: id, isStageRecord: false,
        parentEventId: sustainedId, supersededBy: nil,
        isBoundary: true,
        minRequiredOverride: endedMinDuration
    )
}

/// R4：按退出确认点的尾部证据初始化 ended 观察窗；两点均合格时立即产出 ended 并返回 nil。
func initEndedWindow(
    s: PairState,
    chain: StageChain,
    sustainedId: String,
    index: Int,
    stats: ScanStats,
    windows: [WindowRowLite],
    allocateP2Id: () -> String,
    emit: (ProducedEvent) -> Void
) -> EndedWindow? {
    let from = chain.lastContinuationIndex + 1
    guard from <= index, from >= 0, from < s.points.count else {
        return EndedWindow(sustainedId: sustainedId, startIndex: nil, count: 0)
    }
    let end = min(index, s.points.count - 1)
    guard from <= end else {
        return EndedWindow(sustainedId: sustainedId, startIndex: nil, count: 0)
    }
    let confirm = Array(s.points[from...end])
    // 立即产出需同时满足：两点都合格 + 首尾 actualTime 跨度 >= endedMinDuration。
    // 跨度不足时不产出，落到下面"最后一点合格则开窗"的分支，由后续点继续拉长跨度。
    if confirm.count >= 2,
       let first = confirm.first, let last = confirm.last,
       endedQualifies(first), endedQualifies(last),
       last.actualTime - first.actualTime >= endedMinDuration - 1e-9 {
        if let rec = makeEndedRecord(s: s, startIndex: from, endIndex: end,
                                     sustainedId: sustainedId, stats: stats,
                                     windows: windows, id: allocateP2Id()) {
            emit(rec)
        }
        return nil
    }
    if let last = confirm.last, endedQualifies(last) {
        return EndedWindow(sustainedId: sustainedId, startIndex: end, count: 1)
    }
    return EndedWindow(sustainedId: sustainedId, startIndex: nil, count: 0)
}

/// 推进 ended 观察窗；连续 2 个合格点后产出一次 ended。
func advanceEndedWindow(
    _ s: inout PairState,
    index: Int,
    stats: ScanStats,
    windows: [WindowRowLite],
    allocateP2Id: () -> String,
    emit: (ProducedEvent) -> Void
) {
    guard var w = s.endedWindow, index >= 0, index < s.points.count else { return }
    let p = s.points[index]
    if endedQualifies(p) {
        if w.startIndex == nil { w.startIndex = index }
        w.count += 1
        // 点数达标还不够，首尾 actualTime 跨度必须 >= endedMinDuration；
        // 不足时继续累积，等跨度被后续点拉长（不得用点数或 nominalDt 代替）。
        if w.count >= 2, let st = w.startIndex,
           s.points[index].actualTime - s.points[st].actualTime >= endedMinDuration - 1e-9,
           let rec = makeEndedRecord(s: s, startIndex: st, endIndex: index,
                                     sustainedId: w.sustainedId, stats: stats,
                                     windows: windows, id: allocateP2Id()) {
            emit(rec)
            s.endedWindow = nil
            return
        }
        s.endedWindow = w
    } else {
        w.count = 0
        w.startIndex = nil
        s.endedWindow = w
    }
}

/// P1 三类机器在数据中断后的计数清理。
/// closeActive 只处理"已激活"的类型；仅累积了 1~2 个满足点但尚未激活的计数会残留，
/// 断点后可能跨中断凑满门槛（尤其 proximity_candidate 不校验 generation）。
func resetP1MachineCounters(_ s: inout PairState) {
    for t in EventType.p1Cases {
        s.consecutiveOK[t] = 0
        s.consecutiveBad[t] = 0
    }
}

/// 每个被接受的点推进一步阶段链。
func advanceChain(
    _ s: inout PairState,
    index: Int,
    windows: [WindowRowLite],
    stats: ScanStats,
    allocateP2Id: () -> String,
    emit: (ProducedEvent) -> Void
) {
    guard index >= 0, index < s.points.count else { return }
    if let c = s.chain, c.generation != s.generation { s.chain = nil }

    let p = s.points[index]
    let entryOK = entryGeometryCondition(p)
    let contOK = continuationGeometryCondition(p)

    guard var c = s.chain else {
        if entryOK {
            s.chain = StageChain(
                generation: s.generation, phase: .accumulating,
                entryRunStart: index, eventStartIndex: nil,
                consecutiveEntry: 1, badRun: 0,
                lastEntryIndex: index, lastContinuationIndex: index,
                possibleId: nil, sustainedId: nil, createdAtIndex: nil
            )
        }
        return
    }

    // ---- 维持条件不满足 ----
    if !contOK {
        c.consecutiveEntry = 0
        c.badRun += 1

        if c.phase == .accumulating {
            s.chain = nil                       // 未成事件，直接丢弃
            return
        }
        if c.badRun >= 2 {
            if c.phase == .possible {
                if let rec = makePossibleRecord(
                    chain: c, s: s, reason: .threshold, confirmEndIndex: index,
                    stats: stats, windows: windows,
                    id: c.possibleId ?? allocateP2Id(), supersededBy: nil) {
                    emit(rec)
                }
            } else {
                if let rec = makeSustainedRecord(
                    chain: c, s: s, reason: .threshold, confirmEndIndex: index,
                    stats: stats, windows: windows,
                    id: c.sustainedId ?? allocateP2Id()) {
                    emit(rec)
                }
                s.endedWindow = initEndedWindow(
                    s: s, chain: c, sustainedId: c.sustainedId ?? "",
                    index: index, stats: stats, windows: windows,
                    allocateP2Id: allocateP2Id, emit: emit)
            }
            s.lastContactEndIndex = c.lastContinuationIndex
            s.chain = nil
        } else {
            s.chain = c
        }
        return
    }

    // ---- 维持条件满足 ----
    c.badRun = 0
    c.lastContinuationIndex = index

    if entryOK {
        if c.consecutiveEntry == 0 { c.entryRunStart = index }
        c.consecutiveEntry += 1
        c.lastEntryIndex = index
    } else {
        c.consecutiveEntry = 0                  // 迟滞区：链存活，进入计数归零
    }

    // 创建 possible：连续进入 >= 3 且实际时长 >= 0.40（固定门槛）
    if c.phase == .accumulating, c.consecutiveEntry >= 3 {
        let start = s.points[c.entryRunStart]
        // 固定门槛 0.40s：不随 nominalDt 配置漂移（v3 §7.2）
        if p.actualTime - start.actualTime >= possibleCreateMinDuration - 1e-9 {
            c.possibleId = allocateP2Id()
            c.eventStartIndex = c.entryRunStart
            c.createdAtIndex = index
            c.phase = .possible
        }
    }

    // 升级 sustained：连续进入 >= 5 + 两道质量闸
    if c.phase == .possible, c.consecutiveEntry >= 5, let startIdx = c.eventStartIndex,
       let possibleId = c.possibleId, let createdAt = c.createdAtIndex,
       index > createdAt {
        let duration = p.actualTime - s.points[startIdx].actualTime
        if duration >= sustainedUpgradeMinDuration - 1e-9,
           qualityEligiblePoint(p),
           qualityEligibleEvent(points: s.points, startIndex: startIdx,
                                endIndex: index, pairKey: s.pairKey, windows: windows) {
            let sustainedId = allocateP2Id()
            // possible 的 end 取升级前一点（第 4 点），升级点归 sustained
            let upgradeEnd = max(startIdx, index - 1)
            if let rec = makePossibleRecord(
                chain: c, s: s, reason: .upgraded, confirmEndIndex: upgradeEnd,
                stats: stats, windows: windows,
                id: possibleId, supersededBy: sustainedId,
                endIndexOverride: upgradeEnd) {
                emit(rec)
            }
            c.phase = .sustained
            c.sustainedId = sustainedId
        }
    }

    s.chain = c
}

/// 中断关闭：gap / timeGap / pairChanged / dataEnd。
/// 一律不产出 ended，并清空观察窗（数据中断不等于几何分离）。
func closeChainOnInterrupt(
    _ s: inout PairState,
    reason: CloseReason,
    stats: ScanStats,
    windows: [WindowRowLite],
    allocateP2Id: () -> String,
    emit: (ProducedEvent) -> Void
) -> Int {
    s.endedWindow = nil
    guard let c = s.chain else { return 0 }
    var closed = 0
    let confirmEnd = c.lastContinuationIndex
    switch c.phase {
    case .accumulating:
        break
    case .possible:
        if let rec = makePossibleRecord(
            chain: c, s: s, reason: reason, confirmEndIndex: confirmEnd,
            stats: stats, windows: windows,
            id: c.possibleId ?? allocateP2Id(), supersededBy: nil) {
            emit(rec)
            closed = 1
        }
    case .sustained:
        if let rec = makeSustainedRecord(
            chain: c, s: s, reason: reason, confirmEndIndex: confirmEnd,
            stats: stats, windows: windows,
            id: c.sustainedId ?? allocateP2Id()) {
            emit(rec)
            closed = 1
        }
    }
    if closed > 0 { s.lastContactEndIndex = c.lastContinuationIndex }
    s.chain = nil
    return closed
}

// MARK: - 主流程

struct Counters {
    var rowsParsed = 0
    var rowsAccepted = 0
    var duplicatesDropped = 0
    var outOfOrderDropped = 0
    var breakpoints = 0
    var gapSplits = 0
    var timeGapClosedEvents = 0
    var pairChangedClosedEvents = 0
    var dataEndClosedEvents = 0
    var thresholdClosedEvents = 0
    var upgradedClosedEvents = 0
    var eventsTotal = 0
}

func main() {
    let args = CommandLine.arguments
    guard args.count >= 2 else {
        print("用法: InteractionEventDetector <inputDir> [outputDir]")
        print("  inputDir 需含 frames.csv / windows.csv / windows_overview.csv")
        exit(2)
    }
    let inputDir = args[1]
    let outputDir = args.count >= 3 ? args[2] : inputDir
    let nominalDtOverridden = applyNominalDtOverride()
    let framesPath = "\(inputDir)/frames.csv"
    let windowsPath = "\(inputDir)/windows.csv"
    let overviewPath = "\(inputDir)/windows_overview.csv"

    guard let framesText = readText(framesPath), let framesTable = parseCSV(framesText) else {
        print("ERROR=无法读取 frames.csv: \(framesPath)")
        exit(1)
    }
    guard let windowsText = readText(windowsPath), let windowsTable = parseCSV(windowsText) else {
        print("ERROR=无法读取 windows.csv: \(windowsPath)")
        exit(1)
    }
    let overviewTable = readText(overviewPath).flatMap { parseCSV($0) }

    // ---- 解析窗口 ----
    var windows: [WindowRowLite] = []
    for row in windowsTable.rows {
        let pairKey = windowsTable.value(row, "pairKey")
        guard !pairKey.isEmpty else { continue }
        // 优先用 CSV 给出的窗口边界；缺失时按 windowIndex × windowSeconds 重建（v3 §六 约定），
        // 避免上游只给 windowIndex 时整段质量数据静默消失。
        var startReq = toDouble(windowsTable.value(row, "startRequested"))
        var endReq = toDouble(windowsTable.value(row, "endRequested"))
        if startReq == nil || endReq == nil {
            guard let idx = toInt(windowsTable.value(row, "windowIndex")) else { continue }
            let ws = toDouble(windowsTable.value(row, "windowSeconds")) ?? 1.0
            guard ws > 0 else { continue }
            startReq = Double(idx) * ws
            endReq = (Double(idx) + 1) * ws
        }
        guard let s = startReq, let e = endReq else { continue }
        let cov = toDouble(windowsTable.value(row, "pairCoverage")) ?? 0
        let insuff = toBool(windowsTable.value(row, "dataInsufficient")) ?? false
        windows.append(WindowRowLite(
            pairKey: pairKey, startRequested: s, endRequested: e,
            pairCoverage: cov, dataInsufficient: insuff
        ))
    }

    // ---- 解析帧（保持 CSV 行顺序，不重排）----
    var raw: [FrameRowLite] = []
    for (i, row) in framesTable.rows.enumerated() {
        guard let req = toDouble(framesTable.value(row, "requestedTime")),
              let act = toDouble(framesTable.value(row, "actualTime")) else { continue }
        let status = framesTable.value(row, "status")
        let pairKey = framesTable.value(row, "pairKey")
        let idA = toInt(framesTable.value(row, "idA")) ?? 0
        let idB = toInt(framesTable.value(row, "idB")) ?? 0
        raw.append(FrameRowLite(
            rowIndex: i,
            requestedTime: req,
            actualTime: act,
            pairKey: pairKey,
            idA: idA,
            idB: idB,
            status: status.isEmpty ? "unknown" : status,
            normDistance: toDouble(framesTable.value(row, "normDistance")),
            minBodyJointNorm: toDouble(framesTable.value(row, "minBodyJointNorm")),
            minBodyJointPair: framesTable.value(row, "minBodyJointPair"),
            qualityA: toDouble(framesTable.value(row, "qualityA")),
            qualityB: toDouble(framesTable.value(row, "qualityB")),
            proximity: toBool(framesTable.value(row, "proximityCandidate")),
            generation: 0
        ))
    }

    var counters = Counters()           // P1 视图：只统计 P1 三类，保持冻结字节
    counters.rowsParsed = raw.count
    var p2Counters = Counters()         // P2 视图：六类全覆盖
    p2Counters.rowsParsed = raw.count

    var pairStates: [String: PairState] = [:]
    var p1Events: [ProducedEvent] = []  // 只含 P1 三类 -> events.csv / events.json
    var p2Events: [ProducedEvent] = []  // 六类全量   -> events_p2.csv / events_p2.json
    var nextEventNumber = 1
    var nextP2Number = 1

    func nextEventId() -> String {
        let id = String(format: "E%06d", nextEventNumber)
        nextEventNumber += 1
        return id
    }

    func nextP2Id() -> String {
        let id = String(format: "EP%06d", nextP2Number)
        nextP2Number += 1
        return id
    }

    var scanStats: ScanStats {
        ScanStats(duplicates: counters.duplicatesDropped,
                  outOfOrder: counters.outOfOrderDropped,
                  breakpoints: counters.breakpoints)
    }

    /// 接触类事件的唯一出口：写 p2 视图 + 记 P2 计数。
    func emitContact(_ e: ProducedEvent) {
        p2Events.append(e)
        p2Counters.eventsTotal += 1
        switch e.closeReason {
        case .gap: p2Counters.gapSplits += 1
        case .timeGap: p2Counters.timeGapClosedEvents += 1
        case .pairChanged: p2Counters.pairChangedClosedEvents += 1
        case .dataEnd: p2Counters.dataEndClosedEvents += 1
        case .threshold: p2Counters.thresholdClosedEvents += 1
        case .upgraded: p2Counters.upgradedClosedEvents += 1
        }
    }

    func state(for key: String) -> PairState {
        if let s = pairStates[key] { return s }
        return PairState(pairKey: key)
    }

    func store(_ s: PairState) {
        pairStates[s.pairKey] = s
    }

    // 关闭某 pair 的活动事件；返回被关闭的事件数（统计由调用方累加，避免 inout 重叠访问）。
    @discardableResult
    func closeActive(
        _ s: inout PairState,
        reason: CloseReason,
        endIndexOverride: Int?
    ) -> Int {
        var closed = 0
        for type in EventType.p1Cases {
            guard let active = s.active[type] else { continue }
            let endIdx = endIndexOverride ?? active.lastOKIndex
            guard endIdx >= active.startIndex else { continue }
            let event = buildEvent(
                eventId: nextEventId(),
                pairKey: s.pairKey,
                type: type,
                closeReason: reason,
                points: s.points,
                startIndex: active.startIndex,
                endIndex: endIdx,
                windows: windows,
                dt: nominalDt,
                duplicates: counters.duplicatesDropped,
                outOfOrder: counters.outOfOrderDropped,
                breakpoints: counters.breakpoints,
                p2EventId: nextP2Id()
            )
            p1Events.append(event)
            p2Events.append(event)
            s.produced.append(event)
            s.active[type] = nil
            s.machines[type] = false
            s.consecutiveOK[type] = 0
            s.consecutiveBad[type] = 0
            s.lastEventEndIndex[type] = endIdx
            closed += 1
        }
        return closed
    }

    func closeAllPairs(reason: CloseReason) -> Int {
        var total = 0
        for key in Array(pairStates.keys) {
            guard var s = pairStates[key] else { continue }
            total += closeActive(&s, reason: reason, endIndexOverride: nil)
            pairStates[key] = s
        }
        return total
    }

    // ---- 逐行扫描 ----
    var previousRow: FrameRowLite?
    var lastGlobalRequested: Double?

    for row in raw {
        // 全局倒序（以 CSV 行序为准，不重排）
        if let last = lastGlobalRequested, row.requestedTime <= last + 1e-12 {
            counters.outOfOrderDropped += 1
            continue
        }
        lastGlobalRequested = row.requestedTime

        // gap 行：关闭所有 pair 的活动事件
        if row.status != "ok" {
            let n = closeAllPairs(reason: .gap)
            counters.gapSplits += n
            counters.eventsTotal += n
            p2Counters.gapSplits += n
            p2Counters.eventsTotal += n
            // gap 使所有 pair 的 generation 前进，防止跨 gap 组窗口；
            // 接触链同样按 gap 关闭并清空 ended 观察窗（不产出 ended）。
            for key in Array(pairStates.keys) {
                guard var s = pairStates[key] else { continue }
                _ = closeChainOnInterrupt(&s, reason: .gap, stats: scanStats,
                                          windows: windows,
                                          allocateP2Id: nextP2Id, emit: emitContact)
                resetP1MachineCounters(&s)   // 未激活但已累积的连续计数一并清零
                s.generation += 1
                s.lastAccepted = nil
                pairStates[key] = s
            }
            previousRow = row
            continue
        }

        // ok 行
        let key = row.pairKey
        guard !key.isEmpty else {
            counters.outOfOrderDropped += 1
            continue
        }

        // pairChanged：仅当上一条 CSV 记录也是 ok 且 pairKey 不同。
        // previousRow 严格按"原始 CSV 行邻接"维护（含 gap 行、重复/倒序被丢弃的 ok 行），
        // 这是 P1 已裁定语义（D1），P2 的接触链沿用同一口径，不改成"相邻有效记录"。
        if let prev = previousRow, prev.status == "ok", prev.pairKey != key, !prev.pairKey.isEmpty {
            if var old = pairStates[prev.pairKey] {
                let n = closeActive(&old, reason: .pairChanged, endIndexOverride: nil)
                counters.pairChangedClosedEvents += n
                counters.eventsTotal += n
                p2Counters.pairChangedClosedEvents += n
                p2Counters.eventsTotal += n
                // 旧 pair 的接触链同样以 pairChanged 关闭；新 pair 独立建链
                _ = closeChainOnInterrupt(&old, reason: .pairChanged, stats: scanStats,
                                          windows: windows,
                                          allocateP2Id: nextP2Id, emit: emitContact)
                resetP1MachineCounters(&old)
                // P1-03：pairChanged 同样是数据中断，旧 pair 的连续证据止于此处。
                // pairKey 相同不代表时间上不连续的两段可以自动拼接：
                // 代次前进使跨中断的 3 点窗口（approach/separation）失效。
                // lastAccepted 保留（不清空）：它携带旧片段 generation，
                // 既能让新片段首点跳过重复帧/timeGap 判定，又能继续拦截倒序点。
                old.generation += 1
                pairStates[prev.pairKey] = old
            }
        }

        var s = state(for: key)

        // 同 pair 内的时间异常判定（优先级：倒序 → 重复 → timeGap → 连续）
        if let last = s.lastAccepted {
            let delta = row.actualTime - last.actualTime
            // 倒序/相等：任何情况下都拒绝，pairChanged 之后也不放宽（P1-03 补充）
            if delta <= 0 {
                counters.outOfOrderDropped += 1
                previousRow = row
                continue
            }
            // 重复帧与 timeGap 只对"同一连续片段"成立。
            // pairChanged 已使 generation 前进，此时 lastAccepted 仍属旧片段：
            // 新片段首点即使 delta < 0.125 也应接受（不是重复帧），也不触发 timeGap。
            // lastAccepted 因此必须保留，否则新片段的倒序点会被静默接受。
            let sameSegment = (last.generation == s.generation)
            if sameSegment, delta < 0.125 {
                counters.duplicatesDropped += 1
                previousRow = row
                continue
            }
            if sameSegment, delta > 0.375 {
                let n = closeActive(&s, reason: .timeGap, endIndexOverride: nil)
                counters.timeGapClosedEvents += n
                counters.eventsTotal += n
                p2Counters.timeGapClosedEvents += n
                p2Counters.eventsTotal += n
                counters.breakpoints += 1
                // 接触链按 timeGap 关闭并清窗；随后 generation 前进，断点后重新积累
                _ = closeChainOnInterrupt(&s, reason: .timeGap, stats: scanStats,
                                          windows: windows,
                                          allocateP2Id: nextP2Id, emit: emitContact)
                resetP1MachineCounters(&s)
                s.generation += 1          // 断点后续点重新积累，不与断点前组窗口
                s.lastAccepted = nil
                store(s)
            }
        }

        var point = row
        point.generation = s.generation
        s.points.append(point)
        let index = s.points.count - 1
        s.lastAccepted = point
        counters.rowsAccepted += 1

        // 更新三类状态机
        for spec in machineSpecs {
            let isActive = s.machines[spec.type] ?? false
            let evalTrue = evaluate(
                type: spec.type,
                points: s.points,
                index: index,
                events: p1Events,
                pairKey: key
            )

            if isActive {
                if evalTrue {
                    s.consecutiveBad[spec.type] = 0
                    if var active = s.active[spec.type] {
                        active.lastOKIndex = index
                        s.active[spec.type] = active
                    }
                } else {
                    let bad = (s.consecutiveBad[spec.type] ?? 0) + 1
                    s.consecutiveBad[spec.type] = bad
                    if bad >= spec.exitConsecutive {
                        let n = closeActive(&s, reason: .threshold, endIndexOverride: nil)
                        counters.thresholdClosedEvents += n
                        counters.eventsTotal += n
                        p2Counters.thresholdClosedEvents += n
                        p2Counters.eventsTotal += n
                    }
                }
            } else {
                if evalTrue {
                    let ok = (s.consecutiveOK[spec.type] ?? 0) + 1
                    s.consecutiveOK[spec.type] = ok
                    if ok >= spec.enterConsecutive {
                        // 事件起点：当前点回退 (enterConsecutive-1) + (windowSpan-1)
                        let startIdx = index - (spec.enterConsecutive - 1) - (spec.windowSpan - 1)
                        if startIdx >= 0 {
                            let duration = s.points[index].actualTime - s.points[startIdx].actualTime
                            // 动态门槛：minRequiredDuration = 0.8 × nominalDuration
                            // nominalDuration = (首尾之间的采样点数) × dt = (index - startIdx) × dt
                            // 三点事件：2 × 0.25 = 0.50 → 门槛 0.40
                            // 五点事件（未来 P2）：4 × 0.25 = 1.00 → 门槛 0.80
                            let nominalDuration = Double(max(1, index - startIdx)) * nominalDt
                            let minRequiredDuration = 0.8 * nominalDuration
                            let notOverlapping = (s.lastEventEndIndex[spec.type].map { startIdx > $0 } ?? true)
                            if duration >= minRequiredDuration - 1e-9, notOverlapping {
                                s.active[spec.type] = ActiveEvent(startIndex: startIdx, lastOKIndex: index)
                                s.machines[spec.type] = true
                                s.consecutiveBad[spec.type] = 0
                            }
                        }
                    }
                } else {
                    s.consecutiveOK[spec.type] = 0
                }
            }
        }

        // P2：先用当前点推进 ended 观察窗（须先于链推进，避免同一帧重复计数），
        // 再推进 possible / sustained 阶段链。
        advanceEndedWindow(&s, index: index, stats: scanStats, windows: windows,
                           allocateP2Id: nextP2Id, emit: emitContact)
        advanceChain(&s, index: index, windows: windows, stats: scanStats,
                     allocateP2Id: nextP2Id, emit: emitContact)

        store(s)
        previousRow = row
    }

    // 数据末尾关闭
    let endCount = closeAllPairs(reason: .dataEnd)
    counters.dataEndClosedEvents += endCount
    counters.eventsTotal += endCount
    p2Counters.dataEndClosedEvents += endCount
    p2Counters.eventsTotal += endCount

    // 接触链在数据末尾关闭：清窗、不产出 ended
    for key in Array(pairStates.keys) {
        guard var s = pairStates[key] else { continue }
        _ = closeChainOnInterrupt(&s, reason: .dataEnd, stats: scanStats,
                                  windows: windows,
                                  allocateP2Id: nextP2Id, emit: emitContact)
        resetP1MachineCounters(&s)
        pairStates[key] = s
    }

    // 扫描级计数对两个视图同源
    p2Counters.rowsParsed = counters.rowsParsed
    p2Counters.rowsAccepted = counters.rowsAccepted
    p2Counters.duplicatesDropped = counters.duplicatesDropped
    p2Counters.outOfOrderDropped = counters.outOfOrderDropped
    p2Counters.breakpoints = counters.breakpoints

    // ---- 输出 ----
    try? FileManager.default.createDirectory(
        at: URL(fileURLWithPath: outputDir), withIntermediateDirectories: true
    )

    var csv = "eventId,pairKey,eventType,level,isStageRecord,closeReason,parentEventId,supersededBy,"
        + "startActualTime,endActualTime,startRequestedTime,endRequestedTime,"
        + "participantA,participantB,actorTrackId,targetTrackId,nearestJointPair,"
        + "handInvolved,handInvolvedFrames,topJointPairs,frames,actualDuration,nominalDuration,"
        + "normDistanceMin,normDistanceMean,normDistanceMax,minBodyJointNormMin,minBodyJointNormMean,"
        + "qualityCoverage,unavailableWeight,weightedInsufficient,dataQualityLevel,"
        + "insufficientWindows,gapFrames,duplicatesDropped,outOfOrderDropped,breakpoints,"
        + "enterThreshold,exitThreshold,thresholdVersion\n"
    for e in p1Events {
        let top = e.jointPairCounts.map { "\($0.0):\($0.1)" }.joined(separator: "|")
        csv += [
            e.eventId,
            e.pairKey,
            e.type.rawValue,
            e.level,
            e.isStageRecord ? "true" : "false",
            e.closeReason.rawValue,
            e.parentEventId ?? "",
            e.supersededBy ?? "",
            String(format: "%.3f", e.startActualTime),
            String(format: "%.3f", e.endActualTime),
            String(format: "%.3f", e.startRequestedTime),
            String(format: "%.3f", e.endRequestedTime),
            String(e.participantA),
            String(e.participantB),
            "", "",
            e.nearestJointPair ?? "",
            e.handInvolved.map { $0 ? "true" : "false" } ?? "",
            String(e.handInvolvedFrames),
            top,
            String(e.frames),
            f4(e.actualDuration),
            f4(e.nominalDuration),
            f4(e.normMin), f4(e.normMean), f4(e.normMax),
            f4(e.minBodyNormMin), f4(e.minBodyNormMean),
            String(format: "%.3f", e.qualityCoverage),
            String(format: "%.3f", e.unavailableWeight),
            String(format: "%.3f", e.weightedInsufficient),
            e.dataQualityLevel,
            String(e.insufficientWindows),
            String(e.gapFrames),
            String(e.duplicatesDropped),
            String(e.outOfOrderDropped),
            String(e.breakpoints),
            String(format: "%.2f", e.enterThreshold),
            String(format: "%.2f", e.exitThreshold),
            e.thresholdVersion
        ].joined(separator: ",") + "\n"
    }
    let eventsCSVPath = "\(outputDir)/events.csv"
    try? csv.write(toFile: eventsCSVPath, atomically: true, encoding: .utf8)

    // 事件记录数 / 互动事实数 / 阶段记录数：P1 无阶段记录，前两者必须相等。
    let eventRecordCount = p1Events.count
    let stageRecordCount = p1Events.filter { $0.isStageRecord }.count
    let interactionFactCount = eventRecordCount - stageRecordCount

    var counts: [String: Int] = [
        "rowsParsed": counters.rowsParsed,
        "rowsAccepted": counters.rowsAccepted,
        "duplicatesDropped": counters.duplicatesDropped,
        "outOfOrderDropped": counters.outOfOrderDropped,
        "breakpoints": counters.breakpoints,
        "gapSplits": counters.gapSplits,
        "timeGapClosedEvents": counters.timeGapClosedEvents,
        "pairChangedClosedEvents": counters.pairChangedClosedEvents,
        "dataEndClosedEvents": counters.dataEndClosedEvents,
        "thresholdClosedEvents": counters.thresholdClosedEvents,
        "upgradedClosedEvents": counters.upgradedClosedEvents,
        "eventsTotal": counters.eventsTotal,
        "eventRecordCount": eventRecordCount,
        "interactionFactCount": interactionFactCount,
        "stageRecordCount": stageRecordCount
    ]
    for type in EventType.p1Cases {
        counts["events_\(type.rawValue)"] = p1Events.filter { $0.type == type }.count
    }

    // 一致性校验：统计数与实际事件数组不一致时明确报错（不静默）。
    var consistencyErrors: [String] = []
    if counters.eventsTotal != eventRecordCount {
        consistencyErrors.append(
            "eventsTotal(\(counters.eventsTotal)) != eventRecordCount(\(eventRecordCount))"
        )
    }
    if interactionFactCount + stageRecordCount != eventRecordCount {
        consistencyErrors.append(
            "interactionFactCount(\(interactionFactCount)) + stageRecordCount(\(stageRecordCount)) "
            + "!= eventRecordCount(\(eventRecordCount))"
        )
    }
    if stageRecordCount != 0 {
        consistencyErrors.append("stageRecordCount(\(stageRecordCount)) != 0 in P1")
    }
    let consistencyOK = consistencyErrors.isEmpty
    counts["consistencyOK"] = consistencyOK ? 1 : 0

    let json = makeJSON(p1Events, stats: counts)
    let eventsJSONPath = "\(outputDir)/events.json"
    try? json.write(toFile: eventsJSONPath, atomically: true, encoding: .utf8)

    // ================= P2 视图 =================
    var p2csv = "eventId,pairKey,eventType,level,isStageRecord,closeReason,parentEventId,supersededBy,"
        + "startActualTime,endActualTime,startRequestedTime,endRequestedTime,"
        + "participantA,participantB,actorTrackId,targetTrackId,nearestJointPair,"
        + "handInvolved,handInvolvedFrames,topJointPairs,frames,actualDuration,nominalDuration,"
        + "normDistanceMin,normDistanceMean,normDistanceMax,minBodyJointNormMin,minBodyJointNormMean,"
        + "qualityCoverage,unavailableWeight,weightedInsufficient,dataQualityLevel,"
        + "insufficientWindows,gapFrames,duplicatesDropped,outOfOrderDropped,breakpoints,"
        + "enterThreshold,exitThreshold,thresholdVersion,"
        + "isBoundary,exitConfirmFrames,exitConfirmAtActual,exitConfirmAtRequested,exitReason,"
        + "exitFailures,degradedGeometryPoints,uncalibrated\n"
    for e in p2Events {
        let top = e.jointPairCounts.map { "\($0.0):\($0.1)" }.joined(separator: "|")
        p2csv += [
            e.p2EventId,
            e.pairKey,
            e.type.rawValue,
            e.level,
            e.isStageRecord ? "true" : "false",
            e.closeReason.rawValue,
            e.parentEventId ?? "",
            e.supersededBy ?? "",
            String(format: "%.3f", e.startActualTime),
            String(format: "%.3f", e.endActualTime),
            String(format: "%.3f", e.startRequestedTime),
            String(format: "%.3f", e.endRequestedTime),
            String(e.participantA),
            String(e.participantB),
            "", "",
            e.nearestJointPair ?? "",
            e.handInvolved.map { $0 ? "true" : "false" } ?? "",
            String(e.handInvolvedFrames),
            top,
            String(e.frames),
            f4(e.actualDuration),
            f4(e.nominalDuration),
            f4(e.normMin), f4(e.normMean), f4(e.normMax),
            f4(e.minBodyNormMin), f4(e.minBodyNormMean),
            String(format: "%.3f", e.qualityCoverage),
            String(format: "%.3f", e.unavailableWeight),
            String(format: "%.3f", e.weightedInsufficient),
            e.dataQualityLevel,
            String(e.insufficientWindows),
            String(e.gapFrames),
            String(e.duplicatesDropped),
            String(e.outOfOrderDropped),
            String(e.breakpoints),
            String(format: "%.2f", e.enterThreshold),
            String(format: "%.2f", e.exitThreshold),
            e.thresholdVersion,
            e.isBoundary ? "true" : "false",
            String(e.exitConfirmFrames),
            f4(e.exitConfirmAtActual),
            f4(e.exitConfirmAtRequested),
            e.exitReason ?? "",
            e.exitFailures.joined(separator: "|"),
            String(e.degradedGeometryPoints),
            "true"
        ].joined(separator: ",") + "\n"
    }
    let p2CSVPath = "\(outputDir)/events_p2.csv"
    try? p2csv.write(toFile: p2CSVPath, atomically: true, encoding: .utf8)

    let p2RecordCount = p2Events.count
    let p2StageCount = p2Events.filter { $0.isStageRecord }.count
    let p2BoundaryCount = p2Events.filter { $0.isBoundary }.count
    let p2EndedCount = p2Events.filter { $0.type == .proximityCandidateEnded }.count
    let p2FactCount = p2RecordCount - p2StageCount - p2BoundaryCount

    var p2Counts: [String: Int] = [
        "rowsParsed": p2Counters.rowsParsed,
        "rowsAccepted": p2Counters.rowsAccepted,
        "duplicatesDropped": p2Counters.duplicatesDropped,
        "outOfOrderDropped": p2Counters.outOfOrderDropped,
        "breakpoints": p2Counters.breakpoints,
        "gapSplits": p2Counters.gapSplits,
        "timeGapClosedEvents": p2Counters.timeGapClosedEvents,
        "pairChangedClosedEvents": p2Counters.pairChangedClosedEvents,
        "dataEndClosedEvents": p2Counters.dataEndClosedEvents,
        "thresholdClosedEvents": p2Counters.thresholdClosedEvents,
        "upgradedClosedEvents": p2Counters.upgradedClosedEvents,
        "eventsTotal": p2Counters.eventsTotal,
        "eventRecordCount": p2RecordCount,
        "interactionFactCount": p2FactCount,
        "stageRecordCount": p2StageCount,
        "boundaryRecordCount": p2BoundaryCount,
        "endedEventCount": p2EndedCount,
        "epIdsIssued": nextP2Number - 1
    ]
    // 计数语义拆分：P2 视图同时含 P1 三类（测量层事件）与接触类（候选层事件），
    // 单一 interactionFactCount 会掩盖两层来源，这里显式拆开。
    let p1ViewCount = p2Events.filter { !$0.type.isP2Contact }.count
    let contactRecords = p2Events.filter { $0.type.isP2Contact }
    let contactStageCount = contactRecords.filter { $0.isStageRecord }.count
    let contactBoundaryCount = contactRecords.filter { $0.isBoundary }.count
    let contactFactCount = contactRecords.count - contactStageCount - contactBoundaryCount
    p2Counts["p1EventCount"] = p1ViewCount
    p2Counts["contactEventCount"] = contactRecords.count
    p2Counts["contactFactCount"] = contactFactCount
    p2Counts["nominalDtMilli"] = Int((nominalDt * 1000).rounded())
    for type in EventType.allCases {
        p2Counts["events_\(type.rawValue)"] = p2Events.filter { $0.type == type }.count
    }

    var p2Errors: [String] = []
    if p2Counters.eventsTotal != p2RecordCount {
        p2Errors.append("eventsTotal(\(p2Counters.eventsTotal)) != eventRecordCount(\(p2RecordCount))")
    }
    if p2FactCount + p2StageCount + p2BoundaryCount != p2RecordCount {
        p2Errors.append("fact(\(p2FactCount)) + stage(\(p2StageCount)) + boundary(\(p2BoundaryCount)) "
                        + "!= eventRecordCount(\(p2RecordCount))")
    }
    if p2EndedCount != p2BoundaryCount {
        p2Errors.append("endedEventCount(\(p2EndedCount)) != boundaryRecordCount(\(p2BoundaryCount))")
    }
    if p1ViewCount + contactRecords.count != p2RecordCount {
        p2Errors.append("p1EventCount(\(p1ViewCount)) + contactEventCount(\(contactRecords.count)) "
                        + "!= eventRecordCount(\(p2RecordCount))")
    }
    if contactFactCount + contactStageCount + contactBoundaryCount != contactRecords.count {
        p2Errors.append("contactFact(\(contactFactCount)) + contactStage(\(contactStageCount)) "
                        + "+ contactBoundary(\(contactBoundaryCount)) "
                        + "!= contactEventCount(\(contactRecords.count))")
    }
    // 阶段记录必须能追溯到 sustained，且 sustained.parent 指回它
    for e in p2Events where e.isStageRecord {
        guard let by = e.supersededBy else {
            p2Errors.append("stage \(e.p2EventId) 缺少 supersededBy")
            continue
        }
        let target = p2Events.first { $0.p2EventId == by }
        if target == nil {
            p2Errors.append("stage \(e.p2EventId) 的 supersededBy \(by) 不存在")
        } else if target?.parentEventId != e.p2EventId {
            p2Errors.append("sustained \(by) 的 parentEventId 未指向 \(e.p2EventId)")
        }
    }
    // 同一 pair 的 fact 级接触记录区间不得重叠
    let contactFacts = p2Events
        .filter { !$0.isStageRecord && !$0.isBoundary }
        .filter { $0.type == .possibleContact || $0.type == .sustainedProximityCandidate }
    for key in Set(contactFacts.map { $0.pairKey }) {
        let rows = contactFacts.filter { $0.pairKey == key }
            .sorted { $0.startActualTime < $1.startActualTime }
        for i in 1..<max(1, rows.count) where rows.count > 1 {
            if rows[i].startActualTime < rows[i - 1].endActualTime - 1e-9 {
                p2Errors.append("pair \(key) 的接触事实区间重叠："
                                + "\(rows[i - 1].p2EventId) / \(rows[i].p2EventId)")
            }
        }
    }
    let p2ConsistencyOK = p2Errors.isEmpty
    p2Counts["consistencyOK"] = p2ConsistencyOK ? 1 : 0

    let p2json = makeP2JSON(p2Events, stats: p2Counts)
    let p2JSONPath = "\(outputDir)/events_p2.json"
    try? p2json.write(toFile: p2JSONPath, atomically: true, encoding: .utf8)

    print("input=\(inputDir)")
    print("windows=\(windows.count) overviewWindows=\(overviewTable?.rows.count ?? -1)")
    print("rowsParsed=\(counters.rowsParsed) rowsAccepted=\(counters.rowsAccepted) "
          + "duplicatesDropped=\(counters.duplicatesDropped) "
          + "outOfOrderDropped=\(counters.outOfOrderDropped) breakpoints=\(counters.breakpoints)")
    print("gapSplits=\(counters.gapSplits) timeGapClosedEvents=\(counters.timeGapClosedEvents) "
          + "pairChangedClosedEvents=\(counters.pairChangedClosedEvents) "
          + "dataEndClosedEvents=\(counters.dataEndClosedEvents) "
          + "thresholdClosedEvents=\(counters.thresholdClosedEvents) "
          + "upgradedClosedEvents=\(counters.upgradedClosedEvents)")
    print("eventsTotal=\(counters.eventsTotal) "
          + EventType.p1Cases.map { type in
              "\(type.rawValue)=\(p1Events.filter { $0.type == type }.count)"
          }.joined(separator: " "))
    print("eventRecordCount=\(eventRecordCount) interactionFactCount=\(interactionFactCount) "
          + "stageRecordCount=\(stageRecordCount) consistencyOK=\(consistencyOK)")
    for e in consistencyErrors { print("CONSISTENCY_ERROR=\(e)") }
    print("eventsCSV=\(eventsCSVPath)")
    print("eventsJSON=\(eventsJSONPath)")
    print("p2EventsTotal=\(p2Counters.eventsTotal) "
          + EventType.allCases.map { type in
              "\(type.rawValue)=\(p2Events.filter { $0.type == type }.count)"
          }.joined(separator: " "))
    print("p2Records=\(p2RecordCount) p2Facts=\(p2FactCount) p2Stage=\(p2StageCount) "
          + "p2Boundary=\(p2BoundaryCount) p2Ended=\(p2EndedCount) "
          + "p2ConsistencyOK=\(p2ConsistencyOK)")
    print("nominalDt=\(String(format: "%.3f", nominalDt)) overridden=\(nominalDtOverridden) "
          + "p1EventCount=\(p1ViewCount) contactEventCount=\(contactRecords.count) "
          + "contactFactCount=\(contactFactCount)")
    for e in p2Errors { print("P2_CONSISTENCY_ERROR=\(e)") }
    print("eventsP2CSV=\(p2CSVPath)")
    print("eventsP2JSON=\(p2JSONPath)")
    print("RESULT=DONE")
}

// MARK: - 内部单元测试（EVENT_SELFTEST=1；不参与正常运行的任何输出）

func mkTestPoint(
    _ req: Double,
    d: Double,
    quality: Double = 0.8,
    pair: String = "1-2",
    prox: Bool = true,
    idA: Int = 1,
    idB: Int = 2
) -> FrameRowLite {
    FrameRowLite(
        rowIndex: 0, requestedTime: req, actualTime: req,
        pairKey: pair, idA: idA, idB: idB, status: "ok",
        normDistance: 2.0, minBodyJointNorm: d,
        minBodyJointPair: "leftWrist|rightHip",
        qualityA: quality, qualityB: quality,
        proximity: prox, generation: 0
    )
}

func mkTestWindows(_ keys: [String]) -> [WindowRowLite] {
    keys.map {
        WindowRowLite(pairKey: $0, startRequested: -100, endRequested: 100,
                      pairCoverage: 1.0, dataInsufficient: false)
    }
}

let testStats = ScanStats(duplicates: 0, outOfOrder: 0, breakpoints: 0)

func feedChain(
    _ s: inout PairState,
    _ points: [FrameRowLite],
    windows: [WindowRowLite],
    allocate: () -> String,
    emit: (ProducedEvent) -> Void
) {
    for p in points {
        s.points.append(p)
        advanceChain(&s, index: s.points.count - 1, windows: windows,
                     stats: testStats, allocateP2Id: allocate, emit: emit)
    }
}

func runP2SelfTests() -> Bool {
    var lines: [String] = []
    var passed = true
    func check(_ name: String, _ cond: Bool, _ detail: String = "") {
        if cond { lines.append("PASS \(name)") }
        else { passed = false; lines.append("FAIL \(name) \(detail)") }
    }

    // 门槛必须固定：0.40 / 0.80 / 0.20，且不受 nominalDt 配置影响
    check("gate create fixed", possibleCreateMinDuration == 0.40)
    check("gate upgrade fixed", sustainedUpgradeMinDuration == 0.80)
    check("gate ended fixed", endedMinDuration == 0.20)
    do {
        let saved = nominalDt
        nominalDt = 0.50                      // 模拟 EVENT_NOMINAL_DT=0.5
        check("gate 不随 dt 漂移",
              possibleCreateMinDuration == 0.40 && sustainedUpgradeMinDuration == 0.80,
              "dt=0.5 时门槛被改动")
        check("推导值确实随 dt 变化（证明二者不同源）",
              abs(minRequiredDuration(pointCount: 3) - 0.80) < 1e-9)
        nominalDt = saved
    }

    // ---------- S8：两个 PairState 的状态隔离 ----------
    do {
        let windows = mkTestWindows(["1-2", "2-3"])
        var seq = 0
        let alloc: () -> String = { seq += 1; return String(format: "EP%06d", seq) }

        var a = PairState(pairKey: "1-2")
        var b = PairState(pairKey: "2-3")
        var ea: [ProducedEvent] = []
        var eb: [ProducedEvent] = []

        let ptsA = (0..<5).map { mkTestPoint(Double($0) * 0.25, d: 0.05, pair: "1-2", idA: 1, idB: 2) }
        let ptsB = (0..<5).map { mkTestPoint(Double($0) * 0.25, d: 0.06, pair: "2-3", idA: 2, idB: 3) }

        // 交替喂点，验证互不干扰
        for i in 0..<5 {
            feedChain(&a, [ptsA[i]], windows: windows, allocate: alloc) { ea.append($0) }
            feedChain(&b, [ptsB[i]], windows: windows, allocate: alloc) { eb.append($0) }
        }
        // 收尾：dataEnd 关闭正在进行的 sustained，使其落库
        _ = closeChainOnInterrupt(&a, reason: .dataEnd, stats: testStats, windows: windows,
                                  allocateP2Id: alloc) { ea.append($0) }
        _ = closeChainOnInterrupt(&b, reason: .dataEnd, stats: testStats, windows: windows,
                                  allocateP2Id: alloc) { eb.append($0) }

        check("S8 A 记录数=2", ea.count == 2, "got \(ea.count)")
        check("S8 B 记录数=2", eb.count == 2, "got \(eb.count)")
        let idsA = Set(ea.map { $0.p2EventId })
        let idsB = Set(eb.map { $0.p2EventId })
        check("S8 EP 不跨 pair 重复", idsA.isDisjoint(with: idsB), "\(idsA) vs \(idsB)")
        check("S8 A 无跨 pair parent",
              !ea.contains { $0.parentEventId.map { idsB.contains($0) } ?? false })
        check("S8 B 无跨 pair parent",
              !eb.contains { $0.parentEventId.map { idsA.contains($0) } ?? false })
        check("S8 A 有阶段记录", ea.contains { $0.isStageRecord })
        check("S8 B 有阶段记录", eb.contains { $0.isStageRecord })
        let aStage = ea.first { $0.isStageRecord }
        let aSust = ea.first { $0.type == .sustainedProximityCandidate }
        check("S8 A sustained.parent 指回 possible",
              aStage != nil && aSust?.parentEventId == aStage?.p2EventId)
    }

    // ---------- S19：一侧中断不影响另一侧 ----------
    do {
        let windows = mkTestWindows(["1-2", "2-3"])
        var seq = 100
        let alloc: () -> String = { seq += 1; return String(format: "EP%06d", seq) }
        var a = PairState(pairKey: "1-2")
        var b = PairState(pairKey: "2-3")
        var eb: [ProducedEvent] = []
        feedChain(&a, (0..<3).map { mkTestPoint(Double($0) * 0.25, d: 0.05) },
                  windows: windows, allocate: alloc) { _ in }
        feedChain(&b, (0..<3).map { mkTestPoint(Double($0) * 0.25, d: 0.05, pair: "2-3", idA: 2, idB: 3) },
                  windows: windows, allocate: alloc) { eb.append($0) }
        var ea: [ProducedEvent] = []
        _ = closeChainOnInterrupt(&a, reason: .gap, stats: testStats, windows: windows,
                                  allocateP2Id: alloc) { ea.append($0) }
        check("S19 A 被 gap 关闭", a.chain == nil && ea.count == 1 && ea[0].closeReason == .gap)
        check("S19 B 链仍存活", b.chain != nil)
        check("S19 B 未被牵连产出", eb.isEmpty)
        var bPhaseOK = false
        if case .possible? = b.chain?.phase { bPhaseOK = true }
        check("S19 B 仍处于 possible", bPhaseOK)
    }

    // ---------- S20：possible ID 只分配一次 ----------
    do {
        let windows = mkTestWindows(["1-2"])
        var seq = 200
        var allocCount = 0
        let alloc: () -> String = { seq += 1; allocCount += 1; return String(format: "EP%06d", seq) }
        var s = PairState(pairKey: "1-2")
        var events: [ProducedEvent] = []
        let pts = (0..<5).map { mkTestPoint(Double($0) * 0.25, d: 0.05) }

        feedChain(&s, Array(pts[0..<3]), windows: windows, allocate: alloc) { events.append($0) }
        let idAtCreate = s.chain?.possibleId
        check("S20 创建时已分配 1 个", allocCount == 1 && idAtCreate != nil)
        feedChain(&s, [pts[3]], windows: windows, allocate: alloc) { events.append($0) }
        check("S20 第 4 点不再分配", allocCount == 1 && s.chain?.possibleId == idAtCreate)
        feedChain(&s, [pts[4]], windows: windows, allocate: alloc) { events.append($0) }
        check("S20 升级只多分配 1 个（共 2）", allocCount == 2, "got \(allocCount)")
        check("S20 possible id 未变", s.chain?.possibleId == idAtCreate)
        check("S20 阶段记录沿用创建时 id", events.first?.p2EventId == idAtCreate)
    }

    // ---------- S20b：同帧创建与升级必须分开（防御性约束） ----------
    do {
        let windows = mkTestWindows(["1-2"])
        var seq = 300
        let alloc: () -> String = { seq += 1; return String(format: "EP%06d", seq) }
        var s = PairState(pairKey: "1-2")
        s.points = (0..<5).map { mkTestPoint(Double($0) * 0.25, d: 0.05) }
        // 人为构造"刚在同一帧创建、点数已够升级"的状态
        s.chain = StageChain(
            generation: 0, phase: .possible, entryRunStart: 0, eventStartIndex: 0,
            consecutiveEntry: 5, badRun: 0, lastEntryIndex: 4, lastContinuationIndex: 4,
            possibleId: "EPFIXED", sustainedId: nil, createdAtIndex: 4
        )
        var evs: [ProducedEvent] = []
        advanceChain(&s, index: 4, windows: windows, stats: testStats,
                     allocateP2Id: alloc) { evs.append($0) }
        var stillPossible = false
        if case .possible? = s.chain?.phase { stillPossible = true }
        check("S20b 同帧不升级", evs.isEmpty && stillPossible, "evs=\(evs.count)")
    }

    // ---------- P2-02：退出失败原因必须汇总全部确认点 ----------
    do {
        // A：首点 distance 失败、末点 proximity 失败
        let a = [mkTestPoint(0.00, d: 0.30, prox: true),
                 mkTestPoint(0.25, d: 0.10, prox: false)]
        let ea = makeExitEvidence(points: a, lastContinuationIndex: -1, confirmEndIndex: 1)
        check("P2-02A failures 汇总", ea.failures == ["distance", "proximity"], "\(ea.failures)")
        check("P2-02A reason=distance", ea.reason == "distance", "\(String(describing: ea.reason))")
        check("P2-02A frames 不变", ea.frames == 2)

        // B：只有 quality 失败（不得凭空生成 distance / proximity）
        let b = [mkTestPoint(0.00, d: 0.10, quality: 0.20, prox: true)]
        let eb = makeExitEvidence(points: b, lastContinuationIndex: -1, confirmEndIndex: 0)
        check("P2-02B failures=[quality]", eb.failures == ["quality"], "\(eb.failures)")
        check("P2-02B reason=nil", eb.reason == nil, "\(String(describing: eb.reason))")

        // C：顺序调换（先 proximity 后 distance），优先级不变
        let c = [mkTestPoint(0.00, d: 0.10, prox: false),
                 mkTestPoint(0.25, d: 0.30, prox: true)]
        let ec = makeExitEvidence(points: c, lastContinuationIndex: -1, confirmEndIndex: 1)
        check("P2-02C reason 仍为 distance", ec.reason == "distance", "\(String(describing: ec.reason))")
        check("P2-02C failures 顺序固定", ec.failures == ["distance", "proximity"], "\(ec.failures)")
    }

    lines.append(passed ? "SELFTEST=PASS" : "SELFTEST=FAIL")
    for l in lines { print(l) }
    return passed
}

if ProcessInfo.processInfo.environment["EVENT_SELFTEST"] == "1" {
    let ok = runP2SelfTests()
    exit(ok ? 0 : 1)
}

main()
