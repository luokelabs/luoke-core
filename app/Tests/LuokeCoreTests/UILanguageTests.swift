import XCTest
@testable import LuokeCore

/// 界面语言：给各进程的 LUOKE_LANG 怎么算（和主窗口同一套规矩）
final class UILanguageTests: XCTestCase {
    func testEnvironmentWins() {
        XCTAssertEqual(UILanguage.code(environment: ["LUOKE_LANG": "en"], chosen: "zh", preferred: ["zh-Hans"]), "en")
        XCTAssertEqual(UILanguage.code(environment: ["LUOKE_LANG": "fr"], chosen: "en", preferred: []), "en", "不认的值不算")
    }

    func testChosenBeatsSystem() {
        XCTAssertEqual(UILanguage.code(environment: [:], chosen: "en", preferred: ["zh-Hans-CN"]), "en")
        XCTAssertEqual(UILanguage.code(environment: [:], chosen: "zh", preferred: ["en-US"]), "zh")
    }

    func testSystemAnyChineseIsChinese() {
        XCTAssertEqual(UILanguage.code(environment: [:], chosen: "system", preferred: ["en-US", "zh-Hant-TW"]), "zh")
        XCTAssertEqual(UILanguage.code(environment: [:], chosen: nil, preferred: ["en-US", "ja-JP"]), "en")
        XCTAssertEqual(UILanguage.code(environment: [:], chosen: nil, preferred: []), "zh")
    }

    func testToolEnvironmentCarriesLanguage() {
        XCTAssertTrue(HostedTool.environment("luoke-scan").contains { $0.hasPrefix("LUOKE_LANG=") })
    }
}
