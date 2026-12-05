# ADR-0144：bot 是挂在工位上的专项子代理，跑在干净的 CLI 里

- 状态：已接受
- 日期：2026-12-05
- 修订 [ADR-0028](0028-follow-cli-default-model.md)、[ADR-0043](0043-service-prompt-instructions.md)：派发 bot 时，服务在共用派发说明之外附上用户为这个 bot 写的人设与记忆，标为 bot 材料；除此之外只在 bot 有团队名单时附上派活用法与名单（第 9 节），Adapter 仍不增补 prompt。
- 修订 [ADR-0108](0108-multi-account-isolation.md)：新增 **bot 账号**，托管目录扩展到 Codex 与 Antigravity，且 bot 账号的目录不同步 AgentNave 接入，也不同步个人配置。
- 修订 [ADR-0113](0113-chat-desktop-split-out.md)「使用真实 HOME 与真实登录」：bot 账号是用户为 bot 明确建立的例外，普通员工与 boss 不受影响。
- 补充 [ADR-0024](0024-consolidated-tools-and-private-review.md)：新增 MCP 工具 `start_bot`，专门点名派 bot，用户建了 bot 才公布（第 4 节）。
- 修订 [ADR-0121](0121-t3-code-orchestration.md)：T3 主线程选中绑定 bot 的工位时，改由 AgentNave 派发并写入历史；T3 主线程仍隐藏 `start_agent`，只多公布 `start_bot`。
- 修订 [ADR-0038](0038-role-applies-app-seat.md)、[ADR-0087](0087-decision-model-recommends-seats.md)：工位除了绑定 CLI、账号与模型，也可以绑定一个 bot。
- 补充 [ADR-0139](0139-remove-derived-sessions-plain-terminal.md)：内嵌终端可以在 bot 的家目录里、用 bot 账号打开 CLI，供用户调教 bot；终端仍只当终端。
- 修订 [ADR-0031](0031-prompt-only-orchestration.md)、[ADR-0143](0143-layer2-controlled-collab-and-queue.md)：有团队名单的 bot 可以经受控通道多用两个原语，给名单内的 bot 或工位派活、答复下级的提问；其余子代理仍只有 4 个纯数据原语，仍不转派（第 9 节）。
- 沿用：[ADR-0031](0031-prompt-only-orchestration.md)（子代理不接入主 AgentNave MCP）、[ADR-0032](0032-cli-permission-tiers.md)（权限档位）、[ADR-0085](0085-service-managed-isolated-dirs.md)（按检出自动隔离写任务）、[ADR-0142](0142-structured-context-transport-base.md)（交付头）。

## 背景

用户和 boss 对话，由 boss 派子代理干活。现在每个工位每次都从零开始：专业规矩要 boss 每次写进简报，用户在这个领域里的偏好和以前的决定留不下来；子代理还会带着用户的全部全局规则、AgentNave 编排规则块和几十个 Skill 运行。编排规则块写的是「主会话要主动派活」，子代理之外的场景（例如在终端里直接跟这个 CLI 聊）会让它表现得像 boss。

调研过的同类做法（2026-12-02）：

- Orca（MIT）、Hermes Bot Mode、Grok Bot 与 DS-Bot（Apache-2.0）都把 bot 做成「一份预设加一条长期会话」，预设包括 CLI、模型、人设、记忆和权限。
- 能被别的 agent 当子代理调用的只有 DS-Bot（本机 HTTP 网关加 MCP）和 DeepSeek Harness（ACP、headless）；Orca 只能用自己的命令行，Grok Bot 只有 webhook。
- DS-Bot 的 CLI bot 默认用 CLI 自己的配置目录，全局规则和 Skill 照常加载；可选的隔离 profile 只支持 Claude Code（`CLAUDE_CONFIG_DIR`）和 Codex（`CODEX_HOME`），并用 `--append-system-prompt` 把团队说明加进提示词。T3 Code 给 Antigravity 设私有 `GEMINI_HOME`，但本机 Antigravity CLI 1.5.21 实测不认这个变量（第 8 节）。
- bot 之间派活：DS-Bot 用 `delegate_work` 把活交给团队里的另一个 bot，结果默认回给发起方，并检测 bot 之间来回踢皮球；Hermes 的 `delegate_task` 默认不让子代理再派，嵌套深度可配。Orca 的 bot 自己不写代码，代码活一律交给 worker。

## 决定

### 1. 定位

**bot** 是用户在 App 里建立的专项子代理：由 boss 调用，用户平时只跟 boss 说话。bot 比普通工位多三样东西：用户写的人设、会积累的记忆、一个干净的 CLI 运行环境。bot 可以按用户配的团队名单给别的 bot 或工位派活（第 9 节），不能开会。

### 2. 组成与存放

