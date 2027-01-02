# ADR 索引

现行边界以 [docs/context/architecture.md](../context/architecture.md) 为准，ADR 记录取舍历史。修订和取代的具体条款写在各篇头部。

## 现行

| 编号 | 标题 | 状态 | 后续修订或补充 |
| --- | --- | --- | --- |
| 0002 | [AgentNave 收敛为轻量 CLI 子代理适配器](0002-lightweight-cli-subagent-adapter.md) | 部分取代 | 0003、0008、0016、0026、0027、0049、0085、0149 |
| 0003 | [只提供面向 Agent 的 STDIO MCP 接口](0003-agent-only-stdio-mcp-server.md) | 部分取代 | 0024、0114、0149 |
| 0004 | [Windows 使用 Job Object 监督 Provider 进程树](0004-windows-job-object-supervision.md) | 已接受 | — |
| 0006 | [核心收敛为子代理与协作轮次，节目、历史与看板拆为工作室包](0006-core-rounds-and-studio-split.md) | 部分取代 | 0009、0013、0016、0024、0025、0045、0136 |
| 0007 | [`wait_any` 返回就绪子集并只消费回复中的阻塞](0007-wait-any-ready-subset.md) | 部分取代 | 0024、0039、0049、0057、0064、0066、0067、0104、0131、0142 |
| 0008 | [托盘应用只读展示工作室数据，工作室写出视图快照与运行文件](0008-tray-app-reads-studio-snapshots.md) | 部分取代 | 0010、0012、0018、0026、0044、0045、0050、0060 |
| 0010 | [入口经中继启动，升级后在空闲时自动换用新服务](0010-launcher-relay-swaps-upgraded-server.md) | 部分取代 | 0014、0016、0045、0047、0131、0164 |
| 0012 | [托盘在原生会话锁下清理记录](0012-tray-conversation-cleanup.md) | 部分取代 | 0013、0014、0024、0026、0045、0046、0088、0096、0098、0100、0106、0142、0143 |
| 0013 | [App 组员默认值、模式强制与宿主归属](0013-members-defaults-and-host-identity.md) | 部分取代 | 0016、0017、0018、0020、0021、0024、0028、0032、0038、0090、0136 |
| 0014 | [托盘维护组员配置、探测 CLI 模型，并一键全部更新](0014-tray-members-and-one-click-update.md) | 部分取代 | 0029、0034、0047、0050 |
| 0015 | [App 定点编辑宿主配置，保留外部 Skill 所有权](0015-app-host-integration.md) | 部分取代 | 0029、0036、0040、0066、0067、0096 |
| 0016 | [统一核心与 MCP 入口](0016-single-core-and-mcp-entrypoint.md) | 部分取代 | 0024、0031、0033、0045 |
| 0017 | [按主控聊天归集 App 群聊](0017-manager-chat-session-identity.md) | 部分取代 | 0018、0033、0050、0099 |
| 0018 | [主控工作区、工位与会议室](0018-office-workspace-desks-and-meeting-rooms.md) | 部分取代 | 0023、0024、0025、0038、0050、0173、0176 |
| 0019 | [不提供运行中消息](0019-no-running-messages.md) | 部分取代 | 0024、0056、0057、0143 |
| 0021 | [关闭自选时保留各 CLI 的默认模型](0021-keep-default-models-when-unrestricted.md) | 部分取代 | 0028、0035、0054 |
| 0022 | [新会话自动消除宿主重新加载提醒](0022-auto-clear-host-reload.md) | 部分修订 | 0097、0118、0164 |
| 0024 | [工具收敛为 8 个，审核改为公开／不公开](0024-consolidated-tools-and-private-review.md) | 部分取代 | 0033、0037、0038、0045、0057、0081、0142、0143、0144、0149 |
| 0025 | [工位即原生线程，并发上限决定显示上限](0025-session-desks-and-running-limit.md) | 部分取代 | 0038、0062、0109、0127、0139、0169 |
| 0026 | [会话存储改为 SQLite](0026-sqlite-conversation-store.md) | 部分取代 | 0033、0048、0060、0142 |
| 0027 | [DeepSeek 官方路由自动恢复已存认证](0027-deepseek-official-route-stored-credentials.md) | 已接受 | — |
| 0028 | [默认模型与档位跟随 CLI 自身设置](0028-follow-cli-default-model.md) | 部分取代 | 0035、0042、0062、0144 |
| 0029 | [设置页只提供选择，不提供手填输入](0029-settings-without-free-text.md) | 部分取代 | 0032、0035、0037、0044、0108、0115、0118、0123、0126 |
| 0030 | [App「技能」页提供可选 Skill，评审门控为首个，评审工位在 App 设置](0030-optional-review-gate-skill.md) | 部分取代 | 0036、0037、0038、0121、0140 |
| 0031 | [单向编排使用派发指令约束](0031-prompt-only-orchestration.md) | 部分修订 | 0043、0143、0144、0160 |
| 0032 | [App 按 CLI 设权限档位](0032-cli-permission-tiers.md) | 部分取代 | 0057、0059、0076、0136、0141 |
| 0033 | [boss 工作区交接](0033-boss-workspace-handover.md) | 部分取代 | 0048、0099 |
| 0034 | [模型与档位以 CLI 自己给出的为准](0034-models-and-efforts-from-each-cli.md) | 部分修订 | 0075、0171 |
| 0035 | [员工卡片一行设好一个 CLI，需要时再分开两个场景](0035-member-cards-one-row-per-cli.md) | 部分取代 | 0042、0050 |
| 0036 | [本服务的 Skill 只由 App 管理](0036-app-owns-service-skills.md) | 已接受 | 0091 |
| 0037 | [App 写入编排规则，Explorer 与 Worker 分简单、困难两档](0037-app-writes-orchestration-rules.md) | 部分取代 | 0038、0041、0044、0051、0052、0068、0083、0087、0121、0122、0152 |
| 0038 | [私聊的 role 指明工位时，服务套用 App 里的工位设置](0038-role-applies-app-seat.md) | 部分取代 | 0043、0050、0052、0053、0063、0087、0089、0093、0121、0140、0151 |
| 0039 | [单席失败提醒一次，并联轮内可补跑](0039-retry-lost-seat-within-round.md) | 部分修订 | 0104 |
| 0040 | [工作区按会话记录显示 boss 的入口，接入按配置文件划分](0040-boss-app-from-session-records.md) | 部分修订 | 0071 |
| 0041 | [编排档位按 boss 选择，读同一文件的 boss 共用一档](0041-orchestration-mode-per-boss.md) | 已接受 | 0083、0087、0121、0166 |
| 0042 | [组员模型带档位，服务每次传模型与档位](0042-pass-cli-default-effort.md) | 已接受 | — |
| 0043 | [服务统一追加非交互与只读说明](0043-service-prompt-instructions.md) | 部分修订 | 0062、0107、0114、0133、0142、0143、0144、0151、0152、0160 |
| 0044 | [会议语音使用云端引擎并允许配置摘要接口](0044-meeting-voice-cloud-and-key-input.md) | 部分修订 | 0123 |
| 0045 | [去掉浏览器看板](0045-remove-browser-dashboard.md) | 已接受 | 0046 |
| 0046 | [历史自动清理由服务执行](0046-service-history-retention.md) | 部分修订 | 0099、0142、0143、0144、0149、0150 |
| 0047 | [App 按版本安装服务并在启动时跟进](0047-versioned-service-install.md) | 部分取代 | 0061、0164 |
| 0048 | [SQLite schema 演进与迁移归属](0048-sqlite-schema-evolution.md) | 已接受 | 0142 |
| 0049 | [服务主动终止任务的情形](0049-service-initiated-termination.md) | 已接受 | 0095、0116 |
| 0050 | [1.0 兼容基线](0050-v1-compatibility-baseline.md) | 已接受 | — |
| 0051 | [并行档不再逐次复核，评审时机交给用户](0051-parallel-preset-without-recheck.md) | 部分修订 | 0068、0122 |
| 0052 | [Worker 增加界面两档](0052-orchestration-specialty-seats.md) | 部分取代 | 0065、0069、0087 |
| 0053 | [员工里停用的 CLI 不能当工位](0053-disabled-cli-runs-for-no-seat.md) | 部分取代 | 0054、0063 |
| 0054 | [CLI 要在员工里确认后才能用，接入 boss 时自动确认](0054-members-need-confirmation.md) | 部分修订 | 0165 |
| 0055 | [App 在员工页更新已装的 CLI，安装只给命令](0055-app-updates-member-clis.md) | 已接受 | — |
| 0056 | [Claude Code 改用交互模式运行](0056-claude-interactive-runtime.md) | 部分修订 | 0057、0078、0086、0108、0111、0114、0136 |
| 0057 | [运行中的原生弹框由 boss 代答](0057-boss-answers-native-prompts.md) | 部分修订 | 0070、0078、0114、0141、0143 |
| 0058 | [Claude 子代理统一用 Claude Code 自己存的登录](0058-claude-stored-login.md) | 已接受 | — |
| 0059 | [Claude 的两个权限档位互为退路](0059-claude-tier-fallback.md) | 部分修订 | 0136 |
| 0060 | [托盘识别无人持有的运行记录](0060-tray-detects-orphaned-running-work.md) | 已接受 | — |
| 0061 | [宿主配置指向固定启动器，升级不再改写宿主配置](0061-fixed-service-launcher.md) | 部分修订 | 0164 |
| 0062 | [服务统一生成成员称呼](0062-service-owned-member-names.md) | 部分修订 | 0108、0114 |
| 0063 | [CLI 共用模型池，编排替代普通任务目录](0063-cli-model-pool-and-orchestration-precedence.md) | 已接受 | 0083 |
| 0064 | [派发回执引导收取，可选派发后先等](0064-dispatch-receipts-steer-to-wait.md) | 部分修订 | 0104、0114、0131 |
| 0065 | [预置专项角色、独立开关与同难度兜底](0065-predefined-specialist-roles.md) | 部分修订 | 0068、0069、0151 |
| 0066 | [统一十分钟等待窗口，用序号区分连续等待](0066-unified-wait-window-and-call-sequence.md) | 部分取代 | 0067、0142 |
| 0067 | [按宿主后台与插话边界将等待窗口定为 270 秒](0067-wait-270s-window-and-host-background-limits.md) | 部分修订 | 0077、0114、0131、0149 |
| 0068 | [规则块只放授权，编排方法进 Skill；两档按并行写入由谁拍板区分](0068-rules-hold-authorization-skill-holds-method.md) | 部分修订 | 0073、0074、0083、0087、0091、0117、0121、0122、0133、0137、0161 |
| 0069 | [专项收敛为五个并带范围，界面制作改为普通专项，专项默认一个模型](0069-interface-seat-as-specialist-and-single-model-specialists.md) | 部分取代 | 0140 |
| 0071 | [跨平台按配置行归属连接并展示读取者](0071-cross-platform-host-readers-and-receipts.md) | 部分修订 | 0103 |
| 0072 | [Antigravity CLI 在权限放开时改用交互模式运行](0072-antigravity-interactive-runtime.md) | 部分修订 | 0078、0079、0102、0111、0114、0134、0136、0141 |
| 0073 | [开启编排后派发是默认做法，「小事」写成可判断的边界；「只负责编排」是默认关的开关](0073-dispatch-by-default-with-small-task-boundary.md) | 部分修订 | 0107、0110、0122、0133 |
| 0074 | [App 工位模型作为选择来源，Claude 原生子代理使用同系列别名](0074-app-seat-model-source-and-claude-family-aliases.md) | 部分修订 | 0087、0089、0090、0121、0151 |
| 0075 | [模型列表只用 CLI 当前列出的，与工位共用同一套名字](0075-model-lists-only-what-the-cli-lists.md) | 已接受 | — |
| 0076 | [权限档位缺省为完全放开](0076-full-permission-default.md) | 已接受 | — |
| 0077 | [Claude Code 宿主增加长等待档](0077-claude-long-wait.md) | 部分修订 | 0082、0084、0131 |
| 0078 | [启动确认屏由服务自动处理](0078-startup-confirmations.md) | 部分修订 | 0108、0141 |
| 0079 | [Antigravity 交互活动从屏幕状态行补充](0079-agy-screen-activity.md) | 部分修订 | 0102、0141 |
| 0080 | [macOS 视频小人经回环 HTTP 加载](0080-tray-video-loopback-http.md) | 已接受 | 0112、0113 |
| 0081 | [按 CLI 和模型冷却账户阻断](0081-account-cooldown-duration.md) | 部分修订 | 0090、0108、0136、0141 |
| 0082 | [长等待档只给 Claude Code 终端交互会话](0082-claude-long-wait-terminal-only.md) | 部分修订 | 0114、0131 |
| 0083 | [新增「只开会」编排档位，对服务按未开启任务编排处理](0083-meetings-only-preset.md) | 部分修订 | 0091、0135、0137、0166 |
| 0084 | [Claude Code 终端交互会话省略等待窗口时用 1500 秒](0084-claude-terminal-default-long-wait.md) | 部分修订 | 0114、0131 |
| 0085 | [隔离目录由服务创建、登记和回收，是否隔离仍由 boss 决定](0085-service-managed-isolated-dirs.md) | 部分修订 | 0092、0098、0109、0125、0139、0142 |
| 0086 | [Windows Claude Code 使用交互模式](0086-windows-claude-interactive.md) | 部分修订 | 0136 |
| 0087 | [新增「决策模型」档：服务请决策模型在用户自定义的工位里选，派发仍由 boss 发起](0087-decision-model-recommends-seats.md) | 部分修订 | 0089、0090、0093、0121、0122、0123、0142、0085、0149、0150、0153、0155、0158 |
| 0088 | [中继记录服务子进程的非预期退出，托盘据此提示宿主连接中断](0088-relay-records-service-exit-fault.md) | 部分修订 | 0096 |
| 0089 | [App 工位可配备选顺位，服务派发时按顺位取第一个可用](0089-seat-fallback-order.md) | 部分修订 | 0090、0093、0107、0108、0121、0127、0135、0150、0151、0172 |
| 0090 | [配额按额度组冷却，宿主同类 CLI 按 boss 选择处理](0090-quota-group-cooldown-and-host-cli-choice.md) | 部分修订 | 0094、0096、0108、0121、0117、0144、0150 |
| 0091 | [「只开会」档只用会议室，按档位互斥安装 Skill，主动开会改为默认关的开关](0091-meetings-only-skill-and-auto-meeting-switch.md) | 部分修订 | 0161 |
| 0092 | [无改动的隔离目录在成功结算时自动释放，续接时原位重建](0092-auto-release-untouched-isolated-dirs.md) | 已接受 | 0115、0125、0142 |
| 0093 | [「决策模型」档自定义任务工位支持同档可用候选随机选](0093-decision-seat-random-candidates.md) | 部分修订 | 0107、0108、0121、0117、0155 |
| 0094 | [Antigravity 宿主的同类 CLI 私聊任务默认由 AgentNave 启动](0094-antigravity-host-cli-defaults-to-launch.md) | 已接受 | — |
| 0095 | [Provider 终态后的进程退出宽限](0095-provider-terminal-grace.md) | 已接受 | 0104、0120 |
| 0096 | [清除宿主自身的遗留排除项，重连后消除连接中断提示](0096-auto-heal-legacy-self-exclusion-and-recovered-faults.md) | 已接受 | 0097 |
| 0097 | [中继收到终止信号视为宿主关闭，已退出的加载回执仍作证据](0097-relay-termination-signal-and-exited-tool-receipts.md) | 已接受 | — |
| 0098 | [托盘可在仓库锁与租约协议下手动删除隔离目录](0098-tray-deletes-isolated-dirs.md) | 部分修订 | 0115 |
| 0099 | [接手改为建立关联，工作区不再转移](0099-handover-links-workspaces.md) | 已接受 | 0142、0161 |
| 0100 | [由 App 卸载并默认保留任务和会议记录](0100-app-uninstall.md) | 部分修订 | 0108 |
| 0101 | [托盘逐条展示并在校验后向旧终端宿主进程发送 SIGTERM](0101-tray-stops-old-cli-copies.md) | 已接受 | — |
| 0102 | [Antigravity 交互运行采用原生状态事件](0102-agy-native-status.md) | 部分修订 | 0141 |
| 0103 | [办公室里开 agent，终端与它的工作区对应](0103-tray-embedded-terminal.md) | 部分修订 | 0105、0108、0109、0111、0113、0132、0139、0153、0170 |
| 0104 | [App 内 boss 由 App 提示收件](0104-in-app-boss-push.md) | 部分修订 | 0105、0107、0114、0139 |
| 0106 | [托盘拥有本机 CLI 用量统计与折算花费面板](0106-tray-usage-panel.md) | 部分修订 | 0129、0145 |
| 0107 | [固定档专项不再排除在小事边界外，收尾改为服务语义汇报，顺位回执自带说明](0107-specialist-scope-closing-and-fallback-note.md) | 部分修订 | 0114、0133 |
| 0108 | [支持按账号隔离运行，第一期开放 Claude](0108-multi-account-isolation.md) | 部分修订 | 0118、0121、0144、0152、0153、0170 |
| 0113 | [多 agent 聊天桌面端另立项目，AgentNave 保持以 MCP 编排为主](0113-chat-desktop-split-out.md) | 部分修订 | 0115、0139、0144、0149、0168 |
| 0114 | [Claude 与 agy 保持交互 TUI，boss 以用户身份驱动，结果靠宿主自己唤醒收取](0114-tui-runtime-like-a-user.md) | 部分修订 | 0121、0131、0133、0134、0136、0139、0141、0117 |
| 0115 | [托盘显示 Git 与 PR 状态，并提供基础 Git 操作](0115-tray-git-status-and-basic-ops.md) | 部分修订 | 0126、0139 |
| 0116 | [运行中任务长时间无实质进展时提醒 boss 一次](0116-progress-stall-reminder.md) | 部分修订 | 0139 |
| 0117 | [普通私聊派发不必先读 Skill，用法放进工具描述与回执](0117-private-dispatch-without-skill.md) | 部分修订 | 0121、0122、0161、0176 |
| 0118 | [App 添加 Claude 账号可关联已有配置目录](0118-link-existing-claude-account-dirs.md) | 已接受 | — |
| 0119 | [撤掉 Devin CLI 支持](0119-remove-devin.md) | 已接受 | — |
| 0120 | [Provider 进程答完后保留一段时间，供续接复用](0120-idle-keep-for-resume.md) | 部分修订 | 0141、0146、0171 |
| 0121 | [接入 T3 Code：T3 里由 T3 执行单独指派，AgentNave 只选工位、开会和转交](0121-t3-code-orchestration.md) | 部分修订 | 0081、0133、0137、0138、0139、0140、0143、0117、0144、0149、0150、0153、0155、0161 |
| 0122 | [并行分工并入分工协作，两个派活档共用正文和三个开关](0122-merge-split-and-parallel-presets.md) | 部分修订 | 0133、0139、0117、0155 |
| 0123 | [决策模型支持多平台与本机 System One 端点](0123-multi-decision-model-providers.md) | 部分修订 | 0149 |
| 0125 | [建隔离目录和 git worktree add 一样执行仓库的 hooks、filter 与 LFS](0125-isolated-dirs-follow-git-worktree.md) | 已接受 | — |
| 0126 | [托盘的 Git 与 PR 只显示状态，不再提供提交、推送、开 PR 等操作](0126-tray-git-status-read-only.md) | 已接受 | — |
| 0127 | [按 CLI 配置单账号并发上限，跨服务进程计数并在选位时按顺位回退](0127-per-account-concurrency-limit.md) | 部分修订 | 0139、0117、0144、0169 |
| 0128 | [派生会话显示整段对话、boss 按需读取，boss 工位按真实活动显示，派生派出的子代理挂在它下面](0128-derived-session-full-conversation.md) | 部分修订 | 0130、0139 |
| 0129 | [用量统计扩至 90 天预聚合小时桶、本机全项目归因与常用本机 Agent 自动发现](0129-usage-90d-all-agents-and-projects.md) | 已接受 | — |
| 0131 | [支持 MCP Tasks 的连接上，`wait` 以懒收取的等待任务运行](0131-wait-as-mcp-task.md) | 已接受 | 0149 |
| 0132 | [托盘只保留「结束终端」一个操作，不再区分结束与关闭](0132-single-end-terminal-action.md) | 部分修订 | 0139 |
| 0133 | [按上下文在谁手里决定谁做，一次派发交一个能单独验收的结果](0133-dispatch-by-context-and-deliverable-granularity.md) | 部分修订 | 0137、0139、0117、0176 |
| 0134 | [Windows Antigravity CLI 使用交互模式](0134-windows-antigravity-interactive.md) | 部分修订 | 0136、0141 |
| 0135 | [开会席位支持按顺位配置备选，新建会议自动切换并在 `list_members` 同步报告](0135-meeting-seat-fallbacks.md) | 部分修订 | 0137、0166 |
| 0136 | [Antigravity 只用交互模式、额度查询走 TUI，取消受限工具，隔离改由 prompt 约束](0136-agy-interactive-only-and-prompt-isolation.md) | 部分修订 | 0141 |
| 0137 | [规则块设字节上限，开会席位与成员目录改为按需取得](0137-rule-block-budget-and-on-demand-members.md) | 部分修订 | 0138、0149、0151、0155、0161、0174、0176 |
| 0138 | [T3 工位只对本机有效，派到其他机器时按那台的模型列表选](0138-t3-seats-are-per-machine.md) | 部分修订 | 0117、0153 |
| 0139 | [去掉派生会话，内嵌终端只当终端，对话界面交给宿主](0139-remove-derived-sessions-plain-terminal.md) | 部分修订 | 0144、0149、0153、0168 |
| 0140 | [评审工位收敛为三槽位并解耦审查视角，统一落入 `review-slots.json`](0140-review-slots-and-lens-decoupling.md) | 部分修订 | 0117、0172 |
| 0141 | [Antigravity 员工派发改用 ACP](0141-antigravity-runs-over-acp.md) | 部分修订 | 0143 |
| 0142 | [通用上下文传输底座](0142-structured-context-transport-base.md) | 已接受 | 0144 |
| 0143 | [二楼受控协作与高级编排层](0143-layer2-controlled-collab-and-queue.md) | 部分修订 | 0117、0144、0146、0148、0153、0160 |
| 0144 | [bot 是带人设与记忆的专项子代理，跑在干净账号里](0144-bots-on-clean-accounts.md) | 部分修订 | 0146、0147、0149、0150、0152、0153、0159 |
| 0145 | [托盘用量页显示各 CLI 的订阅额度](0145-tray-subscription-quota.md) | 部分修订 | 0150、0182 |
| 0146 | [受控通道凭据改为进程级槽位加轮间开关，并按父留子杀接通 WarmPool 复用](0146-process-scoped-worker-channel-for-warm-reuse.md) | 已接受 | — |
| 0147 | [内置可开关的总管 Bot，只出建 Bot 提议卡并按全员名单转交](0147-steward-bot.md) | 部分取代 | 0153 |
| 0148 | [Pi 员工派发改用 RPC 模式并支持运行中插话](0148-pi-runs-over-rpc-with-live-steer.md) | 已接受 | — |
| 0149 | [决策模型做成通用打分器，供 agent、选工位与记忆分类共用](0149-generic-decision-scorer.md) | 部分修订 | 0150、0161、0181 |
| 0150 | [记录每次选位并在「打分」页可视化；候选按托盘查到的额度过滤](0150-seat-pick-records-and-quota-aware-candidates.md) | 部分修订 | 0081、0155、0182 |
| 0151 | [将确定性编排规则下沉至后端并精简规则块与 Skill](0151-offload-deterministic-orchestration-rules-to-backend.md) | 部分修订 | 0155 |
| 0152 | [通用记忆由 AgentNave 管理，固定页面按大小渐进披露；关于用户的事实只收用户本人的话，做梦只写通用记忆](0152-shared-memory-and-dreaming.md) | 部分修订 | 0153、0154、0181 |
| 0153 | [专业员工跨模型保留经验，宿主负责对话](0153-specialist-identity-and-execution.md) | 部分修订 | 0154、0158、0159、0160、0162、0168、0175、0181 |
| 0154 | [消息级真增量做梦、自然记忆写法、统一一层分层与托盘透明审计](0154-incremental-auditable-dreaming.md) | 已接受 | 0181 |
| 0155 | [决策模型前置为全局「谁来挑工位」，两张工位表合成一张，升级时工位按新用户重来](0155-decision-model-in-front-and-one-seat-catalog.md) | 部分修订 | 0158、0160、0166、0182 |
| 0156 | [PR CI 只在 Linux 上跑，macOS 与 Windows 改为本机定向验证](0156-pr-ci-linux-only-local-platform-checks.md) | 已接受 | — |
| 0157 | [main 上的 macOS 检查改用维护者 Mac 上的自托管 runner](0157-self-hosted-macos-runner-for-main-checks.md) | 已接受 | — |
| 0158 | [工位按方向与难度选，专业员工可关闭主动匹配](0158-direction-orthogonal-seat-picking-and-specialist-switch.md) | 部分修订 | 0159 |
| 0159 | [专业员工只用自己的固定工位，与普通工位互不相通](0159-specialists-run-on-their-own-seat.md) | 已接受 | 0162 |
| 0160 | [按任务授权的三级蜂群核心](0160-task-scoped-three-tier-swarm.md) | 部分修订 | 0161、0167、0176、0178 |
| 0161 | [T3 子 Boss 统一选位与专业员工叶子化，及路由 Skill 渐进披露](0161-t3-sub-boss-specialist-and-routing-skill.md) | 部分修订 | 0167、0178 |
| 0162 | [专业员工 Skill 与本地 MCP 共享库](0162-specialist-skill-and-mcp-library.md) | 已接受 | 0163、0175 |
| 0163 | [Agent 按本机清单为专业员工挑选 CLI 已有的 Skill 与 MCP](0163-agents-pick-cli-skills-and-mcps-from-app-inventory.md) | 已接受 | — |
| 0164 | [中继跟随 App 当前版本，宿主会话不重连也能换用新服务](0164-relay-follows-active-version.md) | 已接受 | 0181 |
| 0165 | [合并「主助手」与「客户端与环境」为「应用」页，并将新手引导减为两步](0165-merge-apps-settings-and-two-step-onboarding.md) | 已接受 | 0167 |
| 0166 | [开会席位可固定模型，编排相关设置并成一页并改完即存](0166-orchestration-page-and-pinned-meeting-seats.md) | 部分修订 | 0167、0172 |
| 0167 | [统一主管、组长、员工称呼和舰队模式入口](0167-supervisor-team-lead-and-fleet-mode.md) | 已接受 | — |
| 0168 | [办公室按任务只读展示执行过程](0168-read-only-office-task-timeline.md) | 已接受 | — |
| 0169 | [办公室按直属关系显示，完整小人数独立设置](0169-office-desk-limit.md) | 已接受 | 0173 |
| 0170 | [账号登录弹窗改为原生界面优先、内嵌终端作后备](0170-native-account-login-dialog.md) | 已接受 | — |
| 0171 | [Codex 与 Claude 共用一个 `fast` 选项，默认不开，只在有依据的模型上可用](0171-one-fast-option-for-codex-and-claude.md) | 已接受 | — |
| 0172 | [评审独立成页，自动定深与跨系列优先分别设置](0172-review-depth-and-family.md) | 已接受 | — |
| 0173 | [环绕视图有机芯、潮汐与扇形三套主题，线性视图只有一套](0173-office-themes.md) | 已接受 | — |
| 0174 | [`list_members` 默认总览精简，按工位与平台按需展开](0174-list-members-slim-overview-and-on-demand-expansion.md) | 已接受 | 0175 |
| 0175 | [主管问完后一次提议整位专业员工](0175-propose-a-whole-specialist.md) | 部分修订 | 0177 |
| 0176 | [AGN 新派任务必填工作标题](0176-required-task-titles.md) | 已接受 | — |
| 0177 | [从职责创建专业员工，创建时确定固定工位](0177-specialist-creation-defaults.md) | 已接受 | — |
| 0178 | [自动选组长按带队职责确定通用工位](0178-team-lead-seat-direction.md) | 已接受 | — |
| 0180 | [去掉对话内 MCP 运行卡片](0180-remove-mcp-run-card.md) | 已接受 | — |
| 0181 | [用设置开关控制内置扩展](0181-optional-built-in-extensions.md) | 已接受 | — |
| 0182 | [菜单栏只回答谁在干活，等答复和失败不提醒用户](0182-quiet-menu-bar-panel.md) | 已接受 | — |
| 0183 | [正式接入内置 OpenCode 与通用自定义 ACP CLI](0183-generic-acp-and-opencode.md) | 已接受 | — |

