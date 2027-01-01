# ADR-0114：Claude 与 agy 保持交互 TUI，boss 以用户身份驱动，结果靠宿主自己唤醒收取

- [ADR-0043](0043-service-prompt-instructions.md) 修订了本文的「普通派发前缀和用户口吻」约定。

- 状态：部分修订
- [ADR-0141](0141-antigravity-runs-over-acp.md) 修订：第 1、4 节的 agy 员工派发和回合结束改用 ACP；第 3 节宿主收件仍按原判据。
- 第 1 节派生覆盖范围、第 3 节「App 内」派生入口与 Codex 推送行、第 4 节派生条款由 [ADR-0139](0139-remove-derived-sessions-plain-terminal.md) 撤掉。
- 日期：2026-11-23
- 第 1 节剩余的 `-p` 例外中，受限工具席位与隔离会议席位、未放开权限的 agy、agy 的 `interactive=false` 由 [ADR-0136](0136-agy-interactive-only-and-prompt-isolation.md) 取消。
- 第 1 节 Windows 上 `agy` 交互例外由 [ADR-0134](0134-windows-antigravity-interactive.md) 修订。
- 第 3 节收件方式表由 [ADR-0131](0131-wait-as-mcp-task.md) 补充：支持 MCP Tasks 的 Claude Code 连接上，`wait` 转为后台等待任务；2027-01-01 起，请求没有声明 Tasks 的 Claude 桌面端改用后台监听命令。
- T3 主线程的后台等待与 T3 标识剥离由 [ADR-0121](0121-t3-code-orchestration.md) 修订。
- 第 2 节「有不确定的写在最后」与「在权限内自己做完」改为越界、难撤回或权限受阻时停下回报，由 [ADR-0133](0133-dispatch-by-context-and-deliverable-granularity.md) 修订。
- 修订：
  - [ADR-0003](0003-agent-only-stdio-mcp-server.md)：`agentnave-mcp` 之外，服务包内多一个 boss 可在后台运行的只读等待模块（第 3 节）。
  - [ADR-0043](0043-service-prompt-instructions.md)、[ADR-0107](0107-specialist-scope-closing-and-fallback-note.md)、[ADR-0057](0057-boss-answers-native-prompts.md)：派发说明改用户口吻、按「本次能否答题」选措辞（第 2 节）。
  - [ADR-0062](0062-service-owned-member-names.md)：会议身份行措辞（第 2 节）。
  - [ADR-0056](0056-claude-interactive-runtime.md)、[ADR-0072](0072-antigravity-interactive-runtime.md)：后台任务判定、等待提醒、空闲受阻的适用阶段（第 4 节）。
  - [ADR-0082](0082-claude-long-wait-terminal-only.md)、[ADR-0084](0084-claude-terminal-default-long-wait.md)：长等待的判据加上「未关闭后台任务」（第 3 节）。
  - [ADR-0064](0064-dispatch-receipts-steer-to-wait.md)、[ADR-0067](0067-wait-270s-window-and-host-background-limits.md)：回执 `next` 的收件方式与 agy 的等待方式（第 3 节）。
  - [ADR-0104](0104-in-app-boss-push.md)：作废 PTY 键入投递条款（含 2026-11-21、2026-11-22 两次自身修订中的 PTY 部分）与「不改变 App 外等待行为」；保留 `inbox/`、`push/` 进程级文件合同与服务侧终态阻断单报规则（第 3 节）。
  - [ADR-0109](0109-in-app-derived-sessions.md) 第 1、3、5、6、7、8 节：派生入口的公布条件、派生说明措辞、一轮的结算与归属、续派忙的定义、`inbox/`／`push/` 新增字段。
