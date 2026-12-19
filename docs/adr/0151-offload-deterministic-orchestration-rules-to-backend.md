# ADR-0151：将确定性编排规则下沉至后端并精简规则块与 Skill

- [ADR-0043](0043-service-prompt-instructions.md) 修订了本文的「Adapter 附言放在派发前缀」约定。

- 状态：部分修订
- 由 [ADR-0155](0155-decision-model-in-front-and-one-seat-catalog.md) 修订：专项同难度回退也覆盖自建卡片，不再只限分工协作档。
- 日期：2026-12-10
- 修订 [ADR-0065](0065-predefined-specialist-roles.md)：「专项到通用的选择保留给 boss」改为已启用专项的全部顺位不可用时，由服务按 `fallback_group` 自动回退至同难度可见通用工位并在回执 `seat_fallback` 注明；已停用专项仍拒绝、绝不复活，且绝不跨难度。
- 修订 [ADR-0137](0137-rule-block-budget-and-on-demand-members.md)：第 2 节「App 没有开会席位或有空位时拒绝」改为省略 `members` 和 `seats` 建会时，若 App 开会席位有空位（或全空），由服务从可用会议默认组员自动补齐至配置席位数（优先不同 CLI）；托盘生成规则块时按目标文件的实际读取宿主过滤宿主专属提示句。
- 修订 [ADR-0038](0038-role-applies-app-seat.md) 与 [ADR-0089](0089-seat-fallback-order.md)：工位线程在某轮显式覆盖 `model` 后，后续同工位续接若省略 `model`，服务沿用该线程上次显式指定的模型与档位（写进 `defaults_applied`）而非回弹到工位主选；配额冷却与阻断提示直接列出同 CLI 未冷却额度组的可用备选模型。
- 修订 [ADR-0074](0074-app-seat-model-source-and-claude-family-aliases.md) 与 [ADR-0089](0089-seat-fallback-order.md)：顺位候选命中宿主自带子代理（`native_seat`）但无法映射到该宿主子代理参数时（如 Claude 固定 `[1m]` 模型、Antigravity 带 `effort`），在选位阶段即判为不可用并继续尝试后续顺位；可映射的 `native_seat` 回执附带结构化 `native_dispatch` 字段（工具名与参数字典）。
- 修订 [ADR-0043](0043-service-prompt-instructions.md)：允许 Adapter 通过只读钩子 `extra_task_instructions(request)` 声明该 CLI 所需的固定派发附言（仍禁止在 `adapter.prepare()` 内静默改写 `prompt`），由核心 `InvocationManager.prepare()` 统一拼接并在 `defaults_applied` 留痕；首个使用方为 `AntigravityAdapter` 的工作目录锚定说明。
- 不改变：[架构文档](../context/architecture.md) 中“薄本地 STDIO MCP 服务、不内置 DAG/调度器/跨重启恢复、授权边界与语义判断归 boss、续接不继承 `access`”等不可约边界，不新增进程内易失状态（`restart_safe` 不受影响）。

## 背景

审计当前全局规则块（`orchestration_rules.json`）、MCP 工具描述与回执、以及 4 个内置 Skill（共 1,165 行）并结合实测基线（Claude Sonnet medium、Antigravity Gemini 4 Hydrogen medium、Codex DeepSeek high，9 组场景）发现：

1. **大量确定性选择仍靠文字让 boss 自己推演并多跑往返**：
   - `orchestration_roles.json` 早已为每个专项声明了 `fallback_group`，但运行时从未读取；专项冷却时，boss 必须先撞错再查 `list_members` 重派（实测 Claude Token 暴涨 2.7 倍，Codex 首派拖到 43 秒、读 Skill 消耗 251k Token）。
   - App 开会只配部分席位时，`run_round` 直接拒绝，逼着 boss 先查 `list_members` 再手拼完整 `members`（实测 Claude 7 次调用、331k Token，Antigravity 与 Codex 均翻倍以上）。
   - 配额阻断后同 CLI 换模型续接时，服务手头已有模型池与额度组冷却表，却只回一句英文外链指向 `models.md`，且后续每次续接忘传 `model` 都会回弹到冷却中的主选。
   - `native_seat` 阶段已能判断宿主自带子代理是否支持该模型/档位，却仍把它选出来吐一段长英文让 boss 自己判不可用。
2. **静态规则块与 Skill 存在跨文件重复与无关宿主噪音**：
   - Codex 专属的“按确切工具名查派发入口”被写入 Claude、Antigravity 等所有宿主的规则文件。
   - 规则块与 Skill 复述了服务端已强制报错的校验（如 `seat='auto' needs access`、各 CLI 等待细则、7 份 CLI 参考重复的默认模型句、Antigravity 手抄 `Cwd` 锚定说明）。
3. **暂不引入各宿主 `SessionStart` 钩子注入**：对比 Orca 源码确认各家钩子机制高度碎片化（Antigravity 无 `SessionStart`、Codex 首轮才发、Grok 混读 Claude 钩子），不值得引入高侵入维护负担。

