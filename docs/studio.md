# AgentNave：会话与审核

任务、协作、历史与审核统一由 `agentnave-mcp` 提供，不再区分核心与工作室入口。既有数据根、会话 ID 和历史格式保持不变；见 [ADR-0016](adr/0016-single-core-and-mcp-entrypoint.md)。

## 工具

| 工具 | 说明 |
| --- | --- |
| `start_agent` | 私聊任务，结果只回给 boss；另接受 `title`、`conversation_id`、`role`、`access` 与 `forward`，自动保存为私有任务会话，默认开新线程，传 `session_id` 续接原线程；`access` 只记录 |
| `run_round` | 不带 `group_id` 时用 `title`、2–7 个 `members`、`cwd`（可选 `review`、`isolated`）开会，返回的 `group_id` 就是会话 ID；带 `seats` 跑一轮，不带 `seats` 发主持人发言；`forward` 把已完成消息转入会议室 |
| `wait`、`cancel` | 同时接受任务 `invocation_id` 与轮次 `round_id`；某席失败或受阻而其他席仍在跑时返回一次 `seat_lost`（不交付答案，可用 `run_round` 的 `retry_seats` 在本轮补跑）；审核会议中轮次返回 `review_needed`，席位状态出现 `pending_review`、`private` |
| `decide_answers` | `round_id` + `{seat_id: publish/private}`，整批校验并保存后生效 |
| `list`、`read_conversation` | 列出句柄与会话；按 App 的方式读回一个会话的最终消息 |
| `list_members` | 只读组员工具；每次现读 `members.json`，以一份 `members` 返回生效配置，模式差异由行内 `modes` 标明，参数问题由 `error` 报告；传 `provider` 时另返回该 CLI 的 `permitted`、`show_permitted` 与支持参数 |
| `handover` | 只在用户要求时把本聊天的整个工作区交给另一个 boss 聊天：`release=true` 交出（可附交接说明），不带参数列出待接手的工作区，`workspace_id` 认领；认领后老 boss 的 `start_agent`、`run_round` 与 `handover` 被拒绝，交接前的待审答案仍由它在原服务里用 `decide_answers` 决定，原服务正常退出时未决回答按不公开处理，崩溃或被强行终止后新 boss 才能决定（[ADR-0033](adr/0033-boss-workspace-handover.md)） |

标题在创建时给出，之后只在 App 中改名；MCP 不提供改名工具。中继空闲探测使用的 `list_invocations` 仍可调用，但不在工具列表中（[ADR-0024](adr/0024-consolidated-tools-and-private-review.md)）。

旧版的 `open_discussion`、`start_discussion_turn`、`decide_discussion_turn`、`decide_discussion_round`、`mark_discussion_absent`、`continue_discussion`、`reset_discussion_seat`、`open_workbench` 已移除：点名发言由串联轮取代，盲答揭晓由并联轮加审核取代，缺席自动记录，失败后的会话不确定由游标规则自动新开，换身份请新建会议。

## 一场会议怎么跑

1. `run_round(title, members, cwd, review=true)` 开会；用户在 App 中观看，参会 CLI 只接收公开条目。
2. 需要时 `run_round(group_id, prompt)` 以主持人身份开场；`run_round(group_id, seats, order, prompt, instructions)` 出题。并联轮里所有人同时独立作答；串联轮按名单依次作答、后者看得到前者。私密指令只发给对应席位。
3. `wait` 对轮次返回 `review_needed` 时，用 `read_conversation` 或返回的 `output` 查看待审回答，再 `decide_answers`。并联轮全员结束后一起审，全部决定后按名单一次公开；串联轮逐席审，决定后才轮到下一席。
4. 选择 `private` 的回答不进入会议室，也不会进入任何其他席位的输入；它留在 boss 与该席之间，App 显示为该工位给 boss 的「🔒 未公开」回复。该席自己的原生会话仍记得它，下一次轮到它时会被告知这一回答未公开。失败、受阻、取消自动记为缺席，不需审核。
5. 有待审回答时不能开新轮次或发主持人消息。`cancel(round_id)` 与服务退出时，已决定公开的回答照常公开，未决定的按不公开处理。
6. 收齐本场轮次结果并处理完审核后，boss 用 `run_round(group_id, prompt="会议总结\n\n" + 总结正文)`，不带 `seats`，将给用户的同一份总结保存成会议发言；收到保存成功回执后再回复用户。总结直接进入 App 消息列表，可沿用语音摘要播报。

