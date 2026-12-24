import AppKit
import SwiftUI

struct SessionCard: Codable, Identifiable {
    let id, title, project, agent, status, time, progress, progressLabel, action: String
    let hasAction: Bool
    let options: [String]
    let cwd, source, note, auxiliary: String
    let canReturn: Bool
    let returnReason: String
    var reply: String? = nil
}
struct Snapshot: Codable { let cards: [SessionCard]; let hidden: Int }
struct JumpResult: Codable { let ok: Bool; let message: String }
struct BridgeConfig: Codable { let python, source: String }

final class InboxModel: ObservableObject {
    @Published var cards: [SessionCard] = []
    @Published var hidden = 0
    @Published var showAll = false
    @Published var query = ""
    @Published var filter = "all"
    @Published var error = ""
    @Published var message = ""
    @Published var loading = false
    @Published var loadedOnce = false
    @Published var jumping: String? = nil
    @Published var selected: SessionCard? = nil
    var onCount: ((Int) -> Void)?
    var timer: Timer?
    let demo = CommandLine.arguments.contains("--demo")
    var filtered: [SessionCard] {
        cards.filter { (filter == "all" || $0.status == filter) &&
            (query.isEmpty || "\($0.title) \($0.project) \($0.agent)".localizedCaseInsensitiveContains(query)) }
    }
    func start() {
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.refresh() }
    }
    func bridge(_ args: [String]) throws -> Data {
        let url = Bundle.main.url(forResource: "bridge", withExtension: "json")!
        let config = try JSONDecoder().decode(BridgeConfig.self, from: Data(contentsOf: url))
        let process = Process(), pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: config.python)
        process.arguments = ["-m", "wherewasi.desktop"] + args
        process.currentDirectoryURL = URL(fileURLWithPath: config.source)
        process.standardOutput = pipe
        process.standardError = pipe
        var env = ProcessInfo.processInfo.environment
        env["PYTHONPATH"] = config.source
        process.environment = env
        try process.run()
        let timeout = DispatchWorkItem { if process.isRunning { process.terminate() } }
        DispatchQueue.global().asyncAfter(deadline: .now() + 15, execute: timeout)
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        timeout.cancel()
        if process.terminationStatus != 0 {
            let reason = String(data: data, encoding: .utf8) ?? ""
            throw NSError(domain: "Wherewasi", code: 1, userInfo: [NSLocalizedDescriptionKey: "无法读取本地会话（退出码 \(process.terminationStatus)）：\(reason.suffix(800))"])
        }
        return data
    }
    func refresh() {
        guard !loading else { return }
        loading = true
        let all = showAll
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let data = self.demo ? try Data(contentsOf: Bundle.main.url(forResource: "demo", withExtension: "json")!) : try self.bridge(["snapshot"] + (all ? ["--all"] : []))
                let result = try JSONDecoder().decode(Snapshot.self, from: data)
                DispatchQueue.main.async {
                    self.cards = result.cards; self.hidden = result.hidden; self.error = ""; self.loading = false; self.loadedOnce = true
                    if let selected = self.selected { self.selected = result.cards.first { $0.id == selected.id } }
                    self.onCount?(result.cards.filter { $0.hasAction }.count)
                }
            } catch {
                DispatchQueue.main.async { self.error = error.localizedDescription; self.loading = false }
            }
        }
    }
    func jump(_ card: SessionCard) {
        guard card.canReturn, jumping == nil else { return }
        if demo { message = "演示模式不会打开真实会话。"; return }
        jumping = card.id
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let result = try JSONDecoder().decode(JumpResult.self, from: self.bridge(["focus", card.id]))
                DispatchQueue.main.async { self.message = result.message; self.jumping = nil }
            } catch {
                DispatchQueue.main.async { self.message = error.localizedDescription; self.jumping = nil }
            }
        }
    }
}

let ink = Color(red: 0.15, green: 0.19, blue: 0.18)
let paper = Color(red: 0.96, green: 0.96, blue: 0.94)
let muted = Color(red: 0.43, green: 0.47, blue: 0.45)
func statusTint(_ status: String) -> Color {
    switch status {
    case "needs_you": return Color(red: 0.77, green: 0.31, blue: 0.17)
    case "working": return Color(red: 0.22, green: 0.43, blue: 0.34)
    default: return Color(red: 0.38, green: 0.46, blue: 0.52)
    }
}
func label(_ status: String) -> String {
    switch status {
    case "needs_you": return "需要你处理"
    case "working": return "进行中"
    case "ended": return "会话结束"
    default: return "有新进展"
    }
}

