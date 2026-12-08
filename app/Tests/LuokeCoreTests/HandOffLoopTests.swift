import XCTest
@testable import LuokeCore

final class HandOffLoopTests: XCTestCase {
    private let translocated = "/private/var/folders/xx/T/AppTranslocation/0A1B2C3D/d/螺壳.app"

    // 交过一次又落在 AppTranslocation 里：停下来提示，不再交
    func testHandedOffIntoTranslocationStops() {
        XCTAssertTrue(Installer.handedOffIntoTranslocation(arguments: ["/x", Installer.handOffFlag], path: translocated))
    }

    // 第一次在 AppTranslocation 里启动（没带参数）：照常走安装器，DMG 里双击的提示不变
    func testFirstTranslocatedLaunchGoesOn() {
        XCTAssertFalse(Installer.handedOffIntoTranslocation(arguments: ["/x"], path: translocated))
    }

    // 交过去、标记去掉了：在「应用程序」里起来，照常
    func testHandedOffToInstalledCopyGoesOn() {
        XCTAssertFalse(Installer.handedOffIntoTranslocation(arguments: ["/x", Installer.handOffFlag], path: "/Applications/螺壳.app"))
    }

    // 去标记前核的是「我们的团队签的、同一个 bundle id」，不只是签名有效；读不到自己的团队（开发版）就不去标记
    func testClearingTheMarkRequiresOurTeam() {
        XCTAssertNil(Installer.handOffRequirement(team: nil, identifier: "ai.luoke.core"))
        let req = Installer.handOffRequirement(team: "ABCDE12345", identifier: "ai.luoke.core")
        XCTAssertEqual(req, "=" + CodeSigning.requirement(identifier: "ai.luoke.core", team: "ABCDE12345"))
        XCTAssertTrue(req?.contains("certificate leaf[subject.OU] = \"ABCDE12345\"") ?? false)
        XCTAssertTrue(req?.contains("identifier \"ai.luoke.core\"") ?? false)
        XCTAssertTrue(req?.contains("anchor apple generic") ?? false)
    }

    // 只有带下载标记的才去核、去标记
    func testOnlyMarkedCopiesAreChecked() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("handoff-\(UUID().uuidString)/螺壳.app")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        XCTAssertFalse(Installer.hasQuarantine(dir))
        let mark = "0083;00000000;Safari;"
        XCTAssertEqual(setxattr(dir.path, "com.apple.quarantine", mark, mark.utf8.count, 0, 0), 0)
        XCTAssertTrue(Installer.hasQuarantine(dir))
    }
}