- 一个 bot 绑定 CLI、bot 账号、模型与可选档位，权限仍按该 CLI 的权限档位套用。
- 每个 bot 有一个家目录，放在数据根外的固定位置，里面是人设文件和记忆文件。目录由托盘创建，删除 bot 时由用户确认后再删。
- bot 的配置写在数据根里的独立文件，由托盘写、服务每次派发时现读。

### 3. 挂进工位体系

- 工位可以绑定一个 bot，代替直接绑定的 CLI、账号与模型。固定工位、自定义工位和 T3 工位都可以绑定；选位、决策模型、备选顺位照常工作，不另设一套挑选机制。
- boss 也可以用 `start_bot` 直接点名一个 bot（第 4 节）。

### 4. 只经 AgentNave 派发

- 派 bot 一律由 AgentNave 服务启动，写入历史。宿主原生子代理和 T3 委派都无法换到 bot 账号的配置目录，因此不用这两种方式。
- 点名派 bot 只用单独的 MCP 工具 `start_bot`：参数只有 bot、简报、工作目录、标题、续接的会话号和是否等结果，一次派一个；不能选工位、模型或权限参数。收结果、取消、回答提问沿用现有工具。用户建了至少一个 bot 时，服务才公布这个工具。
- 工位绑定了 bot：不在 T3 里时照常用 `start_agent` 选这个工位，跑的就是这个 bot；`start_agent` 不加 bot 参数。
- T3 主线程仍隐藏 `start_agent`，只多公布 `start_bot`；`recommend_seat` 选中绑定 bot 的工位时，回执让 boss 用 `start_bot` 派这个 bot。T3 子线程照常在调用入口拒绝，`start_bot` 一并拒绝。

### 5. 人设与记忆由服务附上

- 服务在共用派发说明之外，附上这个 bot 的人设与记忆，标为「用户为该 bot 写的材料」。只附用户写的内容，不加别的说明；有团队名单时另按第 9 节附上派活用法与名单。Adapter 仍不增补 prompt。
- 工作目录由 boss 照常决定，可以是仓库或隔离目录，bot 不需要进入自己的家目录就能拿到人设和记忆。
- 记忆只由服务追加：bot 在回复的交付头里写下要记住的事，服务在任务成功结束后，把这些内容在文件锁保护下追加进记忆文件。bot 不直接写自己的家目录，因此不必放宽它的写权限，同一个 bot 被同时派出多份任务时也不会互相覆盖。

### 6. bot 账号：干净的 CLI 配置目录

- bot 账号是一种托管目录，按 CLI 与账号各建一份，同一个 bot 账号可以给多个 bot 共用。目录里不放用户的个人配置，也不放 AgentNave 的接入、编排规则块和 Skill，所以 bot 拿不到派活工具。
- 服务派发 bot 时，按第 8 节实测结果把 CLI 指向 bot 账号：Claude 设 `CLAUDE_CONFIG_DIR`；Codex 设 `CODEX_HOME`；Antigravity 不认 `GEMINI_HOME`，只能把 `HOME` 设为 bot 账号目录。这些变量来自用户建的 bot 配置，回执注明，不属于 Adapter 静默设置。
- bot 的 Skill 来自两处：bot 账号里的全局 Skill（共用这个账号的 bot 都能用），以及工作目录所在项目的项目级 Skill。Codex 另外照常读取用户级共享目录 `~/.agents/skills`，这里装了什么，Codex bot 也会看到。
- Antigravity bot 换了 `HOME`，看不到用户家目录里的其他配置，包括 Git 身份、SSH 密钥和 `gh` 登录。bot 需要这些时，由用户在 bot 账号目录里自行配置，AgentNave 不自动复制。
- 每个 bot 账号要单独登录一次，在 App 的独立登录终端里完成，与 ADR-0108 相同。
- bot 能用的服务以 CLI 自己的为准，AgentNave 不提供连接器层：跟账号走的连接器（claude.ai 连接器、ChatGPT 应用）随登录生效；本机 MCP 与 Skill 装进 bot 账号目录，由共用这个账号的 bot 一起使用。选不同的 bot 账号，就是选不同的一套服务。
- 第一期支持 Claude、Codex 与 Antigravity（第 8 节已实测）；其余 CLI 核实能换目录后一家加一家。

### 7. 在 App 里调教 bot

托盘可以在 bot 的家目录里、用 bot 账号打开内嵌终端，用户直接用 CLI 自己的界面和 bot 对话，修改人设、补充记忆。CLI 原生读取家目录里的同一份人设文件。这只是调教入口，不是主要用法；终端仍按 ADR-0103、ADR-0139 只当终端。

### 8. 实测结果（2026-12-02）

在临时目录中用真实 CLI 验证（Claude Code 2.1.334、Codex CLI 0.173.0、Antigravity CLI 1.5.21），用户现有配置未改动，测试登录事后已退出：

