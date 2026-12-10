import XCTest
@testable import LuokeCore
#if canImport(LuokeWindow)
import LuokeWindow
#endif

/// 本体的字查表（L10nBridge）：键是中文原文、插值处是 %@；没带主窗口时照中文填回插值
final class L10nBridgeTests: XCTestCase {
    func testKeyAndChineseFallback() {
        let t: LTText = "螺壳进程退出了（\(9)）"
        XCTAssertEqual(t.key, "螺壳进程退出了（%@）")
        XCTAssertEqual(t.chinese, "螺壳进程退出了（9）")
        let two: LTText = "\("a")和\("b")"
        XCTAssertEqual(two.chinese, "a和b")
        XCTAssertEqual(LTText(stringLiteral: "退出螺壳").chinese, "退出螺壳")
    }

    /// 换语言不用重开：查过表的字不能存进 static let（第一次用时的语言会一直留着）
    func testNoLookupIsKeptInAStaticLet() throws {
        let dir = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Sources/LuokeCore")
        let files = try FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil).filter { $0.pathExtension == "swift" }
        XCTAssertGreaterThan(files.count, 20)
        for f in files {
            let lines = try String(contentsOf: f, encoding: .utf8).components(separatedBy: "\n")
            for (i, line) in lines.enumerated() where line.contains("static let") && !line.contains("{") {
                // 写成几行的数组、字典：看到收尾的括号为止
                var kept = line
                if let last = line.trimmingCharacters(in: .whitespaces).last, "[(".contains(last) {
                    for next in lines[(i + 1)...] {
                        kept += next
                        if let c = next.trimmingCharacters(in: .whitespaces).first, "])".contains(c) { break }
                    }
                }
                if kept.contains("LT(") { XCTFail("\(f.lastPathComponent):\(i + 1) 改成 static var { LT(…) }") }
            }
        }
    }

    #if canImport(LuokeWindow)
    /// 用户在设置里换语言：本体交给主窗口的字马上换，来回换都行
    @MainActor
    func testTheCoresWordsFollowTheLanguageAtOnce() throws {
        try XCTSkipIf(ProcessInfo.processInfo.environment["LUOKE_LANG"] != nil, "环境变量定死了语言")
        let was = L10n.choice, status = HubModel.shared.status
        defer { L10n.choice = was; HubModel.shared.status = status }
        func han(_ s: String) -> Bool { s.range(of: "\\p{Han}", options: .regularExpression) != nil }
        HubModel.shared.status = HubStatus(json: ["queue": ["running": [["id": "r", "tool": "luoke-mail", "kind": "request"]], "queued": []]])
        L10n.choice = .zh
        let core = AgentCore(windowless: true)
        core.languageChanged()
        let zh = (UpgradeSteps.names, core.model.tasks.map(\.title), core.settingsSnapshot()?.privacy.dataLine)
        XCTAssertTrue(zh.0.allSatisfy(han) && zh.1 == ["在用模型"] && han(zh.2 ?? ""))
        L10n.choice = .en
        core.languageChanged()
        XCTAssertFalse((UpgradeSteps.names + [UpgradeSteps.failedTitle, UpgradeNotDone.title]).contains(where: han))
        XCTAssertEqual(core.model.tasks.count, 1)
        XCTAssertFalse(han(core.model.tasks[0].title))
        XCTAssertFalse(han(try XCTUnwrap(core.settingsSnapshot()).privacy.dataLine), "设置的数据是缓存的，也要重算")
        L10n.choice = .zh
        core.languageChanged()
        XCTAssertEqual(UpgradeSteps.names, zh.0)
        XCTAssertEqual(core.model.tasks.map(\.title), zh.1)
        XCTAssertEqual(core.settingsSnapshot()?.privacy.dataLine, zh.2)
    }
    #endif
}
