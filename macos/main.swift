import AppKit
import SwiftUI

struct Snapshot: Codable { let cards: [SessionCard]; let hidden: Int }
struct JumpResult: Codable { let ok: Bool; let message: String; var reply: String? }
struct ReplyRequest: Encodable { let id: String; let turn: Int; let prompt: String }
struct BridgeConfig: Codable { let python, source: String }

final class InboxModel: ObservableObject {
    @Published var cards: [SessionCard] = []
    @Published var hidden = 0
    @Published var showAll = false
    @Published var query = ""
    @Published var filter = "all"
    @Published var project: String?
    @Published var error = ""
    @Published var message = ""
    @Published var loading = false
    private var refreshing = false
    @Published var loadedOnce = false
    @Published var jumping: String? = nil
    @Published var sending = Set<String>()
    @Published var drafts = [String: String]()
    @Published var delivery = [String: String]()
    @Published var selected: SessionCard? = nil
    var terminalAction: ((String, Bool) -> Bool)?
    var onCount: ((Int) -> Void)?
    var timer: Timer?
    let demo = CommandLine.arguments.contains("--demo")
    @Published private(set) var pinned = Set(UserDefaults.standard.stringArray(forKey: "pinnedSessions") ?? [])
    @Published private var seen = UserDefaults.standard.dictionary(forKey: "seenReplies") as? [String: String] ?? [:]
    func togglePin(_ card: SessionCard) {
        if pinned.contains(card.id) { pinned.remove(card.id) } else { pinned.insert(card.id) }
        if !demo { UserDefaults.standard.set(Array(pinned), forKey: "pinnedSessions") }
    }
    func unread(_ card: SessionCard) -> Bool {
        guard let version = card.replyVersion else { return false }
        return seen[card.id] != version
    }
    func markRead(_ card: SessionCard) {
        guard let version = card.replyVersion, seen[card.id] != version else { return }
        seen[card.id] = version
        if !demo { UserDefaults.standard.set(seen, forKey: "seenReplies") }
    }
    var filtered: [SessionCard] {
        let matches = cards.filter {
            (filter != "unread" || unread($0)) &&
            $0.matches(status: filter == "unread" ? "all" : filter, project: project, query: query)
        }
        return matches.filter { pinned.contains($0.id) } + matches.filter { !pinned.contains($0.id) }
    }
    func clearSearch() {
        query = ""
        project = nil
    }
    func start() {
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.refresh(silent: true) }
    }
    func sendReply(_ card: SessionCard) {
        guard !demo, let turn = card.turn, card.replyBlock == "", !sending.contains(card.id),
              let text = drafts[card.id], !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              text.unicodeScalars.count <= 6000 else { return }
        let request = ReplyRequest(id: card.id, turn: turn, prompt: text)
        sending.insert(card.id)
        delivery[card.id] = nil
        DispatchQueue.global(qos: .userInitiated).async {
            let result: JumpResult
            do {
                let input = try JSONEncoder().encode(request)
                result = try JSONDecoder().decode(JumpResult.self, from: self.bridge(["reply"], input: input))
            } catch {
                result = JumpResult(ok: false, message: "暂时无法确认发送结果，请先核对原会话。")
            }
            DispatchQueue.main.async {
                self.sending.remove(card.id)
                if result.ok && self.drafts[card.id] == text { self.drafts[card.id] = nil }
                self.delivery[card.id] = result.message + (result.reply.map { "\n" + $0 } ?? "")
                self.refresh(silent: true)
            }
        }
    }

    func bridge(_ args: [String], input: Data? = nil) throws -> Data {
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
        let stdin = Pipe()
        if input != nil { process.standardInput = stdin }
        try process.run()
        if let input {
            defer { try? stdin.fileHandleForWriting.close() }
            try stdin.fileHandleForWriting.write(contentsOf: input)
        }
        let timeout = DispatchWorkItem { if process.isRunning { process.terminate() } }
        DispatchQueue.global().asyncAfter(deadline: .now() + (input == nil ? 15 : 1830), execute: timeout)
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        timeout.cancel()
        if process.terminationStatus != 0 {
            let reason = String(data: data, encoding: .utf8) ?? ""
            throw NSError(domain: "Wherewasi", code: 1, userInfo: [NSLocalizedDescriptionKey: "无法读取本地会话（退出码 \(process.terminationStatus)）：\(reason.suffix(800))"])
        }
        return data
    }
    func refresh(silent: Bool = false) {
        guard !refreshing else { return }
        refreshing = true
        if !silent { loading = true }
        let all = showAll
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let data = self.demo ? try Data(contentsOf: Bundle.main.url(forResource: "demo", withExtension: "json")!) : try self.bridge(["snapshot"] + (all ? ["--all"] : []))
                let result = try JSONDecoder().decode(Snapshot.self, from: data)
                DispatchQueue.main.async {
                    self.refreshing = false
                    if self.loading { self.loading = false }
                    guard all == self.showAll else { self.refresh(); return }
                    let incoming = result.cards.map { item -> SessionCard in
                        guard let id = item.terminalID, self.terminalAction?(id, false) == true else { return item }
                        var card = item
                        card.canReturn = true
                        card.returnReason = "返回内置终端"
                        card.replyBlock = "此会话已在内置终端打开，直接回到原标签页输入。"
                        return card
                    }
                    if self.cards != incoming {
                        self.cards = incoming
                        if let current = self.selected {
                            let fresh = incoming.first { $0.id == current.id }
                            if fresh != current { self.selected = fresh }
                        }
                        self.onCount?(result.cards.filter { $0.hasAction }.count)
                    }
                    if self.hidden != result.hidden { self.hidden = result.hidden }
                    if !self.error.isEmpty { self.error = "" }
                    if !self.loadedOnce { self.loadedOnce = true }
                }
            } catch {
                DispatchQueue.main.async {
                    self.refreshing = false
                    self.error = error.localizedDescription
                    self.loading = false
                }
            }
        }
    }
    func jump(_ card: SessionCard) {
        guard card.canReturn, jumping == nil else { return }
        if demo { message = "演示模式不会打开真实会话。"; return }
        if let id = card.terminalID, terminalAction?(id, true) == true {
            selected = nil
            filter = "terminal"
            return
        }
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
let muted = Color(red: 0.34, green: 0.40, blue: 0.38)
let forest = Color(red: 0.14, green: 0.36, blue: 0.29)
let sage = Color(red: 0.89, green: 0.93, blue: 0.88)
func statusTint(_ status: String) -> Color {
    switch status {
    case "needs_you": return Color(red: 0.69, green: 0.27, blue: 0.12)
    case "working": return Color(red: 0.22, green: 0.43, blue: 0.34)
    default: return Color(red: 0.27, green: 0.40, blue: 0.54)
    }
}
func label(_ status: String) -> String {
    switch status {
    case "needs_you": return "需要你处理"
    case "working": return "进行中"
    case "ended": return "已结束"
    case "unread": return "未读回复"
    default: return "已回复与空闲"
    }
}

/// The one thing to know about a session: do you have to do something?
func verdict(_ card: SessionCard) -> (title: String, symbol: String) {
    if card.hasAction { return ("需要你处理", "hand.raised.fill") }
    switch card.status {
    case "working": return ("正在处理", "circle.dotted")
    case "ended": return ("会话已结束", "checkmark.circle")
    default: return card.unanswered ? ("本轮暂无回复", "pause.circle") : ("已回复 · 暂无待办", "checkmark.circle")
    }
}

/// Agent replies are Markdown. Line by line: headings, bullets and inline styles; everything else as written.
func markdown(_ text: String) -> AttributedString {
    var out = AttributedString(), fenced = false
    for (n, raw) in text.components(separatedBy: "\n").enumerated() {
        if n > 0 { out += AttributedString("\n") }
        let trimmed = raw.trimmingCharacters(in: .whitespaces)
        if trimmed.hasPrefix("```") { fenced.toggle(); continue }
        if fenced { var code = AttributedString(raw); code.font = .system(size: 12, design: .monospaced); out += code; continue }
        var line = raw, heading = false
        if let mark = trimmed.range(of: "^#{1,6} +", options: .regularExpression) { line = String(trimmed[mark.upperBound...]); heading = true }
        else if let mark = line.range(of: "^\\s*[-*] +", options: .regularExpression) {
            line = line[mark].prefix { $0 == " " } + "•  " + line[mark.upperBound...]
        }
        var part = (try? AttributedString(markdown: line, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))) ?? AttributedString(line)
        // An agent's links can name local files or other apps: only web links stay clickable.
        for run in part.runs where run.link != nil && !["http", "https"].contains(run.link?.scheme?.lowercased() ?? "") { part[run.range].link = nil }
        if heading { part.font = .system(size: 14, weight: .semibold) }
        out += part
    }
    return out
}

