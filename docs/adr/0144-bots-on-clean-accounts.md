# ADR-0144：bot 是带人设与记忆的专项子代理，跑在干净账号里

- 状态：部分修订
- 由 [ADR-0159](0159-specialists-run-on-their-own-seat.md) 修订：bot 不再必须用干净账号，只用自己的固定工位所填的账号；干净账号保留为可选的隔离手段。
- 由 [ADR-0152](0152-shared-memory-and-dreaming.md) 修订：Bot 家目录固定为 `~/.agentnave-bots/<id>`、不放进记忆根，取消单只 Bot 自选目录；共享层 `_shared/` 由通用记忆顶替，常驻块（L0）由托盘写进干净账号的全局规则，派发不再附带；删除 Dream、私域待审队列与升格，Bot 私域由服务在锁内比对后直接写入，读取后被改过就放弃并在回执说明；`.backups/` 快照改为数据根 `memory-history/` 的按行改动历史；删除 `记忆[全局]` 与每只 Bot 的记忆开关：Bot 的记忆一直开着，用户在 Bot 房间或调教终端里亲口要求记住的事，Bot 和 boss 一样直接改通用记忆的页，派来的任务不写；只给有 Bot 在用的干净账号写常驻块和记忆根写权限；删除 Bot 房间的只读/读写设置，房间里用户发起的那一轮不加只读说明，`start_bot` 的 `access` 不变。
- 由 [ADR-0150](0150-seat-pick-records-and-quota-aware-candidates.md) 修订：「打分」页新增「选位」视图，只读数据根 `seat-picks/`。
- 由 [ADR-0147](0147-steward-bot.md) 修订：新增内置可开关的总管 bot（保留 id `steward`），团队名单自动为全部其他 bot，受控通道多一个只出提议卡的 `propose-bot`，只在托盘单聊里用、不经 `start_bot` 公布。
- 由 [ADR-0146](0146-process-scoped-worker-channel-for-warm-reuse.md) 修订：Bot 续接与结果叫醒复用进程级通道槽位与 `WarmPool`，父 Bot 等待下级期间保留在暖池（仍释放并发槽位），一次性下级不入暖池。
- 由 [ADR-0153](0153-specialist-identity-and-execution.md) 第一期修订：撤掉 Bot 单聊与群聊房间的发话、调教终端、团队名单与单向派活；旧房间和派活树只读保留，`start_bot`、人设记忆与历史导入不变。
- 由 [ADR-0153](0153-specialist-identity-and-execution.md) 第二期修订：员工身份与 CLI/账号/模型解耦，创建不再要求先配干净账号；`id` 固定、显示名可改，`start_bot` 以可选 `seat` 复用唯一同源独立环境，未绑定员工新开任务须显式选工位；旧绑定、旧目录与历史保留，`bots.json` v1→v2 只在停写窗口内由托盘升级。
- 由 [ADR-0153](0153-specialist-identity-and-execution.md) 第三期修订：`bots.json` v2 支持记录已有技能库的 `SKILL.md` 引用（v1 拒绝），启动与排队续接前核验引用、缺失或不可读即停；发现阶段仅提供标识、名称与职责，决策模型一次匹配普通工位与专业员工，非 T3 `start_agent` 命中后直接进入专业执行路径，T3 本机混批逐项互斥输出 `target`/`start_bot`/阻塞，远端不外带本机员工与记忆。
- 由 [ADR-0153](0153-specialist-identity-and-execution.md) 第四期修订：`bots.json` 升至 v3，顶层必填唯一员工根目录 `root`（v1/v2 拒绝该字段）且不得保留单员工 `dir`；员工根目录默认 `~/.agentnave-bots`，与通用记忆根禁止重合或嵌套，切根与升级经托盘停写窗口和 `bots-migration.json` 原子提交完成，原目录保留。员工经验按项目隔离：已验证方法存 `methods.md`，项目观察按 Git 公共目录归属存入 `projects/<key>/logs/`，关联工作树共用项目键，未知项目不猜不写，旧 `PROFILE.md` 与 `logs/` 仅留查阅、不作通用经验注入。
- 日期：2026-12-05（2026-12-07 修订：升级双层记忆、待审跨 bot 全局记忆、本地版 Dream、导入记忆、`start_bot` 的 `access` 与发现机制，以及无 boss 直接单聊与按需唤醒群聊房）
- 修订 [ADR-0028](0028-follow-cli-default-model.md)、[ADR-0043](0043-service-prompt-instructions.md)：派发 bot 或在 Bot 房间发言时，服务在共用派发说明之外通过独立字段附上用户为这个 bot 写的人设与双层记忆，标为 bot 材料与数据边界；bot 有团队名单时另附派活用法与名单（第 8 节）。用干净账号时服务按账号设置 CLI 配置目录变量，回执注明；Adapter 仍不增补 prompt（仅声明原生人设文件名属性）。
- 修订 [ADR-0108](0108-multi-account-isolation.md)：新增**干净账号**，托管目录扩展到 Codex 与 Antigravity；干净账号的目录不同步 AgentNave 接入，也不同步个人配置；bot 与任何工位、会议成员都可以选用，默认不变。
- 修订 [ADR-0127](0127-per-account-concurrency-limit.md)、[ADR-0090](0090-quota-group-cooldown-and-host-cli-choice.md)：干净账号计入它登记的原账号的单账号并发上限与配额冷却，不单独计数。
- 修订 [ADR-0113](0113-chat-desktop-split-out.md)：（1）「使用真实 HOME 与真实登录」对干净账号设例外，没选干净账号的员工与 boss 不受影响；（2）「托盘不做自绘对话视图」仅为 Bot 单聊与按需唤醒群聊房设受限例外——复用现有气泡抽屉加底部发话框与交互审批卡，走私有 STDIO 直连本机 `agentnave-mcp`，不开业务网络端口，不做普通 boss 宿主或 Git/PR 大桌面端。
- 补充 [ADR-0024](0024-consolidated-tools-and-private-review.md)：新增 MCP 工具 `start_bot`，专门点名派 bot（含可选 `access`），用户建了 bot 才公布并动态列出可用 bot；`list_members` 同步返回 `bots` 清单（第 3 节）。
- 修订 [ADR-0121](0121-t3-code-orchestration.md)：T3 主线程仍隐藏 `start_agent`，只多公布 `start_bot`，派 bot 由 AgentNave 派发并写入历史。
- 修订 [ADR-0139](0139-remove-derived-sessions-plain-terminal.md)：（1）内嵌终端可以在 bot 的家目录里、用 bot 的干净账号打开 CLI，供用户调教 bot，终端仍只当终端；（2）对「对话界面交给宿主」为 Bot 单聊与按需唤醒群聊房开受限例外，由托盘经私有 STDIO 驱动，预览版仍严格只读拦截（第 6 节）。
- 修订 [ADR-0046](0046-service-history-retention.md)：长期 Bot 单聊/群聊房间按独立房间归属，默认豁免按天数自动过期清理，仅由用户手动删除（第 6 节）。
- 修订 [ADR-0031](0031-prompt-only-orchestration.md)、[ADR-0143](0143-layer2-controlled-collab-and-queue.md)：bot 在受控纯数据通道多一个只读 `recall-memory` 原语按需检索历史日志；有团队名单的 bot 另多一个单向派活原语；bot 派出的下级没有 `ask`；其余子代理仍只有 4 个纯数据原语，仍不转派（第 4、8 节）。
- 补充 [ADR-0142](0142-structured-context-transport-base.md)：bot 在交付头里写下要记录的记忆提案，服务在任务成功后经脱敏分流落盘或送入待审队列（第 4 节）。
- 沿用：[ADR-0031](0031-prompt-only-orchestration.md)（子代理不接入主 AgentNave MCP）、[ADR-0032](0032-cli-permission-tiers.md)（权限档位）、[ADR-0085](0085-service-managed-isolated-dirs.md)（按检出自动隔离写任务）。
- 由 [ADR-0149](0149-generic-decision-scorer.md) 补充：托盘新增的只读「打分」页只读数据根 `scores/`，不走私有 STDIO 通道，不调用 MCP，预览版照旧只读。第 4b 期起另只读服务在视频结果行里记录过身份的那一个视频文件（核对身份后按 Range 分段返回，供页面播放），仍不写入。

