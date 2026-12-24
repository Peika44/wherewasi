# macOS 卡片窗口

原生 SwiftUI/AppKit 窗口，复用 wherewasi 的本地 Python 状态层。每张卡是一段会话/任务，
agent 和项目是辅助标签。没有 Web 服务、远程执行、agent 编排或新增模型调用。

## 使用

本地已构建的应用位于 `build/Wherewasi.app`，在 Finder 中双击即可打开，不需要启动终端面板。
窗口每三秒刷新一次，菜单栏数字表示需要处理的会话数。关闭窗口后可以点击菜单栏数字重新打开；
使用应用菜单的退出或 Cmd-Q 完全退出窗口程序。原有 agent hooks 和通知是独立的，不随窗口退出而停止。

从源代码重新构建（macOS 13+、Apple Command Line Tools、Python 3.9+）：

```sh
python3 tools/build_macos.py
open build/Wherewasi.app
```

这是本地开发构建：bundle 记录构建时的 Python 路径和仓库位置。请保留该 Python 和仓库，移动仓库后重新构建。
它尚不是可分发的独立安装包，未做 Apple notarization，也未测试其他 Mac。
编译产物放在已忽略的 `build/` 中，不加入源码版本控制。

## 备忘录

在收件箱或备忘录里按 ⌘N 新建空白笔记。也可以在备忘录里从模板开始。标题和正文都能自由编辑，按回车从标题进入正文。
搜索会匹配标题和正文。点图钉会将常用笔记放在应用左侧，打开其他页面时仍能看到置顶标题。删除前会要求确认。模板只在选择后创建，演示模式不会读写真实笔记。

停笔约 0.35 秒后自动保存，持续输入时约每 2 秒保存一次。切换笔记、离开编辑器、切到其他 App 或正常退出时也会保存。
文件位于 `~/.wherewasi/notebook/notes.json`（设置了 `WWI_HOME` 时使用该目录）。
这是本机明文文件，不随会话清理，不发送给 agent，也不在远程面板显示。
如果看到「未保存」，请先重试或复制所改内容再退出。另一窗口已经改过文件时，应用会阻止覆盖。

## 我的待办

- 在左侧点「我的待办」，输入一件事，按回车。默认在第一次添加时创建「随手记」，也可以从右侧菜单指定已有笔记。
- 打开任一备忘录，点「清单」添加、勾选或恢复待办。也可以在正文中单独写一行 `- [ ] 复查项目进度`。以三个反引号或波浪号围起的代码示例会跳过。
- 「我的待办」按来源笔记分组，置顶笔记排在前面。点圆圈完成，点「已完成」可恢复。用 ⌘F 搜索事项或笔记标题，点分组标题可编辑原笔记。
- 勾选只会在笔记里把 `[ ]` 和 `[x]` 互换，不会向 agent 发消息，也不会改变会话状态。删除来源笔记会同时删除其中的待办。
- 新保存的会话笔记会把明确的下一步写成待办。点「查看会话」可打开收件箱里的详情。旧版保存的笔记没有会话编号，原会话隐藏或过期时也仍可编辑正文。

## 卡片与 recap

- 默认用列表依次显示需要你处理、进行中、有新进展和已结束的会话。右上角可切换为卡片，应用会记住视图。
- 可以按项目筛选。按 ⌘F 搜索标题、项目、agent、进展、待办、会话笔记和最近回复。按 ⌘R 刷新。
- 点列表正文打开详情，点右侧箭头返回原会话。点「复制回复」获取已保存的本轮回复原文。
- 点「存到备忘录」会新建可编辑的副本，包含项目、来源、待办、选项、最近回复和已有会话笔记。本轮尚未回复时优先保留提问。副本不会随会话变化。相同内容再次打开时会复用已存笔记，如果笔记已修改，再次保存会另建副本。
- 点击卡片看详情：最上面写要不要你做什么，下面按“你说 / 它回”显示最近一轮，更早的对话可以展开，打开按钮固定在底部。
- 卡片左上角写明对话在哪里：Claude Code、Codex（终端），或 Claude app、ChatGPT app（桌面 app）。
  - 桌面 app 的会话来自同一套 hooks：Claude app 里的 Claude Code 会话，和 ChatGPT app 里在本机运行的 Codex 线程。
    只存在云端的普通聊天（claude.ai、ChatGPT 网页）不在本机，读不到。
  - ChatGPT app 的线程只列出，不弹通知，内容也不交给外部模型写摘要。
  - 按钮用 app 自己的链接打开对应的对话。这些链接没有公开文档，app 更新后可能失效；找不到对话时只打开 app 并说明。
- 路径、session ID 和摘要来源放在“技术详情”中。
- 不可定位的会话可在详情里查看原因。关闭的 pane / 不存在的 tty 不提供返回按钮。
  有定位信息仍可能因权限、终端关闭或位置过期而失败，错误会留在窗口中。
- 只有用户点击返回按钮才调用原有终端聚焦功能；不发 prompt、不在卡片里替用户回答。
- 纯标题生成记录默认隐藏，可以勾选“包含辅助与历史记录”找回；不删除数据。
- 有用的自动 recap 保留，去掉 `turn off recaps in /config` 之类尾注，拆成进展和明确下一步。
  不把一个 recap 仅凭同项目名称合并进另一个会话，以免贴错任务。
- helper 识别基于已有 prompt 和回复形状，是可逆的启发式规则，不是可靠的上游会话类型标记。

示例：一条 recap 里的“笔记本写代码、常开的 Mac 构建、代码已备份”显示为进展；在 iPhone 设置中信任证书显示为下一步。
普通完成说明、条件式建议（“你想试的话…”）仍不变成待办。JSON 摘要会提取可读文本，不把整段 JSON 展示出来。

## 架构与验证

`macos/main.swift` → 本地子进程 `python -m wherewasi.desktop snapshot` → 共用 `cli` / `semantics`。
返回操作通过同一 bridge 按已存在的 session key 查找；执行前重新验证可定位性。
bridge 不接受任意命令、路径或 URL 来执行，不运行服务、不监听端口。

测试使用临时状态目录。已编译并运行原生窗口，检查真实会话载入、项目搜索、详情打开、技术信息展开、分类和退出。
演示截图来自原生 SwiftUI 视图，不是 HTML 设计稿；其中数据为合成数据。
[宽窗口](desktop-demo.png) · [窄窗口](desktop-compact.png) · [详情](desktop-detail.png)。
真实终端聚焦、macOS 自动化授权、桌面/手机推送、外部摘要模型、其他系统版本尚未实测。

生成演示截图（会短暂打开演示窗口并自动退出）：

```sh
build/Wherewasi.app/Contents/MacOS/Wherewasi --demo --render-demo /tmp/wherewasi-desktop.png
build/Wherewasi.app/Contents/MacOS/Wherewasi --demo --compact --render-demo /tmp/wherewasi-desktop-compact.png
build/Wherewasi.app/Contents/MacOS/Wherewasi --demo --detail oura --render-demo /tmp/wherewasi-detail.png
```

图标 `macos/AppIcon.icns` 由 `swift tools/make_icon.swift macos/AppIcon.icns` 画出，改了图案后重新运行一次即可。
