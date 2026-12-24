import Foundation
import SwiftUI

struct Memo: Identifiable, Codable, Equatable {
    var id = UUID()
    var title = ""
    var body = ""
    var pinned = false
    var updated = Date()
    // Optional so existing notes decode without migrating the file.
    var sessionID: String?
    var quickList: Bool?
    var name: String {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "未命名备忘录" : trimmed
    }

    static let templates: [Memo] = [
        Memo(title: "股票学习 · TP / SL", body: "想弄懂的问题\n\n止盈（TP）\n\n止损（SL）\n\n例子与复盘\n"),
        Memo(title: "项目进度", body: "项目名称\n\n上次做到哪了\n\n下次先做什么\n\n相关链接\n"),
        Memo(title: "Meta 眼镜", body: "想试的功能\n\n待确认的问题\n\n体验记录\n")
    ]
}

// The checkbox lives in the editable Markdown. Only the derived index is kept in memory.
struct MemoTask: Identifiable, Equatable {
    let noteID: UUID
    let offset: Int  // UTF-16 offset of the space or x inside the brackets
    let text: String
    let done: Bool
    var id: Int { offset } // scoped to its note

    private static let marker = try! NSRegularExpression(pattern: #"^[ \t]*[-*+] +\[([ xX])\][ \t]+(.+)$"#)

    static func parse(_ note: Memo) -> [MemoTask] {
        guard note.body.contains("[") else { return [] }
        var result: [MemoTask] = []
        var fence: String?
        let body = note.body as NSString
        body.enumerateSubstrings(in: NSRange(location: 0, length: body.length), options: .byLines) { line, range, _, _ in
            guard let line else { return }
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if let delimiter = fence {
                if trimmed.hasPrefix(delimiter) && trimmed.allSatisfy({ $0 == delimiter.first }) { fence = nil }
                return
            }
            if trimmed.hasPrefix("~~~") || trimmed.hasPrefix("```") {
                fence = String(trimmed.prefix { $0 == trimmed.first })
                return
            }
            guard let match = marker.firstMatch(in: line, range: NSRange(location: 0, length: range.length)) else { return }
            let ns = line as NSString
            let text = ns.substring(with: match.range(at: 2)).trimmingCharacters(in: .whitespaces)
            guard !text.isEmpty else { return }
            result.append(MemoTask(noteID: note.id, offset: range.location + match.range(at: 1).location,
                                   text: text, done: ns.substring(with: match.range(at: 1)) != " "))
        }
        return result
    }
}

final class Notebook: ObservableObject {
    @Published private(set) var notes: [Memo] = []
    @Published var selection: UUID? {
        willSet { if newValue != selection { flush() } }
    }
    @Published private(set) var dirty = false
    private var pendingSave: Timer?
    private var firstEdit: Date?
    @Published var query = ""
    @Published var problem = ""
    @Published private(set) var loaded = false
    private var taskIndex: [UUID: [MemoTask]] = [:]
    private let file: URL?
    private var saved: Data?

    init(demo: Bool, home: URL? = nil) {
        let env = ProcessInfo.processInfo.environment["WWI_HOME"]
        let root = home ?? env.map { URL(fileURLWithPath: $0) }
            ?? Foundation.FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".wherewasi")
        file = demo ? nil : root.appendingPathComponent("notebook/notes.json")
        if demo {
            notes = Memo.templates
            notes[0].pinned = true
            notes[0].body = "- [ ] 用一个例子比较止盈和止损\n- [x] 整理 TP 和 SL 的含义\n\n" + notes[0].body
            notes[1].body = "- [ ] 复查移动端布局\n- [ ] 整理本周的项目更新"
            notes[1].sessionID = "notify"
            notes[2].body = "- [ ] 记录眼镜的续航和佩戴感受"
            rebuildIndex()
            selection = notes.first?.id
            loaded = true
        }
    }

    private func rebuildIndex() {
        taskIndex.removeAll()
        for note in notes { taskIndex[note.id] = MemoTask.parse(note) }
    }

    func tasks(in id: UUID) -> [MemoTask] { taskIndex[id] ?? [] }

    var pendingCount: Int {
        taskIndex.values.reduce(0) { $0 + $1.lazy.filter { !$0.done }.count }
    }

    var quickNote: Memo? { notes.first { $0.quickList == true } }