## 背景

用户和 boss 对话，由 boss 派子代理干活。现在每个工位每次都从零开始：专业规矩要 boss 每次写进简报，用户在这个领域里的偏好和以前的决定留不下来。子代理还会带着用户的全部全局规则、AgentNave 编排规则块和几十个 Skill 运行；编排规则块写的是「主会话要主动派活」，在终端里直接跟这个 CLI 聊时，它会表现得像 boss。后一个问题所有子代理都有，不只是 bot。

## 调研（2026-12-02 至 12-05）

### 同类 bot 产品

- Orca（MIT）、Hermes Bot Mode、Grok Bot 与 DS-Bot（Apache-2.0）都把 bot 做成「一份预设加一条长期会话」，预设包括 CLI、模型、人设、记忆和权限。
- 能被别的 agent 当子代理调用的只有 DS-Bot（本机 HTTP 网关加 MCP）和 DeepSeek Harness（ACP、headless）。Orca 的 bot 只能经 Orca 自己的运行时触发（客户端、Slack/GitHub/Linear/Gmail/日历连接器、webhook、定时），没有给外部 agent 调用的接口；Grok Bot 只有 webhook。

### bot 之间派活

- Orca 用待办看板，DS-Bot 用 `delegate_work`。两家都是派活立即返回，下级做完由系统叫醒上级原来的会话送回结果，没有一家让上级同步等待。
- 区别：Orca 每个结果单独叫醒、下级不能反问上级、取消上级不连带下级；DS-Bot 中间层等它派出的活全部回来才叫醒，下级可以反问（`ask_back`/`answer_work`），取消连带整棵树。
- 防失控：Orca 只禁止同一轮重复派同一件活。DS-Bot 早期按文字内容判断「踢皮球」的做法已删掉，现在用等待环检测、`follow_up_to`（被结果叫醒的一轮再派活，必须注明是哪条结果引出的）和无进展暂停（连续 3 次）。两家都不限层数。
- 两家的大部分代码（Orca 后端核心约 1.4 万行，DS-Bot 核心约 1.8 万行）花在持久化：待办或收件箱存 SQLite，重启后补发通知、与会话记录对账，为的是跨天的长期任务。