struct SessionPin: View {
    let card: SessionCard
    @ObservedObject var model: InboxModel
    var body: some View {
        let active = model.pinned.contains(card.id)
        Button { model.togglePin(card) } label: {
            Image(systemName: active ? "pin.fill" : "pin")
                .foregroundColor(active ? forest : muted).frame(width: 24, height: 24)
        }.buttonStyle(.plain).help(active ? "取消置顶" : "置顶到分组最前")
            .accessibilityLabel(active ? "取消置顶" : "置顶会话")
    }
}

struct SessionTile: View {
    let card: SessionCard
    @ObservedObject var model: InboxModel
    var body: some View {
        VStack(alignment: .leading, spacing: 15) {
            HStack {
                if model.unread(card) { Circle().fill(Color.blue).frame(width: 7, height: 7).accessibilityLabel("未读") }
                Text(card.origin).font(.system(size: 11, weight: .semibold))
                    .padding(.horizontal, 8).padding(.vertical, 5).background(paper).cornerRadius(5)
                Text(card.project).font(.system(size: 12)).foregroundColor(muted).lineLimit(1)
                Spacer()
                Text(card.time).font(.system(size: 11)).foregroundColor(muted)
                SessionPin(card: card, model: model)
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
                Label(verdict(card).title, systemImage: verdict(card).symbol)
                    .font(.system(size: 11)).foregroundColor(muted)
            }
            HStack {
                Button("查看详情") { model.selected = card }.buttonStyle(.plain).font(.system(size: 12)).foregroundColor(muted)
                Spacer()
                if card.canReturn {
                    Button { model.jump(card) } label: {
                        Label(model.jumping == card.id ? "正在打开…" : card.openLabel, systemImage: "arrow.up.right")
                    }.buttonStyle(.borderedProminent).tint(statusTint(card.status)).disabled(model.jumping != nil)
                } else {
                    Text(card.returnReason).font(.system(size: 11)).foregroundColor(muted).lineLimit(1).help(card.returnReason)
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
    let book: Notebook
    @State private var technical = false
    @State private var earlier = false
    @State private var fullPrompt = false
    @State private var fullAction = false
    @State private var copied = false
    /// Where the latest exchange starts: your last message.
    private var split: Int { card.messages?.lastIndex { $0.role == "user" } ?? 0 }
    private var tint: Color { statusTint(card.status) }
    var body: some View {
        VStack(spacing: 0) {
            header.padding(.horizontal, 26).padding(.top, 22).padding(.bottom, 16)
            Divider()
            scroller
            Divider()
            if !model.demo {
                composer.padding(.horizontal, 26).padding(.top, 12)
            }
            footer.padding(.horizontal, 26).padding(.vertical, 14)
        }.frame(width: 640, height: min(720, (NSApp.mainWindow?.screen?.visibleFrame.height ?? 820) - 84))
            .background(paper).foregroundColor(ink).tint(forest)
            .onAppear { if NSApp.isActive { model.markRead(card) } }
            .onChange(of: card.replyVersion) { _ in if NSApp.isActive { model.markRead(card) } }
            .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                model.markRead(card)
            }
            .onChange(of: card.latestReply) { _ in copied = false }
    }
    @ViewBuilder private var composer: some View {
        let busy = model.sending.contains(card.id)
        let text = Binding<String>(get: { model.drafts[card.id] ?? "" },
                                   set: { model.drafts[card.id] = $0 })
        VStack(alignment: .leading, spacing: 7) {
            if let message = model.delivery[card.id], !message.isEmpty {
                HStack(alignment: .top, spacing: 10) {
                    ScrollView {
                        Text("上次发送 · " + message).textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }.frame(height: message.contains("\n") ? 90 : 36)
                    Button { model.delivery[card.id] = nil } label: {
                        Image(systemName: "xmark.circle.fill")
                    }.buttonStyle(.plain).help("关闭上次发送的提示")
                }.foregroundColor(statusTint("needs_you"))
            }
            if busy {
                HStack {
                    ProgressView().controlSize(.small)
                    Text("正在本机继续这条会话，可返回列表。请勿同时在原窗口输入。")
                }
            } else if let reason = card.replyBlock, !reason.isEmpty {
                Label(reason, systemImage: "info.circle").foregroundColor(muted)
            } else if card.replyBlock == "" {
                HStack(alignment: .bottom, spacing: 10) {
                    TextField("给 " + card.origin + " 发送下一条指令…", text: text, axis: .vertical)
                        .lineLimit(2...5).textFieldStyle(.plain).font(.system(size: 14))
                        .padding(10).background(Color.white).cornerRadius(8)
                        .overlay(RoundedRectangle(cornerRadius: 8).stroke(ink.opacity(0.15)))
                    Button { model.sendReply(card) } label: {
                        Label("发送", systemImage: "paperplane.fill")
                    }.buttonStyle(.borderedProminent).controlSize(.large)
                        .keyboardShortcut(.return, modifiers: .command)
                        .disabled(text.wrappedValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ||
                                  text.wrappedValue.unicodeScalars.count > 6000)
                }
                Text(text.wrappedValue.unicodeScalars.count > 6000 ? "最多 6000 个字符" :
                     "⌘↩ 发送 · 在本机用 CLI 续聊，原终端可能需重新载入。请勿两边同时输入。")
                    .foregroundColor(muted)
            }
        }.font(.callout).frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder var scroller: some View {
        // Rendering to a file can't draw a scroll view's contents.
        if model.demo && CommandLine.arguments.contains("--render-demo") {
            content.fixedSize(horizontal: false, vertical: true).frame(maxHeight: .infinity, alignment: .top).clipped()
        } else {
            ScrollView { content }
        }
    }
    var header: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Text(card.origin).font(.system(size: 11, weight: .semibold)).padding(.horizontal, 8).padding(.vertical, 4).background(Color.white).cornerRadius(5)
                Text("\(card.project) · \(card.time)").font(.system(size: 12)).foregroundColor(muted).lineLimit(1).truncationMode(.middle)
                Spacer()
                SessionPin(card: card, model: model)
                Button { model.selected = nil } label: { Image(systemName: "xmark").font(.system(size: 12, weight: .semibold)) }
                    .buttonStyle(.borderless).keyboardShortcut(.cancelAction).help("关闭").accessibilityLabel("关闭")
            }
            Text(card.title).font(.system(size: 20, weight: .semibold)).lineLimit(2).textSelection(.enabled)
        }.frame(maxWidth: .infinity, alignment: .leading)
    }
    var content: some View {
        VStack(alignment: .leading, spacing: 20) {
            status
            conversation
            history
            if !card.note.isEmpty { field("你的笔记", card.note) }
            DisclosureGroup("技术详情", isExpanded: $technical) {
                VStack(alignment: .leading, spacing: 10) {
                    field("目录", card.cwd); field("会话 ID", card.id); field("摘要来源", card.source)
                    if !card.auxiliary.isEmpty { field("辅助记录", card.auxiliary) }
                }.padding(.top, 12).frame(maxWidth: .infinity, alignment: .leading)
            }.font(.system(size: 12)).foregroundColor(muted)
        }.padding(26).frame(maxWidth: .infinity, alignment: .leading)
    }
    // Measure at the sheet's actual text widths. Character counts are misleading
    // for mixed Chinese, English and explicit line breaks.
    func isLong(_ text: String, width: CGFloat, size: CGFloat) -> Bool {
        let font = NSFont.systemFont(ofSize: size, weight: .medium)
        let bounds = (text as NSString).boundingRect(with: NSSize(width: width, height: .greatestFiniteMagnitude),
            options: [.usesLineFragmentOrigin, .usesFontLeading], attributes: [.font: font])
        return bounds.height > 2 * ceil(font.ascender - font.descender + font.leading)
    }

    var status: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Label(verdict(card).title, systemImage: verdict(card).symbol)
                    .font(.system(size: 13, weight: .semibold)).foregroundColor(tint)
                Spacer()
                if card.hasAction && (!card.options.isEmpty || isLong(card.action, width: 550, size: 15)) {
                    let expand = card.options.isEmpty ? "展开待办" : "查看 \(card.options.count) 个选项"
                    Button(fullAction ? "收起" : expand) { fullAction.toggle() }
                        .buttonStyle(.link).font(.callout)
                }
            }
            if card.hasAction {
                Text(card.action).font(.system(size: 15, weight: .medium)).lineSpacing(3)
                    .textSelection(.enabled).lineLimit(fullAction ? nil : 2).help(card.action)
                if fullAction {
                    ForEach(Array(card.options.enumerated()), id: \.offset) { index, option in
                        Text("\(index + 1).  \(option)").font(.system(size: 13)).textSelection(.enabled)
                            .padding(9).frame(maxWidth: .infinity, alignment: .leading).background(Color.white).cornerRadius(7)
                    }
                }
            }
        }.padding(14).background(tint.opacity(0.09)).cornerRadius(11)
    }

    @ViewBuilder var conversation: some View {
        let all = card.messages ?? []
        if let question = all.last(where: { $0.role == "user" }), question.text != card.title {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("你的提问").font(.callout.weight(.medium)).foregroundColor(muted)
                    Spacer()
                    if isLong(question.text, width: 580, size: 13) {
                        Button(fullPrompt ? "收起" : "展开提问") { fullPrompt.toggle() }.buttonStyle(.link).font(.callout)
                    }
                }
                Text(question.text).lineLimit(fullPrompt ? nil : 2).lineSpacing(3).textSelection(.enabled)
            }
        }
        if !card.latestReply.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text(card.status == "working" ? "上一轮回复" : "最近回复").font(.system(size: 13, weight: .semibold)).foregroundColor(forest)
                    Spacer()
                    Button {
                        NSPasteboard.general.clearContents()
                        copied = NSPasteboard.general.setString(card.latestReply, forType: .string)
                    } label: {
                        Label(copied ? "已复制" : "复制回复", systemImage: copied ? "checkmark" : "doc.on.doc")
                    }.buttonStyle(.borderless).font(.callout)
                }
                Text(markdown(card.latestReply)).font(.system(size: 14)).lineSpacing(4).textSelection(.enabled)
                if card.latestReply.contains("\n…\n") {
                    Text("回复有省略，完整内容请在原会话查看。").font(.caption).foregroundColor(muted)
                }
            }.padding(16).frame(maxWidth: .infinity, alignment: .leading).background(Color.white).cornerRadius(12)
        } else if all.isEmpty {
            field(card.progressLabel, card.progress)
        } else if card.status == "working" {
            Label("正在写回复…", systemImage: "ellipsis").foregroundColor(muted)
        } else {
            Text("没有保存到这一轮的回复，打开原会话查看。").foregroundColor(muted)
        }
    }

    @ViewBuilder var history: some View {
        let all = card.messages ?? []
        if split > 0 {
            DisclosureGroup("更早的对话（\(all[..<split].filter { $0.role == "user" }.count) 轮）", isExpanded: $earlier) {
                LazyVStack(alignment: .leading, spacing: 14) {
                    ForEach(0..<split, id: \.self) { index in
                        let message = all[index]
                        let mine = message.role == "user"
                        VStack(alignment: .leading, spacing: 6) {
                            Text(mine ? "你" : card.origin).font(.caption).foregroundColor(muted)
                            Text(mine ? AttributedString(message.text) : markdown(message.text))
                                .font(.body).foregroundColor(ink).lineSpacing(3).textSelection(.enabled)
                        }.padding(12).frame(maxWidth: .infinity, alignment: .leading)
                            .background(mine ? sage : Color.white).cornerRadius(9)
                    }
                }.padding(.top, 12)
            }.font(.system(size: 12)).foregroundColor(muted)
        }
    }
    var footer: some View {
        HStack(spacing: 12) {
            Button {
                book.capture(card)
                model.selected = nil
                model.filter = "notebook"
            } label: {
                if book.savedSnapshot(for: card) != nil {
                    Label("查看已存笔记", systemImage: "note.text")
                } else {
                    Label("存到备忘录", systemImage: "note.text.badge.plus")
                }
            }.controlSize(.large).fixedSize().disabled(!book.loaded)
                .help(book.loaded ? "将当前待办和最新回复保存为可编辑的笔记" : book.problem)
            if !model.message.isEmpty { Text(model.message).font(.system(size: 12)).foregroundColor(muted).lineLimit(2) }
            else if !card.canReturn { Label(card.returnReason, systemImage: "info.circle").font(.system(size: 12)).foregroundColor(muted).lineLimit(2) }
            Spacer()
            if card.canReturn {
                Button { model.jump(card) } label: {
                    Label(model.jumping == card.id ? "正在打开…" : card.openLabel, systemImage: "arrow.up.right").padding(.horizontal, 6)
                }.buttonStyle(.borderedProminent).controlSize(.large).tint(tint).disabled(model.jumping != nil)
            }
        }.frame(minHeight: 30)
    }
    func field(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 6) { Text(title).font(.system(size: 11, weight: .semibold)).foregroundColor(muted); Text(value).font(.system(size: 13)).foregroundColor(ink).textSelection(.enabled).lineSpacing(4) }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    var window: NSWindow!
    var item: NSStatusItem!
    let model = InboxModel()
    @MainActor lazy var terminals = TerminalWorkspace()
    lazy var notebook = Notebook(demo: model.demo)
    func applicationDidFinishLaunching(_ notification: Notification) {
        // Load the packaged artwork directly even if the Dock cached a placeholder
        // for a previous local build at this same path.
        if let url = Bundle.main.url(forResource: "AppIcon", withExtension: "icns"),
           let icon = NSImage(contentsOf: url), icon.isValid {
            NSApp.applicationIconImage = icon
        }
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
        if model.demo && CommandLine.arguments.contains("--tasks") { model.filter = "tasks" }
        model.terminalAction = { [weak self] id, activate in
            guard let workspace = self?.terminals,
                  let tab = workspace.tabs.first(where: { $0.id.uuidString == id && !$0.ended }) else { return false }
            if activate { workspace.selected = tab.id }
            return true
        }
        if !model.demo && (CommandLine.arguments.contains("--terminal") ||
                          UserDefaults.standard.bool(forKey: "lastPageWasTerminal")) {
            model.filter = "terminal"
        }
        notebook.load()
        window.contentView = NSHostingView(rootView: InboxView(model: model, notebook: notebook, terminals: terminals))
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
            if let d = CommandLine.arguments.firstIndex(of: "--detail"), d + 1 < CommandLine.arguments.count {  // a card's details instead
                let id = CommandLine.arguments[d + 1]
                DispatchQueue.main.asyncAfter(deadline: .now() + 1) {
                    guard let card = self.model.cards.first(where: { $0.id == id }) else { return }
                    self.window.minSize = .zero
                    self.window.contentView = NSHostingView(rootView: CardDetail(card: card, model: self.model, book: self.notebook).preferredColorScheme(.light))
                    self.window.setContentSize(NSSize(width: 640, height: 720))
                }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
                if let view = self.window.contentView, let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                    view.cacheDisplay(in: view.bounds, to: bitmap)
                    if let data = bitmap.representation(using: .png, properties: [:]) { try? data.write(to: URL(fileURLWithPath: path)) }
                }
                NSApp.terminate(nil)
            }
        }
    }
    func applicationDidResignActive(_ notification: Notification) { notebook.flush() }

    func applicationWillTerminate(_ notification: Notification) {
        for tab in terminals.tabs { tab.stop() }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        notebook.flush()
        if !model.sending.isEmpty {
            let wait = NSAlert()
            wait.messageText = "本机还有任务正在回复"
            wait.informativeText = "关闭窗口可让任务继续。请在收到结果后退出应用。"
            wait.runModal()
            return .terminateCancel
        }
        guard terminals.allowQuit() else { return .terminateCancel }
        guard notebook.dirty else { return .terminateNow }
        let alert = NSAlert()
        alert.messageText = "备忘录还有未保存的修改"
        alert.informativeText = notebook.problem
        alert.addButton(withTitle: "返回编辑")
        alert.addButton(withTitle: "放弃修改并退出")
        if alert.runModal() == .alertSecondButtonReturn { return .terminateNow }
        showWindow()
        model.selected = nil
        model.filter = "notebook"
        return .terminateCancel
    }
    @objc func showWindow() { window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true) }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool { showWindow(); return true }
}
let application = NSApplication.shared
let delegate = AppDelegate()
application.setActivationPolicy(.regular)
application.delegate = delegate
application.run()
