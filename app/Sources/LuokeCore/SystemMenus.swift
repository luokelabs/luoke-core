import AppKit

/// 顶部菜单里系统自己加的项（编辑、显示、窗口、帮助，关于、隐藏、退出……）跟着界面语言走。
/// 系统按应用包声明的语言和系统的语言写这些字，不看界面选了什么：英文系统上选中文、中文系统上选英文都会对不上，重开也一样。
/// 这里按固定的对照表换标题：起来时换一遍，换语言时换一遍，系统或 SwiftUI 以后加项、改项时换那一项。
/// 表里没有的（窗口名、服务里别的应用的项）不动；不改系统的语言设置。
@MainActor
enum SystemMenus {
    static let appZh = "螺壳", appEn = "Luoke"

    /// 中文 → 英文，用词照系统自己的（AppKit 的 MenuCommands、SwiftUI 的 MainMenu）。末尾的「…」另外处理，表里不写
    static let titles: [String: String] = [
        "关于\(appZh)": "About \(appEn)", "设置": "Settings", "服务": "Services", "隐藏\(appZh)": "Hide \(appEn)",
        "隐藏其他": "Hide Others", "全部显示": "Show All", "退出\(appZh)": "Quit \(appEn)",
        "退出并关闭所有窗口": "Quit and Close All Windows", "退出并保留窗口": "Quit and Keep Windows",
        "文件": "File", "编辑": "Edit", "显示": "View", "窗口": "Window", "帮助": "Help", "\(appZh)帮助": "\(appEn) Help",
        "撤销": "Undo", "重做": "Redo", "剪切": "Cut", "拷贝": "Copy", "粘贴": "Paste", "粘贴并匹配样式": "Paste and Match Style",
        "删除": "Delete", "全选": "Select All", "自动填充": "AutoFill", "联系人": "Contacts", "密码": "Passwords",
        "信用卡": "Credit Card", "开始听写": "Start Dictation", "停止听写": "Stop Dictation", "表情与符号": "Emoji & Symbols",
        "进入全屏幕": "Enter Full Screen", "退出全屏幕": "Exit Full Screen", "显示边栏": "Show Sidebar", "隐藏边栏": "Hide Sidebar",
        "关闭": "Close", "关闭窗口": "Close Window", "全部关闭": "Close All", "最小化": "Minimize", "全部最小化": "Minimize All",
        "缩放": "Zoom", "全部缩放": "Zoom All", "填充": "Fill", "居中": "Center",
        "移动与调整大小": "Move & Resize", "全屏幕平铺": "Full Screen Tile", "从组中移除窗口": "Remove Window from Set",
        "二等分": "Halves", "四等分": "Quarters", "排列": "Arrange", "填充与排列": "Fill & Arrange",
        "左侧": "Left", "右侧": "Right", "顶部": "Top", "底部": "Bottom",
        "左上": "Top Left", "右上": "Top Right", "左下": "Bottom Left", "右下": "Bottom Right",
        "左侧与右侧": "Left & Right", "右侧与左侧": "Right & Left", "顶部与底部": "Top & Bottom", "底部与顶部": "Bottom & Top",
        "左侧与四等分": "Left & Quarters", "右侧与四等分": "Right & Quarters", "顶部与四等分": "Top & Quarters",
        "底部与四等分": "Bottom & Quarters", "恢复上一个大小": "Return to Previous Size",
        "屏幕左侧": "Left of Screen", "屏幕右侧": "Right of Screen", "整个屏幕": "Entire Screen",
        "将窗口平铺到屏幕左侧": "Tile Window to Left of Screen", "将窗口平铺到屏幕右侧": "Tile Window to Right of Screen",
        "替换平铺窗口": "Replace Tiled Window", "将窗口移到桌面": "Move Window to Desktop", "将窗口移回Mac": "Move Window Back to Mac",
        "前置全部窗口": "Bring All to Front", "排在前面": "Arrange in Front", "循环显示窗口": "Cycle Through Windows",
    ]
    private static let back = Dictionary(uniqueKeysWithValues: titles.map { ($1, $0) })
    private static var observers: [NSObjectProtocol] = []
    private static var pending = false

