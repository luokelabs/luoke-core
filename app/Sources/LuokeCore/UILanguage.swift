// 界面语言：本体起的每个进程都在环境变量 LUOKE_LANG 里拿到它（zh / en），应用按它决定给人看的模型输出用哪种语言
// （邮件摘要、记忆话题、扫描说明……）。主控常驻，环境起的时候就定了，所以本体每次读状态时核对、不一样就经
// PUT /settings 告诉它，主控起空闲任务时照它设 LUOKE_LANG（docs/DESIGN.md §11）。
//
// 取值的顺序和主窗口一样：本进程的 LUOKE_LANG（截图、测试、经主控起的 --run-tool）→ 主窗口设置里选的
// （设置 · 通用 · 语言，记在本体的 UserDefaults）→ 跟系统：首选语言里有中文（排第几都算）就是中文，一个都没有才是英文。
// 这里不引用主窗口的代码，只认它存的键和值，主窗口那份不在时（没带主窗口的构建）照样算得出来。
import Foundation

enum UILanguage {
    /// 主窗口存语言选择的键；值是 system / zh / en
    static let defaultsKey = "luoke.window.language"
    static let environmentKey = "LUOKE_LANG"

    /// 现在的界面语言："zh" 或 "en"
    static var current: String {
        code(environment: ProcessInfo.processInfo.environment, chosen: UserDefaults.standard.string(forKey: defaultsKey),
             preferred: Locale.preferredLanguages)
    }

    static func code(environment: [String: String], chosen: String?, preferred: [String]) -> String {
        if let env = environment[environmentKey], env == "zh" || env == "en" { return env }
        if let c = chosen, c == "zh" || c == "en" { return c }
        if preferred.isEmpty { return "zh" }
        return preferred.contains { $0.lowercased().hasPrefix("zh") } ? "zh" : "en"
    }

    /// 起进程时加进环境
    static func add(to env: inout [String: String]) { env[environmentKey] = current }

    private static var last: String?
    private static var observer: NSObjectProtocol?

    /// 用户在设置里换了语言（UserDefaults 变了）就调 onChange；起一次就行
    static func watch(_ onChange: @escaping (String) -> Void) {
        guard observer == nil else { return }
        last = current
        observer = NotificationCenter.default.addObserver(forName: UserDefaults.didChangeNotification, object: nil, queue: .main) { _ in
            let now = current
            guard now != last else { return }
            last = now
            onChange(now)
        }
    }
}
