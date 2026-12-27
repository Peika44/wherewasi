import Foundation
import CryptoKit

struct Message: Codable, Equatable { let role, text: String }
struct SessionCard: Codable, Identifiable, Equatable {
    let id, title, project, agent, status, time, progress, progressLabel, action: String
    let hasAction: Bool
    let options: [String]
    let cwd, source, note, auxiliary: String
    var canReturn: Bool
    var returnReason: String
    var terminalID: String? = nil
    var replyBlock: String? = nil
    var turn: Int? = nil
    var reply: String? = nil
    var agentLabel: String? = nil
    var messages: [Message]? = nil
    var origin: String { agentLabel ?? agent }
    var unanswered: Bool { (messages ?? []).isEmpty ? (reply ?? "").isEmpty : messages?.last?.role == "user" }
    /// The button's words: which app opens, or just "the session" for a terminal.
    var openLabel: String { returnReason.hasPrefix("在 ") || returnReason == "返回内置终端" ? returnReason : "返回会话" }
}

extension SessionCard {
    // Relative time and edits to a note do not constitute a new reply.
    var replyVersion: String? {
        guard status == "idle", !latestReply.isEmpty else { return nil }
        let digest = SHA256.hash(data: Data(latestReply.utf8))
        return "\(turn ?? 0):" + Data(digest).base64EncodedString()
    }

    func matches(status: String, project: String?, query: String) -> Bool {
        guard status == "all" || self.status == status, project == nil || project == self.project else { return false }
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !term.isEmpty else { return true }
        return [title, self.project, agent, origin, progress, hasAction ? action : "", note, latestReply]
            .contains { $0.localizedCaseInsensitiveContains(term) }
    }

    // Never attach an earlier turn's answer to an unanswered request.
    var latestReply: String {
        if let last = messages?.last { return last.role == "assistant" ? last.text : "" }
        return reply ?? ""
    }

    var memo: Memo {
        var parts = ["\(project) · \(origin)"]
        if hasAction {
            parts.append((["下一步", "- [ ] " + action.split(whereSeparator: \.isNewline).joined(separator: " ")] + options).joined(separator: "\n"))
        }
        if !latestReply.isEmpty { parts.append(latestReply) }
        else if let last = messages?.last, last.role == "user" { parts.append(last.text) }
        else if !progress.isEmpty && progressLabel != "最近回复（节选）" { parts.append(progress) }
        if !note.isEmpty { parts.append(note) }
        return Memo(title: title, body: parts.joined(separator: "\n\n"), sessionID: id)
    }
}

extension Notebook {
    // A second click for the same snapshot opens it. Never overwrite an edited copy.
    func savedSnapshot(for card: SessionCard) -> Memo? {
        let memo = card.memo
        return notes.first { $0.sessionID == card.id && $0.title == memo.title && $0.body == memo.body }
    }

    func capture(_ card: SessionCard) {
        if let existing = savedSnapshot(for: card) {
            query = ""
            selection = existing.id
        } else {
            add(card.memo)
        }
    }
}
