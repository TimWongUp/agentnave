# ADR-0140：评审工位收敛为三槽位并解耦审查视角，统一落入 `review-slots.json`

- 状态：部分修订
- [ADR-0172](0172-review-depth-and-family.md) 修订三槽位的候选选择顺序。
- 日期：2026-12-01
- 取代：
  - [ADR-0030](0030-optional-review-gate-skill.md) 中按固定评审角色列表在 `review.json` 配置模型、以及角色列表在三处硬编码的条款（可选 Skill 机制与调用方承担评审判断保留）。
  - [ADR-0038](0038-role-applies-app-seat.md) 中以评审 `role` 隐式绑定评审工位模型的条款（评审改由 `seat` 显式选槽位，`role` 还原为纯展示与统计标签；旧角色名作为过渡别名保留一版）。
  - [ADR-0069](0069-interface-seat-as-specialist-and-single-model-specialists.md) 中评审工位区顶部「统一评审模型」与「正确性（简单）未设时跳过填充」的条款（评审区仅在启用 `agentnave-review` 时显示保留）。
  - [ADR-0121](0121-t3-code-orchestration.md) 第 3、4 节中 T3 评审角色存于 `t3-seats.json.review` 并按 9 个固定角色名匹配的条款（T3 评审槽位改存 `review-slots.json`，由 `recommend_seat(seat="review-*")` 统一解析，仍不参与随机抽选）。
- 沿用：[ADR-0089](0089-seat-fallback-order.md) 的有序备选顺位、[ADR-0093](0093-decision-seat-random-candidates.md) 排除评审工位随机抽选、[ADR-0117](0117-private-dispatch-without-skill.md) 将派发与回执细则归还工具描述与回执、[ADR-0133](0133-dispatch-by-context-and-deliverable-granularity.md) 的可证伪假设与按项收口、[ADR-0138](0138-t3-seats-are-per-machine.md) 的 T3 工位按本机生效边界。
- 2026-12-04 修订：按 [ADR-0117](0117-private-dispatch-without-skill.md) 更新派发参数位置。
- 2026-12-16 修订：第 3 节按当前配置判断，主动清空主审与首次未配置同样处理。服务不追踪配置历史。
- 2026-12-17 修订：第 3 节取代 [ADR-0051](0051-parallel-preset-without-recheck.md) 和 [ADR-0133](0133-dispatch-by-context-and-deliverable-granularity.md) 中缺少评审 Skill 时的替代流程。

## 背景

ADR-0030 在 App、服务与 Skill 多端硬编码了 8 个（后增至 9 个）按专业划分的评审角色，ADR-0121 又在 `t3-seats.json` 中为 T3 编排重复维护了同一套 9 个角色。实际使用数据暴露了三个结构性问题：

- **角色配置严重闲置且底层模型高度重复**：近 113 条 PR 评审记录与 875 条本机调用历史显示，`simplicity-reviewer` 从未触发（0 次），`performance-reviewer` 与 `test-reliability-reviewer` 合计不到 2%，大量低频角色绑定的是同一个模型，用户却要在本地与 T3 两端各维护 9 行配置。
- **把「算力与职责槽位」和「审查视角」混在一起**：低风险改动因槽位绑定高推理慢模型或默认拆派多席而耗时过长；与此同时，`correctness-reviewer-easy` 在界面宣称「同正确性」，服务端却查表直接报错，两端契约失配。
- **升级兼容性限制了原地改键**：旧版服务对 `review.json` 与 `t3-seats.json` 均执行禁止未知字段的严格校验；若把新键写回 `t3-seats.json`，升级空窗期的旧服务会整份拒绝 `t3-seats.json`，连带导致普通 T3 任务工位不可用。

## 决定

### 1. 三槽位跨端真源与 `seat`/`role` 解耦

- 在服务包内新增跨端单一真源 `src/agentnave/review_seats.json`，定义全部 3 个按职责划分的评审槽位及过渡期旧角色映射；Python 服务、托盘 Rust 与设置页前端共同消费该文件，不再在多端各自硬编码角色清单。
- 三个评审槽位全部默认 `access="read"`，支持 1 个主选加最多 3 个有序备选顺位，**永不参与同档随机抽选**：
  - `review-main`（主审）：默认主力评审工位，负责常规 PR 的完整 diff 评审与常规行为整改复核。
  - `review-quick`（快审，可选）：小型局部改动轻审工位（宜配快模型）。未配置时由服务端显式继承 `review-main`，并在回执 `defaults_applied`／说明中注明来源。
  - `review-verify`（独立验证，可选）：高危第二意见、整改后反证与争议阻断项核实工位（建议配与主审不同的强推理模型）。未配置时由服务端显式继承 `review-main` 并在独立新线程执行，回执与记录须如实标注继承来源（区分同模型新上下文与异构模型）。
- 派发统一改用 `seat` 指定槽位（本地 `start_agent` 和 T3 `recommend_seat` 都在任务项填 `seat="review-*"`），`role` 还原为纯展示与统计标签（如 `review:security`），不再隐式改变模型；自定义任务工位与 T3 任务工位继续保留对 3 个新槽位名与 9 个旧角色名的重名禁止。
- 所有具体审查关注点（正确性、规格与范围、信任与数据、并发与状态、契约与兼容、平台、测试、架构与文档，以及项目根目录 `REVIEW.md` 自定义视角）全部作为 **审查视角（Lenses）** 保留在 `agentnave-review` Skill 与项目文档中，服务与托盘不再感知专业角色名。

