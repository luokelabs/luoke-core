import AppKit
import CryptoKit
import Foundation
import SwiftUI

/// 检查更新（10-19：没有升级的菜单项，测试者拿到 beta1 以后换版本只能自己去下 DMG，容易卡住）。
/// 按这份主控自己的渠道查：内部版去 luoke-internal-builds 查 internal-*，beta 去 luoke-releases 查 beta*；本机版、开发版不查（"由开发者换装"）。
/// 有更新就给版本号和更新说明的链接；点"升级"：按那一版的发布清单下主控的 DMG → 核大小和 sha256 → 只读挂载 →
/// 核 .app 的签名（我们的 Team ID）和 DMG 的公证票据 → 打开它，走现有的原地升级（旧版进 previous.noindex，数据和模型保留）。
/// 新主控起来后卸下这次挂载、删掉下载的 DMG。全在后台线程做，界面只显示进度（不卡主线程，10-19 升级页的教训）。
enum Updater {
    // 内部版单独一个仓库（10-28，luoke-core#36）：外部的人从 luoke-releases 的发布列表里容易装错内部版，装了就一直跟内部版渠道
    static var repo: String { channel == .internalBuild ? "luokelabs/luoke-internal-builds" : "luokelabs/luoke-releases" }
    static let teamID = "NJQ5W3T9K5"
    /// 测试用的更新源只在开发时认：正式版认了的话，换个源就能递一个旧的或实验室的安装包
    static var testAPI: String? { AppInfo.devEnvironment("LUOKE_UPDATE_API") }
    static let perPage = 100
    static func api(page: Int) -> String { testAPI ?? "https://api.github.com/repos/\(repo)/releases?per_page=\(perPage)&page=\(page)" }
    // GitLab 镜像（10-29，luoke-core#39）：luoke-releases 每次发布同步到 gitlab.com 的同名仓库，文件同名同 sha256。
    // 只有 beta 和正式版有镜像；连不上 GitHub 时去那边查、那边下。内部版只在 GitHub
    static let mirrorProject = "https://gitlab.com/api/v4/projects/luokelabs%2Fluoke-releases"
    static var testMirrorAPI: String? { AppInfo.devEnvironment("LUOKE_UPDATE_MIRROR_API") }
    static var hasMirror: Bool { channel == .beta }
    static func mirrorAPI(page: Int) -> String { testMirrorAPI ?? "\(mirrorProject)/releases?per_page=\(perPage)&page=\(page)" }
    /// 镜像上某一版的某个文件（软件包库的地址，和 luoke-releases 的同步脚本一致）
    static func mirrorFile(_ tag: String, _ name: String) -> URL? {
        URL(string: "\(mirrorProject)/packages/generic/luoke-releases/\(tag)/\(name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? name)")
    }
    static var dir: URL { AppInfo.envDir.appendingPathComponent("downloads/update", isDirectory: true) }
    static var mountFile: URL { AppInfo.envDir.appendingPathComponent("run/update-mount.json") }
    static let autoKey = "autoCheckUpdates"
    static let lastKey = "lastUpdateCheck"

    enum Channel { case internalBuild, beta, local, none }

    static var myRelease: String { Manifests.release()?["release"] as? String ?? "" }
    static var myBuiltAt: Double { (Manifests.release()?["built_at"] as? NSNumber)?.doubleValue ?? 0 }

    static var channel: Channel {
        let r = myRelease
        if r.hasPrefix("internal-") { return .internalBuild }
        if r.hasPrefix("beta") { return .beta }
        if r.hasPrefix("local-") { return .local }
        return .none
    }

    static func matches(_ tag: String) -> Bool {
        switch channel {
        case .internalBuild: return tag.range(of: #"^internal-\d{4}(-\d+)?$"#, options: .regularExpression) != nil
        // beta1、beta1.1（beta 分支上修问题出的小版本）都认（10-26：原来只认 beta1 这种，装了 beta1 的人看不到 beta1.1）
        case .beta: return tag.range(of: #"^beta\d+(\.\d+)?$"#, options: .regularExpression) != nil
        default: return false
        }
    }

    /// notes：GitHub 发布页的正文（markdown），窗口里只列「## 更新说明」这一节
    /// mirrored：这一版是从 GitLab 镜像查到的（GitHub 连不上），下载时先试镜像的地址
    /// localApp：这一版在用户打开的安装盘上（MountedUpgrade），不用下载，从这份换
    struct Found {
        let tag: String; let page: String; let manifest: [String: Any]; var notes: String = ""; var mirrored = false
        var localApp: URL? = nil
        var builtAt: Double { (manifest["built_at"] as? NSNumber)?.doubleValue ?? 0 }
        var hubSize: Int64? {
            let hub = (manifest["items"] as? [String: Any])?["hub"] as? [String: Any]
            return ((hub?["files"] as? [[String: Any]])?.first?["size"] as? NSNumber)?.int64Value
        }
    }

    enum Failure: Error, LocalizedError {
        case notFound(String), unreachable(String), unverified(String), other(String)
        case keep(String)      // 只在内部用：没装上，但下好的安装包留着（换包脚本没起来、授权取消了）
        case needsMacOS(tag: String, macOS: String)     // 最新一版要的系统比这台 Mac 新：不下载、不换包（换上以后系统拒开，螺壳没机会说明）
        var errorDescription: String? {
            switch self {
            case .needsMacOS(let tag, let v): return LT("\(tag) 需要 macOS \(v) 或更新，这台 Mac 是 macOS \(Updater.thisMacOS)")
            case .notFound(let s): return LT("服务器上找不到 \(s)（这个版本可能还没发布完，或者地址失效了）")
            case .unreachable(let s): return LT("更新服务器没有答复（\(s.trimmingCharacters(in: CharacterSet(charactersIn: "。.")))）")
            case .unverified(let s): return LT("下下来了但核对不过：\(s)。没有装，原来的螺壳不动")
            case .other(let s), .keep(let s): return s
            }
        }
    }

    // ---- 网络 ----------------------------------------------------------------------------------------
    private static func get(_ url: URL, timeout: TimeInterval = 30) throws -> Data {
        var req = URLRequest(url: url, timeoutInterval: timeout)
        req.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        req.setValue("luoke-core-updater", forHTTPHeaderField: "User-Agent")     // 只带取更新必需的：不带机器、版本以外的东西
        let sem = DispatchSemaphore(value: 0)
        var out: Result<Data, Error> = .failure(Failure.other(LT("没有答复")))
        URLSession.shared.dataTask(with: req) { data, resp, err in
            if let err { out = .failure(Failure.unreachable(err.localizedDescription)) }
            else if let h = resp as? HTTPURLResponse, h.statusCode == 404 || h.statusCode == 410 { out = .failure(Failure.notFound(url.lastPathComponent)) }
            else if let h = resp as? HTTPURLResponse, !(200..<300).contains(h.statusCode) { out = .failure(Failure.unreachable("HTTP \(h.statusCode)")) }
            else { out = .success(data ?? Data()) }
            sem.signal()
        }.resume()
        sem.wait()
        return try out.get()
    }

    /// 发布列表，GitHub 的样子（tag_name、published_at、body、html_url、assets[].browser_download_url）；镜像的换成这个样子
    private static func releases(mirror: Bool) throws -> [[String: Any]] {
        // 翻页，直到这一页里有这个渠道的版本（10-28：原来只看最新 40 条，内部版一天两版，三周后最近的 beta 就掉出第一页）
        var list: [[String: Any]] = []
        for page in 1...10 {
            let data = try get(URL(string: mirror ? mirrorAPI(page: page) : api(page: page))!, timeout: 15)
            guard let raw = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]] else { throw Failure.other(LT("更新服务器的答复看不懂")) }
            let batch = mirror ? raw.map(fromMirror) : raw
            list += batch
            if (mirror ? testMirrorAPI : testAPI) != nil || batch.count < perPage || list.contains(where: { matches($0["tag_name"] as? String ?? "") }) { break }
        }
        return list
    }

