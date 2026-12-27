# 从零部署 wherewasi（中文指南）

这份指南写给第一次安装的人，也写给替人安装的 coding agent：每一步都有可以直接运行的命令和“怎么确认成功”。（[English](SETUP.md)）
装好之后你会有：

- **会话收件箱**：`wwi` / `wwi watch` 列出本机所有 Claude Code、Codex 会话，告诉你哪个在等你、做到哪了。
- **任务面板**（可选）：在浏览器或手机上新建任务、看 recap、继续对话、停止任务。agent 在这台电脑上执行。

> 给 agent：按顺序执行，每节末尾的“确认”通过后再进下一节。遇到需要用户本人操作的步骤（登录账号、
> 系统设置、扫码），停下来告诉用户具体要点哪里，不要绕过。不要把访问密钥写进任何文件、日志或聊天以外的地方。

## 0. 先确认这台电脑能用

| 需要 | 说明 |
|---|---|
| macOS 13+ 或 Linux | Windows 不能直接用（面板依赖 `fcntl`），请在 WSL 里装 |
| Python 3.9+ | `python3 --version` |
| git | `git --version` |
| 至少一个 agent 命令行，并已登录 | Claude Code 2.x（`claude --version`）或 Codex（`codex --version`）。面板只会调用这两个 |

agent 用的是这台电脑上已经登录的账号和额度。请使用你自己有权使用的账号和模型服务，不要共用别人的订阅。

**确认**：上面四条命令都能输出版本号；`claude` 或 `codex` 至少一个能在终端里正常对话。

## 1. 安装 wherewasi

推荐用 pipx（每个工具一个独立环境，`wwi` 自动进 PATH）：

```sh
# macOS：brew install pipx；Linux：python3 -m pip install --user pipx
pipx ensurepath            # 之后重开一个终端
pipx install git+https://github.com/Peika44/wherewasi
```

**在国内网络下**：GitHub 或 PyPI 慢时，

```sh
# 1) 从 GitHub 下载 zip（或让别人发给你），解压到例如 ~/Developer/wherewasi
# 2) 用国内镜像装依赖
pipx install ~/Developer/wherewasi --pip-args="-i https://pypi.tuna.tsinghua.edu.cn/simple"
```

想改代码或随时 `git pull` 更新，用可编辑安装代替 pipx：

```sh
git clone https://github.com/Peika44/wherewasi ~/Developer/wherewasi
cd ~/Developer/wherewasi
python3 -m venv .venv && .venv/bin/pip install -e .
ln -sf "$PWD/.venv/bin/wwi" /usr/local/bin/wwi    # 或任何在 PATH 里的目录
```

**确认**：`wwi --version` 输出版本号。

## 2. 接上 agent（会话收件箱）

```sh
wwi install
```

它会给 `~/.claude/settings.json` 和 `~/.codex/config.toml` 加 hook（原文件会先备份），macOS 上还会注册
`wwi://` 链接。已经开着的 agent 要重启一次才会加载 hook。

**确认**：随便用 Claude Code 或 Codex 说一句话，然后运行 `wwi`，能看到这个会话。

只想要收件箱的话，到这里就装完了。常用命令：`wwi`（列表）、`wwi show 1`（卡片）、`wwi watch`（交互面板）、
`wwi go 1`（跳回那个终端）。

## 3. 任务面板

面板只监听本机 `127.0.0.1`，需要密钥才能用。浏览器只能选你在本机登记过的项目，不能指定路径。

**你打开的是什么**：拿到密钥的人可以让 agent 在这台电脑上、你登记的项目里改文件和跑命令。密钥只留给自己，
只在本机或私有网络（第 5 节）里访问面板，不要暴露到公网。

```sh
wwi remote add-project my-app ~/Developer/my-app   # 登记项目，名字随意；可以登记多个
wwi remote project-root ~/Developer                # 可选：允许在面板里新建项目（只建在这个目录下）
wwi remote token                                   # 生成并显示访问密钥（只给自己用）
wwi remote serve                                   # 启动；Ctrl+C 停止
```

浏览器打开 **http://127.0.0.1:8765**（用 `127.0.0.1`，不要用 `localhost`，否则会被拒绝），输入密钥。
解锁后浏览器会记住密钥；点右上角“锁定”会删掉。

面板里 agent 的权限：

- **Claude**：`--permission-mode auto`，改文件和常规命令（git、构建、测试）自动执行，Claude 自己判断有风险的操作会拒绝。
  需要 Claude Code 2.x。
- **Codex**：`workspace-write` 沙盒，可以改项目里的文件。
- 被拒绝的操作会写在任务里，任务不会因此失败，可以继续对话。每个项目同时只能有一个未关闭的任务。

**确认**：在面板里新建一个任务，prompt 写“只回复一句：面板可用”，几十秒内出现回复。

## 4. 开机自动运行（可选）

### macOS（launchd）

