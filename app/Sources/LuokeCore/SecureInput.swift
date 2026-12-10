import AppKit
import Carbon
import IOKit
import Combine
import CoreGraphics

/// 安全输入一直被别的程序占着时，第三方输入法在输入菜单里变灰、切不过去，系统自带的输入法照常能用（luoke-ime#18：
/// Google Chrome 常在离开密码框以后还占着，退出它就好）。用户看不出原因，所以占了一阵子就在菜单栏的菜单里写明是谁占着。
/// 只读系统给的状态，不改什么；只在装了、启用着螺壳输入法时提示。
enum SecureInput {
    static let imeBundleID = "ai.luoke.inputmethod.Luoke"
    /// 占了多久才提示：输密码那几秒本来就该占着，不提示
    static let threshold: TimeInterval = 10
    static let pollInterval: TimeInterval = 3

    /// 现在开着安全输入的进程；没人开就是 nil。读 IO 注册表里 IOConsoleUsers 当前控制台会话的 `kCGSSessionSecureInputPID`
    /// （`ioreg -l -d 1 -w 0 | grep SecureInput` 看的就是它）。不拿 IsSecureEventInputEnabled 先筛，也不只靠窗口服务器的
    /// 会话信息：11-24 开发版上别的程序占着时提示没出来，只有 ioreg 这条路核对过；读不到注册表才退回会话信息。
    static func holderPID() -> pid_t? {
        if let users = IORegistryEntryCreateCFProperty(IORegistryGetRootEntry(kIOMainPortDefault), "IOConsoleUsers" as CFString,
                                                      kCFAllocatorDefault, 0)?.takeRetainedValue() as? [[String: Any]] {
            return pid(inConsoleUsers: users, uid: getuid())
        }
        guard let d = CGSessionCopyCurrentDictionary() as? [String: Any] else { return nil }
        return positive(d["kCGSSessionSecureInputPID"])
    }

    /// 本账户的那个会话（同一台 Mac 上可能有切换过来又放着的别的账户）里登记的持有者
    static func pid(inConsoleUsers users: [[String: Any]], uid: uid_t) -> pid_t? {
        let mine = users.filter { ($0["kCGSSessionUserIDKey"] as? NSNumber)?.uint32Value == uid }
        let session = mine.first { ($0["kCGSSessionOnConsoleKey"] as? NSNumber)?.boolValue == true } ?? mine.first
        return session.flatMap { positive($0["kCGSSessionSecureInputPID"]) }
    }

    private static func positive(_ v: Any?) -> pid_t? {
        guard let n = v as? NSNumber, n.int32Value > 0 else { return nil }
        return n.int32Value
    }

    /// 这些占着不提示：自己；登录窗口（锁屏、切换账户时本来就占着）
    static func ignored(pid: pid_t, exePath: String?, me: pid_t = ProcessInfo.processInfo.processIdentifier) -> Bool {
        if pid == me { return true }
        return exePath?.hasPrefix("/System/Library/CoreServices/loginwindow.app/") == true
    }

    /// 菜单里显示的名字：应用的本地化名字，不是应用的（命令行程序）用可执行文件名
    static func displayName(pid: pid_t) -> String {
        if let n = NSRunningApplication(processIdentifier: pid)?.localizedName, !n.isEmpty { return n }
        if let p = Procs.exePath(pid) { return (p as NSString).lastPathComponent }
        return LT("另一个程序")
    }

    static func hint(holder: String) -> String { LT("\(holder) 正在使用安全输入，螺壳输入法暂不可用") }
}

/// 同一个进程连续占着多久：换了进程或放开了就重新计时
struct SecureInputTracker {
    private(set) var pid: pid_t?
    private var since: TimeInterval = 0

    /// 记下这一刻谁占着；占够了 threshold 就返回它
    mutating func observe(_ pid: pid_t?, at now: TimeInterval, threshold: TimeInterval = SecureInput.threshold) -> pid_t? {
        if pid != self.pid { self.pid = pid; since = now }
        guard let pid, now - since >= threshold else { return nil }
        return pid
    }
}

/// 定时看一眼（读会话信息，不起进程）；要提示时 holder 是占着的程序的名字
final class SecureInputWatch: ObservableObject {
    static let shared = SecureInputWatch()
    @Published private(set) var holder: String?
    private var tracker = SecureInputTracker()
    private var timer: Timer?
    private var imeChecked: (pid: pid_t, enabled: Bool)?

    func start() {
        guard timer == nil else { return }
        let t = Timer(timeInterval: SecureInput.pollInterval, repeats: true) { [weak self] _ in self?.tick() }
        t.tolerance = 1
        RunLoop.main.add(t, forMode: .common)
        timer = t
        tick()
    }

    private func tick() {
        var pid = SecureInput.holderPID()
        if let p = pid, SecureInput.ignored(pid: p, exePath: Procs.exePath(p)) { pid = nil }
        let shown = tracker.observe(pid, at: ProcessInfo.processInfo.systemUptime)
        var name: String?
        if let p = shown, imeEnabled(for: p) { name = SecureInput.displayName(pid: p) }
        if name != holder {
            NSLog("luoke: secure input holder %@", name ?? "none")
            holder = name
        }
    }

    /// 输入法启用没有：要起一个 defaults 进程读，所以每次被占只查一回
    private func imeEnabled(for pid: pid_t) -> Bool {
        if let c = imeChecked, c.pid == pid { return c.enabled }
        let on = Uninstall.inputSourceEnabled(bundleID: SecureInput.imeBundleID)
        imeChecked = (pid, on)
        return on
    }
}
