# ADR-0107：固定档专项不再排除在小事边界外，收尾改为服务语义汇报，顺位回执自带说明

- [ADR-0043](0043-service-prompt-instructions.md) 修订了本文的「共用收尾汇报句」约定。

- 状态：部分修订
- 日期：2026-11-21
- 2026-12-26 修订：`start_agent` 成功启动（`status="running"`）回执中的 `seat_fallback` 保留 `position`、`fallback_seat`、`random` 与防重派 `note`，将 `skipped[].reason` 中重复的冻结/冷却长教程压缩为简短事实原因（如 `frozen until <timestamp>`、`quota cooldown until <timestamp>`），完整解冻指引继续留在 `list_members` 与失败报错中。
- 共用汇报句加入范围与按项收口，由 [ADR-0133](0133-dispatch-by-context-and-deliverable-granularity.md) 扩展。
- 派发说明收尾句改用户口吻，由 [ADR-0114](0114-tui-runtime-like-a-user.md) 修订。
- 修订 [ADR-0073](0073-dispatch-by-default-with-small-task-boundary.md) 中固定档「且不在已开启的专项范围内……专项范围内的任务都派出」的条款；修订 [ADR-0104](0104-in-app-boss-push.md) 中「用户自定义规则不改写」对旧生成等待句逐字迁移的适用边界（沿用 ADR-0068/0073 仅逐字替换旧生成句、保留用户自写内容的原则）；扩展 [ADR-0043](0043-service-prompt-instructions.md) 的非交互派发指令；补充 [ADR-0089](0089-seat-fallback-order.md) 与 [ADR-0093](0093-decision-seat-random-candidates.md) 的 `seat_fallback` 回执字段。

## 背景

1. 固定档规则块此前把已开启的专项排除在「小事」之外，且 `fixed-seats.md` 要求同时命中多个专项时「能拆就按步骤拆开分别派」。这会让改一行文案或紧耦合的跨题材任务被迫额外冷启动与多次交接；而「决策模型」档本来就没有这项专项排除。专项应只决定「派给谁」，不决定「要不要派」或「是否强行串行拆单」。
2. `agentnave-manager` Skill 此前要求 boss 每次手抄 5 行「收尾三行」模板，验收时缺任一行即机械判未完成。对本机 629 段真实业务私聊（850 次派发）回溯显示：61/63（96.8%）自报「部分」的任务正文已明确披露未完成或未验证项，43 条缺收尾行里 0 条是已完整交付却漏写三行；而服务端若强注固定三行模板，会破坏要求精确纯文本返回的任务。
3. `seat_fallback` 的含义（属用户配置的顺位回退或随机抽中，不算静默换模型，无需改派）此前在三份 Skill 重复说明，规则块末条也与 `wait` 工具和回执 `next` 重复解释等待分支。

## 决定

- **固定档专项与小事边界解绑**：`orchestration_rules.json` 的 `shared` 段去掉「且不在下列专项范围内」与「和专项范围内的任务」，与 `decision_shared` 保持同一条小事边界；配套调整 `fixed-seats.md` 中同时命中多个专项时的默认选工位方法（默认按主要交付物派给一个工位，仅在各部分可并行或需要不同原生工具时才拆开分别派）。
- **规则块收拢等待底线**：`shared`、`decision_shared` 与 `meetings_only_tail` 删去 `wait(wait_seconds=0)` 与 App 提示分支复述，保留「以回执 `next` 和 `follow_up` 为准收齐结果」及产物验收底线；托盘 `apps/tray/src/rules/roles.rs` 补充逐字旧句迁移，平滑更新自定义档里逐字匹配的旧生成句（不改写用户自写规则）。
- **收尾要求改为服务语义提示**：`SUBAGENT_INSTRUCTIONS`（ADR-0043）在原有与具体任务无关的阻塞与待决定汇报句中补入未满足要求与未验证范围，通过共用的派发前缀作用于全部私聊与会议席位，不注入固定三行格式；具体返回格式仍归 Skill 与调用方决定（保持 ADR-0043、ADR-0068 归属不变），纯观点交换的会议讨论轮仍按 `studio.md` 照常作答。Skill 删去手抄三行模板与「缺任一行即判未完成」的机械门控，改为按实际产物和正文语义验收（调用方显式要求固定格式时仍按约定验收）。
- **`seat_fallback` 回执自描述**：`SeatFallback` 增加 `note` 字段，直接注明本次是用户配置的顺位回退还是随机抽中、无需改派；三份 Skill 对 `seat_fallback` 的重复说明精简为指向回执 `note` 的一句说明。

## 取舍

- 不在服务端强制注入或正则解析固定三行格式：避免干扰精确输出任务、避免增加脆弱解析逻辑，代价是失去统一的正则末行标签；仍保留语义汇报要求与产物验收，必要时可由调用方在单次任务中显式指定结构化输出。
- 固定档仍保留「派发是默认做法」与 `lead_only` 开关：本 ADR 不放宽中等单线任务的外派边界，后续按对照实测再评估是否进一步修订 ADR-0073。

2026-11-21 后续复核：对照实测已完成，维持 [ADR-0073](0073-dispatch-by-default-with-small-task-boundary.md) 默认派发边界不变，结论补记于 ADR-0073 末尾。
