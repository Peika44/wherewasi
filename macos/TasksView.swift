import SwiftUI

struct TasksView: View {
    @ObservedObject var book: Notebook
    @ObservedObject var model: InboxModel
    @State private var completed = false
    @State private var query = ""
    @Binding var draft: String
    @Binding var destination: UUID?
    @FocusState private var typing: Bool

    private var groups: [(memo: Memo, items: [MemoTask])] {
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        return book.notes.sorted { lhs, rhs in
            lhs.pinned == rhs.pinned ? lhs.updated > rhs.updated : lhs.pinned
        }.compactMap { memo in
            let matchAll = term.isEmpty || memo.name.localizedCaseInsensitiveContains(term)
            let items = book.tasks(in: memo.id).filter {
                $0.done == completed && (matchAll || $0.text.localizedCaseInsensitiveContains(term))
            }
            return items.isEmpty ? nil : (memo, items)
        }
    }

    private var missingDestination: Bool {
        guard let id = destination else { return false }
        return !book.notes.contains { $0.id == id }
    }

    private var destinationName: String {
        if let id = destination { return book.notes.first { $0.id == id }?.name ?? "选择笔记" }
        return book.quickNote?.name ?? "随手记"
    }

    private func add() {
        guard book.addTask(draft, to: destination) else { return }
        draft = ""
        query = ""
        completed = false
        typing = true
    }

    var body: some View {
        let matches = groups
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 12) {
                Text("我的待办").font(.system(size: 25, weight: .semibold))
                Text("\(book.pendingCount) 项未完成").foregroundColor(muted)
                Spacer()
                Picker("显示", selection: $completed) {
                    Text("未完成").tag(false)
                    Text("已完成").tag(true)
                }.pickerStyle(.segmented).labelsHidden().frame(width: 160)
            }
            if !book.problem.isEmpty {
                HStack {
                    Text(book.problem).foregroundColor(statusTint("needs_you"))
                    Spacer()
                    Button("重试") { book.loaded ? book.save() : book.load() }
                }
            }
            if missingDestination {
                Text("原笔记已删除，请重新选择要保存到的笔记。").foregroundColor(muted).font(.callout)
            }
            HStack(spacing: 10) {
                Image(systemName: "plus.circle").foregroundColor(forest).font(.title3)
                TextField("记一件事，按回车添加", text: $draft)
                    .textFieldStyle(.plain).font(.system(size: 14)).focused($typing).onSubmit(add)
                Menu {
                    Button(book.quickNote?.name ?? "随手记") { destination = nil }
                    Divider()
                    ForEach(book.notes.filter { $0.quickList != true }) { memo in
                        Button(memo.name) { destination = memo.id }
                    }
                } label: {
                    Label(destinationName, systemImage: "note.text").lineLimit(1)
                }.menuStyle(.borderlessButton).frame(width: 135).help("保存到「\(destinationName)」")
                Button("添加", action: add).buttonStyle(.borderedProminent)
                    .disabled(missingDestination || draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }.padding(.horizontal, 14).frame(height: 52).background(Color.white).cornerRadius(12)
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(typing ? forest : ink.opacity(0.12)))
                .disabled(!book.loaded)
            SearchField(prompt: "搜索待办或备忘录标题", query: $query)
            if matches.isEmpty {
                VStack(spacing: 11) {
                    Image(systemName: query.isEmpty ? "checkmark.circle" : "magnifyingglass")
                        .font(.system(size: 30)).foregroundColor(forest)
                    Text(!query.isEmpty ? "没有匹配的待办" : completed ? "还没有完成的待办" : "没有未完成的待办")
                        .font(.headline)
                    if !query.isEmpty {
                        Button("清空搜索") { query = "" }
                    } else {
                        Text(completed ? "在「未完成」里勾选后，可以在这里找回。" : "在上方快速添加，或在备忘录里点「清单」。")
                            .foregroundColor(muted)
                    }
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 18) {
                        ForEach(matches, id: \.memo.id) { group in
                            VStack(alignment: .leading, spacing: 8) {
                                HStack {
                                    Button {
                                        book.query = ""
                                        book.selection = group.memo.id
                                        model.filter = "notebook"
                                    } label: {
                                        HStack(spacing: 6) {
                                            Image(systemName: group.memo.pinned ? "pin.fill" : "note.text")
                                                .foregroundColor(forest)
                                            Text(group.memo.name).lineLimit(1).fontWeight(.semibold)
                                            Text("\(group.items.count)").foregroundColor(muted)
                                            Image(systemName: "chevron.right").font(.caption).foregroundColor(muted)
                                        }
                                    }.buttonStyle(.plain).help("编辑备忘录")
                                    Spacer()
                                    LinkedSessionButton(memo: group.memo, model: model)
                                }.padding(.horizontal, 4)
                                VStack(spacing: 0) {
                                    ForEach(group.items) { item in
                                        if item.id != group.items.first?.id { Divider().padding(.leading, 43) }
                                        TaskRow(item: item, book: book)
                                    }
                                }.background(Color.white).cornerRadius(12)
                            }
                        }
                    }.padding(.bottom, 14)
                }.id(completed)
            }
        }.padding(24).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading).background(paper)
            .onAppear {
                if draft.isEmpty && missingDestination { destination = nil }
                typing = true
            }
    }
}

private struct TaskRow: View {
    let item: MemoTask
    let book: Notebook
    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Button { book.toggle(item) } label: {
                Image(systemName: item.done ? "checkmark.circle.fill" : "circle")
                    .font(.system(size: 17)).frame(width: 22).foregroundColor(item.done ? forest : muted)
            }.buttonStyle(.plain).help(item.done ? "恢复待办" : "标记完成")
                .accessibilityLabel((item.done ? "恢复 " : "完成 ") + item.text)
            Text(item.text).strikethrough(item.done).foregroundColor(item.done ? muted : ink)
                .font(.system(size: 14)).lineSpacing(3).textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        }.padding(.horizontal, 13).padding(.vertical, 12)
    }
}

struct LinkedSessionButton: View {
    let memo: Memo
    @ObservedObject var model: InboxModel
    var body: some View {
        if let id = memo.sessionID {
            if let card = model.cards.first(where: { $0.id == id }) {
                Button { model.selected = card } label: {
                    Label("查看会话", systemImage: "text.bubble")
                }.buttonStyle(.borderless).font(.callout).help(card.title)
            } else {
                Label("未找到会话", systemImage: "text.bubble").font(.caption).foregroundColor(muted)
                    .help("原会话可能已隐藏或过期，已保存的笔记仍可编辑。")
            }
        }
    }
}

struct MemoChecklist: View {
    @ObservedObject var book: Notebook
    let noteID: UUID
    @State private var draft = ""
    @FocusState private var typing: Bool

    private func add() {
        if book.addTask(draft, to: noteID) {
            draft = ""
            typing = true
        }
    }

    var body: some View {
        let items = book.tasks(in: noteID)
        VStack(alignment: .leading, spacing: 12) {
            Text("这条笔记的待办").font(.headline)
            HStack {
                TextField("添加一件事", text: $draft).focused($typing).onSubmit(add)
                Button("添加", action: add).buttonStyle(.borderedProminent)
                    .disabled(draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            if items.isEmpty {
                Text("也可以在正文中用 - [ ] 开头写待办。").font(.callout).foregroundColor(muted)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 0) {
                        ForEach(items) { item in TaskRow(item: item, book: book) }
                    }
                }.frame(height: min(240, CGFloat(items.count) * 55))
            }
        }.padding(16).frame(width: 330).onAppear { typing = true }
    }
}
