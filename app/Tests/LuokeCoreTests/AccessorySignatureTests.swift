import Foundation
import XCTest
@testable import LuokeCore

/// 本体扫单独安装的配件时核签名（Accessories.installed）：没核过的不列、不拉起、不保活。
/// 配件放在临时目录里，不碰本机装着的应用和主控的数据；拉起换成记下来
final class AccessorySignatureTests: XCTestCase {
    var dir: URL!
    var appsDir: URL!
    var imeDir: URL!
    var launched: [String] = []
    var verifyCalls = 0

    private var saved: (dirs: () -> [URL], verify: (URL, String) -> String?, state: () -> URL, opener: (Accessories.Manifest) -> Void)!

    override func setUpWithError() throws {
        dir = FileManager.default.temporaryDirectory.appendingPathComponent("acc-sig-\(UUID().uuidString)", isDirectory: true)
        appsDir = dir.appendingPathComponent("Applications", isDirectory: true)
        imeDir = dir.appendingPathComponent("Input Methods", isDirectory: true)
        for d in [appsDir!, imeDir!] { try FileManager.default.createDirectory(at: d, withIntermediateDirectories: true) }
        saved = (Accessories.searchDirs, Accessories.verify, Accessories.stateURL, Accessories.opener)
        let apps = appsDir!, ime = imeDir!, state = dir.appendingPathComponent("state.json")
        Accessories.searchDirs = { [apps, ime] }
        Accessories.stateURL = { state }
        Accessories.opener = { [unowned self] m in self.launched.append(m.bundleID) }
        Accessories.forgetVerified()
        launched = []
        verifyCalls = 0
    }

    override func tearDownWithError() throws {
        Accessories.searchDirs = saved.dirs
        Accessories.verify = saved.verify
        Accessories.stateURL = saved.state
        Accessories.opener = saved.opener
        Accessories.forgetVerified()
        try? FileManager.default.removeItem(at: dir)
    }

