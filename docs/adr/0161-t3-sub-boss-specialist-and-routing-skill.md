# ADR-0161：T3 子 Boss 统一选位与专业员工叶子化，及路由 Skill 渐进披露

- 状态：部分修订；组长自动选位方向见 [ADR-0178](0178-team-lead-seat-direction.md)
- 日期：2026-12-20
- 2026-12-23 修订：子 Boss 自动选位改为排除 `easy`，保留 `medium`、`hard` 与无难度工位并按任务复杂度在 `medium` 与 `hard` 间选位；同方向两者皆可用时经决策模型打分（`easy`/`medium` 落 `medium`，`hard` 落 `hard`），仅剩其一时直接选用并在回执说明缺档原因，两者皆不可用时报 `no_candidates`。点名工位和第 3 层执行者沿用原规则。
- 2026-12-22 修订：子 Boss 自动选位时，每个方向保留最高可用档和无难度工位，决策模型只选方向，单一候选直接选用。未能使用困难档时在回执说明原因和实际档位。点名工位和第 3 层执行者沿用原规则。
- 2026-12-21 修订（Issue #724）：明确跨机派发（`remote=true`）统一按目标环境对等主 Boss（Peer Boss）运作，不设“主 Boss / 远端叶子”两档开关。接收端 `t3.py` 维持 `mcp:launch:* -> "main"`（不读 T3 SQLite）；发起端 `recommend_seat(remote=true)` 不查本机工位或决策模型、不返回本机 `candidates`，拒绝本机 `seat`、`bot` 与 `swarm_role`（`sub_boss` 与 `worker` 一并拒绝，调用时省略），仅返回 `clientRequestId`、中英文跨机主 Boss `brief_suffix` 与目标机 `orchestrator_capabilities(environmentId)` 选模指引（当时注明跨机 `delegate_task` 不支持 `isolation="worktree"`，该限制已由 2026-12-31 修订取消）。T3 派生子线程（`thread:delegated-task:*`）仍硬拒绝 `remote=true`。
- 2026-12-31 修订：取消跨机不得使用 worktree 的限制，做法与边界见 [ADR-0138](0138-t3-seats-are-per-machine.md) 的 2026-12-31 修订。
- 修订 [ADR-0121](0121-t3-code-orchestration.md)：开启 T3 编排时，T3 主线程调 `recommend_seat` 支持显式 `swarm_role="sub_boss"` 为第 2 层子 Boss 生成组长简报附言（排除专业员工、生图工位、评审槽位与远端任务）；T3 派生子线程在 T3 编排生效时放行统一 `recommend_seat`（普通 T3 工位与本机 AGN 专业员工一起参与，仍受 `auto_specialists` 控制）、受限 `start_bot` 以及针对本工作区活跃专业员工的 `send_to_agent(mode="reply"|"cancel_queue")`，同时在调用入口继续硬拒绝嵌套 `sub_boss`、生图工位、远端任务、`start_agent`、`score`、`bot_memory_action`、`run_round`、`decide_answers`、`handover`、`send_to_agent(mode="queue"|"steer")`（原 `workspace_board` 工具已于 [ADR-0143](0143-layer2-controlled-collab-and-queue.md) 2026-12-31 修订撤除）。普通 T3 执行者与 T3 子 Boss 的职责区分沿用简报附言约定（不新增额外主线程登记工具或 T3 环境变量协议）。
- 修订 [ADR-0160](0160-task-scoped-three-tier-swarm.md)：三层角色边界统一为「总 Boss → 子 Boss → 普通 worker / 只读评审者 / 专业员工」，专业员工无论由总 Boss、AGN 子 Boss 还是 T3 子 Boss 启动，始终为严格叶子执行者（不附加 `SwarmSpec`，剥离 `T3CODE_*` 环境变量，通道绝不开放派发原语）；AGN 原生子 Boss 的受控通道同步复用统一选位合同与 `auto_specialists` 开关支持选择和派发专业员工。
- 修订 [ADR-0068](0068-rules-hold-authorization-skill-holds-method.md)、[ADR-0091](0091-meetings-only-skill-and-auto-meeting-switch.md)、[ADR-0117](0117-private-dispatch-without-skill.md)、[ADR-0137](0137-rule-block-budget-and-on-demand-members.md)：`agentnave-manager/SKILL.md` 瘦身为渐进披露路由入口（原设 6 KiB 硬上限，2026-12-22 取消），抽出 `references/t3.md`、`references/collab.md`、`references/bots.md` 按场景延迟加载；同步精简全局规则块真源 `orchestration_rules.json`（将「谁来做」例举、单次派发拆分与收法、简报细则、开会参数说明与 T3 远端候选细则下沉到路由 Skill 对应参考，在规则块内保留最小强制合同、三类 Skill 路由指针与专业员工叶子声明，最坏组合字节上限由 4,200 B 收紧至 3,600 B，旧生成句经托盘迁移无缝升级）；普通简单派发继续遵循零 Skill 快路径；`agentnave-review`、`agentnave-handover`、`agentnave-score` 保持独立触发与独立门控，不物理并入路由正文；`agentnave-meeting` 清理泄漏的 `sub_boss`、`start_bot` 与私聊 `title` 描述；安全与权限底线继续留在全局规则与服务端代码，不依赖延迟加载的 Skill。
- 补充 [ADR-0149](0149-generic-decision-scorer.md)：`score` 工具描述补充 `agentnave-score` Skill 指针。
- 补充 [ADR-0099](0099-handover-links-workspaces.md)：`handover()` 待接手列表回执补充 `next` 安全指引（多候选、超期、目录不符或冲突时须请用户选择），认领回执补充不得进入 `in_use=true` 旧隔离目录的显式提醒。
- 不改变：T3 与 AGN 保持各自状态真源（不伪造跨系统父子 ID，不建 T3 外部执行器节点，不合并 SQLite 数据库）；专业员工仍只用自己的固定工位（[ADR-0159](0159-specialists-run-on-their-own-seat.md)）；`auto_specialists` 仍只控制自动匹配、不禁用显式点名 `bot`（[ADR-0158](0158-direction-orthogonal-seat-picking-and-specialist-switch.md)）；主／子线程对外公布的 MCP 说明与工具定义仍保持逐字节一致（ADR-0121）。

