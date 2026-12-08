import XCTest
@testable import LuokeCore

/// 安装盘里的新版：认盘上的螺壳只看 bundle id 和发布清单的 built_at，不运行它
final class MountedUpgradeTests: XCTestCase {
    private var volume: URL!
    private let bid = "ai.luoke.core.test"
    /// 渠道不拦（渠道单独测）
    private let any: (String) -> Bool = { _ in true }

    override func setUpWithError() throws {
        volume = FileManager.default.temporaryDirectory.appendingPathComponent("luoke-mounted-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: volume, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: volume)
    }

    @discardableResult
    private func makeApp(_ name: String, in dir: URL? = nil, bundleID: String? = nil, builtAt: Double?, release: String = "internal-1203",
                         minMacOS: String? = nil) throws -> URL {
        let app = (dir ?? volume).appendingPathComponent("\(name).app", isDirectory: true)
        let res = app.appendingPathComponent("Contents/Resources", isDirectory: true)
        try FileManager.default.createDirectory(at: res, withIntermediateDirectories: true)
        let plist = try PropertyListSerialization.data(fromPropertyList: ["CFBundleIdentifier": bundleID ?? bid], format: .xml, options: 0)
        try plist.write(to: app.appendingPathComponent("Contents/Info.plist"))
        if let builtAt {
            var m: [String: Any] = ["release": release, "built_at": builtAt]
            if let minMacOS { m["items"] = ["hub": ["min_macos": minMacOS]] }
            let rel = try JSONSerialization.data(withJSONObject: m)
            try rel.write(to: res.appendingPathComponent("release.json"))
        }
        return app
    }

    func testANewerCopyOnTheVolumeIsFound() throws {
        let app = try makeApp("螺壳", builtAt: 2000)
        let c = try XCTUnwrap(MountedUpgrade.candidate(onVolume: volume, bundleID: bid, builtAt: 1000, matches: any))
        XCTAssertEqual(c.app.standardizedFileURL.path, app.standardizedFileURL.path)
        XCTAssertEqual(c.tag, "internal-1203")
        XCTAssertEqual(c.builtAt, 2000)
    }

    func testTheSameOrAnOlderVersionIsNotOffered() throws {
        try makeApp("螺壳", builtAt: 1000)
        XCTAssertNil(MountedUpgrade.candidate(onVolume: volume, bundleID: bid, builtAt: 1000), "同一版：不提示")
        XCTAssertNil(MountedUpgrade.candidate(onVolume: volume, bundleID: bid, builtAt: 3000), "盘上的更旧：不提示")
    }

    func testAnotherAppUnderOurNameIsNotOffered() throws {
        try makeApp("螺壳", bundleID: "com.example.other", builtAt: 2000)
        XCTAssertNil(MountedUpgrade.candidate(onVolume: volume, bundleID: bid, builtAt: 1000, matches: any))
    }

    func testWithoutAReleaseManifestItIsNotOffered() throws {
        try makeApp("螺壳", builtAt: nil)
        XCTAssertNil(MountedUpgrade.candidate(onVolume: volume, bundleID: bid, builtAt: 1000, matches: any))
    }

    func testTheOldNameIsFoundToo() throws {
        try makeApp("螺壳主控", builtAt: 2000, release: "internal-1025")
        XCTAssertEqual(MountedUpgrade.candidate(onVolume: volume, bundleID: bid, builtAt: 1000, names: ["螺壳", "螺壳主控"], matches: any)?.tag, "internal-1025")
    }

    /// 盘上的「螺壳.app」是个链接（指向别处一份更新的）：不认，只认真的文件夹
    func testALinkIsNotTakenForTheApp() throws {
        let elsewhere = volume.appendingPathComponent("elsewhere", isDirectory: true)
        try FileManager.default.createDirectory(at: elsewhere, withIntermediateDirectories: true)
        let real = try makeApp("螺壳", in: elsewhere, builtAt: 2000)
        try FileManager.default.createSymbolicLink(at: volume.appendingPathComponent("螺壳.app"), withDestinationURL: real)
        XCTAssertNil(MountedUpgrade.candidate(onVolume: volume, bundleID: bid, builtAt: 1000, matches: any))
    }

    /// 渠道和下载那条路一样认（Updater.matches）：beta 用户打开内部版的安装盘不提示
    func testAnotherChannelIsNotOffered() throws {
        try makeApp("螺壳", builtAt: 2000, release: "internal-1203")
        XCTAssertNil(MountedUpgrade.candidate(onVolume: volume, bundleID: bid, builtAt: 1000, matches: { $0.hasPrefix("beta") }))
        XCTAssertNotNil(MountedUpgrade.candidate(onVolume: volume, bundleID: bid, builtAt: 1000, matches: { $0.hasPrefix("internal-") }))
    }

    /// 盘上清单里的 min_macos 跟着带出来，按下载那条路的规则拦
    func testMinMacOSComesFromTheDisksManifest() throws {
        try makeApp("螺壳", builtAt: 2000, minMacOS: "99.0")
        XCTAssertEqual(MountedUpgrade.candidate(onVolume: volume, bundleID: bid, builtAt: 1000, matches: any)?.minMacOS, "99.0")
    }

    // MARK: 拷到暂存处以后再认一遍

    /// 推出 B、同一个挂载点又挂上更旧的 A：点「升级」时拷过来的是 A，认出来不换（不降级，升级标记也不会写成 B）
    func testAnOlderDiskSwappedInAfterTheOfferIsRefused() throws {
        let staged = try makeApp("螺壳", builtAt: 900, release: "internal-1101")
        let why = try XCTUnwrap(MountedUpgrade.stagedProblem(staged, bundleID: bid, builtAt: 1000, tag: "internal-1203"))
        XCTAssertTrue(why.contains("internal-1203") && why.contains("internal-1101"), why)
    }

    /// 同样新、但不是页面上那一版（盘被换成另一个更新的版本）：也不换，页上说的是哪一版就装哪一版
    func testADifferentVersionThanTheOneShownIsRefused() throws {
        let staged = try makeApp("螺壳", builtAt: 3000, release: "internal-1205")
        XCTAssertNotNil(MountedUpgrade.stagedProblem(staged, bundleID: bid, builtAt: 1000, tag: "internal-1203"))
    }

    func testAnotherAppStagedIsRefused() throws {
        let staged = try makeApp("螺壳", bundleID: "com.example.other", builtAt: 2000)
        XCTAssertNotNil(MountedUpgrade.stagedProblem(staged, bundleID: bid, builtAt: 1000, tag: "internal-1203"))
    }

    func testTheVersionShownPasses() throws {
        let staged = try makeApp("螺壳", builtAt: 2000)
        XCTAssertNil(MountedUpgrade.stagedProblem(staged, bundleID: bid, builtAt: 1000, tag: "internal-1203"))
    }

    /// 只推出、不打开别的：点「升级」说盘推出了，不说「没通过苹果的安全检查」
    func testInstallingFromAnEjectedDiskSaysSo() {
        let gone = volume.appendingPathComponent("gone/螺壳.app")
        XCTAssertThrowsError(try Updater.install(localApp: gone, to: "internal-1203", verified: {})) { e in
            XCTAssertTrue(e.localizedDescription.contains("推出"), e.localizedDescription)
        }
    }

    func testNamesHaveNoDuplicates() {
        XCTAssertEqual(MountedUpgrade.names.count, Set(MountedUpgrade.names).count)
        XCTAssertTrue(MountedUpgrade.names.contains("螺壳"))
        XCTAssertTrue(MountedUpgrade.names.contains("螺壳主控"))
    }
}

/// 盘上有新版时打开的是「检查更新」那一页（主窗口里），直接在「有新版本」，从盘上那份换，不另开窗口
final class MountedUpgradeRoutingTests: XCTestCase {
    private var fake = FakePresenter()
    private let candidate = MountedUpgrade.Candidate(app: URL(fileURLWithPath: "/Volumes/螺壳/螺壳.app"), tag: "internal-1203", builtAt: 2000)

