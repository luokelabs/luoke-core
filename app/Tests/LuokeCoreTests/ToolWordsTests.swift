import XCTest
@testable import LuokeCore
#if canImport(LuokeWindow)
import LuokeWindow

/// 工具自己写、由本体显示的字，和本体画的卡片：英文界面里不该有中文
final class ToolWordsTests: XCTestCase {
    private func inEnglish(_ body: () throws -> Void) throws {
        try XCTSkipIf(ProcessInfo.processInfo.environment["LUOKE_LANG"] != nil, "环境变量定死了语言")
        let was = L10n.choice
        defer { L10n.choice = was }
        L10n.choice = .en
        try body()
    }

    private func han(_ s: String) -> Bool { s.range(of: "\\p{Han}", options: .regularExpression) != nil }

    func testMailNotificationsInEnglish() throws {
        let zh = ToolWords.mailNotification(title: "螺壳邮件助手", subtitle: "已自动处理 3 封", body: "归档。点此在「今日处理」中查看。")
        XCTAssertEqual(zh.subtitle, "已自动处理 3 封", "中文界面照原样")
        try inEnglish {
            for (subtitle, body) in [("已自动处理 3 封", "归档、标为已读。点此在「今日处理」中查看。"),
                                     ("已自动处理 1 封（me）", "螺壳的邮箱。点此在「今日处理」中查看。"),
                                     ("12 封新邮件尚未分析", "螺壳没有运行。打开后，下次整理时会继续分析。"),
                                     ("无法连接邮箱（work）", "连接邮箱服务器超时，请检查网络后重试。")] {
                let got = ToolWords.mailNotification(title: "螺壳邮件助手", subtitle: subtitle, body: body)
                XCTAssertFalse(han(got.title + got.subtitle + got.body), "\(got)")
            }
            let named = ToolWords.mailNotification(title: "螺壳邮件助手", subtitle: "已自动处理 2 封（公司）", body: "某银行的账单归档。点此在「今日处理」中查看。")
            XCTAssertTrue(named.subtitle.hasSuffix("(公司)"), "用户起的名字不译")
            XCTAssertTrue(named.body.contains("某银行的账单归档"), "用户的习惯照原样")
            XCTAssertEqual(ToolWords.mailNotification(title: "甲", subtitle: "没见过的（乙）", body: "丙").subtitle, "没见过的（乙）")
        }
    }

    func testScansPasswordPromptInEnglish() throws {
        let both = "螺壳扫描要把系统目录里 3 个应用留下的东西和/usr/local 里旧的 Intel 版 Homebrew（2.1 GB）移到废纸篓。"
        XCTAssertEqual(ToolWords.scanPrompt(both), both, "中文界面照原样")
        try inEnglish {
            for s in [both, "螺壳扫描要把系统目录里 1 个应用留下的东西移到废纸篓。", "螺壳扫描要把/usr/local 里旧的 Intel 版 Homebrew（512 字节）移到废纸篓。"] {
                XCTAssertFalse(han(ToolWords.scanPrompt(s)), ToolWords.scanPrompt(s))
            }
            XCTAssertTrue(ToolWords.scanPrompt(both).contains("(3)") && ToolWords.scanPrompt(both).contains("(2.1 GB)"))
            for s in ["螺壳扫描要把移到废纸篓。", "别的话"] { XCTAssertEqual(ToolWords.scanPrompt(s), s, "认不出的照原样") }
        }
    }
}
#endif
