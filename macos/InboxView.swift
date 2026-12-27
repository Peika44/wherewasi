import SwiftUI

struct SearchField: View {
    let prompt: String
    @Binding var query: String
    @FocusState private var focused: Bool

    var body: some View {
        HStack(spacing: 8) {
            Button { focused = true } label: { Image(systemName: "magnifyingglass") }
                .keyboardShortcut("f").help("搜索 (⌘F)")
            TextField(prompt, text: $query).textFieldStyle(.plain).focused($focused).foregroundColor(ink)
            if !query.isEmpty {
                Button { query = ""; focused = true } label: { Image(systemName: "xmark.circle.fill") }
                    .help("清空搜索")
            } else if !focused {
                Text("⌘F").font(.system(size: 11)).foregroundColor(muted)
            }
        }.buttonStyle(.plain).foregroundColor(muted).padding(.horizontal, 11).frame(height: 36)
            .background(Color.white).cornerRadius(9)
            .overlay(RoundedRectangle(cornerRadius: 9).stroke(focused ? forest : ink.opacity(0.11)))
    }
}

struct InboxView: View {
    @ObservedObject var model: InboxModel
    let notebook: Notebook
    @ObservedObject var terminals: TerminalWorkspace
    @StateObject private var panel = RemotePanel()
    @State private var taskDraft = ""
    @State private var destination: UUID?
    var body: some View {
        HStack(spacing: 0) {
            Sidebar(model: model, book: notebook, terminalCount: terminals.tabs.count, hasPanel: panel.url != nil && !model.demo)
            if model.filter == "terminal" {
                TerminalWorkspaceView(workspace: terminals, model: model)
            } else if model.filter == "remote" {
                RemotePanelView(panel: panel)
            } else if model.filter == "notebook" {
                NotebookView(book: notebook, model: model, demo: model.demo)
            } else if model.filter == "tasks" {
                TasksView(book: notebook, model: model, draft: $taskDraft, destination: $destination)
            } else {
                SessionsView(model: model)
            }
        }.foregroundColor(ink).tint(forest).preferredColorScheme(.light)
            .onChange(of: model.filter) { value in
                if !model.demo { UserDefaults.standard.set(value == "terminal", forKey: "lastPageWasTerminal") }
            }
            .sheet(item: $model.selected) { card in
                CardDetail(card: model.selected ?? card, model: model, book: notebook)
            }
    }
}

