# ADR-0138：T3 工位只对本机有效，派到其他机器时按那台的模型列表选

- 状态：已接受
- 日期：2026-11-30
- 修订 [ADR-0121](0121-t3-code-orchestration.md) 第 4 节「三份列表各管一件事」与第 5 节的先选位规则句：先调 `recommend_seat` 只适用于派到本机的任务；派到其他机器的任务不调它，按那台机器的 T3 模型列表选。
- 修订 [ADR-0137](0137-rule-block-budget-and-on-demand-members.md) 第 1 节的规则块上限：固定文字最坏组合由不超过 4.0 KB 改为不超过 4.2 KB（实测最坏约 4.12 KB）。
- 沿用：工位的账号、模型和推理档是用户指定的设置（ADR-0121）；规则块只放授权与边界、方法放工具描述与回执（[ADR-0068](0068-rules-hold-authorization-skill-holds-method.md)、ADR-0137）。

## 背景

T3 可以把 `delegate_task` 派到用户连接的其他机器（`target.environmentId`），子线程在那台机器上用它自己的 CLI、登录和项目目录运行。

AgentNave 的 T3 工位（`t3-seats.json`）只存 T3 账号实例 ID、模型名和推理档，可用性也只按本机 T3 的缓存判断，没有「哪台机器」这一维。实例 ID 在各机器上同名却不同义：同样叫 `claudeAgent`，本机是官方登录，另一台可能没登录、走第三方中转。boss 把 `recommend_seat` 的候选原样照抄、再加上 `environmentId` 时，T3 照样接受，在另一台机器上悄悄用错模型，没有任何一处拦下。

另外，远程 `delegate_task` 不写 `providerInstanceId` 和 `model` 时，T3 继承发起线程的选择，不用那台机器的默认模型；`orchestrator_capabilities(environmentId)` 也不返回那台机器的默认模型，只在 T3 0.1.14 起给用户收藏的模型标 `favorite: true`。

## 决定

1. **工位只对本机有效。** `recommend_seat` 的候选与回执只用于本机的 `delegate_task`，不给它们加 `target.environmentId`；工具描述与回执写明这一点。
2. **派到其他机器时不调 `recommend_seat`。** boss 从 `orchestrator_capabilities(environmentId)` 的模型列表里选，依次取用户点名的模型、那台机器上标为收藏的模型、按任务难度合用的模型，显式写出 `providerInstanceId` 和 `model`，并告诉用户用了哪个。
3. **规则块写明这条例外。** 先选位句限定为「派到本机的任务」，T3 段点名直派那行补上「派到其他机器时工位不适用，不调 `recommend_seat`，从那台的模型列表依次取点名的、收藏的、按难度合用的」。MCP 说明（T3 段，主／子线程一致）写同一条作第二道，并说明不写 `providerInstanceId` 和 `model` 会继承发起线程的选择。

## 取舍

- **不按机器分别配工位**：App 读不到远端机器有哪些实例和模型，要另设取得方式；远端派发用得还少，先用那台机器自己的列表与收藏。用得多了再按机器配工位、给 `recommend_seat` 加目标机器参数。
- **收藏先于按难度挑**：收藏是用户在那台机器上自己选的，最接近「用户指定的设置」；没有收藏标记（T3 0.1.13 及以前）时才由 boss 按难度挑。
- **规则块与 MCP 说明都写，规则块上限放宽到 4.2 KB**：T3 里的 Claude 在首步之后才连上 AgentNave（ADR-0121），只写在 MCP 说明里，首次派发就派到其他机器时看不到；为守 4.0 KB 去压其他句子会损害照做效果，用户决定放宽上限。MCP 说明 T3 段的内部上限同时从 600 字符放宽到 1000，整段仍低于 3500 字节的总上限（[ADR-0117](0117-private-dispatch-without-skill.md)）。
