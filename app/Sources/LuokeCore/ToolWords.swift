import Foundation

/// 工具自己写的中文，由本体显示给用户的（邮件助手的系统通知、扫描要密码时框里的那句）：英文界面时照样子认出来，查主窗口的表。
/// 这些话绕过了 agent（它发给窗口的字在自己的出口译），只有这里能译。认不出的照原样
enum ToolWords {
    /// 邮件助手的通知：标题、副标题（末尾可能带着哪个邮箱「（工作）」，是用户起的名字，不译）、正文
    static func mailNotification(title: String, subtitle: String, body: String) -> (title: String, subtitle: String, body: String) {
        guard ltEnglish else { return (title, subtitle, body) }
        return (LTData(title), mailSubtitle(subtitle), mailBody(body))
    }

    private static func mailSubtitle(_ s: String) -> String {
        guard let m = match("^(.*?)(?:（([^（）]*)）)?$", s) else { return s }
        let head: String
        if let n = match("^已自动处理 (\\d+) 封$", m[1]) { head = LT("已自动处理 \(n[1]) 封") }
        else if let n = match("^(\\d+) 封新邮件尚未分析$", m[1]) { head = LT("\(n[1]) 封新邮件尚未分析") }
        else { head = LTData(m[1]) }
        guard head != m[1] else { return s }
        return m[2].isEmpty ? head : "\(head) (\(m[2]))"
    }

    private static func mailBody(_ s: String) -> String {
        guard let m = match("^(.+)。点此在「今日处理」中查看。$", s) else { return LTData(s) }
        // 做了哪几样，或者是用户让它记的一条习惯（照原样）
        return LT("\(m[1].components(separatedBy: "、").map(LTData).joined(separator: ", "))。点此在「今日处理」中查看。")
    }

    /// 扫描要密码时框里的那句：「螺壳扫描要把系统目录里 3 个应用留下的东西和/usr/local 里旧的 Intel 版 Homebrew（2 GB）移到废纸篓。」
    static func scanPrompt(_ s: String) -> String {
        guard ltEnglish, let m = match("^螺壳扫描要把(?:系统目录里 (\\d+) 个应用留下的东西)?(和)?(/usr/local 里旧的 Intel 版 Homebrew)?(?:（([^（）]+)）)?移到废纸篓。$", s),
              !(m[1].isEmpty && m[3].isEmpty) else { return s }
        let size = m[4].isEmpty ? "" : " (\(m[4].replacingOccurrences(of: "字节", with: "bytes")))"
        if m[3].isEmpty { return LT("螺壳扫描要把系统目录里 \(m[1]) 个应用留下的东西\(size)移到废纸篓。") }
        if m[1].isEmpty { return LT("螺壳扫描要把旧的 Intel 版 Homebrew\(size)移到废纸篓。") }
        return LT("螺壳扫描要把系统目录里 \(m[1]) 个应用留下的东西和旧的 Intel 版 Homebrew\(size)移到废纸篓。")
    }

    /// 整句对上时各组的字（没对上的组是空的）；对不上是 nil
    private static func match(_ pattern: String, _ s: String) -> [String]? {
        guard let rx = try? NSRegularExpression(pattern: pattern, options: .dotMatchesLineSeparators),
              let m = rx.firstMatch(in: s, range: NSRange(s.startIndex..., in: s)) else { return nil }
        return (0..<m.numberOfRanges).map { Range(m.range(at: $0), in: s).map { String(s[$0]) } ?? "" }
    }
}
