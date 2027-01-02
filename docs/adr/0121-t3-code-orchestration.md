# ADR-0121：接入 T3 Code：T3 里由 T3 执行单独指派，AgentNave 只选工位、开会和转交

- [ADR-0043](0043-service-prompt-instructions.md) 修订了本文的「子线程附言措辞」约定。

- 状态：部分修订；第 5 节 T3 规则句中的参数与隔离细则移到 `recommend_seat` 描述与回执，见 [ADR-0137](0137-rule-block-budget-and-on-demand-members.md)；工位只对本机有效，派到其他机器时按那台的模型列表选，见 [ADR-0138](0138-t3-seats-are-per-machine.md)；T3 编排模式通常隐藏 `send_to_agent`，配置 Bot 时有专用入口，见 [ADR-0143](0143-layer2-controlled-collab-and-queue.md)（其 `workspace_board` 条款已于 2026-12-31 撤除）
- 由 [ADR-0161](0161-t3-sub-boss-specialist-and-routing-skill.md) 修订：T3 主线程 `recommend_seat` 支持显式 `swarm_role="sub_boss"`；T3 编排生效时子线程放行统一 `recommend_seat`（服务端硬拒嵌套 `sub_boss`、评审槽位、生图工位与远端）、受限 `start_bot` 与本工作区专业员工的 `send_to_agent(mode="reply"|"cancel_queue")`，其余编排与写入仍硬拒绝。
- 由 [ADR-0155](0155-decision-model-in-front-and-one-seat-catalog.md) 修订：T3 里谁来挑工位改看全局开关，自定义档在 T3 也跟着开关走；第 8 节的 T3 工位页改为与 AgentNave 一侧相同的「通用 → 专项 → 自定义 → 生图」分段，每组一个开关（关掉即不保存该组），切换栏叫「AgentNave / T3 Code」。
- 由 [ADR-0153](0153-specialist-identity-and-execution.md) 第三期修订：T3 主线程调 `recommend_seat` 只选位不启动，在本机同时考虑 T3 普通工位与 AGN 专业员工；混批逐项互斥输出 `target`（交 `delegate_task`）、`start_bot` 参数（原样交 `start_bot` 由服务复核）或阻塞（无执行目标），纯 T3 配置命中员工但缺本机 AGN 工位时指向 AGN 工位设置；远端（`remote=true`）排除本机专业员工与记忆并拒绝点名本机员工。
- 由 [ADR-0150](0150-seat-pick-records-and-quota-aware-candidates.md) 修订：T3 模式下候选先按 T3 缓存判断，T3 缓存说可用或不知道时再按 `quota.json` 判断；T3 实例只在能确定对应哪个 AgentNave 账号时才查。
- 由 [ADR-0081](0081-account-cooldown-duration.md) 2026-12-25 修订：T3 选位跳过用户冻结的 CLI。
- 由 [ADR-0149](0149-generic-decision-scorer.md) 修订：T3 主线程可调用 `score`；T3 子线程在调用入口硬拒绝 `score`，工具列表与主线程保持一致。
- 由 [ADR-0144](0144-bots-on-clean-accounts.md) 修订：T3 主线程可以用 `start_bot` 派 bot，由 AgentNave 派发并写入历史；`start_agent` 仍隐藏。
- 2026-12-08 修订：配置 Bot 后主、子线程同样发布 Bot 专用 `send_to_agent`。仅主线程可调用，且只限同工作区的活跃 `start_bot` 调用及其排队续接。子线程仍硬拒绝，`start_agent` 仍隐藏并拒绝。见 [ADR-0143](0143-layer2-controlled-collab-and-queue.md)。
- 2026-12-14 修订：主线程可用 `start_bot` 转发结果。主、子线程公布相同的工具定义，调用权限仍在入口校验。见 [ADR-0153](0153-specialist-identity-and-execution.md)。
- 内置终端条款中的派生会话由 [ADR-0139](0139-remove-derived-sessions-plain-terminal.md) 撤掉。
- 第 3、4 节的 T3 评审角色清单与存储位置由 [ADR-0140](0140-review-slots-and-lens-decoupling.md) 取代为 `review-slots.json` 中的三槽位（`review-main`、`review-quick`、`review-verify`）。
- 日期：2026-11-24
- 第 4 节修订：候选模型按该实例缓存列的写法给出。Codex 的 `codex/X` 与 `X` 是同一模型（网关接管 Codex 时列表带前缀，断开后不带），保存的写法不在列表里而另一种在时，target 用列表里那种；缓存读不到或没有模型列表时原样。服务为此多读实例缓存的 `models[].slug`。
- 第 4 节换候选与第 5 节点名条款已修订：原「已有任务号一律不换、不重派」「点名的用不了就不换别的」对额度上限作废，终态明确报额度／配额上限时换下一个备选。
- 第 4 节子线程身份后缀加入范围、按项收口与执行者停点，由 [ADR-0133](0133-dispatch-by-context-and-deliverable-granularity.md) 扩展。
- 2026-11-25 自身修订：T3 工位目录支持生图工位（第 3、4 节），原条款「没有生图工位，T3 里不派生图」作废。Codex 与 Antigravity 在 T3 子线程里实测能出图并存到指定路径；Antigravity 经自带的生图子代理出图，所以简报附言要放行它。生图候选不限定哪家 CLI，能不能出图由 T3 里的 CLI 决定。
- 2026-11-25 自身修订：T3 里的 Antigravity（`agy acp`）与 Codex 同样识别为主线程与子线程，后台等收件箱（第 1、6 节），第一版「只认 Claude 和 Codex」作废；它的选工位回执直接指向 T3 的 ACP 终端派发（第 4 节）。
- 2026-11-25 自身修订：T3 里的 CodeBuddy（ACP）与 Codex 同样识别为主线程与子线程，但它的后台命令结束后不会被唤醒，主线程仍用阻塞 `wait`（第 1、6 节）；Grok 不识别（第 1 节），T3 启动它的 `grok agent` 模式按非交互处理，不后台等（第 6 节）。
- 2026-11-25 自身修订：T3 页有自己的一组 boss 勾选，只列 T3 与 AgentNave 都支持的 CLI（第 2、5、8 节）。「T3 跟随该 boss 的编排档位」改为：档位决定写什么，勾选决定谁在 T3 里按这套走；T3 里认得出的四家照第 5 节写，认不出的 Grok、Pi 写另一节，派活按 T3 自己的规则；勾了但通用页关闭的 boss 写 T3 专用块。第一版「T3 范围跟着通用页勾选」作废。
- 2026-11-25 自身修订：取消首次预填（第 8 节），首次打开只有空白的通用探索、通用执行和生图工位；添加的备选不自动选模型。
- 2026-11-25 自身修订：修正勾选的三处。没存过勾选时服务端也按 CLI 推导，同一 CLI 有一行不是关闭就算勾选，其余关闭的行在 T3 里按分工协作（第 2 节）；T3 专用块的限定句点名勾选的 CLI，同文件没勾选的读者不适用其中的授权（第 5 节）；关闭档也显示「通用 / T3 Code」切换和 T3 区块，只开会档不显示（第 8 节）。取舍里「不能普通编排关着、只开 T3」作废。
- 2026-11-27 自身修订：补齐 T3 实测暴露的五处边界与协作体验（第 1、2、4、5 节）：
  1. T3 内置终端（`TERM_PROGRAM=t3code`）无论是否携带 `T3CODE_THREAD_ID`，一律按普通连接处理（第 1 节）。
  2. 为消除同一宿主共享 MCP 发现缓存时的主／子互相覆写，所有已识别 T3 宿主的主／子连接发布逐字节一致的角色中立 MCP 说明与工具列表投影（包括子线程按同一份 `t3-seats.json` 投影，未启用 T3 编排时主／子同样一致）；子线程仍由调用入口硬拒绝选位、派发、开会与交接，并在 `recommend_seat` 的简报附言中附子线程身份声明（第 2、4、5 节）。原「主／子线程各自用专用 MCP 说明」与「子线程不碰 `t3-seats.json`」作废。
  3. T3「先查后改」支持在 `access="read"` 时声明后续可能转写（或显式传入非生图可写工位），从非生图可写工位中按本步调查难度与将来改动专业选位（同时补齐非 T3 模式分阶段调查排除生图工位的边界），首轮返回带限定条件的只读附言，默认先开独立 worktree，确认后通过 `t3_thread_send(mode="queue")` 原地续接同一子线程（第 4、5 节）。
  4. Antigravity 的 `recommend_seat` 回执由「不试 MCP 调用」放宽为「工具已列出时直调，缺失（或直调明确报工具未启用且未建任务时用同一请求号重试一次）经 `acp-mcp-call` 标准输入（`-`）桥接」，按当前操作系统只输出对应写法（第 4 节）。
  5. 明确不主动调用 `t3_worktree_handoff`（主线程留原地，需隔离的写任务或先查后改给子任务开 `isolation="worktree"`；非 git 仓库、依赖未提交改动、用户要求原地改，或已在目标任务 worktree 且单人写时用 `shared`）；写任务 `recommend_seat` 回执附中立收尾指引（按 `t3_thread_read` 核对路径与分支，合入后按用户规则或 T3 清理策略决定清理或保留，清理前须确认已合入且目录干净、不强制删除，未合入或有未提交改动一律保留并报路径，第 4、5 节）。
