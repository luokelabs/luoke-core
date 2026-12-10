// 和主控进程说话：HTTP/1.1 over Unix socket（V1 §2 线上格式）。只做本体需要的几条：status、settings、tasks。
import Foundation

struct HubError: Error, CustomStringConvertible {
    let status: Int
    let code: String
    let message: String
    var description: String { "\(status) \(code): \(message)" }
}

final class HubClient {
    let socketPath: String
    let accessory: String

    init(socketPath: String, accessory: String = "luoke-core/" + AppInfo.version) {
        self.socketPath = socketPath
        self.accessory = accessory
    }

    /// 一次请求一条连接（主控答复带 Connection: close）。阻塞，调用方放后台队列。
    func request(_ method: String, _ path: String, body: [String: Any]? = nil, timeout: TimeInterval = 10) throws -> (Int, [String: Any]) {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { throw HubError(status: 0, code: "socket", message: String(cString: strerror(errno))) }
        defer { close(fd) }
        var tv = timeval(tv_sec: Int(timeout), tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let pathBytes = Array(socketPath.utf8CString)
        guard pathBytes.count <= MemoryLayout.size(ofValue: addr.sun_path) else {
            throw HubError(status: 0, code: "socket", message: LT("socket 路径太长"))
        }
        withUnsafeMutableBytes(of: &addr.sun_path) { raw in
            raw.copyBytes(from: pathBytes.map { UInt8(bitPattern: $0) })
        }
        let len = socklen_t(MemoryLayout<sockaddr_un>.size)
        let rc = withUnsafePointer(to: &addr) { p in
            p.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, len) }
        }
        guard rc == 0 else { throw HubError(status: 0, code: "connect", message: LT("连不上螺壳：") + String(cString: strerror(errno))) }

        var payload = Data()
        if let body = body {
            payload = try JSONSerialization.data(withJSONObject: body)
        }
        var head = "\(method) \(path) HTTP/1.1\r\nHost: luoke\r\nX-Luoke-Accessory: \(accessory)\r\nContent-Type: application/json\r\nContent-Length: \(payload.count)\r\nConnection: close\r\n\r\n"
        var out = Data(head.utf8)
        out.append(payload)
        head = ""
        try out.withUnsafeBytes { raw in
            var off = 0
            while off < raw.count {
                let n = write(fd, raw.baseAddress!.advanced(by: off), raw.count - off)
                if n <= 0 { throw HubError(status: 0, code: "write", message: String(cString: strerror(errno))) }
                off += n
            }
        }
        var resp = Data()
        var buf = [UInt8](repeating: 0, count: 65536)
        while true {
            let n = read(fd, &buf, buf.count)
            if n <= 0 { break }
            resp.append(buf, count: n)
        }
        guard let sep = resp.range(of: Data("\r\n\r\n".utf8)) else {
            throw HubError(status: 0, code: "protocol", message: LT("答复不完整"))
        }
        let headText = String(decoding: resp[..<sep.lowerBound], as: UTF8.self)
        let statusLine = headText.split(separator: "\r\n").first ?? ""
        let status = Int(statusLine.split(separator: " ").dropFirst().first ?? "0") ?? 0
        let bodyData = resp[sep.upperBound...]
        let obj = (try? JSONSerialization.jsonObject(with: bodyData)) as? [String: Any] ?? [:]
        if status >= 400 {
            throw HubError(status: status, code: obj["code"] as? String ?? "?", message: obj["message"] as? String ?? obj["error"] as? String ?? "")
        }
        return (status, obj)
    }

    func status() throws -> HubStatus {
        let (_, obj) = try request("GET", "/status")
        return HubStatus(json: obj)
    }

    func settings(_ patch: [String: Any]) throws -> [String: Any] {
        return try request("PUT", "/settings", body: patch).1
    }
}

struct HubStatus {
    let tier: String
    let base: String?
    let loaded: String?
    let engineAlive: Bool
    let engineReady: Bool
    let engineMissing: Bool          // 引擎包还没装（首次运行下载中或下载失败、点了「先继续」）：不算出错
    let engineError: String?         // 最近一次引擎没起来的原因
    let interactive: Bool
    let backgroundState: String
    let backgroundReasons: [String]
    let job: String?
    let scorers: [String: String]
    let powerMode: String
    let backgroundOnBattery: Bool
    /// 用电池时：normal 照常运行、light 少干活、no_large_model 不运行大模型（旧主控只给 background_on_battery）
    let batteryMode: String
    /// 低电量模式时暂停后台（旧主控不给是 nil）
    let pauseOnLowPower: Bool?
    let uiLanguage: String?           // 本体上次告诉主控的界面语言（没说过是 nil）
    let onAC: Bool
    let breaker: String?
    let memoryTier: String?
    let pendingTier: String?          // 换档等着底座下好的那一档（luoke-core#25）
    let neededDownloads: [String]
    let release: String?
    let downloads: [String: [String: Any]]
    var downloading: Bool { downloads.values.contains { ["queued", "downloading"].contains($0["state"] as? String ?? "") } }
    let smokeOK: Bool?
    let smokeDeferred: Bool
    let phase: String
    let resident: [String: Bool]      // 配件最近一次的常驻声明（主控持久化）
    let exited: [String: Double]      // 配件最近一次正常退出的时刻
    let uptime: Int
    /// 任务队列（主控 /status 的 queue，右边栏用）：正在用模型的、排着的空闲任务
    let queueRunning: [[String: Any]]
    let queueWaiting: [[String: Any]]
    /// 生成出来的 token 数（/status 的 output）：今天、累计、从哪天开始记（YYYY-MM-DD；没记过是 nil）
    let tokensToday: Int?
    let tokensTotal: Int?
    let tokensSince: String?