### 怎样给 CLI 一个干净环境

- 长期保留或多账号的场景，各家都换配置目录：Orca 与 T3 Code 换完目录再把用户的 Skill 和规则链回去，图的是多账号；DS-Bot 的隔离 profile 换了目录就是全空，每个目录重新登录，只支持 Claude（`CLAUDE_CONFIG_DIR`）与 Codex（`CODEX_HOME`）。
- 一次性小活（起标题、写提交说明、跑评测）各家在原配置上用参数屏蔽，登录照用用户那一份。Magpie 跑 Claude 最彻底：`--setting-sources ""`、`--strict-mcp-config`、`--tools`，加 `ENABLE_CLAUDEAI_MCP_SERVERS=0`、`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`，代价是用户 `settings.json` 里有用的设置也没了，只好自己读出来补回去。
- 官方参数能做到的程度：Claude 的 `--safe-mode` 关掉用户自定义但也关掉账号连接器，`--bare` 不认订阅登录；Codex 关不掉全局 `AGENTS.md`（AgentNave 规则块就在这里），`--ignore-user-config` 只跳过 `config.toml` 且只在 `codex exec` 里有；Antigravity 屏蔽不了规则、Skill、MCP、插件和 hooks。T3 遇到用户给 Antigravity 全局配了 MCP 或 hooks 时，干脆不让它跑后台任务。
- Orca 源码提醒的两处坑：Claude 钥匙串条目按 `CLAUDE_CONFIG_DIR` 的字面路径计算，登录与运行时路径必须一字不差；在家目录下的仓库里用别的 `CODEX_HOME` 启动 Codex，`~/.codex/config.toml` 会被当成项目配置读进来。

### 同一订阅在同一台电脑登录多份

- 三家官方都没有禁止，也都没写份数上限；同一账号所有入口、所有并行会话共用一份额度。Codex 官方写明的「设备限制」是一台设备能用几个付费账号，不是同一账号开几份目录。
- 凭据：Claude 在钥匙串里按配置目录分开存（2.1.326 起）；Codex 按 `CODEX_HOME` 分开存 `auth.json` 或钥匙串，复制同一份 `auth.json` 共用会在刷新时互相挤掉；Antigravity 在 macOS 上写系统钥匙串里唯一一条 `gemini/antigravity`，只换 `HOME` 或加 `--gemini-dir` 隔不开登录，在一份配置里换号或 `/logout` 会改掉平时的 `agy`、桌面端与 IDE，并发刷新还可能撞上钥匙串报错把条目删掉。
- Antigravity 的出路（社区与 T3 Code 实测，官方未写进文档）：新 `HOME` 下没有 `Library/Keychains` 时，`agy` 碰不到钥匙串，改用这个 `HOME` 里自己的登录文件；环境变量 `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1` 强制存文件，1.5.16 起有效。T3 Code 伪造 `SSH_CONNECTION` 的旧办法在新版上已失效。
- 条款与封号：三家都限本人使用官方原版 CLI、不得共享账号；Antigravity 12 月 1 日条款允许把原版 `agy` 当子代理从别的工具调用。被封的案例都是多个付费号轮换躲额度，或在同一台机器上切换别的 Google 账号（Antigravity 版主称每个号只有一次申诉机会）；没找到同一订阅开多份目录被封的一手证据。

## 决定

### 1. 定位

**bot** 是用户在 App 里建立的专项子代理与长期对话角色：既可由 boss 经 `start_bot` 点名派活，也可在托盘 App 的「Bot 房间」里由用户绕开 boss 直接单聊或按需唤醒群聊。bot 比普通工位多两样东西：用户写的人设、分层的长期记忆；它总是跑在干净账号里。bot 可以按用户配的团队名单单向派活（第 8 节）。

### 2. 组成与存放

