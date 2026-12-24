import Foundation

// swiftc macos/Notebook.swift macos/Sessions.swift tests/NotebookTests.swift -o build/test-notebook && build/test-notebook
@main
struct NotebookTests {
    static func main() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let file = root.appendingPathComponent("notebook/notes.json")
        let demo = Notebook(demo: true, home: root)
        demo.add(Memo())
        precondition(!FileManager.default.fileExists(atPath: file.path))

        let book = Notebook(demo: false, home: root)
        book.load()
        precondition(book.loaded && book.notes.isEmpty)
        let first = Memo(title: "学习", body: "初稿")
        book.add(first)
        book.edit(first.id) { $0.body = "TP / SL\n第二行"; $0.pinned = true }
        book.add(Memo(title: "项目"))
        precondition(book.problem.isEmpty && book.visible.first?.id == first.id)
        book.query = "tp / sl"
        precondition(book.visible.count == 1)

        // Typing a burst leaves the file unchanged until idle. Switching notes flushes immediately.
        let before = try Data(contentsOf: file)
        let second = book.selection!
        for i in 1...40 { book.edit(second) { $0.body = "输入第 \(i) 个字符" } }
        let during = try Data(contentsOf: file)
        precondition(book.dirty && before == during)
        RunLoop.current.run(until: Date().addingTimeInterval(0.6))
        let after = try Data(contentsOf: file)
        precondition(!book.dirty && after != before)
        book.edit(second) { $0.body = "这行要立即保存" }
        book.selection = first.id
        precondition(!book.dirty)

        let reopened = Notebook(demo: false, home: root)
        reopened.load()
        precondition(reopened.notes == book.notes)
        reopened.remove(first.id)
        book.edit(first.id) { $0.title = "过期修改" }
        book.flush()
        precondition(book.dirty && !book.problem.isEmpty)
        let latest = Notebook(demo: false, home: root)
        latest.load()
        precondition(latest.notes.count == 1 && latest.notes.first?.title == "项目")

        let invalid = Data("broken".utf8)
        try invalid.write(to: file)
        let damaged = Notebook(demo: false, home: root)
        damaged.load()
        damaged.add(Memo())
        let preserved = try Data(contentsOf: file)
        precondition(!damaged.loaded && !damaged.problem.isEmpty && preserved == invalid)
        struct Demo: Decodable { let cards: [SessionCard] }
        let data = try Data(contentsOf: URL(fileURLWithPath: "macos/demo.json"))
        let cards = try JSONDecoder().decode(Demo.self, from: data).cards
        let action = cards.first { $0.hasAction }!
        precondition(action.matches(status: "all", project: action.project, query: "信任开发者"))
        precondition(!action.matches(status: "idle", project: nil, query: ""))
        precondition(!action.matches(status: "all", project: "other", query: ""))
        precondition(action.memo.body.contains(action.action) && action.memo.body.contains(action.latestReply))
        precondition(!action.memo.body.contains(action.cwd))
        var inProgress = cards.first { $0.status == "working" }!
        inProgress.reply = "不该保存的旧回复"
        precondition(inProgress.latestReply.isEmpty)
        precondition(!inProgress.memo.body.contains("旧回复"))
        precondition(inProgress.memo.body.contains(inProgress.messages!.last!.text))
        print("Notebook and session tests passed")
    }
}
