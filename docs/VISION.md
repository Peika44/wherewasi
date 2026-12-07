# wherewasi: vision and scope

Read this before adding a feature. If a feature doesn't fit here, it probably belongs in another tool.

## What it is

wherewasi helps one person keep track of several coding agents at once. Its core observes agents; an opt-in private task panel can launch and continue user-directed tasks.
It doesn't decide anything for you. It answers three questions:

1. **Which agent needs me?**
2. **Where did I leave off with it?**
3. **What was that idea I just had?**

The pain it exists for: you work with one agent, forget the other, and switching back costs minutes of
remembering. Every feature should make a switch cheaper or make sure you don't miss one.

## Who it's for

Developers who run two or more terminal agents (Claude Code, Codex, …) in parallel, often on an always-on
machine, and check on them from a laptop or a phone.

## Principles

- **The hooks stay invisible.** Each one returns in about 0.1 s, prints nothing that isn't a hook decision,
  never fails the agent, and uses only the standard library.
- **Local first.** State lives in `~/.wherewasi`. Nothing leaves the machine unless you chose a summarizer or
  a push service, and private text is only pushed if you opt in.
- **Glanceable.** A card is read in a few seconds, in the language you use with the agent.
- **wherewasi never answers for you.** It can carry your answer to an agent; it doesn't decide it.
- **Degrade quietly.** If a terminal, notifier or model isn't there, the rest still works.

## Scope

### Core (make these excellent)

| Area | What |
|---|---|
| Status | Accurate state for every session: waiting on you, your turn, running, limited, ended |
| Cards | Goal, what was done, what it's stuck on, the decision it needs and its options |
| Ideas | Catch a thought in one step, filed under the right project, shown when you return |
| Local window | Optional macOS cards over the same local inbox; no remote execution |
| Getting back | Jump to the agent's terminal; later, answer it without switching |
| Notifications | Desktop and phone, only when something changed, never noisy |

### Out of scope (use existing tools)

- **Autonomous agent orchestration** (worktree fleets, delegation, multi-agent pipelines): Agent of Empires, Codeman and
  similar tools already do this. `wwi new` stays a thin convenience, not a launcher platform.
- **A general remote terminal:** the task panel only sends prompts to its own managed tasks; it never
  types into arbitrary shell panes.

### Borderline (decide case by case)

- **Orchestrating agents** (`wwi task`: spec → implement → independent review → you decide). This is a
  different product. Prove the process as a skill first; if it ships, it ships as an optional module that the
  core doesn't depend on.
- **A web or mobile view** (`wwi serve`). In scope as a view of the inbox, cards and ideas. Sending prompts
  from it is a remote-execution surface: private network and authentication are required, not optional.

## Checklist for a new feature

1. Which of the three questions does it answer? If none, stop.
2. Does it make a switch cheaper, or stop you from missing one?
3. Does it keep the hooks fast, silent and standard-library only?
4. Does it work without a GUI (for example over SSH on an always-on Mac)?
5. Does any text leave the machine? If so, is it opt-in?
6. Can it be verified for real, not only with mocks? Write down what wasn't.

## Current priorities (December 2026)

Implementation checklist and verification results: [Community alpha plan](COMMUNITY_ALPHA.md).

1. **Reliability before features.** Correct missed notifications, failed-delivery deduplication,
   default model opt-in, and same-name project isolation. Add regression tests.
2. **Make failures diagnosable.** Add `wwi doctor`, distinguish inferred status from observed events,
   and support deferred delivery/retries without keeping hooks waiting.
3. **Small community alpha.** Recruit 5–10 developers using multiple agents. Validate installation,
   real terminal jumps, notifications, card accuracy and next-day use over a week.
4. **Release readiness.** Add contribution guidance, changelog, issue templates, a tested compatibility
   matrix and package-install CI. Freeze the curses panel while evaluating whether to retain it.
5. **After validation.** Evaluate Codex mid-turn events, usage-limit reminders and answering from the
   inbox. Defer extra UIs, agent integrations and orchestration until user evidence justifies them.

---

## 中文摘要

wherewasi 帮一个人同时管好几个 coding agent，只回答三个问题：哪个在等我、我刚才做到哪了、我刚才想到了什么。
核心仍是会话收件箱；用户明确要求的可选私人任务面板可以启动并继续任务，但不替你做决定。

- **核心**：状态准确、卡片好用、想法不丢、能快速回到 agent、通知不吵。
- **不做**：agent 运行平台、手机上的远程终端。这些交给现有工具。
- **边界**：`wwi task` 流水线先用 skill 验证，真要做就做成可选模块；`wwi serve` 可以做，但发 prompt 必须走私有网络并加认证。

加新功能前，先过一遍上面的检查清单。当前优先级是：先修可靠性和默认隐私，再补诊断能力，邀请少量用户真实试用一周。
执行清单见 [社区 alpha 计划](COMMUNITY_ALPHA.md)，之后再决定版本发布和功能扩展。

## Approved local window (December 2026)

The optional macOS card window is now in scope at the user's request. It reuses existing state and hooks,
keeps useful recaps, and only offers terminal return when a target is recorded. It is a view of the inbox,
not an agent launcher or remote client. See [MACOS_APP.md](MACOS_APP.md).

## Approved private task panel (December 2026)

At the user's request, an optional mobile browser panel can create a task in a locally registered
project, show recaps and saved replies, send a follow-up, and stop the managed task. Existing sessions
remain read-only. This supersedes the earlier blanket exclusion of remote task creation, but does not
add autonomous orchestration, remote shell input, worktree fleets or public hosting.
The current delivery is local validation only, per the user's explicit preference.
See [REMOTE_PANEL.md](REMOTE_PANEL.md) for boundaries, authentication, and unverified deployment steps.
