# 私人任务工作台（本机验证版）

手机 / MacBook 用浏览器查看卡片，执行发生在运行服务的电脑上。一个 block 对应一个任务。
可在预先登记的项目内创建 Claude Code / Codex 任务，读 recap 和已保存回复、继续发送 prompt、停止任务。
已有 hook 会话保持只读；不能向任意终端敲字，也不会将 prompt 当作 shell 命令执行。

## 先体验，不调用模型

在仓库目录运行：

```sh
python3 tools/preview_remote.py
```

打开 `http://127.0.0.1:8766`，输入临时演示密钥 `local-preview-only`。
使用临时项目和模拟 agent；退出后临时数据清除，不更改真实项目或真实会话。
可以体验创建 → 等待 → recap → 追加输入 → 停止。用 Ctrl+C 结束演示服务。

## 启动真实本机服务

先在本机安装、登录需要的 agent，并确认项目已经受信任。服务沿用启动它的用户环境与 PATH。
从仓库运行以下命令，或安装后将 `python3 -m wherewasi` 替换为 `wwi`：

```sh
python3 -m wherewasi remote add-project wherewasi "$PWD"
python3 -m wherewasi remote token
python3 -m wherewasi remote serve
```

打开 `http://127.0.0.1:8765`，填入第二条命令输出的密钥。不要把真实密钥放入 URL 或分享给他人。
只有创建任务 / 发送 prompt 后才会调用真实 agent，可能产生模型费用和项目修改。
`add-project` 只能在本机执行，浏览器只能选择登记好的项目 ID。
也可以允许面板新建项目：在本机运行 `wwi remote project-root ~/Developer`（`--off` 关闭）。之后新建任务时可点「＋ 新建项目」，
只填项目名（字母、数字、`-`、`_`），服务在该目录下新建空目录、`git init` 并登记。浏览器不能指定路径，也看不到这个目录的路径；
同名目录已存在时拒绝，不会把已有文件夹登记进来。根目录不能是 `/` 或家目录。
同一项目同一时间保留一个未关闭任务；任务返回回复后仍保留项目占用，继续它或先停止再创建。

服务默认只监听 `127.0.0.1`，没有公开绑定选项。
密钥保存在 `~/.wherewasi/remote/token`，数据库和锁位于同一私有目录。
解锁后密钥保存在该设备浏览器的 localStorage（仅限本站来源），下次直接进入；服务端返回 401（密钥更换）时自动删除，点「锁定」也会删除。没有第三方脚本、字体、CDN 或遥测。
退出服务不会主动终止已经启动的独立监督进程；重新打开服务后可继续查看和停止。
电脑休眠 / 重启会影响进程，本版本没有安装开机自启。

## 卡片含义

- **需要你处理**：使用与本地界面相同的保守待办识别，只展示明确动作或选择。
- **有新回复**：本轮返回了回复，不等于整个任务完成。
- **等待启动 / 进行中**：已接受请求 / 监督进程正在执行。不会保留上一轮的待办冒充本轮状态。
- **执行异常**：CLI 不可用、登录或权限失败等，需要本机检查。
- **需要本机检查**：执行中断，无法确认结果；不会自动重放 prompt。
- **已停止**：停止并关闭任务。停止不回滚 agent 已经做出的文件修改。

详情分开显示 recap、明确待办、已保存回复和最近发送状态。
不引入摘要模型。普通回复的 recap 是启发式节选，不保证语义压缩。
回复沿用 3000 字符的开头 / 结尾保留方式；不是完整 transcript 或终端流。
prompt 排队期间持久化（最多 6000 字符），结束后清空队列中的 prompt；任务标题保留短节选。
关闭的任务和操作记录目前保留在本机数据库，没有自动清理策略。

## 执行与权限

Codex 使用 `exec --json` / `exec resume`，明确使用 `workspace-write` sandbox。
Claude 使用 `-p --output-format stream-json --verbose --permission-mode auto` / `--resume`（需要 Claude Code 2.x）：文件修改和常规命令
（git、构建、测试）自动放行，Claude 自带的检查判断有风险的操作仍会拒绝；被拒绝的操作写在任务里，不算本轮失败，可以继续对话。