    static func fromMirror(_ r: [String: Any]) -> [String: Any] {
        let links = ((r["assets"] as? [String: Any])?["links"] as? [[String: Any]]) ?? []
        return ["tag_name": r["tag_name"] ?? "", "published_at": r["released_at"] ?? "", "body": r["description"] ?? "",
                "html_url": (r["_links"] as? [String: Any])?["self"] ?? "",
                "assets": links.map { ["name": $0["name"] ?? "", "browser_download_url": $0["direct_asset_url"] ?? $0["url"] ?? ""] }]
    }

    /// 这个渠道里比自己新的最新一版；没有就 nil。会阻塞（网络），别在主线程上调。
    static func check() throws -> Found? {
        guard channel == .internalBuild || channel == .beta else { return nil }
        var list: [[String: Any]], mirrored = false
        do { list = try releases(mirror: false) }
        catch {
            guard hasMirror, let l = try? releases(mirror: true) else { throw error }
            list = l; mirrored = true
        }
        let cands = list.filter { ($0["draft"] as? Bool) != true && matches($0["tag_name"] as? String ?? "") }
            .sorted { ($0["published_at"] as? String ?? "") > ($1["published_at"] as? String ?? "") }
        for r in cands.prefix(5) {
            guard let tag = r["tag_name"] as? String, tag != myRelease,
                  let assets = r["assets"] as? [[String: Any]],
                  let rel = assets.first(where: { ($0["name"] as? String) == "release.json" }),
                  let u = rel["browser_download_url"] as? String, let url = URL(string: u) else { continue }
            // GitHub 的列表查得到、文件下不来（国内常见：api.github.com 通，下载走的域名不通）：release.json 从镜像取
            var fromMirror = mirrored
            var data: Data?, failure: Error?
            do { data = try get(url) } catch { failure = error }
            if data == nil, !mirrored, hasMirror, let mu = mirrorFile(tag, "release.json") { data = try? get(mu); fromMirror = data != nil }
            // 最新一版的清单取不到或看不懂：报出来让用户稍后再试，不退到次新的一版（11-04：退了的话升完还得再升一次）
            guard let d = data else { throw failure ?? Failure.notFound("release.json") }
            guard let m = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else { throw Failure.other(LT("\(tag) 的发布清单看不懂")) }
            if ((m["built_at"] as? NSNumber)?.doubleValue ?? 0) > myBuiltAt {
                if let need = requiredMacOS(m), !Manifests.macOSSatisfies(need) { throw Failure.needsMacOS(tag: tag, macOS: need) }
                return Found(tag: tag, page: r["html_url"] as? String ?? "https://github.com/\(repo)/releases/tag/\(tag)", manifest: m,
                             notes: r["body"] as? String ?? "", mirrored: fromMirror)
            }
            return nil            // 最新的一版不比自己新：不往更旧的找
        }
        return nil
    }

    /// 这一版要的最低 macOS：清单里螺壳本身（hub）和引擎包（engine）的 min_macos 取高的。引擎跟着螺壳一起换，
    /// 它要的系统不够，升上去也用不了。都没写就 nil（不拦）
    static func requiredMacOS(_ manifest: [String: Any]) -> String? {
        let items = manifest["items"] as? [String: Any] ?? [:]
        let vs = ["hub", "engine"].compactMap { ((items[$0] as? [String: Any])?["min_macos"] as? String).flatMap { $0.isEmpty ? nil : $0 } }
        let num = { (s: String) in s.split(separator: ".").map { Int($0) ?? 0 } }
        return vs.max { num($0).lexicographicallyPrecedes(num($1)) }
    }

    static var thisMacOS: String {
        let v = ProcessInfo.processInfo.operatingSystemVersion
        return v.patchVersion > 0 ? "\(v.majorVersion).\(v.minorVersion).\(v.patchVersion)" : "\(v.majorVersion).\(v.minorVersion)"
    }

