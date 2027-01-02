# AgentNave：会话与审核

[English](studio.md) | **中文**

任务、协作、历史与审核统一由 `agentnave-mcp` 提供，不再区分核心与工作室入口。既有数据根、会话 ID 和历史格式保持不变；见 [ADR-0016](adr/0016-single-core-and-mcp-entrypoint.md)。

## 工具

| 工具 | 说明 |
| --- | --- |
| `start_agent` | 私聊任务从 `tasks` 数组派出，结果只回给主管。可多项一次派发。单项可用原生 `session_id` 续接，省略 `title` 时从简报首行生成 |
| `run_round` | 不带 `group_id` 时用 `title`、2–7 个 `members`、`cwd`（可选 `review`、`isolated`）开会，返回的 `group_id` 就是会话 ID；带 `seats` 跑一轮，不带 `seats` 发主持人发言；`forward` 把已完成消息转入会议室 |
| `wait`、`cancel` | 同时接受任务 `invocation_id` 与轮次 `round_id`；某席失败或受阻而其他席仍在跑时返回一次 `seat_lost`（不交付答案，可用 `run_round` 的 `retry_seats` 在本轮补跑）；审核会议中轮次返回 `review_needed`，席位状态出现 `pending_review`、`private` |
| `decide_answers` | `round_id` + `{seat_id: publish/private}`，整批校验并保存后生效 |
| `list`、`read_conversation` | 列出句柄与会话；按 App 的方式读回一个会话的最终消息 |
| `list_members` | 只读目录工具（[ADR-0174](adr/0174-list-members-slim-overview-and-on-demand-expansion.md)）；无参返回任务/讨论可用平台名、紧凑工位与评审摘要（含候选/可用数、选法、`native` 交还模型与不可用原因/替代）、`review_settings`、会议及专业员工，默认省略顶层账号、权限与模型明细；传 `seat` 确定性展开单个工位或评审槽位的全部候选、顺序/权重与恢复时间；传 `provider` 展开单平台详情或 `"all"` 按平台合并返回全部平台详情（含模型、努力档、默认、`any_model`、账号、权限、允许与冻结/冷却状态），`seat` 与 `provider` 互斥 |
| `handoff` | 只在用户要求时把本聊天的整个工作区交给另一个主管聊天：`release=true` 交出（可附交接说明），不带参数列出待接手的工作区，`workspace_id` 认领；认领后老主管的 `start_agent`、`run_round` 与 `handoff` 被拒绝，交接前的待审答案仍由它在原服务里用 `decide_answers` 决定，原服务正常退出时未决回答按不公开处理，崩溃或被强行终止后新主管才能决定（[ADR-0033](adr/0033-boss-workspace-handover.md)） |

标题在创建时给出，之后只在 App 中改名；MCP 不提供改名工具。中继空闲探测使用的 `list_invocations` 仍可调用，但不在工具列表中（[ADR-0024](adr/0024-consolidated-tools-and-private-review.md)）。

旧版的 `open_discussion`、`start_discussion_turn`、`decide_discussion_turn`、`decide_discussion_round`、`mark_discussion_absent`、`continue_discussion`、`reset_discussion_seat`、`open_workbench` 已移除：点名发言由串联轮取代，盲答揭晓由并联轮加审核取代，缺席自动记录，失败后的会话不确定由游标规则自动新开，换身份请新建会议。

## 一场会议怎么跑

1. `run_round(title, members, cwd, review=true)` 开会（省略 `members` 时按 App 的开会席位开会）；用户在 App 中观看，参会 CLI 只接收公开条目。
2. 需要时 `run_round(group_id, prompt)` 以主持人身份开场；`run_round(group_id, seats, order, prompt, instructions)` 出题。并联轮里所有人同时独立作答；串联轮按名单依次作答、后者看得到前者。私密指令只发给对应席位。
3. `wait` 对轮次返回 `review_needed` 时，用返回的 `output`、`attachment_path` 或 `read_conversation` 查看待审回答，再 `decide_answers`。并联轮全员结束后一起审，全部决定后按名单一次公开；串联轮逐席审，决定后才轮到下一席。
4. 选择 `private` 的回答不进入会议室，也不会进入任何其他席位的输入；它留在主管与该席之间，App 显示为该工位给主管的「🔒 未公开」回复。该席自己的原生会话仍记得它，下一次轮到它时会被告知这一回答未公开。失败、受阻、取消自动记为缺席，不需审核。
5. 有待审回答时不能开新轮次或发主持人消息。`cancel(round_id)` 与服务退出时，已决定公开的回答照常公开，未决定的按不公开处理。
6. 收齐本场轮次结果并处理完审核后，主管用 `run_round(group_id, prompt="会议总结\n\n" + 总结正文)`，不带 `seats`，将给用户的同一份总结保存成会议发言；收到保存成功回执后再回复用户。总结直接进入 App 消息列表，可沿用语音摘要播报。