1. **Claude 账号连接器**：bot 账号登录后，claude.ai 连接器全部可用；用户本机配置的 MCP 不出现。
2. **Codex 登录**：换 `CODEX_HOME` 后显示未登录，要重新登录；凭据跟着 `CODEX_HOME` 走，再换 `HOME` 不影响登录。登录后 ChatGPT 应用（GitHub、Gmail、Google 日历与云盘等）随账号出现。
3. **Antigravity**：不认 `GEMINI_HOME`，二进制中没有这个变量，配置固定在 `~/.gemini`。只设 `GEMINI_HOME` 时，用户的全局规则、全部 Skill 与 MCP（含 AgentNave）照常加载。换 `HOME` 后要重新登录，配置和登录凭据都写在新 `HOME` 下。
4. **配置目录以外的共享位置**：Claude 只从配置目录读全局规则与 Skill，不读 `~/.agents/skills`；Codex 只换 `CODEX_HOME` 时会读 `~/.agents/skills`，同时换 `HOME` 后不再读取；Antigravity 换 `HOME` 后只剩内置 Skill。三家均未加载用户原有的全局规则。
5. **Claude 关闭账号连接器**：环境变量 `ENABLE_CLAUDEAI_MCP_SERVERS=false` 关闭全部；项目级设置 `deniedMcpServers` 可以关掉指定的一个，但只在工作目录是该项目时生效，派去别的仓库时要另行传入，尚未验证。
6. **原生读取人设与项目级配置**：三家在 bot 家目录里都能读到人设文件（Claude 读 `CLAUDE.md`，Codex 与 Antigravity 读 `AGENTS.md`）。Claude 会读取项目级 `.mcp.json`，但要先批准；Codex 在 bot 账号里把家目录标为信任后，项目级 `.codex/config.toml` 里的 MCP 能生效；Antigravity 没有找到工作区级的 MCP 配置，只能按 bot 账号配置。另外，Claude 不加载位于会话临时目录（scratchpad）中的 `CLAUDE.md`，bot 家目录不能放在那类位置。

### 9. bot 之间派活

例子：boss 把生成视频的任务交给视频 bot；视频 bot 把找资料的活派给探索 bot；探索 bot 再派子代理分头搜索，汇总后交回视频 bot。

**团队名单就是授权。** 每个 bot 的设置里有一份团队名单，可以放其他 bot，也可以放 AgentNave 启动的工位（固定工位、自定义工位）。bot 只能派给名单内的对象，派活时点名，不经决策模型；被点名的工位主选不可用时，备选顺位照常生效。名单为空的 bot 与第 1 版相同，只干活不派活。bot 不在 T3 里运行，所以名单里不能放 T3 工位。每次派活不需要 boss 审批。

**通道。** bot 仍不接入主 AgentNave MCP。有团队名单的 bot 在 ADR-0143 的受控通道里多两个原语：派活、答复下级提问。名单为空的 bot 和普通子代理没有这两个原语。服务按 ADR-0143 附用法说明的做法，给这类 bot 附上派活用法和名单，名单里每一项只写名称和用户写的一句话简介。

**派活立即返回，上级靠服务叫醒。** 派活原语只返回任务号，不等结果；不提供等待原语。上级派完活后结束本轮。这一轮派出的活全部到达终态后，服务续接上级的原生会话，把结果作为新一轮消息送回，内容标为数据而非指令；下级失败或被取消时，也照实送回。上级本轮还没结束时，结果等本轮结束后再送。续接复用 ADR-0143 轮间队列的会话续接。上级在叫醒续接期间保持同一个任务号，boss 看到它一直是运行中，`wait`、等齐和取消都照常按这个任务号进行。第一期支持的三家 CLI 都能按 `session_id` 续接。

**沟通只沿派活关系。** 下级用 `ask` 提问时，问题送给派它的上级 bot，不送给 boss；上级正在等待时，服务立即续接它并送上问题；上级用答复原语回答。bot 之间不做自由聊天。

**防套娃与任务树。**

- 深度：boss 派出的 bot 是第 1 层，最多到第 3 层；第 3 层不能再经 AgentNave 派活。
- 不成环：不能派给上游链条里已经出现的 bot。
- 并发：整棵树照常受服务的同时运行上限与单账号并发上限约束，不另设上限。
- 取消上级时，它下面的整棵树一起取消；服务重启时整棵树一起丢失，与其他 Invocation 相同。有上级在等下级结果、或有结果还没送回时，服务报告不能安全重启（`restart_safe` 为假），中继不在这时热切换服务。
- 历史记下每个任务由谁派出；boss 只收到最上层 bot 的结果，整棵树在托盘里查看。