    /// 某一版发布页的「更新说明」（升级页用，brand #15：和检查更新窗口用同一份）。会阻塞（网络），连不上就空
    static func notes(for tag: String) -> String {
        if let url = URL(string: "https://api.github.com/repos/\(repo)/releases/tags/\(tag)"), let data = try? get(url, timeout: 15),
           let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            return userNotes(o["body"] as? String ?? "")
        }
        guard hasMirror, let url = URL(string: "\(mirrorProject)/releases/\(tag)"), let data = try? get(url, timeout: 15),
              let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return "" }
        return userNotes(o["description"] as? String ?? "")
    }

    /// 发布正文里给用户看的那一节（「## 更新说明」到下一个二级标题）；没有这一节就整篇
    static func userNotes(_ body: String) -> String {
        let lines = body.components(separatedBy: "\n")
        guard let i = lines.firstIndex(where: { $0.trimmingCharacters(in: .whitespaces) == "## 更新说明" }) else { return body }
        let rest = lines[(i + 1)...]
        let end = rest.firstIndex(where: { $0.hasPrefix("## ") }) ?? rest.endIndex
        return rest[..<end].joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    // ---- 下载、核对、交给新主控 --------------------------------------------------------------------------
    /// progress(已下, 总共)
    static func download(_ f: Found, progress: @escaping (Int64, Int64) -> Void) throws -> URL {
        guard let hub = (f.manifest["items"] as? [String: Any])?["hub"] as? [String: Any],
              let file = (hub["files"] as? [[String: Any]])?.first, let name = file["path"] as? String,
              let sha = file["sha256"] as? String, let size = (file["size"] as? NSNumber)?.int64Value,
              let bases = hub["urls"] as? [String], !bases.isEmpty else { throw Failure.other(LT("这一版的发布清单里没有螺壳的安装包")) }
        // 地址按清单的顺序试（GitHub、GitLab 镜像），一个不通或下坏了换下一个；查更新时就走了镜像的，镜像先试
        let path = name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? name
        var urls = bases.compactMap { URL(string: $0.replacingOccurrences(of: "{path}", with: path)) }
        if f.mirrored { urls = urls.filter { $0.host == "gitlab.com" } + urls.filter { $0.host != "gitlab.com" } }
        guard !urls.isEmpty else { throw Failure.other(LT("下载地址不对")) }
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let dest = dir.appendingPathComponent("\(f.tag)-\(name)")
        // 上次下好了、只是没换成（授权取消等）：哈希对得上就直接用，不重下
        if let old = try? Data(contentsOf: dest), Int64(old.count) == size,
           SHA256.hash(data: old).map({ String(format: "%02x", $0) }).joined() == sha {
            progress(size, size)
            return dest
        }
        var failure: Error = Failure.other(LT("没有答复"))
        for url in urls {
            progress(0, size)
            do {
                let data = try FileDownload.fetch(url, timeout: 600) { done in progress(done, size) }
                guard Int64(data.count) == size else { throw Failure.unverified(LT("安装包大小不对，可能下载时断了")) }
                let got = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
                guard got == sha else { throw Failure.unverified(LT("安装包不完整，可能下载时断了")) }
                try data.write(to: dest, options: .atomic)
                return dest
            } catch { failure = error }
        }
        throw failure
    }

    /// 核安装包（DMG）是我们签的、公证过：苹果的证书链、我们的 Team ID、notarized。只用系统自带的 codesign：
    /// /usr/bin/xcrun 在没装命令行工具的 Mac 上是个壳，调它会失败，还会弹「安装命令行开发者工具」的框。
    /// 不加 --check-notarization 时不上网，只认钉在包上的票据和系统已经验过的票据。-R 的值以 = 开头才当要求文本
    static let notarizationCheck = (tool: "/usr/bin/codesign", arguments: { (path: String) -> [String] in
        ["--verify", "--strict", "-R=anchor apple generic and certificate leaf[subject.OU] = \"\(teamID)\" and notarized", path]
    })

    @discardableResult
    private static func run(_ cmd: String, _ args: [String]) -> (Int32, String) {
        // 升级这条路照旧算螺壳（Spawn.swift）：只跑写死的 hdiutil、codesign，换包要螺壳的身份，出错了用户就收不到修复
        let p = Spawn.process(cmd, args, access: .luoke)
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        guard (try? p.run()) != nil else { return (-1, "") }
        let out = String(decoding: pipe.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
        p.waitUntilExit()
        return (p.terminationStatus, out)
    }

    /// 挂载、核签名和公证、把新版拷到暂存处、卸掉 DMG、起换包脚本，然后主控自己退出，脚本换好包再打开新版（ADR 0012）。
    /// 不再打开 DMG 里的安装器：同一个 bundle id 再起一个实例，旧的会作为它的父进程挂在程序坞上（10-24）。
    /// verified：核对都过了、脚本起来了，接下来主控退出
    /// confirm：要输管理员密码时，下载完再问用户一次，密码框才紧跟他的点击。false 就不装
    static func install(dmg: URL, to tag: String, notarized: Bool = true, verified: @escaping () -> Void,
                        confirm: @escaping () -> Bool = { true }) throws {
        do {
            try installChecked(dmg: dmg, to: tag, notarized: notarized, verified: verified, confirm: confirm)
        } catch Failure.keep(let why) {
            throw Failure.other(why)
        } catch {
            try? FileManager.default.removeItem(at: dmg)      // 核对不过、挂不上的安装包不留在 downloads/update/（下次重新下）
            throw error
        }
    }

    /// 用户打开的安装盘上的那一份（MountedUpgrade）：不下载、不挂载。盘是用户挂的，提示以后可能被推出、换成别的盘、被改，
    /// 所以换上去的那一份（暂存处拷好的）按盘上那份的标准再核一遍：公证和我们的 Team（notarizationCheck）、bundle id、
    /// 发布清单就是页面上那一版且比现在新（MountedUpgrade.stagedProblem）。对不上就不换。不卸盘；失败时只删暂存的那份
    static func install(localApp app: URL, to tag: String, verified: @escaping () -> Void,
                        confirm: @escaping () -> Bool = { true }) throws {
        guard FileManager.default.fileExists(atPath: app.path) else { throw Failure.other(LT("安装盘已经推出了，没有换。重新打开安装盘再试")) }
        let bid = Bundle.main.bundleIdentifier ?? "ai.luoke.core"
        let mine = myBuiltAt
        do {
            guard run(notarizationCheck.tool, notarizationCheck.arguments(app.path)).0 == 0 else { throw Failure.unverified(LT("安装盘里的螺壳没通过苹果的安全检查")) }
            try installApp(app, to: tag, notarized: true, detach: {}, verified: verified, confirm: confirm, started: {}, recheck: { staged in
                if let why = MountedUpgrade.stagedProblem(staged, bundleID: bid, builtAt: mine, tag: tag) { return why }
                return run(notarizationCheck.tool, notarizationCheck.arguments(staged.path)).0 == 0 ? nil : LT("拷过来的螺壳没通过苹果的安全检查，没有换")
            })
        } catch Failure.keep(let why) {
            throw Failure.other(why)
        }
    }

    /// notarized = false 只给开发版的测试入口（--upgrade-from-dmg）：不核公证和团队签名
    private static func installChecked(dmg: URL, to tag: String, notarized: Bool, verified: @escaping () -> Void,
                                       confirm: () -> Bool) throws {
        guard !notarized || run(notarizationCheck.tool, notarizationCheck.arguments(dmg.path)).0 == 0 else { throw Failure.unverified(LT("安装包没通过苹果的安全检查")) }
        let (rc, out) = run("/usr/bin/hdiutil", ["attach", "-nobrowse", "-readonly", "-plist", dmg.path])
        guard rc == 0, let plist = try? PropertyListSerialization.propertyList(from: Data(out.utf8), format: nil) as? [String: Any],
              let mount = ((plist["system-entities"] as? [[String: Any]]) ?? []).compactMap({ $0["mount-point"] as? String }).first
        else { throw Failure.other(LT("安装包挂载不上")) }
        // 改名（10-23）：internal-1026 起安装包里叫「螺壳.app」，之前叫「螺壳主控.app」；两个都认
        let app = [AppInfo.appName, AppInfo.legacyName, "螺壳", "螺壳主控"].map { URL(fileURLWithPath: mount).appendingPathComponent("\($0).app") }
            .first { FileManager.default.fileExists(atPath: $0.path) } ?? URL(fileURLWithPath: mount).appendingPathComponent("螺壳.app")
        try installApp(app, to: tag, notarized: notarized, detach: { run("/usr/bin/hdiutil", ["detach", "-quiet", mount]) },
                       verified: verified, confirm: confirm, started: { try? FileManager.default.removeItem(at: dmg) })
    }

    /// 两条路（下载的安装包、用户打开的安装盘）共用的后半段：核 .app 签名和团队 → 拷到暂存处再核 → detach（安装包用完了）→
    /// 起换包脚本 → started（删下载的安装包）→ 停记忆进程、退出
    /// recheck：对暂存的那份再核（安装盘那条路），返回不换的原因
    private static func installApp(_ app: URL, to tag: String, notarized: Bool, detach: () -> Void, verified: @escaping () -> Void,
                                   confirm: () -> Bool, started: () -> Void, recheck: (URL) -> String? = { _ in nil }) throws {
        let (vrc, _) = run("/usr/bin/codesign", ["--verify", "--deep", "--strict", app.path])
        let info = run("/usr/bin/codesign", ["-dv", app.path]).1
        guard vrc == 0, !notarized || info.contains("TeamIdentifier=\(teamID)") else {
            detach()
            throw Failure.unverified(LT("安装包里的螺壳不是螺壳实验室签的"))
        }
        // 拷到暂存处再核一次（拷坏了不换），然后 DMG 就用完了：卸下、删掉
        let staged = Installer.stagingDir.appendingPathComponent("\(AppInfo.appName).app")
        let copied = AppPlacement.copy(app, to: staged, register: false)
            && run("/usr/bin/codesign", ["--verify", "--deep", "--strict", staged.path]).0 == 0
        detach()
        guard copied else {
            try? FileManager.default.removeItem(at: staged)
            throw Failure.other(LT("没能把新版准备好（拷贝或核对签名没过），原来的螺壳没动"))
        }
        if let why = recheck(staged) {
            try? FileManager.default.removeItem(at: staged)
            throw Failure.unverified(why)
        }
        if Installer.targetTaken { try? FileManager.default.removeItem(at: staged); throw Failure.other(Installer.takenMessage) }
        Installer.writeUpgrade(from: myRelease, to: tag)
        verified()        // 卡片到「交给新版」这一步；授权取消、脚本没起来，失败就写在这一步上
        guard !Installer.needsAdmin || confirm() else {
            try? FileManager.default.removeItem(at: Installer.upgradeFile)
            try? FileManager.default.removeItem(at: staged)
            throw Failure.keep(LT("这次没有升级"))      // 安装包留着：「重试」不用整个重下
        }
        if let why = Swap.start(current: Installer.installed ?? Bundle.main.bundleURL, staged: staged, target: Installer.target,
                                waitPID: ProcessInfo.processInfo.processIdentifier, admin: Installer.needsAdmin) {
            try? FileManager.default.removeItem(at: Installer.upgradeFile)
            try? FileManager.default.removeItem(at: staged)
            throw Failure.keep(why)      // 安装包留着：「重试」不用整个重下
        }
        started()
        // 脚本在等我们退出：停记忆进程，退出（applicationWillTerminate 停主控进程和引擎）。新版起来显示升级卡片
        Memory.stopAll(hubApp: Bundle.main.bundleURL)
        DispatchQueue.main.async { NSApp.terminate(nil) }
    }

    /// update-mount.json 里记的挂载（旧版写的是单个对象，也认）
    static func mountRecords() -> [[String: String]] {
        guard let d = FileManager.default.contents(atPath: mountFile.path), let o = try? JSONSerialization.jsonObject(with: d) else { return [] }
        if let list = o as? [[String: String]] { return list }
        if let one = o as? [String: String] { return [one] }
        return []
    }

    /// 现在挂着的、镜像文件在 downloads/update/ 里的卷（记录丢了的也找得到）
    private static func mountsFromUpdateDir() -> [String] {
        let (rc, out) = run("/usr/bin/hdiutil", ["info", "-plist"])
        guard rc == 0, let plist = try? PropertyListSerialization.propertyList(from: Data(out.utf8), format: nil) as? [String: Any] else { return [] }
        let prefix = dir.standardizedFileURL.resolvingSymlinksInPath().path + "/"
        return ((plist["images"] as? [[String: Any]]) ?? []).filter {
            URL(fileURLWithPath: $0["image-path"] as? String ?? "").standardizedFileURL.resolvingSymlinksInPath().path.hasPrefix(prefix)
        }.flatMap { (($0["system-entities"] as? [[String: Any]]) ?? []).compactMap { $0["mount-point"] as? String } }
    }

    /// 主控启动时调一次（不管首次设置走没走完，luoke-core#28）：卸下"检查更新"升级时挂的安装包、删掉 downloads/update/ 里下载的 DMG。
    /// 记录里的和记录丢了、但镜像在 downloads/update/ 里的挂载都卸。
    /// 先等 DMG 里那份安装器真退出了（再多等 2 秒，让 LaunchServices 和程序坞收到退出），再注销、卸下：10-23 升到
    /// internal-1023 后程序坞里留了一个"后台运行"的死图标——安装器还没退完，它所在的卷就被卸了，程序坞没收到它退出。
    /// 卸不下（还有东西开着）就隔几秒再试，不用 -force。在后台线程做，不挡启动。
    static func cleanupAfterUpgrade() {
        let records = mountRecords()
        try? FileManager.default.removeItem(at: mountFile)
        DispatchQueue.global(qos: .utility).async {
            var mounts: [String] = []
            for m in records.compactMap({ $0["mount"] }) + mountsFromUpdateDir() where !mounts.contains(m) { mounts.append(m) }
            for m in mounts where FileManager.default.fileExists(atPath: m) {
                let onVolume = { NSRunningApplication.runningApplications(withBundleIdentifier: Bundle.main.bundleIdentifier ?? "ai.luoke.core")
                    .contains { !$0.isTerminated && ($0.bundleURL?.standardizedFileURL.path ?? "").hasPrefix(m + "/") } }
                for _ in 0..<120 where onVolume() { Thread.sleep(forTimeInterval: 0.5) }      // 最多等 1 分钟
                Thread.sleep(forTimeInterval: 2)
                for name in ["螺壳.app", "螺壳主控.app"] { AppPlacement.unregister(URL(fileURLWithPath: m).appendingPathComponent(name)) }
                for _ in 0..<5 where FileManager.default.fileExists(atPath: m) {
                    if run("/usr/bin/hdiutil", ["detach", "-quiet", m]).0 == 0 { break }
                    Thread.sleep(forTimeInterval: 5)
                }
            }
            // 下载的安装包用完就没用了：记录里的和 downloads/update/ 里剩下的 DMG 都删（这时不会有正在下的：下载只在检查更新窗口里进行）
            for f in records.compactMap({ $0["dmg"] }) { try? FileManager.default.removeItem(atPath: f) }
            for f in (try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil)) ?? [] where f.pathExtension == "dmg" {
                try? FileManager.default.removeItem(at: f)
            }
        }
    }

    // ---- 每天一次的自动检查（只提示，不自动装）---------------------------------------------------------
    static var autoEnabled: Bool {
        get { UserDefaults.standard.object(forKey: autoKey) as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: autoKey) }
    }

    static func autoCheckIfDue(found: @escaping (Found) -> Void) {
        guard autoEnabled, channel == .internalBuild || channel == .beta else { return }
        guard AppInfo.instance == nil || testAPI != nil else { return }     // 开发实例不自己升级：要新的就重打一份（docs/dev-instance.md）
        let last = UserDefaults.standard.double(forKey: lastKey)
        // 内部版一天两版（10:00、21:00，10-24）：每 3 小时查一次；beta 照旧每天一次（luoke-top 10-25 建议）
        let every: Double = channel == .internalBuild ? 3 * 3600 : 24 * 3600
        guard Date().timeIntervalSince1970 - last > every else { return }
        DispatchQueue.global().async {
            // 查成了才记"今天查过"（luoke-top 10-23 核查：之前先记再查，离线那一刻查不成就要等 24 小时）；没查成，下一个钟头再试
            let r: Found?
            do { r = try check() }
            catch Failure.needsMacOS { r = nil }        // 查成了，只是这台 Mac 升不了：不提示，照常记"查过"
            catch { return }
            UserDefaults.standard.set(Date().timeIntervalSince1970, forKey: lastKey)
            if let f = r { DispatchQueue.main.async { found(f) } }
        }
    }

    // ---- 窗口：带主窗口的这一份是主窗口里的一页 --------------------------------------------------------------
    static var window: NSWindow?
    static let hostID = "check-update"
    /// 检查更新开着：主窗口里的那一页，或者自己的窗口
    static var isOpen: Bool { MainWindow.showing(hostID) || window?.isVisible == true }
    /// 开着的那一页（窗口）用的是哪一个 model：每次打开都是新的，只有升级还在跑的那一次会被原样放回来
    private(set) static var current: UpdateModel?
    /// 这一个 model 还开着：离开过、又打开过的，开着的是新的那个，旧的算关了
    static func shows(_ m: UpdateModel) -> Bool { current === m && isOpen }

    /// 「以后再说」「完成」「先用着」：关掉这一页（窗口）
    static func close() {
        MainWindow.dismiss(hostID)
        window?.close()
    }

    /// 安装盘上有新版（MountedUpgrade）：打开检查更新那一页，直接是「有新版本」，点「升级」从盘上那份换。
    /// - 上一次升级还在跑就不接（那一次碰着同一份 staged 和升级标记）；
    /// - 页开着、已经查到线上更新（不比盘上旧）的一版，不拿盘上的换掉它；
    /// - 页开着、正在查：作废那一次查询，它的结果回来不再盖掉这一页；
    /// - 这一版要的 macOS 比这台新：和下载那条路一样，只说明，不给升级。
    static func offer(local c: MountedUpgrade.Candidate) {
        if current?.upgrading == true { return }
        let f = Found(tag: c.tag, page: "", manifest: ["built_at": c.builtAt], localApp: c.app)
        let blocked: String? = c.minMacOS.flatMap { Manifests.macOSSatisfies($0) ? nil : Failure.needsMacOS(tag: c.tag, macOS: $0).localizedDescription + LT("。") }
        let apply = { (m: UpdateModel) in
            m.cancelCheck()
            if let blocked { m.found = nil; m.phase = .info(blocked) } else { m.found = f; m.phase = .found }
        }
        if let m = current, isOpen {
            if let online = m.found, online.localApp == nil, online.builtAt >= c.builtAt { return }
            apply(m)
            if MainWindow.showing(hostID) { MainWindow.show() } else if let w = window { Uninstall.bringFront(w) }
            return
        }
        let m = UpdateModel(found: nil, autoCheck: false)
        apply(m)
        switch MainWindow.present(hostID, title: LT("检查更新"), style: .page, closed: { m.answerUpgrade(false) }, { UpdateView(m: m) }) {
        case .busy: return          // 别的页正忙着（正在卸载、删数据）：不打断，菜单里照常能检查更新
        case .shown: current = m; return
        case .noWindow: break
        }
        current = m
        let w = NSWindow(contentViewController: NSHostingController(rootView: UpdateView(m: m)))
        w.title = LT("检查更新")
        w.styleMask = [.titled, .closable]
        w.setContentSize(NSSize(width: 560, height: 460))
        w.center()
        w.isReleasedWhenClosed = false
        window = w
        AppWindows.track(w)
        Uninstall.bringFront(w)
    }

    /// 卷推出了：页上的「安装盘里有新版本」要是从这个卷来的，收回（关掉这一页）。已经点了「升级」、正在走的不管：
    /// 拷贝会失败，或者拷好的那份已经核过
    static func withdraw(volume: URL) {
        guard let m = current, !m.upgrading, let app = m.found?.localApp, Procs.inside(app.path, volume) else { return }
        m.found = nil
        close()
    }

    /// 每次打开都现查（11-04：原来菜单「有新版本」把自动检查当时找到的那一版直接传进来，之后又发的新版看不到，得连升两次）
    static func show() {
        if MainWindow.showing(hostID) { MainWindow.show(); return }
        if let w = window, w.isVisible { Uninstall.bringFront(w); return }
        // 上一次的升级还在跑（下载、核对时离开了）：把它原样放回来，不另起一次。两次会碰同一个安装包、同一份 staged 和升级标记，
        // 后退出的那次还会删掉先准备好的那次要用的文件
        let running = current.flatMap { $0.upgrading ? $0 : nil }
        let m = running ?? UpdateModel(found: nil, autoCheck: false)
        // 用户离开了这一页（点了侧栏）：和原来关掉窗口一样，等着点「输入密码并升级」的算不升级
        switch MainWindow.present(hostID, title: LT("检查更新"), style: .page, closed: { m.answerUpgrade(false) }, { UpdateView(m: m) }) {
        case .busy: return          // 别的页正忙着（正在卸载、删数据）：没开，主窗口停在那一页
        case .shown:
            current = m
            if running == nil { m.check() }
            return
        case .noWindow: break
        }
        current = m
        if running == nil { m.check() }
        let host = NSHostingController(rootView: UpdateView(m: m))
        let w = NSWindow(contentViewController: host)
        w.title = LT("检查更新")
        w.styleMask = [.titled, .closable]
        w.setContentSize(NSSize(width: 560, height: 460))
        w.center()
        w.isReleasedWhenClosed = false
        window = w
        AppWindows.track(w)
        Uninstall.bringFront(w)
    }
}

