# wherewasi

**One inbox for all your coding agents, with a "where was I" card for each.**

You run Claude Code in one terminal and Codex in another. While you work with one, the other finishes or
asks you something, and you don't notice. When you switch back, you spend minutes working out what it was
doing and what it wants from you. Meanwhile, any idea you had along the way is already gone. wherewasi
handles all three:

- **It tells you when an agent needs you.** It uses the hooks that Claude Code and Codex already have, so
  you don't have to keep checking each terminal.
- **It tells you where you left off.** Each time an agent stops, it builds a local heuristic card.
  An optional small model can read the last part of the conversation to improve the card: the goal, what the agent just did, what it's stuck on, and the
  decision it needs from you, with the options.
- **It keeps your stray ideas.** Type `++ idea` in Claude Code, or run `wwi idea "…"` anywhere. The idea
  waits on the right project's card.

Scope and priorities: [docs/VISION.md](docs/VISION.md) · [Community alpha plan](docs/COMMUNITY_ALPHA.md)

```
$ wwi
需要你处理
 1  选择通知去重方案
    需处理 · 请选择下一步方案：
    wherewasi · codex · 已等 3m
可查看
 2  改进通知设置
    有新回复 · 已改成只在需要你时提醒。
    wherewasi · codex · 更新于 1m 前
进行中
 3  调整中英文窄屏布局
    进行中 · 正在处理最近任务
    wherewasi · claude · 更新于 12s 前

$ wwi show 2
wherewasi · codex · 有新回复 (更新于 1m 前)

最近任务    改进通知设置
已有进展    已改成只在需要你时提醒。
需要你做    未识别到明确待办
```

The card is written in the language you use with the agent.

## Native macOS window

An optional local app shows one card per session: recent progress, a concrete next step, and a return button
when a terminal target is available. Search by task, project or agent; expand details only when needed.
Useful recaps are shown as progress plus next step. Pure title-generation records are hidden by default.

```bash
python3 tools/build_macos.py       # from this checkout; requires Apple's Command Line Tools
open build/Wherewasi.app           # or double-click it in Finder
```

