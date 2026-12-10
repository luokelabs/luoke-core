import AppKit
import Foundation

/// 安装盘里的新版：螺壳开着时把新版拖进「应用程序」、选「替换」，访达报「正在使用」、换不了，
/// 要先从菜单栏退出（螺壳本体、主控的 Python、引擎都从包里跑着，访达不替换开着的 .app；这是访达的规矩，拦不到那一下）。
/// 所以：用户打开一张装着更新版螺壳的安装盘（DMG）时，开着的螺壳自己接上——打开「检查更新」那一页，写明这一版就在安装盘里，
/// 点「升级」走和检查更新同一条路（核签名和公证 → 拷到暂存处再核 → 换包脚本 → 退出 → 新版打开），不用拖，也不用先退出。
/// - 只在用户打开安装盘之后出现；要管理员密码的照旧等用户点「输入密码并升级」才弹授权框，后台不弹任何授权框。
/// - 这里只看文件（bundle id、发布清单的 built_at），不运行盘上的程序；签名、公证点了「升级」以后再核（Updater.install(localApp:)）。
/// - 检查更新自己挂的安装包（-nobrowse）在升级进行中挂上，那时不接。
enum MountedUpgrade {
    struct Candidate: Equatable {
        let app: URL
        let tag: String
        let builtAt: Double
        /// 这一版要的最低 macOS（清单里 hub、engine 的 min_macos 取高的，和下载那条路同一个规则）；没写就 nil
        var minMacOS: String? = nil
    }

    /// 一份 .app 自己说它是什么：Info.plist 的 bundle id、发布清单（release.json）。读不到的字段是 nil
    static func describe(_ app: URL) -> (bundleID: String?, manifest: [String: Any]?) {
        let fm = FileManager.default
        let plist = fm.contents(atPath: app.appendingPathComponent("Contents/Info.plist").path)
            .flatMap { try? PropertyListSerialization.propertyList(from: $0, format: nil) as? [String: Any] }
        return (plist?["CFBundleIdentifier"] as? String, Manifests.json(app.appendingPathComponent("Contents/Resources/release.json").path))
    }

    /// 盘上螺壳可能叫的名字（改名前叫「螺壳主控」，和 Updater 认的一样）
    static var names: [String] {
        var out: [String] = []
        for n in [AppInfo.appName, AppInfo.legacyName, "螺壳", "螺壳主控"] where !out.contains(n) { out.append(n) }
        return out
    }

    /// 卷的根上有没有比现在这份新的螺壳：同一个 bundle id、发布清单的 built_at 更大、同一个渠道（matches，和下载那条路一样：
    /// beta 用户打开内部版的安装盘不提示，换上去就换了渠道）。只看真的文件夹（链接不算）
    static func candidate(onVolume volume: URL, bundleID: String, builtAt mine: Double, names: [String] = MountedUpgrade.names,
                          matches: (String) -> Bool = Updater.matches) -> Candidate? {
        let fm = FileManager.default
        for n in names {
            let app = volume.appendingPathComponent("\(n).app", isDirectory: true)
            guard let type = (try? fm.attributesOfItem(atPath: app.path))?[.type] as? FileAttributeType, type == .typeDirectory else { continue }
            let (bid, m) = describe(app)
            guard bid == bundleID, let m else { continue }
            let theirs = (m["built_at"] as? NSNumber)?.doubleValue ?? 0
            let tag = m["release"] as? String ?? ""
            guard theirs > mine, !tag.isEmpty, matches(tag) else { continue }
            return Candidate(app: app, tag: tag, builtAt: theirs, minMacOS: Updater.requiredMacOS(m))
        }
        return nil
    }

    /// 拷到暂存处以后再认一遍：盘上的东西在提示以后可能变了（推出 B、同一个挂载点又挂上更旧的 A；可写的卷被改了）。
    /// 暂存的那份要是我们的 bundle id、发布清单写的就是页面上那一版、比现在这份新；不是就说原因（nil = 对得上）
    static func stagedProblem(_ staged: URL, bundleID: String, builtAt mine: Double, tag: String) -> String? {
        let (bid, m) = describe(staged)
        guard bid == bundleID else { return LT("安装盘上的不是螺壳，没有换") }
        let release = m?["release"] as? String ?? ""
        let built = (m?["built_at"] as? NSNumber)?.doubleValue ?? 0
        guard release == tag, built > mine else {
            return LT("安装盘上的螺壳已经不是 \(tag)（现在是 \(release.isEmpty ? LT("认不出的版本") : release)），没有换。重新打开要装的那个安装盘再试")
        }
        return nil
    }

    /// 现在能不能接：装好的那份、有发布渠道（内部版、beta；本机版和开发版不走公证的换包）、没有正在走的首次设置和升级
    static func canOffer() -> Bool {
        guard !Installer.isInstallerLaunch(), Installer.isCanonicalCopy else { return false }
        switch Updater.channel { case .internalBuild, .beta: break; default: return false }
        if FirstRun.needed() || FirstRun.isOpen || UpgradeWindow.isOpen { return false }
        if Updater.current?.upgrading == true { return false }      // 检查更新正在下载、核对、换包：它自己挂的安装包也会走到这里
        return true
    }

    private static var observers: [NSObjectProtocol] = []

    /// 启动时调一次（continueLaunch）：之后每挂上一个卷看一眼；卷推出了，从它那儿来的提示收回
    static func watch() {
        guard observers.isEmpty else { return }
        let nc = NSWorkspace.shared.notificationCenter
        observers.append(nc.addObserver(forName: NSWorkspace.didMountNotification, object: nil, queue: .main) { n in
            guard let volume = n.userInfo?[NSWorkspace.volumeURLUserInfoKey] as? URL else { return }
            mounted(volume)
        })
        observers.append(nc.addObserver(forName: NSWorkspace.didUnmountNotification, object: nil, queue: .main) { n in
            guard let volume = n.userInfo?[NSWorkspace.volumeURLUserInfoKey] as? URL else { return }
            Updater.withdraw(volume: volume)
        })
    }

    static func mounted(_ volume: URL) {
        guard canOffer() else { return }
        let bid = Bundle.main.bundleIdentifier ?? "ai.luoke.core"
        let mine = Updater.myBuiltAt
        DispatchQueue.global(qos: .userInitiated).async {
            guard let c = candidate(onVolume: volume, bundleID: bid, builtAt: mine) else { return }
            DispatchQueue.main.async {
                guard canOffer() else { return }
                BundledApps.note(LT("安装盘 \(volume.path) 里有新版 \(c.tag)：打开检查更新"))
                Updater.offer(local: c)
            }
        }
    }
}
