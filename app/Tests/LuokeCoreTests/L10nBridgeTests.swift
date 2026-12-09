import XCTest
@testable import LuokeCore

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
}