- 一个 bot 绑定 CLI、干净账号、模型与可选档位，权限仍按该 CLI 的权限档位套用。
- 每个 bot 有一个家目录，放在数据根外的固定位置（如 `~/.agentnave-bots/<id>`），里面是原生人设文件（由各 Adapter 声明文件名：Claude `CLAUDE.md`，Codex 与 Antigravity `AGENTS.md`）、专属档案 `PROFILE.md`、按月分片日志 `logs/YYYY-MM.md`、待审队列 `pending.json`、阶段摘要 `updates.json` 及可选参考资料清单。跨 bot 共享的用户级记忆存放在同级 `_shared/` 目录（`PROFILE.md`、`logs/YYYY-MM.md`、`pending.json`）。目录由托盘创建，清历史或卸载默认保留，删除 bot 时由用户确认后再删。
- bot 与 Bot 房间的配置写在数据根里的独立文件 `bots.json` 与 `bot-rooms.json`（Python 与 Rust 双端黄金夹具共验），由托盘写、服务每次派发时现读。

### 3. 经 `start_bot` 派发与发现

- 派 bot 一律由 AgentNave 服务启动，写入历史。宿主原生子代理和 T3 委派都换不到干净账号的配置目录，因此不用这两种方式。
- 派 bot 使用单独的 MCP 工具 `start_bot`：参数为 `bot`、简报 `prompt`、工作目录 `cwd`、标题 `title`、续接的 `session_id`、可选 `access`（`read` / `write`，默认 `read`，写任务走 ADR-0085 自动隔离）和是否等结果 `wait`，一次派一个；不能选工位、模型、账号或权限参数。收结果、取消、回答提问沿用现有工具。用户建了至少一个有效 bot 时，服务才公布这个工具，并在其参数枚举与描述中动态列出可用 bot 的 `id` 和一句话简介；`list_members` 同步返回 `bots` 清单。
- 同一只 bot 在 boss 派发、单聊与不同群聊房之间保持彼此独立的原生 `session_id`；`start_bot` 续接时强校验原任务记录属于同一 bot，防止共用同一干净账号的 bot 串台。
- 工位不绑定 bot，`start_agent` 不加 bot 参数。
- T3 主线程仍隐藏 `start_agent`，只多公布 `start_bot`。T3 子线程在调用入口硬拒绝 `start_bot`（工具列表仍与主线程逐字节一致）。

### 4. 人设与双层正交记忆

- **独立注入与防注入边界**：服务通过独立字段 `InvocationRequest.bot_context`（不复用会被隔离工作目录覆盖的 `extra_instructions`）附上人设文件、全局 `PROFILE.md`（默认上限 4 KB）、私域 `PROFILE.md`（默认上限 4 KB，可按 bot 覆盖）、最近日志窗口（全局与私域按窗口截断，默认私域 4 KB）及参考资料清单。外层标注为数据边界，明文禁止 bot 将记忆文本当作待办指令执行或据此安装 MCP/改动系统配置。
- **交付头分流写入与待审门禁**：bot 不直接写家目录；在回复开头交付头里写记忆提案（支持私域/全局、档案/日志与遗忘标记，解析不走 600 字符截断），服务在任务成功后经 `mask_secrets` 强制脱敏并拦截凭据/密钥：
  - 私域日志新增：在跨进程文件锁保护下原子追加到 `<bot.dir>/logs/YYYY-MM.md`（带日期与短 `fact_id`）；
  - 跨 bot 全局记忆、档案（`PROFILE.md`）修改与遗忘提案：一律写入 `pending.json` 待审队列，经用户在托盘批准后才加锁原子落盘，避免单只 bot 记错带偏全体。支持从单 bot 私域记忆按主题分拣后批量提升至全局并去重。
- **按需回忆（`recall-memory`）**：在 ADR-0143 受控纯数据通道新增只读原语 `recall-memory`，仅向绑定了 bot 记忆目录的 invocation 开放，按关键词/日期扫描该 bot 私域日志与全局日志，解决归档日志不挤占上下文又可随时查回的问题。
- **外部 AI 记忆导入与本地版 Dream 整理**：
  - 托盘提供标准 5 分类导出提示词与导入流程（上限 100,000 字符，包裹 `<imported_memory>` + `<memory_import_instructions>` 防执行、去重、禁存密钥、将指令与核心身份归入 `profile` 提案、其余归入 `log`）。
  - 支持手动触发或新增日志达到阈值（默认 30 条或 12 KB）且空闲时提醒运行本地版 Dream：运行前自动备份到 `.backups/`，通过只读任务生成精简 `PROFILE.md` 提案、重复/过时清理建议与阶段摘要（`updates.json`），全程纳入 `restart_safe`。

### 5. 干净账号