This is a developer build for macOS 13+: keep the checkout and build-time Python installation in place.
It uses the same local state as the CLI and adds no server or model calls. [Details and verification](docs/MACOS_APP.md).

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
  2  garden-log       3h  周总结里加浇水时间线，看和长势的关系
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
→ garden-log · codex: tmux pane %3 → iTerm2 tab
```

- **tmux**: if the pane still exists, wherewasi goes there first. Inside the same tmux server, it switches
  your client to the pane. From a plain terminal, such as an SSH login, `wwi go` becomes
  `tmux attach` with that pane selected. Otherwise it selects the pane and raises the terminal tab the
  tmux client is in.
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

Step-by-step setup, including the task panel, autostart and phone access: [docs/SETUP.md](docs/SETUP.md) ([中文](docs/SETUP_CN.md)).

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
| `wwi new ~/code/garden-log [claude\|codex]` | Start an agent in a new window of the `agents` tmux session. |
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
Rows lead with the latest task, a short action or progress line, and a labeled wait/update time.
A new reply is not automatically an action or a completed task. Click a row to select it and double-click
it to jump to that agent, or use the keys in the bottom bar.
`1`–`9` jump straight to that row. `i` files an idea under the selected session's project, and `a` also shows
ended and old sessions. `d` expands paths, session IDs and summary metadata; PageUp/PageDown scrolls
the card. Below 100 columns the card goes under the list. See [state semantics and rendered examples](docs/TUI_SEMANTICS.md).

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
  options. If you enable a model, its card replaces it a few seconds later.
- If you've moved on before the card is ready (you sent a new prompt, or the agent finished another turn),
  the stale card is dropped.

## Run it on an always-on Mac (e.g. a Mac mini)

You can run every agent on a Mac that stays on, and check on them from your phone or a laptop.

1. **Network.** Install [Tailscale](https://tailscale.com) on all three devices and connect over it. Don't
   open ports on your router.
2. **Keep the Mac on.** In System Settings, turn on *Prevent automatic sleeping when the display is off*,
   *Start up automatically after a power failure*, and *General → Sharing → Remote Login*.
3. **Turn on automatic login** (*Users & Groups → Automatically log in as*). Otherwise the login keychain
   stays locked when you come in over SSH, so Claude Code can't read its credentials and keeps asking you to
   `/login`. As a stopgap, run `security unlock-keychain` in the SSH session. (macOS doesn't offer
   automatic login while FileVault is on.)
4. **Start agents with `wwi new`.** Each one gets its own window in a tmux session called `agents`, so it
   keeps running when you disconnect, and `wwi go` can find it:
   ```
   wwi new ~/code/garden-log           # Claude Code
   wwi new ~/code/web codex
   ```
5. **Phone.** Install the ntfy app and run `wwi phone setup` on the Mac. Subscribe to the topic it prints, or
   scan the QR code. `wwi phone test` checks that pushes arrive. To answer an agent, open an SSH app
   (Termius or Blink, with mosh if you like) and run `tmux attach -t agents`, or `wwi watch` and press Enter
   on the session. For Claude sessions you can also use `claude rc` to pick the session up in the Claude app
   on your phone.

From the laptop, `ssh` to the Mac and run `wwi watch`: Enter attaches to the agent's pane, and detaching
(`Ctrl-b d`) brings you back to the panel.

## Configuration

Set these in `~/.wherewasi/config.json` or as environment variables:

| key | env | default | |
|---|---|---|---|
| `summarizer` | `WWI_SUMMARIZER` | `heuristic` | Options: `anthropic` (uses `ANTHROPIC_API_KEY`), `claude-cli` (`claude -p --model haiku`, which uses your Claude Code login), `heuristic` (no model). `auto` uses the first of these that's available. |
| `model` | `WWI_MODEL` | `claude-haiku-5-5` | The model for the `anthropic` backend. |
| `notify` | `WWI_NOTIFY` | `all` | Options: `all`, `needs_you`, `off`. |
| `notify_backends` | | `["desktop"]` | Where notifications go: `desktop`, `ntfy`. `wwi phone setup` adds `ntfy`. |
| `ntfy_server` / `ntfy_topic` / `ntfy_token` | | `https://ntfy.sh` / – / – | The ntfy server, topic and optional access token (for a server of your own). |
| `lang` | `WWI_LANG` | `auto` | The language of wherewasi's own words (statuses, the panel, notifications): `en`, `zh`, or `auto`, which follows your locale (`LC_ALL`, `LC_MESSAGES`, then `LANG`). Cards are always written in the language you use with the agent. |
| `ntfy_detail` | | `minimal` | `minimal` pushes only "garden-log · codex needs you". `full` also sends the question and options. ntfy.sh is a public server, so the question text is sent only if you choose `full`. |
| `idea_prefix` | | `++` | The prompt prefix that turns a Claude Code message into a saved idea. |
| `links` | `WWI_LINKS` | `auto` | Clickable project names in `wwi ls`. `auto` turns them on once `wwi install` has registered the handler. Options: `auto`, `on`, `off`. |

**Privacy:** summarization defaults to `heuristic`, which makes no model requests, even if an API key or
Claude CLI is available. State stays in `~/.wherewasi`. To opt into model summaries, set `summarizer` in
`~/.wherewasi/config.json` to `anthropic`, `claude-cli`, or `auto`; existing explicit settings are preserved.
These backends send the session goal and roughly the last 12k characters of conversation to the selected
provider. `anthropic` uses your API key and API billing; `claude-cli` uses your Claude Code account and
creates a short session in its history. Explicit `auto` selects an available backend; it is not offline mode.
Phone push is separately opt-in: `minimal` sends project/agent metadata, and `full` also sends the question
and options to your configured ntfy server.