    override func setUp() {
        fake = FakePresenter()
        MainWindow.presenterOverride = fake
    }

    override func tearDown() {
        Updater.close()
        MainWindow.presenterOverride = nil
    }

    func testOfferOpensCheckUpdateOnTheFoundPage() throws {
        Updater.offer(local: candidate)
        XCTAssertEqual(fake.presented.last?.id, Updater.hostID)
        XCTAssertEqual(fake.presented.last?.style, .page)
        XCTAssertNil(Updater.window, "不另开窗口")
        let m = try XCTUnwrap(Updater.current)
        XCTAssertTrue(Updater.shows(m))
        XCTAssertEqual(m.phase, .found)
        XCTAssertEqual(m.found?.localApp, candidate.app)
        XCTAssertEqual(m.found?.tag, "internal-1203")
        XCTAssertEqual(UpdateView.title(m, inPage: true), "安装盘里有新版本：internal-1203")
        XCTAssertTrue(UpdateView.localNote.contains("正在使用"), "说清楚为什么不用拖")
    }

    /// 检查更新开着（查到了、或已经是最新的）时打开安装盘：同一页换成盘上这一版，不再开一页
    func testOfferWhileCheckUpdateIsOpenSwitchesThatPage() throws {
        Updater.show()
        let first = try XCTUnwrap(Updater.current)
        let shown = fake.presented.count
        Updater.offer(local: candidate)
        XCTAssertTrue(Updater.current === first)
        XCTAssertEqual(first.phase, .found)
        XCTAssertEqual(first.found?.localApp, candidate.app)
        XCTAssertEqual(fake.presented.count, shown, "不再开一页")
    }