不审核（`review=false`）时，成功回答按并联／串联规则自动提交，历史照常保存。

`start_agent` 使用 task 配置，会议每席使用 discussion 配置。未传 model／effort／其他 options 时套用 App 中的组员默认值，仍无档位时按 App 探测到的 CLI 自身默认档位补上（[ADR-0042](adr/0042-pass-cli-default-effort.md)）；显式参数优先，但模式模型名单与生效努力档位范围仍强制执行；模型名单非空、没有默认模型且调用方未传 model 时，拒绝并列出允许模型。续接同样现读并套用默认值。创建会议回执的各席另含 model、effort（未配置时省略）与 `defaults_applied`（`start_agent` 成功启动回执仅在自动隔离、废弃别名等实质变更，或续接沿用了上一轮的档位、`fast` 时返回 `defaults_applied`）。模式缺失表示不限制，空模式对象表示禁止全部席位；宿主排除集合不限制 discussion，但 discussion 的组员名单仍生效。配置损坏时任务、会议与AgentNave Provider 查询都直接返回 App 修复错误，不提示修改调用参数。`show_permitted` 每次现读 discussion 是否允许该 CLI；文件缺失或 discussion 不受限时为 true。

`wait(include_output=false)` 可只读状态，省略回答与运行尾部；已结束的结果照常领取、不再重复返回，回执的 `omitted_note` 说明怎样凭编号补读；默认 true 交付正文，超过回执预算的长文可从 `attachment_path` 读取。审核只控制条目公开，不回滚文件修改或清除作者原生记忆。同一服务内，会议席位与普通任务不能同时续接同一 Provider 的同一原生会话。轮次驱动或写盘失败时，轮次状态为 failed 并附 error，不等同于正常编排结束的 finished。

## 隔离席位