## 决定

1. **P0 规则块按读者过滤与文案去重**：
   - `orchestration_rules.json` 将宿主专属句（如 Codex 查入口句）拆为按读取宿主条件拼接的条目，托盘 `apps/tray/src/rules.rs` 仅向包含对应宿主的规则文件写入该句；同时清理规则块和 Skill 中对服务端校验、等待指引、默认模型句与通用权限警告的重复复述（保留 Codex 5,000 字节 schema 预算所必需的 `dispatch.md`）。
   - `meeting_defaults` 在有默认席位总数时统一使用一条简洁规则（服务负责补齐空位，保留“超过 6 席须用户指定”授权条款）。
2. **已启用专项的同难度自动回退（`fallback_group`）**：
   - 派发新任务选定已启用专项（如 `worker-frontend-easy`）且其全部顺位不可用时，若其 `CatalogRole.fallback_group`（如 `worker`）也在当前可见启用分组中，服务自动尝试同难度通用工位（`worker-easy`）并按其备选顺位选第一个可用候选。
   - 回执 `seat_fallback` 增加 `fallback_seat` 字段并附自描述 `note`（说明属已配置专项的同难度通用回退，无需改派）。
   - 已停用专项仍在入口直接拒绝，绝不通过兜底复活；绝不跨难度；不改变用户显式指定 `provider`、`account` 或 `model` 的行为。
3. **开会默认席位自动补齐**：
   - 新建会议带 `prompt` 且省略 `members` 与 `seats` 时，保留 App 已配好的席位与备选；若仍有空位（含全空但配置了 `meeting.count`），按 `members.json` 会议模式中已安装且未冷却/未满额的可用组员依次补齐至 `meeting.count`（优先不与已配席位重复的 CLI，不足时再复用可用 CLI）。
   - 仅当 App 无会议配置或全机无任何可用会议组员时才报错拒绝。
4. **续接保留显式换过的模型，配额报错直给同家备选**：
   - `TaskRecord` JSON 正文增加可选字段 `explicit_model: bool`（缺省 `false`，不改 SQLite schema）；调用方显式传 `provider_options.model` 时记为 `true`，后续沿同一 `session_id` 且未换工位的续接若省略 `model`，沿用历史 `model`（及 `effort`）并在 `defaults_applied` 标明 `model (session_id history)`，同时保留 `explicit_model=true` 直到调用方再显式指定或切换工位。未曾显式覆盖模型的线程仍跟随工位当前模型（保持 ADR-0038 既有语义）。
   - `provider_health` 计算配额冷却或阻塞提示时，结合当前 `members.json`、冷却表与 `quota.json` 直接列出同 CLI 未冷却额度组的可用模型（含配置好的 `effort`），写入报错与阻断提示，减少 boss 翻文档猜测。
5. **`native_seat` 选位预过滤与结构化回执**：
   - 将各宿主自带子代理的模型/档位映射抽成纯函数 `native_seat_spec(host, model, effort)`：可映射时返回 `{tool, args}` 与简短指引；不可映射（如 Claude `[1m]`、Antigravity 带 `effort`）返回不可用原因。
   - `seat_fallbacks` 在顺位选择与状态计算时，对不可映射的 `native` 候选直接判为不可用并跳过，使后续顺位或专项同难度兜底自动接管；命中可映射 `native_seat` 时，回执附带 `native_dispatch: {tool, args}`。
6. **Adapter 声明式固定附言（`extra_task_instructions`）**：
   - `AdapterHooks` 新增默认返回 `None` 的 `extra_task_instructions(request)`；`InvocationManager.prepare()` 统一调用并附加到派发前缀，同时在 `defaults_applied` 记录。
   - `AntigravityAdapter` 声明工作目录锚定附言（要求执行命令时显式传入目标 `cwd` 并在运行脚本前核对 `pwd`），删去 `antigravity.md` 中要求 boss 手抄的对应段落。

## 取舍

- **专项自动回退与“不静默换模型”的平衡**：通用工位同难度同样是用户在 App 预先保存的工位，且回执 `seat_fallback` 显式列出跳过的专项候选与原因、`fallback_seat` 与 `note`，与 ADR-0089 备选顺位属于同一类“用户预置回退”，不引入未配置的模型。
- **开会空位补齐优先不同 CLI**：多席会议的核心价值是异构视角，优先挑选未出现的可用会议组员；若可用 CLI 少于席位数才复用，避免因为只有 1–2 个 CLI 而报错卡住。
- **不在 `TaskRecord` 外新增独立表记录显式模型**：只放进已有 JSON `body` 的可选布尔键，零迁移成本、旧库与回滚完全兼容。
- **保持 Adapter 不静默改写 `prompt`**：所有拼接与 `defaults_applied` 留痕仍在核心与入口完成，`test_adapters_do_not_inject_silent_defaults_or_prompt_additions` 继续守住底层边界。