Cards separate projects by their canonical directory path, so folders with the same name do not share
ideas. Worktrees remain separate. Old ideas without a directory remain available in `wwi ideas` but cannot
be safely assigned to a project card. `wwi ideas -p NAME` remains a name-based search across directories.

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

从零安装（含任务面板、开机自启、手机访问）请看 [中文部署指南](docs/SETUP_CN.md)。

同时开好几个 coding agent 时，切到一个就容易忘了另一个，切回去还要想半天。wherewasi 用 Claude Code
和 Codex 自带的 hooks，在 agent 需要你时发通知，并在每次停下时生成一张"回来卡片"（默认本地规则，可主动启用模型摘要）：目标、刚做完什么、
卡在哪、要你决定什么（带选项）。安装方法是先 `pipx install git+https://github.com/Peika44/wherewasi`，
再运行 `wwi install`。之后输入 `wwi` 打开收件箱，`wwi show 1` 查看卡片，`wwi note "…"` 给自己留言。

突然想到点什么时：在 Claude Code 里输入 `++ 想法`（中文输入法打出的 `＋＋` 也行），它会被记下来，不会发给
agent；在其他地方用 `wwi idea "想法"`。每条想法会按项目归类，并记下你当时在做什么。切回那个项目时，
想法会显示在卡片上。用 `wwi ideas` 查看全部想法。

`wwi watch` 是一个实时面板（Textual）：左边按状态分组列出会话，右边是选中会话的卡片。上下键或鼠标选择，回车或双击跳到那个 agent 的终端，空格把卡片全屏，`i` 记想法。`wwi watch --plain` 是更轻的 curses 版本。装了 `terminal-notifier`（`brew install terminal-notifier`）的话，点通知也能直接跳过去。

界面语言跟随系统 locale（依次看 `LC_ALL`、`LC_MESSAGES`、`LANG`）；想固定用中文，在 `~/.wherewasi/config.json` 里写 `"lang": "zh"`（或设环境变量 `WWI_LANG=zh`）。卡片总是用你和 agent 对话的语言。

想切回某个 agent 时，用 `wwi go 1` 直接跳到它所在的终端标签页或 tmux pane；在 `wwi ls` 里点项目名也一样。

如果 agent 都跑在一台常开的 Mac（比如 Mac mini）上：用 `wwi new <目录> [claude|codex]` 在 tmux 会话 `agents`
里开 agent；从 MacBook SSH 进来时，`wwi go` 和 `wwi watch` 里的回车会直接 `tmux attach` 到那个 pane。
`wwi phone setup` 会把通知推到手机上的 ntfy app，默认只说“哪个项目在等你”，不带问题原文。具体步骤见上面的
“Run it on an always-on Mac”一节。

### Task panel (optional)

A browser and phone workspace for your agents: start a task in a project you registered on this machine,
read its recap and the saved reply, continue the conversation, stop it, and see each agent's last known
usage. Agents run on this machine (Claude Code in `auto` permission mode, Codex in the `workspace-write`
sandbox). Existing terminal sessions stay read-only.

**Security**: the panel lets whoever has its key run an agent that edits files and runs commands here. It
listens on `127.0.0.1` only and needs the key; reach it from your phone over a private network such as
Tailscale Serve, never the open internet.

Try it without any model calls: `python3 tools/preview_remote.py`, then open `http://127.0.0.1:8766` with
the demo key `local-preview-only`. To set it up for real: [docs/SETUP.md](docs/SETUP.md)
([中文](docs/SETUP_CN.md)). Design and boundaries: [docs/REMOTE_PANEL.md](docs/REMOTE_PANEL.md).

## Support

macOS and Linux (Windows through WSL). Python 3.9+. Agents: Claude Code and Codex. The task panel's text is in
Chinese for now; the inbox follows your locale. This is an early release by one person: please open an issue
if something breaks.

## License

MIT
