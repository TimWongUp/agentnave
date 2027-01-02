//! Generated role lines are replaceable; arbitrary custom text stays the user's.
use serde_json::{Value, json};

const LEGACY_GROUP_DISPATCH: &str = "- 按类型难度选下列工位经 AgentNave 派发，点名与指定范围优先；专业员工按简介与工位走 `start_bot`（不增权、阻塞不回落）。同难度专项优先（服务兜底通用），全不可用自做或报；不跨难度、不静默换模型。";
const LEGACY_DISPATCH: &str = r#"- Explorer（只读：探索、规划、评审）与 Worker（可写：实现）各有简单、困难两档，按任务难度二选一；涉及界面（页面、样式、交互、看截图或设计稿）的实现改用 Worker 的界面两档。取 `list_members` 的 `orchestration`：`native` 工位交给宿主自带子代理并尽量用该模型，它不经过服务，prompt 要写明非交互，Explorer 还要写明只读；其余派发时 `seat` 用 `explorer-easy`、`explorer-hard`、`worker-easy`、`worker-hard`、`worker-frontend-easy` 或 `worker-frontend-hard`，省略 `provider`、`access` 和模型，服务按 App 工位补齐；`role` 写具体职责，新任务必传 `cwd`。工位不可用时用 `list_members` 的 `replacement`，连同原来的 `seat` 或 `role` 一起传；没有工位时按任务组员选，都不可用时自己做。"#;
const LEGACY_SMALL_TASKS: &str = "用户点名 CLI 时也通过 AgentNave 派发，不在终端直接运行它。小事自己做，但落在下列专项范围内的任务交给专项，即使自己的工具也能做。";
const LEGACY_PARALLEL: &str = "- 并行写入和开会由 boss 判断：计划确认后，互不依赖的写入步骤并行派给多个可写工位，boss 合入当前分支，最后统一验收；有实质取舍或分歧时开 AgentNave 会议室出决定，会上不改代码。";
const LEGACY_ASSIGNMENT: &str = "- 探索、规划派 Explorer，实现派 Worker。";
const LEGACY_REVIEW: &str = "- 本偏好不决定何时评审，用户要求或其规则要求时才评审。评审时有 agentnave-review Skill 就按它定级、选工位，不另派 Explorer；没有时派 Explorer，不交给写这段代码的 Worker，尽量换模型。";
const LEGACY_SPECIALIST_SMALL_TASKS: &str = "boss 只自己做小事：读一两个文件、改一处、几分钟能完成，且不在下列专项范围内；多文件实现、需要调查定位的问题、成篇文案和专项范围内的任务都派出，即使自己的工具也能做。";
const LEGACY_WRITING_SMALL_TASKS: &str = "boss 只自己做小事：读一两个文件、改一处、几分钟能完成；多文件实现、需要调查定位的问题和成篇文案都派出，即使自己的工具也能做。";
const LEGACY_CONTEXT_WRITING_SMALL_TASKS: &str = "boss 只自己做小事：读一两个文件、改一处、几分钟能完成；多文件实现、需要调查定位的问题和成篇文案都派出，即使自己的工具也能做；写作所需的上下文已全在 boss 手里、且未要求 boss 只负责编排时除外，例如刚收敛的讨论或会议结论要写成 ADR、架构文档、术语表或定稿说明，简报几乎就是正文，boss 自己写；需要另外调研或上下文不在 boss 手里的成篇写作仍派出。";
const LEGACY_DISPATCH_DEFAULT: &str = "派发是默认做法，不因冷启动或要写简报改为自己做。";
const LEGACY_LEAD_ONLY_ON: &str =
    "- 已开启「boss 只负责编排」：小事也派出；读到能写出简报为止，调查、实现和写作全部派出。";
const LEGACY_LEAD_ONLY_ON_VERBOSE: &str = "- 已开启「boss 只负责编排」：小事也派出；boss 读到能写出简报为止，调查、实现和写作全部派出，自己只拆分、写简报、验收、合入和收尾。";
const LEGACY_LEAD_ONLY_OFF: &str =
    "- 用户说 boss 只负责编排时，读到能写出简报为止，调查、实现和写作全部派出。";
const LEGACY_BRIEF: &str = "- 简报开头写清要交付什么、哪些已定、哪些要它判断，不放密钥和个人信息。";
const LEGACY_SHARED_INTRO: &str = "- 仅供直接与用户对话的主会话（含派生终端会话）使用；被派发的任务、会议席位和各类子代理只完成自己的任务，不再派发或开会。与本文件其他规则冲突时，以其他规则为准。";
const LEGACY_SHARED_INTRO_BASE: &str = "- 仅供直接与用户对话的主会话使用；被派发的任务、会议席位和子代理只做自己的任务，不再派发或开会。与本文件其他规则冲突时以其他规则为准。";
const LEGACY_SHARED_INTRO_WITH_DERIVED: &str = "- 仅供直接与用户对话的主会话（含派生终端会话）使用；被派发的任务、会议席位和子代理只做自己的任务，不再派发或开会。与本文件其他规则冲突时以其他规则为准。";
/// The shared entry line before Codex was told to look up tools by exact name.
const LEGACY_SHARED_ENTRY_TOOL_SEARCH: &str =
    "- 派活前必须按当前宿主的规则选位。Codex 用 `tool_search` 加载派发入口。入口仍不可用时报告。";
/// The shared entry line before Codex lookup became reader-scoped (ADR-0151).
const LEGACY_SHARED_ENTRY_CODEX_INLINE: &str = "- 派活前必须按当前宿主的规则选位。Codex 按确切工具名查派发入口，不整组列出。入口仍不可用时报告。";
const LEGACY_SHARED_ENTRY_PRE_ROUTER: &str =
    "- 派活前必须按当前宿主的规则选位。入口仍不可用时报告。";
const LEGACY_SHARED_INTRO_PRE_LEAF: &str = "- 仅供直接与用户对话的主会话。子代理和会议席位只做自己的任务，不再派发或开会。冲突时以本文件其他规则为准。";
const LEGACY_WHO_DOES_IT_PRE_ROUTER: &str = "- 谁来做：看上下文在谁手里，不看任务大小。独立且不卡下一步的优先派出。boss 已读过或一两个文件就能读懂、且卡住下一步或只剩这一块的自己做，刚收敛的讨论也由 boss 定稿。只有子代理读过就续接，要读很多文件就先派调查，其余派出。长时间构建、全量测试、界面实测、批量机械修改这类输出大的工作派出，定向验收除外。并发写入按「并行写入」一条。";
const LEGACY_BOSS_CORE_PRE_ROUTER: &str = "- 谁来做（主干保守）：核心设计和主干代码 boss 自己写，不看任务大小。只读调查与调研、不碰主干的独立改动、专业员工与生图的活派出；只有子代理读过就续接，要读很多文件就先派调查。长时间构建、全量测试、界面实测、批量机械修改这类输出大的工作派出，定向验收除外。并发写入按「并行写入」一条。";
const LEGACY_DELIVERABLE_PRE_ROUTER: &str = "- 一次派发交一个能单独验收的结果（含证明它的测试和文档）；有依赖的串行，要看前一步结论的先只做到能决定的那一步，「开会」一条允许时可以开会；先回能推进的（耗时不一的执行）逐个收，先回只能等的（多路探索、对比）整批等齐，混跑或拿不准逐个收。";
const LEGACY_BRIEF_TEMPLATE: &str =
    "- 简报写清交付、范围与验收，不放密钥和敏感信息（模板、拆分与收法见 `agn-manager`）。";