- 沿用：[ADR-0031](0031-prompt-only-orchestration.md)（单向编排靠派发说明约束）、[ADR-0018](0018-office-workspace-desks-and-meeting-rooms.md)（会议条目是数据）、[ADR-0028](0028-follow-cli-default-model.md)、[ADR-0032](0032-cli-permission-tiers.md)、[ADR-0049](0049-service-initiated-termination.md)（到限只提醒，不新增主动终止）、[ADR-0086](0086-windows-claude-interactive.md)、[ADR-0102](0102-agy-native-status.md)（提问仍受阻）、[ADR-0105](0105-codex-app-server-terminal-push.md)、[ADR-0113](0113-chat-desktop-split-out.md)。
- 2026-12-04 修订：私聊派发入口按 [ADR-0117](0117-private-dispatch-without-skill.md) 合并；第 3 节非 T3 的交互 `agy` CLI 改用后台 MCP `wait`（托盘写入 `tools.wait.background: "always"`），不再运行 `inbox_watch` 加 `wait(0)`，T3 主线程与其余宿主不变。
- 2026-12-14 修订（一）：第 3 节收件表与判据细化：① MCP Tasks 连接区分协议能力与宿主 UI／新轮唤醒，不再统一承诺 Claude 自动开新一轮（见 [ADR-0131](0131-wait-as-mcp-task.md)）；② Claude 交互终端 `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS<=0`（含 `0`）明确禁自动后台，不得走普通 1500 秒长等或承诺立即后台，`DISABLE_MCP_TASK_BACKGROUND=1` 对已接任务也可留前台；③ 受支持非 T3 交互 `agy` 须实查配置确认 `tools.wait.background="always"` 才走后台 `wait` 引导，且同时确认有效 `timeoutSeconds` 足够（`-1` 或 `>= 1620`）才复用 1500 秒长等窗口（`start_agent(wait=true)` 等前台调用与 `wait(0)` 不变），托盘为非 T3 非 Windows 且未显式关闭后台 `wait` 的 `antigravity` 配套默认 `timeoutSeconds: 1620`（不缩短更长值、不覆盖用户显式设置的 `> 360` 短超时或 `background` 选择）。
- 2026-12-14 修订（二）：第 3 节沿现有 `inbox_watch` 自唤醒路径新增两处经本机实测确认的交互入口——CodeBuddy 交互 CLI（`>= 2.190.0`，`Bash(run_in_background=true)`）与 DeepSeek Harness macOS 桌面主入口（`>= 0.2.2-rc.1`，`bash(run_in_background=true)`，不调 `job_output`）；严格排除 T3、转接、非交互／一次性、子代理、禁后台／禁通知与不确定环境，指引只在工具确认成功挂后台后结束回合，否则走前台保底等待或立即收取，不改变任何权限设置。Hermes 经本机核实 `hermes chat --cli` 亦走共享 gateway（AGN 为 gateway 子进程，无法判别前端且未直连交互终端），暂不接入自唤醒分支，保留通用前台 `wait`。
- 2026-12-14 修订（三）：第 3 节等待命令互斥改为真只读——仅在服务生成监听命令时按 `(pid, boss_key)` 尽力预建固定零字节锁文件（`inbox/.watch-<pid>-<token>.lock`，进程存活期内复用同一 inode，不增常驻内存状态，建锁失败不影响快照发布；空闲与服务退出时回收），POSIX 上 `inbox_watch` 只读打开并加 `flock(LOCK_EX | LOCK_NB)`，绝不在数据根或工作区新建、写入或删除文件；缺锁、权限拒绝或无法查询服务进程启动时间（`EPERM`/`EACCES`）时返回 `watch_unavailable`，指引 boss 退回普通阻塞 `wait`，不误判 `all_done` 或 `service_gone`；Windows 保持原语义。
- 2026-12-14 修订（四）：第 4 节等待提醒改为按单个后台任务独立计时、阈值由 30 分钟缩短为 6 分钟（与 [ADR-0116](0116-progress-stall-reminder.md) 的无进展提醒对齐）：插话等短暂离开等待或其它后台任务结束都不清零仍挂着的任务的计时，同一任务只提醒一次，同轮新出现的任务挂满阈值可再提醒一次；仍按 [ADR-0049](0049-service-initiated-termination.md) 到限只提醒、不强杀。只剩后台任务时运行态回执透出 `only_background`、`background_tasks`、`background_waiting_ms` 与脱敏、有界的已写答复预览 `background_reply`；派发说明补一句：后台工作结束会自动通知，不要写轮询／睡眠脚本盯另一个后台任务，收尾前停掉自己启动且不再需要的后台命令。第 3 节 `inbox_watch` 增加可选 `--gather`（整批等齐，判据见 [ADR-0007](0007-wait-any-ready-subset.md) 2026-12-14 修订），收件箱快照补上未读组员提问与打分任务（在途计数与终态项），托盘读取的字段不变。
- 2026-12-15 修订：第 3 节带 `--gather` 的 `inbox_watch` 回执在收件提示中改为引导调用 `wait(wait_seconds=0, gather=true)`，并将后台启动失败／`watch_unavailable` 的回退提示同步补齐为 `wait(gather=true)`（同时补齐 Grok 的后台启动失败回退提示）；非 T3 且核验通过的后台监听宿主（Grok CLI、CodeBuddy 交互 CLI、macOS DeepSeek 桌面版）上，`start_agent(wait=true)`／`start_bot(wait=true)` 不在前台阻塞 270 秒，直接返回派发回执并通过 `next` 给出后台监听命令（收件箱未交付项仅本批时带 `--gather`，混跑时回退普通监听；等待期间若插话新派任务，因共用单 boss 监听锁，并入本次全收件箱监听，不新增批次分组状态）。
- 2026-12-15 修订（二）：经本机完整实测验证（含协议握手确认无 MCP Tasks、`timeoutSeconds=20` 精确超时、超时与主动取消均 1ms 内发 `notifications/cancelled`、修改已有连接 `timeoutSeconds` 不热加载、以及完整 1500 秒后台长等加中途插话唤醒），第 3 节 Antigravity 后台 `wait` 与 1500 秒长等窗口扩展至 macOS `Antigravity.app >= 2.40.1`（同包进程链：`Antigravity.app/Contents/Resources/bin/language_server` 含 `--subclient_type hub` + 上层同包 `Contents/MacOS/Antigravity` + 同包 `Contents/Info.plist >= 2.40.1`）；新增配置热加载保护——若生效 `mcp_config.json` 修改时间晚于已识别的 Antigravity 宿主进程启动时间，视为新超时尚未生效，保守退回 270 秒直至宿主重启；同时在确认开启后台 `wait` 的非 T3 Antigravity（CLI 与 macOS 桌面 App）上，`start_agent(wait=true)`／`start_bot(wait=true)` 同样免前台阻塞直接返回派发回执，并由 `next` 引导调用后台 `wait(gather=true)`（收件箱含本批之外未交付项时退回普通 `wait`）。

