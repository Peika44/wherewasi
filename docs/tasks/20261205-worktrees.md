# 认识 git worktree

## 目标
用户原话："让 wherewasi 认识 git worktree"。两个 agent 在同一个仓库的不同 worktree 里干活时，wherewasi 现在
把它们当成两个毫不相关的项目（项目名是 worktree 的目录名），想法也归错地方；两个 agent 在同一目录、
或者改了同一批文件时，没有任何提醒。对应 VISION.md 的"别错过需要你注意的事"。

## 范围
1. 项目身份：hook 记录会话时用 `git rev-parse --git-common-dir` 找到主仓库，项目名取主仓库目录名，
   另记当前分支和 worktree 名。ls / watch / show 显示 "oura · <分支或 worktree 名>"。想法按主仓库归类。
   非 git 目录保持现状。旧会话（没有这些字段）显示时按同样规则处理。
2. 冲突提醒：两个 running 或 your-turn 的会话 cwd 完全相同 → 两个都标 ⚠ "同一目录有两个 agent"；
   不同 worktree、未提交改动的文件（`git diff --name-only HEAD`）有交集 → 标 ⚠ "和 <另一个> 改了同一批文件"，
   卡片列出重叠文件。每个目录最多 30 秒算一次（缓存），不在 hook 里算。
3. `wwi new <目录> [claude|codex] --worktree <名字>`：claude 用 `claude -w <名字>`；codex 先
   `git worktree add <仓库>/.worktrees/<名字> -b <名字>` 再在里面启动。不负责清理。
4. README 新增 "Two agents, one repo"：用 worktree、按模块分任务、共享资源（模拟器、端口、数据库）错开。

## 不做
- worktree 的创建以外的管理（列出、清理、合并）。
- 冲突的自动处理；只提醒。
- 已提交但未合并的改动的重叠（只看未提交改动）。

## 验收标准
- [ ] 主仓库里的会话：项目名 = 仓库目录名，显示 "oura · main"（分支名）。
- [ ] worktree 里的会话：项目名 = 主仓库目录名，显示 "oura · <worktree 名或分支>"。
- [ ] 非 git 目录：项目名 = 目录名，不带后缀，hook 不出错。
- [ ] 旧会话（只有 cwd）显示时也按主仓库归类和显示。
- [ ] 在 worktree 里记的想法归到主仓库项目。
- [ ] 同一 cwd 的两个 running / your-turn 会话都显示 ⚠ 同一目录；其中一个是其他状态时不显示。
- [ ] 不同 worktree 改了同一文件时，双方都显示 ⚠ 并在卡片里列出文件；不重叠时不显示。
- [ ] 文件列表 30 秒内重复读取走缓存（不重复调 git）；hook 里不调用 `git diff`。
- [ ] `wwi new --worktree`：claude 带 `-w <名字>`；codex 先建 worktree 再在里面启动。
- [ ] README 新小节。
- [ ] 测试用真实的 git 仓库和 worktree（不 mock git）。

## 风险
- hook 里多一次 `git rev-parse`：要很快，失败要静默。
- 冲突判断依赖 `git diff`，大仓库可能慢：缓存 + 超时。
- 和 feat/limit-wake、feat/polish（i18n）同时改显示代码，合并时会冲突。
- Claude 的 `-w` 把 worktree 建在哪里由 Claude Code 决定；身份识别不能依赖路径约定。
