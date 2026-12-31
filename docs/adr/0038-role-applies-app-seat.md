# ADR-0038：私聊的 role 指明工位时，服务套用 App 里的工位设置

- 状态：部分取代
- 日期：2026-10-30
- T3 主线程的评审工位与任务工位由 [ADR-0121](0121-t3-code-orchestration.md) 改读 T3 工位文件；评审工位改为通过 `seat` 指定三槽位、`role` 还原为纯展示标签的条款见 [ADR-0140](0140-review-slots-and-lens-decoupling.md)（旧评审角色名保留过渡别名）。
- CLI 模型边界与编排优先级由 [ADR-0063](0063-cli-model-pool-and-orchestration-precedence.md) 修订。
- 扩展 [ADR-0013](0013-members-defaults-and-host-identity.md) 的默认值套用，补充 [ADR-0030](0030-optional-review-gate-skill.md) 与 [ADR-0037](0037-app-writes-orchestration-rules.md)：评审工位与 Explorer／Worker 工位原本只由 `list_members` 回报。
- 非交互与只读派发说明由 [ADR-0043](0043-service-prompt-instructions.md) 补充
- “role 兼当编排工位名的旧写法保留”由 [ADR-0050](0050-v1-compatibility-baseline.md) 取代：Explorer／Worker 只用 `seat`，评审角色名仍可用 `role`。
- 工位不受 CLI 名单约束的条款由 [ADR-0053](0053-disabled-cli-runs-for-no-seat.md) 修订：员工里停用的 CLI 不能当工位。
- 工位名由 [ADR-0052](0052-orchestration-specialty-seats.md) 补充 `worker-frontend-easy`、`worker-frontend-hard`，并由其 2026-11-15 修订补充各分组可选的 `<前缀>-medium`（如 `explorer-medium`）。
- 「决策模型」档下工位目录改为用户自定义，由 [ADR-0087](0087-decision-model-recommends-seats.md) 修订。
- 评审、Explorer／Worker 与专项工位套用单一 App 设置的条款由 [ADR-0089](0089-seat-fallback-order.md) 扩展为可按顺序配备选。
- 「决策模型」档自定义任务工位开启同档候选随机选时，续接同一工位沿用原线程抽中的候选（不再改回工位主选），由 [ADR-0093](0093-decision-seat-random-candidates.md) 修订；其余工位、开关关闭、换用不同工位或历史模型不在候选时仍以工位当前模型优先。工位线程曾显式覆盖 `model` 时后续同工位续接沿用上次显式模型，见 [ADR-0151](0151-offload-deterministic-orchestration-rules-to-backend.md)。

## 背景

用户在 App 里给每个评审角色和 Explorer、Worker 的两档选 CLI、模型和档位，服务原本只在 `list_members` 里回报，由 boss 在每次派发时自己传 `model`、`effort`。boss 漏传时（上下文压缩后、续接复核时最常见），服务按员工默认模型运行，跑的不是用户选的模型，评审记录的来源也随之失真。实际出现过：用户为正确性评审选了 `gemini-4-argon-medium`，复核却跑成员工默认的 `gemini-4-argon-high`。

## 决定

- `start_agent` 的 `role` 是 agentnave-review 角色名，或 `explorer-easy`、`explorer-hard`、`worker-easy`、`worker-hard`，并且 `provider` 是该工位的 CLI 时，服务在套用组员默认值之前补上工位的 `model`；工位设了档位且最终模型就是工位的模型时，再补上 `effort`。
- 调用方显式传的 `model`、`effort` 优先。`provider` 不是该工位的 CLI（如 boss 按替换规则换了 CLI）时不套用。
- 回执 `defaults_applied` 先列出「`<role>` seat」及补上的键。工位补上的模型和档位是用户为这个角色单独选的，不受「单独干活」的 CLI 名单、模型名单与档位范围约束（2026-11-01 修订，原先照常过这些校验，名单不含时工位不可用）；宿主排除、Adapter 选项校验与权限档位照常。boss 显式传的值仍按名单校验。
- 显式传 `provider` 时，`review.json`、`orchestration.json` 缺失或损坏仍不套用，由 `list_members` 报告；省略 `provider` 而需工位定 CLI 时必须报错，不回退。会议席位不套用。

2026-11-01 修订：`role` 给用户看，档位名对用户没有意义，于是私聊新增 `seat` 传 Explorer／Worker 档位，`role` 只写具体职责；App 不显示档位名，评审角色名显示中文。`role` 传档位名仍套用工位，兼容已写入宿主的旧规则。

2026-11-01 参数推断修订：续接时，服务在取得原生会话锁前，从本 boss 历史中该原生会话最近一次任务补齐省略的 `provider`、`cwd`、`role`、`seat`，显式值优先，工位选择也随任务保存；旧记录没有 `seat` 时按未选择处理。历史未知或跨 provider 重名时要求补传 `provider`、`cwd`，已知原生会话不允许换 provider；其他 boss 的历史不用于继承，显式传原生会话身份的既有续接与会话归属校验保留。`manager_session_id` 的要求不变。