struct SessionTile: View {
    let card: SessionCard
    @ObservedObject var model: InboxModel
    var body: some View {
        VStack(alignment: .leading, spacing: 15) {
            HStack {
                Text(card.agent.uppercased()).font(.system(size: 10, weight: .bold, design: .monospaced))
                    .padding(.horizontal, 8).padding(.vertical, 5).background(paper).cornerRadius(5)
                Text(card.project).font(.system(size: 12)).foregroundColor(muted).lineLimit(1)
                Spacer()
                Text(card.time).font(.system(size: 11)).foregroundColor(muted)
            }
            Button { model.selected = card } label: {
                Text(card.title).font(.system(size: 19, weight: .semibold)).foregroundColor(ink)
                    .multilineTextAlignment(.leading).lineLimit(2).frame(maxWidth: .infinity, alignment: .leading)
            }.buttonStyle(.plain)
            Text(card.progress).font(.system(size: 13)).foregroundColor(muted).lineSpacing(4).lineLimit(3)
                .frame(maxWidth: .infinity, alignment: .leading)
            if card.hasAction {
                VStack(alignment: .leading, spacing: 7) {
                    Label("下一步，需要你", systemImage: "hand.raised").font(.system(size: 11, weight: .semibold))
                    Text(card.action).font(.system(size: 14, weight: .medium)).lineSpacing(4).lineLimit(3)
                }.foregroundColor(statusTint(card.status)).padding(12).frame(maxWidth: .infinity, alignment: .leading)
                    .background(statusTint(card.status).opacity(0.07)).cornerRadius(9)
            } else {
                Label(card.status == "working" ? "Agent 正在处理" : "未识别到明确待办", systemImage: card.status == "working" ? "circle.dotted" : "checkmark")
                    .font(.system(size: 11)).foregroundColor(muted)
            }
            HStack {
                Button("查看详情") { model.selected = card }.buttonStyle(.plain).font(.system(size: 12)).foregroundColor(muted)
                Spacer()
                if card.canReturn {
                    Button { model.jump(card) } label: {
                        Label(model.jumping == card.id ? "正在定位…" : "返回会话", systemImage: "arrow.up.right")
                    }.buttonStyle(.borderedProminent).tint(statusTint(card.status)).disabled(model.jumping != nil)
                } else {
                    Label("需手动返回", systemImage: "arrow.up.right.square").font(.system(size: 11)).foregroundColor(muted)
                        .help(card.returnReason)
                }
            }
        }.padding(20).frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.white).cornerRadius(14)
            .contentShape(RoundedRectangle(cornerRadius: 14))
            .onTapGesture { model.selected = card }  // anywhere on the card opens its details; its buttons still win
            .overlay(RoundedRectangle(cornerRadius: 14).stroke(card.hasAction ? statusTint(card.status).opacity(0.30) : ink.opacity(0.08), lineWidth: 1))
    }
}

struct CardDetail: View {
    let card: SessionCard
    @ObservedObject var model: InboxModel
    @State private var technical = false
    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack { Text(label(card.status)).foregroundColor(statusTint(card.status)); Spacer(); Button("关闭") { model.selected = nil }.keyboardShortcut(.cancelAction) }
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    Text(card.title).font(.system(size: 26, weight: .semibold))
                    Text("\(card.project) · \(card.agent) · \(card.time)").foregroundColor(muted)
                    if card.progressLabel != "最近回复（节选）" || (card.reply ?? "").isEmpty {
                        field(card.progressLabel, card.progress)
                    }
                    if let reply = card.reply, !reply.isEmpty {
                        field(card.status == "working" ? "已保存回复（本轮进行中）" : "最近回复（已保存内容）", reply)
                        Text("保留原有采集长度限制；长回复的中间部分可能省略。").font(.caption).foregroundColor(muted)
                    }
                    field(card.hasAction ? "下一步，需要你" : "需要你做什么", card.action)
                    ForEach(Array(card.options.enumerated()), id: \.offset) { index, option in
                        Text("\(index + 1).  \(option)").padding(10).frame(maxWidth: .infinity, alignment: .leading).background(paper).cornerRadius(7)
                    }
                    if !card.note.isEmpty { field("你的笔记", card.note) }
                    if !card.canReturn { Label(card.returnReason, systemImage: "info.circle").font(.callout).foregroundColor(muted) }
                    DisclosureGroup("技术详情", isExpanded: $technical) {
                        VStack(alignment: .leading, spacing: 10) {
                            field("目录", card.cwd); field("会话 ID", card.id); field("摘要来源", card.source)
                            if !card.auxiliary.isEmpty { field("辅助记录", card.auxiliary) }
                        }.padding(.top, 12)
                    }.foregroundColor(muted)
                }.frame(maxWidth: .infinity, alignment: .leading)
            }
            if card.canReturn { Button("返回会话 ↗") { model.jump(card) }.buttonStyle(.borderedProminent).tint(statusTint(card.status)).disabled(model.jumping != nil) }
            if !model.message.isEmpty { Text(model.message).font(.callout).foregroundColor(muted) }
        }.padding(28).frame(width: 580, height: 610).background(paper).foregroundColor(ink)
    }
    func field(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 7) { Text(title).font(.caption).foregroundColor(muted); Text(value).textSelection(.enabled).lineSpacing(5) }
    }
}

