import AppKit
import WebKit

enum TerminalTool: String, CaseIterable, Identifiable {
    case claude = "Claude Code", codex = "Codex", shell = "Shell"
    var id: String { rawValue }
    var icon: String { self == .shell ? "terminal" : self == .codex ? "chevron.left.forwardslash.chevron.right" : "sparkles" }

    // Only fixed commands go to zsh. chdir happens in the PTY child, never via shell text.
    var arguments: [String] {
        switch self {
        case .shell: return ["/bin/zsh", "-il"]
        case .claude: return ["/bin/zsh", "-ilc", "[[ -n $WWI_CLAUDE_SETTINGS ]] && exec claude --settings \"$WWI_CLAUDE_SETTINGS\"; exec claude"]
        case .codex: return ["/bin/zsh", "-ilc", "exec codex"]
        }
    }
}

private func cStrings<R>(_ values: [String], _ body: (UnsafeMutablePointer<UnsafeMutablePointer<CChar>?>) -> R) -> R {
    var pointers = values.map { strdup($0) } + [nil]
    defer { for pointer in pointers { free(pointer) } }
    return pointers.withUnsafeMutableBufferPointer { body($0.baseAddress!) }
}

// The script handler must not retain a closed tab through its WKWebView.
private final class TerminalInput: NSObject, WKScriptMessageHandler {
    weak var session: TerminalSession?
    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, let session, message.webView === session.view,
              message.webView?.url == session.page, let body = message.body as? [String: Any] else { return }
        session.handle(body)
    }
}

@MainActor
final class TerminalSession: NSObject, ObservableObject, Identifiable, WKNavigationDelegate {
    let id = UUID()
    let folder: URL
    let tool: TerminalTool
    let page: URL
    private let claudeSettings: String
    let view: WKWebView
    @Published private(set) var status = "正在启动…"
    @Published private(set) var ended = false
    private var fd: Int32 = -1
    private var reader: DispatchSourceRead?
    private var paused = false
    private var pending = Data()
    private var waitingToWrite = false
    private var started = false
    private var lastSize = (0, 0)

    init(tool: TerminalTool, folder: URL, page: URL, claudeSettings: String = "") {
        self.claudeSettings = claudeSettings
        self.tool = tool
        self.folder = folder
        self.page = page
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        let input = TerminalInput()
        config.userContentController.add(input, name: "pty")
        view = WKWebView(frame: .zero, configuration: config)
        super.init()
        input.session = self
        view.navigationDelegate = self
        view.underPageBackgroundColor = NSColor(red: 0.08, green: 0.13, blue: 0.12, alpha: 1)
        view.loadFileURL(page, allowingReadAccessTo: page.deletingLastPathComponent())
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        decisionHandler(action.request.url == page && action.targetFrame?.isMainFrame == true && !started ? .allow : .cancel)
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        stop("终端页面已退出，请重新启动")
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        stop("终端加载失败")
    }

    func focus() {
        view.window?.makeFirstResponder(view)
        view.evaluateJavaScript("if (typeof activate === 'function') activate()")
    }

    fileprivate func handle(_ body: [String: Any]) {
        guard !ended else { return }
        if let cols = body["cols"] as? Int, let rows = body["rows"] as? Int,
           (2...2000).contains(cols), (1...1000).contains(rows), (cols, rows) != lastSize {
            lastSize = (cols, rows)
            if !started { start(cols, rows) }
            else if fd >= 0 { wwi_resize(fd, Int32(cols), Int32(rows)) }
        } else if fd >= 0 {
            if let text = body["text"] as? String { pending.append(contentsOf: text.utf8) }
            if let raw = body["binary"] as? String, let bytes = Data(base64Encoded: raw) { pending.append(bytes) }
            flushInput()
        }
    }