const LEGACY_BRIEF_PRE_ROUTER: &str = "- 简报写清交付什么、完成标准、可改范围和不能碰的地方，不放密钥和个人信息；调查写明在哪些来源里找、答到什么就停；独立核查只给问题和原始证据，不写被核查的推断。";
const LEGACY_PARALLEL_WRITES_WHEN_ASKED_PRE_ROUTER: &str = "- 并行写入：两个及以上可写任务（含 boss 自己改文件）同时进行，须用户本人对当前任务指明，同意 boss 的建议也算；还须互不依赖、不改同一组文件、各用独立隔离目录，做不到或项目不许建 worktree 就串行。只读任务可自行并行。";
const LEGACY_PARALLEL_WRITES_BY_BOSS_PRE_ROUTER: &str = "- 并行写入：两个及以上可写任务（含 boss 自己改文件）同时进行，由 boss 在计划确认后决定；须互不依赖、不改同一组文件、各用独立隔离目录，做不到或项目不许建 worktree 就串行。只读任务可自行并行。";
const LEGACY_T3_TAIL_MODEL_PRE_ROUTER: &str = "- 用户点名 CLI、T3 账号或模型时按 T3 列表直派，本机遇额度上限经 `recommend_seat` 换备选，无备选或禁止替换就停。其他原因不可用时不换；点名员工不增权、冲突报。远程按点名、收藏、合用填 `providerInstanceId` 和 `model`，报候选或阻塞。";
const LEGACY_WHO_DOES_IT: &str = "- 谁来做：按上下文在谁手里决定，不看任务大小。互相独立、能并行、不卡下一步的工作优先派出，不因冷启动或要写简报留给自己。只读任务（调查、调研、评审）可以同时派出；同时进行几个可写任务（含 boss 自己改文件）按「并行写入」一条，不能同时进行时先做卡着下一步的那块（都不卡时任选一块），其余等它完成后逐个进行。每一块由谁做：要改的内容 boss 自己读过、或读一两个文件就能弄清的，卡着下一步或只剩这一块时 boss 自己做，包括把刚收敛的讨论写成定稿；只有某个子代理读过时续接它（含先查后改的调查线程）；要读很多文件才能弄清的先派调查；其余派出；过程输出大、boss 之后只要结论的工作（长时间构建、全量测试、界面实测、大批量机械修改）不论上下文在谁手里都派出，验收时的定向检查除外。";
const LEGACY_DELIVERABLE_PREV: &str = "- 一次派发交一个能单独验收的结果：实现连同证明它的测试和文档、必须合起来才能验证的几处改动算一个；各自能验收、boss 可以只收其一再定另一个的拆开；后一步要看前一步结论的（如先查后改、方案未定），先只做到能做决定的那一步；「开会」一条允许 boss 开会时，这一步也可以是一次会议。";
/// The deliverable line before it said when to dispatch separately and when to gather.
const LEGACY_DELIVERABLE_UNGROUPED: &str = "- 一次派发交一个能单独验收的结果（含证明它的测试和文档）；有依赖的串行，要看前一步结论的先只做到能决定的那一步，「开会」一条允许时可以开会。";
/// The deliverable line before gather selection decoupled from dispatch and widened to efficiency judgment.
const LEGACY_DELIVERABLE_GROUPED_OLD: &str = "- 一次派发交一个能单独验收的结果（含证明它的测试和文档）；有依赖的串行，要看前一步结论的先只做到能决定的那一步，「开会」一条允许时可以开会；默认分开派，谁先完成谁先叫醒，只有结果要合在一起才能用（对比、汇总、择优）才整批派并等齐，拿不准就分开派。";
const LEGACY_SERIAL_PREV: &str = "- 有先后依赖的步骤串行；下一步取决于上一步结论时，boss 看过结果再定，遇到实质取舍时要不要开会按「开会」一条，谁来做按「谁来做」一条。";
const LEGACY_BRIEF_PREV: &str = "- 首次派发的简报写给刚进门的同事：开头写清要交付什么、为什么、已知和已排除的、哪些已定、哪些要它判断、完成标准和可改范围（含不能碰的地方），不放密钥和个人信息；写出已定的改法（文件、位置），不写「根据你的发现去做」；查具体东西给命令，原因未定的把原因当问题交给它查，已知的取证入口、命令和止损照写（组员比 boss 弱时写到步骤）；独立核查只给问题、原始证据和范围，不写被核查的推断和排除结论。续接只补新增的决定和本步的验收、范围变化。";
const LEGACY_INVESTIGATION_STOP_PREV: &str = "- 调查、调研和评审另写何时停：答到什么就回报、在哪些范围和证据来源里找；评审按工位约定的全部范围收口，单个假设查完只结束该项。";
const LEGACY_LEAD_ONLY_ON_PREV: &str = "- boss 只负责编排（已开启）：「谁来做」一条里 boss 自己做的那块也派出，boss 只拆分、写简报、验收和合入；读到能写出简报为止，调查、实现和写作全部派出。";
const LEGACY_LEAD_ONLY_OFF_PREV: &str = "- boss 只负责编排：用户对某个任务这样说时，这个任务读到能写出简报为止，调查、实现和写作全部派出。";
const LEGACY_REVIEW_READ_ONLY: &str = "- 本偏好不决定何时评审，用户要求或其规则要求时才评审。评审时有 agentnave-review Skill 就按它定级、选工位；没有时选择当前可见的只读工位，不可用时由 boss 自行评审。不交给实现者，尽量换模型。";
const LEGACY_SHARED_REVIEW_NO_EXEMPT: &str = "- 用户或其规则要求时才评审，按 agentnave-review Skill，不交给实现者，尽量换模型；没有这个 Skill 就选只读工位，再不行由 boss 评审。不为每次实现另派复核。";
const LEGACY_SHARED_REVIEW_FALLBACK: &str = "- 用户或其规则要求时才评审，按 agentnave-review Skill，不交给实现者；没有该 Skill 派只读工位并尽量换模型，再不行 boss 评审；boss 自己实现的不自评，告诉用户。不为每次实现另派复核。";
const LEGACY_SHARED_REVIEW_PREV: &str = "- 用户或其规则要求时才评审，按 agentnave-review Skill，不交给实现者，尽量换模型；没有这个 Skill 就选只读工位，再不行由 boss 评审，但 boss 自己实现的改动不由 boss 评审，这时告诉用户。不为每次实现另派复核。";
const LEGACY_SUCCEEDED_VERIFY_PREV: &str = "- `succeeded` 不等于完成：boss 核对结论与产物，隔离目录的改动核对后合入当前任务分支，最后统一验收；高风险改动针对具体出错方式补做检查。";
const LEGACY_PARALLEL_WRITES_WHEN_ASKED: &str = "- 并行写入：只读任务可自行决定并行。同时有两个及以上可写任务（含 boss 自己改文件）算并行写入，须用户本人对当前任务指明，同意 boss 的建议也算；前提是互不依赖、不改同一组文件、各用独立隔离目录，做不到或项目不许建 worktree 就串行。";
const LEGACY_PARALLEL_WRITES_BY_BOSS: &str = "- 并行写入：只读任务可自行决定并行。同时有两个及以上可写任务（含 boss 自己改文件）算并行写入，由 boss 在计划确认后决定；前提是互不依赖、不改同一组文件、各用独立隔离目录，做不到或项目不许建 worktree 就串行。";
const LEGACY_IMAGE_GENERATION: &str = "- 生成图片派生图工位，`seat` 用 `image-generator`，prompt 写清图像需求和产物路径，由它的对话模型自行调用生图服务。";
/// The image line while there was one image seat, `image-generator`.
const LEGACY_IMAGE_GENERATION_ONE_SEAT: &str =
    "- 生成图片派 `image-generator` 工位，prompt 写清需求和产物路径。";
const LEGACY_DISPATCH_DECISION_LINE1: &str = "- 用 AgentNave 派发，`seat` 用 `auto` 并传 `access`，由决策模型选工位；允许同时执行的独立任务用 `start_agents` 一次交出。用户点名 CLI 时也通过 AgentNave，不在终端直接运行。明显选错或选不出时从 `list_members` 目录改选并说明，再不行就自己完成或报告；不静默换模型，没有生图工位不拿别的顶替。";
const LEGACY_DISPATCH_SPLIT_LINE1: &str = "- 用 AgentNave 派发，用户点名 CLI 时也一样，不在终端直接运行。按任务类型和难度选下列工位；同难度专项优先，没有或不可用时用同难度的通用工位，再不行就自己完成或报告；不跨难度、不静默换模型。";
const LEGACY_DISPATCH_DECISION_CURRENT: &str = "- 用 AgentNave 派发，`seat` 用 `auto` 并传 `access`；用户点名 CLI 也走 AgentNave，不在终端直接运行。明显选错或选不出时改选并说明，再不行自己做或报告；不静默换模型，没有生图工位不拿别的顶替。";
const LEGACY_DISPATCH_DECISION_PREV_ERROR: &str = "- 决策模型选位，单项 `seat` 用 `auto` 时必传 `access`（`read` 或 `write`），否则报 `seat='auto' needs access`。用户点名 CLI 也经 AgentNave 派发。明显选错或选不出时改选并说明，再不行自己做或报告；不静默换模型，没有生图工位不拿别的顶替。";
const LEGACY_DISPATCH_DECISION_PRE_SPECIALIST: &str = "- 决策模型选位，单项 `seat` 用 `auto` 时传 `access`（`read` 或 `write`）。用户点名 CLI 也经 AgentNave 派发。明显选错或选不出时改选并说明，再不行自己做或报告；不静默换模型，没有生图工位不拿别的顶替。";
/// The decision dispatch line before it dropped the `access` values the tool schema lists.
const LEGACY_DISPATCH_DECISION_ACCESS_VALUES: &str = "- 决策模型一次匹配工位与专业员工：单项 `seat` 用 `auto` 时传 `access`（`read` 或 `write`），命中直派；点名员工走 `start_bot`（不增权、缺失或重名报）。点名与指定范围优先；失败或阻塞不回落，选错或无匹配再改选、自做或报，不静默换模型或顶替生图。";
/// The T3 load line before its repeat of the shared entry line's report clause was dropped.
const LEGACY_T3_LOAD_REPORT: &str =
    "- 选位工具没列出时先加载或稍等，仍不可用就报告，不跳过选位或自行完成。";
