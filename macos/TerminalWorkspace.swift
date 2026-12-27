import SwiftUI
import WebKit

struct AgentLimit: Codable, Equatable { let text: String; let low: Bool }
struct AgentLimits: Codable, Equatable {
    let claude, codex: AgentLimit
    let claudeSettings: String
    func of(_ tool: TerminalTool) -> AgentLimit? { tool == .claude ? claude : tool == .codex ? codex : nil }
}

private struct LimitText: View {
    let limit: AgentLimit
    var stacked = false  // one window per line
    var body: some View {
        Text(stacked ? limit.text.replacingOccurrences(of: " · 本周", with: "\n本周") : limit.text).foregroundColor(limit.low ? statusTint("needs_you") : muted).help("剩余额度：" + limit.text)
    }
}

@MainActor
final class TerminalWorkspace: ObservableObject {
    @Published var tabs: [TerminalSession] = []
    @Published var selected: UUID?
    @Published var recent = UserDefaults.standard.stringArray(forKey: "terminalFolders") ?? []
    @Published var folder = UserDefaults.standard.string(forKey: "terminalFolders.last") ?? NSHomeDirectory()
    @Published var error = ""
    @Published var limits: AgentLimits?
    var current: TerminalSession? { tabs.first { $0.id == selected } }

    // Runs while the terminal page is open. A failed read keeps the last numbers.
    func watchLimits(_ model: InboxModel) async {
        var args = ["limits", "--cached"]
        while !Task.isCancelled {
            // Closing the window hides it without ending this task: don't start Codex for nobody.
            guard NSApp.windows.contains(where: { $0.isVisible && $0.canBecomeMain }) else {
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                continue
            }
            let request = args
            let found = await Task.detached { try? JSONDecoder().decode(AgentLimits.self, from: model.bridge(request)) }.value
            if let found, found != limits { limits = found }
            if args.count == 1 { try? await Task.sleep(nanoseconds: 60_000_000_000) }
            args = ["limits"]
        }
    }

    func selectFolder(_ path: String) {
        folder = path
        error = ""
        UserDefaults.standard.set(path, forKey: "terminalFolders.last")
    }

    func choose() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.prompt = "选择项目"
        panel.directoryURL = URL(fileURLWithPath: folder)
        if panel.runModal() == .OK, let url = panel.url { selectFolder(url.path) }
    }

    func launch(_ tool: TerminalTool) {
        var isDirectory: ObjCBool = false
        guard FileManager.default.fileExists(atPath: folder, isDirectory: &isDirectory), isDirectory.boolValue else {
            error = "找不到这个文件夹，请重新选择。"
            return
        }
        guard let page = Bundle.main.url(forResource: "index", withExtension: "html", subdirectory: "terminal") else {
            error = "缺少终端资源，请重新构建应用。"
            return
        }
        error = ""
        recent = Array(([folder] + recent.filter { $0 != folder }).prefix(10))
        UserDefaults.standard.set(recent, forKey: "terminalFolders")
        let tab = TerminalSession(tool: tool, folder: URL(fileURLWithPath: folder), page: page,
                                  claudeSettings: limits?.claudeSettings ?? "")
        tabs.append(tab)
        selected = tab.id
    }

    func close(_ tab: TerminalSession) {
        if !tab.ended {
            let alert = NSAlert()
            alert.messageText = "关闭 \(tab.tool.rawValue) 终端？"
            alert.informativeText = "将断开这个标签页的终端，正在执行的任务可能中断。切到其他页面可让它继续运行。"
            alert.addButton(withTitle: "取消")
            alert.addButton(withTitle: "关闭终端")
            guard alert.runModal() == .alertSecondButtonReturn else { return }
        }
        tab.stop()
        tabs.removeAll { $0.id == tab.id }
        if selected == tab.id { selected = tabs.last?.id }
    }

    func allowQuit() -> Bool {
        let count = tabs.filter { !$0.ended }.count
        if count == 0 { return true }
        let alert = NSAlert()
        alert.messageText = "还有 \(count) 个终端在运行"
        alert.informativeText = "退出会断开所有内置终端。只想隐藏应用，请关闭窗口。"
        alert.addButton(withTitle: "取消")
        alert.addButton(withTitle: "退出并关闭终端")
        return alert.runModal() == .alertSecondButtonReturn
    }
}

private struct TerminalPane: NSViewRepresentable {
    let tab: TerminalSession
    func makeNSView(context: Context) -> WKWebView {
        DispatchQueue.main.async { tab.focus() }
        return tab.view
    }
    func updateNSView(_ view: WKWebView, context: Context) {}
}