- 2026-11-29 自身修订：T3 页的 boss 勾选只列第 1 节认得出的 Claude、Codex、Antigravity 和 CodeBuddy（第 2、5 节）。Grok、Pi 在 T3 里只作会议席位和 T3 子代理，不进勾选，规则块不再写「按 T3 自己的规则派」一节，T3 专用块也不再为它们生成；`t3-seats.json` 里已存的 `grok`、`pi` 读取时忽略，下次保存时去掉。11-25 修订里「认不出的 Grok、Pi 写另一节」作废。
- 2026-11-29 自身修订：评审角色与生图工位一样始终按保存的顺位排候选，不参与同档候选随机（第 4 节；同批避重已由 ADR-0093 2026-12-18 修订取消）；随机开关只作用于 T3 任务工位，与 [ADR-0093](0093-decision-seat-random-candidates.md) 排除评审工位一致。原第 4 节只排除生图工位，评审角色也被打乱，复核时可能换到另一个候选。
- 2026-12-13 自身修订：核对 T3 Code `packages/provider-pi` 与 Pi 1.10.0 `@earendil-works/pi-mcp` 源码，T3 启动 Pi 时已注入 `T3CODE_THREAD_ID`（子线程以 `thread:delegated-task:` 开头），Pi 拉起 stdio MCP 时默认继承 `process.env`，且通过扩展直接暴露 `orchestrator_capabilities`、`delegate_task`、`task_status`。因此将 Pi 纳入第 1 节已识别宿主和第 2、5 节 `T3_BOSSES`（五家：Claude、Codex、Antigravity、CodeBuddy、Pi）；旧文件保留忽略列表只留 `grok`；Pi 共享 `~/.pi/agent/mcp.json`，T3 选中时切为直出 `recommend_seat`（与 CodeBuddy 同理）；第 3 节推理档补认 `select` 类型的 `thinking`（Pi 的思考档位字段，Claude 的布尔型 `thinking` 仍跳过）；第 6 节 Pi 在 T3 主线程与 CodeBuddy 同样保持阻塞 `wait`。11-29 修订中把 Pi 排除在 `T3_BOSSES` 外的部分作废。
- 2026-12-21 自身修订（Issue #724）：明确跨机派发在目标机默认按**目标环境对等主 Boss（Peer Boss）**运作。第 1 节锁定接收端 `mcp:launch:*`（含跨机派发线程）维持解析为 `"main"`，不读取 T3 SQLite，不做跨机硬拦截；第 4 节收口发起端 `recommend_seat(remote=true)`：不查本机工位、不调本机决策模型、不返回本机 `candidates`，拒绝本机 `seat`、`bot` 与 `swarm_role`（`sub_boss` 与 `worker` 一并拒绝，远端不保留两档开关），仅返回 `clientRequestId`、中英文跨机主 Boss `brief_suffix` 与目标机 `orchestrator_capabilities(environmentId)` 选模指引（当时注明跨机 `delegate_task` 不支持 `isolation="worktree"`，该限制已由 2026-12-31 修订取消）。
- 2026-12-31 自身修订：取消第 4 节回执中跨机不得使用 worktree 的限制，做法与边界见 [ADR-0138](0138-t3-seats-are-per-machine.md) 的 2026-12-31 修订。同时冻结 T3 专用适配的功能扩张：保留主／子线程识别、选位、会议与交接能力，不再跟随 T3 上游 `v0.1.x` 的内部缓存与私有参数增加新特性。
- 修订（仅在 T3 主线程且用户开启 T3 编排时）：
  - [ADR-0037](0037-app-writes-orchestration-rules.md)、[ADR-0041](0041-orchestration-mode-per-boss.md)、[ADR-0068](0068-rules-hold-authorization-skill-holds-method.md)、[ADR-0074](0074-app-seat-model-source-and-claude-family-aliases.md)：T3 编排的对象由 T3 页单独勾选，写什么跟该 boss 的编排档位；开启时勾选的 boss 在分工协作、决策模型、自定义三档的规则块多一节 T3 派法，通用页关闭的 boss 在开启 T3 并勾选时也写块，内容是 T3 专用块（第 2、5 节）。
  - [ADR-0087](0087-decision-model-recommends-seats.md)、[ADR-0089](0089-seat-fallback-order.md)、[ADR-0093](0093-decision-seat-random-candidates.md)：T3 主线程用单独的工位目录；选工位时当场定好候选顺序，由 boss 交给 T3 执行（第 3、4 节）。
  - [ADR-0090](0090-quota-group-cooldown-and-host-cli-choice.md)、[ADR-0108](0108-multi-account-isolation.md)：T3 主线程不做宿主同类处理，账号由 T3 实例表示（第 3 节）。
  - [ADR-0030](0030-optional-review-gate-skill.md)、[ADR-0038](0038-role-applies-app-seat.md)：T3 主线程的评审工位读 T3 工位文件（第 3 节）。
  - [ADR-0114](0114-tui-runtime-like-a-user.md)：T3 主线程可用后台命令等会议和派发；派出的进程剥离 T3 标识（第 1、6 节）。
  - [ADR-0117](0117-private-dispatch-without-skill.md)：T3 主线程与子线程共用同一段角色中立的 T3 MCP 说明与工具定义，子线程限制在调用入口强制执行（第 2、5 节）。