    private func start(_ cols: Int, _ rows: Int) {
        started = true
        var env = ProcessInfo.processInfo.environment
        for key in ["WWI_INTERNAL", "WWI_NO_TERM", "CLAUDECODE", "CODEX_THREAD_ID", "TMUX", "TMUX_PANE", "ITERM_SESSION_ID", "VSCODE_IPC_HOOK_CLI", "ZDOTDIR"] {
            env[key] = nil
        }
        env["PATH"] = NSHomeDirectory() + "/.local/bin:/opt/homebrew/bin:/usr/local/bin:" + (env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin")
        env["TERM"] = "xterm-256color"
        env["TERM_PROGRAM"] = "Wherewasi"
        env["WWI_TERMINAL_ID"] = id.uuidString
        env["WWI_CLAUDE_SETTINGS"] = tool == .claude && !claudeSettings.isEmpty ? claudeSettings : nil
        env["COLORTERM"] = "truecolor"
        env["LANG"] = env["LANG"] ?? "en_US.UTF-8"
        env["PWD"] = folder.path
        var master: Int32 = -1
        let pid = cStrings(tool.arguments) { args in
            cStrings(env.map { $0.key + "=" + $0.value }) { environment in
                wwi_start(&master, folder.path, args, environment, Int32(cols), Int32(rows))
            }
        }
        guard pid > 0 else { stop("无法创建终端"); return }
        fd = master
        status = "运行中"
        let source = DispatchSource.makeReadSource(fileDescriptor: master, queue: .main)
        source.setEventHandler { [weak self] in self?.readOutput() }
        let descriptor = master
        source.setCancelHandler { Darwin.close(descriptor) }
        reader = source
        source.resume()
        DispatchQueue.global(qos: .utility).async { [weak self] in
            var result: Int32 = 0
            while waitpid(pid, &result, 0) < 0 && errno == EINTR {}
            let exit = result & 127 == 0 ? result >> 8 : 128 + (result & 127)
            DispatchQueue.main.async { [weak self] in
                guard let self, !self.ended else { return }
                self.status = exit == 0 ? "已退出" : "已退出 · \(exit)"
                self.ended = true
                // Drain final bytes even when a short-lived command exits before WebKit paints.
                self.flushRemainder()
            }
        }
    }

    private func flushInput() {
        guard !waitingToWrite, fd >= 0 else { return }
        while !pending.isEmpty {
            let n = pending.withUnsafeBytes { Darwin.write(fd, $0.baseAddress!, $0.count) }
            if n > 0 { pending.removeFirst(n); continue }
            if n < 0 && errno == EINTR { continue }
            if n < 0 && errno == EAGAIN {
                waitingToWrite = true
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.01) { [weak self] in
                    self?.waitingToWrite = false
                    self?.flushInput()
                }
            } else { pending.removeAll() }
            break
        }
    }

    // Bound pending output to one JS write. xterm decodes split UTF-8 sequences.
    private func readOutput() {
        guard fd >= 0, !paused else { return }
        var bytes = [UInt8](repeating: 0, count: 32768)
        let count = Darwin.read(fd, &bytes, bytes.count)
        guard count > 0 else {
            if count == 0 || (errno != EINTR && errno != EAGAIN) || ended { disconnect() }
            return
        }
        reader?.suspend()
        paused = true
        view.callAsyncJavaScript("return await receive(payload)", arguments: ["payload": Data(bytes.prefix(count)).base64EncodedString()],
                                 in: nil, in: .page) { [weak self] result in
            guard let self, self.paused else { return }
            self.paused = false
            self.reader?.resume()
            if case .failure = result { self.stop("终端显示中断") }
            else { self.flushRemainder() }
        }
    }

    private func flushRemainder() {
        if ended && !paused { readOutput() }
    }

    private func disconnect() {
        if paused { reader?.resume(); paused = false }
        reader?.cancel()
        reader = nil
        fd = -1
    }

    func stop(_ reason: String = "已关闭") {
        if fd >= 0 && !ended { wwi_hangup(fd) }
        ended = true
        status = reason
        disconnect()
    }
}