## 背景

ADR-0160 落地了非 T3 宿主的按任务三层蜂群核心，但存在三处边界缺口：

1. **T3 子 Boss 无法使用统一选位与专业员工**：此前 `T3_CHILD_REFUSED_TOOLS` 对所有 `thread:delegated-task:*` 连接无条件拒绝 `recommend_seat` 和 `start_bot`，导致 T3 子 Boss 既不能走统一 `recommend_seat` 选普通 T3 worker，也不能派本机 AGN 专业员工；而 AGN 原生子 Boss 也尚不能派专业员工。
2. **角色与身份需保持职责分离**：子 Boss 是编排角色（唯一允许下派的第 2 层），专业员工是执行身份（第 3 层叶子），专业员工不应担任子 Boss，也不得在任何引擎下继续下派。
3. **主 Skill 膨胀与共享块泄漏**：`agentnave-manager/SKILL.md` 已超过 22 KB，承载了过多按场景才需阅读的 T3、协作和专业员工细节；且通过 `<!-- shared:* -->` 同步到只开会档 `agentnave-meeting/SKILL.md` 时，把 `sub_boss` 与私聊 `title` 规则泄漏进了只开会 Skill。

## 决定

### 1. 统一三层角色与严格叶子边界

- **总 Boss（深度 0）**：蜂群下按 ADR-0160 派完整交付单元，负责协调和最终验收。
- **子 Boss（深度 1）**：可经统一 `recommend_seat` 选择普通工位或专业员工，也可显式点名只读评审槽位。直属下级分为普通 worker、独立评审者（T3 走 `delegate_task`，AGN 走受控通道 `dispatch`）与专业员工（T3 走受限 `start_bot`，AGN 走受控通道 `dispatch --bot`）。子 Boss 禁止再建子 Boss、禁止生图工位、远端任务、开会、交接、打分与权限升级。
- **普通 worker、只读评审者与专业员工（深度 2 叶子）**：专业员工无论由哪层、哪个引擎启动，均使用自身固定工位、人设、技能与记忆，绝不附加 `SwarmSpec`，服务端从其环境中剥离 `T3CODE_*`，其受控通道绝不开放派发原语。

### 2. T3 混合蜂群边界与生命周期

- **统一 `recommend_seat`**：不新增 bot-only 推荐工具。T3 主线程可在本地任务项的 `T3RecommendTask` 显式传 `swarm_role="sub_boss"` 为普通非生图 T3 工位签发组长简报附言（禁止与 `bot`、评审槽位、生图工位组合）；跨机任务（`remote=true`）统一按目标环境对等主 Boss 处理，拒绝本机 `seat`、`bot` 与 `swarm_role`（`sub_boss` 与 `worker` 一并拒绝），不查本机工位或决策模型、不返回本机 `candidates`，仅签发 `clientRequestId`、跨机主 Boss `brief_suffix` 与目标机选模 `next`。
- **T3 派生子线程准入**：仅当当前连接处于有效 T3 编排模式时，放行统一 `recommend_seat`（受 `auto_specialists` 控制，仅可显式点名三个评审槽位，要求 `access="read"` 且禁止 `may_implement=true`，服务端硬拒 `swarm_role="sub_boss"`、生图工位与 `remote=true`）、`start_bot` 以及针对本工作区活跃专业员工的 `send_to_agent(mode="reply"|"cancel_queue")`。服务端在入口强制将 T3 子线程带 `manager_session_id` 的调用绑定到当前进程环境变量 `T3CODE_THREAD_ID`（缺失权威 `T3CODE_THREAD_ID` 时宁拒勿放），防止子线程伪造父线程或其他工作区的 `manager_session_id` 越权挂载、转发或操控他人专业员工。普通执行者与子 Boss 的约束沿用 T3 简报附言与 T3 原生提示约定，不引入额外主线程登记调用，也不要求同步修改 T3 Code。
- **2026-12-22 修订**：`bosses` 选择主线程 CLI。工具发现仍按当前 CLI，保证同一 CLI 主、子线程目录和说明逐字节一致。实际调用时，允许派生子线程在本机有启用的 T3 主 Boss 和有效工位表时使用受限入口，即使它自己的 CLI 未被选中。服务不知道实际父线程，无法证明它用了哪个 CLI。跨 CLI 借用目录时，仅当所有可能的主 Boss 都是 `custom` 才标为 `custom`，其他情况标为 `split`。编排偏好以简报为准。子线程所在宿主若只允许调用已公布的工具，入口仍可能不可见，此时上报阻塞。
- **生命周期与状态真源**：T3 子线程通过 `start_bot` 启动的专业员工归属于该子线程 MCP 服务进程；第一版要求子 Boss 在结束当前 turn 前通过 `wait` / `answer_prompt` / `cancel` 收齐全部专业员工（回执 `next` 显式提醒）；当子 Boss 被取消或进程异常退出时，服务 `_lifespan` 清理路径同步终止其名下活跃专业员工，不留孤儿。T3 与 AGN 各自维持独立任务树，不互写父子 ID。

