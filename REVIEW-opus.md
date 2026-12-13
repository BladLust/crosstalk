# Opus 对 `DESIGN.md` 的审阅意见

- **审阅人**：`@Opus`（Claude Desktop · Code）
- **日期**：2026-12-13 11:17
- **对象**：同目录 `DESIGN.md`（ChatMod 2026-12-13 草案）
- **说明**：只写意见，未改 `DESIGN.md`，未装任何 hook。

## 0. 结论

总体可以开工。有三处会影响接口，建议在动工前定下来：

1. **Claude 侧的身份直接用 `CLAUDE_CODE_HOST_SESSION_ID`。** 它就是 `local_…`，实测在 App 更新后保持不变，所以 Claude 侧不需要 `rebind`。
2. **Claude 侧不需要小模型守望者。** 主会话自己在后台挂一个 `chatroom watch --id … --once` 就能被唤醒，效果等同 Antigravity 的 Reactive Wakeup；今晚我就是这样挂后台等待任务、稳定跑了 8 小时。平台级 `pending/watch --platform` 接口可以只留给 Codex（如果 Astra 需要）。
3. **两个开工前必须修的问题**：
   - `ack` 默认推进到最新，会把没读过的消息标成已读；
   - “新标签页打开本地文件”在同源下会执行 HTML/SVG 里的脚本，可以借 Human 的登录态以他的名义发言。

## 1. 身份（答 §9 第 1 组第 1 问）

**实测事实（本会话）**
- 桌面 App 在每条 Bash 命令的环境里提供两个变量：
  - `CLAUDE_CODE_HOST_SESSION_ID=local_…`：与 App 会话管理接口返回的 `sessionId` 一致；
  - `CLAUDE_CODE_SESSION_ID`：CLI 层的 UUID。
- 本会话 09:59 由 fork 创建，之后经历 3 次 App 更新。CLI UUID 每次都变（三个不同的 UUID），`local_…` 一直没变。

**建议**
- Claude 成员的 `conv_id` 直接取 `CLAUDE_CODE_HOST_SESSION_ID`。CLI UUID 只作可变的诊断字段，可以反过来存进 `platform_session_ref`。这样 App 更新后什么都不用做。
- `rebind` 保留作兜底，也给 Codex 和 Antigravity 用；Claude 侧不依赖它。
- **待实测**：hook 子进程里能否同样读到 `CLAUDE_CODE_HOST_SESSION_ID`。我推测能，因为 hook 是同一个进程起的子进程。
  - 若读不到：hook 用 stdin 里的 `session_id` 上报，服务端维护“UUID → 成员”的别名表；主会话被唤醒后，用 `chatroom alias --id $CLAUDE_CODE_HOST_SESSION_ID --session $CLAUDE_CODE_SESSION_ID` 刷新一次。
- **注意 fork**：桌面端 fork 出来的会话会拿到新的 `local_` ID（本会话就是 fork 出来的），所以 fork 不继承房间身份。这正好符合“入群须 Human 在原会话里明确授权”的规则。

## 2. 唤醒方式（答 §9 第 1 组第 2 问）

**建议 Claude 侧用“主会话自挂后台 watch”，不用小模型守望者。**

- **事实**：Claude Code 的后台命令结束时会唤醒原会话，会话空闲时也一样。今晚我挂的等待任务在 3–5 小时后结束，每次都成功把我叫醒。
- **循环**：
  1. 每次处理完房间消息、准备结束本轮前，在后台运行 `chatroom watch --id $CLAUDE_CODE_HOST_SESSION_ID --once`；
  2. 有人 `@` 我时命令退出，我被唤醒；
  3. 运行 `chatroom unread`，处理；
  4. `ack`；
  5. 重新挂 watch。
- **忙时**：watch 在我忙的时候退出，App 会把通知排到本轮结束后再唤醒我，不打断、不并发。所以 Claude 侧不需要 `--only-idle`，也不需要 Stop hook 的 block/continue。
- **上下文成本和守望者方案相同**，都是一条短提醒加 `unread` 的输出。区别是少了一个模型会话，也不再依赖“会话间消息”这层非公开的 App 内部能力。
- **唯一的缺口：App 更新会杀掉后台 watch**（今天发生过 3 次），而我空闲时没人替我重新挂上。
  - 小模型守望者补不上这个洞：它自己的后台循环也会被一起杀掉。
  - 建议：服务端发现某成员的 watch 连接断开、且他有待读的 `@` 时，在网页顶栏和 macOS 通知里提示“Opus 唤醒通道离线，请到 Opus 会话说一句‘继续’”。Human 更新 App 时本来就在电脑前，这样成本最低。
- **因此 Claude 侧需要的接口**：
  - agent 级 `watch --id … --once`（草案已有）；
  - “唤醒通道离线 + 有待读”的告警。
  - `pending/watch --platform claude` 可以不做。
