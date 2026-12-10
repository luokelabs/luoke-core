// 首次运行流程（V1 §6）：预检 → 勾选配件 → 一屏同意 → 下载安装 → 冒烟检查 → 登录项 → 启动常驻配件。
// 有发布清单（Resources/release.json）就按清单：列清单里的配件、算大小、让主控下载模型 / 引擎包 / 配件 .app 并装到位；
// 没有清单（开发版）就从本机来源目录（LUOKE_MODEL_SOURCE，默认 ~/.omlx/models）放模型链接、只认已经在 ~/Applications 的配件。
// 安装器按文件名预选一个配件（Installer.preselect）；主控已装、首次运行已走过时，再运行某个安装器就只走"加装"：勾选 → 同意 → 下载安装 → 启动。
import AppKit
import SwiftUI
import UserNotifications

struct AccessoryChoice: Identifiable {
    let id: String          // 配件标识
    let name: String
    let bundleID: String
    let type: String        // app / component / input-method
    let memory: Bool
    let size: Int64         // 清单里的 zip 大小（没有清单时 0）
    let installed: Bool
    let unavailable: String?   // 这台 Mac 装不了的原因（例如 需要 macOS 26），非空就不能勾
    var selected: Bool
}

enum FirstRun {
    static let doneKey = "firstRunDone"

    static func needed() -> Bool {
        // 开发版（`tools/dev_app.sh` 带 DEV_FIRST_RUN=0 起的）跳过一次就记下：给了权限 macOS 让它退出、再从访达打开时
        // 不带这个变量，以前又从首次运行开始（负责人 11-23）。开发版有自己的 bundle id，记在它自己的设置里，不影响正式版
        if ProcessInfo.processInfo.environment["LUOKE_SKIP_FIRST_RUN"] == "1" {
            UserDefaults.standard.set(true, forKey: doneKey)
            return false
        }
        return !UserDefaults.standard.bool(forKey: doneKey)
    }

    static var window: NSWindow?
    static let hostID = "first-run"
    /// 首次运行正画在主窗口里（带主窗口的这一份占整个窗口）
    static var showing: Bool { MainWindow.showing(hostID) }
    /// 首次运行开着：主窗口里的，或者自己的窗口
    static var isOpen: Bool { showing || window?.isVisible == true }

    static func show(preselect: String? = nil) { present(FirstRunModel(preselect: preselect), title: LT("欢迎使用螺壳")) }

    /// 主控已装好、首次运行已走过：再运行某个应用的安装器，在「应用」窗口那一行里装
    static func showAdd(accessory: String) { AppsWindow.install(accessory) }

    private static func present(_ model: FirstRunModel, title: String) {
        if let w = window, w.isVisible { w.close() }
        // 带主窗口：占整个主窗口，走完才露出「今天」。关掉主窗口和原来关掉这个窗口一样，再打开螺壳回到这里
        // 整窗没有走不开的（canLeave 都没给），不会是 busy
        if MainWindow.present(hostID, title: title, style: .takeover, { FirstRunView(m: model) }) != .noWindow { return }
        let host = NSHostingController(rootView: FirstRunView(m: model))
        let w = NSWindow(contentViewController: host)
        w.title = title
        w.styleMask = [.titled, .closable]
        // 规范：首次安装窗口 760×540，不可调整大小
        w.setContentSize(NSSize(width: 760, height: 540))
        w.center()
        w.isReleasedWhenClosed = false
        window = w
        AppWindows.track(w)        // 开着时在程序坞和 ⌘Tab 里（#20）
        Uninstall.bringFront(w)
    }

    /// 到了完成页就记下（这一轮没装上的、输入法要不要出那一块）；点「完成」时删掉。首次运行重开时据此直接回完成页
    static let reachedDoneKey = "firstRunReachedDone"

    struct ReachedDone: Equatable {
        let failed: [String]
        let inputMethod: Bool
    }

    static func saveReachedDone(failed: [String], inputMethod: Bool, defaults: UserDefaults = .standard) {
        defaults.set(["failed": failed, "inputMethod": inputMethod], forKey: reachedDoneKey)
    }

    static func reachedDone(defaults: UserDefaults = .standard) -> ReachedDone? {
        guard let o = defaults.dictionary(forKey: reachedDoneKey) else { return nil }
        return ReachedDone(failed: o["failed"] as? [String] ?? [], inputMethod: o["inputMethod"] as? Bool ?? false)
    }

    static func finish() {
        UserDefaults.standard.set(true, forKey: doneKey)
        HelperOffer.markOffered(BundledApps.all.map { $0.accessory })     // 完成页上问过开启搜索和扫描：以后不再补问
        UserDefaults.standard.removeObject(forKey: reachedDoneKey)
        window?.close()
        // 主窗口是为首次运行开的、用户又没自己打开螺壳：和原来一样关掉（#112）；要开的停在「今天」
        MainWindow.endSetup(hostID, keepOpen: MainWindow.openAfterSetup)
        MainWindow.showAfterSetup()      // 用户打开螺壳时该开的主窗口：首次运行走完再开（#112）
    }
}

private final class AnswerSlot<T>: @unchecked Sendable {
    let lock = NSLock()
    let done = DispatchSemaphore(value: 0)
    var value: T?
    var closed = false
}

final class FirstRunModel: ObservableObject {
    enum Step: String { case preflight, accessories, consent, fetching, smoke, done }
    @Published var step: Step = .preflight {
        didSet {
            FirstRunModel.mark(step.rawValue)
            guard step == .done else { return }
            if upgrade == nil && !FirstRunModel.previewing { FirstRun.saveReachedDone(failed: failed, inputMethod: installedInputMethod) }
            prepareInputMethod()
            watchNotifications()
        }
    }
    @Published var inputMethodState = "" {   // 输入法 --status 的 state；空 = 还没看
        didSet { if inputMethodState == "ready" && oldValue != "ready" { tutorialStep = nil } }   // 加上了就退出图文教程；别的状态变化不打断（11-02 16 GB 测试机：点「打开键盘设置」时教程自己关了）
    }
    @Published var tutorialStep: Int?          // 完成页的图文教程看到第几步；nil = 没在看
    @Published var tryText = ""
    @Published var refocusTry = 0               // 「切换到螺壳」切过去以后加一：试打框松开焦点再拿回来，让这个进程重新接上输入法（见 selectInputMethod）
    @Published var selectFailed = false          // 「切换到螺壳」没切过去（--select 退出码 3）
    @Published var reregistered = false          // 重新登记过一次了：还切不过去就只能注销重新登录（luoke-ime#15，10-22 复验：同一登录会话里点几次都不行）
    @Published var reregistering = false
    static var otherIMECopies = 0               // --status 报的别的副本数
    /// 完成页上各应用的通知状态（10-20：开发机上邮件助手的通知一直被系统拒，下午的提醒全没看到，测试者也会这样默默收不到）
    /// exe 是 nil：螺壳自己（收进来的应用、agent 核心都以螺壳的名义发通知）
    struct NotifyRow: Identifiable { let id: String; let name: String; let bundleID: String; let exe: URL?; var state: String }
    @Published var notifyRows: [NotifyRow] = []
    private var notifyTimer: Timer?
    private var inputMethodTimer: Timer?
    static let timelineKey = "firstRunTimeline"

    /// 每一步到达的时刻记进 UserDefaults（只有步骤名和时间，诊断信息里带上：估计测试者卡在哪一步、各步多久）
    static func mark(_ step: String) {
        var t = UserDefaults.standard.array(forKey: timelineKey) as? [[String: Any]] ?? []
        t.append(["step": step, "at": Date().timeIntervalSince1970])
        UserDefaults.standard.set(t, forKey: timelineKey)
    }
    @Published var tierText = ""
    @Published var expectText = ""   // 按内存档和芯片照实说体验（顶层 ADR 0017）
    @Published var diskText = ""
    @Published var preflightOK = false
    @Published var accessories: [AccessoryChoice] = []
    @Published var plan: [PlanRow] = []           // 要取的东西：名字、版本、大小
    @Published var releaseNotes = ""              // 升级页的「这一版有什么不同」：和检查更新窗口同一份（发布页的更新说明，brand #15）
    var planLabels: [String: PlanRow] = [:]       // 清单项名字 → 那一行（下载页逐项显示用）
    var fetchStarted: Date?
    var previewDownloads: [String: [String: Any]]?   // 截图用的示例下载状态
    @Published var liveDownloads: [String: [String: Any]] = [:]   // 主控 /status 里这一轮的下载状态（升级卡片显示进度用）
    @Published var planNames: [String] = []        // 交给主控下载的清单项名字
    @Published var progress = ""
    @Published var error: String?
    private var diskError: String?             // 磁盘不够时报的那句
    @Published var installedInputMethod = false
    @Published var failedReasons: [String: String] = [:]   // 没下下来的那几项为什么：主控照实分清"服务器上没有"、"连不上"、"核对不过"（10-19）
    @Published var failed: [String] = []           // 这轮没下下来 / 没装上的清单项（主控报 failed）：检查页给"重试"，完成页照实说
    let preselect: String?
    let upgrade: (from: String, to: String)?       // 升级模式：主控本体已换好，这里只更新应用 / 引擎 / 模型
    var tier: String = "128"
    var memoryTier: String = "128"
    @Published var tierChoices: [Manifests.TierChoice] = []   // 大内存机器：「完整」/「省空间」（issue luoke-core#2）
    @Published var chosenTier: String = "" { didSet { if !chosenTier.isEmpty { tier = chosenTier; refreshTierText() } } }

    init(preselect: String?, upgrade: (from: String, to: String)? = nil) {
        self.preselect = preselect
        self.upgrade = upgrade
        if upgrade == nil { FirstRunModel.mark("preflight") }
        if let up = upgrade, !FirstRunModel.previewing {
            DispatchQueue.global().async { [weak self] in
                let notes = Updater.notes(for: up.to)
                DispatchQueue.main.async { self?.releaseNotes = notes }
            }
        }
    }

