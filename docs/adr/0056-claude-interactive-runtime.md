# ADR-0056：Claude Code 改用交互模式运行

- 状态：部分修订
- 日期：2026-11-04
- 修订（2026-12-03）：去掉 `-p` 派发路径、App「交互模式」开关与 `interactive` 选项，Claude 派发在所有平台只走交互模式；`claude -p /usage` 额度查询不是派发，保持不变。
- 修订（2026-12-08）：从摘要恢复框改为与冷恢复框一致按 `Esc` 原样恢复并记入 `warnings`（Claude Code 2.1.316–2.1.337 已核实 `Esc` 等同 dismiss），同步 `yetone/magpie`（MIT，commits `6d80765ef`、`180ef1abb`、`34eb9db4d`、`85cdca969`、`e07ea01f3`、`7a7a01a0c`）的交互终端兼容加固；同日支持运行中受控实时引导（Live Steer，见 [ADR-0143](0143-layer2-controlled-collab-and-queue.md) 第 4 节）：仅在无待答原生弹框且无未受控画面菜单时，经 bracketed paste + 回车投递并用 transcript 确认。
- 修订（2026-12-26）：运行中出现已确认的非权限弹窗「LSP plugin recommendation」（Claude Code 2.1.358 在写入 `.py` 等文件且 PATH 存在语言服务、对应 LSP 插件未安装时于底部弹出，不自行消失）时，仅在严格匹配底部弹窗区域的标题、提问行、四个固定选项与 `enter to confirm · esc to cancel` 页脚且焦点不在输入框时按 `Esc` 关掉并记入 `warnings`（不安装插件、不改 Claude 配置）；其余未识别弹窗仍停下并报中性文案（不再一口咬定为权限框），同时把屏幕摘录写入 `warnings`；无对应 hook 的弹窗超时由 1 秒调整为 5 秒（`UNHANDLED_DIALOG_TIMEOUT`），避免真实权限框在 hook 冷启动慢时被误杀（实测 2.1.358 在拉起 `PermissionRequest` hook 约 0.42 秒后即画出权限框）；同步 `yetone/magpie`（MIT，commit `540eb47d`）的 NFC 与不可见字符归一化用于输入框回显和 live steer transcript 匹配（发给 Claude Code 的原文不变），并确认 `8a2dce81`（中文输入框词中换行）因本实现已去空白比对且 `has_paste_badge` 兼容跨行而无同类问题。
- 后台任务判定改用 `Stop.background_tasks` 并加等待提醒，派发说明改用户口吻，由 [ADR-0114](0114-tui-runtime-like-a-user.md) 修订。
- 启动信任与外部导入确认修订见 [ADR-0078](0078-startup-confirmations.md)。
- Windows 交互运行的修订见 [ADR-0086](0086-windows-claude-interactive.md)。
- 受限工具与隔离会议席位走 `-p` 的条款由 [ADR-0136](0136-agy-interactive-only-and-prompt-isolation.md) 取消：受限工具不复存在，隔离席位照常按交互开关运行。
- 修订 [ADR-0019](0019-no-running-messages.md)：Claude 不再只有一次性 print 调用；交互模式会让会话出现在 Claude Code 自带的历史与 `/resume` 列表里。
- 运行中的原生弹框由 boss 代答，见 [ADR-0057](0057-boss-answers-native-prompts.md)。
- 非 TUI 路径宿主变量剥离与具名账号目录隔离由 [ADR-0108](0108-multi-account-isolation.md) 修订：`-p` 路径同样剥离 Claude 宿主会话变量；具名账号通过 `CLAUDE_CONFIG_DIR` 将配置、历史与 transcript 隔离在账号目录内。
- 「Anthropic 对第三方入口名改走额外用量」的判断与 2026-11 的公开实测不符（自定义入口名反而不计 `sdk-*` 倍率），更正见 [ADR-0111](0111-self-drawn-conversation-view.md)；交互运行方式与不改入口名的做法不变。

## 背景