const LEGACY_DISPATCH_SPLIT_CURRENT: &str = "- 用 AgentNave 派发，用户点名 CLI 也一样，不在终端直接运行。按任务类型和难度选下列工位；同难度专项优先，没有或不可用时用同难度通用工位，再不行自己做或报告；不跨难度、不静默换模型。";
const LEGACY_DISPATCH_SPLIT_PREV_MANUAL_FALLBACK: &str = "- 按任务类型和难度选下列工位，经 AgentNave 派发，用户点名 CLI 也一样。同难度专项优先，没有或不可用时用同难度通用工位，再不行自己做或报告；不跨难度、不静默换模型。";
const LEGACY_DISPATCH_SPLIT_PRE_SPECIALIST: &str = "- 按任务类型和难度选下列工位，经 AgentNave 派发，用户点名 CLI 也一样。同难度专项优先（不可用时由服务按同难度通用工位兜底），全部不可用时自己做或报告；不跨难度、不静默换模型。";
const LEGACY_T3_LOCAL_DECISION: &str = "- 派到本机的任务（含只读调查和评审）先调 AgentNave `recommend_seat` 由决策模型选工位，再按回执用 `delegate_task`；工位是用户指定的设置，同 CLI 也这样派，不用 `start_agent`、`start_agents`。";
const LEGACY_T3_LOCAL_BOSS: &str = "- 派到本机的任务（含只读调查和评审）先调 AgentNave `recommend_seat`：不带任务先取 T3 工位，按任务类型和难度选一个填进 `seat`，再按回执用 `delegate_task`；工位是用户指定的设置，同 CLI 也这样派，不用 `start_agent`、`start_agents`。";
const LEGACY_T3_LOAD: &str =
    "\n- 选位工具没列出就先加载或稍等，仍不可用就告诉用户，不跳过选位，也不因此自己做完。";
const LEGACY_T3_LOCAL_MODEL: &str = "- 用户点名 CLI、T3 账号或模型时按 T3 列表直派，本机遇额度上限经 `recommend_seat` 换备选，无备选或禁止替换才停；派到其他机器不用工位，从其列表依次取点名的、收藏的、合用的并填 `providerInstanceId` 和 `model`。其他不可用不换，均说明用了哪个。";
const LEGACY_T3_LOCAL_MEETING: &str =
    "- 开会仍用 AgentNave；其余按回执，不主动调 `t3_worktree_handoff`。";
const LEGACY_DISPATCH_MODEL_LINE: &str = "- App 里保存的工位模型和推理档视同用户明确选择，宿主自带子代理也须遵从；Claude 宿主只提供系列别名时，选择工位即授权使用同系列别名。满足不了就按工位不可用处理，替代须用户授权。";
const LEGACY_DISPATCH_MODEL_LINE_PREV: &str = "- App 保存的工位模型和推理档视同用户明确选择，宿主自带子代理也须遵从；Claude 宿主只给系列别名时，选该工位即授权用同系列别名；满足不了按工位不可用处理，替代须用户授权。";
const LEGACY_T3_HEAD: &str = "### 在 T3 Code 里这样派，不用上面的派法和工位";
/// The T3 entry line before ADR-0138 stopped restricting `orchestrator_capabilities`.
const LEGACY_T3_ENTRY_PREV: &str = "- 派本机任务用 `recommend_seat` 代替 `orchestrator_capabilities`，回执里的 target 直接填进 `delegate_task`；只有派到其他机器才调 `orchestrator_capabilities`。";
/// The T3 entry line before ADR-0153 Phase 3 added mixed target/start_bot/blocked dispatch.
const LEGACY_T3_ENTRY_TARGET_ONLY: &str = "- 本机未点名派发以 `recommend_seat` 回执 `target` 为准，原样填进 `delegate_task`；用户点名或派往远端时按目标机模型列表选择。";
const LEGACY_T3_PICK_DECISION_PRE_SPECIALIST: &str =
    "- 本机由决策模型选工位，同 CLI 也按该工位派发。评审用对应槽位。";
const LEGACY_T3_PICK_BOSS_PRE_SPECIALIST: &str =
    "- 本机不带任务先取 T3 工位，按类型和难度填 `seat`，评审用对应槽位。同 CLI 也按该工位派发。";
const LEGACY_T3_TAIL_MODEL_PRE_SPECIALIST: &str = "- 用户点名 CLI、T3 账号或模型时按 T3 列表直派，本机遇额度上限经 `recommend_seat` 换备选，无备选或禁止替换就停。其他原因不可用时不换。远程依次选点名、收藏、合用的模型，填 `providerInstanceId` 和 `model`。报告实际候选或阻塞。";
const LEGACY_T3_TAIL_MEETING_PRE_SPECIALIST: &str =
    "- 开会仍用 AgentNave。不主动调 `t3_worktree_handoff`。";
