# ADR-0138：T3 工位只对本机有效，派到其他机器时按那台的模型列表选

- 状态：部分修订
- 日期：2026-11-30
- 修订 [ADR-0121](0121-t3-code-orchestration.md) 第 4 节「三份列表各管一件事」与第 5 节的先选位规则句：先调 `recommend_seat` 只适用于派到本机的任务；派到其他机器的任务不调它，按那台机器的 T3 模型列表选。
- 修订 [ADR-0137](0137-rule-block-budget-and-on-demand-members.md) 第 1 节的规则块上限：固定文字最坏组合由不超过 4.0 KB 改为不超过 4.2 KB（实测最坏约 4.12 KB）。
- 沿用：工位的账号、模型和推理档是用户指定的设置（ADR-0121）；规则块只放授权与边界、方法放工具描述与回执（[ADR-0068](0068-rules-hold-authorization-skill-holds-method.md)、ADR-0137）。
- 2026-12-04 修订：本地与远程的入口选择统一写入 T3 全局规则。
- 2026-12-13 修订：第 3 条不再禁止或强制宿主调用 `orchestrator_capabilities`，该工具的调用时机由宿主自行管理；规则块仅规定本机未点名选位以 `recommend_seat` 回执 `target` 为准，用户点名与远端按目标机模型列表。
- 由 [ADR-0153](0153-specialist-identity-and-execution.md) 第三期修订：本机 `recommend_seat` 混批逐项互斥输出 `target`/`start_bot`/阻塞（仅选位不启动），远端（`remote=true`）不外带本机专业员工与记忆并拒绝点名本机员工；第 3 条规则块同步更新（仍保持在 4.2 KB 上限内）。
- 2026-12-21 修订（Issue #724）：跨机派发在目标机默认按目标环境对等主 Boss（Peer Boss）运作。`recommend_seat(remote=true)` 收口为仅签发 `clientRequestId`、中英文跨机主 Boss `brief_suffix` 与目标机 `orchestrator_capabilities(environmentId)` 选模指引（当时注明跨机 `delegate_task` 不支持 `isolation="worktree"`，该限制已由 2026-12-31 修订取消）；不查本机工位、不调本机决策模型、不返回本机 `candidates`，并拒绝本机 `seat`、`bot` 与 `swarm_role`（`sub_boss` 与 `worker` 一并拒绝，调用时省略）。第 2 条仍坚持目标机模型从 `orchestrator_capabilities(environmentId)` 选出、不借用本机工位。
- 2026-12-31 修订：上游 T3 Code 已支持跨机 `delegate_task` 使用 worktree 隔离，取消第 2 条及 2026-12-21 修订中的禁令。跨机写任务或需要隔离时可按需传 `isolation="worktree"`。远端 worktree 从目标环境的默认分支创建，看不到本机未推送的提交；旧版对端拒绝跨机 worktree 时停止并如实上报阻塞，禁止退回原地共享目录写入。远端先查后改（`may_implement=true`）从首次委派起就用 worktree；本机的换候选与 `shared` 例外不适用于远端任务。服务不探测对端版本，由 T3 自行拒绝并说明原因。

## 背景

T3 可以把 `delegate_task` 派到用户连接的其他机器（`target.environmentId`），子线程在那台机器上用它自己的 CLI、登录和项目目录运行。

AgentNave 的 T3 工位（`t3-seats.json`）只存 T3 账号实例 ID、模型名和推理档，可用性也只按本机 T3 的缓存判断，没有「哪台机器」这一维。实例 ID 在各机器上同名却不同义：同样叫 `claudeAgent`，本机是官方登录，另一台可能没登录、走第三方中转。boss 把 `recommend_seat` 的候选原样照抄、再加上 `environmentId` 时，T3 照样接受，在另一台机器上悄悄用错模型，没有任何一处拦下。

另外，远程 `delegate_task` 不写 `providerInstanceId` 和 `model` 时，T3 继承发起线程的选择，不用那台机器的默认模型；`orchestrator_capabilities(environmentId)` 也不返回那台机器的默认模型，只在 T3 0.1.14 起给用户收藏的模型标 `favorite: true`。

## 决定

1. **工位只对本机有效。** `recommend_seat` 的候选与回执只用于本机的 `delegate_task`，不给它们加 `target.environmentId`；工具描述说明作用范围，回执要求照用目标。
2. **派到其他机器时绝不使用本机工位。** 调用 `recommend_seat(remote=true)`（省略 `seat`/`bot`/`swarm_role`）时，服务不查本机工位或决策模型、不返回本机 `candidates`，只返回 `clientRequestId`、跨机主 Boss `brief_suffix` 与目标机选模 `next`；boss 从 `orchestrator_capabilities(environmentId)` 的模型列表里选，依次取用户点名的模型、那台机器上标为收藏的模型、按任务难度合用的模型，显式写出 `environmentId`、`providerInstanceId` 和 `model`（写任务或需要隔离时按需传 `isolation="worktree"`，边界见 2026-12-31 修订），并告诉用户用了哪个。
3. **规则块写明这条例外。** 首条仅规定本机未点名的模型选择以 `recommend_seat` 回执 `target` 为准并原样传 `delegate_task`，用户点名与远端按目标机模型列表，不禁止或强制宿主调用 `orchestrator_capabilities`（由宿主自行管理）；正式文案以 `src/agentnave/orchestration_rules.json` 为准。远程候选顺序在同一节。

## 取舍

- **不按机器分别配工位**：App 读不到远端机器有哪些实例和模型，要另设取得方式；远端派发用得还少，先用那台机器自己的列表与收藏。用得多了再按机器配工位、给 `recommend_seat` 加目标机器参数。
- **收藏先于按难度挑**：收藏是用户在那台机器上自己选的，最接近「用户指定的设置」；没有收藏标记（T3 0.1.13 及以前）时才由 boss 按难度挑。
- **规则块上限 4.2 KB**：本地和远程的选位规则在首次派发前可用，服务说明遵循 [ADR-0117](0117-private-dispatch-without-skill.md) 的分工。