Claude Adapter 现在用 `claude --print` 加 stream-json 运行，原生会话的入口记为 `sdk-cli`。社区实测（anthropics/claude-code#97074）显示，同样的工作在订阅下用 `-p` 消耗的额度约是交互模式（入口 `cli`）的 1.6–2.9 倍。magpie 在 43966a53f 把 Claude 调用从 `-p` 改为驱动交互 TUI，并刻意清掉 `CLAUDE_CODE_ENTRYPOINT`；Anthropic 对第三方入口名改走额外用量，所以给入口改名不是办法。

PTY 驱动交互 Claude Code 的 spike 已跑通：bracketed paste 投递任务，transcript 的 `turn_duration` 行判定回合结束，`--session-id`／`--resume` 续接；权限框和提问框通过 `--settings` 注入的 hooks 结构化应答，不用读屏按键。读屏只在启动阶段需要。用 hooks 应答弹框，没有找到社区先例。

## 决定

- **只走交互模式**。Claude 的派发（私聊、会议席位、各平台，Windows 见 [ADR-0086](0086-windows-claude-interactive.md)）一律走交互模式，没有 `-p` 派发路径，也没有开关或 `interactive` 选项。订阅登录和 API key 一样走交互模式；长期 token 不传给子代理（[ADR-0058](0058-claude-stored-login.md)）。数据根 `settings.json` 里旧版留下的 `claude_interactive` 键与其他未知键一样被忽略；旧会议席位记录里保存的 `interactive` 选项在续接时丢弃，与 ADR-0136 对 agy 已退役选项的处理相同。`claude -p /usage` 只用来查额度，不是派发。
- **形状**。Claude Adapter 的 Provider argv 换成 AgentNave 自带的 helper，由 helper 在同一 supervisor 进程组里建 PTY、启动 `claude`；进程所有权、取消和清理与现在相同。helper 就是 Provider 进程：它把 transcript 和 hooks 归一成事件写到 stdout，由 Claude Adapter 解析；hooks 与 helper 之间的通道是 helper 私有的，只在该调用自己的临时目录里。核心看到的仍是一个 Provider 进程和一串事件。一次调用一个进程，回合结束即退出，不保活。模型、档位、权限档位的映射与 `-p` 相同；hooks 设置文件属于协议必需参数，与用户自己的 hooks 合并生效。
- **按文本投递**。任务原文和本轮附注用整段 bracketed paste 投递，不拆成按键加粘贴，也不放进系统提示。粘贴前清理控制字符和会提前结束粘贴的转义序列。任务以 `/` 开头时加可见的 `[AgentNave]` 行，避免裁剪空白后露出命令。以 `!`、`#`、`&` 开头或整段为退出词（含被零宽字符遮挡时）加前导换行防护，不被当作斜杠命令、Bash 模式、记忆写入或退出指令，正文中的零宽连接符保持不变。运行中实时引导（busy 态）因 Claude Code 会裁剪排队消息前导空白，上述触发前缀改用 `[user message]\n` 防护（参考 `yetone/magpie`，MIT）。
- **环境**。AgentNave 不设置 `CLAUDE_CODE_ENTRYPOINT`。服务现在已对所有路径清掉宿主会话 ID `CLAUDE_CODE_SESSION_ID`；交互路径另由 helper 在启动 `claude` 前清掉宿主带下来的其余 Claude 变量（`CLAUDECODE`、`CLAUDE_CODE_ENTRYPOINT`、`CLAUDE_CODE_CHILD_SESSION` 等具名清单）：继承 `CLAUDE_CODE_CHILD_SESSION` 会关掉 transcript，属于协议必需。服务的进程环境不变。不使用 `CLAUDE_CODE_SKIP_PROMPT_HISTORY`，它会同时关掉 transcript 和续接。
- **启动阶段**。粘贴前必须先排除已知启动屏，就绪判定不能只看提示符：
  - 首次引导（文字风格、安全须知、终端设置）：按默认走完。文字风格和安全须知回车，终端设置按 Esc 跳过，不改用户的终端；同一屏应答三次仍在，报 BLOCKED。
  - 文件夹信任框：自动选「信任」。选项默认停在「No, exit」，先移到「Yes」并等画面稳定再回车，盲按回车会退出。回执 `warnings` 注明已信任的目录。
  - API key 确认框：环境里的 `ANTHROPIC_API_KEY` 第一次出现时，Claude Code 问是否使用它，选「Yes」。选项默认停在「No (recommended)」，同样先移到「Yes」等画面稳定再回车。Claude 会把这个 key 的末 20 位记进用户配置的已批准列表；`-p` 本来不问、直接用它。回执 `warnings` 注明。
  - 权限档位的确认框（完全放开档的免责框、自动档的启用确认）：用户在 App 选档位就是同意；helper 在自己的 `--settings` 里写 `skipDangerousModePermissionPrompt`、`skipAutoPermissionPrompt`，属于协议必需参数，不写用户配置。仍然出现就报 BLOCKED。
  - 项目 `.mcp.json` 的新服务确认框：`-p` 在已信任的目录里直接启动这些服务；helper 在自己的 `--settings` 里写 `enableAllProjectMcpServers`，不弹框，也不写用户配置。
  - 冷恢复额度框（「Resume this conversation? … will use about N% of your 5-hour usage limit」）：调用方传了 `session_id` 就是要续接，按 Esc 原样恢复，回执 `warnings` 写明闲置时长、token 数和额度百分比。
  - 从摘要恢复框：按 Esc 原样恢复完整会话，不压缩、不写用户配置，回执 `warnings` 注明，与冷恢复框一致。Claude Code 2.1.316–2.1.337 已核实 Esc 等同 dismiss（含 2.1.332 新文案 `Resuming from a summary uses less.`）；Esc 后仍停留则最多重试 3 次，仍停留才报 BLOCKED。
  - 登录或不认识的屏：报 BLOCKED，不按键。
  - 投递顺序：确认弹框已消失、输入框为空后粘贴；确认粘贴在输入框里后回车；回车后用 transcript 核对 user 行。