    /// 这一版要的 macOS 比这台新：和下载那条路一样只说明，不给「升级」
    func testADiskNeedingANewerMacOSIsExplainedNotOffered() throws {
        Updater.offer(local: MountedUpgrade.Candidate(app: candidate.app, tag: "internal-1203", builtAt: 2000, minMacOS: "99.0"))
        let m = try XCTUnwrap(Updater.current)
        XCTAssertNil(m.found)
        guard case .info(let text) = m.phase else { return XCTFail("应该是说明：\(m.phase)") }
        XCTAssertTrue(text.contains("99.0"), text)
    }

    /// 安装盘推出了：从它来的提示收回（页关掉）；别的卷推出不管
    func testEjectingTheDiskWithdrawsTheOffer() throws {
        Updater.offer(local: candidate)
        let m = try XCTUnwrap(Updater.current)
        Updater.withdraw(volume: URL(fileURLWithPath: "/Volumes/别的盘"))
        XCTAssertEqual(m.found?.localApp, candidate.app, "别的卷推出不管")
        XCTAssertFalse(fake.dismissed.contains(Updater.hostID))
        Updater.withdraw(volume: URL(fileURLWithPath: "/Volumes/螺壳", isDirectory: true))
        XCTAssertNil(m.found)
        XCTAssertTrue(fake.dismissed.contains(Updater.hostID))
    }

    /// 已经点了「升级」、正在走的不收回：拷贝会失败，或者拷好的那份已经核过
    func testEjectingDuringTheUpgradeLeavesItAlone() throws {
        Updater.offer(local: candidate)
        let m = try XCTUnwrap(Updater.current)
        m.upgrading = true
        defer { m.upgrading = false }
        Updater.withdraw(volume: URL(fileURLWithPath: "/Volumes/螺壳"))
        XCTAssertEqual(m.found?.localApp, candidate.app)
        XCTAssertFalse(fake.dismissed.contains(Updater.hostID))
    }

    /// 页上已经查到线上的新版本（不比盘上的旧）：不拿盘上的换掉它
    func testANewerOnlineVersionIsNotReplacedByTheDisk() throws {
        Updater.show()
        let m = try XCTUnwrap(Updater.current)
        m.found = Updater.Found(tag: "internal-1206", page: "https://example.invalid", manifest: ["built_at": 3000])
        m.phase = .found
        Updater.offer(local: candidate)
        XCTAssertEqual(m.found?.tag, "internal-1206")
        XCTAssertNil(m.found?.localApp)
        // 线上的那一版更旧：换成盘上的
        m.found = Updater.Found(tag: "internal-1201", page: "https://example.invalid", manifest: ["built_at": 1500])
        Updater.offer(local: candidate)
        XCTAssertEqual(m.found?.localApp, candidate.app)
    }

    /// 正在查（.checking）时打开安装盘：页换成盘上这一版，查的结果回来不再盖掉它（离线时尤其：不能变成「连不上更新服务器」）
    func testAnOfferDuringTheCheckIsNotOverwrittenByItsResult() throws {
        Updater.show()
        let m = try XCTUnwrap(Updater.current)
        let release = DispatchSemaphore(value: 0)
        m.runCheck { release.wait(); throw Updater.Failure.unreachable("offline") }
        XCTAssertEqual(m.phase, .checking)
        Updater.offer(local: candidate)
        release.signal()
        RunLoop.main.run(until: Date().addingTimeInterval(0.5))
        XCTAssertEqual(m.phase, .found)
        XCTAssertEqual(m.found?.localApp, candidate.app)
    }

    /// 检查更新正在下载、核对、换包（它自己也挂安装包）：不接，不打断那一次
    func testOfferDoesNotTouchARunningUpgrade() throws {
        Updater.show()
        let first = try XCTUnwrap(Updater.current)
        first.upgrading = true
        defer { first.upgrading = false }
        let phase = first.phase
        Updater.offer(local: candidate)
        XCTAssertTrue(Updater.current === first)
        XCTAssertNil(first.found?.localApp)
        XCTAssertEqual(first.phase, phase)
    }
}