## 背景

ADR-0113 之后 AgentNave 回到以 MCP 编排为主。用户提出四个问题：App 内外功能不一致（派生会话与推送只在 App 内）；App 内 boss 靠托盘往 TUI 里键入唤醒，与 App 外挂起 `wait` 差别大且不稳定，过去的问题主要出在回合终点判断；Claude 与 agy 子代理是否改走 SDK／ACP；以及想要一个类似 herdr、能从手机经终端控制的纯终端版本。

三家会议、实测与调查得到这些事实：

- **Claude 终端交互会话**：`wait(1500)` 满约两分钟后被 Claude Code 转为后台任务，本轮结束；子代理结束时 Claude 自己开新一轮取结果（2026-11-23 实测，2.1.330）。桌面 App 等非交互入口不转后台（ADR-0082）；`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS` 等变量也会关掉转后台。
- **agy 交互 TUI**：不把 MCP 调用转后台，`wait` 在前台阻塞到返回；超过 10 秒的 shell 命令自动转后台，命令结束 agy 自己开新一轮。boss 派出子代理后在后台跑一个「收件箱有结果才退出」的命令，结果到达时 agy 自己调 `wait(0)` 取回；等待期间用户发消息照常即时回复（2026-11-23 实测，1.5.14）。后台命令未结束前 OSC 7501 一直报 `working`，全部结束后才报 `done`。
- **Claude 后台任务原生信号**：2.1.330 的 `Stop` 钩子带可选字段 `background_tasks`，说明为「区分会话已结束与会话在等后台工作唤醒」，覆盖后台 Bash、超时或被新消息打断转后台的 Bash、Monitor、异步子代理、MCP 任务与 workflow；`dream`、`auto-mode scan` 等内部任务不会唤醒主回合。现有 transcript 白名单记账有 issue #504 列出及调查新发现的漏洞。
- **入口名与额度**：订阅下 `sdk-*` 入口消耗 5 小时窗口约为 `cli` 的 1.8 倍（anthropics/claude-code#97074，未获官方回应）；2.1.330 在非交互时把 `cli` 强制改回 `sdk-cli`，并新增入口名校验。
- **参考实现**：herdr（Apache-2.0）判断忙闲靠读屏，回到提示符即不计后台任务；它的推送在提交后 5 秒内须观察到 `working`／`blocked`，否则报 `agent_prompt_stalled`，投递前核对前台进程仍是目标 CLI。magpie（MIT）的 Claude 驱动按粘贴体积延长等待、回车未落 transcript 时重按。二者都没有草稿保护与多条合批。herdr 窗格设置的 `HERDR_*` 会被子进程继承，嵌套运行同种 CLI 时覆盖外层窗格的会话绑定。

