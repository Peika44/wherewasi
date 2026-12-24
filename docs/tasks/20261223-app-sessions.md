# 桌面 app 的对话：认得出、能打开、详情一眼看懂

## 目标
用户原话："为什么识别不到 要手动返回？ 然后就是点进去看对话详情的UI不够一眼就理解"；
"claude的对话也能显示进来吗？chatgpt的对话呢"。

查到的原因：
- 截图里标着 CLAUDE 的会话其实是 ChatGPT app 里的 Codex 线程。Codex 有 `~/.codex/hooks.json`，里面调用的是
  `wherewasi hook claude`，所以被当成 Claude 会话：标签错，用 Claude 的格式读 rollout 读不出内容（没有摘要），
  没有终端可记（"需手动返回"）。app 在后台的模型调用（"生成推荐问题"等）也这样混进了会话记录。
- Claude 桌面 app 里的会话一直有记录，但 app 收起进程时会触发 SessionEnd，被标成"已结束"后就从收件箱消失。

## 范围
1. **认出来源**：hook 里区分终端 Claude Code、Claude 桌面 app、ChatGPT app（Codex Desktop），卡片上写明是哪个。
2. **ChatGPT app 的线程**：归到 `codex:<id>`，从 rollout 读出对话；后台调用、子 agent 不记录。旧的错误记录在该线程下次活动时合并，笔记保留。
3. **能打开**：ChatGPT 用 `codex://threads/<id>`；Claude 用 `claude://code/continue?session=<本机会话>`，找不到对应会话时只打开 app 并说清楚。
4. **不会消失**：桌面 app 收起进程不算会话结束。
5. **详情页重做**：先说"要不要你做什么"，再按"你说 / 它回"显示最近一轮，更早的对话折叠，打开按钮固定在底部。
6. **app 图标**（用户追加："给我的app加一个图标"）。

## 不做
- claude.ai 和 ChatGPT 的纯云端聊天：不在本机，没有 hook；读取它们需要拿登录凭证，不做。
- 不为 ChatGPT app 弹通知（沿用 20261206 的决定：用户嫌聊天也弹窗）。这一条取代了那次"完全不记录"的做法。
- 桌面 app 的 ChatGPT 对话不交给外部模型写摘要，只用本地启发式。

## 验收标准
- [ ] ChatGPT app 的线程经 Claude 格式的 hook 进来时，记为 `codex:<id>`，有标题、回复、对话；不产生 `claude:<id>`。
- [ ] 没有 rollout 的 Codex 后台调用、子 agent 线程不产生会话。
- [ ] 终端 Codex 经 hook 进来时不重复记录、不重复通知（仍由 notify 负责）。
- [ ] ChatGPT app 的线程不发任何通知，也不调用外部摘要模型。
- [ ] 旧的 `claude:<id>` 错误记录在下次活动时被合并，笔记不丢。
- [ ] 两个桌面 app 的会话在 SessionEnd 后仍在收件箱；`/clear` 仍算结束。终端 Claude 行为不变。
- [ ] 两种 app 会话 `canReturn` 为真，打开的链接只由校验过的 id 组成。
- [ ] 带附件的消息，标题显示用户写的话，而不是 "# Files mentioned by the user"。
- [ ] 详情页首屏能看到：来源、状态、是否需要你、最近一轮的你说和它回、打开按钮。
- [ ] 构建出的 app 带图标。
- [ ] 完整测试集通过，Swift 窗口能编译。

## 风险
- `~/Library/Application Support/Claude/claude-code-sessions` 和两个 app 的链接格式都没有公开文档，可能随版本变。
- 远程面板会列出本机收件箱里的所有会话，所以 ChatGPT app 的线程也会出现在那里（仅限能登录面板的人）。
- 收件箱会多出 ChatGPT 的线程，可能比以前吵（空闲 24 小时后自动收起）。
