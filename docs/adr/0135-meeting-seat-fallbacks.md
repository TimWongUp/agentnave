# ADR-0135：开会席位支持按顺位配置备选，新建会议自动切换并在 `list_members` 同步报告

- 状态：部分修订；规则块不再逐席列出开会席位，`run_round` 省略 `members` 时由服务按 App 席位开会，见 [ADR-0137](0137-rule-block-budget-and-on-demand-members.md)；席位与备选可另选模型，同席判重计入固定的模型，由 [ADR-0166](0166-orchestration-page-and-pinned-meeting-seats.md) 修订
- 日期：2026-11-29
- 修订 [ADR-0083](0083-meetings-only-preset.md) 第 4 条与 2026-11-12 修订中「服务忽略 `orchestration.json` 的 `meeting` 字段」「开会席位不配备选」：服务在 `list_members` 读取并报告开会席位及备选的当前可用状态，退库清单同样清理其中已撤掉的 CLI。
- 扩展 [ADR-0089](0089-seat-fallback-order.md) 的备选顺位模型到开会席位（撤销其中「开会席位不在范围内」的例外）。
- 沿用 [ADR-0083](0083-meetings-only-preset.md) 2026-11-12 修订：开会席位及其备选只选 CLI 与可选 Claude 账号，模型与档位继续统一读取员工页「开会」场景设置，不在席位上单独保存。
- 沿用 [ADR-0108](0108-multi-account-isolation.md) 与 [ADR-0127](0127-per-account-concurrency-limit.md)：同一席位按 `(provider, account)` 判重；已移除账号与并发满额（含同次新建多席合并计数）均视作该顺位不可用。

## 背景

此前只有评审与任务编排工位支持备选顺位，开会席位在 `orchestration.json` 中只存单个 `{provider, account?}`，托盘编辑页对 `discussion` 场景也隐藏了「添加备选」。当某一席的主选 CLI 遭遇额度冷却、账号并发满额、未安装或被停用时，`run_round` 直接拒绝开会，boss 不得不再查 `list_members` 或手动换成员重试。

## 决定

- **配置与界面**：`orchestration.json` 的 `meeting.seats[]` 在主选 `(provider, account?)` 之外可保存最多 3 条 `fallbacks`（每条只含 `provider` 与可选 `account`）。同一席位的主选与各备选按 `(provider, account)` 判重，不允许重复；不同席位之间仍允许选用同一 CLI 或账号（[ADR-0083](0083-meetings-only-preset.md)）。托盘「编排」页的开会席位行复用统一的「添加备选」与「移除」交互；生成规则块时，席位带备选则在规则行内按顺序列出备选（无备选时文本格式不变）。写入规则块前遇到已移除账号、读取文件遇到已撤掉的 CLI 时，优先由下一条可用备选顶替主选，无可用项才退回 `null`（交由 boss 选择）。
- **`list_members` 状态报告**：当前宿主有效编排档位属于支持开会默认席位的档位（`meetings`、`split`、`decision`，含旧值 `parallel`；以及外部为 `off`、仅在 T3 Code 选中启用的 `t3_only` 主线程）且 `orchestration.json` 配置了 `meeting` 时，`list_members` 在响应中返回 `meeting`（含 `count` 与各席 `seats` 的有效「开会」模型/档位、可用性、`fallback_position` 与 `fallbacks` 状态明细），按「开会」场景判断安装、启用、账号注册、模型池、健康冷却与账号并发上限；`off`（未开启 `t3_only` 时）或 `custom` 档位不返回 `meeting`。
- **`run_round` 新建会议自动按顺位切换**：`run_round` 的 `members` 每项（`GroupSeatSpec`）支持可选 `fallbacks`（最多 3 条，同席按 `(provider, account)` 判重）。仅在新建会议（`group_id` 为空）且该席未显式指定 `provider_options.model` 时，按 `[主选, *fallbacks]` 顺序校验每条候选的账号注册、CLI 安装、员工「开会」场景启用与选项合法性、健康冷却及账号并发上限（对本次 `members` 同批选中的相同 `(provider, account)` 合并计入并发余量）；选中首个全部可用的候选，在新建回执的 `members[]` 中按需要附带 `seat_fallback`（注明 `position`、被跳过的候选及原因、固定 `note`）。若全部候选都不可用，仍交由现有路径报错，不静默替换未经用户配置的 CLI；已有会议后续轮次保持既定席位与原生会话，不按顺位切换。

## 取舍

- **不改变既有显式点名语义**：只有调用方（boss 按规则块或 `list_members`）在 `run_round` 传入 `fallbacks` 时才按顺位自动切换；用户点名特定 CLI 时 boss 只传主选、不带 `fallbacks`，服务绝不静默换成其他 CLI。
- **不引入逐席模型覆盖**：开会备选与主选一致，只选 CLI 与账号，模型与档位始终以员工页「开会」设置为唯一真源；这样既消除了多处配置漂移，也让备选切换继续受员工「开会」模型池约束。
- **旧版与异常配置兼容性**：未升级的旧版服务会忽略 `orchestration.json` 的 `meeting` 字段，但在 `run_round` 传入 `fallbacks` 字段时会因 `GroupSeatSpec` 严格校验报错；本机与文档要求的服务／托盘版本对齐后即可使用。新版服务端通过 `OrchestrationFile` 校验 `meeting`（异常时会如实报整份编排配置无效，而不是静默吞掉 `meeting` 配置；主选上遗留的 `model` / `effort` 键沿用 Rust 规则，按任意 JSON 值类型接受并忽略）。
