// 刚退出的螺壳还没走完（⌘Q 后马上重开、系统设置里给完全磁盘访问后「退出并重新打开」）：等它走完再起，不是一看到它就退。
// 旧的退出时先停各个应用、再停主控，这段时间主控的 socket 可能还在应答，旧的进程也还在；两份同时跑会抢 socket 和同一份数据。
// 换包升级不走这里：脚本等旧进程退出了才打开新版（Swap.swift）
import AppKit
import SwiftUI

enum LaunchWait {
    enum Step: Equatable {
        case wait       // 再等一会儿
        case start      // 旧的走完了：照常起
        case handOver   // 等满了旧的还在：它是真开着的，叫到前面，自己退出
    }

    static let interval: TimeInterval = 0.5
    /// 旧的退出最长：邮件助手 8 秒 + 搜索 5 秒 + agent 核心 3 秒 + 主控 40 秒（HubProcess.stop）= 56 秒，再留几秒
    static let limit: TimeInterval = 60

    /// 主控的 socket 不应答、和我们共用数据的另一个螺壳也不在了，就起；还在的话等到 limit 为止
    static func next(hubAnswering: Bool, otherRunning: Bool, waited: TimeInterval, limit: TimeInterval = limit) -> Step {
        if !hubAnswering && !otherRunning { return .start }
        return waited >= limit ? .handOver : .wait
    }

    /// 两份螺壳用不用同一份环境目录（AppInfo.envDir）：正式版、开发版、开发实例都用真实数据那一份，只有普通的实验室构建另放
    static func sharesEnvironment(_ a: String, _ b: String) -> Bool {
        func key(_ id: String) -> String { AppInfo.labBuild(bundleID: id, environment: [:]) && AppInfo.instanceName(bundleID: id) == nil ? "lab" : "real" }
        return key(a) == key(b)
    }

    /// 只等装好的螺壳：直接放在「应用程序」（/Applications、~/Applications）里的，或和自己同一个路径的。
    /// DMG 里、AppTranslocation 里的安装器副本（可能还停在「先把螺壳拖进应用程序」的框上）不算，它不起主控、不碰数据
    static func countsAsInstalled(_ app: String, me: String, appDirs: [String]) -> Bool {
        let path = (app as NSString).standardizingPath
        if path == (me as NSString).standardizingPath { return true }
        return appDirs.contains { (path as NSString).deletingLastPathComponent == ($0 as NSString).standardizingPath }
    }

    /// 和我们共用数据、装好的、还没退出的另一个螺壳
    static func others(me: pid_t = getpid(), myID: String = Bundle.main.bundleIdentifier ?? "") -> [NSRunningApplication] {
        let myPath = Bundle.main.bundleURL.resolvingSymlinksInPath().path
        let dirs = [Installer.systemDir, Installer.userDir].map { $0.resolvingSymlinksInPath().path }
        return NSWorkspace.shared.runningApplications.filter {
            guard $0.processIdentifier != me, !$0.isTerminated, let id = $0.bundleIdentifier, id.hasPrefix("ai.luoke.core"),
                  let url = $0.bundleURL else { return false }
            return sharesEnvironment(myID, id) && countsAsInstalled(url.resolvingSymlinksInPath().path, me: myPath, appDirs: dirs)
        }
    }

    static var oldStillThere: Bool { AppInfo.hubAnswering(at: AppInfo.socketPath) || !others().isEmpty }

    private(set) static var active = false
    private static var timer: Timer?
    private static var window: NSWindow?

    /// 每 0.5 秒看一次，不占主线程。第一次还得等时才出「正在启动…」的窗口（showWindow：用户自己打开的才出）。
    /// done(true)：照常起；done(false)：旧的真开着，已经交给它，这一份退出
    static func begin(showWindow: Bool, done: @escaping (Bool) -> Void) {
        active = true
        let began = Date()
        timer = Timer.scheduledTimer(withTimeInterval: interval, repeats: true) { _ in
            let step = next(hubAnswering: AppInfo.hubAnswering(at: AppInfo.socketPath), otherRunning: !others().isEmpty,
                            waited: Date().timeIntervalSince(began))
            switch step {
            case .wait:
                if showWindow && window == nil { showStarting() }
            case .start, .handOver:
                timer?.invalidate()
                timer = nil
                active = false
                window?.close()
                window = nil
                BundledApps.note(step == .start ? "上一个螺壳走完了（等了 \(Int(Date().timeIntervalSince(began))) 秒），照常起"
                                                : "等了 \(Int(limit)) 秒另一个螺壳还开着：交给它，这一份退出")
                done(step == .start)
            }
        }
    }

    /// 等的时候用户又点了螺壳：把「正在启动…」叫到前面（登录项拉起的那次本来没出这个窗口，这时补出来）
    static func bringFront() {
        guard active else { return }
        if let w = window { Uninstall.bringFront(w) } else { showStarting() }
    }

    private static func showStarting() {
        // 一个窗口的例外：旧的还没走完时这一份什么都不起，主窗口也不开（开了就起 agent 核心，和旧的抢同一份数据）
        let host = NSHostingController(rootView: StartingView())
        let w = NSWindow(contentViewController: host)
        w.title = AppInfo.appName
        w.styleMask = [.titled]
        w.setContentSize(host.view.fittingSize)
        w.center()
        w.isReleasedWhenClosed = false
        window = w
        AppWindows.track(w)
        Uninstall.bringFront(w)
    }

    /// 交给已经开着的那个：叫到前面，这一份退出（原来一看到主控在应答就这么做）。等的时候点进来的链接一起交给它
    static func handOver(urls: [URL] = []) {
        guard let other = others().first, let app = other.bundleURL else { NSApp.terminate(nil); return }
        let quit: (NSRunningApplication?, Error?) -> Void = { _, _ in DispatchQueue.main.async { NSApp.terminate(nil) } }
        if urls.isEmpty {
            NSWorkspace.shared.openApplication(at: app, configuration: NSWorkspace.OpenConfiguration(), completionHandler: quit)
        } else {
            NSWorkspace.shared.open(urls, withApplicationAt: app, configuration: NSWorkspace.OpenConfiguration(), completionHandler: quit)
        }
    }
}

private struct StartingView: View {
    var body: some View {
        HStack(spacing: 12) {
            ProgressView().controlSize(.small)
            Text(LT("正在启动…")).font(.system(size: 13))
        }
        .padding(.horizontal, 32)
        .padding(.vertical, 24)
    }
}
