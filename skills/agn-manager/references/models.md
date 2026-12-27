# 点名与冷却

用户点名 CLI、模型或参数，工位不可用或在冷却，或未开启编排要从 `members` 选人时读本文。

## 未开启编排

- `list_members()`（同一聊天复用结果）默认返回按任务与讨论区分的可用平台名（`providers.task` / `providers.discussion`，不含仅开会、受限、冻结或不可用平台）、紧凑工位与评审摘要（含候选数 `candidates`、可用数 `usable`、实际选法 `selection` 与确定性 `native` 交还模型），以及 `review_settings`、会议、专业员工、冻结与报错，默认省略顶层账号、权限和模型明细。需要展开某工位全部候选、顺序/权重与恢复时间时传 `seat="..."`；需要查看登记模型、完整可选模型（`selectable_models`）、努力档、默认、`any_model`、账号、权限、冻结/冷却与支持参数时传 `provider="..."` 或 `provider="all"`（`seat` 与 `provider` 互斥）。模型行内 `modes` 省略表示所有模式可用，空数组表示均不可用，`default=true` 表示两模式均为默认，模式列表表示仅这些模式默认。
- 模型和档位由服务按 App 设置传入（直接体现在回执的 `model`/`effort`）；App 没配模型时临时用 CLI 自身的模型与档位。

## 开启编排

- 开启指 `list_members` 的 `orchestration.enabled=true`，「只开会」档为 `false`，按未开启处理。服务不再提供普通任务候选池，也不借用其场景默认值（关闭编排后恢复保留的普通任务配置）；会议仍独立配置。用户未点名 CLI 时传 `seat`（另写 `role` 说明职责）或评审 `role`。
- 固定分组只有通用探索和通用执行。界面制作、写作、网页调研等预设添加后都是自定义工位，按 `list_members.orchestration.custom_seats` 返回的 ID、职责和难度选用，不再受静态读写类型限制。
- 用户点名的 CLI 已启用、却没有绑定它的工位或评审 `role` 时，仍可私聊（宿主同类 CLI 能否启动取决于 App 的主管设置），但不会补 task 默认模型：直接派；需要挑具体模型时查 `list_members(provider=...)`（或 `provider="all"`），`any_model` 为 `true`（或包含对应模式）时可省略 `model` 或传未列出的具体模型名（不填字面量 `*`），否则从列出的模型里选一个写进 `provider_options.model`。编排开启时行上的 `default` 仅表示会议默认，不当作 task 默认。没有可用模型时报告缺项，不自行扩大名单或换 CLI。

## 用户点名参数

- `model`、`effort` 等参数放在 `provider_options` 里，写在顶层会被拒绝。`fast`（Codex、Claude）更快但更耗额度，只在用户明确要求时传 `true`，工位自带的由服务套用；不支持的模型会被拒绝，不要改模型去凑。不必先查，直接派；被拒时把报错里的候选告诉用户，换模型或账号须用户授权。要看支持参数、账号、权限或冻结/冷却时调 `list_members(provider=...)`（或 `provider="all"`）；未安装会标 `installed: false`，模型参数问题标在对应 `error`，不检查登录。
- 用户指定字段覆盖默认，但不得超出允许范围；要求原生设置时须同时清除对应 App 默认字段。
- 员工页 CLI 级可用模型名单共同约束普通任务、编排工位与会议，工位和会议只能选其中的模型；绑定失效时先报告并修复配置，不自动扩大允许名单或换模型。

## 工位不可用与冷却

- 工位 `available` 省略即可用。新派发默认由服务按主选和备选顺位取第一个可用（开启同档随机时，分组与自建工位改为每次在当前可用候选中按用户设的权重独立随机挑一个，可能连续挑中同一个，见 [决策模型选位](decision.md)），只在启动前挑选，任务启动后才失败的不重试；`available=false` 只在全部顺位都不可用时出现。派发被拒绝、因 CLI 未安装启动失败或全部顺位不可用时，按主文件「CLI 与模型」用 `reason` 和 `replacement` 处理。`list_members()` 紧凑给出各工位的 `candidates`、`usable` 与 `orchestration.selection`（顺位生效的是备选时带 `fallback_position`，全部不可用时汇总 `reason`）；需要看某工位全部候选、权重与恢复时间时调 `list_members(seat=...)`（确定性只读，不抽签）。
- CLI 或模型在冷却时该顺位不可用，同额度组的模型一起冷却：认证冷却持续到解除，配额按重置时间冷却（最长 8 天，取不到时冷却 1 小时），计费冷却 30 分钟。
- 用户在当前对话明确要求停用某个 CLI、模型或账号一段时间时，调 `set_provider_cooldown(provider=..., model=..., account=..., until=... 或 minutes=...)`，最长 8 天，到期自动恢复；省略 `account` 冻结全部账号，对本机所有主管会话生效，不影响运行中的任务。不自行推断时长，用户没说到什么时候就先问。报错写「frozen by the user」是用户冻结，不是额度用尽，换别的 CLI，不擅自解除。
- 用户可在 App 解除冷却；仅当用户在当前对话明确要求解除时，调 `clear_provider_cooldown(provider=..., model=..., account=...)`，省略 `model` 解除该账号全部冷却；每个账号独立冷却，具名账号用 `list_members(provider=...)`（或 `provider="all"`）的 `accounts` 里的 id 指定，省略 `account` 清默认账号的冷却和对全部账号设的冻结。返回 `cleared: false` 表示还有范围更大的冻结，按 `still_frozen` 里的范围再解除。

## 配额阻断后的同 CLI 换模型续接

长线程中途遇配额阻断（`execution_blocked`、`failed` 或续接被「cooling down」拒绝）时，先试同 CLI 换模型续接，再考虑跨 CLI 新开线程重交接：

- 服务在配额阻断提示与冷却报错中已直接列出同 CLI 未冷却额度组的可用备选模型（`Same-CLI alternatives`）；先 `cancel` 仍在运行的阻断任务，再用原 `session_id` 续接并把选中的备选（优先同档或更低档，不贸然升档）传进 `provider_options.model`（ZCode 另按提示附 `effort`）。
- 若报错未列出任何同 CLI 备选（如全部在冷却或共享同一额度组），或换一次后仍立刻触发同类阻断，改走跨 CLI 新开线程交接。
- 工位线程显式换模型后，后续同工位续接省略 `model` 时服务自动沿用上次显式模型（见回执 `model`），无需每轮重复手传。