## 决定

### 1. 运行形态

- Claude 员工保留交互 TUI 路径与现行例外。Antigravity 员工改用 ACP（ADR-0141）；终端宿主的收件方式见第 3 节。
- Claude 入口名按 ADR-0056 执行，满足任一条件时重评：#97074／#107106 有官方答复、取得书面许可、或第三方入口名机制对外开放。
- Claude 以 API key 或云认证运行时是否改走双向 `-p stream-json`，以后单独评估。
- 派生会话先覆盖 Claude、Codex、agy 三家（现有 `terminal_providers`），其他 CLI 之后再加入。
- 驱动 TUI 的方案先参考 herdr 与 magpie（AGENTS.md），复用其中不与本 ADR 冲突的做法。

### 2. boss 就是用户

**输入**。Claude、agy 的输入经 PTY 以粘贴加回车送入，Codex 经它原生的用户输入通道（app-server），都不另开注入通道。等待时长按可靠性定（按粘贴体积延长，回车未落 transcript 时有限重按），不为显得像人而人为放慢。送达沿用各 CLI 现有的确认标准（如 agy 要求 transcript 出现与粘贴全文相同的用户行），不降低。

**可见内容**。服务追加的文字（`core.py` 的 `SUBAGENT_INSTRUCTIONS` 与只读说明、ADR-0109 第 3 节的派生说明、隔离目录说明、转发引言、派生任务包装、会议引言与身份行）改写成用户口吻，像用户在交代任务，不讲「子代理」「工位」「受管分支」这类编排术语。约束一条不少：在权限内自己做完，不要调用 AgentNave、不要转给别人；最后说明未满足的要求、未查范围、阻塞和需要的授权；只读时不改文件、不提交推送、不发消息或评论。用户口吻与约束效果冲突时以效果为准。

- 措辞按 Adapter 声明的「本次能否答题」选择（Claude 交互运行和 Antigravity ACP 可邀请原生提问，其余要求最终汇报不确定之处），核心不按 Provider 名分支。
- 派生会话的说明保留 ADR-0109 第 3 节的能力差异：可以派后台任务、开会，不能再开派生终端，同样用用户口吻。
- 会议条目保留 JSON 结构与转义（ADR-0018 的数据边界依赖它），只改外层引言与身份行（ADR-0062）。

**提问**。Claude 交互运行经 PreToolUse hook、Antigravity ACP 经原生协议将题目交给 boss。两者都走 ADR-0057 的一次性待答通道。

**防递归**。沿用 ADR-0031：靠派发说明里「不要调用 AgentNave、不要转给别人」约束，不另加运行时识别或工具隐藏。

**边界**。只针对模型看到的内容和交互方式。面向服务商的标识（入口名、User-Agent、请求头）保持 CLI 原样，不伪造，不以伪装方式规避服务商的计量或限制。运行时弹框沿用 ADR-0056 经钩子应答。

### 3. 收结果：各宿主靠自己的机制唤醒

