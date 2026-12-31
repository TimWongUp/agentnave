# ADR-0117：普通私聊派发不必先读 Skill，用法放进工具描述与回执

- 状态：部分修订
- 日期：2026-11-23
- T3 主线程与子线程的 MCP 说明由 [ADR-0121](0121-t3-code-orchestration.md) 修订；`agentnave-manager` 瘦身为渐进披露路由入口及独立门控 Skill 边界由 [ADR-0161](0161-t3-sub-boss-specialist-and-routing-skill.md) 修订。
- 修订 [ADR-0068](0068-rules-hold-authorization-skill-holds-method.md) 的「归属」：原来 MCP 说明要求派发或组织协作之前先加载 `agentnave-manager`，现在只在少见场景才要求加载；规则块只放授权这一条不变。
- 沿用 [ADR-0028](0028-follow-cli-default-model.md)、[ADR-0032](0032-cli-permission-tiers.md)：不新增默认值和权限参数；[ADR-0043](0043-service-prompt-instructions.md)：给组员的非交互说明仍由服务附加；[ADR-0074](0074-app-seat-model-source-and-claude-family-aliases.md)：Claude 同系列映射的规则不变，只是把它写进回执；[ADR-0056](0056-claude-interactive-runtime.md) 的不保活和 [ADR-0114](0114-tui-runtime-like-a-user.md) 的宿主自唤醒也不变。
- 「何时加载 Skill」同时写进规则块的条款由 [ADR-0122](0122-merge-split-and-parallel-presets.md) 修订。
- 2026-12-04 修订：合并派发入口，精简发现和常规派发说明；多项派发对所有档位开放，服务说明写明本宿主怎样分开派与整批派，`manager_session_id` 字段描述写出本宿主的 ID 来源。
- 2026-12-14 修订：在 `start_agent` 默认可见的工具描述和精简输入 schema 中恢复 `forward` 说明。用户可引用前序结果，并与 `session_id` 续接一起使用。
- 2026-12-15 修订：服务说明与 `start_agent` 工具描述解耦派发与收取方式——区分逐个收（`wait`）与整批等齐（`wait(gather=true)`／`start_agent(wait=true)`），并按宿主后台化机制差异推荐路径：开启 `tools.wait.background="always"` 的 Antigravity 主推 `wait=false` + `wait`／`wait(gather=true)`；已核实后台 `inbox_watch` 的非 T3 宿主（Grok CLI、CodeBuddy 交互 CLI、macOS DeepSeek 桌面版）引导照回执挂后台监听（整批等齐直接 `start_agent(wait=true)` 获取 `--gather` 监听命令）；Claude Code／Codex 等其他宿主一次派齐直接等主推 `start_agent(wait=true)`、先派后等或分次混派用 `wait(gather=true)`。
- 2026-12-26 修订：非 T3 Codex 的 MCP 服务说明与普通／MCP Tasks 回执 `next` 复用同一条简短条件化 `functions.exec`／`functions.wait` 提示（覆盖调用前即可能发起的 `start_agent(wait=true)` 与后续等待／整批续等；仅在可用 `functions.exec` 且无其他工作时向 `functions.exec` 传 `yield_time_ms=300000` 或宿主上限直接等，拿到运行中 `cell_id` 时用 `functions.wait` 同号长等、不短查也不重复开 AgentNave `wait`，仅新开 AgentNave `wait` 时递增 `seq`），不改变 270 秒等待、MCP Tasks 协议、T3 专用路径（服务说明、后台监听与 Tasks 路径）及其他宿主（既有返回 `CODEX_WAIT_*` 的 T3 回退路径继续复用该提示正文）。
- 2026-12-26 修订（方案 B 平衡瘦身）：在不压缩子代理交付正文、不削弱行为约束的前提下，（1）`start_agent` 成功启动（`status="running"`）回执的 `defaults_applied` 仅保留自动隔离、废弃别名与独立线程等实质变更/兼容提醒（无则省略字段）；`recommendation` 仅保留命中摘要（`role`、`seat`/`bot`、`difficulty`、`confidence` 保留 2 位小数、`decision_model_called`、`note`），省略未中标 `candidates` 与顶层重复的 `provider`/`account`（独立 `recommend_seat` 及 `not_started`/`native_seat` 回执保持完整不变）；前台 `notice` 去掉与 `next` 重复的前缀并保留“不要重复做、不要猜结果”约束。（2）同一连接同一会话在已实际下发过同模式完整等待指引后的连续 `wait(again=True)` 改发精简短锚点（保留 `Still pending`、先处理用户消息/`prompt_pending`/`worker_ask_pending`/`review_needed`、`before ending your turn`、`seq` 递增、`gather=true` 短标记，以及非 T3 Codex 的 `yield_time_ms=300000` 与运行中 `cell_id` 防短查动作句、Antigravity 后台长等防重派提示；MCP `instructions`、首发 `next` 与带可执行命令的 `inbox_watch` 路径保持完整不变）；已发状态由 `Runtime.wait_guidance_state`（有界去重缓存）维护，属 `architecture.md` 中“丢后仅多补发一次的上下文去重缓存”豁免，不阻塞 `restart_safe`（重启后自然重发一次完整版）。
- 2026-12-31 修订：成功启动回执的 `defaults_applied` 另列出续接时沿用的档位和 `fast`（见 [ADR-0038](0038-role-applies-app-seat.md) 同日修订），其余例行默认值仍省略。