const LEGACY_T3_PICK_DECISION: &str = "- 任何派出的任务（含只读调查和评审）先调 AgentNave `recommend_seat` 由决策模型选工位，再按回执用 `delegate_task`；工位是用户指定的设置，同 CLI 也这样派，不用 `start_agent`、`start_agents`。先查后改的调查在 `access=\"read\"` 时标 `may_implement=true`（或指定非生图可写工位），确认后对同一子线程用 `t3_thread_send(mode=\"queue\")` 续接。评审把角色名填进 `seat`，只把允许同时执行的独立任务一次交出。";
const LEGACY_T3_PICK_BOSS: &str = "- 任何派出的任务（含只读调查和评审）先调 AgentNave `recommend_seat`：不带任务先取 T3 工位，按任务类型和难度选一个填进 `seat`，再按回执用 `delegate_task`；工位是用户指定的设置，同 CLI 也这样派，不用 `start_agent`、`start_agents`。先查后改的调查在 `access=\"read\"` 时标 `may_implement=true`（或指定非生图可写工位），确认后对同一子线程用 `t3_thread_send(mode=\"queue\")` 续接。评审把角色名填进 `seat`，只把允许同时执行的独立任务一次交出。";
/// The T3 seat-picking lines before they were limited to this machine (ADR-0138).
const LEGACY_T3_PICK_DECISION_PREV: &str = "- 任何派出的任务（含只读调查和评审）先调 AgentNave `recommend_seat` 由决策模型选工位，再按回执用 `delegate_task`；工位是用户指定的设置，同 CLI 也这样派，不用 `start_agent`、`start_agents`。";
const LEGACY_T3_PICK_BOSS_PREV: &str = "- 任何派出的任务（含只读调查和评审）先调 AgentNave `recommend_seat`：不带任务先取 T3 工位，按任务类型和难度选一个填进 `seat`，再按回执用 `delegate_task`；工位是用户指定的设置，同 CLI 也这样派，不用 `start_agent`、`start_agents`。";
const LEGACY_T3_TAIL_MODEL: &str = "- 用户点名 CLI、T3 账号或模型时，按 T3 的模型列表直接派，说明用了哪个模型；用不了就告诉用户，不换别的。";
/// The T3 named-model line before it covered dispatch to another machine (ADR-0138).
const LEGACY_T3_TAIL_MODEL_PREV: &str = "- 用户点名 CLI、T3 账号或模型时按 T3 的模型列表直接派，说明用了哪个；用不了就告诉用户，不换别的。";
/// The T3 named-model line before a quota limit allowed switching to a backup.
const LEGACY_T3_TAIL_MODEL_NO_FALLBACK: &str = "- 用户点名 CLI、T3 账号或模型时按 T3 的模型列表直接派；派到其他机器时工位不适用，不调 `recommend_seat`，从那台的模型列表依次取点名的、收藏的、按难度合用的，显式填 `providerInstanceId` 和 `model`。都说明用了哪个；点名的用不了就告诉用户，不换别的。";
const LEGACY_T3_TAIL_MEETING: &str = "- 开会仍用 AgentNave 并按会议回执收件，`list_members` 只用来选会议成员；其余等待、隔离和收件按 T3，不主动调用 `t3_worktree_handoff`（需隔离的写任务或先查后改给子任务开 `isolation:\"worktree\"`；非 git 仓库、依赖未提交改动、要求原地改，或已在目标任务 worktree 且单人写时用 `shared`）。";
const LEGACY_ROLE_LINE: &str = "- {name_zh}（{access_zh}）：{scope_zh}简单用 `{seat_prefix}-easy`，困难用 `{seat_prefix}-hard`。";
const LEGACY_ROLE_LINE_MEDIUM: &str = "- {name_zh}（{access_zh}）：{scope_zh}简单用 `{seat_prefix}-easy`，中等用 `{seat_prefix}-medium`，困难用 `{seat_prefix}-hard`。";
/// The long "orchestration only" sentence, for its off state, before ADR-0122.
const LEGACY_LEAD_ONLY_OFF_VERBOSE: &str = "用户对当前任务说明 boss 只负责编排时，boss 读到能写出简报为止，调查、实现和写作全部派出，自己只拆分、写简报、验收、合入和收尾。";
/// Whole switch lines as generated before they carried the label other lines refer to them by;
/// a line is relabelled only when it is exactly one of these.
const LEGACY_SWITCH_LINES: [(&str, &str); 4] = [
    (
        "- 只读任务可自行决定并行。同时有两个及以上可写任务（含 boss 自己改文件）算并行写入，须用户本人对当前任务指明，同意 boss 的建议也算；前提是互不依赖、不改同一组文件、各用独立隔离目录，做不到或项目不许建 worktree 就串行。",
        "parallel_writes_when_asked",
    ),
    (
        "- 只读任务可自行决定并行。同时有两个及以上可写任务（含 boss 自己改文件）算并行写入，由 boss 在计划确认后决定；前提是互不依赖、不改同一组文件、各用独立隔离目录，做不到或项目不许建 worktree 就串行。",
        "parallel_writes_by_boss",
    ),
    ("- 只在用户要求时开会。", "meetings_when_asked"),
    (
        "- 有实质取舍或分歧时，boss 可以开 AgentNave 会议室出决定，会上不改代码。",
        "meetings_on_tradeoffs",
    ),
];
const LEGACY_WAIT_VERIFY: &str = "- 以回执 `next` 为准：未注明 App 会提示时，结束本轮前用 `wait` 收齐；注明时可直接结束，收到提示后用收件箱 `wait(wait_seconds=0)` 收取；`succeeded` 不等于完成，boss 核对产物后验收；高风险改动由 boss 针对具体的出错方式补做检查。";
const LEGACY_MEETINGS_WAIT: &str = "- 以回执 `next` 为准：未注明 App 会提示时，结束本轮前用 `wait` 收齐；注明时可直接结束，收到提示后用收件箱 `wait(wait_seconds=0)` 收取。";
const LEGACY_AUTH_LOAD: &str = "- 本偏好不新增推送、合并 PR、发布、发送的授权，也不追加权限参数；派发、开会、等待和验收前先加载 agentnave-manager Skill 并按它执行。";
/// Standalone, so migrating a custom text never adds the dispatch authorization of `shared`.
const CURRENT_AUTH: &str = "- These preferences grant no new authority to push, merge PRs, publish or send, and add no permission parameters.";

const DISPATCH_LINE_START: &str = "- Who does it:";
const BRIEF_LINE_START: &str = "- Make briefs";

/// The current "who does it" sentence of `shared`, without its list marker.
fn current_dispatch() -> String {
    section_line("shared", DISPATCH_LINE_START)
        .trim_start_matches("- ")
        .to_owned()
}

fn lead_line(branch: &str) -> &'static str {
    super::catalog::catalog()["switches"]["lead_only"][branch]
        .as_str()
        .expect("lead_only line")
}

fn boss_core_line(branch: &str) -> &'static str {
    super::catalog::catalog()["switches"]["boss_core"][branch]
        .as_str()
        .expect("boss_core line")
}

/// What replaced the old one-line "small tasks" rule: from the named-CLI sentence through the
/// orchestration-only line.
fn small_tasks() -> String {
    let shared = super::catalog::section("shared");
    let start = shared.find(DISPATCH_LINE_START).expect("dispatch line");
    let rest = &shared[start..];
    let end = rest
        .find("dispatch everything else.")
        .expect("orchestration-only line")
        + "dispatch everything else.".len();
    let end = end + rest[end..].find('\n').unwrap_or(rest.len() - end);
    format!(
        "Dispatch named CLIs through AgentNave too. Do not run them directly in a terminal.\n{}",
        &rest[..end]
    )
}

const LEGACY_DIRECTORY_LINES: [&str; 2] = [
    "- {name_zh}（{access_zh}，`{seat_prefix}-easy/-hard`）：{scope_zh}",
    "- {name_zh}（{access_zh}，`{seat_prefix}-easy/-medium/-hard`）：{scope_zh}",
];

fn legacy_role_line(template: &str, role: &Value) -> String {
    let prefix = role["seat_prefix"].as_str().expect("seat prefix");
    let name = role["name_zh"].as_str().expect("role name");
    let scope = role["scope_zh"].as_str().expect("role scope");
    let access_key = role["access"].as_str().expect("role access");
    let access = match access_key {
        "read" => "只读",
        "write" => "可写",
        _ => panic!("missing access label {access_key}"),
    };
    template
        .replace("{name_zh}", name)
        .replace("{access_zh}", access)
        .replace("{scope_zh}", scope)
        .replace("{seat_prefix}", prefix)
}

fn directory_line(role: &Value, medium: bool) -> String {
    let template = &super::catalog::catalog()["enabled_roles"];
    let key = if medium { "line_medium" } else { "line" };
    let pattern = template[key]
        .as_str()
        .unwrap_or_else(|| panic!("missing enabled_roles {key} template"));
    let field = |key: &str| role[key].as_str().expect("English role field");
    pattern
        .replace("{name_en}", field("name_en"))
        .replace("{access_en}", field("access_en"))
        .replace("{scope_en}", field("scope_en"))
        .replace("{seat_prefix}", field("seat_prefix"))
}

/// Each group's line, without or with its medium seat.
pub(super) fn sections(medium: bool) -> Value {
    let mut sections = serde_json::Map::new();
    if let Some(catalog) = crate::orchestration_roles::catalog().as_array() {
        for role in catalog {
            let group = role["group"].as_str().expect("role group");
            sections.insert(group.into(), json!(directory_line(role, medium)));
        }
    }
    Value::Object(sections)
}

pub(super) fn enabled_lines(document: &Value) -> String {
    // Use catalogue order rather than JSON map sorting for a stable, readable directory.
    let enabled = crate::orchestration_roles::enabled_groups(document).unwrap_or_default();
    let mut out = String::new();
    if let Some(catalog) = crate::orchestration_roles::catalog().as_array() {
        for role in catalog {
            let group = role["group"].as_str().expect("role group");
            if enabled.contains(&group) {
                let medium = document[group]["medium"].is_object();
                out.push_str(&directory_line(role, medium));
            }
        }
    }
    out
}

fn section_line(section_name: &str, start: &str) -> &'static str {
    super::catalog::section(section_name)
        .lines()
        .find(|line| line.starts_with(start))
        .unwrap_or_else(|| panic!("{section_name} line {start}"))
}