| boss 所在 | 收结果的方式 |
|---|---|
| 支持 MCP Tasks 的连接（2026-07-28 且请求声明 `io.modelcontextprotocol/tasks`，T3 除外） | `wait` 以 MCP 等待任务运行（[ADR-0131](0131-wait-as-mcp-task.md)）；是否转后台或自动开新一轮取决于宿主 UI 与环境开关，回执使用条件化简短提示 |
| Claude 交互会话（入口 `cli`，未关闭自动后台；终端或 App 内终端） | `wait(1500)`（ADR-0084 默认值）：满阈值后转后台，子代理结束时 Claude 自己开新一轮 |
| Antigravity（可信判据确认是已验收版本的交互 `agy` CLI 或 macOS `Antigravity.app >= 2.40.1`，非 T3，且配置确认 `tools.wait.background: "always"`） | boss 调 `wait` 后结束本轮，结果到达时宿主带结果唤醒新一轮；超时通知时再调 `wait`，不重派。配置同时确认 `timeoutSeconds` 足够（`-1` 或 `>= 1620`）且配置文件未晚于宿主启动修改时，省略 `wait_seconds` 复用 1500 秒长窗口；否则保持 270 秒。`start_agent(wait=true)`／`start_bot(wait=true)` 不在前台阻塞，直接返回派发回执并由 `next` 引导调后台 `wait`（仅本批时带 `gather=true`） |
| Grok CLI（`>= 1.0.92`）、CodeBuddy 交互 CLI（`>= 2.190.0`）、DeepSeek Harness macOS 桌面主入口（`>= 0.2.2-rc.1`）；均须非 T3 且经可信进程链／版本／环境判据确认 | 后台运行只读 `inbox_watch` 命令（Grok 用 `run_terminal_command(block_until_ms: 0)`，CodeBuddy 用 `Bash(run_in_background=true)`，DeepSeek 桌面用 `bash(run_in_background=true)` 且不调 `job_output`）；只在工具确认成功挂后台后结束本轮，拒绝／失败／无后台走前台阻塞 `wait`，立即同步返回则就地处理；收到 `ready`／`expired` 后用同一会话 `wait(0)` 领结果并处理 `follow_up` |
| Claude 桌面端（macOS，Claude Code `>= 2.1.299`，由 `Claude.app` 直接启动，未关闭后台，请求没有声明 MCP Tasks） | 同上一行的 `inbox_watch` 命令，用 `Bash(run_in_background=true)`；判据见 [ADR-0131](0131-wait-as-mcp-task.md) 第 8 节 |
| Codex（App 内终端，平台支持时） | 私有 app-server 结构化推送（ADR-0105） |
| 其他情况：Claude 非 `cli` 或关了后台、未验收形态／旧版／非 macOS 的 Antigravity App、未开启 `tools.wait.background: "always"` 或判不出版本的 agy、WorkBuddy／非交互／ACP／禁后台／不确定环境的 CodeBuddy／DeepSeek、Hermes（`chat --cli` 亦经共享 gateway，暂保守）、Codex 普通终端、不符合上文判据的 Claude 桌面端、Codex App 等 | 前台 `wait`（270 秒）；Claude `cli` 关了自动后台时回执明确给 `wait_seconds=270` |

- **Claude 判据**：入口为 `cli`、非 T3，且环境里没有关闭自动后台的变量（`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS`、`CLAUDE_CODE_DISABLE_MCP_TASK_BACKGROUND`，或 `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS <= 0` 或大于 1500 秒）。在 MCP Tasks 连接上，`DISABLE_MCP_TASK_BACKGROUND=1`、`CLAUDE_CODE_DISABLE_MCP_TASK_BACKGROUND=1`、`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` 或 `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS <= 0` 均可使已接任务留在前台，回执按此给出条件化提示。
- **agy／Antigravity 判据**：服务沿父进程链核对真实宿主：交互 `agy` CLI 核对可执行路径、参数与版本（`>= 1.5.14`，排除非交互与 `Antigravity.app`），macOS 桌面 App 核对同包进程链（`Antigravity.app/Contents/Resources/bin/language_server` 带 `--subclient_type hub` + 上层同包 `Contents/MacOS/Antigravity`）并从同包 `Contents/Info.plist` 读取版本 `>= 2.40.1`（不执行 `language_server --version`）；并只读核对 `mcp_config.json`（用户层与当前工作区项目层，损坏或缺失宁保守）中 `agentnave` 条目的 `tools.wait.background == "always"` 与有效 `timeoutSeconds`；判不出版本或未确认 `tools.wait.background == "always"` 时退回前台 `wait`（270 秒）；已确认后台但 `timeoutSeconds` 不足（既非 `-1` 也小于 `1620`）或生效 `mcp_config.json` 的修改时间晚于已识别宿主进程启动时间（因长驻进程不对既有连接热加载新超时）时保持 270 秒窗口；确认后台开启且超时有效时复用 1500 秒长窗口（仅限 `wait`，`wait(0)` 仍即查即收；`start_agent(wait=true)`／`start_bot(wait=true)` 在确认后台开启时免前台阻塞，直接返回派发回执并由 `next` 引导后台 `wait`，`run_round(wait=true)` 仍为 270 秒）。托盘在 macOS 与 Linux 上为非 T3 的 agy 写入 `tools.wait.background: "always"`（保留用户已有值），并在未显式关闭该项时将缺失、过短或旧受管默认 `360` 的 `timeoutSeconds` 配套到 `1620`（保留 `-1`、更长值与用户显式设置的 `> 360` 短超时）。CLI 版本下限沿用 1.5.14；T3 主线程仍按 [ADR-0121](0121-t3-code-orchestration.md) 走 `inbox_watch` 且保持保守超时（`360`）。
- **CodeBuddy 判据**：非 T3、POSIX，沿父进程链核对真实 `codebuddy`／`cbc` 进程（拒绝 `WorkBuddy.app`、非交互／一次性／转接／子命令参数 `print`/`-p`/`acp`/`serve`/`bg`/`sandbox`/`remote` 等，拒绝 `DISABLE_BACKGROUND_TASKS=1` 或 `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`），版本 `>= 2.190.0`；判不出即回退前台 `wait`。
- **DeepSeek Harness 判据**：非 T3、仅 macOS，沿父进程链核对真实 `DeepSeek Harness.app/Contents/MacOS/DeepSeek Harness` 桌面主入口（`argv` 含 `@deepseek-ai/dsh-desktop-host` 与 `profiles/desktop`，拒绝 ACP／无头／转接等参数），从 `Contents/Info.plist` 读取版本 `>= 0.2.2`（不启动 GUI 二进制），并只读检查 `cordis.patch.yml` 不含对 `dsh-jobs` 或 `completionDelivery` 的禁用／静默／未知补丁；判不出即回退前台 `wait`。
- **Hermes 限制**：`hermes chat --cli` 经本机实测仍走共享 gateway（AGN 为 gateway 子进程，无法确认当前前端且未直连普通交互终端），绝不凭宿主名推断跨轮自唤醒，保持通用前台 `wait`。

