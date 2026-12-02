# ADR-0144：bot 是挂在工位上的专项子代理，跑在干净的 CLI 里

- 状态：已接受
- 日期：2026-12-02
- 修订 [ADR-0028](0028-follow-cli-default-model.md)、[ADR-0043](0043-service-prompt-instructions.md)：派发 bot 时，服务在共用派发说明之外附上用户为这个 bot 写的人设与记忆，标为 bot 材料；服务不另加任何别的内容，Adapter 仍不增补 prompt。
- 修订 [ADR-0108](0108-multi-account-isolation.md)：新增 **bot 账号**，托管目录扩展到 Codex 与 Antigravity，且 bot 账号的目录不同步 AgentNave 接入，也不同步个人配置。
- 修订 [ADR-0113](0113-chat-desktop-split-out.md)「使用真实 HOME 与真实登录」：bot 账号是用户为 bot 明确建立的例外，普通员工与 boss 不受影响。
- 修订 [ADR-0121](0121-t3-code-orchestration.md)：T3 主线程选中绑定 bot 的工位时，改由 AgentNave 派发并写入历史；T3 主线程的 `start_agent` 只对 bot 放开。
- 修订 [ADR-0038](0038-role-applies-app-seat.md)、[ADR-0087](0087-decision-model-recommends-seats.md)：工位除了绑定 CLI、账号与模型，也可以绑定一个 bot。
- 补充 [ADR-0139](0139-remove-derived-sessions-plain-terminal.md)：内嵌终端可以在 bot 的家目录里、用 bot 账号打开 CLI，供用户调教 bot；终端仍只当终端。
- 沿用：[ADR-0031](0031-prompt-only-orchestration.md)（子代理不接入主 AgentNave MCP）、[ADR-0032](0032-cli-permission-tiers.md)（权限档位）、[ADR-0142](0142-structured-context-transport-base.md)（交付头）。

## 背景

用户和 boss 对话，由 boss 派子代理干活。现在每个工位每次都从零开始：专业规矩要 boss 每次写进简报，用户在这个领域里的偏好和以前的决定留不下来；子代理还会带着用户的全部全局规则、AgentNave 编排规则块和几十个 Skill 运行。编排规则块写的是「主会话要主动派活」，子代理之外的场景（例如在终端里直接跟这个 CLI 聊）会让它表现得像 boss。

调研过的同类做法（2026-12-02）：

- Orca（MIT）、Hermes Bot Mode、Grok Bot 与 DS-Bot（Apache-2.0）都把 bot 做成「一份预设加一条长期会话」，预设包括 CLI、模型、人设、记忆和权限。
- 能被别的 agent 当子代理调用的只有 DS-Bot（本机 HTTP 网关加 MCP）和 DeepSeek Harness（ACP、headless）；Orca 只能用自己的命令行，Grok Bot 只有 webhook。
- DS-Bot 的 CLI bot 默认用 CLI 自己的配置目录，全局规则和 Skill 照常加载；可选的隔离 profile 只支持 Claude Code（`CLAUDE_CONFIG_DIR`）和 Codex（`CODEX_HOME`），并用 `--append-system-prompt` 把团队说明加进提示词。T3 Code 给 Antigravity 设私有 `GEMINI_HOME`，但本机 Antigravity CLI 1.5.21 实测不认这个变量（第 8 节）。

## 决定

### 1. 定位

**bot** 是用户在 App 里建立的专项子代理：由 boss 调用，用户平时只跟 boss 说话。bot 比普通工位多三样东西：用户写的人设、会积累的记忆、一个干净的 CLI 运行环境。bot 不能派活、不能开会。

### 2. 组成与存放

- 一个 bot 绑定 CLI、bot 账号、模型与可选档位，权限仍按该 CLI 的权限档位套用。
- 每个 bot 有一个家目录，放在数据根外的固定位置，里面是人设文件和记忆文件。目录由托盘创建，删除 bot 时由用户确认后再删。
- bot 的配置写在数据根里的独立文件，由托盘写、服务每次派发时现读。

### 3. 挂进工位体系

- 工位可以绑定一个 bot，代替直接绑定的 CLI、账号与模型。固定工位、自定义工位和 T3 工位都可以绑定；选位、决策模型、备选顺位照常工作，不另设一套挑选机制。
- boss 也可以在派发时直接点名一个 bot。

### 4. 只经 AgentNave 派发

- 派 bot 一律由 AgentNave 服务启动，写入历史。宿主原生子代理和 T3 委派都无法换到 bot 账号的配置目录，因此不用这两种方式。
- T3 主线程选中绑定 bot 的工位时，`recommend_seat` 回执改为让 boss 用 AgentNave 派发；T3 主线程的 `start_agent` 只接受 bot。

### 5. 人设与记忆由服务附上

- 服务在共用派发说明之外，附上这个 bot 的人设与记忆，标为「用户为该 bot 写的材料」。只附用户写的内容，不加别的说明；Adapter 仍不增补 prompt。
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

## 不做

- 不做自绘聊天界面，也不让 bot 接入 IM、邮件等外部触发；这类需求另立 ADR。
- 不开 HTTP 端口给外部调用，宿主只经现有 stdio MCP 派发 bot。
- bot 不能派活、不能开会。
- 不做每个 bot 单独一份配置目录；需要不同的 Skill 或服务时，换一个 bot 账号。

## 取舍

- **干净目录，而不是带着用户配置跑。** 带着配置跑不用多登录、所有 CLI 都能用，但编排规则块会让 bot 像 boss 一样派活，全局语气偏好会压过人设，个人记忆会被所有 bot 读写，几十个 Skill 的说明每轮都要加载。干净目录的代价是每个 bot 账号要登录一次，第一期只支持三家 CLI，本机 MCP 要在 bot 账号里重新配一次；Antigravity 还要换掉 `HOME`，bot 看不到用户的 Git 身份、SSH 密钥等家目录配置。
- **服务附人设，而不是靠 CLI 原生读家目录。** bot 被派去改仓库时，工作目录不在家目录，原生读取就失效。由服务附上，内容只来自用户自己写的 bot 材料，和服务现有的派发说明同属一类，ADR-0028 守住的「不替用户加内容」不受影响。
- **记忆由服务追加，而不是 bot 自己写。** bot 自己写要给它开家目录的写权限，并行任务还会互相覆盖；改由服务追加，只用一个写入方。代价是 bot 只能追加，整理和删改要用户在调教终端里做。
- **共用 bot 账号，而不是每个 bot 一份目录。** 每个 bot 一份目录能让 Skill 和服务精确到单个 bot，但每建一个 bot 都要重新登录；共用账号时，按 bot 账号分组已经能满足大多数场景。