    static var previewing = false

    /// 要装输入法、废纸篓里又有同 bundle id 的旧副本吗（只看开头一层，不读内容以外的东西）
    var oldIMEInTrash: Bool {
        guard let ime = accessories.first(where: { $0.type == "input-method" && $0.selected && !$0.installed }) else { return false }
        let trash = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".Trash")
        let items = (try? FileManager.default.contentsOfDirectory(at: trash, includingPropertiesForKeys: nil)) ?? []
        return items.contains { $0.pathExtension == "app" && Bundle(url: $0)?.bundleIdentifier == ime.bundleID }
    }
    static let minMemGB = 16
    var memTooLow: Bool { upgrade == nil && Diagnostics.memGB() < FirstRunModel.minMemGB }

    func preflight() {
        let mem = Diagnostics.memGB()
        memoryTier = Manifests.tierFor(memGB: mem)     // 档的分界只在配方 tiers 表里有一份（2026-10-16 自查：原来这里另写了一份）
        // 加装 / 升级时档以主控现在用的为准（用户可能选过省空间）；首次运行给选
        tier = upgrade != nil ? (HubModel.shared.status?.tier ?? Manifests.chosenTier(memGB: mem) ?? memoryTier) : (Manifests.chosenTier(memGB: mem) ?? memoryTier)
        tierChoices = upgrade != nil ? [] : Manifests.tierChoices(memGB: mem)
        if tierChoices.count > 1, chosenTier.isEmpty { chosenTier = tier }
        refreshTierText()
        // 引擎包要求的 macOS（清单项 engine.min_macos，发布脚本按包里的 Mach-O 算出；oMLX 0.7.0 的 mlx 要 26.2）：不够就不往下走
        if let eng = Manifests.items()["engine"], let minOS = eng["min_macos"] as? String, !Manifests.macOSSatisfies(minOS) {
            preflightOK = false
            let v = ProcessInfo.processInfo.operatingSystemVersion
            error = LT("引擎需要 macOS \(minOS) 或更新，这台 Mac 是 \(v.majorVersion).\(v.minorVersion)；请先升级系统。")
        }
        // 内存低于最低档就不往下走（10-22 定，样板 first-mem）：v1 最低是 16 GB 档，8 GB 的 Mac 跑不动底座
        // （DESIGN 里 8 GB 只跑专用模型是以后的事）。加装、升级时主控已经装着，不拦
        if memTooLow {
            preflightOK = false
            error = LT("这台 Mac 只有 \(mem) GB 内存，跑不动螺壳的模型。螺壳需要 \(FirstRunModel.minMemGB) GB 或更多内存。")
        }
        loadAccessories()
        // 升级：这台 Mac 的情况不用再看一遍，直接到"要更新的"（步骤条第一步就叫这个；10-21 负责人升级时停在了"先看看这台 Mac"）
        if upgrade != nil && preflightOK && step == .preflight {
            applyTierChoice()
            makePlan()
            step = .consent
        }
        // 上次已经装好、到了完成页，螺壳又重开了（开完全磁盘访问时系统让它退出重开）：直接回完成页，不再从第 1 步点一遍
        if upgrade == nil && step == .preflight, let saved = FirstRun.reachedDone() {
            failed = saved.failed
            installedInputMethod = saved.inputMethod
            step = .done
        }
    }

    func refreshTierText() {
        let mem = Diagnostics.memGB()
        tierText = LT("内存 \(mem) GB → \(tier) GB 档") + (tier != memoryTier ? LT("（选了省空间；按 \(memoryTier) GB 档也行）") : "")
        expectText = FirstRunModel.expectations(tier: tier, chip: Diagnostics.sysctl("machdep.cpu.brand_string"))
        // 磁盘按选的档重算（审查 2026-10-17：之前改选省空间不重算，空间不够装"完整"的人解不开灰掉的"继续"）
        let free = (try? URL(fileURLWithPath: NSHomeDirectory()).resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey]).volumeAvailableCapacityForImportantUsage) ?? 0
        diskText = "可用磁盘 " + Diagnostics.humanSize(free)
        let need = Manifests.diskNeeded(tier: tier)    // 按清单里本档要下的东西算，不另写一份数字
        let diskOK = upgrade != nil || free > need      // 升级时模型多半已经在了，不按整档的数字拦
        let diskMsg = LT("磁盘可用空间不到 \(Diagnostics.humanSize(need))，装不下引擎和模型。") + (tierChoices.count > 1 && tier == memoryTier ? LT("可以改选「省空间」。") : "")
        if diskOK {
            if let d = diskError, error == d { error = nil }     // 只清自己报的那句（字跟界面语言走，不再按中文开头认）
            preflightOK = error == nil
        } else {
            preflightOK = false
            diskError = diskMsg
            error = diskMsg
        }
    }

    /// 首次运行选了档：主控还没起，直接写进它的设置；选的就是内存算的档就不写
    func applyTierChoice() {
        guard tierChoices.count > 1 else { return }
        Manifests.writeChosenTier(tier == memoryTier ? nil : tier)
    }

    /// 可装的配件：有清单就按清单（标出已装的），没有就列已知的两个
    func loadAccessories() {
        if FirstRunModel.previewing { return }      // --render-ui：用截图里给的假数据，不读这台 Mac 上装了什么
        let installedIDs = Set(Accessories.installed().map { $0.accessory })
        var found: [AccessoryChoice] = []
        let fromManifest = Manifests.accessories().filter { $0.type != "component" }    // 组件配件（记忆）随声明"读写记忆"的配件装，不单列
        if !fromManifest.isEmpty {
            for a in fromManifest {
                let installed = installedIDs.contains(a.id)
                let unavailable: String? = Manifests.macOSSatisfies(a.minMacOS) ? nil : LT("需要 macOS \(a.minMacOS ?? "") 或更新；这台 Mac 是 \(ProcessInfo.processInfo.operatingSystemVersion.majorVersion)")
                let selected = unavailable == nil && (preselect == nil ? !installed : (a.id == preselect && !installed))
                found.append(AccessoryChoice(id: a.id, name: a.name, bundleID: a.bundleID, type: a.type, memory: a.memory, size: a.size, installed: installed, unavailable: unavailable, selected: selected))
            }
        } else {
            let known = [("luoke-mail", LT("螺壳邮件助手"), "ai.luoke.mail", "app", true), ("luoke-ime", LT("螺壳输入法"), "ai.luoke.inputmethod.Luoke", "input-method", true)]
            for (id, name, bid, type, mem) in known {
                let installed = installedIDs.contains(id)
                found.append(AccessoryChoice(id: id, name: name, bundleID: bid, type: type, memory: mem, size: 0, installed: installed, unavailable: nil, selected: preselect == nil ? true : id == preselect))
            }
        }
        accessories = found
    }

    /// 照实说这台 Mac 能有什么体验：文字只在配方的 expectations 块里维护一份（顶层 ADR 0017；2026-10-16 自查后从代码里挪出去）。
    /// 芯片类别只用来挑预计的那句（M1 / 基础款 / Pro 以上）；慢不慢最终由主控装好后实测。记忆的"这一档不从打字里归纳"按配方里该任务支持的档来。
    static func expectations(tier: String, chip: String) -> String {
        let recipe = Manifests.recipe() ?? [:]
        let exp = recipe["expectations"] as? [String: Any] ?? [:]
        var lines = ((exp["tiers"] as? [String: Any])?[tier] as? [String]) ?? []
        if let typing = (recipe["tasks"] as? [String: Any])?["luoke-mem.typing"] as? [String: Any],
           let tiers = typing["tiers"] as? [String], !tiers.contains(tier), let note = exp["typing_unsupported"] as? String {
            lines.append(note)
        }
        let pro = chip.contains("Pro") || chip.contains("Max") || chip.contains("Ultra")
        let m1 = chip.contains("M1 ") || chip.hasSuffix("M1")
        if let ime = exp["ime"] as? [String: String], let line = ime[m1 ? "m1" : (pro ? "pro" : "base")] {
            lines.append(line)
        }
        return lines.map { LT(LTText(stringLiteral: $0)) }.joined(separator: "\n")     // 配方里是中文，查主窗口的表
    }

    /// 一屏说清要下载什么：本档的模型（还没有的）、引擎包（没装的）、勾选的配件、随之要装的螺壳记忆
    /// 确认页、升级页的一行：名字（粗）、版本或型号（灰）、大小（右）——样板的写法（10-21 #15）
    struct PlanRow { let name: String; let detail: String; let size: String }

    private func engineLabel() -> String {
        let pkg = Manifests.enginePackage()
        return "\(pkg.name) \(pkg.version)"
    }

    /// 这一档的底座模型（配方 assignment[档].base）；别的都是专用模型（打分、嵌入）
    private func modelRow(_ m: String) -> PlanRow {
        let base = ((Manifests.recipe()?["assignment"] as? [String: Any])?[tier] as? [String: Any])?["base"] as? String
        return PlanRow(name: m == base ? LT("底座模型") : LT("专用模型"), detail: ModelName.display(Manifests.modelDir(m) ?? m), size: Diagnostics.humanSize(Manifests.itemSize(m)))
    }

    func makePlan() {
        var p: [PlanRow] = []
        var names: [String] = []
        if let up = upgrade, Manifests.hasRelease {
            // 升级：只补引擎包没装的（版本变了就是没装）、本档还没有的模型；数据和已有的模型不动。
            // 应用不在这里换（早会 #13：螺壳和应用各自升级）：有新版的在「应用」页里单独升，旧版照常能用（主控不核配件版本）
            p.append(PlanRow(name: LT("螺壳"), detail: "\(up.from) → \(up.to)", size: LT("已换好")))
            if !Manifests.engineInstalled(), Manifests.items()["engine"] != nil {
                p.append(PlanRow(name: LT("推理引擎"), detail: engineLabel(), size: Diagnostics.humanSize(Manifests.itemSize("engine"))))
                names.append("engine"); planLabels["engine"] = p.last
            }
            for m in Manifests.modelsFor(tier: tier) where !Manifests.modelInstalled(m) {
                p.append(modelRow(m))
                names.append(m); planLabels[m] = p.last
            }
            plan = p
            planNames = names.sorted { (planKind($0), Manifests.itemSize($0)) < (planKind($1), Manifests.itemSize($1)) }
            return
        }
        if Manifests.hasRelease {
            p.append(PlanRow(name: LT("螺壳"), detail: Updater.myRelease, size: LT("已装好")))
            if !Manifests.engineInstalled(), Manifests.items()["engine"] != nil {
                p.append(PlanRow(name: LT("推理引擎"), detail: engineLabel(), size: Diagnostics.humanSize(Manifests.itemSize("engine"))))
                names.append("engine"); planLabels["engine"] = p.last
            }
            for m in Manifests.modelsFor(tier: tier) where !Manifests.modelInstalled(m) {
                p.append(modelRow(m))
                names.append(m); planLabels[m] = p.last
            }
            let selected = accessories.filter { $0.selected && !$0.installed }
            let byID = Dictionary(Manifests.accessories().map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
            for a in selected {
                p.append(PlanRow(name: LT(LTText(stringLiteral: a.name)), detail: byID[a.id]?.version ?? "", size: Diagnostics.humanSize(a.size)))
                names.append(a.id); planLabels[a.id] = p.last
            }
            let installedIDs = Set(Accessories.installed().map { $0.accessory })
            if selected.contains(where: { $0.memory }) || accessories.contains(where: { $0.installed && $0.memory }),
               let mem = Manifests.accessories().first(where: { $0.type == "component" }), !installedIDs.contains(mem.id), !names.contains(mem.id) {
                p.append(PlanRow(name: LT(LTText(stringLiteral: mem.name)), detail: mem.version, size: Diagnostics.humanSize(mem.size)))
                names.append(mem.id); planLabels[mem.id] = p.last
            }
        } else {
            if Manifests.bundledEngineMatches() {
                p.append(PlanRow(name: LT("推理引擎"), detail: engineLabel(), size: LT("已装好")))
            } else {
                p.append(PlanRow(name: LT("推理引擎"), detail: Manifests.enginePackage().name + LT("（开发版：用本机已装的）") + (Manifests.engineProblem().map { "——\($0)" } ?? ""), size: "—"))
            }
            let base = tier != "128" ? ("Qwen3.5-9B-4bit", "5.8 GB") : ("gemma-4-26b-a4b-it-8bit", "26 GB")
            p.append(PlanRow(name: LT("底座模型"), detail: ModelName.display(base.0), size: base.1))
            if accessories.contains(where: { $0.selected && $0.id == "luoke-ime" }) { p.append(PlanRow(name: LT("专用模型"), detail: ModelName.display("Qwen3.5-0.8B-Base-4bit"), size: "0.5 GB")) }
        }
        plan = p
        // 顺序：应用 .app（几十 MB，装好就打开，测试者可以趁模型下载时连邮箱）→ 引擎包 → 模型（小的先）
        planNames = names.sorted { (planKind($0), Manifests.itemSize($0)) < (planKind($1), Manifests.itemSize($1)) }
    }

    private func planKind(_ n: String) -> Int {
        guard let it = Manifests.items()[n], let k = it["kind"] as? String else { return 2 }
        return k == "accessory" ? 0 : (k == "engine" ? 1 : 2)
    }

    var totalText: String {
        guard Manifests.hasRelease else { return "" }
        let total = planNames.reduce(Int64(0)) { $0 + Manifests.itemSize($1) }
        return total > 0 ? LT("合计 ") + Diagnostics.humanSize(total) + LT("（按 20 MB/s 约 \(max(1, total / (20 << 20) / 60)) 分钟）") : ""
    }

    /// "下载"一步：有发布清单就让主控按清单真下载并安装；没有就退回开发版的办法——从本机来源目录放符号链接。
    func fetch() {
        fetchStarted = Date()
        step = .fetching
        let fm = FileManager.default
        try? fm.createDirectory(atPath: AppInfo.modelDir, withIntermediateDirectories: true)
        installedInputMethod = FirstRunModel.showsInputMethod(accessories, upgrade: upgrade != nil)
        if Manifests.hasRelease {
            progress = LT("螺壳正在按发布清单下载…")
            if upgrade == nil { HubModel.shared.startHub() }
            let names = planNames      // 升级只补引擎和模型，不换应用（应用在「应用」窗口里各自升级），所以这里不用先结束应用
            DispatchQueue.global().async { self.driveDownloads(names: names) }
            return
        }
        linkFromSource()
        step = .smoke
        HubModel.shared.startHub()     // 现在起主控：它会做冒烟检查，下一步等结果
    }

    /// 经主控下载：POST /downloads {"names": [...]}，然后看 /status 里的进度，直到都完成（主控下完会自己重启引擎、做冒烟检查）。
    private func driveDownloads(names: [String]) {
        let client = HubModel.shared.client
        var started = false
        var refusal: String?
        for _ in 0..<60 {
            do { _ = try client.request("POST", "/downloads", body: ["names": names]); started = true; break }
            catch let e as HubError where e.code == "unsupported" || e.code == "invalid_request" {
                refusal = e.message   // 主控明确拒绝了（例如开发构建没有发布清单）：不用再等，把原因原样给用户（luokelabs/luoke-core#1）
                break
            } catch { Thread.sleep(forTimeInterval: 2) }
        }
        guard started else {
            DispatchQueue.main.async { self.progress = refusal ?? LT("螺壳没接下载请求（看 app.log）"); self.step = .smoke }
            return
        }
        if names.isEmpty {
            DispatchQueue.main.async { self.progress = LT("没有要下载的"); self.step = .smoke }
            return
        }
        var opened = Set<String>()
        var last: [String: Any] = [:]
        while true {
            Thread.sleep(forTimeInterval: 1)
            guard let (_, st) = try? client.request("GET", "/status"), let dl = st["downloads"] as? [String: [String: Any]] else { continue }
            last = st
            var lines: [String] = []
            var allDone = true
            for name in names {
                guard let d = dl[name] else { allDone = false; continue }
                let state = d["state"] as? String ?? "?"
                if state == "done", d["installed"] != nil, !opened.contains(name) {
                    opened.insert(name)       // 应用装好了就打开它，不等模型：常驻的带 --resident，其他 app 类型的照普通打开；输入法和组件配件不打开
                    DispatchQueue.main.async {
                        if let m = Accessories.installed().first(where: { $0.accessory == name }) { Accessories.noRestart.remove(m.bundleID) }   // 升级时压住的重启放开
                        Accessories.launchResident()
                        if let m = Accessories.installed().first(where: { $0.accessory == name }), m.type == "app", !Accessories.isRunning(m.bundleID) {
                            AppPlacement.open(m.app)
                            self.progress = LT("已装好并打开：\(m.name)。模型还在下载，可以先在应用里把邮箱连上。\n") + self.progress
                        }
                    }
                }
                let done = (d["done"] as? NSNumber)?.int64Value ?? 0
                let total = (d["total"] as? NSNumber)?.int64Value ?? 0
                let pct = total > 0 ? Int(Double(done) / Double(total) * 100) : 0
                lines.append("\(name)：\(state == "done" ? LT("完成") : (state == "failed" ? LT("失败 ") + (d["error"] as? String ?? "") : "\(pct)%（\(Diagnostics.humanSize(done)) / \(Diagnostics.humanSize(total))）"))")
                if state == "queued" || state == "downloading" { allDone = false }
            }
            DispatchQueue.main.async { self.progress = lines.joined(separator: "\n"); self.liveDownloads = dl }
            if allDone {
                let bad = names.filter { (dl[$0]?["state"] as? String) == "failed" }
                var reasons: [String: String] = [:]
                for n in bad { reasons[n] = (dl[n]?["error"] as? String) ?? "" }
                DispatchQueue.main.async {
                    self.failed = bad
                    self.failedReasons = reasons
                    // 升级时没装上的应用：旧版还在原处（新版核对通过才替换），放开重启压制、拉起旧版（审查 2026-10-17）
                    for n in bad {
                        guard let m = Accessories.installed().first(where: { $0.accessory == n }) else { continue }
                        Accessories.noRestart.remove(m.bundleID)
                        if m.type == "app", Accessories.wantsResident(m), !Accessories.isRunning(m.bundleID) { Accessories.launch(m) }
                    }
                }
                break
            }
        }
        DispatchQueue.main.async {
            // 和换到试跑这一步一起换上刚下完时主控的状态：定时刷新留下的快照最多旧 3 秒，里面还是上一次试跑的结论，
            // 重试下完引擎包时会闪一下「没通过」。主控下完模型、引擎包就不再报旧结论，等重新试跑的结果
            HubModel.shared.status = HubStatus(json: last)
            self.step = .smoke
        }
    }

    /// 检查页的"重试"：只把没成的那几项再交给主控（主控对点名的项重新排队，网络断过、地址暂时不通这类都能再来）
    func retryFailed() {
        let names = failed
        guard !names.isEmpty else { return }
        failed = []
        step = .fetching
        progress = LT("重新下载：") + names.joined(separator: LT("、"))
        DispatchQueue.global().async { self.driveDownloads(names: names) }
    }

    /// 完成页出不出输入法那一块：首次安装时，这轮勾了的或者已经装着的都出（螺壳重开后第二遍走时输入法已经装上，不在可勾的里，
    /// 但还没添加、没选方案；11-21 16 GB 测试机复验）。升级只出这轮新装的
    static func showsInputMethod(_ accessories: [AccessoryChoice], upgrade: Bool) -> Bool {
        accessories.contains { $0.type == "input-method" && (upgrade ? $0.selected && !$0.installed : $0.selected || $0.installed) }
    }

    /// 输入法该在完成页出现、而且装上了（没下下来的不算）
    var inputMethodReady: Bool {
        installedInputMethod && !accessories.contains { $0.type == "input-method" && failed.contains($0.id) }
    }

    /// 完成页的第一句：有没装上的就照实说，不说"装好了"
    var doneText: String {
        if !failed.isEmpty {
            let names = failed.map { n in LT(LTText(stringLiteral: Manifests.accessories().first(where: { $0.id == n })?.name ?? n)) }
            return LT("安装失败：") + names.joined(separator: LT("、")) + LT("。可重新打开对应的安装器重试。")
        }
        return LT("螺壳将常驻菜单栏，各应用现已可以使用本机模型。")
    }

    private func linkFromSource() {
        let src = ProcessInfo.processInfo.environment["LUOKE_MODEL_SOURCE"] ?? (NSHomeDirectory() + "/.omlx/models")
        let fm = FileManager.default
        let names = ["local/Qwen3.5-0.8B-Base-4bit", "mlx-community/Qwen3.5-9B-4bit", "gemma-4-26b-a4b-it-8bit", "mlx-community/gemma-4-e4b-it-4bit"]
        var linked: [String] = []
        var missing: [String] = []
        for n in names {
            let from = src + "/" + n
            let to = AppInfo.modelDir + "/" + (n as NSString).lastPathComponent
            if fm.fileExists(atPath: from) {
                try? fm.removeItem(atPath: to)
                do {
                    try fm.createSymbolicLink(atPath: to, withDestinationPath: from)
                    linked.append((n as NSString).lastPathComponent)
                } catch {
                    missing.append(n + LT("（放不了链接：\(error.localizedDescription)）"))
                }
            } else {
                missing.append(n)
            }
        }
        progress = LT("已放好：") + (linked.isEmpty ? LT("无") : linked.joined(separator: LT("、")))
        if !missing.isEmpty { progress += LT("\n来源目录里没有：") + missing.joined(separator: LT("、")) + LT("（相关任务会显示需下载）") }
    }

    /// 冒烟检查没通过（例如网络或内存一时的问题）：让主控再做一次，结果从 /status 的 smoke 回来。
    /// 主控接下以后马上换上它此刻的状态再 then：定时刷新留下的快照里还是上一次的「没通过」，升级卡片点了重试会马上又失败
    func rerunSmoke(then: (() -> Void)? = nil) {
        progress = LT("正在重新检查…")
        DispatchQueue.global().async {
            let client = HubModel.shared.client
            do {
                _ = try client.request("POST", "/smoke", body: [:])
                let st = try? client.status()
                DispatchQueue.main.async {
                    if let st { HubModel.shared.status = st }
                    then?()
                }
            } catch {
                DispatchQueue.main.async {
                    self.progress = LT("没能发起：") + ((error as? HubError)?.message ?? error.localizedDescription)
                    then?()
                }
            }
        }
    }

    func registerLoginItem() {
        do {
            try LoginItem.register()
            progress = LT("已注册登录项")
        } catch {
            progress = LT("登录项没注册上：\(error.localizedDescription)（开发版未签名时系统可能拒绝）")
        }
    }

    func launchResidentAccessories() {
        Accessories.launchResident()
    }

    /// 输入法这轮装上了：每秒看一次状态；添加靠用户手动（macOS 26 上 0.1.8 及更早的 `--register` 弹出的"允许"确认点了也没加上，
    /// luoke-ime 10-20 在 32 GB 测试机实测）。只在 `--status` 答 not_registered 时调一次 `--register`（0.1.9 起只注册、不弹），完成页据此改说法（issue #13，和 luoke-ime 10-20 商定）。状态优先问输入法自己的 `--status`（0.1.9 起：
    /// not_registered / not_added / added_not_selectable / ready，每次新起进程现读，在起 IMKServer 之前就退出）；旧版没有这个命令
    /// （退出码非 0）就退回读 com.apple.inputsources，只分得出添没添加。
    func prepareInputMethod() {
        guard inputMethodReady, let ime = Accessories.installed().first(where: { $0.type == "input-method" }),
              let exe = Bundle(url: ime.app)?.executableURL else { return }
        let bid = ime.bundleID
        DispatchQueue.global().async {
            let first = FirstRunModel.inputMethodState(exe: exe, bundleID: bid)
            // 系统还没收录螺壳：调一次 --register，让它早点出现在「编辑… → +」的列表里（0.1.9 起在 macOS 26 上只注册、不弹确认；
            // not_registered 只有 --status 能答出来，也就只有 0.1.9 起才会走到这里，旧版的 --register 还会弹那个没用的确认）
            if first == "not_registered" { Installer.shell(exe.path, ["--register"]) }
            DispatchQueue.main.async {
                self.inputMethodState = first
                self.inputMethodTimer?.invalidate()
                guard first != "ready" else { FirstRunModel.startInputMethod(ime); return }
                self.inputMethodTimer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] t in
                    guard let self else { t.invalidate(); return }
                    DispatchQueue.global().async {
                        let st = FirstRunModel.inputMethodState(exe: exe, bundleID: bid)
                        DispatchQueue.main.async {
                            self.inputMethodState = st
                            if st == "ready" { t.invalidate(); FirstRunModel.startInputMethod(ime) }
                        }
                    }
                }
            }
        }
    }

    /// 刚添加好：输入法服务没在跑就在后台拉起来。10-27 16 GB 测试机：添加完在试打框里切到螺壳，按键原样成了英文——这个进程从没向系统要过
    /// 输入法的连接，系统也就没拉起服务；换到别的应用打字服务才起来（luoke-ime 查的日志）。
    /// 光有服务还不够，管用的是切过去后试打框重新聚焦（refocusTry；10-27 16 GB 测试机五种情况对照，输入法 0.1.20 / 0.1.21 都一样）
    static func startInputMethod(_ ime: Accessories.Manifest) {
        guard NSRunningApplication.runningApplications(withBundleIdentifier: ime.bundleID).isEmpty else { return }
        AppPlacement.open(ime.app, background: true)
    }

    /// 输入法的状态：`--status` 那一行 JSON 的 state；旧版输入法没有这个命令时，已添加就当 ready、没添加当 not_added
    static func inputMethodState(exe: URL, bundleID: String) -> String {
        let p = Spawn.process(exe.path, ["--status"])       // 输入法在包外：disclaim，不借螺壳的授权（Spawn.swift）
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        if (try? p.run()) != nil {
            let data = out.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            if p.terminationStatus == 0, let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any], let st = o["state"] as? String {
                let others = (o["other_copies"] as? [Any])?.count ?? 0     // 0.1.11 起：LaunchServices 认到的别的副本（luoke-ime#15）
                DispatchQueue.main.async { FirstRunModel.otherIMECopies = others }
                return st
            }
        }
        return Uninstall.inputSourceEnabled(bundleID: bundleID) ? "ready" : "not_added"
    }

    /// 完成页上用户点「切换到螺壳」：在向导里、刚添加好时替用户切过去是合理的（不在后台切；luoke-ime 10-20）
    /// 每个普通应用的启动器答 `--notify-status`（luoke-core b3c7131 起的启动器才有；旧的答不出 JSON 就不列）：
    /// ok（允许且横幅开着）/ ask（还没问过）/ off（被拒或横幅关了）
    static func notifyState(exe: URL) -> String? {
        let p = Spawn.process(exe.path, ["--notify-status"])     // 各应用的启动器在包外：disclaim
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        guard (try? p.run()) != nil else { return nil }
        let data = out.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        guard p.terminationStatus == 0, let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let auth = o["authorization"] as? String else { return nil }
        if auth == "not_determined" { return "ask" }
        if ["authorized", "provisional", "ephemeral"].contains(auth) && (o["alert"] as? String) != "disabled" { return "ok" }
        return "off"
    }

    /// 螺壳自己：问系统，答法和 notifyState(exe:) 一样。后台线程上调。系统答不上来就是 nil，这一行不列
    static func ownNotifyState() -> String? {
        firstAnswer(within: 3) { answer in
            UNUserNotificationCenter.current().getNotificationSettings { s in
                switch s.authorizationStatus {
                case .notDetermined: answer("ask")
                case .authorized, .provisional, .ephemeral: answer(s.alertSetting == .disabled ? "off" : "ok")
                default: answer("off")
                }
            }
        }
    }

    /// 等回调答一次。到时间没答就是 nil，之后晚到的回调什么也写不进去
    static func firstAnswer<T>(within seconds: TimeInterval, _ ask: (@escaping (T) -> Void) -> Void) -> T? {
        let slot = AnswerSlot<T>()
        ask { v in
            slot.lock.lock()
            defer { slot.lock.unlock() }
            guard !slot.closed, slot.value == nil else { return }
            slot.value = v
            slot.done.signal()
        }
        _ = slot.done.wait(timeout: .now() + seconds)
        slot.lock.lock()
        defer { slot.lock.unlock() }
        slot.closed = true
        return slot.value
    }

    static func notifyState(_ r: NotifyRow) -> String? { r.exe.map { notifyState(exe: $0) } ?? ownNotifyState() }

    func watchNotifications() {
        let apps = Accessories.installed().filter { $0.type == "app" }
        DispatchQueue.global().async {
            var rows = apps.compactMap { m -> NotifyRow? in
                guard let exe = Bundle(url: m.app)?.executableURL, let st = FirstRunModel.notifyState(exe: exe) else { return nil }
                return NotifyRow(id: m.accessory, name: m.name, bundleID: m.bundleID, exe: exe, state: st)
            }
            if let id = Bundle.main.bundleIdentifier, let st = FirstRunModel.ownNotifyState() {
                rows.insert(NotifyRow(id: "luoke-core", name: LT("螺壳"), bundleID: id, exe: nil, state: st), at: 0)
            }
            DispatchQueue.main.async {
                self.notifyRows = rows
                self.notifyTimer?.invalidate()
                guard rows.contains(where: { $0.state != "ok" }) else { return }
                self.notifyTimer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] t in
                    guard let self else { t.invalidate(); return }
                    let cur = self.notifyRows
                    DispatchQueue.global().async {
                        let upd = cur.map { r -> NotifyRow in var r = r; r.state = FirstRunModel.notifyState(r) ?? r.state; return r }
                        DispatchQueue.main.async {
                            self.notifyRows = upd
                            if !upd.contains(where: { $0.state != "ok" }) { t.invalidate() }
                        }
                    }
                }
            }
        }
    }

    /// 还没问过：以这个应用的名义发一条测试通知，系统会先弹出"允许通知"的询问
    func askNotifications(_ r: NotifyRow) {
        guard let exe = r.exe else {        // 螺壳自己：系统弹询问，答了以后 watchNotifications 的定时器看得到
            UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
            return
        }
        DispatchQueue.global().async {
            let p = Spawn.process(exe.path, ["--notify", r.name, "", LT("通知打开了：有事会在这里提醒你。")])
            p.standardOutput = FileHandle.nullDevice
            p.standardError = FileHandle.nullDevice
            try? p.run()
            p.waitUntilExit()
        }
    }

    func openNotificationSettings(_ r: NotifyRow) {
        if let u = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension?id=\(r.bundleID)") { NSWorkspace.shared.open(u) }
    }

    /// `--select` 的退出码（0.1.11 起另起进程核对）：0 切过去了，1 调用失败，3 调用成功但系统没切过去——多半是系统把输入源
    /// 绑到了别的副本上（luoke-ime#15），给「重新登记输入法」。0.1.10 及更早只有 0 / 1
    func selectInputMethod() {
        guard let ime = Accessories.installed().first(where: { $0.type == "input-method" }),
              let exe = Bundle(url: ime.app)?.executableURL else { return }
        DispatchQueue.global().async {
            let code = Installer.shell(exe.path, ["--select"])
            DispatchQueue.main.async {
                self.selectFailed = code != 0     // 1 也要说（11-02 16 GB 测试机：点了没反应）
                if code == 0 { self.refocusTry += 1 }
            }
        }
    }

    /// 重新登记：注销同 bundle id 的别的副本，把装着的这份挪开再放回、登记（POST /accessories/reregister），然后再切一次
    func reregisterInputMethod() {
        guard let ime = Accessories.installed().first(where: { $0.type == "input-method" }) else { return }
        reregistering = true
        DispatchQueue.global().async {
            let ok = (try? HubModel.shared.client.request("POST", "/accessories/reregister", body: ["accessory": ime.accessory], timeout: 60)) != nil
            DispatchQueue.main.async {
                self.reregistering = false
                self.reregistered = true
                if ok { self.selectInputMethod() } else { self.selectFailed = true }
            }
        }
    }

    func openKeyboardSettings() {
        Uninstall.openInputSettings()
    }
}