    init(json o: [String: Any]) {
        let q = o["queue"] as? [String: Any] ?? [:]
        queueRunning = q["running"] as? [[String: Any]] ?? []
        queueWaiting = q["queued"] as? [[String: Any]] ?? []
        let out = o["output"] as? [String: Any]
        tokensToday = (out?["today"] as? NSNumber)?.intValue
        tokensTotal = (out?["total"] as? NSNumber)?.intValue
        tokensSince = out?["since"] as? String
        tier = o["tier"] as? String ?? "?"
        memoryTier = o["memory_tier"] as? String
        pendingTier = o["pending_tier"] as? String
        neededDownloads = o["needed_downloads"] as? [String] ?? []
        release = o["release"] as? String
        downloads = o["downloads"] as? [String: [String: Any]] ?? [:]
        base = o["base"] as? String
        loaded = o["loaded"] as? String
        engineAlive = o["engine_alive"] as? Bool ?? false
        engineReady = o["engine_ready"] as? Bool ?? false
        engineMissing = o["engine_missing"] as? Bool ?? false
        engineError = o["engine_error"] as? String
        interactive = o["interactive"] as? Bool ?? false
        let bg = o["background"] as? [String: Any] ?? [:]
        backgroundState = bg["state"] as? String ?? "?"
        backgroundReasons = bg["reasons"] as? [String] ?? []
        job = o["job"] as? String
        scorers = o["scorers"] as? [String: String] ?? [:]
        let st = o["settings"] as? [String: Any] ?? [:]
        powerMode = st["power_mode"] as? String ?? "balanced"
        backgroundOnBattery = st["background_on_battery"] as? Bool ?? false
        batteryMode = st["battery_mode"] as? String ?? (backgroundOnBattery ? "normal" : "light")
        pauseOnLowPower = st["pause_on_low_power"] as? Bool
        uiLanguage = st["ui_language"] as? String
        onAC = (o["power"] as? [String: Any])?["on_ac"] as? Bool ?? true
        breaker = o["breaker"] as? String
        smokeOK = (o["smoke"] as? [String: Any])?["ok"] as? Bool
        smokeDeferred = (o["smoke"] as? [String: Any])?["deferred"] as? Bool ?? false
        phase = o["phase"] as? String ?? "running"
        resident = o["resident"] as? [String: Bool] ?? [:]
        exited = o["exited"] as? [String: Double] ?? [:]
        uptime = o["uptime"] as? Int ?? 0
    }

    /// 菜单第一行：出错了 / 启动中 / 工作中 / 空闲（和菜单栏图标同一套判断，HubModel.lightState）
    enum State: String { case error = "出错了", starting = "启动中", working = "工作中", idle = "空闲" }
    var state: State {
        if breaker != nil || (!engineAlive && !engineMissing) { return .error }
        if !engineReady { return .starting }
        if job != nil || interactive { return .working }
        return .idle
    }
    /// 显示用的字（rawValue 是中文原文，英文界面查表）
    var stateValue: String {
        switch state {
        case .error: return LT("出错了")
        case .starting: return LT("启动中")
        case .working: return LT("工作中")
        case .idle: return LT("空闲")
        }
    }

    /// 引擎起不来：熔断了，或者没在跑、包已装上、主控报了原因（刚起、正在重启时还没有原因，不算）
    var engineDown: Bool { breaker != nil || (!engineAlive && !engineMissing && engineError != nil) }
    /// 引擎出错时照实说的几行：熔断和最近一次没起来的原因都写（熔断后原因还在：退出码、日志在哪）
    var engineProblems: [String] { [breaker, engineError].compactMap { $0 } }

    /// 后台暂停时菜单上多出的一行；在跑就不说
    var backgroundPaused: String? {
        if backgroundState == "running" { return nil }
        let names: [String: String] = ["battery": LT("在用电池"), "battery_no_large_model": LT("在用电池，不运行大模型"), "low_power": LT("低电量模式"),
                                       "thermal": LT("过热"), "memory": LT("等内存")]
        let why = backgroundReasons.map { names[$0] ?? $0 }.joined(separator: LT("、"))
        return why.isEmpty ? LT("后台已暂停") : LT("后台已暂停：\(why)")
    }
}