struct InboxView: View {
    @ObservedObject var model: InboxModel
    @ObservedObject var notebook: Notebook
    let groups = ["needs_you", "idle", "working", "ended"]
    var body: some View {
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 26) {
                HStack(spacing: 9) { Image(systemName: "square.stack.3d.up.fill").foregroundColor(statusTint("working")); Text("wherewasi").font(.system(size: 20, weight: .bold)) }.padding(.top, 10)
                Text("回到任务，从这里开始。") .font(.system(size: 12)).foregroundColor(muted)
                VStack(spacing: 7) {
                    nav("all", "全部会话", "square.grid.2x2")
                    nav("needs_you", "需要你处理", "hand.raised")
                    nav("idle", "有新进展", "text.bubble")
                    nav("working", "进行中", "circle.dotted")
                    Divider().padding(.vertical, 6)
                    nav("notebook", "备忘录", "note.text")
                }
                Spacer()
                Toggle("包含辅助与历史记录", isOn: Binding(get: { model.showAll }, set: { model.showAll = $0; model.refresh() })).toggleStyle(.checkbox).font(.system(size: 11))
                Text(model.demo ? "演示数据 · 不执行真实跳转" : "仅在本机读取 · 不上传会话") .font(.system(size: 10)).foregroundColor(muted)
                if model.hidden > 0 { Text("已隐藏 \(model.hidden) 条辅助记录").font(.system(size: 11)).foregroundColor(muted) }
            }.padding(24).frame(width: 225).background(Color(red: 0.91, green: 0.93, blue: 0.90))
            if model.filter == "notebook" {
                NotebookView(book: notebook, demo: model.demo)
            } else {
                inbox
            }
        }.foregroundColor(ink).preferredColorScheme(.light)
            .sheet(item: $model.selected) { CardDetail(card: $0, model: model) }
    }
    private var inbox: some View {
        Group {
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 7) {
                        Text("你的会话收件箱").font(.system(size: 28, weight: .semibold))
                        Text("\(model.cards.filter { $0.hasAction }.count) 个会话需要你 · 其余进展，随时回来查看") .font(.system(size: 12)).foregroundColor(muted)
                    }
                    Spacer()
                    Button { model.refresh() } label: { Image(systemName: "arrow.clockwise") }.buttonStyle(.borderless).help("刷新").disabled(model.loading)
                }.padding(.bottom, 22)
                HStack { Image(systemName: "magnifyingglass").foregroundColor(muted); TextField("搜索任务、项目或 agent", text: $model.query).textFieldStyle(.plain) }
                    .padding(11).background(Color.white.opacity(0.8)).cornerRadius(9).padding(.bottom, 20)
                if !model.error.isEmpty { Label(model.error + " 保留上次读取的内容。", systemImage: "exclamationmark.triangle").foregroundColor(statusTint("needs_you")).padding(.bottom, 12) }
                if !model.message.isEmpty { HStack { Text(model.message).font(.callout); Spacer(); Button("关闭") { model.message = "" } }.padding(10).background(Color.white).cornerRadius(8).padding(.bottom, 12) }
                ScrollView {
                    VStack(alignment: .leading, spacing: 25) {
                        if model.filtered.isEmpty {
                            VStack(spacing: 12) { Image(systemName: "tray").font(.largeTitle); Text(!model.loadedOnce && model.loading ? "正在读取本地会话…" : model.filter == "needs_you" ? "目前没有会话需要你处理" : "没有匹配的会话").font(.title3); Text(model.cards.isEmpty ? "继续使用已安装 hooks 的 Claude 或 Codex，会话会自动出现在这里。" : "可以切换分类，或清空搜索查看其他会话。").font(.callout).foregroundColor(muted) }.frame(maxWidth: .infinity).padding(50)
                        }
                        ForEach(groups, id: \.self) { status in
                            let cards = model.filtered.filter { $0.status == status }
                            if !cards.isEmpty {
                                VStack(alignment: .leading, spacing: 13) {
                                    HStack(spacing: 8) { Circle().fill(statusTint(status)).frame(width: 7, height: 7); Text(label(status)).font(.system(size: 13, weight: .semibold)); Text("\(cards.count)").foregroundColor(muted).font(.system(size: 12)) }
                                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 305), spacing: 16)], alignment: .leading, spacing: 16) {
                                        ForEach(cards) { card in SessionTile(card: card, model: model) }
                                    }
                                }
                            }
                        }
                    }.padding(1).padding(.bottom, 20)
                }
            }.padding(28).background(paper)
        }
    }
    func nav(_ status: String, _ title: String, _ symbol: String) -> some View {
        Button { model.filter = status } label: {
            HStack { Image(systemName: symbol).frame(width: 18); Text(title); Spacer(); Text(status == "notebook" ? "" : "\(model.cards.filter { status == "all" || $0.status == status }.count)").font(.system(size: 11, design: .monospaced)) }
                .font(.system(size: 12, weight: model.filter == status ? .semibold : .regular))
                .padding(11).background(model.filter == status ? Color.white.opacity(0.85) : Color.clear).cornerRadius(8)
                .contentShape(RoundedRectangle(cornerRadius: 8))  // the whole row is clickable, not just its text
        }.buttonStyle(.plain)
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    var window: NSWindow!
    var item: NSStatusItem!
    let model = InboxModel()
    lazy var notebook = Notebook(demo: model.demo)
    func applicationDidFinishLaunching(_ notification: Notification) {
        let menu = NSMenu()
        let appMenu = NSMenuItem(); menu.addItem(appMenu)
        appMenu.submenu = NSMenu()
        appMenu.submenu?.addItem(withTitle: "退出 wherewasi", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let editItem = NSMenuItem(title: "编辑", action: nil, keyEquivalent: "")
        let editMenu = NSMenu(title: "编辑")
        for (title, action, key) in [("剪切", "cut:", "x"), ("复制", "copy:", "c"), ("粘贴", "paste:", "v"), ("全选", "selectAll:", "a")] {
            editMenu.addItem(withTitle: title, action: Selector(action), keyEquivalent: key)
        }
        editMenu.insertItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z", at: 0)
        let redo = editMenu.insertItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "z", at: 1)
        redo.keyEquivalentModifierMask = [.command, .shift]
        editItem.submenu = editMenu; menu.addItem(editItem)
        NSApp.mainMenu = menu
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1130, height: 820), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        if CommandLine.arguments.contains("--compact") { window.setContentSize(NSSize(width: 850, height: 680)) }
        window.title = "wherewasi"; window.minSize = NSSize(width: 850, height: 600)
        if model.demo && CommandLine.arguments.contains("--notebook") { model.filter = "notebook" }
        window.contentView = NSHostingView(rootView: InboxView(model: model, notebook: notebook))
        window.isReleasedWhenClosed = false; window.center(); window.makeKeyAndOrderFront(nil)
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.title = "◧ 0"
        item.button?.target = self; item.button?.action = #selector(showWindow)
        model.onCount = { [weak self] count in self?.item.button?.title = "◧ \(count)" }
        model.start()
        NSApp.activate(ignoringOtherApps: true)
        // Reproducible rendering of our own demo view, not a desktop capture.
        if let at = CommandLine.arguments.firstIndex(of: "--render-demo"), at + 1 < CommandLine.arguments.count, model.demo {
            let path = CommandLine.arguments[at + 1]
            DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
                if let view = self.window.contentView, let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                    view.cacheDisplay(in: view.bounds, to: bitmap)
                    if let data = bitmap.representation(using: .png, properties: [:]) { try? data.write(to: URL(fileURLWithPath: path)) }
                }
                NSApp.terminate(nil)
            }
        }
    }
    @objc func showWindow() { window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true) }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool { showWindow(); return true }
}
let application = NSApplication.shared
let delegate = AppDelegate()
application.setActivationPolicy(.regular)
application.delegate = delegate
application.run()