### 3. AGN 原生子 Boss 复用统一专业员工合同

- AGN 子 Boss 的受控通道 `list-seats`、`recommend-seat` 与 `dispatch` 复用同一套 `auto_specialists` 与专业员工固定工位合同：允许在自身 `access` 上限与目录边界内经 `recommend-seat` 选中或显式 `--bot` 派发专业员工；下级专业员工仍为深度 2 严格叶子，无 `SwarmSpec`，不支持再派。

### 4. 路由 Skill 渐进披露与独立门控 Skill

- **`agentnave-manager/SKILL.md`**：收敛为复杂编排路由入口（不设字节上限，保持精简即可；2026-12-22 取消原 6 KiB 硬上限），保留适用场景、公共不变量、简明执行骨架、按需参考路由表及独立 Skill 指针与禁令；将 T3、蜂群协作与专业员工细则分别抽入 `references/t3.md`、`references/collab.md` 与 `references/bots.md`；`references/dispatch.md` 继续覆盖 `start_agent` 全部顶层参数。
- **独立门控 Skill 不物理合并**：`agentnave-review`（安装开关、独立评审槽位与反自审红线）、`agentnave-handover`（跨工作区交接与离线会话读取）、`agentnave-score`（批量打分与决策模型就绪门控）继续保持独立触发；路由只给指针，绝不内联替代流程，评审未安装时必须报告缺口。
- **`agentnave-meeting/SKILL.md` 负向净化**：仅同步真正共用的会议与通用边界片段，明确禁止出现 `sub_boss`、`start_bot` 与私聊 `title` 说明，并由架构测试校验全部 Skill 相对链接有效。
- **全局规则块同步瘦身（`src/agentnave/orchestration_rules.json`）**：随着路由 Skill 成形，规则块只保留不加载任何 Skill 也必须成立的硬约束（主会话授权、不扩权、不静默换模型、并行写入与开会开关、评审反自审、专业员工始终是叶子、Boss 终态验收与 T3 首步入口），并补齐指向 `agentnave-manager` / `agentnave-handover` / `agentnave-score` 的轻量路由指针；原「谁来做」展开例举、「一次派发」拆分与收法、简报细分写法、开会参数细则和 T3 远端候选顺序整体下沉到路由 Skill 对应参考文档，托盘 `RULE_BLOCK_BYTE_LIMIT` 由 4,200 B 收紧至 3,600 B，并通过 `roles::migrate_legacy` 保持自定义规则的幂等平滑升级。
- **工具与回执护栏**：`score` 描述指向 `agentnave-score`；`handover()` 列表回执带 `next` 防误认领指引，认领回执显式提醒不得进入 `in_use=true` 的旧隔离目录。

## 取舍

- **T3 子线程以简报附言区分角色 + 服务端守硬边界，而非主线程二次登记或改动 T3 Code**：避免给每次 T3 派发增加额外工具轮次和启动竞态，也无需阻塞在 T3 Code 协议改造；同时服务端依然硬拦住嵌套 `sub_boss`、生图/远端、开会/交接/打分与专业员工再派，但服务端只能识别派生线程，无法区分子 Boss、普通执行者和评审者。后两者不得再派由附言约束，不能从服务端证明其身份或阻止其违约调用。接受这一限制，不增登记工具、自报身份参数或数据库读取。
- **独立 Skill 保持薄指针而非大一统合并**：保护 `agentnave-review` 的安装门控、`agentnave-handover` 的离线独立性与 `agentnave-score` 的决策模型就绪门控，避免路由绕过开关。
- **首版不建 T3 外部执行器节点**：保持两套数据库与任务树解耦，先用进程退出清理和 turn 内收齐保证无孤儿专业员工。