- 不改变：[ADR-0031](0031-prompt-only-orchestration.md) 的单向编排；[ADR-0032](0032-cli-permission-tiers.md) 不追加权限参数；[ADR-0091](0091-meetings-only-skill-and-auto-meeting-switch.md) 的 Skill 安装；[ADR-0099](0099-handover-links-workspaces.md) 的转交。
- 2026-12-04 修订：本机选位规则归全局规则，T3 派发入口常驻。

## 背景

用户在 T3 Code 里用 Claude、Codex 和 Antigravity 当 boss。T3 有自己的子代理、账号、隔离目录、等待和任务展示，AgentNave 有工位目录、决策模型选工位、会议和跨应用转交。两边都能派单独任务，规则互相冲突：T3 的说明要求同一家 CLI 用原生子代理，AgentNave 的规则要求经 AgentNave 派发。

T3 支持的提供方远多于 AgentNave（含 ACP Registry 里的 CodeBuddy 等），模型名、账号和档位也是它自己的一套，两边共用一份列表对不上。

2026-11-24 在 T3 0.1.11 上实测：

- T3 里的 Claude 总在首步之后才连上 AgentNave，MCP 说明赶不上首次派发；规则文件和会话启动时的内容赶得上。
- 用本篇第 5 节前身的规则句，Opus、Sonnet 和 Codex 的 gpt-6.2-astra、gpt-6-luna 共派 14 次，全部先选工位再用 `delegate_task`，没有改用原生子代理；Haiku 当 boss 时 3 次里 2 次绕过。
- 后台命令结束后 T3 会叫醒主线程，Claude 与 Codex 都是。
- 2026-11-25 在 T3 Code Beta、agy 1.5.16（macOS）上实测：T3 用 `agy acp --gemini-dir <profile> --app-data-dir antigravity-acp` 启动 agy，agy 及其拉起的服务进程环境里有 `T3CODE_THREAD_ID`（子线程以 `thread:delegated-task:` 开头）；agy 的 `run_command` 要填 `WaitMsBeforeAsync`，超时后命令转后台，命令结束时 agy 自己注入通知并开始新一轮，同一个 T3 run 里不需要 T3 叫醒。T3 给 Codex（`t3-code-direct`）和 Pi 直接提供 `orchestrator_capabilities`、`delegate_task`、`task_status`；agy 的工具列表里少了 `delegate_task`、`schedule_task`、`t3_thread_launch`、`html_render`，直接调用报 `not enabled`，按 T3 说明里的 `acp-mcp-call` 终端备用调用能派出，子任务完成后 T3 以新消息叫醒 agy。
- T3 只拒绝模型不识别的推理档；没有的推理档不传时，同实例同模型的子任务会沿用主线程的档位，明确传空列表才用默认。
- 2026-11-25 实测：Grok 在 T3 里用 T3 自带的 `orchestrator_capabilities`、`delegate_task` 派活完全正常，子任务完成后 T3 发消息唤醒它；它不能靠后台命令自己醒来。T3 的 Pi 同样直接提供这些工具，但没有验证过，按认不出处理。
- 2026-11-25 在 T3 Code Beta（macOS）上实测：T3 用 `node …/codebuddy-code --acp` 启动 CodeBuddy，它拉起的服务进程环境里有 `T3CODE_THREAD_ID`（子线程以 `thread:delegated-task:` 开头）；`Bash` 的 `run_in_background` 能把命令放后台，但主线程和子线程里命令结束后都不会唤醒 CodeBuddy 开新一轮。T3 用 `grok agent --always-approve stdio` 启动 Grok（grok 1.0.92），它和它拉起的服务进程里都没有 `T3CODE_THREAD_ID`；`run_terminal_command` 的 `block_until_ms=0` 能放后台，命令结束后也不唤醒。现有的 Grok 探测对这个进程树返回真，会让 T3 里的 Grok 收到后台等待说明却永远醒不过来。

