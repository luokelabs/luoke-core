import XCTest
@testable import LuokeCore

/// 重开太快：上一个螺壳还没走完时，等它走完再起；等满了还在才交给它（LaunchWait）
final class LaunchWaitTests: XCTestCase {
    func testStartsOnceTheOldOneIsGone() {
        XCTAssertEqual(LaunchWait.next(hubAnswering: false, otherRunning: false, waited: 0), .start)
        XCTAssertEqual(LaunchWait.next(hubAnswering: false, otherRunning: false, waited: 44), .start)
        XCTAssertEqual(LaunchWait.next(hubAnswering: false, otherRunning: false, waited: 100), .start)   // 刚好在最后一下走完：照常起
    }

    func testKeepsWaitingWhileTheSocketAnswersOrTheAppIsStillThere() {
        XCTAssertEqual(LaunchWait.next(hubAnswering: true, otherRunning: true, waited: 0.5), .wait)
        XCTAssertEqual(LaunchWait.next(hubAnswering: true, otherRunning: false, waited: 10), .wait)     // 主控还没退（它几秒内自己退）
        XCTAssertEqual(LaunchWait.next(hubAnswering: false, otherRunning: true, waited: 10), .wait)     // socket 关了，旧的还在停别的应用
    }

    func testHandsOverWhenTheOldOneIsReallyOpen() {
        XCTAssertEqual(LaunchWait.next(hubAnswering: true, otherRunning: true, waited: LaunchWait.limit), .handOver)
        XCTAssertEqual(LaunchWait.next(hubAnswering: false, otherRunning: true, waited: 60), .handOver)
        XCTAssertEqual(LaunchWait.next(hubAnswering: true, otherRunning: false, waited: 3, limit: 2), .handOver)
    }

    func testWaitIsLongerThanTheOldOneTakesToQuit() {
        XCTAssertEqual(LaunchWait.interval, 0.5)
        XCTAssertGreaterThan(LaunchWait.limit, 8 + 5 + 3 + 40)     // 邮件助手、搜索、agent 核心、主控各自最多等的秒数
    }

    /// 只等和我们共用数据的：正式版、开发版、开发实例是一伙，普通的实验室构建另放（评测时同时开着不碍事）
    func testOnlyCopiesSharingTheDataCount() {
        XCTAssertTrue(LaunchWait.sharesEnvironment("ai.luoke.core", "ai.luoke.core"))
        XCTAssertTrue(LaunchWait.sharesEnvironment("ai.luoke.core", "ai.luoke.core.dev"))
        XCTAssertTrue(LaunchWait.sharesEnvironment("ai.luoke.core", "ai.luoke.core.demo.lab"))
        XCTAssertFalse(LaunchWait.sharesEnvironment("ai.luoke.core", "ai.luoke.core.lab"))
        XCTAssertFalse(LaunchWait.sharesEnvironment("ai.luoke.core.dev", "ai.luoke.core.lab"))
        XCTAssertTrue(LaunchWait.sharesEnvironment("ai.luoke.core.lab", "ai.luoke.core.lab"))
    }

    /// 只等装好的：「应用程序」里的，或和自己同一个路径的；DMG、AppTranslocation 里的安装器副本不算
    func testOnlyInstalledCopiesCount() {
        let dirs = ["/Applications", "/opt/u/Applications"]
        let me = "/Applications/螺壳.app"
        XCTAssertTrue(LaunchWait.countsAsInstalled("/Applications/螺壳.app", me: me, appDirs: dirs))
        XCTAssertTrue(LaunchWait.countsAsInstalled("/opt/u/Applications/螺壳.app", me: me, appDirs: dirs))
        XCTAssertTrue(LaunchWait.countsAsInstalled("/Applications/螺壳主控.app", me: me, appDirs: dirs))          // 改名前的名字
        XCTAssertFalse(LaunchWait.countsAsInstalled("/Volumes/螺壳/螺壳.app", me: me, appDirs: dirs))
        XCTAssertFalse(LaunchWait.countsAsInstalled("/private/var/folders/x/T/AppTranslocation/ABC/d/螺壳.app", me: me, appDirs: dirs))
        XCTAssertFalse(LaunchWait.countsAsInstalled("/Applications/sub/螺壳.app", me: me, appDirs: dirs))
        XCTAssertFalse(LaunchWait.countsAsInstalled("/opt/u/build/螺壳.app", me: me, appDirs: dirs))
        XCTAssertTrue(LaunchWait.countsAsInstalled("/opt/u/build/螺壳.app", me: "/opt/u/build/螺壳.app", appDirs: dirs))   // 和自己同路径
    }
}