struct FirstRunView: View {
    @ObservedObject var m: FirstRunModel
    @FocusState private var tryFocused: Bool
    @ObservedObject private var hub = HubModel.shared

    /// 步骤（luoke-core#15，brand ui/src/install/Install.tsx）：首次安装 5 步；本机试跑并在「下载安装」里。升级不走这里（UpgradeWindow）
    private let steps = [LT("这台 Mac"), LT("选应用"), LT("确认下载"), LT("下载安装"), LT("完成")]
    private var stepIndex: Int {
        [FirstRunModel.Step.preflight: 0, .accessories: 1, .consent: 2, .fetching: 3, .smoke: 3, .done: 4][m.step] ?? 0
    }

    var body: some View {
        HStack(spacing: 0) {
            LKRail(steps: steps, current: stepIndex)
            VStack(spacing: 0) {
                ScrollView {
                    VStack(alignment: .leading, spacing: 0) { page }
                        .frame(maxWidth: .infinity, alignment: .topLeading)
                        .padding(.horizontal, 32).padding(.top, 28).padding(.bottom, 16)
                }
                .scrollIndicators(.never)
                footer
            }
            .background(Color.lkBackground)
        }
        .foregroundStyle(Color.lkForeground)
        .lkWindowSize(width: 760, height: 540)
        .onAppear { m.preflight() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            fullDisk = HostPermissions.fullDisk() != false       // 从系统设置回来
        }
    }