**等待命令**。不新增公开入口：服务包内的模块，回执 `next` 给出整条命令——当前服务自己的解释器加 `-I -m agentnave.<模块>`、数据根、服务实例标识（进程号加启动时间）与 opaque 的 boss 键，boss 原样运行。

- 服务在快照里为每个 boss 记三个数：在途工作数（任务、会议轮次与打分任务）、事件序号（有新事件就递增，含未读组员提问与打分终态）、已交付序号（`wait` 交出就绪项时推进）。在途数大于 0 时保留快照文件；`start_agent`、`run_round`、`wait` 返回前同步刷新快照，不留异步窗口；仅在服务生成监听命令时按 `(pid, boss_key)` 尽力准备固定零字节锁文件 `inbox/.watch-<pid>-<token>.lock`（复用同一 inode，建锁失败不阻塞快照；空闲与服务退出时回收）。
- 命令只读快照、按路径重读（发布方原子替换文件），在 POSIX 上对固定锁文件以只读方式（`O_RDONLY | O_NOFOLLOW`）加 `flock(LOCK_EX | LOCK_NB)`，绝不在数据根或工作区新建、写入、删除任何文件（Windows 保留原锁语义），不建 MCP 连接、不收取。退出并打印一行不含正文的原因：
  - `ready`：事件序号大于已交付序号，且 boss 没有正在阻塞的 `wait`；未收的终态优先于在途数归零。
  - 带 `--gather` 时（`wait(gather=true)` 与后台监听宿主上的 `start_agent(wait=true)`／`start_bot(wait=true)` 回执给出）：未交付的待答弹框、组员提问、阻塞、待审、席位丢失或异常失败终态（任务 `failed`／`blocked`、轮次 `failed`、打分 `error`）立即 `ready`；只有正常终态时等在途数归零再 `ready`，没有未交付项则 `all_done`。对应回执提示用 `wait(wait_seconds=0, gather=true)` 收件，确保提前唤醒后若仍有在途工作，下一条监听命令继续带 `--gather`；后台启动失败或 `watch_unavailable` 时回退到阻塞 `wait(gather=true)`。
  - `all_done`：服务确认存活、在途数为 0 且没有未交付事件。
  - `service_gone`：服务实例不在了（进程已退出或启动时间不匹配／PID 重用）。
  - `expired`：窗口到期（初值 2 小时，只防孤儿进程）。
  - `already_watching`：同一 boss 已有实例在等（按固定锁文件互斥），后来的立即退出。
  - `watch_unavailable`：POSIX 缺锁、沙箱拒绝加锁／读快照／查询服务进程启动时间（`EPERM`/`EACCES`）或锁路径异常，无法保证互斥。
- boss 收到 `ready`、`expired` 就 `wait(0)`，仍有在途工作再照回执续等；`already_watching` 与 `all_done` 直接结束本轮；`watch_unavailable` 退回普通阻塞 `wait`；`service_gone` 回到当前连接核对。命令在前台立即返回时同样处理，不等后台唤醒。

**App 内**。