**读写。** 下级默认只读。下级要写文件时沿用 ADR-0085 的按检出自动隔离：同一检出里这棵树已有写任务在跑，新的写任务自动进隔离目录，无法隔离时不启动；合并由上级负责。

**不是编排引擎。** 服务只沿派活关系转送结果、提问和取消，并检查层数与环；不拆任务、不排顺序、不重试、不替 bot 选人。派给谁、什么时候派、结果怎么用，都由 bot 自己决定，与「服务不内置规划、重试与 DAG」的边界一致。

**CLI 原生子代理不管。** bot 在 bot 账号里使用 CLI 自带的子代理（例如 Claude 的 Explore），AgentNave 不加开关，也不计入深度。原生子代理和 bot 共用同一进程环境，调用派活原语时算作这个 bot 自己调用。

## 不做

- 不做自绘聊天界面，也不让 bot 接入 IM、邮件等外部触发；这类需求另立 ADR。
- 不开 HTTP 端口给外部调用，宿主只经现有 stdio MCP 派发 bot。
- bot 不能开会；bot 之间不做自由聊天；不给 bot 等待原语，也不提供同步等待。
- 不做每个 bot 单独一份配置目录；需要不同的 Skill 或服务时，换一个 bot 账号。
- 不设 bot 之间共享的记忆（见取舍）。

## 取舍

- **干净目录，而不是带着用户配置跑。** 带着配置跑不用多登录、所有 CLI 都能用，但编排规则块会让 bot 像 boss 一样派活，全局语气偏好会压过人设，个人记忆会被所有 bot 读写，几十个 Skill 的说明每轮都要加载。干净目录的代价是每个 bot 账号要登录一次，第一期只支持三家 CLI，本机 MCP 要在 bot 账号里重新配一次；Antigravity 还要换掉 `HOME`，bot 看不到用户的 Git 身份、SSH 密钥等家目录配置。
- **服务附人设，而不是靠 CLI 原生读家目录。** bot 被派去改仓库时，工作目录不在家目录，原生读取就失效。由服务附上，内容只来自用户自己写的 bot 材料，和服务现有的派发说明同属一类，ADR-0028 守住的「不替用户加内容」不受影响。
- **记忆由服务追加，而不是 bot 自己写。** bot 自己写要给它开家目录的写权限，并行任务还会互相覆盖；改由服务追加，只用一个写入方。代价是 bot 只能追加，整理和删改要用户在调教终端里做。
- **共用 bot 账号，而不是每个 bot 一份目录。** 每个 bot 一份目录能让 Skill 和服务精确到单个 bot，但每建一个 bot 都要重新登录；共用账号时，按 bot 账号分组已经能满足大多数场景。
- **派活后由服务叫醒，而不是上级同步等待。** boss 的会话归宿主管，AgentNave 叫不醒它，所以 boss 的等待依赖宿主的后台机制（ADR-0114、ADR-0131）。bot 的会话由服务启动、服务持有 `session_id`，可以直接续接。同步等待会撞上 shell 命令和 MCP 调用的超时，长任务撑不住；改成回调之后，代价是每次叫醒都要冷启动一次 CLI，下级跑得比提示缓存寿命长时，续接还要全价重读上下文。这部分成本暂时接受。
- **团队名单授权，而不是 boss 逐次审批。** 逐次审批会让 boss 卡在中间，回调链就断了；名单由用户在 App 里配置，作用相当于用户事先授权。代价是名单内的派活不经 boss 判断，额度消耗要在托盘的任务树里看。
- **不管原生子代理，而不是加开关。** 原生子代理跑在 bot 账号的干净环境里，风险低；各家关闭它的方式也不统一，加开关等于为每家各做一套。DS-Bot 同样不限制。
- **单独的 `start_bot`，而不是给 `start_agent` 加 bot 参数。** 加参数只要一个入口，但 T3 主线程为了派 bot 就得放出整个 `start_agent`，连同工位、模型和权限参数；`start_agent` 的参数说明也有体积上限。单独的工具只在有 bot 时出现，T3 里只多这一个小工具，「T3 主线程只能用 `start_bot`」也好判断。代价是多一个工具名：点名 bot 用 `start_bot`，选工位用 `start_agent`。
- **不设共享记忆，而不是让 bot 共用一份。** 共享记忆能让所有 bot 知道同一批事，但任何一个 bot 记错都会带偏全部 bot，每次派发都要多带一份内容；bot 用干净目录本来就是为了只带跟专长相关的东西。所有 bot 都该知道的事，写进 bot 账号的全局规则文件（共用这个账号的 bot 都会读）或项目里的 `AGENTS.md`，也可以由 boss 写进简报。以后如果同样的内容在多个 bot 的人设里反复出现，再加一份只由用户写、派发时附给所有 bot 的团队材料。