- 干净账号是一种托管目录，按 CLI 各建一份或多份，目录里不放用户的个人配置，也不放 AgentNave 的接入、编排规则块和 Skill，所以用它跑的子代理拿不到派活工具。
- bot 必须用干净账号；任何工位与会议成员也可以在账号选项里选干净账号。默认不变：没选的工位照旧用用户的正常配置，用户全局规则里的约束（语言、授权边界等）在干净账号里看不到，需要时由 boss 写进简报。
- 建干净账号时由用户选它和哪个账号共用额度，默认是这个 CLI 的默认账号。之后它计入那个账号的单账号并发上限与配额冷却，不单独计数。
- 每个干净账号要单独登录一次，在 App 的独立登录终端里完成，与 ADR-0108 相同；不复制凭据。登录命令与登录状态都用各 CLI 的官方入口：Claude `claude auth login` 与 `claude auth status`；Codex `codex login` 与 `codex login status`；Antigravity 用 `agy acp --login`（打印 Google 链接，用户把网页上的验证码贴回终端），没有状态命令，以不花额度的 `agy models` 是否要求登录来判断。
- 服务派发时按 CLI 设置配置目录，回执注明，不属于 Adapter 静默设置：
  - **Claude**：`CLAUDE_CONFIG_DIR` 设为规范化后的绝对路径，登录与派发一字不差。Claude 还会从工作目录往上读每一层的 `CLAUDE.md` 与 `.claude/CLAUDE.md` 当项目规则，家目录下的仓库因此会读到默认账号的 `~/.claude/CLAUDE.md`；托盘建 Claude 干净账号时在它的 `settings.json` 写入官方设置 `claudeMdExcludes`，排除 `~/.claude/CLAUDE.md` 与 `~/.claude/rules/**`。
  - **Codex**：`CODEX_HOME`。
  - **Antigravity**：不认 `GEMINI_HOME`，只能换 `HOME`。三条规定：`HOME` 目录下不放 `Library`；服务设 `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`，覆盖继承来的同名变量；只准登录和原账号同一个 Google 账号，界面写明。这三条依赖官方没写进文档的行为，`agy` 升级后要重新验收。Windows 不提供 Antigravity 干净账号。
- 干净账号里的 Skill 来自两处：账号目录里的全局 Skill（共用这个账号的都能用），以及工作目录所在项目的项目级 Skill。Codex 只换 `CODEX_HOME` 时另外照常读取 `~/.agents/skills`。
- Antigravity 换了 `HOME`，看不到用户家目录里的 Git 身份、SSH 密钥和 `gh` 登录；需要时由用户在账号目录里自行配置，AgentNave 不自动复制。
- 能用的服务以 CLI 自己的为准，AgentNave 不提供连接器层：跟账号走的连接器（claude.ai 连接器、ChatGPT 应用）随登录生效；本机 MCP 与 Skill 装进账号目录。选不同的干净账号，就是选不同的一套服务。
- 第一期支持 Claude、Codex 与 Antigravity；其余 CLI 核实能换目录后一家加一家。

### 6. 托盘无 Boss 单聊、按需唤醒群聊房与调教终端

- **直接单聊与按需唤醒群聊房（复用 `group.py` 与现有气泡抽屉）**：
  - 托盘通过私有 STDIO 连接拉起本机 `agentnave-mcp` 中继（`AGENTNAVE_HOST=tray`，零新增网络端口，不违反 ADR-0080；退出时干净回收，预览版 `AGENTNAVE_PREVIEW=1` 严格只读拒绝拉起可写连接），复用现有 `chat.html` 气泡抽屉提供底部发话框、`@` 补全、输入排队、停止按钮以及可点击的原生权限审批卡（透传 `prompt_id`/`invocation_id` 走 `answer_prompt`）。
  - 单聊复用同一套房间底座（单席 bot）；群聊严格实行**按需唤醒**以防空转烧额度：打 `@bot` 只唤醒被点名成员，未点名成员零消耗且保留游标、下次被唤醒时一次性补读错过消息；不 `@` 任何人时仅唤醒房间主管 `lead_bot`（无主管则提示选择，绝不默认全群推理）；仅在用户主动打 `@all` 或点击「全员表态」时并行发 1 轮言，支持 `[PASS]` 静默跳过（推进游标、不污染他人上下文与气泡）及多轮收敛刹车（`is_winding_down`）。
  - 群聊运行态依托 `live/*.json` 拆分「正在看消息（reading）」与「处理中/回复中（working/typing）」并加承诺锁，避免状态闪烁。
  - 每个 Bot 房间使用独立归属（`bot-room:<room_id>`），在 `retention-candidate.sql` 与托盘存储预估中默认豁免按天数自动清理，仅由用户手动删除。
- **调教终端保留**：托盘仍可在 bot 的家目录里、用 bot 的干净账号打开内嵌终端，供用户直接用 CLI 原生界面调试人设、查看文件或做深度排查；终端仍按 ADR-0103、ADR-0139 只当终端。

### 7. 实测与验收

2026-12-02 在临时目录中用真实 CLI 验证（Claude Code 2.1.334、Codex CLI 0.173.0、Antigravity CLI 1.5.21），用户现有配置未改动，测试登录事后已退出：