2026-11-25 对比了 AgentNave 外派和 T3 `delegate_task` 派同一个只读小任务，CLI 与模型相同，每种组合各跑一次：

- 效率接近。CodeBuddy·deepseek-v4.1-flash·max 子任务用时 39.8 秒对 42.2 秒（AgentNave 在前，下同）；Haiku 5.5·high 用时 33.2 秒对 26.9 秒，这组 AgentNave 是借会议启动的。主线程收到的回执和结果约 2.6K 对 3.3K 字符，答案质量一致。
- T3 子线程多带 86 个 `t3-code` 工具和 T3 编排说明。同一个 CodeBuddy 子任务，经 T3 派出时能看到 156 个工具，经 AgentNave 外派只有 70 个。
- 在 T3 里等 AgentNave 的结果，比 T3 多一到三步（后台等收件箱、再收件），也没有子线程展示。
- `start_agent` 的 `seat=auto` 不能和 `provider` 同传。工位开了候选随机（[ADR-0093](0093-decision-seat-random-candidates.md)）时，可能抽到宿主自己的 CLI，这时只能交给宿主原生子代理去跑。

## 决定

1. **识别 T3**。每个聊天有自己的服务进程，启动时判断一次：
   - 若 `TERM_PROGRAM` 忽略大小写为 `t3code`（T3 内置终端），一律返回普通连接，不按 T3 主／子线程处理。
   - Claude：宿主是 Claude，`CLAUDE_CODE_ENTRYPOINT=t3-code` 且 `T3CODE_THREAD_ID` 非空，并且祖先进程里没有第二个 `claude`（嵌套 `claude -p` 会继承这两个变量）。Windows 不查祖先，接受罕见误判。
   - Codex、Antigravity、CodeBuddy、Pi：宿主是 Codex、Antigravity、CodeBuddy 或 Pi 且 `T3CODE_THREAD_ID` 非空，不查祖先进程。Grok 不识别：它的进程（含它拉起的服务）都没有 `T3CODE_THREAD_ID`，分不清主线程和子线程。
   - 线程 ID 以 `thread:delegated-task:` 开头是 T3 派出的子线程（子线程里嵌套的 `claude` 也是），其余（含 `mcp:launch:*` 跨机对等主 Boss 与普通顶层启动线程）均为 `"main"`，服务不读取 T3 SQLite 做二次拦截。
   - 服务启动的 Provider 进程与托盘终端剥离 `T3CODE_` 开头的变量，避免误判。`T3CODE_HOME` 由服务自己读取后再剥离。
   - 其他宿主不识别。