    /// 一个带清单的 .app（不签名）；executable 给了就把那个程序拷成主程序
    @discardableResult
    private func makeApp(_ name: String, in parent: URL, accessory: String, bundleID: String, type: String = "app",
                         resident: Bool = true, executable: String? = nil) throws -> URL {
        let app = parent.appendingPathComponent("\(name).app", isDirectory: true)
        let contents = app.appendingPathComponent("Contents")
        try FileManager.default.createDirectory(at: contents.appendingPathComponent("MacOS"), withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: contents.appendingPathComponent("Resources"), withIntermediateDirectories: true)
        let plist: [String: Any] = ["CFBundleIdentifier": bundleID, "CFBundleExecutable": name, "CFBundlePackageType": "APPL",
                                    "CFBundleName": name, "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1"]
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0).write(to: contents.appendingPathComponent("Info.plist"))
        try writeManifest(app, accessory: accessory, bundleID: bundleID, type: type, resident: resident)
        let exe = contents.appendingPathComponent("MacOS/\(name)")
        if let executable { try FileManager.default.copyItem(atPath: executable, toPath: exe.path) }
        else { try Data("#!/bin/sh\n".utf8).write(to: exe) }
        return app
    }

    private func writeManifest(_ app: URL, accessory: String, bundleID: String, type: String = "app", resident: Bool = true,
                               version: String = "1.0") throws {
        let m: [String: Any] = ["contract": 1, "accessory": accessory, "bundle_id": bundleID, "type": type, "resident": resident,
                                "version": version, "name": accessory]
        try JSONSerialization.data(withJSONObject: m).write(to: app.appendingPathComponent("Contents/Resources/luoke-accessory.json"))
    }

    /// 假的核验：bundle id 以 .good 结尾的算过
    private func fakeVerify() {
        Accessories.verify = { [unowned self] _, bid in
            self.verifyCalls += 1
            return bid.hasSuffix(".good") ? nil : "team"
        }
    }

    private func mine(_ l: [Accessories.Manifest]) -> [Accessories.Manifest] {
        let root = dir.resolvingSymlinksInPath().path
        return l.filter { $0.app.resolvingSymlinksInPath().path.hasPrefix(root) }
    }

    // MARK: 要求字符串

    /// 主控（Python）扫描时用的要求和这条逐字一样（那边也有一条测试钉住同一个字符串），改一边要同时改另一边
    func testAccessoryRequirementIsPinned() {
        XCTAssertEqual(CodeSigning.accessoryRequirement(identifier: "ai.luoke.inputmethod.Luoke"),
                       "anchor apple generic and identifier \"ai.luoke.inputmethod.Luoke\" and certificate leaf[subject.OU] = \"NJQ5W3T9K5\""
                       + " and certificate 1[field.1.2.840.113635.100.6.2.6] and certificate leaf[field.1.2.840.113635.100.6.1.13]"
                       + " and notarized")
    }

    // MARK: 扫描、拉起、保活

    func testUnverifiedAccessoryIsNotListedLaunchedOrRestarted() throws {
        fakeVerify()
        try makeApp("Good", in: appsDir, accessory: "acme-good", bundleID: "com.example.acme.good")
        try makeApp("Bad", in: appsDir, accessory: "acme-bad", bundleID: "com.example.acme.bad")

        XCTAssertEqual(mine(Accessories.installed()).map(\.accessory), ["acme-good"])
        let all = mine(Accessories.installed(includeDisabled: true, includeRejected: true))
        XCTAssertEqual(Set(all.map(\.accessory)), ["acme-good", "acme-bad"])
        XCTAssertEqual(all.first { $0.accessory == "acme-bad" }?.problem, "team")
        XCTAssertNil(all.first { $0.accessory == "acme-good" }?.problem)

        Accessories.launchResident()
        XCTAssertTrue(launched.contains("com.example.acme.good"))
        XCTAssertFalse(launched.contains("com.example.acme.bad"))

        XCTAssertNotNil(Accessories.restartCandidate("com.example.acme.good"))
        XCTAssertNil(Accessories.restartCandidate("com.example.acme.bad"))

        // 手上拿着一份核不过的清单（比如「应用」页留下的）也拉不起来
        launched = []
        Accessories.launch(all.first { $0.accessory == "acme-bad" }!)
        XCTAssertEqual(launched, [])
    }

    func testVerifiedOnceUntilTheBundleChanges() throws {
        fakeVerify()
        let app = try makeApp("Good", in: appsDir, accessory: "acme-good", bundleID: "com.example.acme.good")
        _ = Accessories.installed()
        _ = Accessories.installed()
        XCTAssertEqual(verifyCalls, 1)                       // 60 秒一次的重扫只看 stat
        try writeManifest(app, accessory: "acme-good", bundleID: "com.example.acme.good", version: "2.0")
        XCTAssertEqual(mine(Accessories.installed()).first?.version, "2.0")
        XCTAssertEqual(verifyCalls, 2)                       // 清单变了：重核
    }

    /// 核的时候文件被换了：这次不算核过，也不记下
    func testChangedWhileVerifyingIsRejected() throws {
        let app = try makeApp("Good", in: appsDir, accessory: "acme-good", bundleID: "com.example.acme.good")
        var swapped = false
        Accessories.verify = { [unowned self] _, _ in
            self.verifyCalls += 1
            if !swapped { swapped = true; try? self.writeManifest(app, accessory: "acme-good", bundleID: "com.example.acme.good", version: "9.9") }
            return nil
        }
        XCTAssertEqual(mine(Accessories.installed(includeRejected: true)).map(\.problem), ["changed"])
        XCTAssertEqual(mine(Accessories.installed()).map(\.version), ["9.9"])     // 下一次重核，没再被换：收
        XCTAssertEqual(verifyCalls, 2)
    }

    func testDuplicateAndReservedNames() throws {
        fakeVerify()
        // 输入法两份：规定的位置（~/Library/Input Methods）那份胜出
        try makeApp("IME", in: imeDir, accessory: "acme-ime", bundleID: "com.example.ime.good", type: "input-method", resident: false)
        try makeApp("IME", in: appsDir, accessory: "acme-ime", bundleID: "com.example.ime2.good", type: "input-method", resident: false)
        // 应用两份都在 ~/Applications：分不出，都不收
        try makeApp("A1", in: appsDir, accessory: "acme-twice", bundleID: "com.example.a1.good")
        try makeApp("A2", in: appsDir, accessory: "acme-twice", bundleID: "com.example.a2.good")
        // 螺壳自己的名字
        try makeApp("Core", in: appsDir, accessory: "luoke-core", bundleID: "com.example.core.good")

        let l = mine(Accessories.installed())
        XCTAssertEqual(l.map(\.bundleID), ["com.example.ime.good"])
        XCTAssertEqual(l.first?.app.deletingLastPathComponent().resolvingSymlinksInPath().path, imeDir.resolvingSymlinksInPath().path)

        // 分不出的两份：记成 duplicate，「应用」页和卸载页列得出来、能卸；有一份胜出的，让位的那份不另列（同名只一行）
        let all = mine(Accessories.installed(includeRejected: true))
        XCTAssertEqual(all.filter { $0.accessory == "acme-twice" }.map(\.problem), ["duplicate", "duplicate"])
        XCTAssertEqual(all.filter { $0.accessory == "acme-ime" }.map(\.bundleID), ["com.example.ime.good"])
        XCTAssertFalse(all.contains { $0.accessory == "luoke-core" })
    }

    /// 同一个 bundle id 两份（名字不同）：也按规定位置取一份
    func testDuplicateBundleID() throws {
        fakeVerify()
        try makeApp("X1", in: appsDir, accessory: "acme-x1", bundleID: "com.example.x.good")
        try makeApp("X2", in: appsDir, accessory: "acme-x2", bundleID: "com.example.x.good")
        XCTAssertTrue(mine(Accessories.installed()).isEmpty)
        XCTAssertEqual(mine(Accessories.installed(includeRejected: true)).map(\.problem), ["duplicate", "duplicate"])
    }

    /// 原地改清单（字节数不变）再把 mtime 改回去：ctime 照样变，键变了
    func testInPlaceEditWithMTimeRestoredChangesTheKey() throws {
        let app = try makeApp("Good", in: appsDir, accessory: "acme-good", bundleID: "com.example.acme.good")
        let manifest = app.appendingPathComponent("Contents/Resources/luoke-accessory.json")
        var st = stat()
        XCTAssertEqual(lstat(manifest.path, &st), 0)
        let key = Accessories.signatureKey(app), tree = Accessories.treeKey(app)
        let text = try String(contentsOf: manifest, encoding: .utf8)
        XCTAssertTrue(text.contains("\"1.0\""))
        Thread.sleep(forTimeInterval: 0.01)
        try text.replacingOccurrences(of: "\"1.0\"", with: "\"9.0\"").write(to: manifest, atomically: false, encoding: .utf8)
        var times = [timespec(tv_sec: 0, tv_nsec: Int(UTIME_OMIT)), st.st_mtimespec]
        XCTAssertEqual(utimensat(AT_FDCWD, manifest.path, &times, AT_SYMLINK_NOFOLLOW), 0)
        var after = stat()
        XCTAssertEqual(lstat(manifest.path, &after), 0)
        XCTAssertEqual(after.st_size, st.st_size)
        XCTAssertEqual(after.st_mtimespec.tv_sec, st.st_mtimespec.tv_sec)
        XCTAssertEqual(after.st_mtimespec.tv_nsec, st.st_mtimespec.tv_nsec)
        XCTAssertNotEqual(Accessories.signatureKey(app), key)
        XCTAssertNotEqual(Accessories.treeKey(app), tree)
    }

    /// 打开 .app 时 LaunchServices 往包本身写扩展属性，包那一层的 ctime 会变：不算包被改了
    func testBundleRootCtimeAloneIsIgnored() throws {
        let app = try makeApp("Good", in: appsDir, accessory: "acme-good", bundleID: "com.example.acme.good")
        let key = Accessories.signatureKey(app), tree = Accessories.treeKey(app)
        XCTAssertNotNil(tree)
        var st = stat()
        XCTAssertEqual(lstat(app.path, &st), 0)
        Thread.sleep(forTimeInterval: 0.01)
        let value = Array("x".utf8)
        XCTAssertEqual(setxattr(app.path, "com.example.lastused", value, value.count, 0, XATTR_NOFOLLOW), 0)
        var after = stat()
        XCTAssertEqual(lstat(app.path, &after), 0)
        XCTAssertFalse(after.st_ctimespec.tv_sec == st.st_ctimespec.tv_sec && after.st_ctimespec.tv_nsec == st.st_ctimespec.tv_nsec)
        XCTAssertEqual(Accessories.signatureKey(app), key)
        XCTAssertEqual(Accessories.treeKey(app), tree)
    }

    /// 核过以后改包里别的文件（Python 配件的 .py）：每次扫描只看那几个文件，不知道；拉起之前看整个包，不拉，下一次扫描重核
    func testNestedFileChangeBlocksLaunchUntilRechecked() throws {
        fakeVerify()
        let app = try makeApp("Good", in: appsDir, accessory: "acme-good", bundleID: "com.example.acme.good")
        let py = app.appendingPathComponent("Contents/Resources/x.py")
        try Data("print(1)\n".utf8).write(to: py)
        Accessories.launchResident()
        XCTAssertEqual(launched.filter { $0.hasPrefix("com.example.") }, ["com.example.acme.good"])
        XCTAssertEqual(verifyCalls, 1)

        let key = Accessories.signatureKey(app)
        try Data("print(2)\n".utf8).write(to: py)
        XCTAssertEqual(Accessories.signatureKey(app), key)          // 那几个文件没动
        launched = []
        Accessories.launch(mine(Accessories.installed()).first!)    // 手上拿着核过时的清单
        XCTAssertEqual(launched, [])
        XCTAssertEqual(verifyCalls, 1)

        launched = []
        Accessories.launchResident()                                 // 忘掉了结果：重核以后再拉
        XCTAssertEqual(verifyCalls, 2)
        XCTAssertEqual(launched.filter { $0.hasPrefix("com.example.") }, ["com.example.acme.good"])
    }

    /// 后台先核一遍：核完回主线程，结果记住了，再扫不重核
    func testVerifyInBackgroundWarmsTheCache() throws {
        fakeVerify()
        try makeApp("Good", in: appsDir, accessory: "acme-good", bundleID: "com.example.acme.good")
        let done = expectation(description: "verified")
        Accessories.verifyInBackground {
            XCTAssertTrue(Thread.isMainThread)
            done.fulfill()
        }
        wait(for: [done], timeout: 10)
        XCTAssertEqual(verifyCalls, 1)
        XCTAssertEqual(mine(Accessories.installed()).map(\.accessory), ["acme-good"])
        XCTAssertEqual(verifyCalls, 1)
    }

    /// 卸载页里核不过的那一份：主控认得这一份就经主控（只删 .app），不认得（没答、答的是别的一份）就本体自己删；都不带数据
    func testRejectedUninstallPlan() throws {
        fakeVerify()
        try makeApp("Bad", in: appsDir, accessory: "acme-bad", bundleID: "com.example.acme.bad")
        let m = try XCTUnwrap(mine(Accessories.installed(includeRejected: true)).first)
        XCTAssertEqual(m.problem, "team")
        let viaHub = UninstallModel.rejectedPlan(m, hubAnswer: ["app": m.app.path, "data": ["~/.acme"], "rejected": "team"])
        XCTAssertTrue(viaHub.rejected)
        XCTAssertFalse(viaHub.local)
        XCTAssertEqual(viaHub.data, [])
        XCTAssertFalse(viaHub.canForget)
        XCTAssertTrue(UninstallModel.rejectedPlan(m, hubAnswer: nil).local)
        XCTAssertTrue(UninstallModel.rejectedPlan(m, hubAnswer: ["app": appsDir.appendingPathComponent("Other.app").path]).local)
        XCTAssertEqual(UninstallModel.keptItems(plans: [viaHub], deletedData: false, forgot: false, all: false), [])
    }

    /// bundle id 要拼进要求里：带引号、空格的不核，直接拒
    func testBundleIDCharset() throws {
        XCTAssertTrue(CodeSigning.validBundleID("ai.luoke.inputmethod.Luoke"))
        XCTAssertTrue(CodeSigning.validBundleID("com.example-1.app"))
        for bad in ["", ".com.example", "-x", "com.example\" or identifier \"x", "com.example app", "com.例子"] {
            XCTAssertFalse(CodeSigning.validBundleID(bad), bad)
        }
        let app = try makeApp("Q", in: appsDir, accessory: "acme-q", bundleID: "com.example.q")
        XCTAssertEqual(CodeSigning.staticProblem(app: app, identifier: "com.example.q\" or anchor apple"), "identifier")
    }

    /// 公证票据钉在包上：Contents/CodeResources 是非空的普通文件
    func testStapledTicket() throws {
        let app = try makeApp("T", in: appsDir, accessory: "acme-t", bundleID: "com.example.t")
        let ticket = app.appendingPathComponent("Contents/CodeResources")
        XCTAssertFalse(CodeSigning.stapledTicket(app))
        try Data().write(to: ticket)
        XCTAssertFalse(CodeSigning.stapledTicket(app))
        try FileManager.default.removeItem(at: ticket)
        let elsewhere = dir.appendingPathComponent("ticket")
        try Data("x".utf8).write(to: elsewhere)
        try FileManager.default.createSymbolicLink(at: ticket, withDestinationURL: elsewhere)
        XCTAssertFalse(CodeSigning.stapledTicket(app))
        try FileManager.default.removeItem(at: ticket)
        try Data("x".utf8).write(to: ticket)
        XCTAssertTrue(CodeSigning.stapledTicket(app))
    }

    // MARK: 开发版的本机放行名单

    func testDevAllowListOnlyInDevelopmentBuilds() throws {
        let file = dir.appendingPathComponent(Accessories.devAllowedFile)
        XCTAssertEqual(Accessories.devAllowedFile, "dev-allow-local.txt")        // 主控读同一个文件
        try Data("# 本机自己编的输入法\n ABCDEF0123 \n\n".utf8).write(to: file)
        XCTAssertEqual(Accessories.devAllowed(developmentBuild: false, file: file), [])
        XCTAssertEqual(Accessories.devAllowed(developmentBuild: true, file: file), ["abcdef0123"])
        XCTAssertEqual(Accessories.devAllowed(developmentBuild: true, file: dir.appendingPathComponent("none.json")), [])
    }

    // MARK: 真签名

    /// 真跑 Security.framework：ad-hoc 签的配件（没有证书）核不过，也就不列出；清单被改过、没签名、标识不对各有各的原因
    func testAdHocSignedFixtureIsRejected() throws {
        let app = try makeApp("Fixture", in: appsDir, accessory: "acme-fixture", bundleID: "com.example.fixture",
                              executable: "/usr/bin/true")
        XCTAssertEqual(try run("/usr/bin/codesign", ["--remove-signature", app.appendingPathComponent("Contents/MacOS/Fixture").path]), 0)
        XCTAssertEqual(CodeSigning.staticProblem(app: app, identifier: "com.example.fixture"), "unsigned")
        XCTAssertEqual(CodeSigning.staticProblem(app: app, identifier: "com.example.other"), "unsigned")     // 没签名先说没签名（和主控一样）

        XCTAssertEqual(try run("/usr/bin/codesign", ["-s", "-", "-f", app.path]), 0)
        XCTAssertEqual(try run("/usr/bin/codesign", ["--verify", "--deep", "--strict", app.path]), 0)    // 签名本身是完整的
        XCTAssertEqual(CodeSigning.staticProblem(app: app, identifier: "com.example.fixture"), "team")
        XCTAssertEqual(CodeSigning.staticProblem(app: app, identifier: "com.example.other"), "team")     // 和主控一样：团队先于标识

        // 开发版的放行名单里有它的 cdhash：签名完整、标识对就收
        let cd = try cdhash(app)
        XCTAssertNil(CodeSigning.staticProblem(app: app, identifier: "com.example.fixture", allowed: [cd]))
        XCTAssertEqual(CodeSigning.staticProblem(app: app, identifier: "com.example.fixture", allowed: ["00"]), "team")

        // 走默认的核验（不是开发版，不认放行名单）：不列出、不拉起
        XCTAssertTrue(mine(Accessories.installed()).isEmpty)
        XCTAssertEqual(mine(Accessories.installed(includeRejected: true)).first?.problem, "team")
        Accessories.launchResident()
        XCTAssertFalse(launched.contains("com.example.fixture"))

        // 签完以后改清单：签名坏了，放行名单也救不回来
        try writeManifest(app, accessory: "acme-fixture", bundleID: "com.example.fixture", version: "6.6")
        XCTAssertEqual(CodeSigning.staticProblem(app: app, identifier: "com.example.fixture"), "unsigned")
        XCTAssertEqual(CodeSigning.staticProblem(app: app, identifier: "com.example.fixture", allowed: [cd]), "unsigned")
    }

    private func cdhash(_ app: URL) throws -> String {
        var s: SecStaticCode?
        var info: CFDictionary?
        XCTAssertEqual(SecStaticCodeCreateWithPath(app as CFURL, SecCSFlags(), &s), errSecSuccess)
        XCTAssertEqual(SecCodeCopySigningInformation(s!, SecCSFlags(rawValue: kSecCSSigningInformation), &info), errSecSuccess)
        let d = try XCTUnwrap((info as? [String: Any])?[kSecCodeInfoUnique as String] as? Data)
        return d.map { String(format: "%02x", $0) }.joined()
    }

    private func run(_ tool: String, _ args: [String]) throws -> Int32 {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: tool)
        p.arguments = args
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        try p.run()
        p.waitUntilExit()
        return p.terminationStatus
    }
}
