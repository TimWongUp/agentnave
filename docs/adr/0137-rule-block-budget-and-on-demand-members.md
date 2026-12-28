# ADR-0137：规则块设字节上限，开会席位与成员目录改为按需取得

- 普通派发的简报写法由 [ADR-0176](0176-required-task-titles.md) 修订，正文要点只作参考。
- 状态：部分修订；规则块上限由 4.0 KB 放宽到 4.2 KB，见 [ADR-0138](0138-t3-seats-are-per-machine.md)；`score` 工具的用法说明留在工具描述与回执中、不进入规则块，见 [ADR-0149](0149-generic-decision-scorer.md)；第 2 节开会空位改由服务按会议默认组员自动补齐且规则块按目标文件的读取宿主过滤宿主专属句，见 [ADR-0151](0151-offload-deterministic-orchestration-rules-to-backend.md)
- 由 [ADR-0155](0155-decision-model-in-front-and-one-seat-catalog.md) 修订：规则块写成「模式正文 + 选位句」，选位句只有两种。
- 由 [ADR-0161](0161-t3-sub-boss-specialist-and-routing-skill.md) 修订：随着 `agentnave-manager` 瘦身为渐进披露路由入口，「谁来做」展开例举、单次派发拆分与收法、简报细则、开会参数说明与 T3 远端候选细则下沉至路由 Skill 参考文档，规则块补充三类 Skill 路由指针与专业员工叶子声明，固定文本最坏组合上限由 4.2 KB 收紧至 3,600 B。
- 由 [ADR-0174](0174-list-members-slim-overview-and-on-demand-expansion.md) 修订：第 3 节 `list_members` 默认总览改为只列可用平台名与紧凑工位摘要（省略顶层账号、权限与单模型明细），新增 `seat` 按工位展开与 `provider="all"` 按平台合并展开。
- 日期：2026-11-30
- 修订 [ADR-0133](0133-dispatch-by-context-and-deliverable-granularity.md) 对 [ADR-0068](0068-rules-hold-authorization-skill-holds-method.md)「归属」的扩展：拆分单位、串行与简报底线仍留在规则块，但只留判据各一句；简报写法、调查与评审收口细则回到工具描述与 Skill。
- 修订 [ADR-0121](0121-t3-code-orchestration.md) 第 5 节逐字引用的 T3 规则句：`may_implement`、`t3_thread_send(mode="queue")`、评审填 `seat`、「只把允许同时执行的独立任务一次交出」与写任务的隔离选择移出规则块（同时写入仍由「并行写入」一条约束），由 `recommend_seat` 参数描述与回执给出；「开会仍用 AgentNave」之后的「按会议回执收件」「`list_members` 只用来选会议成员」「其余等待、隔离和收件按 T3」合为「其余按回执」（前两者仍在 MCP instructions 与 T3 版 `list_members` 描述里）；规则块保留先选位、选位工具缺失时的停点、点名直派、开会入口与不主动 `t3_worktree_handoff`。
- 修订 [ADR-0135](0135-meeting-seat-fallbacks.md) 与 [ADR-0083](0083-meetings-only-preset.md) 的席位条：规则块不再逐席列出开会席位与备选，`run_round` 新建会议省略 `members` 时由服务按 App 开会席位及备选开会。显式传 `members` 时仍只按调用方给的 `fallbacks` 顺位切换。
- 沿用：规则只放授权与边界、方法放 Skill（ADR-0068）；普通私聊与 T3 派发不必先读 Skill（[ADR-0117](0117-private-dispatch-without-skill.md)、ADR-0121）；自定义档只迁移逐字相同的旧生成句（ADR-0068、ADR-0133）。

## 背景

App 把规则块追加在各宿主全局规则文件末尾。规则块已长到约 6 KB（决策档加 T3 段），而 Antigravity 对单个规则文件超过 24,000 字节就按行截断，用户自己的全局规则与个人记忆已占去大半，截断时最先丢掉的正是末尾的规则块。其他宿主（Claude Code、Codex 全局文件、Grok）超长只提示或不设上限，但规则块每回合都占上下文。

MCP server instructions 不能接手这些内容：Claude Code 在 4096 字符处截断它，Antigravity 不把它内联进提示，T3 里的 Claude 在第一步之前还连不上 MCP。工具描述与回执跟着 MCP 走，有没有 App、在不在 T3 里都能送达，是比 Skill 更可靠的去处。

`list_members` 也随用户在 App 里加模型和账号变长（实测 61 行、约 7 KB），而 boss 多数时候只要默认模型、席位状态与可用性。

## 决定

1. **规则块只留授权、边界与首次派发前必须知道的判据，并设上限。** 固定文字在最坏的预设与开关组合下不超过 4.0 KB（含 T3 段与生图行，不含专项角色目录行；实测最坏约 3.96 KB），角色目录行每条不超过 170 B。托盘规则测试遍历预设、开关与 T3 组合守住这条上限。简报只留一行底线（交付、完成标准、可改范围、调查何时停、独立核查不给推断），因为 `start_agent` 首次派发前回执还没到、T3 第一步前 MCP 未连上、用户点名直派会跳过 `recommend_seat`、宿主自带子代理不经过服务；完整写法放进 `start_agent(s)` 的 `prompt` 参数描述与 `recommend_seat` 回执。
2. **开会默认不必列成员。** 规则块的开会行只说明「成员和人数都没点名时省略 `members` 和 `seats`」与「超过 6 席须用户指定」；App 只配了部分席位时，规则行改为指向 `list_members` 的 `meeting`。新建会议有 prompt、且 `members` 与 `seats` 都省略时，服务按 App 开会席位及备选建会并让全体作答第 1 轮；席位 id 取各席配置的主选 CLI（重复的加 `-2`、`-3`），换用备选也不变。App 没有开会席位或有空位时拒绝，报错给出已配席位的完整 spec 供 boss 照传并补齐。「一席算配好」的判定（主选或任一备选的 CLI 可识别、账号为空或已注册）由托盘生成规则行与服务端拒绝判断共用同一条规则。显式传 `members` 的新建会议与续会，省略 `seats` 仍是主持人发言。
3. **`list_members` 默认给摘要，按 CLI 展开。** 不传参数时 `members` 每个 CLI 一行（按账号的模式集分行），给模型数、是否不限模型、各模式默认模型与档位、账号；`meeting`、评审／编排工位状态、`permissions`、`accounts` 照常。传 `provider` 时只把该 CLI 展开成模型行，仅账号不同的行合并。只改 MCP 输出层，服务内部选位读原始数据。点名的模型或账号不合法时，报错列出候选（开启编排时也列；账号报错列出已注册 id），boss 不先查目录，被拒时把候选告诉用户，换模型或账号须用户授权。

## 取舍

- **上限没有定在 3.2 KB**：中文每字 3 字节，3.2 KB 约 1,070 字，只有改成电报体才达得到，读起来照做的可靠性更差。4.0 KB 已把最坏组合从约 6.1–7.7 KB 压下约四成，Antigravity 文件余量从约 6.3 KB 回升到约 8.6 KB。
- **规则块留一行简报底线**，而不是全部移进工具描述：上面四种情况看不到工具回执。
- **服务按 App 席位开会**而不是由 boss 先查 `list_members`：常用的开会路径少一次调用；代价是服务多读一处 App 配置，但这正是 ADR-0135 已有的开会席位与备选，不新增配置。
- **不提供一次取全部 CLI 完整清单的入口**：跨 CLI 比选非默认模型很少见，逐家传 `provider` 即可。
- **托盘按宿主上限检查整份规则文件并提示**不在本篇范围，另开 issue。