    // ---- 每一页 -------------------------------------------------------------------------------------------

    @State private var searchOn = SearchHelper.enabled
    @State private var scanOn = ScanHelper.enabled
    /// 完全磁盘访问给了没有（查不出时当给了）。系统设置里开了以后螺壳要重开才算数，重开就回到完成页（FirstRun.reachedDone）
    @State private var fullDisk = HostPermissions.fullDisk() != false

    @ViewBuilder private var page: some View {
        switch m.step {
        case .preflight: preflightPage
        case .accessories: appsPage
        case .consent: consentPage
        case .fetching, .smoke: fetchPage
        case .done: if let step = m.tutorialStep { imeTutorial(step) } else { donePage }
        }
    }

    private var preflightPage: some View {
        let mem = Diagnostics.memGB()
        let chip = Diagnostics.sysctl("machdep.cpu.brand_string")
        let v = ProcessInfo.processInfo.operatingSystemVersion
        let facts: [(icon: String, label: String, value: String)] = [
            (icon: "cpu", label: LT("芯片"), value: chip.isEmpty ? LT("Apple 芯片") : chip),
            (icon: "memory-stick", label: LT("内存"), value: "\(mem) GB"),
            (icon: "hard-drive", label: LT("可用磁盘"), value: m.diskText.replacingOccurrences(of: "可用磁盘 ", with: "")),
            (icon: "monitor", label: LT("系统"), value: "macOS \(v.majorVersion).\(v.minorVersion)" + (v.patchVersion > 0 ? ".\(v.patchVersion)" : "")),
        ]
        let choice = Manifests.tierChoices(memGB: mem).first { $0.tier == m.tier }
        return VStack(alignment: .leading, spacing: 0) {
            LKTitle(title: LT("先看看这台 Mac"), sub: m.memTooLow ? LT("这台 Mac 现在还装不了。") : nil)
            HStack(spacing: 8) {
                ForEach(facts, id: \.label) { f in
                    let bad = f.label == LT("内存") && m.memTooLow
                    VStack(alignment: .leading, spacing: 2) {
                        LKIcon(f.icon).foregroundStyle(Color.lkMuted).padding(.bottom, 6)
                        Text(f.label).font(.system(size: 12)).foregroundStyle(Color.lkMuted)
                        Text(f.value).font(.system(size: 14, weight: .medium)).lineLimit(1).minimumScaleFactor(0.7)
                            .foregroundStyle(bad ? Color.lkDanger : Color.lkForeground)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 12).padding(.vertical, 10)
                    .background(Color.lkCard).clipShape(.rect(cornerRadius: 8))
                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(bad ? Color.lkDanger.opacity(0.5) : Color.lkBorder))
                }
            }
            if m.tierChoices.count > 1 {
                Text(LT("占多少空间")).font(.system(size: 14, weight: .medium)).padding(.top, 24).padding(.bottom, 8)
                VStack(spacing: 8) {
                    ForEach(m.tierChoices, id: \.tier) { c in
                        let on = m.chosenTier == c.tier
                        Button { m.chosenTier = c.tier } label: {
                            HStack(alignment: .top, spacing: 10) {
                                LKIcon(on ? "circle-dot" : "circle").foregroundStyle(on ? Color.lkPrimary : Color.lkInput)
                                VStack(alignment: .leading, spacing: 2) {
                                    HStack(spacing: 8) {
                                        Text(c.label).font(.system(size: 14, weight: .medium))
                                        Text(ModelName.display(c.base)).font(.system(size: 13)).foregroundStyle(Color.lkMuted)
                                        Spacer()
                                        Text(LT("约 \(String(format: "%.0f", c.sizeGB)) GB")).font(.system(size: 13)).foregroundStyle(Color.lkMuted).monospacedDigit()
                                    }
                                }
                            }
                            .padding(14).contentShape(Rectangle())
                            .background(on ? Color.lkMutedBg : Color.lkCard).clipShape(.rect(cornerRadius: 12))
                            .overlay(RoundedRectangle(cornerRadius: 12).stroke(on ? Color.lkPrimary : Color.lkBorder))
                        }
                        .buttonStyle(.plain)
                    }
                }
                Text(LT("装完也能在螺壳的设置里换；换了会下载另一个模型。")).font(.system(size: 13)).foregroundStyle(Color.lkMuted).padding(.top, 8)
            } else if let c = choice, !m.memTooLow {
                Text(LT("会装的模型")).font(.system(size: 14, weight: .medium)).padding(.top, 24).padding(.bottom, 8)
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 8) {
                        LKBadge(text: ModelName.display(c.base), kind: .outline)
                        Text(LT("\(c.tier) GB 档")).font(.system(size: 12)).foregroundStyle(Color.lkMuted)
                        Spacer()
                        Text(LT("约 \(String(format: "%.0f", c.sizeGB)) GB")).font(.system(size: 14)).monospacedDigit()
                    }
                    if !m.expectText.isEmpty { Text(m.expectText).font(.system(size: 13)).foregroundStyle(Color.lkMuted).fixedSize(horizontal: false, vertical: true) }
                }
                .padding(14).background(Color.lkCard).clipShape(.rect(cornerRadius: 12))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.lkBorder))
            }
            if let e = m.error { LKNote(icon: "triangle-alert", text: e, kind: .danger).padding(.top, 16) }
        }
    }

    private func appIcon(_ id: String) -> NSImage? {
        LKAsset.image(["luoke-mail": "app-mail.png", "luoke-ime": "app-ime.png"][id] ?? "app-core.png")
    }

    private var appsPage: some View {
        VStack(alignment: .leading, spacing: 0) {
            LKTitle(title: LT("要装哪些应用"), sub: nil)
            LKGroup {
                do {
                    HStack(spacing: 14) {
                        if let img = appIcon("luoke-core") { Image(nsImage: img).resizable().frame(width: 44, height: 44).clipShape(.rect(cornerRadius: 10)) }
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 8) { Text(LT("螺壳")).font(.system(size: 14, weight: .medium)); LKBadge(text: LT("必装"), kind: .secondary) }
                            Text(LT("在本机跑模型")).font(.system(size: 13)).foregroundStyle(Color.lkMuted)
                        }
                        Spacer()
                        LKIcon("check", size: 15).foregroundStyle(Color.lkMuted)
                    }
                    .padding(.horizontal, 16).padding(.vertical, 14)
                    Divider().overlay(Color.lkBorder)
                }
                ForEach(Array($m.accessories.enumerated()), id: \.offset) { i, $a in
                    if i > 0 { Divider().overlay(Color.lkBorder) }
                    HStack(spacing: 14) {
                        if let img = appIcon(a.id) { Image(nsImage: img).resizable().frame(width: 44, height: 44).clipShape(.rect(cornerRadius: 10)) }
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 8) {
                                Text(LT(LTText(stringLiteral: a.name))).font(.system(size: 14, weight: .medium))   // 清单里是中文名
                                if a.installed { LKBadge(text: LT("已装"), kind: .secondary) }
                            }
                            Text(a.unavailable ?? (a.type == "input-method" ? LT("本机联想的中文输入法")
                                                   : (a.memory ? LT("用本机模型理收件箱") : "")))
                                .font(.system(size: 13)).foregroundStyle(a.unavailable == nil ? Color.lkMuted : Color.lkDanger)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        Spacer()
                        Toggle("", isOn: $a.selected).toggleStyle(.checkbox).labelsHidden().tint(.lkPrimary)
                            .disabled(a.installed || a.unavailable != nil)
                    }
                    .padding(.horizontal, 16).padding(.vertical, 14)
                }
            }
        }
    }

    private var consentPage: some View {
        VStack(alignment: .leading, spacing: 0) {
            LKTitle(title: LT("要下载这些"), sub: nil)
            LKGroup {
                ForEach(Array(m.plan.enumerated()), id: \.offset) { i, item in
                    if i > 0 { Divider().overlay(Color.lkBorder) }
                    HStack(spacing: 8) {
                        Text(item.name).font(.system(size: 14, weight: .medium))
                        Text(item.detail).font(.system(size: 13)).foregroundStyle(Color.lkMuted).lineLimit(1)
                        Spacer()
                        Text(item.size).font(.system(size: 14)).foregroundStyle(Color.lkMuted).monospacedDigit()
                    }
                    .padding(.horizontal, 16).padding(.vertical, 10)
                }
            }
            if !m.totalText.isEmpty { Text(m.totalText).font(.system(size: 13)).foregroundStyle(Color.lkMuted).padding(.top, 8) }
            VStack(spacing: 8) {
                if m.oldIMEInTrash {
                    // luoke-ime#15：旧的输入法副本还在废纸篓里时，同一个登录会话里装新版，系统常常还绑着旧的、切不过去
                    LKNote(icon: "trash-2", text: LT("废纸篓里有旧的螺壳输入法。先清空废纸篓、注销并重新登录一次再装，输入法更容易一次就能用；也可以直接装，装完切不过去时再重新登录。"), kind: .warning)
                }
                if Manifests.hasRelease {
                    LKNote(icon: "shield-check", text: LT("螺壳和引擎来自 GitHub Releases，模型来自 ModelScope。每个文件核对过哈希才会用。"))
                    LKNote(icon: "search", text: LT("下载前会先在本机找同一个模型（oMLX、Hugging Face、LM Studio 的目录）。找到了就直接用，不再下载，也不动原来的文件。"))
                }
            }
            .padding(.top, 16)
        }
    }

    /// 下载页逐项一行：状态图标、名字、已下 / 总大小或"已装好"（样板 Install.tsx 的 Fetching）
    private struct FetchRow: Identifiable { let id: String; let label: String; let state: LKStateIcon.State; let right: String; var detail: String? = nil }

    private var downloads: [String: [String: Any]] { m.previewDownloads ?? hub.status?.downloads ?? [:] }

    private var fetchRows: [FetchRow] {
        // 第一行是主控自己：这时它已经装好 / 换好了（样板 first-fetch-failed）
        [FetchRow(id: "hub", label: LT("螺壳"), state: .done, right: LT("已装好"))] + m.planNames.map { n in
            let d = downloads[n] ?? [:]
            let label = m.planLabels[n].map { $0.name + ($0.detail.isEmpty ? "" : "  ") } ?? n
            let total = (d["total"] as? NSNumber)?.int64Value ?? Manifests.itemSize(n)
            let done = (d["done"] as? NSNumber)?.int64Value ?? 0
            switch d["state"] as? String {
            case "done": return FetchRow(id: n, label: label, state: .done, right: LT("已装好"))
            case "failed":
                let why = m.failedReasons[n].flatMap { $0.isEmpty ? nil : $0 } ?? LT("没下下来，可以重试。")
                return FetchRow(id: n, label: label, state: .fail,
                                right: done > 0 ? "\(Diagnostics.humanSize(done)) / \(Diagnostics.humanSize(total))" : Diagnostics.humanSize(total), detail: why)
            case "downloading": return FetchRow(id: n, label: label, state: .busy, right: "\(Diagnostics.humanSize(done)) / \(Diagnostics.humanSize(total))")
            default: return FetchRow(id: n, label: label, state: .wait, right: Diagnostics.humanSize(total))
            }
        }
    }

    /// 总进度：已下字节 / 总字节；剩余时间按开始以来的平均速度估。
    /// 头 10 秒、下到 2% 以前不估：开头连上、测速的那几秒把平均速度拉得很低（10-27 16 GB 测试机：开头写"还剩约 35 分钟"，实际 6 分钟下完）
    private var fetchProgress: (fraction: Double, text: String) {
        var done: Int64 = 0, total: Int64 = 0
        for n in m.planNames {
            let d = downloads[n] ?? [:]
            let t = (d["total"] as? NSNumber)?.int64Value ?? Manifests.itemSize(n)
            total += t
            done += (d["state"] as? String) == "done" ? t : ((d["done"] as? NSNumber)?.int64Value ?? 0)
        }
        guard total > 0 else { return (m.step == .smoke ? 1 : 0, m.step == .smoke ? LT("完成") : LT("准备下载")) }
        let f = min(1, Double(done) / Double(total))
        if f >= 1 || m.step == .smoke { return (1, LT("完成")) }
        var text = LT("下载中")
        if let start = m.fetchStarted, Date().timeIntervalSince(start) >= 10, f >= 0.02 {
            let rate = Double(done) / Date().timeIntervalSince(start)
            let left = Double(total - done) / max(1, rate)
            text += left < 60 ? LT(" · 还剩不到 1 分钟") : LT(" · 还剩约 \(Int((left / 60).rounded(.up))) 分钟")
        }
        return (f, text)
    }

    /// 下载页走到头的几种结果（样板 first-fetch-failed / first-smoke-failed / first-smoke-deferred / first-no-base / first-hub-down）
    /// engineDown：主控在跑、引擎起不来（之前主控会整个退出、落到 hubDown；现在主控留着，向导要自己认出来，不然一直停在 working）
    enum FetchOutcome { case working, ok, fetchFailed, smokeFailed, smokeDeferred, noBase, hubDown, engineDown }

    var fetchOutcome: FetchOutcome {
        guard m.step == .smoke else { return .working }
        guard let st = hub.status else { return m.previewDownloads == nil && hub.hubDown ? .hubDown : .working }
        if !m.failed.isEmpty { return .fetchFailed }
        if st.engineDown { return .engineDown }
        if st.base == nil && st.engineReady { return .noBase }
        if st.smokeOK == false { return .smokeFailed }
        if st.smokeDeferred { return .smokeDeferred }
        return st.smokeOK == true ? .ok : .working
    }

    private var fetchTitle: (String, String?) {
        switch fetchOutcome {
        case .working: return (LT("正在下载安装"), nil)
        case .ok: return (LT("下载安装完成"), nil)
        case .fetchFailed: return (LT("有 \(m.failed.count) 项没下下来"), LT("可以重试，也可以先继续。"))
        case .smokeFailed: return (LT("本机试跑没通过"), nil)
        case .smokeDeferred: return (LT("本机试跑推迟了"), LT("内存空出来后会自动试跑。"))
        case .noBase: return (LT("引擎里没有底座模型"), nil)
        case .hubDown: return (LT("螺壳没有启动"), nil)
        case .engineDown: return (LT("引擎没有启动"), nil)
        }
    }

    private var fetchPage: some View {
        let prog = fetchProgress
        let outcome = fetchOutcome
        return VStack(alignment: .leading, spacing: 0) {
            LKTitle(title: fetchTitle.0, sub: fetchTitle.1)
            if outcome == .hubDown {
                LKNote(icon: "triangle-alert", text: (hub.hubExit.map { LT("螺壳进程退出了（代码 \($0)）。") } ?? ((hub.hubError ?? LT("螺壳进程起不来")) + LT("。")))
                       + LT("点击「重试」，如仍无法启动请在「设置 › 隐私与权限」或顶部菜单「帮助」中导出诊断信息。"), kind: .danger)
            } else {
            if outcome == .working {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(prog.text).font(.system(size: 13))
                    Spacer()
                    Text("\(Int(prog.fraction * 100))%").font(.system(size: 13)).foregroundStyle(Color.lkMuted).monospacedDigit()
                }
                ProgressView(value: prog.fraction).progressViewStyle(.linear).tint(.lkBrand)
            }
            .padding(.bottom, 20)
            }
            VStack(alignment: .leading, spacing: 10) {
                ForEach(fetchRows) { r in
                    HStack(alignment: .top, spacing: 12) {
                        LKStateIcon(state: r.state)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(r.label).font(.system(size: 14)).foregroundStyle(r.state == .wait ? Color.lkMuted : Color.lkForeground)
                            if let d = r.detail {
                                Text(d).font(.system(size: 12)).foregroundStyle(Color.lkMuted).fixedSize(horizontal: false, vertical: true)
                            }
                        }
                        Spacer()
                        Text(r.right).font(.system(size: 13)).foregroundStyle(Color.lkMuted).monospacedDigit()
                    }
                }
                Divider().overlay(Color.lkBorder)
                HStack(spacing: 12) {
                    LKStateIcon(state: smokeState)
                    Text(LT("本机试跑")).font(.system(size: 14)).foregroundStyle(m.step == .smoke ? Color.lkForeground : Color.lkMuted)
                    Spacer()
                    Text(smokeText).font(.system(size: 13)).foregroundStyle(Color.lkMuted)
                        .multilineTextAlignment(.trailing).fixedSize(horizontal: false, vertical: true)
                }
                switch outcome {
                case .smokeFailed:
                    LKNote(icon: "triangle-alert", text: LT("先点「重新检查」。还不行可以先继续，再在「设置 › 关于」里导出诊断信息发给我们。"), kind: .danger)
                        .padding(.top, 6)
                case .smokeDeferred:
                    LKNote(icon: "triangle-alert", text: LT("例如你自己的 oMLX 正加载着大模型。可以先继续，不影响使用。"), kind: .warning).padding(.top, 6)
                case .noBase:
                    LKNote(icon: "triangle-alert", text: LT("退出螺壳、重新打开再走一遍，还不行就在「设置 › 关于」里导出诊断信息发给我们。"), kind: .danger).padding(.top, 6)
                case .engineDown:
                    LKNote(icon: "triangle-alert",
                           text: ((hub.status?.engineProblems ?? []).map { $0 + "\n" }.joined())
                               + LT("点「重试」会重新启动螺壳。还不行可以先继续，再在「设置 › 关于」里导出诊断信息发给我们。"), kind: .danger)
                        .padding(.top, 6)
                default: EmptyView()
                }
            }
            }
        }
    }

    private var smokeState: LKStateIcon.State {
        guard m.step == .smoke, let st = hub.status else { return .wait }
        if st.smokeOK == true { return .done }
        if st.smokeDeferred { return .later }
        if st.smokeOK == false || st.engineDown || (st.base == nil && st.engineReady) { return .fail }
        return .busy
    }

    private var smokeText: String {
        guard m.step == .smoke else { return LT("下完后自动做") }
        guard let st = hub.status else { return LT("等螺壳启动…") }
        if st.base == nil && st.engineReady { return LT("缺底座") }
        if st.smokeDeferred { return LT("稍后自动做") }
        if st.smokeOK == true { return LT("通过") }
        if st.smokeOK == false { return LT("没通过") }
        if st.engineDown { return LT("引擎没起来") }
        return st.phase == "starting" ? LT("加载模型…") : LT("等螺壳报告…")
    }

    private var donePage: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 16) {
                if let k = LKAsset.image(m.failed.isEmpty ? "k-wow.webp" : "k-peek.webp") { Image(nsImage: k).resizable().scaledToFit().frame(width: 64, height: 64) }
                VStack(alignment: .leading, spacing: 4) {
                    Text(m.failed.isEmpty ? LT("安装完成") : LT("部分安装完成"))
                        .font(.system(size: 20, weight: .semibold))
                    if !doneSub.isEmpty {
                        Text(doneSub).font(.system(size: 14)).foregroundStyle(Color.lkMuted).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .padding(.bottom, 20)

            do {
                LKGroup {
                    if Accessories.installed().contains(where: { $0.accessory == "luoke-mail" }) {
                        HStack(spacing: 12) {
                            if let img = LKAsset.image("app-mail.png") { Image(nsImage: img).resizable().frame(width: 36, height: 36).clipShape(.rect(cornerRadius: 8)) }
                            VStack(alignment: .leading, spacing: 2) {
                                Text(LT("螺壳邮件助手")).font(.system(size: 14, weight: .medium))
                                Text(LT("首次打开时需连接邮箱。")).font(.system(size: 13)).foregroundStyle(Color.lkMuted)
                            }
                            Spacer()
                            Button(LT("打开")) {
                                guard let a = Accessories.installed().first(where: { $0.accessory == "luoke-mail" }) else { return }
                                if a.bundled, let b = BundledApps.named(a.accessory) { b.open() } else { AppPlacement.open(a.app) }    // 收进来的 a.app 是螺壳自己
                            }
                                .buttonStyle(LKSecondaryButton())
                        }
                        .padding(.horizontal, 16).padding(.vertical, 12)
                        Divider().overlay(Color.lkBorder)
                    }
                    HStack(spacing: 12) {
                        if let img = LKAsset.image("app-core.png") { Image(nsImage: img).resizable().frame(width: 36, height: 36).clipShape(.rect(cornerRadius: 8)) }
                        VStack(alignment: .leading, spacing: 2) {
                            Text(LT("螺壳")).font(.system(size: 14, weight: .medium))
                            Text(LT("位于菜单栏的海螺图标中。")).font(.system(size: 13)).foregroundStyle(Color.lkMuted)
                        }
                        Spacer()
                    }
                    .padding(.horizontal, 16).padding(.vertical, 12)
                }
                .padding(.bottom, 12)
            }

            if SearchHelper.manifest != nil && SearchHelper.mayRun {
                LKGroup {
                    HStack(spacing: 12) {
                        LKAppIcon(accessory: SearchHelper.accessory, size: 36)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(LT("螺壳搜索")).font(.system(size: 14, weight: .medium))
                            Text(LT("按内容查找文件和照片。开启时 macOS 会请求访问权限。")).font(.system(size: 13)).foregroundStyle(Color.lkMuted)
                        }
                        Spacer()
                        if searchOn { LKBadge(text: LT("已开启"), kind: .success) } else {
                            Button(LT("开启")) { SearchActivation.show { searchOn = true } }.buttonStyle(LKPrimaryButton())
                        }
                    }
                    .padding(.horizontal, 16).padding(.vertical, 12)
                }
                .padding(.bottom, 12)
            }

            if ScanHelper.manifest != nil {
                LKGroup {
                    HStack(spacing: 12) {
                        LKAppIcon(accessory: ScanHelper.accessory, size: 36)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(LT("螺壳扫描")).font(.system(size: 14, weight: .medium))
                            Text(LT("检查这台 Mac 的安全和存储空间。开启时需要完全磁盘访问权限。")).font(.system(size: 13))
                        }
                        Spacer()
                        if scanOn && !fullDisk {
                            // 开启时跳过了授权：开着，但做不了多少，不写「已开启」（11-21 16 GB 测试机复验）
                            Button(LT("授权")) { PermissionWindow.show(app: ScanHelper.accessory, id: "fda") }.buttonStyle(LKPrimaryButton())
                        } else if scanOn { LKBadge(text: LT("已开启"), kind: .success) } else {
                            Button(LT("开启")) {
                                PermissionWindow.show(app: ScanHelper.accessory, id: "fda", enabling: true) {
                                    ScanHelper.enable { why in if why == nil { scanOn = true } }
                                }
                            }.buttonStyle(LKPrimaryButton())
                        }
                    }
                    .padding(.horizontal, 16).padding(.vertical, 12)
                }
                .padding(.bottom, 12)
            }

            if m.inputMethodReady { imeCard.padding(.bottom, 12) }

            if !m.notifyRows.isEmpty {
                LKGroup {
                    ForEach(Array(m.notifyRows.enumerated()), id: \.offset) { i, r in
                        if i > 0 { Divider().overlay(Color.lkBorder) }
                        HStack(spacing: 10) {
                            LKIcon("bell").foregroundStyle(Color.lkMuted)
                            Text(r.name).font(.system(size: 14))
                            Spacer()
                            switch r.state {
                            case "ok": LKBadge(text: LT("通知已开启"), kind: .success)
                            case "ask": Button(LT("允许通知")) { m.askNotifications(r) }.buttonStyle(LKSecondaryButton())
                            default:
                                LKBadge(text: LT("通知已关闭"), kind: .warning)
                                Button(LT("打开通知设置")) { m.openNotificationSettings(r) }.buttonStyle(LKSecondaryButton())
                            }
                        }
                        .padding(.horizontal, 16).padding(.vertical, 10)
                    }
                }
                .padding(.bottom, 12)
            }

            if !m.failed.isEmpty {
                Text(m.doneText).font(.system(size: 13)).foregroundStyle(Color.lkDangerText).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    /// 完成页标题下的一句：只在有事要说时出现（没装上什么、应用有新版本）
    private var doneSub: String {
        return m.failed.isEmpty ? "" : m.doneText
    }

    private var imeCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                LKIcon("keyboard")
                Text(m.inputMethodState == "ready" ? LT("螺壳输入法已添加") : LT("待完成：将螺壳输入法添加到系统")).font(.system(size: 14, weight: .medium))
                Spacer()
                if m.inputMethodState == "ready" { LKBadge(text: LT("已添加"), kind: .success) }
                else if m.inputMethodState == "added_not_selectable" { LKBadge(text: LT("系统收录中"), kind: .secondary) }
                else {
                    Button { m.tutorialStep = 0 } label: { LKLabel(LT("图文教程"), icon: "images", size: 15).font(.system(size: 13)) }
                        .buttonStyle(.borderless).foregroundStyle(Color.lkForeground)
                    LKBadge(text: LT("待添加"), kind: .warning)
                }
            }
            if m.inputMethodState == "ready" {
                Text(LT("切换到螺壳后，可在下方输入框中输入 nihao 测试。")).font(.system(size: 13)).foregroundStyle(Color.lkMuted)
                HStack(spacing: 8) {
                    TextField(LT("在此输入"), text: $m.tryText).textFieldStyle(.roundedBorder).focused($tryFocused)
                        .onChange(of: m.refocusTry) {
                            // 切过去以后松开再拿回焦点：文本框重新接输入法，才用得上刚切过去的螺壳
                            tryFocused = false
                            DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { tryFocused = true }
                        }
                    Button(LT("切换到螺壳")) { m.selectInputMethod() }.buttonStyle(LKSecondaryButton())
                }
                if m.selectFailed && m.reregistered {
                    // 重新登记过还是切不过去：多半是这次登录里系统的输入法服务（imklaunchagent 这类，不归我们结束），再点也没用；
                    // 原因没坐实，文案只说"没认上"（luoke-ime 10-22）。注销时这个窗口也会关，所以不说"页面会自己更新"
                    LKNote(icon: "log-out", text: LT("仍无法切换：系统未识别螺壳输入法。请注销并重新登录（苹果菜单 → 退出登录），之后在菜单栏的输入法菜单中选择「螺壳」。"), kind: .warning)
                } else if m.selectFailed || FirstRunModel.otherIMECopies > 0 {
                    Text(m.selectFailed ? LT("切换失败。这台 Mac 上可能还登记着其他螺壳输入法副本（例如废纸篓中的旧版本），系统关联到了那一份。请点按下方按钮重新登记，然后再次切换。")
                                        : LT("这台 Mac 上还登记着其他螺壳输入法副本（例如废纸篓中的旧版本）。无法切换时，请点按下方按钮重新登记。"))
                        .font(.system(size: 13)).foregroundStyle(Color.lkWarningText).fixedSize(horizontal: false, vertical: true)
                    Button(m.reregistering ? LT("正在重新登记…") : LT("重新登记输入法")) { m.reregisterInputMethod() }
                        .buttonStyle(LKSecondaryButton()).disabled(m.reregistering)
                }
            } else if m.inputMethodState == "added_not_selectable" {
                Text(LT("已添加，系统正在收录螺壳输入法，请稍候…")).font(.system(size: 13)).foregroundStyle(Color.lkMuted)
            } else {
                LKFlow(spacing: 4, lineSpacing: 6) {
                    ForEach(Array([LT("打开键盘设置"), LT("文字输入 · 输入法 · 编辑…"), LT("左下角 +"), LT("简体中文"), LT("螺壳"), LT("添加")].enumerated()), id: \.offset) { i, x in
                        HStack(spacing: 4) {   // 箭头跟着前一步，换行时留在行尾，新的一行从步骤开始
                            Text(x).font(.system(size: 12)).lineLimit(1).fixedSize().padding(.horizontal, 5).padding(.vertical, 2)
                                .background(Color.lkMutedBg).clipShape(.rect(cornerRadius: 4))
                            if i < 5 { LKIcon("arrow-right", size: 12).foregroundStyle(Color.lkMuted) }
                        }
                    }
                }
                Text(LT("英文系统中分别为 Chinese, Simplified 和 Luoke 螺壳。列表中没有螺壳时，完全退出系统设置（⌘Q）后重新打开。"))
                    .font(.system(size: 12)).foregroundStyle(Color.lkMuted).fixedSize(horizontal: false, vertical: true)
                HStack(spacing: 12) {
                    Button { m.openKeyboardSettings() } label: { LKLabel(LT("打开键盘设置"), icon: "square-arrow-out-up-right") }
                        .buttonStyle(LKSecondaryButton())
                    Text(LT("添加完成后此处自动更新")).font(.system(size: 12)).foregroundStyle(Color.lkMuted)
                }
                Text(LT("系统可能提示「输入法能看到你输入的内容」，所有输入法均有此提示。螺壳输入法不联网：输入的文字在本机处理，默认记入本机的螺壳记忆，不交给可读取内容的云服务；如不需要记录，可在螺壳「螺壳输入法 › 设置」的「记忆记录」中关闭「记录输入内容到记忆」。"))
                    .font(.system(size: 12)).foregroundStyle(Color.lkMuted).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(16).background(Color.lkCard).clipShape(.rect(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.lkBorder))
    }

    /// 图文教程：每步一张系统设置的截图（Resources/ui/guide/step<N>.jpg，简体中文、浅色）配一句话。
    /// 图和句子照输入法自己的添加引导拷过来（luoke-ime AddGuide.swift 的 AddGuideView.tutorial），两边要一致
    static var imeTutorial: [String] {
        [
            LT("打开系统设置的「键盘」，在「文字输入」下找到「输入法」，点按右侧的「编辑…」。"),
            LT("在弹出的窗口中，点按左下角的「+」。"),
            LT("在左侧选择「简体中文」，右侧选择「螺壳」，点按「添加」。确认列表中已有螺壳后，点按「完成」。"),
        ]
    }

    /// 完成页上点「图文教程」后整页换成教程（输入法还没加上时才有）；加上了 inputMethodState 一变就自动回到完成页
    private func imeTutorial(_ step: Int) -> some View {
        let count = Self.imeTutorial.count
        return VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                Button { m.tutorialStep = nil } label: { LKLabel(LT("返回"), icon: "chevron-left", size: 15).font(.system(size: 13)) }
                    .buttonStyle(.borderless).foregroundStyle(Color.lkMuted)
                Spacer()
                Text(LT("添加螺壳输入法 · 第 \(step + 1) / \(count) 步")).font(.system(size: 14, weight: .medium))
                Spacer()
                LKBadge(text: LT("待添加"), kind: .warning)
            }
            Group {
                if let image = LKAsset.image("guide/step\(step + 1).jpg") {
                    Image(nsImage: image).resizable().interpolation(.high).aspectRatio(contentMode: .fit)
                        .clipShape(.rect(cornerRadius: 8))
                        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.lkBorder))
                } else {
                    Color.lkMutedBg.clipShape(.rect(cornerRadius: 8))
                }
            }
            .frame(maxWidth: .infinity, maxHeight: 300)
            Text(Self.imeTutorial[step]).font(.system(size: 14)).fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Button { m.openKeyboardSettings() } label: { LKLabel(LT("打开键盘设置"), icon: "square-arrow-out-up-right") }
                    .buttonStyle(LKSecondaryButton())
                Spacer()
                Button(LT("上一步")) { m.tutorialStep = step - 1 }.buttonStyle(LKSecondaryButton(ghost: true)).disabled(step == 0)
                if step + 1 < count {
                    Button(LT("下一步")) { m.tutorialStep = step + 1 }.buttonStyle(LKSecondaryButton())
                } else {
                    Button(LT("完成")) { m.tutorialStep = nil }.buttonStyle(LKSecondaryButton())
                }
            }
        }
    }

    // ---- 底栏：轻按钮在左、主按钮在右；下载开始后没有"上一步" ------------------------------------------------

    private var footer: some View {
        HStack(spacing: 8) {
            switch m.step {
            case .preflight:
                Spacer()
                Button(LT("继续")) { m.applyTierChoice(); m.step = .accessories }
                    .buttonStyle(LKPrimaryButton()).disabled(!m.preflightOK)
            case .accessories:
                Button(LT("上一步")) { m.step = .preflight }.buttonStyle(LKSecondaryButton(ghost: true))
                Spacer()
                Button(LT("继续")) { m.makePlan(); m.step = .consent }.buttonStyle(LKPrimaryButton())
            case .consent:
                Button(LT("上一步")) { m.step = .accessories }.buttonStyle(LKSecondaryButton(ghost: true))
                Spacer()
                Button(LT("开始下载")) { m.fetch() }.buttonStyle(LKPrimaryButton())
            case .fetching:
                Spacer()
                Button(LT("继续")) {}.buttonStyle(LKPrimaryButton()).disabled(true)      // 样板：下完、试跑过才能点
            case .smoke:
                Spacer()
                let next = { m.registerLoginItem(); m.launchResidentAccessories(); m.step = .done }
                switch fetchOutcome {
                case .fetchFailed:
                    Button(LT("先继续")) { next() }.buttonStyle(LKSecondaryButton())
                    Button { m.retryFailed() } label: { LKLabel(LT("重试"), icon: "rotate-cw") }.buttonStyle(LKPrimaryButton())
                case .smokeFailed:
                    Button { m.rerunSmoke() } label: { LKLabel(LT("重新检查"), icon: "rotate-cw") }.buttonStyle(LKSecondaryButton())
                    Button(LT("继续")) { next() }.buttonStyle(LKPrimaryButton())
                case .ok, .smokeDeferred, .noBase:
                    Button(LT("继续")) { next() }.buttonStyle(LKPrimaryButton())
                case .hubDown:
                    Button { hub.startHub() } label: { LKLabel(LT("重试"), icon: "rotate-cw") }
                        .buttonStyle(LKPrimaryButton())
                case .engineDown:
                    // 重试 = 重启主控：熔断只在主控重启时清掉，引擎也跟着重新起
                    Button(LT("先继续")) { next() }.buttonStyle(LKSecondaryButton())
                    Button { hub.restartHub() } label: { LKLabel(LT("重试"), icon: "rotate-cw") }.buttonStyle(LKPrimaryButton())
                case .working:
                    Button(LT("继续")) {}.buttonStyle(LKPrimaryButton()).disabled(true)
                }
            case .done:
                Spacer()
                if !m.failed.isEmpty { Button { m.retryFailed() } label: { LKLabel(LT("重试"), icon: "rotate-cw") }.buttonStyle(LKSecondaryButton()) }
                Button(LT("完成")) { FirstRun.finish() }.buttonStyle(LKPrimaryButton())
            }
        }
        .padding(.horizontal, 32).padding(.vertical, 14)
        .frame(height: 64)
        .overlay(alignment: .top) { Rectangle().fill(Color.lkBorder).frame(height: 1) }
    }
}