- 托盘把「能开派生终端」与「接收键入推送」拆成两项能力：`terminal_available()` 只看 `terminal_providers`，不再依赖推送名单，托盘祖先、派生身份与平台检查照旧（修订 ADR-0109 第 1 节）。
- App 内 Claude 与 agy boss 不再接收键入唤醒。App 与服务同版本发布；混跑期间，新托盘配旧服务会暂时少掉 Claude／agy 的派生入口、旧托盘配新服务可能多键入一次提示，重连后恢复。
- 未收结果的角标与通知改为独立扫描：覆盖所有已绑定的 App 内终端（含派生终端作 boss 时），按 boss 键与未收事件计算，事件滞留满 30 秒且 boss 没有阻塞的 `wait` 才显示，`wait` 收走后撤销。它只提醒用户，不保证模型自己开新一轮。
- Skill 的收件方式由「二选一」改为按回执选择。

**删除键入推送**。移除 Claude 与 agy 后，键入推送只剩 Grok 与 Pi。先用真实调用测 Grok、Pi 的后台命令能否自唤醒：能的话改用同一等待命令；不能的话退回前台 `wait`，App 内由角标兜底。两种结果都删除托盘的键入投递（`deliver_pty` 及其提交、撤回逻辑）；`input_gate` 的草稿跟踪保留，派生续派的忙判断要用它。

### 4. 一轮的结束：等本轮后台任务结束再汇报

派生会话先覆盖 Claude、Codex、agy；Codex 沿用 app-server 的 `turn/completed`，本节只改 Claude 与 agy。

- **Claude（后台 helper 与派生会话共用一套判定）**：
  - 结束信号：同一子回合的 `system/turn_duration` 加 `Stop`，且 `Stop.background_tasks` 里没有会唤醒主回合的类型（shell、monitor、subagent、MCP task、workflow；不等 `session_crons`）。`StopFailure`、transcript 里的中断、进程退出与取消照旧优先结算。两个信号按到达顺序配对；先到的等另一个最多数秒，等不到就退回 transcript 记账并在 `warnings` 注明。区分 `background_tasks` 字段缺失与空列表。
  - 派生 Claude 无条件注入常驻的 `Stop` 钩子（不依赖权限兜底、不是一次性），钩子目录随派生终端存活，按派发基线忽略用户自己聊产生的事件。
  - 老版本没有 `background_tasks`：helper 用补齐后的 transcript 记账（按 #504 与调查结果）；派生会话按 `turn_duration` 结算并在 `warnings` 注明后台任务完成未确认。
  - 归属与结果：本次派发之后、用户下一条消息之前由 `<task-notification>` 引起的子回合都属于这次派发；托盘在结算回执里写出起止锚点，服务只读这一段，按顺序拼接各子回合的回复作为结果。用户中途插话的，按 ADR-0109 第 5 节注明用户参与或归属未确认。`terminal_turns.py` 不再停在第一个 `turn_duration`，`native_logs.rs` 不把任务通知行当作新的用户回合。
  - Claude 与 agy 派生都去掉 1.8 秒强行结算。
- **agy 员工**：ACP helper 等本轮后台工作、原生提问与唤醒回合结清后汇报；子回合已有回复、只余后台工作时沿用以下等待和取消合同（ADR-0141）。
- **续派**：本会话有未结算的派发时，续派返回忙（修订 ADR-0109 第 7 节的忙定义）。
- **等待提醒**：本轮已有回复、仍有本轮后台任务时，按每个后台任务各自计时（没有任务标识时用一个匿名占位；agy 派生看不到任务列表，以「回复已写出且 OSC 仍为 `working`」为准）。插话或其它子回合让等待短暂中断、之后同一任务仍在列表里时沿用它原来的起点；列表里别的任务结束也不清零仍挂着的任务，只删掉已不在非空列表中的任务，匿名占位在等待结束时清掉；Monitor 的中间事件不算变化。任一未提醒的任务挂满 6 分钟，发一次 `execution_blocked`，错误码 `background_tasks_pending`，并把当时在等的任务都记为已提醒；同一任务不重复提醒，同轮之后新出现的任务挂满 6 分钟可再提醒一次。说明只带任务数或标识、不带正文，写明主回合已写出答复并停下、只剩后台任务，请看本次更新的 `background_reply`：工作其实已完成（如忘关的轮询脚本或服务）就直接 `cancel`，按完整已写答复以 `succeeded` 结算并结束残留进程；确在等长测试或构建就继续等。提醒不参与账号健康分类与冷却，任务继续运行，终态先到就直接交付；按 ADR-0049 不因到限强杀（真实后台全量测试可能跑 15 分钟）。派生会话的阻断经 `push/` 回执桥接到服务的待提醒状态。
- **只剩后台任务时的回执**：运行中且在等后台任务时，任务的运行态回执带 `background_tasks`（在等的任务标识）与 `background_waiting_ms`（最老一个已等的毫秒数）；主回合已空闲、只剩后台任务时再带 `only_background: true`，并在 `include_output` 为真时（`execution_blocked`、`wait_elapsed` 与 `wait(0)` 一样）附上 `background_reply`：经密钥与私有值脱敏的已写答复预览，最长 1400 字符，超长时保留开头 800 与结尾 500 字符，放不进 8000 字节回执时省略而不另起分页；`include_output=false` 时不带。`cancel` 仍按完整未截断的已写答复结算。
- **派发说明防呆**：派发说明末尾以用户口吻提醒：后台工作结束时会自动通知，不要自己写轮询或睡眠脚本盯另一个后台任务；给出最终答复前，停掉自己启动且不再需要的后台命令或监听。
- **只剩后台任务时的 `cancel`**：不向终端按键，直接按已写出的回复结算并注明后台任务去向：helper 终止进程组，派生会话留给用户；会议席位的回答照常提交。