/// 带进度的下载（会阻塞，别在主线程上调）
final class FileDownload: NSObject, URLSessionDownloadDelegate {
    private let progress: (Int64) -> Void
    private let sem = DispatchSemaphore(value: 0)
    private var result: Result<Data, Error> = .failure(Updater.Failure.other(LT("没有答复")))

    private init(progress: @escaping (Int64) -> Void) { self.progress = progress }

    static func fetch(_ url: URL, timeout: TimeInterval, progress: @escaping (Int64) -> Void) throws -> Data {
        let d = FileDownload(progress: progress)
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 60
        cfg.timeoutIntervalForResource = timeout
        let session = URLSession(configuration: cfg, delegate: d, delegateQueue: nil)
        session.downloadTask(with: url).resume()
        d.sem.wait()
        session.finishTasksAndInvalidate()
        return try d.result.get()
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didWriteData bytesWritten: Int64,
                    totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) {
        progress(totalBytesWritten)
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
        if let h = downloadTask.response as? HTTPURLResponse, !(200..<300).contains(h.statusCode) {
            result = .failure(h.statusCode == 404 || h.statusCode == 410 ? Updater.Failure.notFound(downloadTask.originalRequest?.url?.lastPathComponent ?? "")
                                                                          : Updater.Failure.unreachable("HTTP \(h.statusCode)"))
        } else if let data = try? Data(contentsOf: location) {      // 临时文件在这个回调返回后就没了：当场读出来
            result = .success(data)
        } else {
            result = .failure(Updater.Failure.other(LT("下载的文件读不出来")))
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        if let error { result = .failure(Updater.Failure.unreachable(error.localizedDescription)) }
        sem.signal()
    }
}

/// 检查更新窗口的状态（luoke-brand 样板 updater-*）
final class UpdateModel: ObservableObject {
    enum Phase: Equatable {
        case checking
        case info(String)           // 本机版、开发版：不查更新
        case latest
        case found
        case working(step: Int)     // 0 下载安装包、1 核对签名和公证、2 交给新版主控升级
        case ready                  // 下载好了，要输密码：等用户点，密码框紧跟这一下
        case offline(String)        // 查更新时连不上
        case checkFailed(String)    // 查更新时别的错
        case unverified(String)     // 安装包核对不过：没有装
        case failed(step: Int, String)
    }