private struct Sidebar: View {
    @ObservedObject var model: InboxModel
    @ObservedObject var book: Notebook
    let terminalCount: Int
    let hasPanel: Bool
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 9) {
                Image(systemName: "square.stack.3d.up.fill").foregroundColor(forest)
                Text("wherewasi").font(.system(size: 20, weight: .bold))
            }.padding(.leading, 9).padding(.bottom, 22)
            section("会话")
            nav("all", "全部会话", "tray")
            nav("needs_you", "需要你处理", "hand.raised")
            nav("working", "进行中", "circle.dotted")
            nav("unread", "未读回复", "envelope")
            nav("idle", "已回复与空闲", "text.bubble")
            if !model.demo {
                nav("terminal", "本机终端", "terminal").keyboardShortcut("j").help("打开本机终端 (⌘J)")
            }
            if hasPanel {
                nav("remote", "远程任务", "paperplane")
                    .help("在 App 内新建远程任务或继续发送指令 (⌘⇧P)")
                    .keyboardShortcut("p", modifiers: [.command, .shift])
            }
            Divider().padding(.vertical, 9)
            HStack {
                section("个人")
                Spacer()
                if model.filter != "notebook" {
                    Button {
                        book.add(Memo())
                        model.filter = "notebook"
                    } label: { Image(systemName: "square.and.pencil").frame(width: 24, height: 18) }
                    .disabled(!book.loaded).buttonStyle(.plain).keyboardShortcut("n").help("新建备忘录 (⌘N)")
                }
            }
            nav("tasks", "我的待办", "checklist")
            nav("notebook", "备忘录", "note.text")
            if !book.problem.isEmpty {
                Label("请检查备忘录", systemImage: "exclamationmark.triangle").font(.caption).foregroundColor(statusTint("needs_you"))
            }
            let pins = book.notes.filter(\.pinned).sorted { $0.updated > $1.updated }
            if !pins.isEmpty {
                ScrollView {
                    VStack(alignment: .leading, spacing: 3) {
                        ForEach(pins) { memo in
                            Button {
                                book.query = ""
                                book.selection = memo.id
                                model.filter = "notebook"
                            } label: {
                                HStack(spacing: 7) {
                                    Image(systemName: "pin.fill").font(.system(size: 10))
                                    Text(memo.name).lineLimit(1)
                                    Spacer(minLength: 0)
                                }.contentShape(Rectangle()).padding(.vertical, 6)
                            }.font(.system(size: 12)).buttonStyle(.plain)
                                .foregroundColor(model.filter == "notebook" && book.selection == memo.id ? forest : muted)
                        }
                    }.padding(.leading, 15)
                }
            }
            Spacer(minLength: 6)
            if !["notebook", "tasks", "remote", "terminal"].contains(model.filter) {
                Toggle("包含辅助与历史记录", isOn: Binding(get: { model.showAll }, set: { model.showAll = $0; model.refresh() }))
                    .toggleStyle(.checkbox).font(.system(size: 11))
                if model.hidden > 0 && !model.showAll {
                    Text("已隐藏 \(model.hidden) 条辅助记录").font(.caption).foregroundColor(muted)
                }
            }
            Label(model.demo ? "演示模式" : model.filter == "remote" ? "在远程电脑执行" : "仅保存在本机",
                  systemImage: model.demo ? "play.circle" : model.filter == "remote" ? "network" : "internaldrive")
                .font(.system(size: 11)).foregroundColor(muted).padding(.top, 10)
        }.padding(.horizontal, 15).padding(.vertical, 24).frame(width: 203)
            .frame(maxHeight: .infinity).background(Color(red: 0.91, green: 0.93, blue: 0.90))
    }

    func section(_ text: String) -> some View {
        Text(text).font(.system(size: 11, weight: .medium)).foregroundColor(muted).padding(.leading, 11)
    }

    func nav(_ status: String, _ title: String, _ symbol: String) -> some View {
        let active = model.filter == status
        let count: Int
        switch status {
        case "terminal": count = terminalCount
        case "remote": count = 0
        case "notebook": count = book.notes.count
        case "tasks": count = book.pendingCount
        case "unread": count = model.cards.filter(model.unread).count
        default: count = model.cards.filter { status == "all" || $0.status == status }.count
        }
        return Button {
            model.filter = status
        } label: {
            HStack {
                Image(systemName: symbol).frame(width: 18)
                Text(title)
                Spacer()
                if status != "remote" {
                    Text("\(count)").monospacedDigit().font(.system(size: 12, weight: .medium))
                    .foregroundColor(active ? .white : status == "needs_you" && count > 0 ? statusTint(status) : muted)
                }
            }.font(.system(size: 13, weight: active ? .semibold : .regular))
                .foregroundColor(active ? .white : ink).padding(.horizontal, 10).frame(height: 36)
                .background(active ? forest : Color.clear).cornerRadius(9).contentShape(Rectangle())
        }.buttonStyle(.plain)
    }
}

private struct SessionsView: View {
    @ObservedObject var model: InboxModel
    @AppStorage("useCardGrid") private var grid = false
    @State private var showEnded = false
    private let groups = ["needs_you", "working", "idle", "ended"]
    private var filtering: Bool { !model.query.isEmpty || model.project != nil }
    private var projects: [String] { Set(model.cards.map(\.project)).sorted() }