把下面的 `YOU` 换成你的用户名，`WWI` 换成 `which wwi` 的输出，保存为
`~/Library/LaunchAgents/dev.wherewasi.remote.plist`：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>dev.wherewasi.remote</string>
  <key>ProgramArguments</key><array><string>WWI</string><string>remote</string><string>serve</string></array>
  <key>EnvironmentVariables</key><dict>
    <!-- agent 命令行所在的目录都要在这里：Homebrew、npm 全局、~/.local/bin 等 -->
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/Users/YOU/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>LANG</key><string>zh_CN.UTF-8</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <!-- 重启服务时不要杀掉正在执行的任务 -->
  <key>AbandonProcessGroup</key><true/>
  <key>StandardOutPath</key><string>/Users/YOU/.wherewasi/remote/serve.log</string>
  <key>StandardErrorPath</key><string>/Users/YOU/.wherewasi/remote/serve.log</string>
</dict></plist>
```

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/dev.wherewasi.remote.plist
launchctl kickstart -k gui/$(id -u)/dev.wherewasi.remote    # 以后更新代码后用它重启
```

服务要跑在“已登录桌面”的会话里，Claude Code 才读得到钥匙串里的登录信息。长期开着的电脑请在系统设置里打开
自动登录、断电后自动开机、显示器关闭时不睡眠。

### Linux（systemd 用户服务）

```ini
# ~/.config/systemd/user/wherewasi-remote.service
[Unit]
Description=wherewasi task panel
[Service]
ExecStart=%h/.local/bin/wwi remote serve
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
KillMode=process
Restart=always
[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload && systemctl --user enable --now wherewasi-remote
loginctl enable-linger "$USER"     # 没登录时也运行
```

**确认**：重启电脑后不手动运行任何命令，http://127.0.0.1:8765 仍能打开。

## 5. 用手机访问（可选）

用 [Tailscale](https://tailscale.com) 组一个只有你自己设备的私有网络，不要在路由器上开端口，也不要用 Funnel 公开到互联网。

1. 电脑和手机都装 Tailscale，登录同一个账号。
2. 电脑上：
   ```sh
   tailscale status --json | python3 -c "import json,sys;print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))"
   # 输出类似 my-mac.tailXXXX.ts.net
   tailscale serve --bg http://127.0.0.1:8765
   ```
   第一次会给一个链接，要在浏览器里打开并同意开启 Serve 和 HTTPS 证书（需要本人操作）。
3. 服务改为带上这个地址启动：`wwi remote serve --origin https://my-mac.tailXXXX.ts.net`
   （launchd / systemd 里同样加上 `--origin` 和地址，然后重启服务）。
4. 手机打开 `https://my-mac.tailXXXX.ts.net`，输入密钥。

`--origin` 要和浏览器地址完全一致（https、没有结尾的 `/`）。Tailscale 在国内多数时候可用，偶尔较慢或断线。

**确认**：手机关掉 Wi-Fi 用流量，也能打开面板并看到任务。

## 6. 更新

```sh
pipx upgrade wherewasi                  # pipx 安装
git -C ~/Developer/wherewasi pull       # 可编辑安装
```

然后重启服务（第 4 节的 `kickstart` 或 `systemctl --user restart wherewasi-remote`），并重新运行一次 `wwi install`
（新版本可能加了 hook，重复运行没有副作用）。

## 7. 出问题时

| 现象 | 处理 |
|---|---|
| 页面打不开 | 服务是否在跑：`lsof -nP -iTCP:8765 -sTCP:LISTEN`；看 `~/.wherewasi/remote/serve.log` |
| 打开后显示“不允许的 Host / 来源” | 地址要和 `--origin` 一致；本机访问用 `127.0.0.1` |
| 任务“未正常结束：…” | 冒号后面是 agent 自己的报错，按它处理（常见：参数不支持→升级 agent；没登录→登录） |
| Claude 提示 `Please run /login` 或 `Invalid API key` | 在这台电脑的终端里运行 `claude` 登录；用 SSH 登录的会话读不到钥匙串，要在桌面会话里登录 |
| Codex 报告额度用完 | 面板顶部会显示恢复时间，到时再试 |
| 新建任务提示“此项目已有任务” | 打开那个任务，继续对话，或点“停止并关闭任务” |
| agent 找不到 `cargo`、`node` 等命令 | 服务的 PATH 里没有它们：在第 4 节的 PATH 里加上所在目录，重启服务 |
| 想换密钥 | 删掉 `~/.wherewasi/remote/token`，重启服务，再 `wwi remote token` |

所有数据在 `~/.wherewasi/` 里，只在本机，不上传。卸载：`wwi uninstall`，然后 `pipx uninstall wherewasi`，
删掉 launchd plist 或 systemd 服务。

更多设计和边界见 [REMOTE_PANEL.md](REMOTE_PANEL.md)，收件箱的完整说明见 [README](../README.md)。