    /// 这个标题在这种语言下该写成什么；表里没有的照原样
    static func title(_ t: String, english: Bool) -> String {
        let dots = t.hasSuffix("…") ? "…" : ""
        let body = dots.isEmpty ? t : String(t.dropLast())
        if let said = (english ? titles : back)[body] { return said + dots }
        // 包里带着英文的弹窗说明（en.lproj）以后，英文系统上系统写的是「Quit 螺壳」：应用名没有英文的
        let named = body.replacingOccurrences(of: appZh, with: appEn)
        if named != body, let zh = back[named] { return (english ? named : zh) + dots }
        // 接了别的显示器：移到“Studio Display”
        if english, body.hasPrefix("移到“"), body.hasSuffix("”"), body.count > 4 { return "Move to " + body.dropFirst(3).dropLast() + dots }
        if !english, body.hasPrefix("Move to "), body.count > 8 { return "移到“" + body.dropFirst(8) + "”" + dots }
        return t
    }

    static func retitle(_ item: NSMenuItem, english: Bool) {
        let want = title(item.title, english: english)
        if want != item.title { item.title = want }
        guard let sub = item.submenu, sub !== NSApp?.servicesMenu else { return }       // 服务里是别的应用的项
        let name = title(sub.title, english: english)
        if name != sub.title { sub.title = name }           // 菜单栏上显示的是子菜单的标题
        retitle(sub, english: english)
    }

    static func retitle(_ menu: NSMenu, english: Bool) {
        for item in menu.items { retitle(item, english: english) }
    }

    /// 换成现在的界面语言（换语言的通知在主线程上来）
    nonisolated static func languageChanged() {
        MainActor.assumeIsolated {
            if let menu = NSApp.mainMenu { retitle(menu, english: ltEnglish) }
        }
    }

    /// 起来时调一次：换一遍，以后顶部菜单里加了、改了哪一项就换哪一项（换过的再来一次是同样的字，不会绕圈）
    nonisolated static func start() {
        MainActor.assumeIsolated { watch() }
        DispatchQueue.main.async { languageChanged() }
    }

    private static func watch() {
        languageChanged()
        guard observers.isEmpty else { return }
        for name in [NSMenu.didAddItemNotification, NSMenu.didChangeItemNotification] {
            observers.append(NotificationCenter.default.addObserver(forName: name, object: nil, queue: nil) { note in
                guard Thread.isMainThread, let menu = note.object as? NSMenu,
                      let at = note.userInfo?["NSMenuItemIndex"] as? Int else { return }
                MainActor.assumeIsolated {
                    guard inMainMenu(menu), menu.items.indices.contains(at) else { return }
                    retitle(menu.items[at], english: ltEnglish)
                    again()
                }
            })
        }
        // 整个菜单被换掉时（SwiftUI 重建）新菜单里的项是装好才挂上来的，没有上面的通知：变到最前面、点开菜单时再核一遍
        for name in [NSApplication.didBecomeActiveNotification, NSMenu.didBeginTrackingNotification] {
            observers.append(NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { note in
                MainActor.assumeIsolated {
                    if let menu = note.object as? NSMenu, menu !== NSApp.mainMenu { return }
                    languageChanged()
                }
            })
        }
    }

    /// SwiftUI 每次更新菜单都是先写项的标题，再写子菜单的标题；后一步没有通知，而菜单栏上显示的正是它，
    /// 所以等这一轮写完再核一遍。一轮里的多次通知只核一次
    private static func again() {
        guard !pending else { return }
        pending = true
        DispatchQueue.main.async {
            MainActor.assumeIsolated { pending = false }
            languageChanged()
        }
    }

    private static func inMainMenu(_ menu: NSMenu) -> Bool {
        var top = menu
        while let up = top.supermenu { top = up }
        return top === NSApp.mainMenu && menu !== NSApp.servicesMenu
    }
}