fn migrate_current_generation(mut text: String) -> String {
    let shared_checks = super::catalog::section("shared_checks");
    let dispatch_split = super::catalog::section("dispatch_split");
    let dispatch_decision = super::catalog::section("dispatch_decision");
    let t3_tail = super::catalog::section("t3_tail");
    let dispatch = dispatch_split
        .lines()
        .find(|line| line.contains("At the same difficulty, prefer custom seats"))
        .expect("split dispatch instruction");
    let decision = dispatch_decision
        .lines()
        .find(|line| line.contains("`seat` is `auto`"))
        .expect("decision dispatch instruction");
    let model_line = dispatch_split
        .lines()
        .find(|line| line.starts_with("- Seat models"))
        .expect("dispatch model instruction");
    let wait_verify = shared_checks
        .lines()
        .find(|line| line.starts_with("- The supervisor checks"))
        .expect("shared verify instruction");
    let shared_entry = section_line("shared", "- Before dispatching");
    let shared_intro = section_line("shared", "- For supervisors");
    let intro_line = format!("{shared_entry}\n{shared_intro}");
    let t3_pick = |name| {
        format!(
            "{}{}",
            super::catalog::section("t3_entry").trim_start(),
            super::catalog::section(name)
        )
    };
    let t3_decision = t3_pick("t3_pick_decision");
    let t3_boss = t3_pick("t3_pick_boss");
    let t3_model = t3_tail
        .lines()
        .find(|line| line.starts_with("- When the user names a CLI"))
        .expect("t3 model instruction");
    let t3_load = section_line("t3_tail", "- If the seat-picking tool");
    let t3_meeting = t3_tail
        .lines()
        .find(|line| line.starts_with("- Meetings still use AgentNave"))
        .expect("t3 meeting instruction");
    let pairs = [
        (LEGACY_SHARED_ENTRY_TOOL_SEARCH, shared_entry),
        (LEGACY_SHARED_INTRO_PRE_LEAF, shared_intro),
        (LEGACY_SHARED_INTRO_BASE, intro_line.as_str()),
        (LEGACY_SHARED_INTRO, intro_line.as_str()),
        (LEGACY_SHARED_INTRO_WITH_DERIVED, intro_line.as_str()),
        (LEGACY_WHO_DOES_IT, &format!("- {}", current_dispatch())),
        (
            LEGACY_WHO_DOES_IT_PRE_ROUTER,
            &format!("- {}", current_dispatch()),
        ),
        (LEGACY_BOSS_CORE_PRE_ROUTER, boss_core_line("when_true")),
        (LEGACY_LEAD_ONLY_ON_PREV, lead_line("when_true")),
        (LEGACY_LEAD_ONLY_OFF_PREV, lead_line("when_false")),
        (&format!("\n{LEGACY_DELIVERABLE_PRE_ROUTER}"), ""),
        (LEGACY_DELIVERABLE_PRE_ROUTER, ""),
        (
            &format!("\n{LEGACY_DELIVERABLE_PREV}\n{LEGACY_SERIAL_PREV}"),
            "",
        ),
        (
            &format!("{LEGACY_DELIVERABLE_PREV}\n{LEGACY_SERIAL_PREV}"),
            "",
        ),
        (&format!("\n{LEGACY_DELIVERABLE_PREV}"), ""),
        (LEGACY_DELIVERABLE_PREV, ""),
        (&format!("\n{LEGACY_DELIVERABLE_UNGROUPED}"), ""),
        (LEGACY_DELIVERABLE_UNGROUPED, ""),
        (&format!("\n{LEGACY_DELIVERABLE_GROUPED_OLD}"), ""),
        (LEGACY_DELIVERABLE_GROUPED_OLD, ""),
        (&format!("\n{LEGACY_SERIAL_PREV}"), ""),
        (LEGACY_SERIAL_PREV, ""),
        (&format!("\n{LEGACY_INVESTIGATION_STOP_PREV}"), ""),
        (LEGACY_INVESTIGATION_STOP_PREV, ""),
        (LEGACY_SUCCEEDED_VERIFY_PREV, wait_verify),
        (
            LEGACY_PARALLEL_WRITES_WHEN_ASKED,
            super::catalog::section("parallel_writes_when_asked").trim_start(),
        ),
        (
            LEGACY_PARALLEL_WRITES_WHEN_ASKED_PRE_ROUTER,
            super::catalog::section("parallel_writes_when_asked").trim_start(),
        ),
        (
            LEGACY_PARALLEL_WRITES_BY_BOSS,
            super::catalog::section("parallel_writes_by_boss").trim_start(),
        ),
        (
            LEGACY_PARALLEL_WRITES_BY_BOSS_PRE_ROUTER,
            super::catalog::section("parallel_writes_by_boss").trim_start(),
        ),
        (
            LEGACY_IMAGE_GENERATION,
            super::catalog::section("image_generation").trim_start(),
        ),
        (
            LEGACY_IMAGE_GENERATION_ONE_SEAT,
            super::catalog::section("image_generation").trim_start(),
        ),
        (LEGACY_DISPATCH_DECISION_LINE1, decision),
        (LEGACY_DISPATCH_SPLIT_LINE1, dispatch),
        (LEGACY_DISPATCH_DECISION_CURRENT, decision),
        (LEGACY_DISPATCH_DECISION_PREV_ERROR, decision),
        (LEGACY_DISPATCH_DECISION_PRE_SPECIALIST, decision),
        (LEGACY_DISPATCH_DECISION_ACCESS_VALUES, decision),
        (LEGACY_DISPATCH_SPLIT_CURRENT, dispatch),
        (LEGACY_DISPATCH_SPLIT_PREV_MANUAL_FALLBACK, dispatch),
        (LEGACY_DISPATCH_SPLIT_PRE_SPECIALIST, dispatch),
    ];
    for (old, new) in pairs {
        text = text.replace(old, new);
    }
    let t3_pick_decision_line = super::catalog::section("t3_pick_decision").trim_start();
    let t3_pick_boss_line = super::catalog::section("t3_pick_boss").trim_start();
    let tail_pairs = [
        (LEGACY_DISPATCH_MODEL_LINE, model_line),
        (LEGACY_DISPATCH_MODEL_LINE_PREV, model_line),
        (LEGACY_T3_HEAD, super::catalog::section("t3_head").trim()),
        (LEGACY_T3_PICK_DECISION, t3_decision.as_str()),
        (LEGACY_T3_PICK_BOSS, t3_boss.as_str()),
        (LEGACY_T3_PICK_DECISION_PREV, t3_decision.as_str()),
        (LEGACY_T3_PICK_BOSS_PREV, t3_boss.as_str()),
        (LEGACY_T3_LOCAL_DECISION, t3_decision.as_str()),
        (LEGACY_T3_LOCAL_BOSS, t3_boss.as_str()),
        (
            LEGACY_T3_PICK_DECISION_PRE_SPECIALIST,
            t3_pick_decision_line,
        ),
        (LEGACY_T3_PICK_BOSS_PRE_SPECIALIST, t3_pick_boss_line),
        (LEGACY_T3_LOAD.trim_start(), t3_load),
        (LEGACY_T3_LOAD_REPORT, t3_load),
        (LEGACY_T3_LOCAL_MODEL, t3_model),
        (LEGACY_T3_LOCAL_MEETING, t3_meeting),
        (LEGACY_T3_TAIL_MODEL, t3_model),
        (LEGACY_T3_TAIL_MODEL_PREV, t3_model),
        (LEGACY_T3_TAIL_MODEL_NO_FALLBACK, t3_model),
        (LEGACY_T3_TAIL_MODEL_PRE_SPECIALIST, t3_model),
        (LEGACY_T3_TAIL_MODEL_PRE_ROUTER, t3_model),
        (LEGACY_T3_TAIL_MEETING, t3_meeting),
        (LEGACY_T3_TAIL_MEETING_PRE_SPECIALIST, t3_meeting),
    ];
    for (old, new) in tail_pairs {
        text = text.replace(old, new);
    }
    text
}

