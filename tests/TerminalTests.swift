import AppKit
import WebKit

// Run with tests/test_terminal.sh. The CLI stand-ins never contact real agents.
@main
struct TerminalTests {
    @MainActor static func main() {
        let app = NSApplication.shared
        Task { @MainActor in
            do {
                try await check()
                print("Interactive PTY, Unicode, resize, Ctrl+C, tab switching and both launchers passed")
                exit(0)
            } catch {
                print(error)
                exit(1)
            }
        }
        app.run()
    }

    @MainActor static func check() async throws {
        let folder = URL(fileURLWithPath: CommandLine.arguments[1])
        let page = URL(fileURLWithPath: CommandLine.arguments[2])
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 760, height: 500),
                              styleMask: [.titled, .resizable], backing: .buffered, defer: false)
        let shell = TerminalSession(tool: .shell, folder: folder, page: page)
        defer { shell.stop() }
        window.contentView = shell.view
        window.makeKeyAndOrderFront(nil)
        try await wait(shell, "typeof terminal !== 'undefined' && terminal.cols > 0")
        try await input(shell, "printf '\\n%s-%s\\n' 测试 终端; pwd; stty size\r")
        try await output(shell, "测试-终端")
        try await output(shell, folder.lastPathComponent)
        let before = try await shell.view.evaluateJavaScript("terminal.cols") as! Int
        window.setContentSize(NSSize(width: 940, height: 520))
        try await wait(shell, "terminal.cols > \(before)")
        let size = try await shell.view.evaluateJavaScript("terminal.rows+' '+terminal.cols") as! String
        try await input(shell, "stty size\r")
        try await output(shell, size)
        try await input(shell, "sleep 15\r")
        try await Task.sleep(nanoseconds: 250_000_000)
        try await input(shell, "\u{3}")
        try await input(shell, "echo after''interrupt\r")
        try await output(shell, "afterinterrupt")
        for tool in [TerminalTool.claude, .codex] {
            let settings = "{\"a\":\"it's $HOME; 'x'\"}"  // reaches Claude as one argument, never as shell text
            let tab = TerminalSession(tool: tool, folder: folder, page: page, claudeSettings: settings)
            defer { tab.stop() }
            window.contentView = tab.view
            try await output(tab, tool == .codex ? "ARGS::" : "ARGS:--settings \(settings):")
            try await output(tab, tool == .codex ? "MOCK-CODEX" : "MOCK-CLAUDE")
            try await input(tab, "hello\r")
            try await output(tab, "GOT:hello")
            try await wait(tab, "true", exitExpected: true)
        }
        let plain = TerminalSession(tool: .claude, folder: folder, page: page)
        defer { plain.stop() }
        window.contentView = plain.view
        try await output(plain, "ARGS::")
        window.contentView = shell.view
        try await output(shell, "测试-终端")
        try await input(shell, "exit\r")
        try await wait(shell, "true", exitExpected: true)
    }

    @MainActor static func input(_ tab: TerminalSession, _ text: String) async throws {
        let literal = String(decoding: try JSONEncoder().encode(text), as: UTF8.self)
        _ = try await tab.view.evaluateJavaScript("terminal.input(\(literal), true)")
    }
    @MainActor static func output(_ tab: TerminalSession, _ target: String) async throws {
        let literal = String(decoding: try JSONEncoder().encode(target), as: UTF8.self)
        try await wait(tab, """
            typeof terminal !== 'undefined' && Array.from({length:terminal.buffer.active.length},
            (_, i) => terminal.buffer.active.getLine(i).translateToString(true)).join('').includes(\(literal))
            """)
    }
    @MainActor static func wait(_ tab: TerminalSession, _ expression: String, exitExpected: Bool = false) async throws {
        for _ in 0..<100 {
            try await Task.sleep(nanoseconds: 80_000_000)
            if exitExpected && tab.ended { return }
            if !exitExpected, let ok = try? await tab.view.evaluateJavaScript(expression) as? Bool, ok { return }
        }
        throw NSError(domain: "TerminalTest", code: 1, userInfo: [
            NSLocalizedDescriptionKey: "Timeout \(tab.tool.rawValue) / \(tab.status) / \(expression)"
        ])
    }
}
