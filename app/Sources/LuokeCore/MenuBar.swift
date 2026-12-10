import AppKit
import Combine
import SwiftUI

/// 菜单栏：单色海螺图标 + 菜单（luoke-brand ui/DESIGN.md §12，luoke-core#15）。
/// 用 NSStatusItem 而不是 SwiftUI MenuBarExtra：菜单要左边写是什么、右边右对齐写现在的值，MenuBarExtra 的菜单样式做不到。
/// 图标五种、都不动（10-23）：见 HubModel.lightState。
final class MenuBar: NSObject, NSMenuDelegate {
    static let shared = MenuBar()
    private var item: NSStatusItem?
    private let menu = NSMenu()
    private var subs: Set<AnyCancellable> = []
    private var shownIcon = ""
    private var menuOpen = false
    private var model: HubModel { HubModel.shared }

    func install() {
        let it = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        it.button?.toolTip = LT("螺壳")
        menu.delegate = self
        menu.autoenablesItems = false
        it.menu = menu
        item = it
        model.$status.combineLatest(model.$hubError, model.$updateFound).receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.statusChanged() }.store(in: &subs)
        // 安全输入被别的程序占着（luoke-ime#18）：菜单里写明，鼠标停在图标上也看得到
        SecureInputWatch.shared.$holder.receive(on: RunLoop.main)
            .sink { [weak self] h in
                self?.showToolTip(holder: h)
                if self?.menuOpen == true { self?.rebuild() }
            }.store(in: &subs)
        SecureInputWatch.shared.start()
        statusChanged()
    }

    private func showToolTip(holder: String?) {
        item?.button?.toolTip = holder.map { LT("螺壳") + "\n" + SecureInput.hint(holder: $0) } ?? LT("螺壳")
    }

    /// 用户换了界面语言：菜单每次打开时现拼，只有图标的悬停提示是存着的
    func languageChanged() { showToolTip(holder: SecureInputWatch.shared.holder) }

    /// 退出时先拿掉图标（之后还要等各进程收尾）
    func remove() {
        subs.removeAll()
        if let it = item { NSStatusBar.system.removeStatusItem(it) }
        item = nil
    }

    private func statusChanged() {
        setIcon(model.lightState)
        if menuOpen { rebuild() }
    }

    /// 主窗口那边的急事变了（AgentCore）：图标的小点跟着变
    func refreshIcon() { statusChanged() }

    // MARK: 图标


    private func setIcon(_ state: String) {
        // 有急事没处理（主窗口的「今天」最上面那几件）：图标多一个小点。出错的图标本来就带点，不再加
        let dot = state != "error" && MainWindow.wantsDot
        let key = dot ? state + "+dot" : state
        guard key != shownIcon else { return }
        shownIcon = key
        item?.button?.image = dot ? Self.dotted(state) : Self.icon(state)
    }

    /// 带小点的图标：原图右下角加一个红色实心圆（负责人 11-16：要用户马上看的用红色，放右下角；以前是右上角的黑点，
    /// 像图标头上长了一块）。红点要有颜色，所以不是模板图：图标自己照菜单栏当时的深浅用标签色画，红点周围留一圈空
    static func dotted(_ name: String) -> NSImage? {
        if let i = iconCache[name + "+dot"] { return i }
        guard let base = icon(name) else { return nil }
        let img = NSImage(size: base.size, flipped: false) { rect in
            base.draw(in: rect)
            NSColor.labelColor.set()
            rect.fill(using: .sourceAtop)                       // 模板图染成当时的标签色（随菜单栏深浅）
            let dot = NSRect(x: rect.maxX - 7, y: rect.minY, width: 7, height: 7)
            NSGraphicsContext.current?.compositingOperation = .destinationOut
            NSBezierPath(ovalIn: dot.insetBy(dx: -1.5, dy: -1.5)).fill()     // 红点周围挖一圈，和图标分开
            NSGraphicsContext.current?.compositingOperation = .sourceOver
            NSColor.systemRed.setFill()
            NSBezierPath(ovalIn: dot).fill()
            return true
        }
        img.isTemplate = false
        img.accessibilityDescription = LT("螺壳：有急事")
        iconCache[name + "+dot"] = img
        return img
    }

    private static var iconCache: [String: NSImage] = [:]

    /// 18×18 pt 单色模板图，1x 和 @2x 两张都放进去，系统随菜单栏深浅染色
    static func icon(_ name: String) -> NSImage? {
        if let i = iconCache[name] { return i }
        let img = NSImage(size: NSSize(width: 18, height: 18))
        for suffix in ["", "@2x"] {
            if let rep = LKAsset.image("menubar/\(name)\(suffix).png")?.representations.first {
                rep.size = NSSize(width: 18, height: 18)
                img.addRepresentation(rep)
            }
        }
        guard !img.representations.isEmpty else { return NSImage(systemSymbolName: "circle", accessibilityDescription: LT("螺壳")) }
        img.isTemplate = true
        img.accessibilityDescription = LT("螺壳")
        iconCache[name] = img
        return img
    }

    // MARK: 菜单

    func menuNeedsUpdate(_ menu: NSMenu) { rebuild() }
    func menuWillOpen(_ menu: NSMenu) { menuOpen = true }
    func menuDidClose(_ menu: NSMenu) { menuOpen = false }

    private func rebuild() {
        menu.removeAllItems()
        let m = model
        // 出错时写原因，给重启和导出两条路
        if m.unreachable {
            add(text(LT("出错了")))
            add(text(m.hubExit.map { LT("螺壳进程退出了（\($0)）") } ?? m.hubError ?? LT("连不上螺壳进程")))
            errorActions()
        } else if let st = m.status {
            if st.state == .error {
                add(text(LT("出错了")))
                let why = st.engineProblems     // 熔断那句和真正的原因都写：只写熔断，退出码和日志路径就看不到了
                if why.isEmpty { add(text(LT("引擎没在运行"))) } else { why.forEach { add(text($0)) } }
                errorActions()
            } else {
                add(text(st.state == .starting ? st.stateValue : "\(st.stateValue) · \(ModelName.display(st.loaded ?? st.base ?? "—"))"))
                if let p = st.backgroundPaused { add(text(p)) }
            }
        } else {
            add(text(LT("启动中")))
        }
        if let h = SecureInputWatch.shared.holder { add(text(SecureInput.hint(holder: h))) }
        menu.addItem(.separator())
        // 主窗口那边的几项（luoke-core#68）：急事（有才列）、打开螺壳、暂停提醒一小时
        let agentItems = MainWindow.menuItems()
        if !agentItems.isEmpty {
            agentItems.forEach(add)
            menu.addItem(.separator())
        }
        if Memory.bundled { add(action(LT("记忆")) { Memory.open() }) }
        for b in BundledApps.all where b.opens {       // 收进来的应用没有自己的图标，从这里打开
            if let m = b.manifest, b.enabled { add(action(LT(LTText(stringLiteral: m.name))) { b.open() }) }   // 清单里是中文名，查主窗口的表
        }
        if AppsWindow.updatable().isEmpty {
            add(action(LT("应用")) { AppsWindow.show() })
        } else {
            add(row(LT("应用"), LT("有新版本"), bold: true) { AppsWindow.show() })
        }
        add(action(LT("设置")) { SettingsWindow.show() })
        if m.updateFound != nil {      // 点开照样现查：自动检查找到的那一版之后可能又发了新的
            add(row(LT("检查更新"), LT("有新版本"), bold: true) { Updater.show() })
        } else {
            add(action(LT("检查更新")) { Updater.show() })
        }
        menu.addItem(.separator())
        let quit = action(LT("退出螺壳")) { NSApp.terminate(nil) }
        quit.keyEquivalent = "q"
        add(quit)
    }

    private func add(_ i: NSMenuItem) { menu.addItem(i) }

    private func errorActions() {
        add(action(LT("重新启动螺壳")) { HubModel.shared.restartHub() })
        add(action(LT("导出诊断信息")) { Diagnostics.export(model: HubModel.shared) })
    }

    /// 左边是什么、右边右对齐的值（灰；有新版本时加粗、不用红色）
    /// 「名称：值」左对齐（10-22 定，brand DESIGN.md §12：右对齐的值停在系统给子菜单箭头留的那一列左边，和箭头之间空一大截）。
    /// 名称正常颜色，值灰色；只有「有新版本」加粗、用正常颜色
    private func row(_ label: String, _ value: String, bold: Bool = false, run: (() -> Void)? = nil) -> NSMenuItem {
        let i = run.map { action(label, $0) } ?? NSMenuItem(title: label, action: nil, keyEquivalent: "")
        let font = NSFont.menuFont(ofSize: 0)
        let s = NSMutableAttributedString(string: label + LT("："), attributes: [.font: font])
        s.append(NSAttributedString(string: value, attributes: [
            .font: bold ? NSFont.boldSystemFont(ofSize: font.pointSize) : font,
            .foregroundColor: bold ? NSColor.labelColor : NSColor.secondaryLabelColor,
        ]))
        i.attributedTitle = s
        i.isEnabled = true          // 只读的行也不灰：值要看得清；没有 action，点了什么都不做
        return i
    }

    /// 只读的一行：系统的不可点样式（灰），点不了就该看起来点不了
    private func text(_ t: String) -> NSMenuItem {
        let i = NSMenuItem(title: t, action: nil, keyEquivalent: "")
        i.isEnabled = false
        return i
    }

    private func action(_ title: String, _ run: @escaping () -> Void) -> NSMenuItem {
        let i = NSMenuItem(title: title, action: #selector(Handler.fire(_:)), keyEquivalent: "")
        let h = Handler(run)
        i.target = h
        i.representedObject = h        // 菜单项持有 handler（target 是弱引用）
        return i
    }

    private final class Handler: NSObject {
        let run: () -> Void
        init(_ run: @escaping () -> Void) { self.run = run }
        @objc func fire(_ sender: Any?) { run() }
    }
}

/// 设置：带主窗口的这一份翻到主窗口的「设置」；没带的开一个窗口放 SettingsView（菜单栏不再是 SwiftUI 场景，SettingsLink 用不了）
enum SettingsWindow {
    static var window: NSWindow?

    static func show() {
        // 设置画在主窗口里，不另开「螺壳设置」窗口。
        // 菜单栏的「设置」、⌘,、找不到菜单栏图标时那一页的「设置」都经这里
        if MainWindow.showSettings() { return }
        if let w = window, w.isVisible { Uninstall.bringFront(w); return }
        let host = NSHostingController(rootView: SettingsView().environmentObject(HubModel.shared))
        let w = NSWindow(contentViewController: host)
        w.title = LT("螺壳设置")
        w.styleMask = [.titled, .closable]
        w.center()
        w.isReleasedWhenClosed = false
        window = w
        AppWindows.track(w)
        Uninstall.bringFront(w)
    }
}
