import XCTest
@testable import LuokeCore

/// 安全输入被占着的提示（SecureInput.swift，luoke-ime#18）：占够一阵子才提示，换了进程重新计时，自己和登录窗口不算
final class SecureInputTests: XCTestCase {
    func testNeedsToBeHeldForThreshold() {
        var t = SecureInputTracker()
        XCTAssertNil(t.observe(42, at: 100, threshold: 10))
        XCTAssertNil(t.observe(42, at: 109, threshold: 10))
        XCTAssertEqual(t.observe(42, at: 110, threshold: 10), 42)
        XCTAssertEqual(t.observe(42, at: 200, threshold: 10), 42)
    }

    func testReleaseOrNewHolderRestartsClock() {
        var t = SecureInputTracker()
        _ = t.observe(42, at: 0, threshold: 10)
        XCTAssertEqual(t.observe(42, at: 20, threshold: 10), 42)
        XCTAssertNil(t.observe(nil, at: 21, threshold: 10))
        XCTAssertNil(t.observe(42, at: 22, threshold: 10))
        XCTAssertNil(t.observe(7, at: 40, threshold: 10))
        XCTAssertEqual(t.observe(7, at: 50, threshold: 10), 7)
    }

    func testIgnoredHolders() {
        XCTAssertTrue(SecureInput.ignored(pid: 5, exePath: "/x", me: 5))
        XCTAssertTrue(SecureInput.ignored(pid: 9, exePath: "/System/Library/CoreServices/loginwindow.app/Contents/MacOS/loginwindow", me: 5))
        XCTAssertFalse(SecureInput.ignored(pid: 9, exePath: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", me: 5))
        XCTAssertFalse(SecureInput.ignored(pid: 9, exePath: nil, me: 5))
    }

    func testHint() {
        XCTAssertEqual(SecureInput.hint(holder: "Google Chrome"), "Google Chrome 正在使用安全输入，螺壳输入法暂不可用")
    }

    func testConsoleUsersPicksOwnSession() {
        let users: [[String: Any]] = [
            ["kCGSSessionUserIDKey": NSNumber(value: 502), "kCGSSessionOnConsoleKey": NSNumber(value: false), "kCGSSessionSecureInputPID": NSNumber(value: 11)],
            ["kCGSSessionUserIDKey": NSNumber(value: 501), "kCGSSessionOnConsoleKey": NSNumber(value: true), "kCGSSessionSecureInputPID": NSNumber(value: 22)],
        ]
        XCTAssertEqual(SecureInput.pid(inConsoleUsers: users, uid: 501), 22)
        XCTAssertEqual(SecureInput.pid(inConsoleUsers: users, uid: 502), 11)
        XCTAssertNil(SecureInput.pid(inConsoleUsers: users, uid: 503))
        XCTAssertNil(SecureInput.pid(inConsoleUsers: [["kCGSSessionUserIDKey": NSNumber(value: 501), "kCGSSessionSecureInputPID": NSNumber(value: 0)]], uid: 501))
    }
}