不审核（`review=false`）时，成功回答按并联／串联规则自动提交，历史照常保存。

`start_agent` 使用 task 配置，会议每席使用 discussion 配置。未传 model／effort／其他 options 时套用 App 中的组员默认值，仍无档位时按 App 探测到的 CLI 自身默认档位补上，记为 `effort (CLI default)`（[ADR-0042](adr/0042-pass-cli-default-effort.md)）；回执 `defaults_applied` 列出补齐的键；显式参数优先，但模式模型名单与生效努力档位范围仍强制执行；模型名单非空、没有默认模型且调用方未传 model 时，拒绝并列出允许模型。续接同样现读并套用默认值。创建会议回执的各席另含 model、effort（未配置时省略）与 `defaults_applied`。模式缺失表示不限制，空模式对象表示禁止全部席位；宿主排除集合不限制 discussion，但 discussion 的组员名单仍生效。配置损坏时任务、会议与AgentNave Provider 查询都直接返回 App 修复错误，不提示修改调用参数。`show_permitted` 每次现读 discussion 是否允许该 CLI；文件缺失或 discussion 不受限时为 true。

`wait(include_output=false)` 可只读状态，省略回答与运行尾部；默认 true 保持返回正文，待审或已结束的答案均能再次读取。审核只控制条目公开，不回滚文件修改或清除作者原生记忆。同一服务内，会议席位与普通任务不能同时续接同一 Provider 的同一原生会话。轮次驱动或写盘失败时，轮次状态为 failed 并附 error，不等同于正常编排结束的 finished。

## 隔离席位