    @Published var phase: Phase = .checking
    @Published var found: Updater.Found?
    @Published var done: Int64 = 0
    @Published var total: Int64 = 0
    /// 已装、有新版本的应用名（螺壳不顺带升级应用，这里提醒去「应用」里升）
    @Published var appsWithUpdates: [String] = []

    init(found: Updater.Found?, autoCheck: Bool = true) {
        self.found = found
        if !FirstRunModel.previewing { appsWithUpdates = AppsWindow.updatable().map(\.name) }
        if found != nil { phase = .found } else if autoCheck { check() }
    }

    var busy: Bool {
        switch phase { case .checking, .working: return true; default: return false }
    }

    func check() {
        switch Updater.channel {
        case .local: phase = .info(LT("这是本机版螺壳（\(Updater.myRelease)），由开发者直接换装，不从网上查更新。")); return
        case .none: phase = .info(LT("这是开发版螺壳，没有发布渠道，不查更新。")); return
        default: break
        }
        runCheck(Updater.check)
    }

    /// 第几次查询：offer、再查一次都会换号，旧的那次回来时号不对就扔掉，不盖掉页上已经换成的内容。只在主线程上读写
    private var checkGen = 0
    func cancelCheck() { checkGen += 1 }

    func runCheck(_ fetch: @escaping () throws -> Updater.Found?) {
        checkGen += 1
        let gen = checkGen
        phase = .checking
        DispatchQueue.global().async {
            let r = Result { try fetch() }
            DispatchQueue.main.async {
                guard gen == self.checkGen else { return }
                switch r {
                case .success(let f?): self.found = f; self.phase = .found
                case .success(nil): self.phase = .latest
                case .failure(let e):
                    if case Updater.Failure.needsMacOS = e { self.phase = .info(e.localizedDescription) }
                    else if case Updater.Failure.unreachable = e { self.phase = .offline(e.localizedDescription) }
                    else { self.phase = .checkFailed(e.localizedDescription) }
                }
            }
        }
    }

