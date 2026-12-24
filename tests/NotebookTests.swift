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
        precondition(inProgress.replyVersion == nil)
        var answered = SessionCard(id: "session", title: "t", project: "p", agent: "a", status: "idle",
            time: "", progress: "", progressLabel: "", action: "", hasAction: false, options: [],
            cwd: "", source: "", note: "", auxiliary: "", canReturn: false, returnReason: "", turn: 1, reply: "ok")
        let version = answered.replyVersion
        precondition(version != nil)
        answered.turn = 2
        precondition(answered.replyVersion != version)
        answered.messages = [Message(role: "user", text: "next")]
        precondition(answered.replyVersion == nil)
        try checklistTests(root: root.appendingPathComponent("tasks"), card: action)
        print("Notebook, checklist and session tests passed")
    }

    static func checklistTests(root: URL, card: SessionCard) throws {
        let directory = root.appendingPathComponent("notebook")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let file = directory.appendingPathComponent("notes.json")
        let legacy = #"[{"id":"393C3503-5572-4592-88AB-B959338B7666","title":"随手记","body":"以前的笔记","updated":123,"pinned":true}]"#
        try Data(legacy.utf8).write(to: file)
        let book = Notebook(demo: false, home: root)
        book.load()
        precondition(book.loaded && book.notes.count == 1 && book.quickNote == nil)
        precondition(!book.addTask("   \n") && !book.addTask("x", to: UUID()))
        precondition(book.addTask(" 第一项 \n第二行 "))
        let quickID = book.quickNote!.id
        precondition(book.tasks(in: quickID).first?.text == "第一项  第二行")
        book.edit(quickID) { $0.title = "以后再看" }
        precondition(book.addTask("新任务") && book.quickNote?.id == quickID)
        precondition(book.pendingCount == 2 && book.notes.count == 2)
        precondition(book.notes.last?.body == "以前的笔记")

        let prefix = "👩🏽‍💻 记录\r\n- [ ] 重复\r\n  * [X] 完成\r\n"
        let suffix = "\r\n~~~swift\n- [ ] 示例\n~~~\n```\n- [ ] 示例 2\n```\n普通文本 [ ]\n- [ ]   \n"
        let note = Memo(title: "重复条目", body: prefix + "- [ ] 重复" + suffix)
        book.add(note)
        let rows = book.tasks(in: note.id)
        precondition(rows.map(\.done) == [false, true, false])
        book.toggle(rows.last!)
        precondition(book.notes.first?.body == prefix + "- [x] 重复" + suffix)
        book.toggle(rows.last!)  // stale UI should not toggle again
        precondition(book.pendingCount == 3)
        book.toggle(book.tasks(in: note.id).last!)
        precondition(book.notes.first?.body == note.body)
        book.edit(note.id) { $0.body = "- [ ] 换了内容" }
        book.toggle(rows.first!)
        precondition(book.tasks(in: note.id).first?.text == "换了内容" && book.pendingCount == 3)
        book.remove(note.id)
        precondition(book.pendingCount == 2)
        book.capture(card)
        let savedID = book.selection!
        book.capture(card)
        precondition(book.notes.count == 3 && book.selection == savedID)
        precondition(book.tasks(in: savedID).first?.text == card.action)
        book.toggle(book.tasks(in: savedID)[0])
        precondition(book.pendingCount == 2)
        let check = Notebook(demo: false, home: root)
        check.load()
        precondition(check.notes == book.notes && check.pendingCount == 2)
        precondition(check.quickNote?.id == quickID && check.notes.first?.sessionID == card.id)
        precondition(check.tasks(in: savedID)[0].done)
        check.capture(card)
        precondition(check.notes.count == 4 && check.tasks(in: savedID)[0].done)
        check.remove(quickID)
        precondition(check.quickNote == nil && check.pendingCount == 1)
    }
}
