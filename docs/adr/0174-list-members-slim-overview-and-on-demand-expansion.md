# ADR-0174：`list_members` 默认总览精简，按工位与平台按需展开

- 状态：已接受
- 日期：2026-12-27
- 修订 [ADR-0137](0137-rule-block-budget-and-on-demand-members.md) 第 3 节与取舍中「默认返回全平台模型摘要」「不提供一次取全部 CLI 详情」的条款
- 沿用：[ADR-0135](0135-meeting-seat-fallbacks.md) 的会议备选契约、[ADR-0155](0155-decision-model-in-front-and-one-seat-catalog.md) 的统一工位表、[ADR-0172](0172-review-depth-and-family.md) 的评审开关与 [ADR-0121](0121-t3-code-orchestration.md) 的 T3 合同；不新增工具，不改内部读目录、自动选位、候选权重、权限与续接逻辑

## 背景

[ADR-0137](0137-rule-block-budget-and-on-demand-members.md) 把 `list_members()` 的默认返回压成每家 CLI 一行摘要后，实际回执仍同时携带所有 CLI 的模型计数与默认模型、顶层账号目录、全平台权限表，以及每个工位和评审槽位首个可用候选的模型明细。随着工位、备选与账号增加，这些内容既占上下文，又容易让主管看到单个模型后误以为某工位只有一个候选（忽视备选顺位或加权随机池）；同时主管偶需核对某一工位的全部候选权重与恢复时间，或一次比对全部平台的模型、账号与健康状态，原先只能逐家反复调用 `list_members(provider=...)` 且无法按工位展开。

## 决定

保持 `list_members` 为唯一目录工具，接受互斥的可选参数 `seat` 与 `provider`（单个 CLI 名或 `"all"`），只调整 MCP 输出层，内部选位与受控通道继续读取完整 `members.list_members()`：

1. **无参总览 `list_members()`**：
   - 将全平台模型摘要改为 `providers: {task, discussion}`，只列当前真正可用的平台名，严格区分任务与讨论可用性：未安装、仅开会、宿主排除、配置受限、用户冻结、冷却、额度用满或账号并发满额的平台不计入可派；编排开启时任务可用性按实际 CLI 确认池（而非被清空的普通场景任务行）计算，且不因编排模式清空普通工位。
   - 默认省略顶层 `accounts`、`permissions` 与模型明细；配置/安装异常经 `provider_errors` 与既有 `*_error`、`frozen` 字段暴露，正常时省略。
   - 保留 `configured`、`host`、`host_source`、`restricted`、`bots`、`review_settings`、`meeting`（保留原有手动备选与 `pinned` 契约）及各类错误/冻结信息。
   - 普通工位（`explorer`、`worker`、`custom_seats`、`image_generation`）与评审槽位（`review`）改为紧凑展示：在 `orchestration` 顶层标明任务工位实际选法 `selection`（`ordered` 或 `weighted_random`，生图与评审始终顺位），各工位只给 `candidates`、`usable`、自定义 `id`/职责/档位与必要的 `fallback_position`（仅顺位且主选跳过时）、不可用时的 `available: false` / `reason` / `alternatives` / `replacement`；仅当确定交还宿主自带子代理时携带 `native: true` 及 `provider`/`model`/`effort`（加权随机混合原生与非原生时以 `native_candidates` 标示，不单列一个模型误导）。
2. **按工位展开 `list_members(seat=...)`**：
   - 覆盖通用工位、自定义工位 ID、生图工位及评审槽位（`review-main`、`review-quick`、`review-verify`，含继承、派生与未配置槽位），只返回该工位的 `seat` 详情，不重复总览目录或固定宿主元信息。
   - 确定性列出全部候选（无随机抽签副作用），包含 `position`、加权随机时的 `weight`、`provider`/`model`/`effort`/`fast`/`account`/`native`、`available`、不可用 `reason`、`blocked_by` 与已有真源恢复时间 `resets_at`（无则省略不虚构）。
   - 与 `provider` 互斥，未知或停用工位、旧评审别名及未知参数明确报错。
3. **单平台与全平台详情 `list_members(provider=...)`**：
   - 单平台（如 `provider="claude"`）保留既有 `provider_details`（新增可选 `any_model`）、`members`、`accounts`、`frozen`、`configured`、`restricted` 兼容入口，并补齐真实 `available_modes`、`installed`（仅未安装时为 `false`）、`permission` 与观测冷却/额度/默认账号并发阻塞 `cooldowns`；同步精简每条模型与账号里重复的 `provider`、与平台一致的默认 `accounts` 列表、合成 `*` 占位行，以及非本平台相关的 `host`/`bots`/工位目录。
   - 全平台 `provider="all"` 按平台键合并返回 `providers: {<provider>: {...}}`，每家平台一次汇总允许状态、`available_modes`、权限、`any_model`、支持选项、已登记模型、账号、冻结与冷却，避免跨数组重复平台名与默认空值，不泄漏账号目录路径、密钥或认证邮箱。

## 取舍

- **保持单一 `list_members` 工具而非拆分新工具**：避免增加始终加载的 MCP 工具数量和 Schema 体积，短说明即可清楚区分无参、按工位、单平台与全平台四种用法。
- **单平台保留 `provider_details` + `members` 顶层结构，全平台用 `providers` 映射合并**：单平台兼顾既有调用方与测试习惯并去除字段级重复；全平台若沿用多组顶层数组会把平台名在 8 家 CLI 的模型、账号、权限与健康项里重复几十次，按平台键合并更紧凑且无歧义。
- **不改动 `members.list_members()` 与 T3 `t3_list_members` 合同**：内部选位、`swarm_seats` 与 T3 路径不受输出层精简影响，降低回归风险。