private struct TabLabel: View {
    @ObservedObject var tab: TerminalSession
    @ObservedObject var workspace: TerminalWorkspace
    var body: some View {
        HStack(spacing: 7) {
            Button { workspace.selected = tab.id } label: {
                HStack(spacing: 6) {
                    Circle().fill(tab.ended ? muted : forest).frame(width: 7, height: 7)
                    Text(tab.tool.rawValue + " · " + tab.folder.lastPathComponent)
                        .lineLimit(1).truncationMode(.middle).frame(maxWidth: 166)
                }.contentShape(Rectangle())
            }.help(tab.folder.path)
            Button { workspace.close(tab) } label: {
                Image(systemName: "xmark").frame(width: 18, height: 18)
            }.help("关闭终端")
        }.buttonStyle(.plain).font(.system(size: 12, weight: .medium))
            .padding(.horizontal, 10).frame(height: 34)
            .background(workspace.selected == tab.id ? sage : Color.white).cornerRadius(8)
    }
}

private struct TerminalContent: View {
    @ObservedObject var tab: TerminalSession
    let limit: AgentLimit?
    var body: some View {
        VStack(spacing: 0) {
            TerminalPane(tab: tab).background(Color(red: 0.08, green: 0.13, blue: 0.12))
            HStack {
                Text(tab.folder.path).lineLimit(1).truncationMode(.middle)
                Spacer()
                if let limit { LimitText(limit: limit).lineLimit(1).layoutPriority(1) }
                Text(tab.status)
            }.font(.caption).padding(.horizontal, 14).frame(height: 30)
                .foregroundColor(muted).background(Color.white)
        }.cornerRadius(12)
    }
}

struct TerminalWorkspaceView: View {
    @ObservedObject var workspace: TerminalWorkspace
    @ObservedObject var model: InboxModel
    private var paths: [String] {
        var seen = Set<String>()
        return (workspace.recent + model.cards.map(\.cwd) + [NSHomeDirectory()]).filter {
            $0.hasPrefix("/") && seen.insert($0).inserted
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("本机终端").font(.system(size: 24, weight: .semibold))
                Spacer()
                if !workspace.tabs.isEmpty {
                    Button { workspace.selected = nil } label: { Label("新建终端", systemImage: "plus") }
                        .buttonStyle(.borderedProminent).keyboardShortcut("t")
                }
            }
            if !workspace.tabs.isEmpty {
                ScrollViewReader { proxy in
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(workspace.tabs) { tab in TabLabel(tab: tab, workspace: workspace).id(tab.id) }
                        }
                    }.onChange(of: workspace.selected) { id in
                        if let id { proxy.scrollTo(id) }
                    }
                }.frame(height: 35)
            }
            if let tab = workspace.current {
                TerminalContent(tab: tab, limit: workspace.limits?.of(tab.tool)).id(tab.id)
            } else {
                launcher
            }
        }.padding(20).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading).background(paper)
            .task { await workspace.watchLimits(model) }
    }

    private var launcher: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("选择项目文件夹").font(.headline)
            HStack {
                Menu {
                    Button("选择其他文件夹…") { workspace.choose() }
                    Divider()
                    ForEach(paths, id: \.self) { path in
                        Button((path as NSString).abbreviatingWithTildeInPath) { workspace.selectFolder(path) }
                    }
                } label: {
                    Label((workspace.folder as NSString).abbreviatingWithTildeInPath, systemImage: "folder")
                        .lineLimit(1).truncationMode(.middle)
                }.controlSize(.large)
                Button("浏览…") { workspace.choose() }.controlSize(.large)
            }
            if !workspace.error.isEmpty { Text(workspace.error).foregroundColor(.red) }
            Text("在此目录启动").font(.headline).padding(.top, 6)
            HStack(spacing: 12) {
                ForEach(TerminalTool.allCases) { tool in
                    Button { workspace.launch(tool) } label: {
                        VStack(alignment: .leading, spacing: 14) {
                            Image(systemName: tool.icon).font(.system(size: 22)).foregroundColor(forest).frame(height: 26)
                            HStack {
                                Text(tool.rawValue).font(.headline)
                                Spacer()
                                Image(systemName: "arrow.right")
                            }
                            Group {
                                if let limit = workspace.limits?.of(tool) { LimitText(limit: limit, stacked: true) }
                                else { Text(tool == .shell ? "打开普通终端" : "正在读取额度…").foregroundColor(muted) }
                            }.font(.caption).lineLimit(2, reservesSpace: true).minimumScaleFactor(0.75).multilineTextAlignment(.leading)
                        }.padding(16).frame(maxWidth: .infinity).background(sage).cornerRadius(12)
                    }.buttonStyle(.plain)
                }
            }
            Text("使用本机的账号和权限。切换标签或查看备忘录时，终端会继续运行。")
                .font(.callout).foregroundColor(muted)
        }.padding(26).background(Color.white).cornerRadius(16)
            .frame(maxWidth: 720).frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}
