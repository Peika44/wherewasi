import Foundation

// swiftc macos/Notebook.swift tests/NotebookTests.swift -o build/test-notebook && build/test-notebook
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

        let reopened = Notebook(demo: false, home: root)
        reopened.load()
        precondition(reopened.notes == book.notes)
        reopened.remove(first.id)
        book.edit(first.id) { $0.title = "过期修改" }
        precondition(!book.problem.isEmpty)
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
        print("Notebook tests passed")
    }
}