    var body: some View {
        let matches = model.filtered
        let grouped = Dictionary(grouping: matches, by: \.status)
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 12) {
                Text(model.filter == "all" ? "会话收件箱" : label(model.filter)).font(.system(size: 25, weight: .semibold))
                Text("\(matches.count) 条").foregroundColor(muted)
                Spacer()
                Picker("视图", selection: $grid) {
                    Image(systemName: "list.bullet").tag(false).help("列表")
                    Image(systemName: "square.grid.2x2").tag(true).help("卡片")
                }.pickerStyle(.segmented).labelsHidden().frame(width: 76)
                Button { model.refresh() } label: { Image(systemName: "arrow.clockwise") }
                    .buttonStyle(.borderless).keyboardShortcut("r").help("刷新 (⌘R)").disabled(model.loading)
            }
            HStack(spacing: 10) {
                SearchField(prompt: "搜索任务、进展、待办或回复", query: $model.query)
                Menu {
                    Button("全部项目") { model.project = nil }
                    Divider()
                    ForEach(projects, id: \.self) { name in
                        Button { model.project = name } label: {
                            if name == model.project { Label(name, systemImage: "checkmark") } else { Text(name) }
                        }
                    }
                } label: {
                    Label(model.project ?? "全部项目", systemImage: "folder").lineLimit(1)
                }.frame(width: 148)
            }
            if !model.error.isEmpty {
                Label(model.error + " 保留上次读取的内容。", systemImage: "exclamationmark.triangle").foregroundColor(statusTint("needs_you"))
            }
            if !model.message.isEmpty {
                HStack { Text(model.message).font(.callout); Spacer(); Button("关闭") { model.message = "" } }
                    .padding(10).background(Color.white).cornerRadius(8)
            }
            if matches.isEmpty {
                empty
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 21) {
                        ForEach(groups, id: \.self) { status in
                            if let cards = grouped[status] {
                                if status == "ended" && !filtering {
                                    DisclosureGroup("已结束 · \(cards.count)", isExpanded: $showEnded) {
                                        group(status, cards).padding(.top, 8)
                                    }.font(.callout).foregroundColor(muted)
                                } else {
                                    group(status, cards)
                                }
                            }
                        }
                    }.padding(1).padding(.bottom, 16)
                }.id(model.filter)
            }
        }.padding(24).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading).background(paper)
    }

    private var empty: some View {
        VStack(spacing: 12) {
            if !model.loadedOnce && model.loading {
                ProgressView("正在读取本地会话…")
            } else {
                Image(systemName: filtering ? "magnifyingglass" : "tray").font(.largeTitle)
                Text(filtering ? "没有找到匹配的会话" : model.filter == "needs_you" ? "目前没有待办" : model.filter == "unread" ? "已读完所有回复" : "暂无会话").font(.headline)
                if filtering {
                    Button("清空搜索和项目筛选") { model.clearSearch() }
                } else if model.filter != "all" {
                    Button("查看全部会话") { model.filter = "all" }
                } else {
                    Text("使用已安装 hooks 的 Claude 或 Codex 后，会话会显示在这里。").font(.callout)
                }
            }
        }.foregroundColor(muted).frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    func group(_ status: String, _ cards: [SessionCard]) -> some View {
        VStack(alignment: .leading, spacing: 9) {
            if model.filter == "all" && (status != "ended" || filtering) {
                HStack(spacing: 7) {
                    Circle().fill(statusTint(status)).frame(width: 7, height: 7)
                    Text(label(status)).font(.system(size: 13, weight: .semibold))
                    Text("\(cards.count)").font(.callout).foregroundColor(muted)
                }
            }
            if grid {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 285), spacing: 14)], alignment: .leading, spacing: 14) {
                    ForEach(cards) { card in SessionTile(card: card, model: model) }
                }
            } else {
                LazyVStack(spacing: 8) {
                    ForEach(cards) { card in SessionRow(card: card, model: model) }
                }
            }
        }
    }
}

private struct SessionRow: View {
    let card: SessionCard
    @ObservedObject var model: InboxModel
    @State private var hovering = false
    var body: some View {
        HStack(spacing: 14) {
            Button { model.selected = card } label: {
                VStack(alignment: .leading, spacing: 7) {
                    HStack(spacing: 8) {
                        if model.unread(card) {
                            Circle().fill(Color.blue).frame(width: 7, height: 7).accessibilityLabel("未读")
                        }
                        Text(card.origin).font(.system(size: 11, weight: .semibold)).foregroundColor(statusTint(card.status))
                        Text(card.project).lineLimit(1).truncationMode(.middle)
                        Spacer()
                        if model.sending.contains(card.id) {
                            ProgressView().controlSize(.small)
                            Text("正在回复")
                        } else if let note = model.delivery[card.id], !note.isEmpty {
                            Label("查看发送结果", systemImage: "exclamationmark.circle")
                        } else if !(model.drafts[card.id] ?? "").isEmpty {
                            Text("草稿").foregroundColor(forest)
                        }
                        Text(card.time).fixedSize()
                    }.font(.system(size: 11)).foregroundColor(muted)
                    Text(card.title).font(.system(size: 16, weight: .semibold)).lineLimit(1).help(card.title)
                    Text(card.hasAction ? "下一步 · " + card.action : card.progress)
                        .font(.system(size: 13)).lineLimit(card.hasAction ? 2 : 1)
                        .foregroundColor(card.hasAction ? statusTint(card.status) : muted)
                }.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
            }.buttonStyle(.plain).help("查看会话详情")
            SessionPin(card: card, model: model)
            if card.canReturn {
                Button { model.jump(card) } label: {
                    Image(systemName: model.jumping == card.id ? "ellipsis" : "arrow.up.right")
                        .font(.system(size: 13, weight: .semibold)).foregroundColor(forest)
                        .frame(width: 31, height: 31).background(sage).clipShape(Circle())
                }.buttonStyle(.plain).disabled(model.jumping != nil).help(card.openLabel).accessibilityLabel(card.openLabel)
            } else {
                Button { model.selected = card } label: {
                    Image(systemName: "chevron.right").foregroundColor(muted).frame(width: 31, height: 31)
                }.buttonStyle(.plain).help(card.returnReason).accessibilityLabel("查看详情")
            }
        }.padding(.vertical, 14).padding(.horizontal, 17)
            .background(Color.white).cornerRadius(12)
            .overlay(RoundedRectangle(cornerRadius: 12).stroke(hovering ? forest.opacity(0.45) : ink.opacity(0.07)))
            .onHover { hovering = $0 }
    }
}