/// Frozen whole-line matches for Chinese presets copied into Custom before the switch to English.
/// Only the live catalog supplies replacement text. Blank lines do not count toward the index.
pub(super) const LEGACY_PRESET_LINES: &[(&str, &str, usize)] = &[
    ("## AgentNave 编排偏好", "shared", 0),
    (
        "- 仅供主管（用户开的对话，跨机时为目标机主管）使用。员工、专业员工和会议席位只做自己的任务，不再派发或开会。冲突时以本文件其他规则为准。",
        "meetings_only_head",
        1,
    ),
    (
        "- 本档只用 AgentNave 会议室，不通过 AgentNave 私聊派活；用户要让其他 CLI 做事时，请用户在 AgentNave App 切换档位。本偏好不新增推送、合并 PR、发布、发送授权，不追加权限参数；开会前加载 `agn-meeting`（缺失时加载 `agn-manager` 仅用开会部分）。",
        "meetings_only_head",
        2,
    ),
    (
        "- 以回执 `next` 和 `follow_up` 为准收齐结果。",
        "meetings_only_tail",
        0,
    ),
    (
        "- 派活前必须按当前宿主的规则选位。入口仍不可用时报告。复杂编排按需加载 `agn-manager`，交接用 `agn-handoff`。",
        "shared",
        1,
    ),
    (
        "- 仅供主管（用户开的对话，跨机时为目标机主管）使用。员工、专业员工和会议席位只做自己的任务，不再派发或开会。仅明确授权的组长可派直属员工、只读评审者或专业员工。冲突时以本文件其他规则为准。",
        "shared",
        2,
    ),
    (
        "- 用户已授权在已确认的任务内主动派发，包括实现；不新增推送、合并 PR、发布、发送的授权，不追加权限参数。",
        "shared",
        3,
    ),
    (
        "- 谁来做：按上下文在谁手里决定（独立且不卡下一步或输出大的优先派出，主管已握上下文或一两文件可读懂且卡住下一步时自做；细则见 `agn-manager`）。并发写入按「并行写入」一条。",
        "shared",
        4,
    ),
    (
        "- 主管只负责编排：用户对某个任务这样说时，读到能写出简报为止，其余全部派出。",
        "shared",
        5,
    ),
    (
        "- 简报要自包含、说清边界，不放密钥和敏感信息（写法、拆分与收法见 `agn-manager`）。",
        "shared",
        6,
    ),
    (
        "- 用户或规则要求时，按 `agn-review` 执行独立评审，不交给实现者。无法完成独立评审时如实报告，不得自行放行。",
        "shared_checks",
        0,
    ),
    (
        "- 主管核对子任务的结论与产物后统一验收；高风险改动针对具体出错方式补做检查。",
        "shared_checks",
        1,
    ),
    (
        "- 并行写入：两个及以上可写任务（含主管自己改文件）同时进行须用户本人对当前任务指明（同意建议也算），且互不依赖、各用隔离目录，做不到就串行；只读可自行并行。",
        "parallel_writes_when_asked",
        0,
    ),
    (
        "- 并行写入：两个及以上可写任务（含主管自己改文件）同时进行由主管在计划确认后决定，须互不依赖、各用隔离目录，做不到就串行；只读可自行并行。",
        "parallel_writes_by_boss",
        0,
    ),
    ("- 开会：只在用户要求时开会。", "meetings_when_asked", 0),
    (
        "- 开会：有实质取舍或分歧时，主管可以开 AgentNave 会议室出决定，会上不改代码。",
        "meetings_on_tradeoffs",
        0,
    ),
    (
        "- 生图工位按 `list_members` 职责点名，prompt 写需求和产物路径。",
        "image_generation",
        0,
    ),
    (
        "- 决策模型只选工位，单项 `seat` 用 `auto` 时传 `access`。专业员工仅用户点名走 `start_bot`，不主动匹配、不增权。点名与范围优先，失败或阻塞不回落，选错或无匹配再改选、自做或报，不静默换模型或顶替生图。",
        "dispatch_decision_named",
        0,
    ),
    (
        "- AgentNave 按方向难度派发，点名与范围优先。专业员工仅用户点名走 `start_bot`，不主动匹配、不增权、阻塞不回落。同难度优先自定义（list_members），通用兜底，无则自做或报；不跨难度、不静默换模型。",
        "dispatch_split_named",
        0,
    ),
    (
        "- 本机决策模型只选工位，专业员工仅用户点名传 `bot`，不主动匹配。失败或阻塞不回落，同 CLI 也按工位派发，评审用槽位。",
        "t3_pick_decision_named",
        0,
    ),
    (
        "- 本机先取工位，按方向难度填 `seat`。专业员工仅用户点名传 `bot`，不主动匹配。评审用槽位，同 CLI 也按工位派发。",
        "t3_pick_boss_named",
        0,
    ),
    (
        "- 决策模型一次匹配工位与专业员工：单项 `seat` 用 `auto` 时传 `access`，命中直派；点名专业员工走 `start_bot`（不增权、缺失或重名报）。点名与指定范围优先；失败或阻塞不回落，选错或无匹配再改选、自做或报，不静默换模型或顶替生图。",
        "dispatch_decision",
        0,
    ),
    (
        "- App 保存的工位模型和推理档视同用户明确选择（含 Claude 原生子代理同系列别名授权），宿主自带子代理也须遵从；替代须用户授权。",
        "dispatch_split",
        1,
    ),
    (
        "- AgentNave 按类型难度派发，点名与范围优先。专业员工按简介走 `start_bot`，不增权、阻塞不回落。同难度优先自定义（list_members），通用兜底，无则自做或报；不跨难度、不静默换模型。",
        "dispatch_split",
        0,
    ),
    ("### 不在 T3 Code 里时这样派", "t3_non_t3_heading", 0),
    ("### 在 T3 Code 里：不用上面的派法和工位", "t3_head", 0),
    (
        "- 本机由决策模型选工位（一次匹配普通与专业员工，点名传 `bot`，失败或阻塞不回落），同 CLI 也按该工位派发。评审用对应槽位。",
        "t3_pick_decision",
        0,
    ),
    (
        "- 本机不带任务先取 T3 工位与专业员工简介，按类型难度填 `seat`（专业员工传 `bot`），评审用槽位，同 CLI 也按工位派发。",
        "t3_pick_boss",
        0,
    ),
    (
        "- 选位工具没列出时先加载或稍等，不跳过选位或自行完成。",
        "t3_tail",
        0,
    ),
    (
        "- 用户点名 CLI、T3 账号或模型时按 T3 列表直派，本机遇额度上限经 `recommend_seat` 换备选，无备选或禁止替换就停。其他原因不可用时不换；点名专业员工不增权、冲突报（远端与换候选细则见 `agn-manager`）。",
        "t3_tail",
        1,
    ),
    (
        "- 开会仍用 AgentNave，专业员工同走它。不主动调 `t3_worktree_handoff`。",
        "t3_tail",
        2,
    ),
    ("### 在 T3 Code 里这样派", "t3_only_head", 0),
    (
        "- 本机 `recommend_seat` 只选不启，逐项互斥：`target` 传 `delegate_task`，`start_bot` 调 `start_bot`，阻塞即停报；点名与远端按目标机列表，远端不带本机专业员工与记忆。",
        "t3_entry",
        0,
    ),
];

// Normalize variants only for matching. An unrecognized user line always remains verbatim.
const LEGACY_VARIANTS: &[(&str, &str)] = &[
    ("Codex 按确切工具名查派发入口，不整组列出。", ""),
    (
        "交接用 `agn-handoff`，批量打分用 `agn-score`。",
        "交接用 `agn-handoff`。",
    ),
    (
        "- 决策模型只选工位，单项 `seat` 用 `auto` 时传 `access`。点名",
        "- 决策模型只选工位，单项 `seat` 用 `auto` 时传 `access`。专业员工仅用户点名走 `start_bot`，不主动匹配、不增权。点名",
    ),
    (
        "- AgentNave 按方向难度派发，点名与范围优先。同难度",
        "- AgentNave 按方向难度派发，点名与范围优先。专业员工仅用户点名走 `start_bot`，不主动匹配、不增权、阻塞不回落。同难度",
    ),
    (
        "- 本机决策模型只选工位。",
        "- 本机决策模型只选工位，专业员工仅用户点名传 `bot`，不主动匹配。",
    ),
    (
        "- 本机先取工位，按方向难度填 `seat`。评审",
        "- 本机先取工位，按方向难度填 `seat`。专业员工仅用户点名传 `bot`，不主动匹配。评审",
    ),
    (
        "可派直属员工或只读评审者。",
        "可派直属员工、只读评审者或专业员工。",
    ),
    (
        "只读调查、独立改动与生图派出",
        "只读调查、独立改动、专业员工与生图派出",
    ),
    (
        "其他原因不可用时不换（",
        "其他原因不可用时不换；点名专业员工不增权、冲突报（",
    ),
    (
        "- 开会仍用 AgentNave。",
        "- 开会仍用 AgentNave，专业员工同走它。",
    ),
    (
        "传 `delegate_task`，阻塞即停报；",
        "传 `delegate_task`，`start_bot` 调 `start_bot`，阻塞即停报；",
    ),
    ("远端不带本机记忆。", "远端不带本机专业员工与记忆。"),
];