普通讨论默认保留原生环境，通过 prompt 约定资料范围和只读操作，具体见 [Skill 的讨论范围与回复](../skills/agn-manager/references/studio.md#discussion-scope-and-replies)。AgentNave 不从工具层面禁用席位的工具，也不往会议 prompt 里自动加约束；席位不得做的事由主管写进 prompt（ADR-0136）。用户明确要求 AgentNave 准备独立席位目录时，才使用 `isolated`；不因“各自答”或“只看给定材料”自动隔离。

`isolated=true` 时，AgentNave在会话目录下为每席创建独立空目录，调用方的 `cwd` 被忽略；席位照常套用 App 权限档位与默认 options。席位选项只接受 `model`、`effort`（Pi、DeepSeek 另可选 `provider`），其他选项拒绝。会议（隔离与否）都可包含被 `AGENTNAVE_EXCLUDED_PROVIDERS` 排除的 CLI，包括宿主自己的 CLI；排除项只约束 `start_agent`。旧会议续开时会剔除已退休的席位选项，包括 `restricted_tools`、Claude 的 `interactive` 与 agy 的 `interactive`、`print_timeout`、`disable_slash_commands`、`project`。原隔离席位按新开隔离席位的规则补套 App 设置。

独立目录不清除旧会话历史，也不禁止 CLI 加载用户级的原生规则或上下文文件，不等于操作系统沙箱。需要排除旧历史时使用新会话。私密指令只保证不被直接转发，席位若在回答中复述，会随公开回答传播，审核时应留意。

## 可见性

| 区域 | 可见内容 |
| --- | --- |
| 参会 CLI | 自己的原生会话、尚未收到的条目及其附件、本轮任务与自己的私密指令 |
| `read_conversation` | 与 App 相同的最终消息时间线（任务含原生会话 ID），`include_private=true` 另含私密指令与不公开回答；只给主管 |
| 数据目录 | 完整会话状态；只给主管 |

改名与清理会话记录在托盘 App 的办公室里进行。

## 保存与恢复

数据根默认 `~/.agentnave`，可用 `AGENTNAVE_DATA_DIR` 指定绝对路径；首次保存会话时才创建。会话保存在数据根的 `agentnave.db`（SQLite），每个会话一把 `locks/<会话ID>.lock` 文件锁；不读取旧版本的会话目录，见 [ADR-0026](adr/0026-sqlite-conversation-store.md)。新任务与会议保存创建者的 `host`、`host_source` 与主管聊天身份 `manager_session`，后续接手不改写创建归属；旧记录缺失时兼容读取为 null／unknown／null。`start_agent`、`run_round` 的 `manager_session_id` 用宿主当前聊天 ID，同一聊天全部调用沿用，新聊天换值；宿主不公开原生 ID 时，主管为该聊天生成一次 UUID 并复用。省略时先读逐聊天注入的 `AGENTNAVE_HOST_SESSION_ID`，再读宿主给本服务进程的原生会话 ID（目前只有 Claude Code 的 `CLAUDE_CODE_SESSION_ID`；Codex 不给 MCP 进程传 `CODEX_THREAD_ID`），仍未知则拒绝调用。服务把宿主与原始 ID 确定性散列为带 `s-` 前缀的分组键，不保存原始 ID；见 [ADR-0017](adr/0017-manager-chat-session-identity.md)。视图快照与 live 会话摘要带同样归属，live 顶层另带当前服务的 `connection_id` 与开始时间，连接 ID 不用于聊天归并。

每次写入前取锁并在锁内重读数据库状态；运行中的轮次／任务、待审回答及未成功落盘的回写持续持锁，全部回写完成且空闲后释放，并清除写入缓存。持锁期间其他服务可读，在 `list` 中显示 `writable=false`，写入或续接直接报错；空闲后其他服务可取得同一把锁继续写入。若会话已被删除，下次写入会遗忘该会话并返回未知会话错误，不会重建历史。已知主管身份时，子 CLI 原生续接只自动关联本主管的任务记录，不能通过 `conversation_id` 并入另一主管的记录；无归属的旧记录仍可读取，用原生 `session_id` 续接时创建当前主管的新记录。

重启后会议按保存的条目、席位会话与游标继续；续轮与主持人发言须与创建归属一致（身份来自参数或逐聊天注入），无归属的旧会议只读，需新建会议；运行中的席位记为中断并在下次新开会话补全条目，被中断的轮次不续跑。崩溃时停在待审的回答仍可用 `decide_answers` 决定。运行中的任务记为中断，旧 `invocation_id` 不恢复，原生 `session_id` 保留。

会话没有“结束”状态，主管也不删除会话；清理由用户在托盘 App 的办公室里右键进行。旧版本写入的 `archived` 字段读取时忽略。

托盘应用所需的数据由AgentNave写出：数据库 `views` 表中的视图快照，以及有工作运行时数据根下 `live/` 中的运行文件（结束即删除）；见 [ADR-0008](adr/0008-tray-app-reads-studio-snapshots.md)。

## 托盘应用

托盘 App 的介绍与安装见 [README](../README.md)，从源码构建与预览见 [CONTRIBUTING](../CONTRIBUTING.md)。界面行为以 App 本身为准，边界与合同见[架构与边界](context/architecture.md)。

## 按需读取会议内容

主持发言可用 `checkpoint=true` 标记，新开或重置的席位从最近检查点接收已提交消息。长条目折叠后，如果提示提供附件，席位可用普通文件工具打开 `INDEX.md`，按条目引用读取章节原文。附件只包含本次发给该席位的已提交条目。附件不可用时，席位可请主管补发所需章节。

主管用 `read_conversation` 查询目录、产物账本、指定章节或行区间，或搜索本工作区与直接认领的来源。待审回答、未公开回答和私密指令不进入搜索与切片转发。`refs` 读取的正文超出单页预算时拆成按行连续的片段并以 `cursor` 分页，不截断。已有的私有时间线读取方式继续用于审核。