- **运行阶段不按权限框键，仅关闭已确认的非权限弹窗，受控开放实时引导**。权限框和提问框仍只经 hooks 应答（ADR-0057），绝不自动按键；仅当底部弹窗区域严格匹配已确认的非权限弹窗（目前为 `LSP plugin recommendation` 的标题、提问行、四项固定选项及 `enter to confirm · esc to cancel` 页脚，排除正文、输入框和权限框预览引用）且稳定后，按 `Esc` 关闭并在 `warnings` 注明，不安装插件、不修改 Claude 配置（重试 3 次仍在则带屏幕摘录报 BLOCKED）。其余画面弹框在 `UNHANDLED_DIALOG_TIMEOUT`（5 秒）内未收到对应 hook 请求时，按通道/未知弹窗报 BLOCKED 并将屏幕摘录记入 `warnings`。启动阶段、首条 prompt 未在 transcript 确认前、hook 待答期间、画面存在菜单（`dialog_open`）或回合已结束时，绝不向终端写入实时引导，立即回 `agentnave_steer_ack(status="rejected")`。仅在活跃回合且无任何弹框时，helper 接收服务端经 stdin 发来的 `agentnave_steer`，清理后 bracketed paste + 回车投递，按规范化正文（NFC 组合并去除不可见格式/变体选择符与空白差异，参考 `yetone/magpie` MIT `540eb47d`）匹配输入框回显及 transcript 中的 `queue-operation(operation="enqueue")`（过滤系统 `<task-notification>` 入队）或后台等待／末刻空闲边界上的 `user` 子回合行后发出 `agentnave_steer_ack(status="accepted")`。字节一旦写入 PTY 不再伪造 `rejected`；纯文本／思考期入队的引导在首次 `Stop` + `turn_duration` 时由 helper 挂起结束判定，待 `dequeue` 触发的后续子回合完成后再结束。与 Codex 的 `expectedTurnId` 不同，Claude TUI 无原子轮次号校验：若实时引导恰在回合末尾回到空闲提示符的极短窗口内落入 PTY，Claude 会直接写入 `user` 行并在同一调用内作为后续子回合执行，不重复投递也不静默丢失。
- **需要用户操作的工具**。提问框和计划确认（`AskUserQuestion`、`ExitPlanMode`）按 Claude Code 文档的做法，由 PreToolUse hook 以「允许加原样带回的输入」应答，交给 boss（ADR-0057）；批准计划后 Claude 回到派发时的权限档位。MCP elicitation 表单由 Elicitation hook 直接取消，与 `-p` 的结果相同。
- **终态**。回合结束取 transcript 最终回答；`StopFailure` 的 `error`（认证、限流、服务端错误等）映射到现有失败类别；进程意外退出按失败处理。探测或启动失败报 BLOCKED，没有 `-p` 退路。
- **后台任务**。回合要等本回合发起的后台调用都收到完成通知才算结束，与 `-p` 一致；Claude 自行转入后台的 Agent 调用（工具结果标为异步启动）同样要等。Claude 的 Bash 工具给每条命令单开进程组，helper 运行期间记下这些进程组，收尾时与 Claude 一并终止。
- **缓存**。服务不为缓存保活进程、不定时续期、不主动压缩。prompt cache 在服务端按前缀命中，跨进程可复用；TTL 由认证方式、计费状态和 CLI 策略决定（2.1.308：订阅主线程 1 小时，超额或 API key 5 分钟），AgentNave 不保证。idle compact 只在进程存活时触发，本方案不会触发它，上下文策略仍归 Manager。