2. **T3 的写法跟随编排档位，对象单独勾选**。档位决定谁选工位、三个开关决定授权（[ADR-0122](0122-merge-split-and-parallel-presets.md)），T3 开关只决定在 T3 主线程里由谁执行：分工协作和自定义由 boss 选 T3 工位，决策模型由决策模型选；只开会档没有 T3 模式，在 T3 里和别处一样。不识别、开关没开、该 boss 没勾选、当前 boss 的档位没有 T3 模式或 T3 工位目录没有可用工位时，除第 6 节的后台等与同宿主 MCP 发现一致性外一切照旧。T3 内置终端、桌面端、命令行、派生会话都按普通连接处理。子线程在运行调用入口始终受第 4 节硬拒绝约束（不受开关影响），但其对外发布的 MCP 说明与工具定义按同一宿主的当前配置与主线程保持逐字节一致，防止共享 MCP 发现缓存的宿主（如 Antigravity）在主／子线程间互相覆写。
   - **勾选**：数据根 `t3-seats.json` 的可选字段 `bosses`，存 CLI 标识数组；没有这个字段时一直按通用页推导：模式不是关闭、且在支持列表里的 boss（同一 CLI 的多个账号只要有一个不是关闭就算勾选，服务端按同一规则判断，其余关闭的行在 T3 里按分工协作）。用户在 T3 页改过并保存后，只按存的写，两边各管各的，之后新接入的 boss 不自动勾选。
   - **支持列表**是静态表，T3 与 AgentNave 都支持的 CLI：`claude`（T3 的 `claudeAgent`）、`codex`、`antigravity`、`codebuddy`（`acpRegistry_codebuddy_code` 实例）、`pi`，即第 1 节认得出的五家；Grok 在 T3 里分不清主线程和子线程，只作会议席位和 T3 子代理，不在列表里，旧文件里存的 `grok` 读取时忽略。T3 的 cursor、opencode 等 AgentNave 没有对应 boss，Trae、WorkBuddy 等 T3 不支持的不出现在 T3 页，也不写任何 T3 内容。不用 T3 实际检测到的实例推导：缓存缺失或还没刷新时勾选会消失，已保存的选择也会跟着丢；T3 页本来就只在检测到 T3 时显示。
   - **档位与勾选的组合**：勾选且档位是分工协作、决策模型或自定义，按档位写；勾选但该 boss 在通用页是关闭，写 T3 专用块（第 5 节），服务端按分工协作处理；勾选但档位是只开会，不加任何 T3 内容（只开会不通过 AgentNave 派单独任务，与 T3 派法冲突）；通用页开着、T3 没勾，在 T3 里就按通用规则走。