    private var answer: ((Bool) -> Void)?
    /// 这一次的升级还在跑：upgrade() 起了后台线程，线程还没退出（下载、核对、等点「输入密码并升级」、交给新版）。
    /// 跑着的时候再打开检查更新，放回来的就是这一次（Updater.show）；同一个 model 也不再起第二次。只在主线程上读写
    var upgrading = false

    /// 后台线程上调，等用户点了「输入密码并升级」。关窗口算不升级
    private func waitForClick() -> Bool {
        let got = DispatchSemaphore(value: 0)
        var yes = false
        DispatchQueue.main.async {
            // 窗口（主窗口里的那一页）已经没了，或者离开以后又打开过、开着的是新的那一次：这一次算不升级
            guard Updater.shows(self) else { got.signal(); return }
            var closed: NSObjectProtocol?
            self.answer = { on in
                if let closed { NotificationCenter.default.removeObserver(closed) }
                self.answer = nil
                yes = on
                if on { self.phase = .working(step: 2) }
                got.signal()
            }
            // 主窗口里的那一页：用户离开时 Updater.show 给的 closed 答 false
            if let window = Updater.window {
                closed = NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: window, queue: .main) { [weak self] _ in
                    self?.answer?(false)
                }
            }
            self.phase = .ready
        }
        got.wait()
        return yes
    }

