# 额度用完 → 恢复时提醒

## 目标
Claude 额度用完时，agent 停在那里，用户不知道什么时候能继续，往往要等很久才想起来。
用户原话："额度用完 → 恢复时提醒"：撞到上限时标出来，恢复时推送"可以继续了"，可选自动继续。

## 范围
1. Claude Code 检测：注册 `StopFailure` hook（install 加、uninstall 删）。`error` 为 `rate_limit` 时，
   读 transcript 里最后一条 `isApiErrorMessage` / `error: "rate_limit"` 的消息，取 `quotaLimits.rateLimitType`
   和 `quotaLimits.resetsAt`（epoch 秒）；取不到就解析显示文字 "resets 3:45pm (America/Los_Angeles)"、
   "resets Mon 12:00am"、"resets Apr 26 7:30pm"（只有时刻的算今天，已过就算明天）。
2. Codex：本机有真实记录，但无法确认 notify / lifecycle hook 会在额度报错的回合触发，写进 README Known gaps。
3. 新状态 `limited`：ls / watch 显示 LIMITED + "resets 5:40pm · 2h13m"，灰蓝色，排在 YOUR TURN 之后；
   卡片写明额度类型。多个会话同时受限时只推一条汇总。
4. 恢复提醒：detached 等待进程等到 resetsAt 推送"Claude 额度恢复了：oura、stock_tracking 可以继续"
   （中文卡片中文、英文卡片英文）。每 20 分钟用 `claude -p "ok" --model haiku`（WWI_INTERNAL=1，在状态目录下）
   探测，成功就提前推送并结束。等待记录写进 state 文件（pending_wakes），wwi 任何命令运行时检查：
   到期但进程不在的补发。配置 `limit_probe`（默认 true）。
5. 自动继续（`limit_auto_continue`，默认 false）：会话在 tmux pane 里时，恢复后先 capture-pane，
   确认停在额度提示或空输入框才 send-keys "continue" + 回车；是菜单或其他内容就只推送。
   每次自动继续写 events 日志，并推送"已自动继续 oura"。

## 不做
- Codex 的额度检测（见上，写进 Known gaps）。
- 非额度类的 StopFailure（登录过期、服务器错误等）。
- 额度恢复前的其他交互（比如在 watch 里手动触发探测）。

## 验收标准
- [ ] `wwi install` 注册 StopFailure hook，`wwi uninstall` 删掉；hook stdout 为空、退出码 0。
- [ ] 从真实 transcript 样本（去隐私）中解析出类型和恢复时间；有 quotaLimits 时优先用它。
- [ ] 文字解析：仅时刻（含时区、跨天）、星期+时刻、月日+时刻（含逗号和年份）、整点无分钟的格式都正确。
- [ ] 会话状态变为 limited；ls 显示 LIMITED 和 "resets … · 倒计时"，排在 YOUR TURN 后、RUNNING 前；watch 同样显示；卡片写明额度类型。
- [ ] 多个会话受限只推一条汇总推送。
- [ ] 等待进程到 resetsAt 推送恢复提醒，语言跟随卡片；受限会话变回 YOUR TURN。
- [ ] 探测成功提前推送并结束；`limit_probe: false` 时不探测；探测命令带 WWI_INTERNAL=1、在状态目录下运行。
- [ ] pending_wakes 里到期但进程已不在的记录，在任意 wwi 命令运行时补发，且只发一次。
- [ ] 自动继续：默认关闭；开启后只在 pane 停在额度提示/空输入框时发送；菜单、已输入文字、pane 不在时不发；写 events 日志并推送。
- [ ] 测试全部 mock，不调用真的 claude。
- [ ] README：新功能说明、配置项、Codex 的 Known gap。

## 风险
- `quotaLimits` 字段只在 Claude Code 2.1.337 程序里看到，本机唯一的真实额度记录（2.1.221）只有显示文字。
- 显示文字格式随版本变化（"session limit" → "5-hour limit"）。
- 探测会消耗一点额度；Opus/Sonnet 单独的额度用 haiku 探测会误判，需要按类型选模型。
- 自动继续往终端里打字，判断屏幕状态出错会把 "continue" 打进别的地方。
- 等待进程可能存活数天（weekly 额度）。