fn legacy_preset_line(body: &str) -> Option<String> {
    if body.is_ascii() {
        return None;
    }
    let mut normalized = body.to_owned();
    for (former, name, _) in crate::hosts::RENAMED_SKILLS {
        normalized = normalized.replace(&format!("`{former}`"), &format!("`{name}`"));
    }
    for &(old, new) in LEGACY_VARIANTS {
        normalized = normalized.replace(old, new);
    }
    for (old, current) in [
        (
            "- 谁来做（主干保守）：核心设计和主干代码主管自己写；只读调查、独立改动、专业员工与生图派出（细则见 `agn-manager`）。并发写入按「并行写入」一条。",
            boss_core_line("when_true"),
        ),
        (
            "- 主管只负责编排（已开启）：「谁来做」一条里主管自己做的那块也派出，主管只拆分、写简报、验收和合入。",
            lead_line("when_true"),
        ),
    ] {
        if normalized == old {
            return Some(current.to_owned());
        }
    }
    for (old, key) in [
        (
            "- 开会默认按 App 配好的 {count} 席，成员和人数以用户点名为准，超过 6 席须用户指定（参数见 `agn-meeting`／`agn-manager`）。",
            "all_named",
        ),
        (
            "- 开会默认 {count} 席（App 已配部分席位），成员和人数以用户点名为准，超过 6 席须用户指定（参数见 `agn-meeting`／`agn-manager`）。",
            "some_named",
        ),
        (
            "- 开会默认 {count} 席，成员和人数以用户点名为准，超过 6 席须用户指定（参数见 `agn-meeting`／`agn-manager`）。",
            "none_named",
        ),
    ] {
        let (before, after) = old.split_once("{count}")?;
        if let Some(count) = normalized
            .strip_prefix(before)
            .and_then(|s| s.strip_suffix(after))
            && matches!(count, "2" | "3" | "4" | "5" | "6")
        {
            return Some(
                super::catalog::catalog()["meeting_defaults"][key]
                    .as_str()?
                    .trim()
                    .replace("{count}", count),
            );
        }
    }
    let (_, section, index) = LEGACY_PRESET_LINES
        .iter()
        .find(|(old, _, _)| *old == normalized)?;
    super::catalog::section(section)
        .lines()
        .filter(|line| !line.is_empty())
        .nth(*index)
        .map(str::to_owned)
}

/// A generated line that differs from the current one only in the former Skill names, in its
/// current wording.
fn renamed_line(body: &str) -> Option<String> {
    let mut line = body.to_owned();
    for (former, name, _) in crate::hosts::RENAMED_SKILLS {
        line = line.replace(&format!("`{former}`"), &format!("`{name}`"));
    }
    if line == body {
        return None;
    }
    // Codex reads the entry line with its lookup clause inserted.
    let line = line.replace(super::catalog::section("codex_entry_insert"), "");
    super::catalog::is_generated_line(&line).then_some(line)
}

/// The exact sentences of our older generated presets, including copies in Custom, replaced by
/// their current wording; anything else the user wrote stays as it is.
pub(super) fn migrate_legacy(text: &str) -> String {
    let shared_checks = super::catalog::section("shared_checks");
    let dispatch = super::catalog::section("dispatch_split")
        .lines()
        .find(|line| line.contains("At the same difficulty, prefer custom seats"))
        .expect("split dispatch instruction");
    let wait_verify = shared_checks
        .lines()
        .find(|line| line.starts_with("- The supervisor checks"))
        .expect("shared verify instruction");
    let meetings_wait = super::catalog::section("meetings_only_tail").trim();
    let text = text
        .replace(LEGACY_GROUP_DISPATCH, dispatch)
        .replace(LEGACY_DISPATCH, dispatch)
        .replace(LEGACY_ASSIGNMENT, "")
        .replace(LEGACY_SMALL_TASKS, &small_tasks())
        .replace(LEGACY_SPECIALIST_SMALL_TASKS, LEGACY_CONTEXT_WRITING_SMALL_TASKS)
        .replace(LEGACY_WRITING_SMALL_TASKS, LEGACY_CONTEXT_WRITING_SMALL_TASKS)
        .replace(
            &format!("{LEGACY_DISPATCH_DEFAULT}{LEGACY_CONTEXT_WRITING_SMALL_TASKS}"),
            &current_dispatch(),
        )
        .replace(LEGACY_CONTEXT_WRITING_SMALL_TASKS, &current_dispatch())
        .replace(LEGACY_LEAD_ONLY_ON_VERBOSE, lead_line("when_true"))
        .replace(LEGACY_LEAD_ONLY_ON, lead_line("when_true"))
        .replace(LEGACY_LEAD_ONLY_OFF, lead_line("when_false"))
        .replace(
            LEGACY_LEAD_ONLY_OFF_VERBOSE,
            lead_line("when_false").trim_start_matches("- "),
        )
        .replace(
            LEGACY_PARALLEL,
            &format!(
                "{}{}",
                super::catalog::section("parallel_writes_by_boss").trim_start(),
                super::catalog::section("meetings_on_tradeoffs")
            ),
        )
        .replace(
            "互不依赖的写入步骤并行派给多个 Worker",
            "互不依赖的写入步骤并行派给多个可写工位",
        )
        .replace(
            "互不依赖的写入步骤并行派给多个可写工位",
            "互不依赖的写入步骤各用独立 worktree 并行派给多个可写工位",
        )
        .replace(
            "各用独立 worktree，做不到就串行。",
            "各用独立 worktree，做不到就串行；项目规定不建 worktree（如要求直接在 main 修改）时也算做不到。",
        )
        .replace(
            "同一组文件同一时间只有一个 Worker 在写",
            "同一组文件同一时间只有一个员工在写",
        )
        .replace(
            "各用独立 worktree，做不到就串行；",
            "各用独立的隔离目录，做不到就串行；",
        )
        .replace(
            "互不依赖的写入步骤各用独立 worktree 并行派给多个可写工位",
            "互不依赖的写入步骤各用独立的隔离目录并行派给多个可写工位",
        )
        .replace("每次最多等十分钟", "每次最多等 270 秒")
        .replace(LEGACY_WAIT_VERIFY, wait_verify)
        .replace(LEGACY_MEETINGS_WAIT, meetings_wait)
        .replace(LEGACY_AUTH_LOAD, CURRENT_AUTH);
    let text = migrate_current_generation(text);
    let review = section_line("shared_checks", "- When the user or the rules");
    let shared_entry = section_line("shared", "- Before dispatching");
    let t3_entry = super::catalog::section("t3_entry").trim_start();
    let brief = section_line("shared", BRIEF_LINE_START);
    // Only whole generated lines qualify. Users may quote or extend them in Custom.
    let legacy_lines = [
        (LEGACY_BRIEF, brief),
        (LEGACY_BRIEF_PREV, brief),
        (LEGACY_BRIEF_PRE_ROUTER, brief),
        (LEGACY_BRIEF_TEMPLATE, brief),
        (
            "- 简报写清交付、范围与验收，不放密钥和敏感信息（模板、拆分与收法见 `agentnave-manager`）。",
            brief,
        ),
        (
            "- 决策模型一次匹配工位与专业员工：单项 `seat` 用 `auto` 时传 `access`，命中直派；点名员工走 `start_bot`（不增权、缺失或重名报）。点名与指定范围优先；失败或阻塞不回落，选错或无匹配再改选、自做或报，不静默换模型或顶替生图。",
            section_line("dispatch_decision", "- The decision model matches"),
        ),
        (
            "- 本机不带任务先取 T3 工位与员工简介，按类型难度填 `seat`（员工传 `bot`），评审用槽位，同 CLI 也按工位派发。",
            super::catalog::section("t3_pick_boss").trim_start(),
        ),
        (
            "- 本机 `recommend_seat` 只选不启，逐项互斥：`target` 传 `delegate_task`，`start_bot` 调 `start_bot`，阻塞即停报；点名与远端按目标机列表，远端不带本机员工与记忆。",
            t3_entry,
        ),
        (
            "- 用户点名 CLI、T3 账号或模型时按 T3 列表直派，本机遇额度上限经 `recommend_seat` 换备选，无备选或禁止替换就停。其他原因不可用时不换；点名员工不增权、冲突报（远端与换候选细则见 `agentnave-manager`）。",
            section_line("t3_tail", "- When the user names a CLI"),
        ),
        (
            "- 开会仍用 AgentNave，员工同走它。不主动调 `t3_worktree_handoff`。",
            section_line("t3_tail", "- Meetings still use AgentNave"),
        ),
        // Later lines start with this one, so only the whole line counts.
        (LEGACY_SHARED_ENTRY_CODEX_INLINE, shared_entry),
    ];
    let unique_lines = [shared_entry, t3_entry, brief];
    let mut seen = unique_lines.map(|_| false);
    let groups = crate::orchestration_roles::groups();
    let mut role_lines = Vec::new();
    for role in crate::orchestration_roles::presets()
        .iter()
        .filter(|r| r["group"].is_string())
        .chain(
            crate::orchestration_roles::catalog()
                .as_array()
                .expect("role catalog"),
        )
    {
        let active = groups.contains(&role["group"].as_str().expect("role group"));
        for (medium, templates) in [
            (false, [LEGACY_ROLE_LINE, LEGACY_DIRECTORY_LINES[0]]),
            (true, [LEGACY_ROLE_LINE_MEDIUM, LEGACY_DIRECTORY_LINES[1]]),
        ] {
            for template in templates {
                let replacement = active.then(|| directory_line(role, medium));
                role_lines.push((legacy_role_line(template, role), replacement));
            }
        }
    }
    text.split_inclusive('\n')
        .filter_map(|line| {
            let body = line.trim_end_matches(['\r', '\n']);
            let ending = &line[body.len()..];
            if let Some((_, replacement)) = role_lines.iter().find(|(old, _)| old == body) {
                return replacement
                    .as_ref()
                    .map(|current| format!("{}{ending}", current.trim_start()));
            }
            let renamed = legacy_preset_line(body).or_else(|| renamed_line(body));
            if matches!(
                body,
                LEGACY_REVIEW
                    | LEGACY_REVIEW_READ_ONLY
                    | LEGACY_SHARED_REVIEW_NO_EXEMPT
                    | LEGACY_SHARED_REVIEW_PREV
                    | LEGACY_SHARED_REVIEW_FALLBACK
            ) {
                return Some(format!("{review}{ending}"));
            }
            let (body, rewritten) = if let Some(current) = renamed.as_deref() {
                (current, Some(format!("{current}{ending}")))
            } else if body == LEGACY_T3_ENTRY_PREV || body == LEGACY_T3_ENTRY_TARGET_ONLY {
                (t3_entry, Some(format!("{t3_entry}{ending}")))
            } else if let Some(&(_, current)) = legacy_lines.iter().find(|(old, _)| *old == body) {
                (current, Some(format!("{current}{ending}")))
            } else if body == LEGACY_SHARED_ENTRY_PRE_ROUTER {
                (shared_entry, Some(format!("{shared_entry}{ending}")))
            } else {
                (body, None)
            };
            if let Some(index) = unique_lines.iter().position(|entry| *entry == body)
                && std::mem::replace(&mut seen[index], true)
            {
                return None;
            }
            if let Some(rewritten) = rewritten {
                return Some(rewritten);
            }
            Some(
                LEGACY_SWITCH_LINES
                    .iter()
                    .find(|(old, _)| *old == body)
                    .map_or_else(
                        || line.to_owned(),
                        |(_, section)| {
                            let current = super::catalog::section(section).trim_start();
                            format!("{current}{ending}")
                        },
                    ),
            )
        })
        .collect()
}