    func answerUpgrade(_ yes: Bool) { answer?(yes) }

    func upgrade() {
        guard let f = found, !upgrading else { return }
        upgrading = true
        phase = .working(step: 0)
        done = 0
        total = f.hubSize ?? 0
        DispatchQueue.global().async {
            defer { DispatchQueue.main.async { self.upgrading = false } }       // 排在失败时改 phase 的那一下后面
            var step = 0
            do {
                if let app = f.localApp {       // 安装盘上的那一份：不用下载，从核对开始
                    step = 1
                    DispatchQueue.main.async { self.phase = .working(step: 1) }
                    try Updater.install(localApp: app, to: f.tag, verified: {
                        step = 2
                        DispatchQueue.main.async { self.phase = .working(step: 2) }
                    }, confirm: { self.waitForClick() })
                    return
                }
                let dmg = try Updater.download(f) { d, t in DispatchQueue.main.async { self.done = d; self.total = t } }
                step = 1
                DispatchQueue.main.async { self.phase = .working(step: 1) }
                try Updater.install(dmg: dmg, to: f.tag, verified: {
                    step = 2
                    DispatchQueue.main.async { self.phase = .working(step: 2) }
                }, confirm: { self.waitForClick() })
            } catch {
                let msg = error.localizedDescription
                DispatchQueue.main.async {
                    if case Updater.Failure.unverified(let why) = error { self.phase = .unverified(why) }
                    else { self.phase = .failed(step: step, msg) }
                }
            }
        }
    }
}

struct UpdateView: View {
    @ObservedObject var m: UpdateModel
    @Environment(\.lkHost) private var host

    /// 一屏，不要左栏（10-23：自己跑完的流程不用分步导航，和设置页同一个思路）
    var body: some View {
        UpgradeCard(title: Self.title(m, inPage: host == .page), sub: subtitle) { content } footer: { footer }
    }

    // MARK: 标题

    /// 这一屏的标题：现在是什么状态。inPage：画在主窗口的一页里，页标题「检查更新」主窗口已经画了，
    /// 不查更新的那一版（本机版、开发版）不再写一遍，直接从下面那句说明开始
    static func title(_ m: UpdateModel, inPage: Bool) -> String {
        switch m.phase {
        case .checking: return LT("正在查有没有更新")
        case .info: return inPage ? "" : LT("检查更新")
        case .latest: return m.appsWithUpdates.isEmpty ? LT("已经是最新的") : LT("螺壳已经是最新的")
        case .found: return m.found?.localApp != nil ? LT("安装盘里有新版本：\(m.found?.tag ?? "")") : LT("有新版本：\(m.found?.tag ?? "")")
        case .ready: return LT("\(m.found?.tag ?? LT("新版"))已经下载好了")
        case .working(let s): return s == 0 ? LT("正在下载 \(m.found?.tag ?? "")") : (s == 1 ? LT("正在核对安装包") : LT("正在升级到 \(m.found?.tag ?? "")"))
        case .offline: return LT("连不上更新服务器")
        case .checkFailed: return LT("没查成")
        case .unverified: return LT("安装包核对不过")
        case .failed: return UpgradeSteps.failedTitle
        }
    }

    private var subtitle: String {
        switch m.phase {
        case .checking: return ""
        case .info: return ""
        case .latest: return ""
        case .found:
            return m.found?.localApp != nil ? "" : m.found?.hubSize.map { LT("约 \(Diagnostics.humanSize($0))") } ?? ""
        case .working, .ready: return ""
        case .offline: return ""
        case .checkFailed: return ""
        case .unverified: return ""
        case .failed: return ""
        }
    }

