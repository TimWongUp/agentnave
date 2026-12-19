# ADR-0031：单向编排使用派发指令约束

- [ADR-0043](0043-service-prompt-instructions.md) 修订了本文的「固定派发前缀」约定。

- 状态：部分修订
- 日期：2026-10-25
- 由 [ADR-0143](0143-layer2-controlled-collab-and-queue.md) 修订：子代理仍绝不接入主 AgentNave MCP，但可通过进程私有薄 Sidecar 或沙箱 File-Drop 使用 4 个纯数据原语。
- 由 [ADR-0144](0144-bots-on-clean-accounts.md) 修订：有团队名单的 bot 可经同一受控通道给名单内的 bot 或工位单向派活，派发说明对它不再写「不转派」。
- 由 [ADR-0160](0160-task-scoped-three-tier-swarm.md) 修订：非 T3 普通派发默认保持单向编排；仅在 `start_agent` 经显式机器字段授予子 Boss 角色时，允许该第 2 层子 Boss 在本轮经受控通道向第 3 层普通执行者派发，不解析简报文字当授权，仍绝不开放主 AgentNave MCP。
- 取代 ADR-0011，以及 ADR-0016 的嵌套检测与零工具条款。
- 固定派发前缀由 [ADR-0043](0043-service-prompt-instructions.md) 补充：统一追加非交互与只读说明。

祖先进程识别会把 macOS Terminal 的特权 `login` 进程读取失败当成检测不可用，误禁用正常宿主的全部工具。用户选择将单向编排作为 Agent 的行为约定，移除运行时嵌套识别、supervisor 环境标记与零工具分支，服务正常提供完整工具。

统一核心在 Adapter 编码每次实际派发之前，为私聊、会议席位及原生会话续接添加固定指令：完成分配任务、回报 Manager、不再调用 AgentNave，遇阻交回 Manager。调用方原始任务文本继续保存在历史中。Adapter 只负责传输，不各自添加策略。

接受模型可能不遵守指令的限制；此约定不构成工具权限或安全隔离。宿主身份的尽力识别与 Provider 原生权限边界保持各自职责。
