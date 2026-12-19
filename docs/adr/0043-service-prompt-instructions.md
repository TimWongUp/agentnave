# ADR-0043：服务统一追加非交互与只读说明

- 本次修订取代下文和旧 ADR 中共用前缀、用户口吻、搜索策略与固定交付头的要求。保留任务原文，在正文后分隔并标明 AgentNave 与执行者身份。按任务文字本地选择中英文，命令和协议值原样保留。转发与看板单列为数据。
- 共用附注只说明单向派发、共享记忆、权限与授权停点，按本轮补只读、提问、受控通道和宿主限制。这样会减少回复格式的一致性，需要格式时由调用方指定。摘要仍可由服务摘录。
- 仅在同一 Provider、账号目录、原生会话已有成功交付记录时缩短重复说明。记录缺失就补全。本轮通道与权限不靠旧附注推断。T3 的 `brief_suffix` 由调用方保留边界附在正文后，续接沿用原机制。

- 状态：部分修订
- 由 [ADR-0151](0151-offload-deterministic-orchestration-rules-to-backend.md) 修订：Adapter 可通过只读钩子 `extra_task_instructions(request)` 声明该 CLI 所需的固定派发附言，仍由核心 `InvocationManager.prepare()` 统一追加并在 `defaults_applied` 留痕。
- 由 [ADR-0152](0152-shared-memory-and-dreaming.md) 修订：派发说明加一句「这是派来的任务，不是在和我对话，不要写我的共享记忆」；只有用户在 Bot 房间发起的那一轮不加。服务不附通用记忆常驻块，它写在宿主与干净账号的全局规则里。
- 由 [ADR-0144](0144-bots-on-clean-accounts.md) 修订：派发 bot 时，共用派发说明之外附上用户为该 bot 写的人设与记忆，标为 bot 材料；bot 有团队名单时另附派活用法与名单。
- 会议派发增加已有成员称呼的身份说明，由 [ADR-0062](0062-service-owned-member-names.md) 补充；职责标签不转为行为指令。非交互汇报句补入未满足要求与未验证范围，由 [ADR-0107](0107-specialist-scope-closing-and-fallback-note.md) 扩展。非交互说明由「不停下来问、写在末尾」改为越界、难撤回或权限受阻时停下回报，共用前缀加入范围与按项收口，由 [ADR-0133](0133-dispatch-by-context-and-deliverable-granularity.md) 修订。
- 日期：2026-11-02
- 由 [ADR-0143](0143-layer2-controlled-collab-and-queue.md) 修订：共用派发说明按需附带受控纯数据通道的极简用法说明，不下沉到 Adapter。
- 由 [ADR-0142](0142-structured-context-transport-base.md) 修订：共用派发说明加入长回复的交付头约定。
- 派发与只读说明改用户口吻、按本次能否答题选措辞，由 [ADR-0114](0114-tui-runtime-like-a-user.md) 修订。
- 补充 [ADR-0031](0031-prompt-only-orchestration.md)、[ADR-0038](0038-role-applies-app-seat.md)。

## 背景

boss 每次手写「不改文件、不提交、不推送、不发评论」和「这是非交互任务」，写法不一，也常漏写。统计本项目会话，401 次派发里 167 次手写了只读条款，最近 36 次里 16 次手写了非交互条款。

## 决定

- 每次派发的前缀（ADR-0031）增加非交互说明：运行中没有人能回答，需要新授权或用户选择时写进最终回答，不调用现场提问工具，不绕过原生权限。
- 任务或席位声明 `access=read` 时，前缀再加只读说明。工位推出的 `read`（ADR-0038）同样生效。
- 只读说明在回执 `defaults_applied` 注明；保存的任务原文仍是 boss 自己写的内容。
- 说明由服务入口和核心追加，不下沉到 Adapter。

## 取舍

- 说明只是约定，真正的只读仍靠 Provider 原生权限。权限放开的 CLI 仍然能写。
- 服务只加这两条与具体任务无关的说明。评审职责、返回格式和项目禁令仍由 Skill 和 boss 决定。
- 只读说明的措辞固定，允许运行测试及其产生的缓存和临时文件。要改项目文件的任务用 Worker 工位，或不用工位并声明 `write`。
- 宿主自带子代理不经过服务，收不到这些说明，boss 要在它的 prompt 里写明。