    // MARK: 正文

    /// 安装盘上有新版时，「有新版本」那一页上说的
    static var localNote: String { LT("这一版在你刚打开的安装盘里。点「升级」就行，不用拖进「应用程序」，也不用先退出：螺壳开着时访达不让替换它（会说「正在使用」）。螺壳会先退出，换好新版后自己重新打开。") }

    @ViewBuilder private var content: some View {
        switch m.phase {
        case .info(let text):
            Text(text).font(.system(size: 14)).foregroundStyle(Color.lkMuted).fixedSize(horizontal: false, vertical: true)
            appsNote.padding(.top, 12)
        case .found:
            if m.found?.localApp != nil {
                LKNote(icon: "hard-drive", text: Self.localNote)
            } else {
                notes
            }
            LKNote(icon: "shield-check", text: LT("螺壳里带的应用跟着一起升级，数据都保留。输入法在「应用」里单独升级。"))
                .padding(.top, 12)
        case .ready:
            LKNote(icon: "lock", text: LT("把新版放进「应用程序」要这台 Mac 的管理员密码。")).padding(.top, 12)
        case .working(let s):
            UpgradeProgress(current: s, line: s == 0 ? (m.total > 0 ? "\(Diagnostics.humanSize(m.done)) / \(Diagnostics.humanSize(m.total))" : LT("开始下载")) : (s == 1 ? LT("正在核对…") : LT("螺壳会先退出，换好新版后自己重新打开，大约一分钟。")),
                            fraction: s == 0 && m.total > 0 ? Double(m.done) / Double(m.total) : nil)
        case .offline(let why):
            LKNote(icon: "wifi-off", text: why + LT("。"), kind: .danger)
        case .checkFailed(let why):
            LKNote(icon: "triangle-alert", text: why, kind: .danger)
        case .unverified(let why):
            LKNote(icon: "triangle-alert", text: LT("\(why)。重试，还不行就在「设置 › 关于」里导出诊断信息发给我们。"), kind: .danger)
        case .failed(let step, let why):
            UpgradeProgress(current: step, failed: why)
        case .latest:
            appsNote
        case .checking:
            EmptyView()
        }
    }

    /// 螺壳是最新的，但已装的应用有新版本（螺壳不再顺带升级应用）：在这里也提一句，免得以为全都升好了
    @ViewBuilder private var appsNote: some View {
        if !m.appsWithUpdates.isEmpty {
            LKNote(icon: "circle-arrow-up", text: m.appsWithUpdates.map { LT(LTText(stringLiteral: $0)) }.joined(separator: LT("、")) + LT(" 有新版本，在「应用」里升级。"), kind: .warning)
        }
    }

    /// 这一版有什么不同：发布正文的「更新说明」一节，直接列在窗口里（不跳网页）
    @ViewBuilder private var notes: some View {
        LKReleaseNotes(text: Updater.userNotes(m.found?.notes ?? ""))
    }

    // MARK: 底栏：左边自动检查开关，右边按钮

    private var inUpgrade: Bool {
        switch m.phase { case .working, .ready, .failed: return true; default: return false }
    }

    @ViewBuilder private var footer: some View {
        // 升级卡片（下载起到出错）和安装器、新版那两段长得一样：都不放自动检查开关
        if !inUpgrade {
            Toggle("", isOn: Binding(get: { Updater.autoEnabled }, set: { Updater.autoEnabled = $0 }))
                .toggleStyle(.switch).controlSize(.mini).tint(.lkPrimary).labelsHidden()
            Text(LT("每天自动检查")).font(.system(size: 12)).foregroundStyle(Color.lkMuted).lineLimit(1).fixedSize()
        }
        Spacer()
        switch m.phase {
        case .found:
            Button(LT("以后再说")) { Updater.close() }.buttonStyle(LKSecondaryButton(ghost: true))
            let tag = m.found?.tag ?? ""
            Button(tag.count <= 8 ? LT("升级到 \(tag)") : LT("升级")) { m.upgrade() }.buttonStyle(LKPrimaryButton())
        case .ready:
            Button(LT("以后再说")) { m.answerUpgrade(false) }.buttonStyle(LKSecondaryButton(ghost: true))
            Button(LT("输入密码并升级")) { m.answerUpgrade(true) }.buttonStyle(LKPrimaryButton())
        case .working:
            Button(LT("升级中")) {}.buttonStyle(LKPrimaryButton()).disabled(true)
        case .checking:
            Button(LT("完成")) {}.buttonStyle(LKPrimaryButton()).disabled(true)
        case .offline, .checkFailed:
            // 主窗口里的一页没有「返回」、也没有关窗口的红点：自己给一个走的按钮
            if host == .page { Button(LT("以后再说")) { Updater.close() }.buttonStyle(LKSecondaryButton(ghost: true)) }
            Button { m.check() } label: { LKLabel(LT("重试"), icon: "rotate-cw") }.buttonStyle(LKPrimaryButton())
        case .unverified:
            if host == .page { Button(LT("先用着")) { Updater.close() }.buttonStyle(LKSecondaryButton(ghost: true)) }
            Button { m.upgrade() } label: { LKLabel(LT("重试"), icon: "rotate-cw") }.buttonStyle(LKPrimaryButton())
        case .failed:
            Button(LT("先用着")) { Updater.close() }.buttonStyle(LKSecondaryButton(ghost: true))
            Button { m.upgrade() } label: { LKLabel(LT("重试"), icon: "rotate-cw") }.buttonStyle(LKPrimaryButton())
        case .latest, .info:
            if m.appsWithUpdates.isEmpty {
                Button(LT("完成")) { Updater.close() }.buttonStyle(LKPrimaryButton())
            } else {
                Button(LT("完成")) { Updater.close() }.buttonStyle(LKSecondaryButton(ghost: true))
                Button(LT("去升级应用")) { Updater.close(); AppsWindow.show() }.buttonStyle(LKPrimaryButton())
            }
        }
    }
}
