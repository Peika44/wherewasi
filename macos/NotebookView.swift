import SwiftUI

struct NotebookView: View {
    @ObservedObject var book: Notebook
    @ObservedObject var model: InboxModel
    let demo: Bool
    @State private var checklist = false
    @State private var deleting: Memo?
    @FocusState private var focus: Field?
    enum Field { case title, body }

    private func create(_ memo: Memo = Memo()) {
        book.add(memo)
        DispatchQueue.main.async { focus = memo.title.isEmpty ? .title : .body }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 12) {
                Text("备忘录").font(.system(size: 25, weight: .semibold))
                Text("\(book.notes.count) 条").foregroundColor(muted)
                Spacer()
                Menu("从模板新建") {
                    ForEach(Memo.templates) { item in
                        Button(item.title) { create(Memo(title: item.title, body: item.body)) }
                    }
                }.menuStyle(.borderlessButton).foregroundColor(forest).fixedSize().disabled(!book.loaded)
                Button { create() } label: { Label("新建", systemImage: "plus") }
                    .buttonStyle(.borderedProminent).tint(forest)
                    .keyboardShortcut("n").disabled(!book.loaded)
            }
            if !book.problem.isEmpty {
                HStack {
                    Text(book.problem).foregroundColor(statusTint("needs_you"))
                    Spacer()
                    Button("重试") { book.loaded ? book.save() : book.load() }
                }
            }
            HStack(spacing: 0) {
                list.frame(width: 210)
                Divider()
                if let memo = book.notes.first(where: { $0.id == book.selection }) {
                    editor(memo).id(memo.id)
                } else {
                    empty
                }
            }.background(Color.white).cornerRadius(14)
                .overlay(RoundedRectangle(cornerRadius: 14).stroke(ink.opacity(0.07)))
        }.padding(24).background(paper).environment(\.locale, Locale(identifier: "zh_CN"))
            .onAppear {
                book.load()
                if let memo = book.notes.first(where: { $0.id == book.selection }), memo.title.isEmpty && memo.body.isEmpty {
                    focus = .title
                }
            }
            .onDisappear { book.flush() }
            .alert("删除这条备忘录？", isPresented: Binding(get: { deleting != nil },
                set: { if !$0 { deleting = nil } }), presenting: deleting) { note in
                Button("取消", role: .cancel) {}
                Button("删除", role: .destructive) { book.remove(note.id) }
            } message: { note in Text("「\(note.name)」删除后无法恢复。") }
    }

    private var empty: some View {
        VStack(spacing: 13) {
            Image(systemName: "square.and.pencil").font(.system(size: 26)).foregroundColor(forest)
                .frame(width: 55, height: 55).background(sage).clipShape(Circle())
            Text(book.loaded ? "想记点什么？" : "备忘录暂不可用").font(.title2.weight(.semibold))
            if book.loaded {
                Button("写一条空白笔记") { create() }.buttonStyle(.borderedProminent).controlSize(.large)
                Text("或选择一个模板").font(.callout).foregroundColor(muted).padding(.top, 12)
                ForEach(Memo.templates) { item in
                    Button {
                        create(Memo(title: item.title, body: item.body))
                    } label: {
                        HStack {
                            Image(systemName: "doc.text")
                            Text(item.title)
                            Spacer()
                            Image(systemName: "plus")
                        }.padding(11).frame(width: 222).background(paper).cornerRadius(9)
                    }.buttonStyle(.plain)
                }
            }
        }.frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var list: some View {
        let visible = book.visible
        return VStack(spacing: 14) {
            SearchField(prompt: "搜索备忘录", query: $book.query)
                .onChange(of: book.query) { _ in
                    if !book.visible.contains(where: { $0.id == book.selection }) {
                        book.selection = book.visible.first?.id
                    }
                }
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 6) {
                        if visible.isEmpty {
                            Text(book.query.isEmpty ? "还没有备忘录" : "没有匹配的备忘录")
                                .font(.callout).foregroundColor(muted).padding(10)
                        }
                        section("置顶", visible.filter(\.pinned))
                        section("最近编辑", visible.filter { !$0.pinned })
                    }
                }.onChange(of: book.selection) { id in
                    if let id { proxy.scrollTo(id) }
                }
            }
        }.padding(12).background(paper.opacity(0.53))
    }

    @ViewBuilder func section(_ label: String, _ memos: [Memo]) -> some View {
        if !memos.isEmpty {
            Text(label).font(.system(size: 11, weight: .medium)).foregroundColor(muted)
                .padding(.top, 5).padding(.leading, 9)
            ForEach(memos) { memo in
                Button { book.selection = memo.id } label: {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(memo.name).font(.headline).lineLimit(1)
                        Text(memo.body.split(maxSplits: 1, whereSeparator: \.isNewline).first.map(String.init) ?? "暂无正文")
                            .font(.callout).lineLimit(1).foregroundColor(muted)
                        HStack(spacing: 5) {
                            Text(memo.updated, format: .dateTime.month().day().hour().minute())
                            Spacer(minLength: 0)
                            let pending = book.tasks(in: memo.id).filter { !$0.done }.count
                            if pending > 0 {
                                Label("\(pending)", systemImage: "checklist").foregroundColor(forest)
                                    .help("还有 \(pending) 项待办")
                            }
                        }.font(.system(size: 10)).foregroundColor(muted)
                    }.padding(10).frame(maxWidth: .infinity, alignment: .leading)
                        .background(book.selection == memo.id ? sage : Color.clear)
                        .cornerRadius(9).contentShape(Rectangle())
                }.buttonStyle(.plain).id(memo.id)
            }
        }
    }

    private func editor(_ memo: Memo) -> some View {
        VStack(alignment: .leading, spacing: 15) {
            HStack(spacing: 14) {
                Label(demo ? "演示模式" : !book.problem.isEmpty ? "未保存" : book.dirty ? "正在保存…" : "已保存",
                      systemImage: demo ? "play.circle" : !book.problem.isEmpty ? "exclamationmark.triangle" : book.dirty ? "clock" : "checkmark.circle")
                Spacer()
                let pending = book.tasks(in: memo.id).filter { !$0.done }.count
                Button { checklist.toggle() } label: {
                    Label(pending > 0 ? "清单 \(pending)" : "清单", systemImage: "checklist")
                }.help("添加或完成待办").popover(isPresented: $checklist) {
                    MemoChecklist(book: book, noteID: memo.id)
                }
                Button { book.edit(memo.id) { $0.pinned.toggle() } } label: {
                    Label(memo.pinned ? "已置顶" : "置顶", systemImage: memo.pinned ? "pin.fill" : "pin")
                        .foregroundColor(memo.pinned ? forest : muted)
                }.help(memo.pinned ? "取消置顶" : "置顶到侧栏")
                Button { deleting = memo } label: { Image(systemName: "trash") }.help("删除备忘录")
            }.buttonStyle(.plain).foregroundColor(muted).font(.callout)
            TextField("标题", text: binding(memo, \.title))
                .textFieldStyle(.plain).font(.system(size: 22, weight: .semibold))
                .focused($focus, equals: .title).onSubmit { focus = .body }
            Divider()
            ZStack(alignment: .topLeading) {
                if memo.body.isEmpty {
                    Text("写下想法、问题，或下次要做的事…").foregroundColor(muted)
                        .padding(.leading, 5).allowsHitTesting(false)
                }
                TextEditor(text: binding(memo, \.body)).scrollContentBackground(.hidden)
                    .focused($focus, equals: .body).accessibilityLabel("备忘录正文")
            }.font(.system(size: 15)).lineSpacing(5)
            HStack {
                LinkedSessionButton(memo: memo, model: model)
                Text(memo.updated, format: .dateTime.year().month().day().hour().minute())
                Spacer()
                Text("\(memo.body.count) 字")
            }.font(.caption).foregroundColor(muted)
        }.padding(22).frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func binding(_ memo: Memo, _ key: WritableKeyPath<Memo, String>) -> Binding<String> {
        Binding(get: { book.notes.first(where: { $0.id == memo.id })?[keyPath: key] ?? "" },
                set: { value in book.edit(memo.id) { $0[keyPath: key] = value } })
    }
}