## 取舍

- 交互会话对用户可见：入口记为 `cli`，出现在 Claude Code 的 `/resume` 列表里，任务原文进入 `~/.claude/history.jsonl` 的输入历史。`-p` 没有这些副作用。
- 依赖 Claude Code「整条消息都是粘贴时按用户请求执行」的行为。长粘贴会被包成 `<pasted_content>`，由远程开关控制；Haiku 实测对遵守度没有可测影响，Sonnet、Opus 没测。
- 自动信任让 Claude 把目录的信任永久写进用户的 `~/.claude.json`，之后用户自己在该目录打开 Claude 时，项目里的 hooks、MCP 和设置直接生效。`-p` 本来不问信任、按信任运行，当次风险相同，多出的是这条永久记录；换来的是普通用户开箱即用，不必逐个目录手动信任。用户定的原则是尽量少打扰用户。
- 启动屏和读屏规则跟随 Claude Code 版本和远程开关变化，比 stream-json 脆弱。用户在 2026-11-05 为省额度定为默认打开，2026-12-03 定为只留交互模式：失败一律报 BLOCKED，不猜，也没有 `-p` 可退，只能等修复。
- 每次调用多一个 helper 进程和约 4–9 秒启动时间。
- 用户自己的 hook 拒绝、本服务允许时，以拒绝为准；这种拒绝只出现在工具结果的文字里，回执不计入被拒的工具调用。

## 考虑过的方案

- **保持 `-p`**：最稳，但额度消耗高。曾作为开关关掉时的退路保留；两条路径要一起维护和验收，且容易让工位在不知情时跑更贵的路径，用户在 2026-12-03 决定去掉。
- **设置 `CLAUDE_CODE_ENTRYPOINT` 为自定义名**：第三方入口改走额外用量，magpie 也刻意清掉它。放弃。
- **读屏按键应答弹框**：不用 hooks 也能做，但选项文案和焦点随版本变化，误按会静默改变行为。只留作启动阶段。
- **`SessionStart` 返回 `initialUserMessage` 投递任务**：只在 `-p` 生效。
- **固定指令按键、任务正文粘贴，或指令放进 `--append-system-prompt-file`**：实测遵守度与整段粘贴相同；后者只多一点系统提示缓存，还要 Adapter 多加 prompt 参数。不作为默认。
- **保活进程借 idle compact、续接前主动 `/compact`、定时请求续期缓存**：续接间隔多在 1 小时内，现有缓存已命中；保活改变进程所有权和运行名额，续接时压缩为时已晚，定时请求无人值守地消耗额度。放弃。重新评估的条件：Claude「≥200k 上下文且间隔超过 1 小时」的续接明显增多，默认 TTL 下调，Claude 从会议席位扩展到私聊，Claude Code 提供非交互的官方压缩入口，或回执开始提供上下文大小。

## 尚未真实验收

用户在 2026-11-05 定为默认打开，以下情形尚未真实验收，出现时按上面的规则报 BLOCKED 或按现有映射处理：真实限流菜单（只观察不操作）；auto 模式分类器连续拦截后的恢复提示；冷恢复额度框原样恢复后的完整回合；从摘要恢复框按 Esc 原样恢复（仅静态核实 2.1.337 行为，尚未真机触发）；Linux。