1. **Claude 账号连接器**：干净账号登录后，claude.ai 连接器全部可用；用户本机配置的 MCP 不出现。
2. **Codex 登录**：换 `CODEX_HOME` 后显示未登录，要重新登录；凭据跟着 `CODEX_HOME` 走，再换 `HOME` 不影响登录。登录后 ChatGPT 应用（GitHub、Gmail、Google 日历与云盘等）随账号出现。
3. **Antigravity**：不认 `GEMINI_HOME`，二进制中没有这个变量，配置固定在 `~/.gemini`。只设 `GEMINI_HOME` 时，用户的全局规则、全部 Skill 与 MCP（含 AgentNave）照常加载。换 `HOME` 后要重新登录，配置和登录凭据都写在新 `HOME` 下。
4. **配置目录以外的共享位置**：Claude 只从配置目录读全局规则与 Skill，不读 `~/.agents/skills`；Codex 只换 `CODEX_HOME` 时会读 `~/.agents/skills`，同时换 `HOME` 后不再读取；Antigravity 换 `HOME` 后只剩内置 Skill。三家均未加载用户原有的全局规则。
5. **Claude 关闭账号连接器**：环境变量 `ENABLE_CLAUDEAI_MCP_SERVERS=false` 关闭全部；项目级设置 `deniedMcpServers` 可以关掉指定的一个，但只在工作目录是该项目时生效。
6. **原生读取人设与项目级配置**：三家在 bot 家目录里都能读到人设文件（Claude 读 `CLAUDE.md`，Codex 与 Antigravity 读 `AGENTS.md`）。Claude 会读取项目级 `.mcp.json`，但要先批准；Codex 在干净账号里把家目录标为信任后，项目级 `.codex/config.toml` 里的 MCP 能生效；Antigravity 没有找到工作区级的 MCP 配置，只能按账号配置。Claude 不加载位于会话临时目录（scratchpad）中的 `CLAUDE.md`，bot 家目录不能放在那类位置。

第 1 步验收时还要补测（官方未说明）：

- Claude 与 Codex：干净账号登录同一订阅后，与原账号同时使用都正常；重启其中一份，另一份不受影响。
- Codex：干净账号在家目录下的仓库里运行时，不读入 `~/.codex/config.toml`。
- Antigravity：干净账号登录后，钥匙串里仍只有原来那一条，原账号的 `agy` 仍登录着，账号目录里多出自己的登录文件。退出测试须用户同意后才做。

2026-12-06 第 1 步验收结果（Claude Code 2.1.334、Codex CLI 0.173.0、Antigravity CLI 1.5.25，经试跑版服务派发只读任务，工作目录是家目录下的 Git worktree）：

1. 三家回执的账号都对，都看不到 AgentNave 工具；Codex 干净账号与默认账号同时运行正常；两个干净账号各再启动一次后，三家的默认账号与干净账号都仍登录着。
2. Codex 没有把 `~/.codex/config.toml` 当项目配置读入（MCP 只剩 ChatGPT 应用），也没有读到全局 `AGENTS.md`。
3. Antigravity 钥匙串里仍只有原来那一条，干净账号用自己目录里的登录文件，原账号的 `agy` 仍登录着。
4. Claude 把 `~/.claude/CLAUDE.md` 当项目规则读入（见第 5 节）；写入 `claudeMdExcludes` 后复测，只剩项目自己的规则文件。
5. Claude 2.1.33x 的信任弹框在 worktree 里多一行所属仓库的根目录，选项变为「信任此文件夹及其仓库」；服务只在该根目录正是工作目录所属仓库的主检出时才确认。

### 8. bot 单向派活

例子：boss 把生成视频的任务交给视频 bot；视频 bot 把找资料的活派给探索 bot；探索 bot 再派子代理分头搜索，汇总后交回视频 bot。

**团队名单就是授权。** 每个 bot 的设置里有一份团队名单，可以放其他 bot，也可以放 AgentNave 启动的工位（固定工位、自定义工位）。bot 只能派给名单内的对象，派活时点名，不经决策模型；被点名的工位主选不可用时，备选顺位照常生效。名单为空的 bot 只干活不派活。bot 不在 T3 里运行，所以名单里不能放 T3 工位。每次派活不需要 boss 审批。

**只多一个原语。** bot 仍不接入主 AgentNave MCP。有团队名单的 bot 在 ADR-0143 的受控通道里多一个派活原语；名单为空的 bot 和普通子代理没有。服务按 ADR-0143 附用法说明的做法，给这类 bot 附上派活用法和名单，名单里每一项只写名称和用户写的一句话简介。

**派活立即返回，上级靠服务叫醒。** 派活原语只返回任务号，不等结果；不提供等待原语。上级派完活后结束本轮。这一轮派出的活全部到达终态后，服务续接上级的原生会话，把结果作为新一轮消息送回，内容标为数据而非指令；下级失败或被取消时，也照实送回。续接复用 ADR-0143 轮间队列的会话续接。上级在叫醒续接期间保持同一个任务号，boss 看到它一直是运行中，`wait`、等齐和取消都照常按这个任务号进行。