## 已取代或撤销

| 编号 | 标题 | 取代或撤销它的 |
| --- | --- | --- |
| 0001 | [执行运行时边界](0001-execution-runtime-boundary.md) | 0002 |
| 0005 | [由主控 Agent 导演的公共发言区与独立工作台](0005-director-controlled-discussion-rooms.md) | 0006 |
| 0009 | [核心与工作室合为一个发行包，保留两个入口](0009-single-package-two-entry-points.md) | 0016 |
| 0011 | [被派出的 CLI 只能使用零工具 AgentNave 服务](0011-disable-nested-orchestration.md) | 0031 |
| 0020 | [首次预填各 CLI 的主力模型](0020-prefill-main-model-defaults.md) | 0028 |
| 0023 | [私聊续接改为显式开启](0023-explicit-desk-continuation.md) | 0025 |
| 0070 | [Devin 改用 ACP 运行](0070-devin-runs-over-acp.md) | 0119 |
| 0105 | [Codex 内嵌终端改用私有 app-server 与结构化推送](0105-codex-app-server-terminal-push.md) | 0139 |
| 0109 | [派生会话是开在 App 终端里的子代理](0109-in-app-derived-sessions.md) | 0139、0117 |
| 0110 | [写作所需的上下文已全在 boss 手里时，定稿由 boss 自己写](0110-boss-writes-when-holding-context.md) | 0133 |
| 0111 | [托盘为 CLI 会话自绘对话视图，按 CLI 选驱动协议](0111-self-drawn-conversation-view.md) | 0113 |
| 0112 | [手机经 Tailscale 访问托盘的远程入口](0112-mobile-remote-via-tailscale.md) | 0113 |
| 0124 | [派生会话空闲时结束进程、随时可续，随 boss 关闭，在办公室单独成区](0124-derived-session-lifecycle.md) | 0139 |
| 0130 | [派生会话拥有独立派生办公室，左栏收敛为两层，父办公室改在 boss 旁列出派生](0130-derived-office-and-boss-side-list.md) | 0139 |
