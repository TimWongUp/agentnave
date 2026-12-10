# ADR-0090：配额按额度组冷却，宿主同类 CLI 按 boss 选择处理

- 状态：部分修订
- 由 [ADR-0150](0150-seat-pick-records-and-quota-aware-candidates.md) 修订：候选可用性除冷却外，再看托盘写的 `quota.json`，已用满且尚未重置的账号不可用。
- 由 [ADR-0144](0144-bots-on-clean-accounts.md) 修订：干净账号的配额冷却记在它登记的原账号上，与原账号同进同退。
- 私聊同类三选一不再被环境变量排除项压过的条款由 [ADR-0096](0096-auto-heal-legacy-self-exclusion-and-recovered-faults.md) 修订：与当前宿主相同的排除项不起作用。
- 私聊同类 CLI 一律默认交给宿主自带子代理的条款由 [ADR-0094](0094-antigravity-host-cli-defaults-to-launch.md) 修订：默认值按宿主能力决定，Antigravity 默认由 AgentNave 启动，其他宿主仍默认交给宿主自带子代理。
- 同类宿主判定与按账号冷却由 [ADR-0108](0108-multi-account-isolation.md) 修订：私聊同类宿主判定收紧为「同 CLI 且同账号」，同 CLI 不同账号由服务直接启动；配额冷却按账号独立记录在 `accounts.<id>` 下。
- 日期：2026-11-14
- T3 主线程不做宿主同类处理，由 [ADR-0121](0121-t3-code-orchestration.md) 修订。
- 修订 [ADR-0081](0081-account-cooldown-duration.md) 的「冷却仍按请求的模型记录」：配额失败优先按额度组冷却；修订 [ADR-0013](0013-members-defaults-and-host-identity.md) 的单任务排除宿主同类 Provider、[ADR-0089](0089-seat-fallback-order.md) 的同类顺位一律交还 boss 及配额冷却可用性判断。补充 [ADR-0087](0087-decision-model-recommends-seats.md) 的候选可用性和 [ADR-0074](0074-app-seat-model-source-and-claude-family-aliases.md) 的执行边界。
- 不改变：[ADR-0081](0081-account-cooldown-duration.md) 的认证、计费冷却规则；[ADR-0074](0074-app-seat-model-source-and-claude-family-aliases.md) 使用宿主原生子代理时的同系列别名规则；[ADR-0031](0031-prompt-only-orchestration.md)、[ADR-0043](0043-service-prompt-instructions.md) 的派发说明与单向编排约定；会议席位及生图工位的宿主同类边界。
- 2026-12-04 修订：私聊派发入口按 [ADR-0117](0117-private-dispatch-without-skill.md) 合并。

## 背景

Antigravity 的用量查询实测分为「Gemini Models」和「Claude and GPT models」两组，每组各有周窗口和五小时窗口，同组模型共用额度；Codex 的查询只有一份「codex」额度，含五小时窗口和周窗口，所有模型共用。现有冷却只记失败的模型，即使用量查询能对应额度组并取得重置时间，同组其他模型仍会被派发。本次实际有三个不同的 Antigravity Gemini 模型先后报 RESOURCE_EXHAUSTED 429。

私聊派发遇到宿主同类 CLI 时，目前服务不启动，返回 `not_started` 回执，交 boss 使用宿主自带子代理。有些宿主无法为原生子代理指定精确模型版本；原生子代理也不进入 AgentNave 的历史、办公室、隔离目录和权限档位。

## 决定

- **配额按额度组冷却。** 各 Provider Adapter 声明模型到额度组的映射，配额失败能对应到组时记录组级冷却，同组模型均视为冷却；对应不到时仍按请求的单个模型冷却，未指定模型时仍按 CLI 冷却。Antigravity 使用上述两组，Codex 所有模型属于一组。映射是 Provider 专属知识，放在 Adapter，核心不按 CLI 名分支。
- **派发前按同一范围判断。** 可用性判断同样匹配额度组；与 ADR-0089 的备选顺位配合，同组备选一起跳过，不同组或其他 CLI 的备选不因该组冷却而被跳过。同组任一模型调用成功即清除该组冷却，托盘可手动解除整组；认证和计费类冷却不变。
- **组级记录是共享合同。** 冷却仍记录在数据根 `provider-health.json`，服务与托盘共同写入。旧版托盘或服务可能忽略组级记录，接受这一兼容代价。
- **私聊同类 CLI 按 boss 三选一。** 用户在 App 按 boss 选择，读同一规则文件的 boss 共用选择；App 写入数据根 `orchestration.json`，服务读取。仅影响 `start_agent` 私聊派发：

  1. 交给宿主自带子代理（默认）：服务返回 `not_started` 回执，带该顺位的模型和档位。
  2. 由 AgentNave 启动：服务像派其他 CLI 一样启动宿主同类 CLI 子进程，该 boss 的单任务不再排除同类 Provider。子进程与 boss 共用同一账号的登录和额度。
  3. 跳过，换下一个：同类 CLI 顺位视为不可用，按 ADR-0089 取下一个可用顺位；「决策模型」档下只配了宿主同类顺位的工位不进候选，全部不可用时按现有方式报告。
- **单向编排与会议边界不变。** 服务启动的同类子进程与其他 CLI 一样，由服务在每次派发前统一加子代理说明约束嵌套派发，不加运行时拦截（ADR-0031、ADR-0043）；这是行为约定，不是安全隔离。正常运行的服务子进程不会被 App 当成新的 boss：App 工作区来自服务记录，原生会话文件只用于识别 boss 入口。会议本来就可加入宿主同类 CLI，不受三选一影响。生图工位仍不接收宿主同类 CLI，生图顺位中的同类 CLI 总是跳过。

## 取舍

- **不按整个 CLI 冷却配额。** Antigravity 的 Gemini 组用完时 Claude/GPT 组仍可用；聚合 CLI 更容易误挡无关模型，ADR-0081 的原有理由仍成立。
- **按真实额度组，不把模型名前缀当合同。** 实测两个 CLI 的额度组与供应商系列一致，但 Adapter 声明的真实额度组更贴近实际；前缀可作为 Adapter 内部实现手段。对应不到组时宁可按模型，避免误挡。
- **三选一替代两个独立开关。** 「允许同类独立干活」和「跳过同类」同时打开会自相矛盾，三选一直接表达结果；不设全局单一值，因为不同宿主的原生子代理能力差别大。
- **不在服务端拦截子进程调用 AgentNave。** 派发前已有服务统一追加的说明，模型遵守能力足够；拦截还需另行识别 Codex（MCP 进程收不到环境变量标记）、Pi 和 Grok（MCP 进程进入新的进程会话），耗费资源。ADR-0011 的祖先进程识别也曾误禁正常宿主，接受行为约定可能不被遵守的限制。

2026-11-18 补充：Codex 的「所有模型同组」只适用于官方路由的模型。托盘或网关（如 magpie）可以把 Codex 接到第三方路由，其模型 slug 带路由前缀（`trae-cn/…`、`grok/…`、`google/…`），额度不在官方 Codex 额度里。Codex Adapter 因此只把不带 `/` 的模型归入「codex」组，带前缀的按单个模型冷却，官方额度耗尽不再误挡第三方模型，反之亦然。前缀只是 Adapter 内部判断手段，不是合同；第三方路由的真实额度是否互相共享仍不可知，沿用「对应不到组时按模型」。