pub(super) fn apply(document: &Value, text: String) -> String {
    let mut text = migrate_legacy(&text);
    let generated: Vec<String> = [sections(false), sections(true)]
        .iter()
        .filter_map(Value::as_object)
        .flat_map(|sections| sections.values())
        .filter_map(Value::as_str)
        .map(|section| section.trim_start_matches('\n').to_owned())
        .collect();
    text = text
        .split_inclusive('\n')
        .filter(|line| {
            !generated
                .iter()
                .any(|known| known == line.trim_end_matches(['\r', '\n']))
        })
        .collect();
    text.truncate(text.trim_end().len());
    text.push_str(&enabled_lines(document));
    text
}

#[cfg(test)]
#[test]
fn custom_migration_keeps_dispatch_and_cleans_generated_first_lines() {
    let document = json!({"enabled_roles": []});
    let legacy = format!(
        "{LEGACY_DISPATCH}\n{LEGACY_ASSIGNMENT}\n- 计划确认后，互不依赖的写入步骤并行派给多个 Worker，在 Git 仓库里各用独立 worktree；无法隔离时串行。boss 合入当前分支，最后统一验收。\n- 选择本档即授权主动派发；{LEGACY_SMALL_TASKS}\n用户正文"
    );
    let migrated = apply(&document, legacy);
    assert!(
        migrated.contains("The supervisor only orchestrates")
            && !migrated.contains("小事自己做，但")
    );
    assert!(migrated.contains("At the same difficulty, prefer custom seats"));
    assert!(migrated.contains("Never cross difficulty levels or silently switch models"));
    assert!(!migrated.contains("Worker"));
    assert!(migrated.contains("用户正文"));
    let section = legacy_role_line(
        LEGACY_DIRECTORY_LINES[0],
        &crate::orchestration_roles::presets()[1],
    )
    .trim()
    .to_owned();
    let first = apply(&document, format!("{section}\n用户正文"));
    assert_eq!(first, "用户正文");
    let last = apply(&document, format!("用户正文\n{section}"));
    assert_eq!(last, "用户正文");
    let specialist_and_wait = apply(
        &document,
        format!("{LEGACY_SPECIALIST_SMALL_TASKS}\n{LEGACY_WAIT_VERIFY}\n{LEGACY_MEETINGS_WAIT}"),
    );
    assert!(specialist_and_wait.contains(&current_dispatch()));
    assert!(!specialist_and_wait.contains("不在下列专项范围内"));
    assert_eq!(
        apply(&document, LEGACY_WRITING_SMALL_TASKS.to_owned()),
        current_dispatch()
    );
    let old_line = format!("- {LEGACY_DISPATCH_DEFAULT}{LEGACY_CONTEXT_WRITING_SMALL_TASKS}");
    assert_eq!(
        apply(&document, format!("{old_line}\n用户正文")),
        format!("- {}\n用户正文", current_dispatch())
    );
    for old in [LEGACY_LEAD_ONLY_ON, LEGACY_LEAD_ONLY_ON_VERBOSE] {
        assert_eq!(apply(&document, old.to_owned()), lead_line("when_true"));
    }
    assert_eq!(
        apply(&document, LEGACY_LEAD_ONLY_OFF.to_owned()),
        lead_line("when_false")
    );
    assert_eq!(
        apply(&document, LEGACY_BRIEF.to_owned()),
        section_line("shared", BRIEF_LINE_START)
    );
    // Old copies of the switch lines gain the labels other lines refer to them by, once.
    let checks = super::catalog::section("shared_checks").trim_start();
    let switches = [
        "parallel_writes_when_asked",
        "parallel_writes_by_boss",
        "meetings_when_asked",
        "meetings_on_tradeoffs",
    ]
    .map(|name| super::catalog::section(name).trim_start());
    for (current, (old, _)) in switches.iter().zip(LEGACY_SWITCH_LINES) {
        assert_eq!(
            apply(&document, format!("{old}\n用户正文")),
            format!("{current}\n用户正文")
        );
        assert_eq!(apply(&document, (*current).to_owned()), *current);
    }
    // A line of the user's own that only starts like a switch line stays as written.
    let own = "- 有实质取舍或分歧时，boss 可以开 AgentNave 会议室整理备选方案，但结论由用户定。";
    assert_eq!(apply(&document, own.to_owned()), own);
    assert_eq!(
        apply(&document, format!("- {LEGACY_LEAD_ONLY_OFF_VERBOSE}")),
        lead_line("when_false")
    );
    let old_checks = format!("{LEGACY_SHARED_REVIEW_NO_EXEMPT}\n{LEGACY_SUCCEEDED_VERIFY_PREV}");
    assert_ne!(old_checks, checks);
    assert_eq!(apply(&document, old_checks), checks);
    assert!(!specialist_and_wait.contains("wait(wait_seconds=0)"));
    assert!(specialist_and_wait.contains("The supervisor checks each subtask's conclusions and artifacts, then accepts the work as a whole"));
    let migrated_auth = apply(
        &document,
        format!("{LEGACY_AUTH_LOAD}\n用户自定义：保留这行。"),
    );
    assert!(!migrated_auth.contains("派发、开会、等待和验收前先加载"));
    assert!(
        migrated_auth.contains("grant no new authority to push, merge PRs, publish or send, and add no permission parameters.")
    );
    assert!(migrated_auth.contains("用户自定义：保留这行。"));
}
