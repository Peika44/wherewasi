import SwiftUI

struct NotebookView: View {
    @ObservedObject var book: Notebook
    let demo: Bool
    @State private var deleting: Memo?
    @FocusState private var focus: Field?
    enum Field { case title, body }

    private func create(_ memo: Memo = Memo()) {
        book.add(memo)
        DispatchQueue.main.async { focus = memo.title.isEmpty ? .title : .body }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack {
                Text("备忘录").font(.system(size: 28, weight: .semibold))
                Text("\(book.notes.count) 条").foregroundColor(muted)
                Spacer()
                Menu("从模板新建") {
                    ForEach(Memo.templates) { item in
                        Button(item.title) { create(Memo(title: item.title, body: item.body)) }
                    }
                }.fixedSize().disabled(!book.loaded)
                Button { create() } label: { Label("新建", systemImage: "plus") }
                    .buttonStyle(.borderedProminent).tint(statusTint("working"))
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
                list.frame(width: 200)
                Divider()
                if let memo = book.notes.first(where: { $0.id == book.selection }) {
                    editor(memo).id(memo.id)
                } else {
                    VStack(spacing: 14) {
                        Image(systemName: "square.and.pencil").font(.largeTitle).foregroundColor(statusTint("working"))
                        Text(book.loaded ? "有什么想记下来的？" : "备忘录暂不可用").font(.headline)
                        if book.loaded {
                            Button("写一条备忘录") { create() }
                            ForEach(Memo.templates) { item in
                                Button(item.title) { create(Memo(title: item.title, body: item.body)) }
                                    .buttonStyle(.link)
                            }
                        }
                    }.frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }.background(Color.white).cornerRadius(14)
        }.padding(24).background(paper).onAppear { book.load() }
            .alert("删除这条备忘录？", isPresented: Binding(get: { deleting != nil },
                set: { if !$0 { deleting = nil } }), presenting: deleting) { note in
                Button("取消", role: .cancel) {}
                Button("删除", role: .destructive) { book.remove(note.id) }
            } message: { note in Text("「\(note.name)」删除后无法恢复。") }
    }

    private var list: some View {
        VStack(spacing: 12) {
            HStack {
                Image(systemName: "magnifyingglass")
                TextField("搜索备忘录", text: $book.query).textFieldStyle(.plain)
                if !book.query.isEmpty {
                    Button { book.query = "" } label: { Image(systemName: "xmark.circle.fill") }.buttonStyle(.plain)
                }
            }.foregroundColor(muted).padding(9).background(paper).cornerRadius(7)
            ScrollView {
                LazyVStack(spacing: 5) {
                    if book.visible.isEmpty {
                        Text(book.query.isEmpty ? "还没有备忘录" : "没有匹配的备忘录")
                            .font(.callout).foregroundColor(muted).padding(.top, 24)
                    }
                    ForEach(book.visible) { memo in
                        Button { book.selection = memo.id } label: {
                            VStack(alignment: .leading, spacing: 6) {
                                HStack(spacing: 4) {
                                    if memo.pinned { Image(systemName: "pin.fill").font(.caption).foregroundColor(statusTint("working")) }
                                    Text(memo.name).font(.headline).lineLimit(1)
                                }
                                Text(memo.body.split(whereSeparator: \.isNewline).first.map(String.init) ?? "暂无正文")
                                    .font(.callout).lineLimit(1).foregroundColor(muted)
                            }.padding(11).frame(maxWidth: .infinity, alignment: .leading)
                                .background(book.selection == memo.id ? Color(red: 0.89, green: 0.93, blue: 0.88) : Color.clear)
                                .cornerRadius(9).contentShape(Rectangle())
                        }.buttonStyle(.plain)
                    }
                }
            }
        }.padding(12)
    }

    private func editor(_ memo: Memo) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 14) {
                Text(demo ? "演示 · 不保存" : book.problem.isEmpty ? "已自动保存" : "未保存")
                Text(memo.updated, style: .time)
                Spacer()
                Button { book.edit(memo.id) { $0.pinned.toggle() } } label: {
                    Image(systemName: memo.pinned ? "pin.fill" : "pin")
                }.help(memo.pinned ? "取消置顶" : "置顶")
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
            Text("\(memo.body.count) 字").font(.caption).foregroundColor(muted)
        }.padding(22).frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func binding(_ memo: Memo, _ key: WritableKeyPath<Memo, String>) -> Binding<String> {
        Binding(get: { book.notes.first(where: { $0.id == memo.id })?[keyPath: key] ?? "" },
                set: { value in book.edit(memo.id) { $0[keyPath: key] = value } })
    }
}
