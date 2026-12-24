import SwiftUI

struct Memo: Identifiable, Codable, Equatable {
    var id = UUID()
    var title = ""
    var body = ""
    var pinned = false
    var updated = Date()
    var name: String {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "未命名备忘录" : trimmed
    }

    static var templates: [Memo] {
        [
            Memo(title: "股票学习 · TP / SL", body: "想弄懂的问题\n\n止盈（TP）\n\n止损（SL）\n\n例子与复盘\n"),
            Memo(title: "项目进度", body: "项目名称\n\n上次做到哪了\n\n下次先做什么\n\n相关链接\n"),
            Memo(title: "Meta 眼镜", body: "想试的功能\n\n待确认的问题\n\n体验记录\n")
        ]
    }
}

final class Notebook: ObservableObject {
    @Published private(set) var notes: [Memo] = []
    @Published var selection: UUID?
    @Published var query = ""
    @Published var problem = ""
    @Published private(set) var loaded = false
    private let file: URL?
    private var saved: Data?

    init(demo: Bool, home: URL? = nil) {
        let env = ProcessInfo.processInfo.environment["WWI_HOME"]
        let root = home ?? env.map { URL(fileURLWithPath: $0) }
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".wherewasi")
        file = demo ? nil : root.appendingPathComponent("notebook/notes.json")
        if demo {
            notes = Memo.templates
            notes[0].pinned = true
            selection = notes.first?.id
            loaded = true
        }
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
            selection = visible.first?.id
            problem = ""
            loaded = true
        } catch {
            problem = "无法读取备忘录，原文件已保留。\(error.localizedDescription)"
        }
    }

    func save() {
        guard let file, loaded else { return }
        do {
            let directory = file.deletingLastPathComponent()
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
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
            problem = ""
        } catch {
            problem = "未保存，请重试。\(error.localizedDescription)"
        }
    }

    func add(_ memo: Memo) {
        guard loaded else { return }
        query = ""
        notes.insert(memo, at: 0)
        selection = memo.id
        save()
    }

    func edit(_ id: UUID, _ change: (inout Memo) -> Void) {
        guard let index = notes.firstIndex(where: { $0.id == id }) else { return }
        var memo = notes[index]
        change(&memo)
        guard memo != notes[index] else { return }
        memo.updated = Date()
        notes[index] = memo
        save()
    }

    func remove(_ id: UUID) {
        notes.removeAll { $0.id == id }
        selection = visible.first?.id
        save()
    }
}