## 背景

2026-11-23 做了一次对比：boss 都是 Claude Sonnet 5.5，组员是 Codex 和 Grok，题目一样，包含并行查询、续接和隔离提交。

- T3 Code 在线程里用 `delegate_task`，61 秒完成，第 16 秒就派出了组员。它自己启动 Agent 会话，往系统提示里注入约 3KB 的编排说明。
- AgentNave 用了约 90 秒，约第 25 秒才派出组员。boss 先读了 `SKILL.md` 和三份参考文件，共约 30KB。

AgentNave 不拥有 boss 会话，没法往宿主的系统提示里写东西，所以说明只能通过 MCP 说明、工具描述、回执、规则块和 Skill 这几条路给出。实测 Claude Code 2.1.330 的情况是：MCP 说明在第 4096 字符截断；工具描述也是 4096，经 ToolSearch 加载后放宽到 16384。Codex 的派发输入 schema 须低于 5000 字节。

## 决定

1. **何时加载 Skill**。普通私聊（派一个或几个任务、续接、收结果、验收）按工具描述和回执 `next` 来做，不必先读 Skill。只有以下场景才加载 `agentnave-manager`：开会、评审、转交、多个可写任务并行、流水线类方法、回执报错或返回 `not_started`。例外场景由 Skill 的触发描述和需要处理的回执指引。
2. **服务说明给出每个聊天应读取的宿主会话 ID**。Codex 在首次搜索 AgentNave 工具的同一轮读取。`manager_session_id` 的字段描述也写出本宿主的 ID 来源，因为 Antigravity 不把服务说明放进模型上下文。启用派发时再用一句话写明本宿主怎样逐个收与整批等齐（开启 `tools.wait.background="always"` 的 Antigravity 用 `start_agent(wait=false)` 后 `wait`／`wait(gather=true)` 并结束本轮；已核实后台 `inbox_watch` 的非 T3 宿主用 `start_agent(wait=false)` 按回执挂后台监听或 `start_agent(wait=true)` 直接拿到 `--gather` 监听命令；其他宿主逐个收用 `start_agent(wait=false)` + `wait`，一次派齐直接等用 `start_agent(wait=true)`，先派后等或分次混派用 `wait(gather=true)`）。授权、选位和何时等齐的判断标准归全局规则。
3. **私聊统一走 `start_agent` 的任务数组**。单项启动或续接，多项在所有档位逐项启动，决策模型档里由决策模型选位的项合成一次请求。新任务省略标题时取简报首行，仍按 48 列截短。工具描述写用途和参数，低频参数的用法放进 Skill。公开输入 schema 省去冗余结构。结果继续返回结构化内容，工具发现省去结果 schema。
4. **派发入口用宿主原生机制加载**。Claude 在启用派发编排时标记入口常驻，Antigravity、CodeBuddy 和 Pi 由 App 写宿主配置。Codex 用宿主的工具搜索。常规单项派发所读的服务说明、工具描述、回执指引及简报附言合计低于 2,000 字符。
5. **随 boss 宿主变化的用法放进回执**：
   - Codex 外部终端的 `@exec` 让出提示，写进 `wait` 的 `next`；
   - `native_seat` 的自带子代理调用方式和模型映射（Claude 同系列别名、Codex `spawn_agent` 参数、agy `inherit` 边界），由服务入口按 boss 宿主查表，写进 `not_started` 回执。

   参考文件里的同一段删掉，只留回执这一处。这里是按调用方宿主分支，不是按组员 Provider 分支，不违反「核心不按 Provider 名分支」。
6. **既有运行约定**：
   - 续接不复用常驻会话，沿用 ADR-0056 的不保活；
   - 完成后不推送唤醒 boss，沿用 ADR-0114；
   - 续接冷启动的耗时另行调查。

## 取舍

- 首派前少读约 30KB，代价是改用统一任务数组的调用方需要和服务一起升级。
- boss 少读了 Skill 里的简报模板、细度和流水线方法。普通私聊靠工具描述里的底线兜住，复杂场景仍按第 1 条加载 Skill。
- 回执按 boss 宿主生成提示，服务要多知道一点宿主差异。宿主的子代理语义变了要跟着改，这和以前写在 Skill 里的维护成本一样。
- 没有照搬 T3 的系统提示注入，因为 AgentNave 不拥有 boss 会话。
