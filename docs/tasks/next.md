# 剩下要做的（2026-12-05 记录）

接着做之前先读 `docs/VISION.md`，大方向和优先级以它为准。这里只记具体的活儿，按先后排。

## 1. 收尾 `feat/polish` 这一批

- [ ] **开 PR。** 本机 `gh` 登录的是 `peikex-cmu-F25`，不是仓库协作者，开不了。要从 Mac mini 开，那边登录的是 Peika44：
  1. 在 MacBook 上打开 Tailscale，用和 Mac mini 同一个账号登录。Mac mini 上要打开 系统设置 → 通用 → 共享 → 远程登录。
  2. `ssh mac hostname` 能通就行。要输密码的话，先运行一次 `ssh-copy-id mac`。
  3. 在 mini 上运行 `gh auth status` 确认账号，然后运行
     `gh pr create --repo Peika44/wherewasi --head feat/polish --base main`。PR 描述照 `20261205-polish.md` 的验收标准写，
     两轮 Codex 审查的结论写进"怎么验证的"。
- [ ] **真机验证**（mock 测不到的）：
  - 在 tmux 里开两个 agent，用 `wwi go` 和 `wwi watch` 的回车来回跳。
  - 通过 SSH 从 MacBook 连到 mini，运行 `wwi watch`：回车应该 attach 到 agent 的 pane，`Ctrl-b d` 回到面板。
  - 关掉一个跑着 Claude 的终端窗口，看 `wwi ls` 是否把那个会话标成 ENDED。
  - 在 Linux 上看 `~/.claude/sessions/<pid>.json` 是不是同样的格式（目前只在 macOS 的 Claude Code 2.1.337 上看过）。
- [ ] **合并**后删掉 worktree：`git worktree remove ../wherewasi-polish`。

## 2. 第一次审查里还没做的

### 先做（影响数据或信任）
- [ ] **坏掉的 JSON 会清空数据。** `store.load_sessions()` 和 `load_ideas()` 读到坏文件会返回空，下次保存就把旧数据覆盖了。
  改成先把坏文件改名为 `.corrupt-<时间>` 再继续，ideas 尤其要保住。
- [ ] **`wwi doctor`**：一次检查各项状态：
  - hook 是否装在 Claude 和 Codex 里，最后一次是什么时候触发的
  - summarizer 实际用的是哪个后端，能不能调通
  - terminal-notifier、tmux、Textual 在不在
  - `wwi://` 链接是否已注册
  - `error.log` 里最近有没有错

  另外，`wwi ls` 发现有新错误时多显示一行 `⚠ N errors · wwi doctor`。
- [ ] **写清楚卡片花谁的钱。** `auto` 模式下，有 `ANTHROPIC_API_KEY` 就每次 Stop 调一次 API；没有就起一个 `claude -p`，用的是订阅额度。
  对话内容会发给模型。README 的 Configuration 里要写明，`wwi install` 结束时也打印一句 "cards are written by X"。

### 0.2.0 发布时一起做（和 VISION 第 2 条合并）
- [ ] README 示例里的健康问题（便血/黑便）换成中性的例子。
- [ ] `wwi --help` 分组：日常用 / 设置 / 维护。`watch` 的 `-a` 和 `-n` 补上帮助文字。
- [ ] 决定是否删掉 curses 面板（`tui.py`）。Textual 已经是必装依赖，留两套面板，每次改界面都要改两遍。
  删的话，`save_idea` 挪进 `cli`，"不是终端"时的退路保留为循环打印 `ls`。

### 体验
- [ ] **桌面通知先等模型卡片。** 现在启发式卡片一写好就发通知，内容质量一般。改成最多等 3–4 秒模型卡片，超时再用启发式内容。
- [ ] **`wwi go N` 可能跳错。** 编号每次都重新算，`ls` 和 `go` 之间顺序变了就会跳错。在 `ls` 时把编号对应的会话缓存几分钟。
- [ ] `events.jsonl` 和 `error.log` 只增不减，要按大小或天数轮转。

### 小问题
- [ ] `cli.cmd_install` 里有一行缩进是 8 个空格。
- [ ] 删掉 `text.strip_codex_context` 这个旧别名。
- [ ] `wwi ideas done abc` 的非数字参数要报错，不能静默忽略。
- [ ] `text.fit()` 和 `text.clip()` 逻辑重复，合并。

## 3. 两轮 Codex 审查里没采纳的 [建议]

都不急，记下来是为了以后出问题时知道原因。

- **pid 被复用**：死掉的 Claude 进程的 pid 被别的进程拿去用，而且新进程恰好在同一个 tty 上，旧会话就会被当成还活着。
  pid 文件里有 `procStart`，可以和 `ps -o lstart` 对一下。
- **嵌套的 `claude -p`**：agent 在自己的 Bash 里跑 `claude -p` 时会触发我们的 hook，在 inbox 里多出一条会话，
  而且和父会话在同一个 tty 上，可能让父会话被当成已结束（直到它下一次 Stop）。这和之前同一终端里挂起一个 Claude 再开一个的情况，是同一个已接受的取舍。
- **`hooks._small_file` 的竞态**：先 `stat` 再 `open`，中间文件被换成 FIFO 还是可能卡住。`cli._pid_file` 已经改成先 open 再 fstat，hooks 里可以照抄。
- **`wwi show` 的选项超过 4 个时**，个别行可能超宽一列。正常情况下 summarizer 最多给 4 个选项，碰不到。

## 4. 你自己的环境

- 装在 miniconda 里的 `wwi` 没有 Textual，所以 `wwi watch` 一直是简化的 curses 版本。运行 `pip install "textual>=8.0"` 换成 Textual 版。
- 系统 `LANG` 是 `en_US`，合并后 `wwi watch` 会变成英文界面。想用中文就在 `~/.wherewasi/config.json` 里加 `"lang": "zh"`。