3. **T3 工位目录单独一份**，数据根文件 `t3-seats.json`，App 写、服务读：开关、同档候选随机开关、任务工位、评审工位。任务工位的专业、说明、读写、难度沿用自定义工位的含义，各自保存，不引用现有卡片。
   - 候选只存 T3 账号实例 ID、T3 模型名和推理档；每个工位 1–4 个候选（还没选模型的工位可以保存，但不进候选；没有可用工位时不能打开开关），账号就是实例，同一 CLI 的两个账号是两个候选。
   - 推理档只认 T3 标为推理的 `select` 选项，以及 `select` 类型的 `effort`、`reasoningEffort`、`thinking`；不存权限、沙箱、模式类选项。没选推理档时明确传空列表。
   - 决策模型与密钥沿用现有设置，会议成员不变。
   - 不做宿主同类处理：工位的账号、模型和推理档是用户指定的设置，T3 的说明对这种情况用 `delegate_task`，选到 boss 自己的 CLI 或账号也一样。
   - 生图工位可按画风设多个，各有 1–4 个候选，存的仍是账号、对话模型和推理档；出图由该 CLI 用自带的生图工具或生图子代理完成。没有配好的生图工位时直接告诉用户，不拿其他可写工位顶替。
4. **选工位与执行分开**。
   - T3 主线程里 `recommend_seat` 接受一项或多项（各带摘要、读写，可指定工位或评审角色，也可在 `access="read"` 时以 `may_implement=true` 声明该排查后续可能在同一子线程转入实现），当场返回每项排好序的 T3 候选与请求号，不启动任何东西。标准专业的工位也可用固定工位的名字指定（如 `worker-easy`）。分工协作和自定义档必须指定工位，没指定就报错并列出可选工位，不问决策模型、不需要密钥；决策模型档没指定才问决策模型。指定工位或评审角色时不问决策模型；同档候选随机打开时，任务工位的全部可用候选按权重不放回抽样排出顺序，每一项各抽各的（[ADR-0093](0093-decision-seat-random-candidates.md) 2026-12-18 修订，取消原同批首位避重）；关闭时按保存的顺位。评审角色和生图工位始终按保存的顺位；选中时回执附一段交给子线程的说明：可用自带的生图子代理，不用代码或别的办法顶替，成品存到简报给的路径。
   - **T3「先查后改」**：`access="read"` 且带 `may_implement=true`（或显式指定非生图可写工位）时，候选从非生图可写工位中按本步调查难度与将来改动专业挑选（禁止 `may_implement=true` 与 `access="write"` 或生图工位／评审角色组合；同时非 T3 模式的 `staged` 同样排除生图工位）。首轮 `brief_suffix` 附子线程身份与限定只读说明（本轮只读，直至后续明确授权修改与范围）；默认首次 `delegate_task` 开 `isolation="worktree"`（非 git 仓库、依赖未提交改动或用户要求原地改除外），方案确认后对同一 `childThreadId` 调 `t3_thread_send(mode="queue")` 原地续接并追踪返回的新 `taskId`（不用 `mode="auto"`，不用 `interactionMode="plan"`）。
   - 排除 T3 标为停用、未安装、出错或未登录的实例，以及按 T3 的判断、候选模型的额度窗口已满且未重置的候选（移植 T3 自己的判断函数，覆盖 T3 有额度数据的所有账号；只限某个模型或模型组的窗口只排除对应模型）。T3 缓存读不到或格式不认识时不排除，由 T3 判断。
   - 候选模型按实例缓存 `models[].slug` 的写法给出：Codex 的 `codex/X` 与 `X` 视为同一模型，保存的写法不在列表里而另一种在时用列表里的；别的前缀（如 `trae-cn/`、`google/`）是另一条路线，不算同一模型。缓存读不到或没有模型列表时原样给出。
   - 换同工位下一个候选只有两种情形，都在汇报里说明实际改用了哪个：T3 明确拒绝了实例、模型或档位且没有建任务时，用同一请求号；已建任务但终态明确报额度／配额上限（usage limit、quota exhausted、rate_limited）失败时，用新请求号，写任务先确认失败任务的 worktree 干净，或基于它的现有状态干净衔接，避免重复写入。超时、断线、权限被拒或任务可能仍在运行时不盲目重派、不换；已建任务的其他失败也不因此换候选。全部候选都不可用时才停下报告，不退回 AgentNave 启动。被拒的推理档不悄悄去掉。
   - 三份列表各管一件事：`recommend_seat` 不带任务调用时返回 T3 工位与评审工位目录，按档位派发只看它；用户点名时只看 T3 自己的模型列表；`list_members` 只列会议成员，只在开会时用。
   - `start_agent` 在 T3 主线程直接拒绝并指路。开会、收件、转交和历史工具不变。
   - T3 任务由 T3 展示，不进 AgentNave 历史、冷却和同目录提醒。每个选中项的 `brief_suffix` 均附一句 T3 派生子线程身份声明（随简报进入子线程自身上下文，不被共享 MCP 缓存覆盖）；只读靠回执附的只读说明写进简报，不是权限隔离。
   - 当回执包含写任务选中项时，`next` 追加简短的中立收尾提示：不主动调用 `t3_worktree_handoff`，终态后以 `t3_thread_read(childThreadId)` 查实际 `worktreePath` 与 `branch`，核对提交与工作区改动后整合，随后按用户规则或 T3 清理策略决定清理或保留（清理前须确认已合入且目录干净、不强制删除；未合入或有未提交改动一律保留并报路径）。
   - T3 里的 Antigravity 在 `recommend_seat` 回执中放宽直调约束：若工具列表已露出 `delegate_task` 则直接调用，缺失（或直调明确报工具未启用且未建任务，用同一 `clientRequestId` 重试一次）时经 T3 的 `acp-mcp-call delegate_task -` 标准输入桥接调用（按当前平台仅输出对应写法：POSIX 默认 `<<'T3_JSON'` heredoc，Windows 用 PowerShell 管道）。
   - T3 子线程里，选工位、派发、开会和转交工具在调用入口硬拒绝，报错明确说明当前是 T3 派生子线程、只完成自己的任务。