新建任务时，Agent 下方显示它上次报告的用量：Codex 读取本机会话记录里的 5 小时与本周额度百分比；Claude 只在运行时报告
（状态、窗口重置时间，有百分比时也显示），面板保存最近一次。都是“上次已知”，注明是多久前的数据，不是实时读数。
Agent 异常退出时，任务错误会附上它 stderr 的结尾，方便判断原因。
此处命令参数按本机 CLI 帮助核对；其他 CLI 版本可能不支持相同选项。
没有开启 bypass / dangerously-skip-permissions。Claude 的已有工具授权仍遵循 CLI 自身设置。
非交互模式下权限请求可能被拒绝或停住；第一版没有远程批准权限按钮，必要时停止并在本机处理。

每条 prompt 前会加一段固定说明，告诉 agent 它运行在哪台电脑（主机名和 Tailscale IPv4）上、命令直接在本机执行，
避免它照项目里“在笔记本上改、到 mini 上构建”的说明去 ssh 自己。
prompt 经标准输入传给固定的 agent 命令；无 shell=True、send-keys 或命令退出后落到 shell 的输入通道。
SQLite 事务防止重复接受；同一 requestId + 相同内容返回原结果，不同内容会拒绝。
前端网络结果未知时，重试同一内容使用原编号；不要把“已保存”误认为“agent 已执行”。
任务锁和项目锁随子进程继承；异常遗留进程仍持有锁时，不会启动另一个写入同项目的 worker。
不承诺崩溃情况下的 exactly-once 执行：崩溃中的操作标记为不确定，不自动重发。

本机确认异常任务 / 遗留进程已经结束后，可关闭该任务：

```sh
python3 -m wherewasi remote close-task TASK_ID
```

TASK_ID 可从已认证的 `/api/snapshot` 的 tasks.id 获取。仍有进程持锁时命令会拒绝。
此命令不杀未知 PID、不按 PID 猜测进程归属。

## 将来接入 Mac mini

本次按用户要求只做本机验证，没有连接 mini、配置 Tailscale 或发布公网服务。
在 mini 上安装项目并登记允许使用的项目目录后，可通过已登录的私人 tailnet 提供 HTTPS：

```sh
wwi remote serve --origin https://YOUR-MINI.YOUR-TAILNET.ts.net
# 另一个终端；先确认此机器没有需要保留的 Serve 配置
 tailscale serve --bg http://127.0.0.1:8765
```

`--origin` 必须与浏览器访问的 HTTPS 来源完全一致，无末尾斜杠；服务校验 Host / Origin，并要求 Bearer 密钥。
手机和 MacBook 需要在同一授权 tailnet。使用 Serve，不启用公网 Funnel。
配置方法参见 [Tailscale Serve 文档](https://tailscale.com/docs/reference/tailscale-cli/serve)。
此部分是待部署说明，尚未在 mini 或真实手机上测试。

## 验证范围

- unittest 覆盖：同项目互斥、重复请求、过期版本拒绝、追加输入清旧回复、权限错误解析、真实模拟子进程停止、崩溃不重放、项目进程锁、本机异常关闭、HTTP 鉴权 / 来源 / Host 检查。
- 独立监督进程测试：启动器已退出，使用测试专用假 codex 可执行文件完成任务并保存结果。没有调用真实模型。
- Chrome 实际操作：解锁、新建 Codex 模拟任务、显示 recap 和原回复、追加 prompt、停止任务；检查 390 CSS px 宽度详情布局。
- 原生应用重新构建并实际打开一条真实会话的详情，确认详情显示回复里的完整后续步骤。
- 未验证：真实 Claude / Codex 模型调用、真实 CLI 恢复执行、手机 Safari、mini、Tailscale、断电、终端跳转或推送。
- 现有 hook 通知设置保持不变；远程任务队列本身不额外触发通知，因此不会引入重复提醒。现有 agent hook 如启用，仍按原有规则通知。