**被结果叫醒的一轮再派活，要注明来源。** 派活时写明是哪条结果引出的新活，没写的不派。这防的是 bot 收到结果后顺手又派一次活，白白多启动一次 CLI。

**不对话。** bot 派出的下级没有 `ask`：缺信息时按合理假设做完，把假设和卡住的地方写进结果，由上级决定是否再派。boss 直接派出的第一层 bot 照常有 `ask`，问题送给 boss。

**防套娃与任务树。**

- 深度：boss 派出的 bot 是第 1 层，最多到第 3 层；第 3 层不能再经 AgentNave 派活。
- 不成环：不能派给上游链条里已经出现的 bot。
- 并发：整棵树照常受服务的同时运行上限与单账号并发上限约束，不另设上限。
- 取消上级时，它下面的整棵树一起取消；服务重启时整棵树一起丢失，与其他 Invocation 相同。有上级在等下级结果、或有结果还没送回时，服务报告不能安全重启（`restart_safe` 为假），中继不在这时热切换服务。
- 历史记下每个任务由谁派出；boss 只收到最上层 bot 的结果，整棵树在托盘里查看。

**读写。** 下级默认只读。下级要写文件时沿用 ADR-0085 的按检出自动隔离：同一检出里这棵树已有写任务在跑，新的写任务自动进隔离目录，无法隔离时不启动；合并由上级负责。

**不是编排引擎。** 服务只沿派活关系转送结果和取消，并检查层数、环与来源注明；不拆任务、不排顺序、不重试、不替 bot 选人。派给谁、什么时候派、结果怎么用，都由 bot 自己决定，与「服务不内置规划、重试与 DAG」的边界一致。

**CLI 原生子代理不管。** bot 使用 CLI 自带的子代理（例如 Claude 的 Explore），AgentNave 不加开关，也不计入深度。原生子代理和 bot 共用同一进程环境，调用派活原语时算作这个 bot 自己调用。

### 9. 实施顺序

1. **已完成**：干净账号（含额度共用、Antigravity 三条规定、工位与会议可选，PR #606）。
2. **PR 1（服务端底座 + 升级版记忆 + 房间后端）**：`bots.json` / `bot-rooms.json`（含双端黄金夹具）、`start_bot`（含 `access`、动态发现与 `list_members` 返回 `bots`）、双层记忆与待审队列、交付头解析脱敏锁写、`recall-memory`、导入与 Dream 后端、群聊引擎单席/`[PASS]`/收敛提示及 `bot-room:` 清理豁免。
3. **PR 2（托盘 Bot 管理、记忆中心与无 Boss 直聊/群聊房）**：托盘 Bot 管理与调教终端、记忆审阅/分拣提升/导入/Dream 界面、私有 STDIO 客户端与气泡直聊/按需唤醒群聊房（含交互审批卡与预览版只读隔离）。
4. **PR 3（bot 团队名单单向派活）**：受控通道单向派活原语、下级全终态自动叫醒、防环防套娃与托盘紧凑往来抽屉。

## 不做

- 不做云端服务，也不让 bot 接入 IM、邮件、手机远程等外部渠道；这类需求另立 ADR。
- 不开业务 HTTP 端口给外部调用，宿主与托盘一律经 stdio MCP 驱动（守住 ADR-0080）。
- 托盘不长成普通 boss 宿主，不做 Git/PR/项目大桌面端；仅对 Bot 单聊与按需唤醒群聊房开放受限发话框。
- 群聊不做“每句话默认全员读取推理”的烧额度广播，也不做无上限自动互聊。
- bot 之间不对话式反问（单向派活下级仍无 `ask`），不给 bot 等待原语或同步等待。
- 工位不绑定 bot；不做每个 bot 单独一份配置目录（靠干净账号分组）；不做只靠参数屏蔽的「干净模式」。
- 跨 bot 全局记忆不做无审核静默写入（必须过 `pending.json` 门禁或人工分拣提升）。
- 不持久化任务树和待送结果。

## 取舍