5. **规则与说明**。
   - 开关打开且档位有 T3 模式时，App 在勾选的 Claude、Codex、Antigravity、CodeBuddy 和 Pi 各自规则块里把派法分成两节：共用条目只写一份，后面依次是「不在 T3 Code 里时这样派」（普通派法、固定工位行和生图行）和「在 T3 Code 里这样派」（见下，首条约定本机和远程入口，后续选位按档位）。自定义档只在用户正文后追加 T3 一节，不改正文、不给正文加标题。开关关着或其他档位不加任何标题。按「在不在 T3 Code 里」分节，不按有没有 `delegate_task` 工具：T3 的系统说明从首步就写明运行环境，工具可能晚加载。首次派发只靠这一节。
   - 授权、谁来做、并行写入、开会、评审和验收都用该档正文，T3 只换派法。
   - 用户点名 CLI、T3 账号或模型时不选工位，按 T3 的模型列表直接派；只点名 CLI 时由 boss 选模型并说明，不保证是工位里存的那个。本机点名的模型遇额度／配额上限且有可用的工位备选时，boss 这时经 `recommend_seat` 取工位候选，自动换备选并明确告知用户；任务状态与写任务的限制同第 4 节。远端机器不适用工位（无工位备选），点名遇额度上限同样停下报告。用户明确禁止替换或没有可用备选时停下报告；因其他原因用不了时仍告诉用户，不换别的。
   - MCP 说明在所有已识别 T3 宿主的主线程与子线程之间保持逐字节一致：T3 编排生效时发布同一句宿主会话 ID 说明及一致的工具投影，Claude 的常驻入口是 `recommend_seat`。App 接入 T3 Antigravity profile 时预载该入口。未生效时两类连接共用附条件式子线程提示的说明。
   - T3 专用块给勾选但通用页关闭的 boss：共用条目（授权与谁来做、评审与验收）、只在用户要求时并行写入和开会、一句点名勾选的 CLI 的限定句「以上只对 T3 Code 里的 Codex CLI 适用；其他读到这里的 CLI，以及不在 T3 Code 里时，只按用户当次明确的要求派发，不主动通过 AgentNave 派发」（同文件没勾选的读者不适用其中的授权），再接 T3 派法；认得出的 CLI 用「由 boss 选工位」那一种，没有「不在 T3 Code 里时这样派」一节，节标题也不写「不用上面的派法和工位」。

   T3 派法见 `src/agentnave/orchestration_rules.json`，不在此重复条文；本机与远程的选位边界见 [ADR-0138](0138-t3-seats-are-per-machine.md)。