### 5. 环境卫生

去掉继承的 `HERDR_*`：服务的 Provider 环境（`processes.py`）、Claude／agy helper 的剥离清单（含 Windows ConPTY 路径）、托盘内嵌终端与派生终端的环境（`session.rs`）。用户自己的外层 herdr 窗格与未来终端垫片自身的环境不动。验收看两点：外层窗格绑定仍有效，内层同种 CLI 不再覆盖它。

### 6. 终端版

另立 ADR。方向按会议结论：在 herdr 窗格（或 tmux、普通 SSH）里运行单窗格 PTY 垫片，持有 CLI 的 PTY、回答 OSC 7501，派生在 herdr 下用 `pane split`。新增可执行入口、垫片写 `push/` 的合同、无 herdr 时如何派生，都由那篇 ADR 决定。第 3 节的自唤醒让终端版的 Claude 与 agy boss 不依赖键入推送。

## 取舍

- **Claude 继续驱动 TUI**：订阅下 `sdk-*` 入口的额度开销及入口名规则仍适用。agy 员工的 ACP 取舍见 ADR-0141。
- **自唤醒取代键入推送**：宿主自带的唤醒不依赖空闲判定、草稿与按键时序，App 内外行为一致。代价是 T3 主线程与 Grok boss 每次派发后多跑一条后台命令，服务要维护等待模块和快照里的在途计数；agy 依赖托盘写入的后台工具配置；非交互宿主仍只能前台等。
- **以用户身份驱动**：子代理更接近真实使用；约束仍全部写在 prompt 里，效果优先，不为隐藏编排另建运行时机制。代价是改写说明后要按 CLI 重新验证遵从度；会议保留 JSON，换来不被伪造边界。
- **agy 原生提问**：按 ADR-0141 走 boss 代答，沿用 ADR-0057 的权限边界。
- **等后台任务并提醒**：避免半截结果；常驻服务不会让 boss 永远不知情。到限只提醒、不改变任务状态，代价是 boss 要处理一次提醒，并决定继续等还是按已有回复收尾。
- **考虑过不采用**：照搬 herdr 读屏判定（与 ADR-0056 运行期不读屏冲突，且回到提示符即不计后台任务）；Claude channels 唤醒（需开发参数与启动确认框、协议降级，桌面 App 不可用）；`agentnave-mcp await` 子命令（旧版启动器会把它当普通启动，且改变唯一入口的合同）；运行时识别被派发的连接并隐藏派发工具（Codex 不透传环境变量，要另配白名单，复杂度不抵 prompt 约束）；保留并加固键入推送（只剩 Grok、Pi 两家使用）；会议改成纯散文转述（失去结构化的数据边界）。

## 需要同步的文档

AGENTS.md（入口一节）；`docs/context/architecture.md`（入口、Claude／agy 运行时、派发说明、`inbox/`／`push/` 合同与新读取方、派生会话结算、环境不继承清单）；`CONTEXT.md`（派生会话）；`docs/adr/README.md` 索引与被修订各篇的头部状态；`skills/agentnave-manager` 与 `skills/agentnave-meeting`（收件方式、`references/studio.md`、Claude／Antigravity 参考，Grok／Pi 参考按实测结果，`background_tasks_pending` 的处理）；`mcp_runtime.py` 的 MCP 说明，`wait`、`answer_prompt`、`start_agent` 的工具说明，`push_capability.py` 的回执文本。
