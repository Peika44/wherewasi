# wherewasi

**One inbox for all your coding agents, with a "where was I" card for each.**

You run Claude Code in one terminal and Codex in another. While you work with one, the other finishes or
asks you something, and you don't notice. When you switch back, you spend minutes working out what it was
doing and what it wants from you. Meanwhile, any idea you had along the way is already gone. wherewasi
handles all three:

- **It tells you when an agent needs you.** It uses the hooks that Claude Code and Codex already have, so
  you don't have to keep checking each terminal.
- **It tells you where you left off.** Each time an agent stops, a small model reads the last part of the
  conversation and writes a four-line card: the goal, what the agent just did, what it's stuck on, and the
  decision it needs from you, with the options.
- **It keeps your stray ideas.** Type `++ idea` in Claude Code, or run `wwi idea "…"` anywhere. The idea
  waits on the right project's card.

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

## Catch a thought before it's gone

When you're deep in one task, an idea about another one comes up. If you don't write it down right away,
you'll have lost it by the time you switch.

- **In Claude Code,** type `++ your idea` (a Chinese IME's full-width `＋＋` works too). A hook saves the
  idea and stops it from reaching the agent, so the agent's work isn't interrupted. Claude Code shows one
  line to confirm.
- **Anywhere else** (including next to Codex), run `wwi idea "your idea"`. Run `wwi idea` with no text and
  it prompts you.

Each idea is filed under the project you're in and records what you were doing at the time (`while: …`).
The ideas for a project appear on its card, so you see them when you switch back.

```
$ wwi ideas
  #  PROJECT         AGO  IDEA
  2  oura             3h  周总结里加咖啡因时间线，看和下午犯困的关系
  1  stock_tracking  20m  回测结果也导出一份 csv，方便对比参数
                          while: 把止盈改成按 R 倍数计算

$ wwi ideas done 1
```

**A global hotkey on macOS:** in the Shortcuts app, create a shortcut with *Ask for Input* followed by
*Run Shell Script* (`~/.local/bin/wwi idea -p inbox "$1"`, with input passed as arguments). Then assign
it a keyboard shortcut in its details.

## Jump back to the agent

Knowing which agent wants you is half of it; the other half is finding its terminal. `wwi go N` takes you
there: it brings the agent's tab or pane to the front.

```
$ wwi go 1
→ oura · codex: tmux pane %3 → iTerm2 tab
```

- **tmux**: selects the pane, then raises the terminal tab the tmux client is in.
- **iTerm2 and Terminal.app**: selects the tab. macOS asks once whether wherewasi may control the terminal.
- **WezTerm and kitty**: focuses the pane or window (kitty needs `allow_remote_control`).
- **VS Code**: brings the project's window forward. Pick the terminal tab yourself.

In `wwi ls` the project names are also links (`wwi://go/…`) that do the same, so you can click straight from
the inbox (Cmd-click in iTerm2). `wwi install` registers the link handler: `~/Applications/wherewasi.app`
on macOS, an `x-scheme-handler/wwi` desktop entry on Linux. A link only ever focuses a session wherewasi
already knows about.

The hooks record where each agent runs, so a session that was already open before you installed this
becomes reachable after its next prompt.

## Install

Requires Python 3.9+. The only dependency is Textual, for `wwi watch`; the hooks use just the standard library. Works on macOS and Linux.

```bash
pipx install git+https://github.com/Peika44/wherewasi
wwi install          # adds hooks to ~/.claude/settings.json and ~/.codex/config.toml (backups are kept)
                     # and registers wwi:// links (~/Applications/wherewasi.app on macOS)
```

Restart any agents that are already running so they load the hooks. To remove the hooks, run `wwi uninstall`.
If you installed an earlier version, run `wwi install` again: it adds the SessionStart and SessionEnd hooks that
take finished sessions out of the inbox (`wwi ls -a` or `a` in `wwi watch` still shows them).

If Codex already has a `notify` command, wherewasi keeps it and runs it after its own.

## Commands

| | |
|---|---|
| `wwi` / `wwi ls` | Inbox. Agents waiting on you come first. |
| `wwi show [N\|project]` | The full card for one session. |
| `wwi go N` | Jump to the agent's terminal tab or pane. In `wwi ls`, clicking a project name does the same. |
| `wwi note "run tests first when I'm back"` | Leave yourself a note on the session in the current folder. |
| `wwi idea "…"` / `++ …` in Claude Code | Catch a thought. It's filed under the current project. |
| `wwi ideas [done N…]` | List open ideas, or mark some done. |
| `wwi watch` | The inbox as a live panel for a spare pane: arrows or the mouse to pick, Enter or double-click to jump, `i` for an idea. |
| `wwi phone setup` / `wwi phone test` | Push to your phone through [ntfy](https://ntfy.sh) when an agent needs you. |
| `wwi clear --older-than 1` | Forget old sessions. |

When an agent needs you, a desktop notification tells you which project and what it's asking. On macOS,
`brew install terminal-notifier` makes the notification clickable: clicking it takes you to the agent's
terminal.

### The panel

`wwi watch` keeps the inbox open and live, in a tmux split or a spare window:

![wwi watch: sessions grouped by status on the left, the selected session's card on the right](docs/watch.svg)

Sessions waiting on you are on the left, grouped by status. The selected session's card is on the right.
Click a row to select it and double-click it to jump to that agent, or use the keys in the bottom bar.
`1`–`9` jump straight to that row. `i` files an idea under the selected session's project, and `a` also shows
ended and old sessions. Below 100 columns the card goes under the list.

The panel uses [Textual](https://textual.textualize.io); nothing else in wherewasi does. `wwi watch --plain`
is a lighter curses version of the same panel.

## How it works

```
Claude Code ─ UserPromptSubmit / Stop / Notification /
              SessionStart / SessionEnd hooks ──────────────┐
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
| `idea_prefix` | | `++` | The prompt prefix that turns a Claude Code message into a saved idea. |
| `links` | `WWI_LINKS` | `auto` | Clickable project names in `wwi ls`. `auto` turns them on once `wwi install` has registered the handler. Options: `auto`, `on`, `off`. |

**Privacy:** state stays on your machine in `~/.wherewasi`. The only data that leaves it is the last ~12k
characters of a conversation, sent to the summarizer you picked. Use `heuristic` to send nothing. With
`claude-cli`, each card shows up as a short session in Claude Code's history.

## Known gaps

- `++` capture works only in Claude Code. Codex's `notify` hook can't intercept prompts, so use
  `wwi idea` next to Codex.
- Codex only reports when a turn ends. If Codex asks a question in the middle of a turn, wherewasi doesn't
  see it until the turn ends.
- In VS Code, `wwi go` can raise the window but not pick the terminal tab.
- Not every terminal makes `wwi://` links clickable; `wwi go N` works everywhere.

## Roadmap

- [x] `wwi go N`: focus the agent's tmux pane, iTerm tab or VS Code terminal
- [ ] Answer simple questions from the inbox
- [ ] A menu-bar app
- [ ] Codex lifecycle hooks, Gemini CLI, OpenCode
- [ ] An optional triage agent that ranks what to look at next. It never answers for you.

## 中文说明

同时开好几个 coding agent 时，切到一个就容易忘了另一个，切回去还要想半天。wherewasi 用 Claude Code
和 Codex 自带的 hooks，在 agent 需要你时发通知，并在每次停下时生成一张"回来卡片"：目标、刚做完什么、
卡在哪、要你决定什么（带选项）。安装方法是先 `pipx install git+https://github.com/Peika44/wherewasi`，
再运行 `wwi install`。之后输入 `wwi` 打开收件箱，`wwi show 1` 查看卡片，`wwi note "…"` 给自己留言。

突然想到点什么时：在 Claude Code 里输入 `++ 想法`（中文输入法打出的 `＋＋` 也行），它会被记下来，不会发给
agent；在其他地方用 `wwi idea "想法"`。每条想法会按项目归类，并记下你当时在做什么。切回那个项目时，
想法会显示在卡片上。用 `wwi ideas` 查看全部想法。

`wwi watch` 是一个实时面板（Textual）：左边按状态分组列出会话，右边是选中会话的卡片。上下键或鼠标选择，回车或双击跳到那个 agent 的终端，空格把卡片全屏，`i` 记想法。`wwi watch --plain` 是更轻的 curses 版本。装了 `terminal-notifier`（`brew install terminal-notifier`）的话，点通知也能直接跳过去。

想切回某个 agent 时，用 `wwi go 1` 直接跳到它所在的终端标签页或 tmux pane；在 `wwi ls` 里点项目名也一样。

## License

MIT