6. **后台等**。只要识别为 T3 主线程，不看 T3 编排是否打开，Claude、Codex 和 Antigravity 的会议和 AgentNave 派发都用后台命令等收件箱；Claude 与 Codex 在命令结束时由 T3 叫醒，Antigravity 用 `run_command` 把 `WaitMsBeforeAsync` 设成 500 让命令转后台，命令结束时 agy 自己唤醒，不调用 `t3_background_wait`；Antigravity 仍要求 `agy --version` 不低于 [ADR-0114](0114-tui-runtime-like-a-user.md) 的门槛，探测不通过时退回阻塞等待，探测只放行 T3 启动用的 `acp` 子命令；CodeBuddy 与 Pi 在 T3 主线程用阻塞 `wait`（CodeBuddy 2026-11-25 实测后台命令结束后不会唤醒，Pi 后台命令自唤醒未验证）；`grok agent …` 模式按 [ADR-0114](0114-tui-runtime-like-a-user.md) 的非交互宿主处理，只能前台等，探测不放行，交互式 `grok` 不变；Windows 上命令的引号没有核实过能在 T3 用的终端里运行，等待不变；其他宿主在 T3 里没有识别，等待不变；提前返回（如卡住提醒）处理后要重新挂上。
7. **转交**。T3 内换账号、分叉、新线程用 T3 的；跨出或跨进 T3 用 AgentNave 转交；没说去哪就问。T3 里换账号后聊天 ID 会变，旧会议不能续开，第一版接受。
8. **App 读 T3 的模型列表**。App 读 `T3CODE_HOME`（缺省 `~/.t3`）下的实例缓存和隐藏模型设置，只取列模型需要的字段，不读也不展示邮箱、账号和凭据；T3 已移除的实例可能残留缓存，已保存的候选读不到时保留并标出。通用探索、通用执行和生图工位始终列出、不能删除，没填的不保存；首次打开全部留空，不从其他工位带入，专业工位和自定义工位由用户添加。添加的备选由用户自己选账号和模型，没选完不能保存。没检测到 T3 时不显示这一块。档位和三个开关在页面顶部，普通与 T3 共用；「通用 / T3 Code」只切换工位，只开会档不显示（关闭档能用 T3 专用块，照常显示）。「写入的规则」显示实际写入的全文。T3 页顶部有自己的 boss 勾选，样式同通用页，只列支持列表里已接入的 CLI，没勾过时显示推导出的勾选；预览按所选档位和当前勾选，不展示 T3 专用块。

## 取舍

- **T3 跟随档位而不是另设一套**：两套档位写进同一个规则文件会有两套互相冲突的授权。代价是只开会档在 T3 里没有 T3 派法；通用页关闭但要在 T3 里派发的 boss 靠勾选，见下一条。
- **认不出的 CLI 不进勾选**：Grok 在 T3 里 AgentNave 分不清主线程和子线程，给它单独写一节「按 T3 自己的规则派」只多一层文字约束，用户的定位是它在 T3 里只当会议席位和 T3 子代理。代价是 Grok 默认也读 Claude 的规则文件，会看到「在 T3 Code 里这样派」一节；在 T3 里把它开成顶层会话不在支持范围内，服务分辨不出，也不另加限定。
- **勾选独立而不是跟通用页**：T3 里的派法和普通连接是两件事，用户可能只想在 T3 里用某个 boss 派发，或相反。代价是多一份要维护的选择，以及通用页关闭的 boss 要有自己的 T3 专用块和一句限定授权范围的话。
- **静态支持列表而不是 T3 实例**：见第 2 节。代价是 T3 新增提供方时要手工补一行。
- **另立目录而不是共用一份**：两套模型名、账号和提供方对不上，共用要做账号对应、模型换算和退回启动。代价是用户维护两份工位。
- **不退回 AgentNave 启动**：状态不明时可能重复执行同一任务。代价是 T3 没有的 CLI 在 T3 里用不了，T3 子线程还会多带 `t3-code` 工具和编排说明，上下文不如 AgentNave 外派干净（2026-11-25 实测工具数约多一倍）。两者效率接近，所以 T3 之外照常由 AgentNave 派发。
- **规则分节而不是会话启动钩子**：两节之间真正不同的只有派法几条；Codex 的新钩子要用户先信任，没信任就一条规则都没有，T3 又让一个 Codex 进程服务多个线程，钩子认不出主线程和子线程；其他宿主仍要规则文件。代价是 boss 能看到另一节，弱模型会绕过。
- **一律 `delegate_task` 而不是同账号用原生子代理**：普通连接里同类 CLI 用原生子代理，T3 里不照搬；T3 的说明对用户指定的设置就用 `delegate_task`，只有一条路，任务也都能在线程里看到。代价是比原生子代理慢一点。
- **读 T3 缓存文件而不是调 T3 接口**：App 没有 T3 的连接，服务也不该依赖 App。代价是 T3 改格式会失效，失效时退化为不排除、由 T3 判断。
- **没有采用**：让用户在规则里写自然语言分工（没有决策模型、随机和额度排除）；决策模型只选难度、模型由 T3 决定（T3 没有按难度选模型的设置）；把 T3 工位表写进规则块（每段会话都读一遍，改工位就要重写规则文件）；点名 CLI 时按工位里的候选派（选位不能按 CLI 筛，点名的 CLI 可能没配工位）。
