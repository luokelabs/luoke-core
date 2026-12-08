import XCTest
@testable import LuokeCore

/// 这次启动要开首次运行：启动做完之前就当普通 App，从访达打开时首次设置才在最前面（AppWindows.regularAtLaunch）。
/// 窗口到底在不在最前面单元测试看不出来，要在真机上从访达打开看
final class LaunchActivationTests: XCTestCase {
    private func decide(_ args: [String] = ["螺壳"], installer: Bool = false, canonical: Bool = true, firstRun: Bool = true) -> Bool {
        AppWindows.regularAtLaunch(args: args, installerLaunch: { installer }, canonicalCopy: { canonical }, firstRunNeeded: { firstRun })
    }

    func testFirstRunStartsAsRegularApp() {
        XCTAssertTrue(decide())
    }

    func testOtherLaunchesStayInTheMenuBar() {
        XCTAssertFalse(decide(firstRun: false))           // 首次运行走过了：照旧只在菜单栏，开窗口时再改
        XCTAssertFalse(decide(installer: true))           // 安装器：交给装好的那份就退
        XCTAssertFalse(decide(canonical: false))          // 不是装好的那一份：只说明一声就退
        XCTAssertFalse(decide(["螺壳", "--render-ui", "/x"]))
        XCTAssertFalse(decide(["螺壳", "--check-window", "/x"]))
        XCTAssertFalse(decide(["螺壳", "--upgrade-from-dmg", "/x.dmg", "t"]))
    }

    /// 安装器不去查装好的是哪一份、首次运行走没走过
    func testInstallerSkipsTheOtherChecks() {
        var asked = false
        let r = AppWindows.regularAtLaunch(args: [], installerLaunch: { true },
                                           canonicalCopy: { asked = true; return true }, firstRunNeeded: { asked = true; return true })
        XCTAssertFalse(r)
        XCTAssertFalse(asked)
    }
}