普通讨论默认保留原生环境，通过 prompt 约定资料范围和只读操作，具体见 [Skill 的讨论范围与回复](../skills/agentnave-manager/references/studio.md#讨论范围与回复)。仅在用户明确要求工具层面限制访问时使用 `restricted_tools`；用户同时明确要求AgentNave准备独立席位目录时，才使用 `isolated`。不因“各自答”或“只看给定材料”自动隔离。

`isolated=true` 时，AgentNave在会话目录下为每席创建独立空目录，并给每席加上 `restricted_tools`；调用方的 `cwd` 被忽略；仅套用 model／effort 默认值（Pi 另可套用 provider），跳过其他默认 options，回执不列出被跳过的键；调用方显式非法选项仍拒绝。席位选项只接受 `model`、`effort`（Pi 另可选 `provider`）。会议（隔离与否）都可包含被 `AGENTNAVE_EXCLUDED_PROVIDERS` 排除的 CLI，包括宿主自己的 CLI；排除项只约束 `start_agent`。

各 CLI 的原生限制（下列版本已核对本机帮助与受限调用；精确参数以 Adapter 为准，版本或配置变化后复核受影响项）：

| CLI | 原生限制 | 边界 |
| --- | --- | --- |
| Claude Code 2.1.295 | safe-mode、空 tools、strict-mcp-config、disable-slash-commands | 保留会话持久化；管理员策略仍可能生效 |
| CodeBuddy Code 2.142.0 | 空 tools、strict-mcp-config、显式空 MCP 配置、拒绝 mcp__* | 通过自己的 Claude-compatible resume 续接；不使用 Claude 专属 safe-mode 参数。空 tools 与仅启用 Read 的初始化清单都列出全部工具；实际读取以调用记录和文件内容核对 |
| Codex CLI（本机桌面版 0.162.0-alpha.17.2） | ignore-user-config、关闭 shell/unified_exec/view_image/apps/multi_agent、禁用 web search、只读 sandbox 与 never approval | 保留认证与会话；不加载用户 MCP 配置。受限初次调用与续接均成功，本地读取和终端工具不可用，其他框架工具仍存在 |
| Antigravity CLI 1.5.18 / 1.5.19 | 默认 Agent，`--settings` 传入不落盘的 `permissions.deny`（command、read_file、write_file、read_url、execute_url、download_url、mcp 全量通配）、关闭非工作区访问与 slash commands、开启终端沙箱与 sandbox | --conversation 按本席 ID 续接且规则持续生效，不改写 settings.json；不用自定义 Agent（1.5.17 起按高倍率扣额）。1.5.18 实测文件读写、终端命令、MCP 工具调用及派生子代理读文件均被拒绝且正常返回结果；但工具声明仍在上下文，且 1.5.18 实测与 1.5.19 离线核验显示未走权限表的内置工具（`search_web`、`list_resources`/`read_resource`、`generate_image`、`schedule`、`invoke_subagent` 等）仍可执行，非空 `cwd` 也会加载项目规则（含 `@[label](path)` 文件引用）、hooks 与 `.agents/agents/*.md`。需要目录隔离时使用独立空目录或 `isolated=true`，见 [CLI 参考](../skills/agentnave-manager/references/antigravity.md#显式受限工具) |
| Grok CLI 1.0.46 | 空 tools、deny `*`、no-subagents、disable-web-search、permission-mode dontAsk | 工具定义仍包含 read_file 等工具；本次真实读取被 deny 规则拒绝，不能把限制执行说成移除定义。当前受限参数不禁用 MCP 连接 |
| Pi Coding Agent 1.1.0 | no-tools、no-extensions、no-mcp、no-skills、no-prompt-templates | 当前配置仍自动加载工作目录中的 AGENTS.md；同一 session_id 跨 cwd 续接失败，需回原目录续接 |

独立目录和工具限制不清除旧会话历史，也不统一禁止加载原生规则或上下文文件，不等于操作系统沙箱。切换受限配置不能把已接收外部材料的会话变成新的独立作答；需要排除旧历史时使用新会话。私密指令只保证不被直接转发，席位若在回答中复述，会随公开回答传播，审核时应留意。

## 可见性

| 区域 | 可见内容 |
| --- | --- |
| 参会 CLI | 自己的原生会话、尚未收到的条目、本轮任务与自己的私密指令 |
| `read_conversation` | 与 App 相同的最终消息时间线（任务含原生会话 ID），`include_private=true` 另含私密指令与不公开回答；只给 boss |
| 数据目录 | 完整会话状态；只给 boss |

改名与清理会话记录在托盘 App 的办公室里进行。

## 保存与恢复

数据根默认 `~/.agentnave`，可用 `AGENTNAVE_DATA_DIR` 指定绝对路径；首次保存会话时才创建。会话保存在数据根的 `agentnave.db`（SQLite），每个会话一把 `locks/<会话ID>.lock` 文件锁；不读取旧版本的会话目录，见 [ADR-0026](adr/0026-sqlite-conversation-store.md)。新任务与会议保存创建者的 `host`、`host_source` 与 boss 聊天身份 `manager_session`，后续接手不改写创建归属；旧记录缺失时兼容读取为 null／unknown／null。`start_agent`、`run_round` 的 `manager_session_id` 用宿主当前聊天 ID，同一聊天全部调用沿用，新聊天换值；宿主不公开原生 ID 时，boss 为该聊天生成一次 UUID 并复用。省略时先读逐聊天注入的 `AGENTNAVE_HOST_SESSION_ID`，再读宿主给本服务进程的原生会话 ID（目前只有 Claude Code 的 `CLAUDE_CODE_SESSION_ID`；Codex 不给 MCP 进程传 `CODEX_THREAD_ID`），仍未知则拒绝调用。服务把宿主与原始 ID 确定性散列为带 `s-` 前缀的分组键，不保存原始 ID；见 [ADR-0017](adr/0017-manager-chat-session-identity.md)。视图快照与 live 会话摘要带同样归属，live 顶层另带当前服务的 `connection_id` 与开始时间，连接 ID 不用于聊天归并。

每次写入前取锁并在锁内重读数据库状态；运行中的轮次／任务、待审回答及未成功落盘的回写持续持锁，全部回写完成且空闲后释放，并清除写入缓存。持锁期间其他服务可读，在 `list` 中显示 `writable=false`，写入或续接直接报错；空闲后其他服务可取得同一把锁继续写入。若会话已被删除，下次写入会遗忘该会话并返回未知会话错误，不会重建历史。已知 boss 身份时，子 CLI 原生续接只自动关联本 boss 的任务记录，不能通过 `conversation_id` 并入另一 boss 的记录；无归属的旧记录仍可读取，用原生 `session_id` 续接时创建当前 boss 的新记录。

重启后会议按保存的条目、席位会话与游标继续；续轮与主持人发言须与创建归属一致（身份来自参数或逐聊天注入），无归属的旧会议只读，需新建会议；运行中的席位记为中断并在下次新开会话补全条目，被中断的轮次不续跑。崩溃时停在待审的回答仍可用 `decide_answers` 决定。运行中的任务记为中断，旧 `invocation_id` 不恢复，原生 `session_id` 保留。

会话没有“结束”状态，boss 也不删除会话；清理由用户在托盘 App 的办公室里右键进行。旧版本写入的 `archived` 字段读取时忽略。

托盘应用所需的数据由AgentNave写出：数据库 `views` 表中的视图快照，以及有工作运行时数据根下 `live/` 中的运行文件（结束即删除）；见 [ADR-0008](adr/0008-tray-app-reads-studio-snapshots.md)。

## 托盘应用（预览）

宿主接入后端由 App 管理用户级 MCP 与配套 Skill（[安装路径与手动方式](installation.md#3-register-the-mcp-server)）。启动/刷新自动为已有条目补宿主标识并修复缺失 launcher；新增接入、移除和入口切换走带操作请求头的 POST，GET 只读。宿主配置与 Skill 文件的备份分开计数，各保留最近 30 份，写后仅在文件仍等于本次写入字节时回滚，否则保留外部新内容并报告冲突；项目级配置不改；本服务的 Skill 只由 App 管理，路径上的其他副本备份后替换（[ADR-0036](adr/0036-app-owns-service-skills.md)）。`/app/hosts` 提供配置、Skill 与实测状态。宿主加载与真实调用须另行验收，配置成功不代表模型可用。见 [ADR-0015](adr/0015-app-host-integration.md)。

`apps/tray` 是可查看并清理会话记录的桌面应用（带菜单栏图标）（Tauri 2，目前先支持 macOS），不必启动 MCP 服务即可查看数据根中全部宿主的会话。菜单栏图标的 N 后面以「=数字」显示正在运行的子代理数，空闲时不显示；数字变化时 N 的圆点落下一次，数字字体可在常规设置选 Futura、Baskerville 斜体、American Typewriter 或 Marker Felt，由 App 用 macOS 系统字体现场绘制，仓库不带字体或字形图片；Windows 托盘只显示 N。悬停提示写明运行数。左键点击图标弹出 480×640 的面板，最多列出 5 个 boss：先是有工作在进行的，然后按最近更新补足，只要还有记录就不会空着。每个 boss 一张卡片：卡头是 boss（小人头像、项目名、工位与会议室数、状态和更新时间），下面是它的工位格（macOS 图标式圆角头像、模型名旁的 CLI 文字标签、角色与状态原文）和会议室行（轮次与在座者）。有工作在进行的 boss 显示为卡片，其余折成底部「空闲」区的一行（左边是 boss 的小人，右边是最多 8 个不重复的工位头像）；最近工作过的一个永远是卡片，直到别的 boss 开始工作才顶替它。卡片里先列工作中的工位（最多 8 个），再按最近活动列其余工位（最多 4 个，不分状态）。会议室只列一场：进行中的，没有则最近结束的；正在收听的会议室另外保留。待审回答只是短暂过程，面板、菜单栏和主窗口的办公室都不单独显示待审数（会话消息里仍标「待 boss 审核」）；主窗口工位同样按 30 分钟进入休息；主窗口工位卡左上角是访问声明与当前状态，下方依次是模型名、CLI 与角色，说话气泡放在卡片右上角、boss 头顶，不压住头部。模型名默认去掉供应商路径（如 opencode-go/deepseek-v4.1-flash 写作 deepseek-v4.1-flash），可在设置「外观」页改为完整名称，各窗口共用这一选择。作答的工位写「会议里已作答」。点工位或会议室直接打开主窗口对应位置。页脚是「打开 AgentNave」、设置图标和「退出」。没有 boss 时区分尚无数据与记录已清理。

主窗口默认页为 `/chat/`，左侧是工作区（boss 会话）列表，中间是该工作区的办公室（[ADR-0018](adr/0018-office-workspace-desks-and-meeting-rooms.md)），右侧是对话栏。工作区标题取本聊天第一个会话的标题，之后不随新会话改变；第一个标题是未起名的「<CLI> 任务」时顺延到下一个，都没有时用项目名（取会话工作目录的文件夹名，Agent worktree 归到所在仓库）。项目名不是标题时显示在副标题里。三栏之间的分隔线可拖动调宽：工作区列表占窗口宽度 14%–28%，对话栏 22%–42%，双击恢复默认，宽度会记住；办公室右边缘的按钮收起或展开对话栏，点工位或会议室时自动展开。办公室是手绘场景：boss 办公室里 boss 坐在电脑前，桌上放待审回答；每个工位（「模型 · CLI · 角色」）常驻，人物和笔记本盖子上的标志都按模型家族选取，没有对应形象的模型用默认形象和终端标志，DeepSeek Harness 的 boss 与工位例外，用 DeepSeek 的形象；请求时没指定模型、CLI 也没回报的工位显示「默认模型」。工位按最新在前排列，用人物神态和一行文字标出私聊处理中、去开会、待审、失败、空闲或打盹；空闲的工位保持清醒，直到办公室在它之后又开出新工位（同一会议室的席位不算）才打盹，与宿主同类的工位标「仅开会」。boss 办公室占满一行，boss 居中，左侧「私聊」按进行中优先列出私聊工位（不含会议席位）并标出处理中、失败等状态，右侧「会议」按进行中优先列出会议室并标出待审，点一条切到对应工位或会议室。进行中的会议室在其下方通栏画出会议桌，席位人物与工位人物同样大小，人物会从工位走到席位；结束的会议室只留在「会议」列表里。任务刚完成的工位短暂显示完成神态；角色画了可选的沮丧、走路帧时，失败显示沮丧神态，去开会时迈步走过去。右侧对话栏默认和点 boss 办公室时都显示目录，一场会议或一次私聊任务一张卡片，工作区交接写在目录里；点卡片、工位或会议室进入对应的聊天流：boss 在右、员工在左，消息头写明「谁 对 @谁 做什么」，`@boss`、`@all` 是仅有的保留称呼，私密指令带锁、只给一席，待审回答写「等 boss 审核」，部分席位作答时注明本轮回答者，被丢弃的回答折叠，转发显示「↪ 转发自 …」并可跳到来源，更早的消息超出上限时注明省略条数。底部动态条显示最近一件事。主窗口与面板支持跟随系统、浅色和深色三种外观。人物动画只用变换和透明度，窗口隐藏或最小化时一律暂停，不在前台时默认暂停（通用设置「窗口失焦时小人暂停」可关闭；开启「用电池时小人不动」后，用电池时仍暂停），系统要求减少动态效果时只切换状态。办公室和设置共用顶部导航。菜单栏图标的右键菜单有“打开 AgentNave”、“设置…”、“检查更新”和“退出 AgentNave”；首次启动打开办公室默认页，已有窗口时再次启动或选“打开 AgentNave”只恢复该窗口。App 在 macOS 上有程序坞图标，可固定在程序坞；关闭窗口只是隐藏、不退出，点程序坞图标按原页面恢复，最小化同样如此；菜单栏图标保留。应用不调用工具，不监听端口；数据根写入仍限于下述会话清理和组员配置。App 更新、服务升级、重试及复制升级命令保留在面板通知区和页头，沿用原生导航动作。

托盘提供只读 `GET /app/stage`、`GET /app/chats`、`GET /app/chats/<group>` 与 `GET /app/chats/<group>/focus/<会话ID>` 数据路由，面板与办公室每 1.5 秒轮询，页面隐藏时暂停；办公室窗口不在前台时放宽到每 5 秒，回到前台立即刷新一次（通用设置关掉「窗口失焦时小人暂停」后，失焦窗口也保持原频率并不释放视频播放器；开启「用电池时小人不动」后，用电池时不论这项开关，失焦一律暂停）；数据没有变化的轮询不重绘；字段与边界见[架构与边界](context/architecture.md)。

会话管理在办公室里进行，没有单独页面，旧的 `/manage/` 地址转到办公室。右键工作区可打开、改名、交给其他 boss 接手（有会话的待接手工作区可取消交接）或删除整个工作区；按住 ⌘（或 Ctrl）点选可逐个多选，按住 Shift 点选可选中一段，多选后右键可一起删除，Esc 取消选择。右键会议室（办公室里的会议桌或「会议」列表中的一条）可查看对话、改名或删除这场会议。给工作区改名就是改它第一个会话的标题；标题最多 48 列（汉字算 2 列）。工作区列表顶部的「清理…」按 7、30、90 或 180 天删除超过该时间没有动静的工作区，进行中和待审核的不在其列。删除前在对话框里列出将删除的内容并确认；运行中、待审核或被宿主占用的会话会保留并注明，删除后提示结果。

模型图标固定为 LobeHub 官方图标。内置小人为 AI 生成；GPT 白龙娘与 DeepSeek 蓝色鲸鱼女仆的形象设定参考社区二创（上善无形、ZipZipPipe），豆包按其官方头像形象做画风适配。设置页「外观」可切换 CSS 小人与 272p／544p 视频小人包（未安装对应视频包时该档位不可选），也可在 CSS 小人方式下为每个模型家族换一套办公室小人：选择含 `s`、`m`、`h` 子文件夹的文件夹，按动作命名的 27 张 WebP（s 266、m 320、h 96 像素正方形，单张不超过 1 MB）须齐全且尺寸相符，托盘校验后整套替换保存到数据根 `characters/<家族>/`，恢复默认即删除；开启视频小人时统一使用内置视频包；办公室与菜单栏面板共用。完整规格与自制脚本见[自制与更换办公室 CSS 小人教程](custom-characters.md)。早期版本保存在 `avatars.json` 的家族、指定模型图片不再显示，CLI 标志的覆盖仍读取。

设置页「编排」按 boss 选编排档位（关闭、只开会、分工协作、决策模型、自定义；读同一规则文件的 boss 共用一档），按保存设置后 App 把规则写进已接入宿主读取的全局规则文件中 AgentNave 标记的一段，块外内容不动，关闭即删除；其中「只开会」只用 AgentNave 会议室，不改变任务由谁来做，不启用编排工位；分工协作与决策模型共用「并行写入由 boss 判断」「有分歧时主动开会」「boss 只负责编排（两个派活档共用）」三个开关（默认均关，前两项按档各自保存），各自只换规则块里以「并行写入」「开会」「boss 只负责编排」开头的那一条；「谁来做」等条按标签引用前两条，「boss 只负责编排」打开时那一条回指「谁来做」；只开会档的「boss 可主动开会」换的也是「开会」那条；只开会、分工协作、决策模型三档共用可选的开会默认人数（2–6 席，默认 3）与逐席选定的 CLI（模型与档位按员工页「开会」的设置自动套用，见 ADR-0083 修订；留空由 boss 选，同一 CLI 或模型可占多席）；同页为各角色选择 CLI 与模型。下方按文件列出本机已装 boss 应用实际读取的全局规则文件（同一文件被多个应用读取时一行写出全部应用，如 Grok 默认也读 `~/.claude` 下的规则文件）、是否已写入，可用默认编辑器打开已存在的文件（[ADR-0037](adr/0037-app-writes-orchestration-rules.md)、[ADR-0083](adr/0083-meetings-only-preset.md)、[ADR-0122](adr/0122-merge-split-and-parallel-presets.md)）。

「编排」的角色分组包括通用探索、通用执行，以及界面制作、写作、网页调研、社交平台调研、办公文件制作。页面分通用、专项两组：通用探索、通用执行固定分简单、中等、困难三档，中等可留空，其余角色（含界面制作）归专项；生成的目录行为每个角色带一句范围。每组有开关，关闭保留模型绑定并从 boss 目录、schema 与生成规则中移除；开启后从共用模型池选择 CLI、模型与 effort。专项默认一行同时用于两档，打开「区分难度」后分简单、中等、困难三行，中等可留空，开关状态由两档绑定是否相同、是否设了中等档推出，关闭时统一为困难档的绑定。各专项只用自己的绑定，界面制作不再沿用通用执行。同难度专项优先，无法使用时由 boss 明确选同难度通用工位；生图继续使用独立的常驻设置（[ADR-0065](adr/0065-predefined-specialist-roles.md)、[ADR-0069](adr/0069-interface-seat-as-specialist-and-single-model-specialists.md)）。评审工位在 agentnave-review Skill 的展开内容里，只在至少一个宿主打开该 Skill 时显示，顶部的「统一评审模型」只填入未设置的评审角色。

会话没有结束状态；托盘清理仍受会话锁与待审状态保护。Rust 在会话的 `locks/<会话ID>.lock` 上取得与 Python AgentNave相同的 OS 锁（探针冲突最多重试约 1 秒），锁内重新读取状态；有待审回答拒绝删除。取得锁但磁盘仍标 running 的轮次／任务视为崩溃残留，可清理。删除数据库中的会话及其消息、轮次、任务与视图，保留锁文件与席位目录；不删除 Provider 原生会话。删除无法撤销。确认后若宿主开始工作或出现待审，仍会分别返回“正在被某个宿主使用”或“有待审回答”，也可能返回记录已不存在或数据库错误；删除在一个事务内完成，失败可刷新后重试。见 [ADR-0012](adr/0012-tray-conversation-cleanup.md)。

“设置…”在主窗口打开托盘专属设置页，与办公室在页头互相链接。设置页维护数据根下的组员配置 `members.json`：每个 CLI 一张卡，CLI 卡片统一选择可用模型，一行设置单独干活和开会的默认模型及该模型的档位，需要时打开「单独干活和开会分开设置」各设一行，默认模型与高级工位都从 CLI 共用模型池绑定（[ADR-0063](adr/0063-cli-model-pool-and-orchestration-precedence.md)；[ADR-0035](adr/0035-member-cards-one-row-per-cli.md)）。设置页面向普通用户，只提供选择与拖动，不提供手填输入：模型只能从 CLI 列出的模型中选，其他参数、说明和按模式覆盖不再在 App 中编辑，已有的值继续生效（[ADR-0029](adr/0029-settings-without-free-text.md)）。服务只读且每次现读，不创建缺失文件。没有选默认模型时临时使用 CLI 自身的默认值，设置页写出探测到的 CLI 当前模型与档位（[ADR-0028](adr/0028-follow-cli-default-model.md)）；选了模型就同时写入档位，预选 CLI 当前档位，有多档却没选时报错（[ADR-0042](adr/0042-pass-cli-default-effort.md)）。页面会列出本机每个 CLI 是否安装、所在路径和它列出的模型，每个模型只给该 CLI 为它提供的努力档位（[ADR-0034](adr/0034-models-and-efforts-from-each-cli.md)）：Codex 读取其模型缓存，Grok、Antigravity 运行各自的列举命令，Claude 与 Pi 分别用初始化请求和 RPC 取回自己的模型选单，CodeBuddy 读取帮助中的支持列表；探测不调用模型，每个命令最多 45 秒，结果在应用运行期间缓存；设置页打开或回到前台时（距上次探测 30 秒以上）自动重新探测，也可手动刷新。探测失败时只显示已配置的模型。

保存通过带操作请求头的 POST 原子替换 `members.json`。Rust 只校验结构与引用（未知字段、引用未配置的模型、默认模型或默认 effort 不在允许范围），参数是否有效以服务端 Adapter 校验为准；文件损坏时显示错误并禁止页面保存，需先修复文件再重新读取。设置页整份保存，外部编辑后请重新读取；并发编辑以最后一次保存为准。见 [ADR-0014](adr/0014-tray-members-and-one-click-update.md)。

boss 未获点名时先读 `list_members`，从一份 `members` 列表中按模式与说明选择。行内 `modes` 省略即所有模式可用，空数组表示均不可用；task 的宿主排除项会从可用模式中去掉 task，discussion 不受宿主排除影响。有效配置不同的模式拆成各自一行，`default=true` 表示两模式均为默认，模式列表表示仅这些模式默认。顶层 `restricted` 列出受限模式，未受限模式允许任意 provider/model，但 task 仍遵守宿主排除；某 CLI 不限模型时用同一列表中的 `model="*"` 行说明。成员不返回 `valid`，Adapter 参数校验失败或 CLI 未安装时带 `error`；无 `error` 不证明登录、模型可用或任务目录符合要求。

从包含托盘的版本起，每个 GitHub Release 附带 macOS 通用安装包 `AgentNave_<版本>_universal.dmg`：打开后把 AgentNave 拖进“应用程序”。应用未经 Apple 签名公证，首次打开须在访达中右键“打开”放行。

应用启动时和此后默认每 4 小时检查一次新版本（可在设置中改为 12 小时、24 小时或关闭），也可在右键菜单“检查更新…”。发现新版时窗口和面板右上角显示升级按钮（`↑ v<版本>`），右键菜单给出“更新到 v<版本>…”。点击后先重新检查，弹窗列出这之后各版更新了什么，确认后才更新，不会静默更新：先下载并校验新版 App，若 uv 安装的 `agentnave` 比新版旧就先升级本机服务，再安装 App 并自动重启；服务升级失败就不装 App，可重试。只有本机服务比托盘旧时，按钮显示“↑ 升级服务”，托盘调用 uv 从本仓库对应 tag 安装，失败时可重试或复制命令。重启后右上角短暂显示“已更新到 v<版本>”。各宿主的服务经入口中继运行，升级后会在空闲时自动换用新版本，通常无需重连；工具接口变化时须重连以刷新工具清单。

员工页的「全部更新」会并发更新互不冲突的 CLI；共用包管理安装环境的更新会排队，每项分别显示结果。Codex 同时装有独立 CLI 与桌面内置 CLI 时，分别显示版本及当前使用来源。独立 CLI 沿原安装方式更新，ChatGPT 桌面内置 CLI 随桌面应用更新，当前来源选择顺序保持不变。

也可从源码构建（需 Rust 与 Node）：

```bash
cd apps/tray && npx @tauri-apps/cli@2 build --bundles app
```

产物位于 `apps/tray/target/release/bundle/macos/AgentNave.app`。从访达启动时不继承 shell 环境，总是读取 `~/.agentnave`；使用 `AGENTNAVE_DATA_DIR` 须从终端运行应用内的可执行文件。Windows 托盘见后续版本。