    @discardableResult
    func addTask(_ text: String, to destination: UUID? = nil) -> Bool {
        let value = text.split(whereSeparator: \.isNewline).joined(separator: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard loaded, !value.isEmpty else { return false }
        let line = "- [ ] " + value
        if let id = destination ?? quickNote?.id {
            guard notes.contains(where: { $0.id == id }) else { return false }
            edit(id) { $0.body = $0.body.isEmpty ? line : line + "\n" + $0.body }
            flush()
        } else {
            add(Memo(title: "随手记", body: line, quickList: true))
        }
        return true
    }

    func toggle(_ task: MemoTask) {
        // A stale click after editing or reordering must not change a different line.
        guard tasks(in: task.noteID).contains(task) else { return }
        edit(task.noteID) { note in
            note.body = (note.body as NSString).replacingCharacters(
                in: NSRange(location: task.offset, length: 1), with: task.done ? " " : "x")
        }
        flush()
    }

    var visible: [Memo] {
        notes.filter { query.isEmpty || $0.name.localizedCaseInsensitiveContains(query)
            || $0.body.localizedCaseInsensitiveContains(query) }
            .sorted { $0.pinned == $1.pinned ? $0.updated > $1.updated : $0.pinned }
    }

    private func read(_ file: URL) throws -> Data? {
        do { return try Data(contentsOf: file) }
        catch CocoaError.fileReadNoSuchFile { return nil }
    }

    func load() {
        guard let file, !loaded else { return }
        do {
            saved = try read(file)
            notes = try saved.map { try JSONDecoder().decode([Memo].self, from: $0) } ?? []
            rebuildIndex()
            selection = visible.first?.id
            problem = ""
            loaded = true
        } catch {
            problem = "无法读取备忘录，原文件已保留。\(error.localizedDescription)"
        }
    }

    // Bound the unsaved interval even during continuous typing. Structural edits save immediately.
    private func scheduleSave() {
        guard file != nil else { return }
        if !dirty { dirty = true }
        let start = firstEdit ?? Date()
        firstEdit = start
        if -start.timeIntervalSinceNow >= 2 {
            save()
            return
        }
        pendingSave?.invalidate()
        pendingSave = Timer.scheduledTimer(withTimeInterval: 0.35, repeats: false) { [weak self] _ in
            self?.flush()
        }
    }

    func flush() {
        if dirty { save() }
    }

    func save() {
        pendingSave?.invalidate()
        pendingSave = nil
        firstEdit = nil
        guard let file, loaded else { return }
        dirty = true
        do {
            let directory = file.deletingLastPathComponent()
            try Foundation.FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                    attributes: [.posixPermissions: 0o700])
            let lock = open(directory.appendingPathComponent(".lock").path, O_CREAT | O_RDWR, 0o600)
            guard lock >= 0 else { throw CocoaError(.fileWriteNoPermission) }
            defer { close(lock) }
            guard flock(lock, LOCK_EX | LOCK_NB) == 0 else { throw CocoaError(.fileLocking) }
            guard try read(file) == saved else {
                problem = "其他窗口已修改备忘录。请复制未保存的内容，再重新打开应用。"
                return
            }
            let data = try JSONEncoder().encode(notes)
            try data.write(to: file, options: .atomic)
            saved = data
            dirty = false
            problem = ""
        } catch {
            problem = "未保存，请重试。\(error.localizedDescription)"
        }
    }

    func add(_ memo: Memo) {
        guard loaded else { return }
        query = ""
        selection = memo.id
        taskIndex[memo.id] = MemoTask.parse(memo)
        notes.insert(memo, at: 0)
        save()
    }

    func edit(_ id: UUID, _ change: (inout Memo) -> Void) {
        guard let index = notes.firstIndex(where: { $0.id == id }) else { return }
        var memo = notes[index]
        change(&memo)
        guard memo != notes[index] else { return }
        memo.updated = Date()
        let pinnedChanged = memo.pinned != notes[index].pinned
        if memo.body != notes[index].body { taskIndex[id] = MemoTask.parse(memo) }
        notes[index] = memo
        if pinnedChanged { save() } else { scheduleSave() }
    }

    func remove(_ id: UUID) {
        taskIndex[id] = nil
        notes.removeAll { $0.id == id }
        save()
        selection = visible.first?.id
    }
}