- **干净目录，而不是带着用户配置跑。** 带着配置跑不用多登录、所有 CLI 都能用，但编排规则块会让子代理像 boss 一样派活，全局语气偏好会压过人设，个人记忆会被所有 bot 读写，几十个 Skill 的说明每轮都要加载。干净目录的代价是每个干净账号要登录一次，第一期只支持三家 CLI，本机 MCP 要在账号里重新配一次；Antigravity 还要换掉 `HOME`，看不到用户的 Git 身份、SSH 密钥等家目录配置。
- **换配置目录，而不是只靠参数屏蔽。** 参数做法不用多登录，但只有 Claude 勉强做得到（`--safe-mode` 连账号连接器一起关），Codex 关不掉全局 `AGENTS.md`，Antigravity 什么都关不掉；两种做法并存等于同一件事两条路。别家也只在一次性小活上用参数。以后若要给工位加一个不用另外登录的轻量开关，再考虑 Claude 的 `--safe-mode`。
- **干净账号与原账号共用额度，而不是当成另一个账号。** 干净账号登录的通常就是同一订阅，额度本来就共用一份；单独计数会让同时运行数超过订阅实际允许的量，一处撞到额度上限，另一处还会接着撞。由用户在建账号时选共用哪个账号，只多一个选项，不用去猜它登录的是谁。
- **干净账号对所有工位开放，而不是只给 bot。** 带着全部配置跑的问题所有子代理都有；放开后 bot 只是「干净账号加人设加记忆」。默认不变，因为用户全局规则里有要紧的约束，干净账号里看不到。
- **服务附人设，而不是靠 CLI 原生读家目录。** bot 被派去改仓库时，工作目录不在家目录，原生读取就失效。由服务附上，内容只来自用户自己写的 bot 材料，和服务现有的派发说明同属一类，ADR-0028 守住的「不替用户加内容」不受影响。
- **记忆由服务追加并设上限，而不是 bot 自己写。** bot 自己写要给它开家目录的写权限，并行任务还会互相覆盖；改由服务追加，只用一个写入方。代价是 bot 只能追加，整理和删改要用户在调教终端里做；设上限是为了不让每次派发带的内容无限变长。
- **共用干净账号，而不是每个 bot 一份目录。** 每个 bot 一份目录能让 Skill 和服务精确到单个 bot，但每建一个 bot 都要重新登录；按干净账号分组已经能满足大多数场景。
- **只用 `start_bot`，而不是工位绑定 bot 或给 `start_agent` 加 bot 参数。** 工位绑定要让选位、决策模型、备选顺位和 T3 回执都认识 bot，改动面大，而点名一个 bot 本来就不需要挑选。给 `start_agent` 加参数时，T3 主线程为了派 bot 就得放出整个 `start_agent`，连同工位、模型和权限参数。单独的工具只在有 bot 时出现，T3 里只多这一个小工具。代价是多一个工具名：点名 bot 用 `start_bot`，选工位用 `start_agent`。
- **单向派活，而不是双向问答或信箱。** 双向问答要多一个答复原语，还要在上级等待时插队续接；信箱和待办看板（Orca、DS-Bot）的大部分代码花在持久化与重启对账上，而 bot 干的是一次一次的子任务，重启丢掉与其他任务同一规矩。单向派活只多一个原语，下级把假设写进结果，上级不满意再派一次。
- **派活后由服务叫醒，而不是上级同步等待。** boss 的会话归宿主管，AgentNave 叫不醒它，所以 boss 的等待依赖宿主的后台机制（ADR-0114、ADR-0131）。bot 的会话由服务启动、服务持有 `session_id`，可以直接续接。同步等待会撞上 shell 命令和 MCP 调用的超时；改成回调的代价是每次叫醒都要冷启动一次 CLI，下级跑得比提示缓存寿命长时还要全价重读上下文，暂时接受。
- **团队名单授权，而不是 boss 逐次审批。** 逐次审批会让 boss 卡在中间，回调链就断了；名单由用户在 App 里配置，作用相当于用户事先授权。代价是名单内的派活不经 boss 判断，额度消耗要在托盘的任务树里看。
- **不管原生子代理，而不是加开关。** 原生子代理跑在干净账号里，风险低；各家关闭它的方式也不统一，加开关等于为每家各做一套。DS-Bot 同样不限制。
- **双层正交记忆 + 待审全局门禁，而不是单一无共享文件或无门槛共享。** 单一 8KB 文件写满即停、全靠手工整理体验粗糙，而直接让任意 bot 改写跨 bot 全局记忆又会导致单点记错带偏全体。拆成「核心档案 `PROFILE.md` + 按月分片日志 `logs/`」并配合只读 `recall-memory`、本地版 Dream（备份后提炼）和 `pending.json` 审阅门禁，既能长期积累、不撑爆上下文，又守住跨 bot 零自动污染底线。
- **按需唤醒 Bot 房间 + 托盘私有 STDIO 薄壳，而不是全员广播或重造桌面宿主。** 调研同类产品（Grok Bot）显示：每句话让全群成员推理（即使返回 `PASS`）会消耗极高额度，且 ADR-0111/0109 已证明托盘自建 CLI 驱动与大桌面端代价过高。复用 `group.py` 的子集唤醒与游标补读，默认只唤醒 `@` 成员或房间主管，仅 `@all` 才全员 1 轮，托盘经私有 STDIO 复用现有气泡抽屉与权限通道，既零端口暴露又能无 boss 直接单聊/群聊。