2026-11-11 续接模型修订：续接时没有工位提供模型、调用方也没传 `model`，服务沿用本 boss 历史中该原生会话最近一次任务的模型和档位，回执 `defaults_applied` 标 `model (session_id history)`、`effort (session_id history)`；显式值和工位的模型仍优先。原先这种续接按 App 或 CLI 的当前默认值运行，用户改了默认模型后，同一线程会在不知情时换成另一个、可能更贵的模型。代价是改 App 默认模型不再影响已有线程的无工位续接，要换模型须显式传。上一段「模型、档位的套用保持原规则」对这种续接不再适用。

2026-12-31 续接档位修订：沿用上一轮的档位不再要求那一轮点名过模型。原先首轮没点名模型时，记录里的档位在续接时被丢掉，只靠 App 探测到的 CLI 默认档位碰巧补上同样的值；默认值一旦读空，同一线程就悄悄降档。现在按模型是否换了来定：

- 上一轮和这次都没有模型（调用、工位、App 默认模型都没给）时，沿用上一轮的档位和 `fast`，模型仍留给 CLI 决定，不拿 `reported_model` 代替用户点名。
- 这次的模型与上一轮记录的相同（调用方又写了一遍，或工位给的就是它）而没给档位时，沿用上一轮的档位；`fast` 在工位线程上仍按 [ADR-0171](0171-one-fast-option-for-codex-and-claude.md) 跟随工位。
- 模型变了，或上一轮没有模型而这次有了，都不带旧档位，按新模型的默认值补。
- 显式值和工位设的档位优先。沿用的档位照常过 App 的可选档位检查，超出时报错并列出可选值，不悄悄换档。
- 启动回执的 `defaults_applied` 列出沿用的 `effort (session_id history)`、`fast (session_id history)`。

代价：没点名模型的线程，如果用户在两轮之间改了 CLI 自己的默认模型，旧档位会用在新的默认模型上；记录里没有可靠依据判断它变了。改 App 或 CLI 的默认档位也不再影响已有线程，要改须显式传。

新任务有 `seat` 或评审 `role` 而省略 `provider` 时，服务按 App 工位定 CLI；工位缺失、未启用或文件损坏报错，工位属于宿主自身 CLI 时提示改用宿主自带子代理。没有工位就必须传 `provider`，新任务仍必须传 `cwd`。

`access` 属于职责，能推断的不让 boss 填：Explorer／评审工位固定 `read`，Worker 工位固定 `write`，服务补上，声明不一致时拒绝，免得 App 显示矛盾的标签。其他任务由 boss 每次声明；续接不继承 `access`，工位按继承的 `seat` 重新得出，没有工位时留空，按可能写入对待。只传新 `role` 视为换职责，不沿用旧 `seat`，否则旧工位会压过新角色。线程转去写文件时，继承旧声明会留下错误的「只读」并跳过并行写入提醒，留空最多多一条提醒。工位不可用时 `list_members` 给出可直接传的 `replacement` 和原因，服务不自动替换，由 boss 决定。继承和推断都在 `defaults_applied` 标明来源；模型、档位及权限参数的套用保持原规则，访问等级仍只作声明。

2026-11-15 访问等级修订：撤销上一段的「固定」和「声明不一致时拒绝」。工位或评审角色推断出的访问等级只是默认值：调用没传 `access` 时由服务补上并在 `defaults_applied` 标明来源，传了就以这次声明为准，不报错；自定义工位、Explorer／Worker 工位、评审角色和生图工位同一条规则。访问等级只是声明，拒绝挡不住写入，只会卡住「先只读调查、确认后在同一线程转入实现」：在执行工位上声明只读，或在探索工位的线程上续接转写，原先都被拒绝。App 显示的是任务这一次实际声明的访问等级，不存在矛盾的标签。续接仍不继承 `access`，不传时按继承的 `seat` 重新得出默认值，所以执行工位线程上的只读追问要每次显式传 `read`。

2026-11-16 续接换工位修订：用 `session_id` 续接原生会话时，调用方显式传入的任务 `seat` 与原线程记录的不同，且该工位配置的主选 CLI（`role_seat` 的主选项）不是这条线程的 CLI，服务直接报错，不再启动任务。原生会话只能在原 CLI 上继续，换到另一 CLI 的工位既改不了实际运行的 CLI，又会把新工位名记进历史；线程只按历史模型跑，名实不符。报错写明原因与三条出路：省略 `seat` 沿用原工位、改选本 CLI 的工位，或不传 `session_id` 用该工位新开线程交接。省略 `seat` 或显式重传原工位名不算换工位（即使 App 事后把该工位改绑到别的 CLI），照常放行并沿用历史模型；显式换到同一 CLI 的另一个工位照常套用新工位的模型和档位；评审 `role` 路径不变。

规则块要求 boss 使用 `seat` 等新参数，旧版服务会以未知参数拒绝，因此本机服务落后于 App 时，App 暂不写入新规则块，已有规则块保留（旧规则的 `role` 写法两边都可用）；关闭编排仍立即移除规则块。服务升级后 App 刷新宿主并补写。

## 取舍

- `role` 不再只是显示标签：boss 随手用了某个评审角色名，也会带上那个工位的设置。名单固定且有专门含义，误用的代价是一次换模型的调用，回执可见。
- 工位补上的模型和档位不受员工名单与档位范围限制；boss 显式传的值仍按名单校验，宿主排除与 Adapter 选项校验照常，不因名单变化退回员工默认。
