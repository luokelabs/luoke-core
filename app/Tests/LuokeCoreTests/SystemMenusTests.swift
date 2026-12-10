import AppKit
import XCTest
#if canImport(LuokeWindow)
import LuokeWindow
#endif
@testable import LuokeCore

/// 顶部菜单里系统加的项跟着界面语言走（beta2.1-rc3：切英文后「编辑 显示 窗口 帮助」还是中文）
@MainActor
final class SystemMenusTests: XCTestCase {
    private func han(_ s: String) -> Bool { s.range(of: "\\p{Han}", options: .regularExpression) != nil }

    private func menu(_ title: String, _ items: [NSMenuItem]) -> NSMenuItem {
        let top = NSMenuItem(title: title, action: nil, keyEquivalent: ""), m = NSMenu(title: title)
        items.forEach(m.addItem)
        top.submenu = m
        return top
    }
    private func item(_ t: String) -> NSMenuItem { NSMenuItem(title: t, action: nil, keyEquivalent: "") }
    private func all(_ m: NSMenu) -> [String] { m.items.flatMap { [$0.title] + ($0.submenu.map { [$0.title] + all($0) } ?? []) } }

    func testBothWaysAndNested() {
        let bar = NSMenu(title: "")
        bar.addItem(menu("螺壳", [item("关于螺壳"), item("设置"), item("隐藏螺壳"), item("隐藏其他"), item("全部显示"), item("退出螺壳")]))
        bar.addItem(menu("编辑", [item("撤销"), .separator(), menu("自动填充", [item("联系人…"), item("密码…")]), item("开始听写…")]))
        bar.addItem(menu("窗口", [item("最小化"), menu("移动与调整大小", [item("左侧与四等分")]), item("移到“Studio Display”")]))
        let before = all(bar)
        SystemMenus.retitle(bar, english: true)
        XCTAssertEqual(all(bar), ["螺壳", "螺壳", "About Luoke", "Settings", "Hide Luoke", "Hide Others", "Show All", "Quit Luoke",
                                  "Edit", "Edit", "Undo", "", "AutoFill", "AutoFill", "Contacts…", "Passwords…", "Start Dictation…",
                                  "Window", "Window", "Minimize", "Move & Resize", "Move & Resize", "Left & Quarters", "Move to Studio Display"])
        SystemMenus.retitle(bar, english: false)
        XCTAssertEqual(all(bar), before)
    }

    /// 包里有 en.lproj 以后，英文系统上系统用英文写这几项，应用名还是中文的
    func testEnglishItemsWithTheChineseName() {
        let bar = NSMenu(title: "")
        bar.addItem(menu("螺壳", [item("About 螺壳"), item("Hide 螺壳"), item("Quit 螺壳"), item("螺壳")]))
        SystemMenus.retitle(bar, english: false)
        XCTAssertEqual(all(bar), ["螺壳", "螺壳", "关于螺壳", "隐藏螺壳", "退出螺壳", "螺壳"])
        for (i, t) in ["About 螺壳", "Hide 螺壳", "Quit 螺壳"].enumerated() { bar.items[0].submenu!.items[i].title = t }
        SystemMenus.retitle(bar, english: true)
        XCTAssertEqual(all(bar), ["螺壳", "螺壳", "About Luoke", "Hide Luoke", "Quit Luoke", "螺壳"])
    }

    #if canImport(LuokeWindow)
    /// SwiftUI 更新菜单时先写项的标题（有通知），再写子菜单的标题（没有通知），菜单栏上显示的是后一个：这一轮过后都要换回来
    func testTheBarFollowsWhenTheMenusAreRewritten() {
        let app = NSApplication.shared, kept = app.mainMenu
        let lang = L10n.choice
        defer { app.mainMenu = kept; L10n.choice = lang }
        L10n.choice = .en
        let bar = NSMenu(title: ""), edit = menu("编辑", [item("撤销")])
        bar.addItem(menu("螺壳", []))
        bar.addItem(edit)
        app.mainMenu = bar
        func settle() {
            let done = expectation(description: "这一轮过后")
            DispatchQueue.main.async { DispatchQueue.main.async { done.fulfill() } }
            wait(for: [done], timeout: 2)
        }
        SystemMenus.start()
        settle()
        edit.title = "编辑"
        edit.submenu?.title = "编辑"
        settle()
        XCTAssertEqual([edit.title, edit.submenu?.title], ["Edit", "Edit"])
    }
    #endif

    func testEveryPairGoesBack() {
        XCTAssertEqual(Set(SystemMenus.titles.values).count, SystemMenus.titles.count, "两个中文对着同一个英文，换不回来")
        for (zh, en) in SystemMenus.titles {
            XCTAssertFalse(han(en), en)
            XCTAssertEqual(SystemMenus.title(zh, english: true), en)
            XCTAssertEqual(SystemMenus.title(en, english: false), zh)
            XCTAssertEqual(SystemMenus.title(zh, english: false), zh)
            XCTAssertEqual(SystemMenus.title(en, english: true), en)
        }
    }

    /// 表里没有的（窗口名、别的应用的服务）照原样
    func testUnknownTitlesAreLeftAlone() {
        for t in ["某某商城的账单", "Safari", "", "移到", "Move to "] {
            XCTAssertEqual(SystemMenus.title(t, english: true), t)
            XCTAssertEqual(SystemMenus.title(t, english: false), t)
        }
    }

    /// 用词照系统自己的：和 AppKit 随系统带的表对一遍（表的位置或格式以后变了就跳过）
    func testTheWordsMatchTheSystems() throws {
        let path = "/System/Library/Frameworks/AppKit.framework/Resources/MenuCommands.loctable"
        guard let d = NSDictionary(contentsOfFile: path), let en = d["en"] as? [String: Any], let zh = d["zh_CN"] as? [String: Any]
        else { throw XCTSkip("系统里没有这张表") }
        var checked = 0
        for (k, v) in zh {
            guard let said = v as? String, let mine = SystemMenus.titles[said], let theirs = en[k] as? String else { continue }
            XCTAssertEqual(mine, theirs, said)
            checked += 1
        }
        XCTAssertGreaterThan(checked, 30)
    }
}