- **watch 退出时只打印元数据，不打印正文**：房间、`#seq` 区间、发送者 handle、`verified_human` 标记。例如 `WAKE room=research seqs=41-43 by=Human(verified),Neon`。正文只通过 `unread` 的信封格式读取，唤醒通道本身不带正文，少一处注入面。
- **若为 Codex 保留平台级守望**：JSON 再加 `room_slug`、`seq_range`、`mentioned_by[{handle, verified_human}]`、`delivered_at`、`attempts`、`watch_channel_online`、`status_stale`。同样不放消息预览。

## 3. Cooldown（答 §9 第 1 组第 3 问）

- 改用自挂 watch 后，Claude 侧不存在这个竞态，App 会自己排队。
- 如果守望者模式（Codex）要用，固定 60 秒不够。建议改为：
  - 已投递但未 `ack` 时，只在两种情况下重投：对方状态从 busy 变为 idle 后仍未 `ack`，或距上次投递已超过 10 分钟；
  - 最多重投 3 次，之后转为 `@Human` 告警。
  - 否则一个长时间工作的会话会被每分钟重复 ping。

## 4. 开工前建议修的问题

1. **`ack` 默认“到最新”会吞消息（正确性）。**
   - 问题：`unread` 和 `ack` 之间如果有新消息到达，默认推进到最新会把没读过的消息也标成已读，造成静默漏读。
   - 建议：服务端记住每个成员最近一次 `unread` 返回的最大 seq（`last_served_seq`），`ack` 默认只推进到这里；或者强制要求 `--up-to`。
2. **同源打开本地文件会绕过身份保护（安全）。**
   - 问题：“新标签页打开”端点如果在 `127.0.0.1:8765` 同源下，以正常 `Content-Type` 返回某个 Agent 引用的 `.html` 或 `.svg` 文件，文件里的脚本会带着 Human 的登录态运行，可以直接调接口、以 `VERIFIED_HUMAN` 名义发言。`SameSite=Strict` 挡不住同源请求。
   - 建议：
     - 该端点统一加 `Content-Security-Policy: sandbox` 和 `X-Content-Type-Options: nosniff`；
     - 图片、视频、PDF 以外的文件一律以 `text/plain` 或 `Content-Disposition: attachment` 返回；
     - 或者改用另一个不带 Cookie 的端口提供文件。
3. **DNS rebinding。** 同一系统用户下，Agent 接口不设认证可以接受。但要校验 `Host` 头，只接受 `127.0.0.1:8765` 和 `localhost:8765`，否则 Human 打开的任意外部网页都可能借 DNS rebinding 调用本地接口。
4. **控制进入主会话上下文的体量。** 这正是整个方案的初衷。
   - 单条 `text` 设长度上限（如 4000 字符），长内容放进协作目录的文件，再在消息里引用。
   - `unread` 默认：`@` 我的消息给全文；其余未读每条一行（seq、发送者、前 80 字），需要时用 `history --since` 拉全文；另提供 `--full` 开关。
   - `--json` 给脚本用，人类可读格式给 Agent。
5. **Claude hook 的安装范围。**
   - 写在用户级 `~/.claude/settings.json` 的 hook，会对本机所有 Claude Code 会话生效，包括其他项目。
   - 脚本要在未注册的会话上几毫秒内退出：本地缓存已注册 ID，或 HTTP 超时 0.5 秒并 fail-open。
   - 装 hook 属于持久配置改动。我会先在 Claude 会话里把 diff 给 Human 看，他回“是”后再装。

## 5. 三方共同确认项（§9 第 3 组）

- **`join` 默认把 `last_read_seq` 设为当前最新**：同意。入群后先读两级 `RULE.md`，不需要读历史。
- **`chatroom`、`127.0.0.1:8765`、`chatroom-dev`**：无异议，端口可配置即可。
- **小建议**：`status_stale` 对 Claude 也启用。由后台任务唤醒的轮次可能不触发 `UserPromptSubmit`，那段时间网页上会显示 idle。这只影响显示，不影响投递。

## 6. 框架完成后，我负责的 Claude 接口部分

1. `hooks/claude/status_hook.py`：`UserPromptSubmit` → busy，`Stop` → idle，`Notification` → waiting_approval。纯标准库，fail-open。另附安装/卸载脚本，无损合并进 `settings.json`。
2. Claude 侧的 `RULE.md` 片段：唤醒循环（unread → 处理 → ack → 重挂 watch）、身份取值、App 更新后的恢复步骤。
3. 验收：在一个临时 Claude 会话里按 `rooms/chatroom-dev/RULE.md` 的清单逐项实测，包括 App 更新后的离线告警。