### 2. 独立数据文件 `review-slots.json` 与无损兼容迁移

- 数据根新增独立文件 `review-slots.json`（`version: 1`），由托盘写、服务读，统一容纳两端评审配置：
  - `local`：本地 CLI 评审槽位（`dict[ReviewSlot, ReviewSeat]`，复用原有 `provider`、`account`、`model`、`effort`、`fallbacks` 结构）。
  - `t3`：本机 T3 评审槽位（`dict[ReviewSlot, list[T3Candidate]]`，复用原有 `instance`、`model`、`options` 结构，每槽位最多 4 个候选）。
- **不改写旧文件**：升级与保存新版评审槽位只写 `review-slots.json`，原有 `review.json` 与 `t3-seats.json` 保持原样供旧服务读取与版本回滚；托盘保存 `t3-seats.json` 的任务工位时不向其中写入新槽位键，计算 T3 编排是否有可用候选时同时计入 `review-slots.json` 的 `t3` 段。
- **只读推导与自动迁移映射**（本地与 T3 采用同一映射）：
  - `review-main` ← `correctness-reviewer`
  - `review-quick` ← `correctness-reviewer-easy`
  - `review-verify` ← 依次取 `adversarial-verifier`、`security-reviewer`、`architecture-reviewer` 中首个已配项
  - 其余 4 个低频角色不迁入新文件，保留在旧文件里供回滚查阅。
  - 当 `review-slots.json` 缺失时，新服务与托盘均按上述映射从 `review.json` 与 `t3-seats.json.review` 只读推导；一旦 `review-slots.json` 存在，它即成为两端评审槽位的唯一真源（损坏时报错，不静默退回旧文件）。
  - 托盘在非预览版且 `review-slots.json` 不存在、但任一旧文件含评审配置时，可将映射结果自动写入 `review-slots.json`；本机服务版本落后于 App 时，沿用 ADR-0038 先例暂缓覆盖既有 `agentnave-review` Skill 副本，待服务升级后同步。
- **过渡别名**：服务保留一版对 9 个旧角色名（经 `seat` 或非 T3 `role` 传入）的别名解析：`correctness-reviewer-easy` 映至 `review-quick`，`adversarial-verifier`／`security-reviewer`／`architecture-reviewer` 映至 `review-verify`，其余映至 `review-main`，并在回执 `defaults_applied` 与 `warnings` 中显式注明映射与升级提示。

### 3. 继承边界与两端一致的降级底线

- 仅**未配置**的 `review-quick` 与 `review-verify` 继承 `review-main`；**已显式配置**的槽位当其全部候选冷却或不可用时，不静默回退到其他槽位或替换模型，而是报告不可用原因、可靠恢复时间及推荐替代并停下交用户确认。
- 2026-12-22 修订：蜂群子 Boss 只派本组独立只读新会话，不允许实现会话自审放行。只有同模型可用时须注明同模型新会话。槽位不可用或无法独立评审时标明「独立评审未完成」并上报总 Boss，禁止跨槽位或借普通工位。非 T3 受控通道在主审未配置时也停报，不开放任意账号、Provider 或模型。
- 在允许直接选模的通道，服务明确返回 `not_configured` 表明 `review-main` 当前未配置时，允许 Skill 从本机可用组员或 T3 模型列表自动选择，优先与实现者不同系列的模型，记录注明 `来源：自动`。配置损坏或已配置但候选全部不可用时，停止并报告阻塞，交用户确认。
- 用户或规则要求评审时，T3 与其他宿主都按 `agentnave-review` 安排独立评审，排除实现者。缺少该 Skill 或无法完成独立评审时，报告原因，不得由普通工位或 boss 自查代替并放行。日常验收不自动触发评审。

### 4. 托盘界面与观测

- App「设置 → 评审」在「本地 CLI / 本机 T3」切换下呈现一致的 3 行槽位卡片（主审、快审、独立验证），空位直接标出继承或未设状态；移除 9 角色列表与「统一评审模型」填充栏。
- 离线指标脚本 `scripts/orchestration_metrics.py` 同时支持按 `seat` 与 `role` 统计，兼顾新旧评审调用的可观测性。

## 取舍

- **新建 `review-slots.json` 而不原地改 `review.json` / `t3-seats.json`**：多一个数据根文件，换来升级空窗期旧服务零崩溃（尤其是避免整份拒绝 `t3-seats.json` 导致普通 T3 任务工位一起失效）与无损回退。
- **自动映射而不做首次升级确认弹窗**：减少一次性迁移向导与长期双轨代码，代价是若用户曾为安全与架构绑定了两个不同模型，迁移只保留优先级更高的一个到 `review-verify`（原绑定仍留在旧文件，用户可在 3 行卡片内随时调整）。
- **已配置槽位全不可用时不回退主审**：用户特意为 `review-verify` 配异构模型时，冷却期间不会悄然退回与主审相同的模型；代价是冷却时需要用户介入确认替代。
- **保留一版旧角色名别名**：照顾外部管理、App 不改写的旧 Skill 副本（ADR-0036），避免升级服务瞬间打断旧流程。
