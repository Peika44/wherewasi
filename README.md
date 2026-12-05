# wherewasi

**One inbox for all your coding agents, with a "where was I" card for each.**

You run Claude Code in one terminal and Codex in another. While you work with one, the other finishes or
asks you something, and you don't notice. When you switch back, you spend minutes working out what it was
doing and what it wants from you. wherewasi fixes both problems:

- **It tells you when an agent needs you.** It uses the hooks that Claude Code and Codex already have, so
  you don't have to keep checking each terminal.
- **It tells you where you left off.** Each time an agent stops, a small model reads the last part of the
  conversation and writes a four-line card: the goal, what the agent just did, what it's stuck on, and the
  decision it needs from you, with the options.

```
$ wwi
 #  STATUS     AGO  AGENT  PROJECT         NEXT
 1  WAITING     3m  codex  oura            这半年有没有便血或黑便、明显体重下降？
 2  YOUR TURN   1m  claude stock_tracking  改完 TrendCheck.swift 的止盈计算
 3  RUNNING    12s  claude blog            … 把 RSS 改成全文输出

$ wwi show 1
oura · codex · WAITING (3m)
~/Documents/side_project/oura

目标      加睡眠目标、每周总结和肠胃记录
刚做完    确认现有睡眠日记和标签可以复用
要你决定  这半年有没有便血或黑便、明显体重下降？
            1) 没有这些情况
            2) 有其中一种或多种
            3) 不确定
```

The card is written in the language you use with the agent.

## Install

Requires Python 3.9+ and no other dependencies. Works on macOS and Linux.

```bash
pipx install git+https://github.com/peikex-cmu-F25/wherewasi
wwi install          # adds hooks to ~/.claude/settings.json and ~/.codex/config.toml (backups are kept)
```

Restart any agents that are already running so they load the hooks. To remove the hooks, run `wwi uninstall`.

If Codex already has a `notify` command, wherewasi keeps it and runs it after its own.

## Commands

| | |
|---|---|
| `wwi` / `wwi ls` | Inbox. Agents waiting on you come first. |
| `wwi show [N\|project]` | The full card for one session. |
| `wwi note "run tests first when I'm back"` | Leave yourself a note on the session in the current folder. |
| `wwi watch` | Keep the inbox open in a spare pane. It refreshes every 2 s. |
| `wwi clear --older-than 1` | Forget old sessions. |

When an agent needs you, a desktop notification tells you which project and what it's asking.

## How it works

```
Claude Code ─ UserPromptSubmit / Stop / Notification hooks ─┐
Codex ─────── notify (agent-turn-complete) ─────────────────┤
                                                            ▼
                                      ~/.wherewasi/sessions.json
                                                            │
                     background worker: heuristic card → model card
                                                            ▼
                                       wwi ls / show / notifications
```

- Hooks return in about 0.1 s and print nothing. The card is built by a detached worker.
- The worker writes a heuristic card right away by reading the last agent message for a question and its
  options. A model card replaces it a few seconds later.
- If you've moved on before the card is ready (you sent a new prompt, or the agent finished another turn),
  the stale card is dropped.

## Configuration

Set these in `~/.wherewasi/config.json` or as environment variables:

| key | env | default | |
|---|---|---|---|
| `summarizer` | `WWI_SUMMARIZER` | `auto` | Options: `anthropic` (uses `ANTHROPIC_API_KEY`), `claude-cli` (`claude -p --model haiku`, which uses your Claude Code login), `heuristic` (no model). `auto` uses the first of these that's available. |
| `model` | `WWI_MODEL` | `claude-haiku-5-5` | The model for the `anthropic` backend. |
| `notify` | `WWI_NOTIFY` | `all` | Options: `all`, `needs_you`, `off`. |

**Privacy:** state stays on your machine in `~/.wherewasi`. The only data that leaves it is the last ~12k
characters of a conversation, sent to the summarizer you picked. Use `heuristic` to send nothing. With
`claude-cli`, each card shows up as a short session in Claude Code's history.

## Known gaps

- Codex only reports when a turn ends. If Codex asks a question in the middle of a turn, wherewasi doesn't
  see it until the turn ends.
- wherewasi can't yet switch you to the agent's terminal. You still switch windows yourself.

## Roadmap

- [ ] `wwi go N`: focus the agent's tmux pane, iTerm tab or VS Code terminal
- [ ] Answer simple questions from the inbox
- [ ] A menu-bar app
- [ ] Codex lifecycle hooks, Gemini CLI, OpenCode
- [ ] An optional triage agent that ranks what to look at next. It never answers for you.

## 中文说明

同时开好几个 coding agent 时，切到一个就容易忘了另一个，切回去还要想半天。wherewasi 用 Claude Code
和 Codex 自带的 hooks，在 agent 需要你时发通知，并在每次停下时生成一张"回来卡片"：目标、刚做完什么、
卡在哪、要你决定什么（带选项）。安装方法是先 `pipx install git+https://github.com/peikex-cmu-F25/wherewasi`，
再运行 `wwi install`。之后输入 `wwi` 打开收件箱，`wwi show 1` 查看卡片，`wwi note "…"` 给自己留言。

## License

MIT
