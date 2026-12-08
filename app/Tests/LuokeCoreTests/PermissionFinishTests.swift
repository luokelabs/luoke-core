import XCTest
@testable import LuokeCore

final class PermissionFinishTests: XCTestCase {
    // 升级后补问的扫描卡片：点「跳过」不开扫描，也不起第一次
    func testOfferSkipKeepsAppOff() {
        let r = PermissionModel.afterFinish(enabling: true, agreed: false, skipKeepsOff: true)
        XCTAssertFalse(r.turnOn)
        XCTAssertFalse(r.firstUse)
    }

    // 同一张卡片点了「开启」再「完成」：照常开
    func testOfferAgreedTurnsOn() {
        let r = PermissionModel.afterFinish(enabling: true, agreed: true, skipKeepsOff: true)
        XCTAssertTrue(r.turnOn)
        XCTAssertTrue(r.firstUse)
    }

    // 首次安装里已经点过开启：跳过的只是权限，应用照常开、照常起第一次
    func testFirstRunSkipStillTurnsOn() {
        let r = PermissionModel.afterFinish(enabling: true, agreed: false, skipKeepsOff: false)
        XCTAssertTrue(r.turnOn)
        XCTAssertTrue(r.firstUse)
    }

    // 只是要权限（不是开启）：「以后再说」不起第一次
    func testLaterOnPermissionOnly() {
        let r = PermissionModel.afterFinish(enabling: false, agreed: false, skipKeepsOff: false)
        XCTAssertTrue(r.turnOn)
        XCTAssertFalse(r.firstUse)
    }
}
