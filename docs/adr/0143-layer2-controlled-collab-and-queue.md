# ADR-0143：二楼受控协作与高级编排层

- 状态：部分修订
- 由 [ADR-0144](0144-bots-on-clean-accounts.md) 修订：bot 在受控通道里多一个只读 `recall-memory` 原语；有团队名单的 bot 另多一个单向派活原语；bot 派出的下级没有 `ask`；轮间续接也用于把下级结果送回上级 bot。
- 由 [ADR-0146](0146-process-scoped-worker-channel-for-warm-reuse.md) 修订：受控通道凭据改为进程级槽位（`AGENTNAVE_WORKER_AUTH` 替代 `AGENTNAVE_WORKER_TOKEN`，去掉 `AGENTNAVE_WORKER_INVOCATION`），回合结束停用当前绑定、保活进程退出或非保活运行终态彻底销毁，以打通 `WarmPool` 复用并避开 Codex `*TOKEN*` 过滤。
- 由 [ADR-0148](0148-pi-runs-over-rpc-with-live-steer.md) 补充：`PiAdapter` 改走 `pi --mode rpc` 并声明 `supports_steer=True`。
- 由 [ADR-0153](0153-specialist-identity-and-execution.md) 第一期修订：员工不可再派下级；澄清、进度、笔记、授权引用、记忆查询与主助手的引导、排队续接保留。
- 由 [ADR-0160](0160-task-scoped-three-tier-swarm.md) 修订：受控通道为按任务显式授权的子 Boss 新增组内只读与受控操作原语（`list-seats`、`recommend-seat`、`dispatch`、`status`、`reply`、`answer-prompt`、`cancel`）；第 3 层普通执行者保留向直属子 Boss 提 `ask` 的能力，绝不开放派发原语，专业员工仍不可再派下级。
- 日期：2026-12-02
- 修订 [ADR-0019](0019-no-running-messages.md)：新增受控的轮间授权队列与能力声明式实时 `steer`，不向单轮 stdin 硬塞字节。
- 修订 [ADR-0024](0024-consolidated-tools-and-private-review.md)：新增 `send_to_agent` 与 `workspace_board` 两个 boss MCP 工具，净增工具数严格 ≤ 2。
- 修订 [ADR-0031](0031-prompt-only-orchestration.md)：子代理仍绝不接入主 AgentNave MCP，但可通过进程私有薄 Sidecar 或沙箱 File-Drop 使用 4 个纯数据原语。
- 修订 [ADR-0043](0043-service-prompt-instructions.md)：统一核心派发前缀按需附带受控纯数据通道的极简用法说明，不下沉到 Adapter。
- 修订 [ADR-0057](0057-boss-answers-native-prompts.md)：子代理受控 `ask` 与原生 CLI 权限弹框物理隔离，互不可代答或伪造；存在待答原生弹框时禁止实时 `steer` 干扰弹框通道。
- 修订 [ADR-0046](0046-service-history-retention.md)、[ADR-0012](0012-tray-conversation-cleanup.md)：服务自动清理与托盘手动清理删除会话或工作区时同步清理 `mail.db` 对应记录；预览版对 `mail.db` 严格只读隔离。
- 修订 [ADR-0121](0121-t3-code-orchestration.md)：T3 编排模式下 `send_to_agent` 限主线程对自己经 `start_bot` 发起的 Bot 使用，子线程在调用入口硬拒绝。
- 2026-12-04 修订：私聊派发入口按 [ADR-0117](0117-private-dispatch-without-skill.md) 合并。
- 2026-12-08 修订：第 4 节落地 Codex 原生实时投递、确认与历史写回，开放 T3 主线程和只开会档的 Bot 专用入口；同日二期接入 Claude Code 交互 TUI（[ADR-0056](0056-claude-interactive-runtime.md)）的原生实时引导、弹框互斥与子回合确认；同日三期接入 Antigravity ACP（[ADR-0141](0141-antigravity-runs-over-acp.md)）的并发 `session/prompt` 实时引导与轮间迟到帧过滤。
- 2026-12-09 修订：第 4 节接入 Pi（[ADR-0148](0148-pi-runs-over-rpc-with-live-steer.md)）与 CodeBuddy 的原生实时引导；不支持实时引导的 CLI 收到 `steer` 时改由服务停轮并在同一会话带消息重开一轮，做法参考 T3 Code（MIT）`apps/server/src/orchestration-v2/CommandPolicy.ts`。
- 2026-12-31 修订：撤除第 3 节工作区事实板（移除 `workspace_board` 工具、`start_agent`/`run_round` 的 `board_keys` 参数及 `handoff` 的 `board_overview` 回执，净增 boss MCP 工具收敛为 1 个 `send_to_agent`）；保留受控协作通道（`ask`/`milestone`/`note`/`fetch-ref`）、轮间队列与实时 `steer` 全部能力。`mail.db` 维持 `user_version = 1` 与既有表结构不做破坏性迁移：新库保留 `workspace_facts` 空表与索引占位以保持旧正式版/回滚双向兼容，业务层不再读写该表；服务与托盘在清理工作区时仍按表是否存在安全清理对应旧行。

## 背景

一楼（[ADR-0142](0142-structured-context-transport-base.md)）解决了长文传输、章节引用、附件物化与客观产物账本，但 boss 与运行中子代理之间仍缺少四类受控协作能力：

1. 运行中的长任务无法提前排队 boss 授权的后续指令，只能等结束后手动续接。
2. 子代理在运行中无法汇报阶段里程碑、留存短笔记、提出非权限类澄清问题，或按授权拉取参考片段。
3. 多任务/交接场景下缺少结构化的工作区事实板来区分未证实提案与 boss 已确认事实。
4. 未来若某些 Provider 运行时协议支持安全的实时引导（`steer`），需要统一的能力声明与降级语义，同时守住单轮 CLI 与原生弹框的安全底线。

## 决定

### 1. 授权轮间队列（Phase 2A：`send_to_agent(mode="queue")`）

- 新增 boss MCP 工具 `send_to_agent`，支持 `mode: "queue" | "steer" | "reply" | "cancel_queue"`。
- `mode="queue"` 校验 `manager_session_id` 工作区所有权（交接后旧 boss 被拒），记录可追溯的 boss 授权元信息，队列仅存服务端进程内存并设条数与单条长度上限。
- 存在待执行队列或自动续接过渡态时，`list_invocations` / 中继必须返回 `restart_safe: false`，防止热重启丢队。
- 当前轮次以 `succeeded` 终态结束且拥有可续接 `session_id` 时，服务自动复用 `WarmPool`（若可用）或按 `session_id` 发起下一轮，并将排队消息记入会话历史链。若前序轮次为 `failed`、`cancelled`、`timed_out`、无可续接 `session_id` 或遇到未解阻断，自动作废剩余队列项并在 `wait` 回执中显式返回作废清单与原因，绝不静默续烧额度。
- 自动续接的下一轮沿用任务记录里保存的选择（模型及其是否由用户点名、工位、权限、组长身份等），环境配置（专业员工的 Skill、MCP 与通用记忆授权）在启动时重新读取，不沿用排队时的快照。
- `cancel` 或 `send_to_agent(mode="cancel_queue")` 同步清空队列并回报作废项。

### 2. 独立 `mail.db` 与受控 Worker 窄信箱（Phase 2B）

- 绝不把子代理接入主 AgentNave MCP。数据根新增独立 SQLite 库 `mail.db`（`user_version = 1`，WAL 短事务，`busy_timeout`），与 `agentnave.db` 分库，不争用会话 OS 锁，存放受控邮箱消息（`ask` / `milestone` / `note`）与工作区事实板（`workspace_facts`）。
- 提供进程私有薄 Sidecar（本机 `127.0.0.1:0` loopback）与沙箱 File-Drop 双轨受控通道，配套极简客户端 `python -m agentnave.collab.worker_cli`，物理上仅暴露 4 个纯数据子命令：`ask`、`milestone`、`note`、`fetch-ref`，零派发/开会/选位/取消/交接代码导入。
- 每个启用受控通道的 invocation 签发一次性高熵随机 token，仅通过子进程私有 `extra_env`（`AGENTNAVE_WORKER_ENDPOINT`、`AGENTNAVE_WORKER_TOKEN`、`AGENTNAVE_WORKER_INVOCATION`、`AGENTNAVE_WORKER_DROPBOX`、`AGENTNAVE_WORKER_PYTHON`）注入；其中 `AGENTNAVE_WORKER_PYTHON` 保留服务自身未解析的 `sys.executable`，提示词按平台生成带引号的调用命令（POSIX 用 `shlex.quote`，Windows 同时给出 PowerShell `& "..."` 与 `cmd.exe` 形式），确保独立虚拟环境与含空格路径开箱可用。token 于任务终态立即吊销；绝不写入 prompt、历史、日志或错误回执，并纳入 `mask_secrets` 与运行时输出/进度/错误遮蔽。
- 当 loopback 不可达（如沙箱网络隔离）时，`worker_cli` 自动降级到受控 File-Drop 目录：隔离工作树内使用 Git 排除的 `.agentnave-mail/<invocation_id>/`（写入 `info/exclude`，被 `.worktreeinclude` 复制与嵌套仓库检查忽略，在 `auto_release` 脏树检查前回收）；无隔离目录时使用受管数据根下的临时隔离目录并在任务终态回收，绝不写入普通主工作树。服务端异步轮询消费请求并校验同样的 invocation/token 绑定与配额。
- `ask` 与原生 CLI 权限弹框彻底物理隔离：`ask` 落盘 `mail.db` 并作为独立事件（`worker_asks` / `reason="worker_ask_pending"`）唤醒 boss `wait` / `inbox`，带 `content_source: "peer_data"` 与 `mask_secrets` 打码，只能由 `send_to_agent(mode="reply", ask_id=..., message=...)` 回复，绝不能通过 `answer_prompt` 审批原生权限，也不可互相伪造。
- `milestone` 持久化阶段摘要与可选 commit/artifacts，在 `wait(wait_seconds=0)` 与运行快照中暴露最新里程碑，任务后续失败或取消时仍保留。
- `note` 限制单条 ≤ 1024 UTF-8 字节、单次 invocation 最多 5 条，强制打码与 `content_source: "peer_data"`，仅限同工作区授权可见。
- `fetch-ref` 复用一楼 `transport/read_api.py` 与 `transport/references.py`，同时受「本次派发显式 allowlist（保留每条切片的独立范围与 `max_chars`，不将切片转发扩大为整条消息授权）」与「一楼公开来源 + 本工作区及直接认领交接来源」双重约束，任何私密、待审、未授权或非直接认领交接的跨工作区引用，以及超出 allowlist 范围的引用一律拒绝。轮间队列自动续接轮次继承同一任务链前序派发的授权切片白名单，不扩大范围。

### 3. 工作区事实板（Phase 2C：`workspace_board`）

- 新增 boss MCP 工具 `workspace_board`，支持 `list` / `get` / `propose` / `confirm` / `reject` / `invalidate` / `delete`，写操作校验 `manager_session_id` 工作区所有权。
- 严格区分 `proposed`（未证实提案）、`confirmed`（仅 boss 可确认）与 `superseded` / `invalidated`；每条必须带 `evidence_ref`，单条值 ≤ 2048 UTF-8 字节，单工作区设数量上限（64 条 `confirmed` / 128 条总计），写前执行 `mask_secrets`。
- 同一 `fact_key` 出现不同值提案时不静默覆盖，并列保留冲突列表待 boss 裁决。
- `start_agent` 每项和 `run_round` 支持可选 `board_keys`（具体 key 列表或 `["*"]`，受预算上限约束），将已确认事实以 `content_source: "workspace_board"` 数据边界块挂载进派发上下文；`handover(action="claim")` 回执携带源工作区已确认事实与未解冲突的紧凑概览。

### 4. 能力声明式实时 `steer` 与动态工具投影（Phase 2D）

- `CodexAdapter`、`ClaudeAdapter`、`AntigravityAdapter`、`PiAdapter` 与 `CodeBuddyAdapter` 声明 `supports_steer=True`。Codex 侧由 `codex_app_server` 经标准输入接收带 `steer_id` 与进程内轮次的 `agentnave_steer` 帧，调用带 `expectedTurnId` 的原生 `turn/steer`，在终态事件前输出 `agentnave_steer_ack`，轮间空闲时静默丢弃迟到帧。Claude 侧由 `claude_tui` helper 经同一 stdin 管道接收 `agentnave_steer`，在启动中、首条 prompt 未确认、待答原生弹框、画面出现菜单或回合已结束时立即显式拒绝；仅在活跃且无弹框时做 busy 态粘贴清洗（`[user message]\n` 前缀）后投递 PTY，通过规范化正文匹配 transcript 的 `queue-operation(enqueue)` 或后台等待／末刻空闲边界的 `user` 行发出 `agentnave_steer_ack`，并追踪 `absorbed_mid_turn` 与 `dequeue` 后续子回合直至全部完成。Antigravity 侧由 `agy_acp` helper 经同一 stdin 管道接收带 `turn_seq` 的 `agentnave_steer`，在轮次号过期、存在待答原生弹框或仅余无后台工作的收尾静默窗口时立即显式拒绝；其余活跃与后台等待态直接发送新 `session/prompt`（不发 `session/cancel` 以保留工具与子代理），待旧请求交棒 `end_turn`（或在后台等待态无在途旧请求时于写出落管后）发出 `agentnave_steer_ack`，忽略被取代旧请求的响应与错误、保留本回合 `NativeTurn` 基线，并在暖池轮间静默丢弃迟到控制帧。Pi 侧由 `pi_rpc` helper 驱动 `pi --mode rpc`：空消息、轮次号过期、首条 prompt 未被接受或回合已确认空闲结束时立即显式拒绝；其余发 `prompt` + `streamingBehavior="steer"`，以 Pi 的 `success:true` 回执（`queued`／`started`／`handled`）发出 `agentnave_steer_ack`，`started` 时继续等新一轮结束；压缩期间扣住、被压缩拒收的重发；取消时先 `clear_queue` 再 `abort`（见 ADR-0148）。CodeBuddy 以 `--print --input-format stream-json` 启动，首条任务作为 stream-json 用户帧写入并保持 stdin 打开，插话直接写原生 `control_request{subtype:"steer"}` 帧（`request_id` 即 `steer_id`，不带轮次，由 CLI 自己的 `stale` 判断兜底）；`steered:true` 记为送达，`steered:false`（`idle`／`stale`）与 `subtype:"error"` 均在写入 CLI 缓冲区前判定、记为拒绝；`result` 为终态事件，服务在宽限后停止不会自行退出的进程树，不进暖池。DeepSeek、Grok、ZCode 均为 `supports_steer=False`。
- **不支持实时引导的 CLI 停轮重发**：`supports_steer=False` 的调用收到 `steer` 时，服务在所有权、运行中、无待答原生弹框、未在等待下级结果的检查通过后，把消息以 `source="steer_restart"` 放到该任务队列最前，经现有取消路径停掉当前调用；结算时队首为 `steer_restart` 的取消照常用同一 `session_id` 续接一轮，原排队项按原顺序带入新一轮。回执 `delivery_status="restarted"`，带 `next_invocation_id`；拿不到可续接的 `session_id` 时回 `delivery_status="voided"` 与原因，并在 `wait` 的 `voided_queue` 中回报。停轮会终止在途命令与后台任务、本轮未完成的回复作废，会话记录保留。同一任务的停轮重发尚在进行时再来的 `steer` 不二次停轮，改为普通排队项。进行中的停轮重发计入 `restart_safe`。`fallback` 不改变停轮重发本身，只在因待答原生弹框或等待下级结果而不停轮时生效。
- 支持实时引导的 CLI 遇待答原生弹框、等待下级结果分别报错；等待下级期间可显式指定 `fallback="queue"`，在委派结束后的任务结算时再处理。所有模式均拒绝直接向 Bot 委派的下级发送消息。
- 同步等待确认最多 5.0 秒。写入尝试后超时、断管或终态先到，返回正常回执 `delivery_status="delivery_unknown"`，立即记入 `TaskRecord.steers`。轮次结束前收到匹配的迟到确认时原位更新。此情形绝不自动排队，避免重复执行。
- 原生明确拒绝（例如轮次已结束）保证未送达，可按 `fallback="queue"` 入队。任务结算等在途 steer 调用完成后才检查队列，保证拒绝后的入队不会错过续接。
- 确认回执保留 `delivery_status="delivered_to_runtime"`，包含 `steer_id`、`takes_effect`、`accepted_at`、`history_saved` 与下一步指引。历史保存失败仍回报实际投递结果，并返回 `history_saved=False` 和警告；未保存的记录在结算时合并重试。在途投递、待落盘记录均令 `restart_safe=false`。
- T3 编排与只开会档仅在配置了 Bot 时发布 `send_to_agent`，只允许操作当前工作区经 `start_bot` 启动的活跃调用及其排队续接。来源标记仅存进程内 `CollabHub._boss_bot_invocations`。T3 主、子线程的工具列表逐字节一致，子线程在调用入口硬拒绝。T3 主线程仍可用 `workspace_board`，子线程仍拒绝写入。

### 5. 明确不做

- 不做服务端 LLM Compactor 或自动摘要器（保持服务除决策选位外不引入额外外部模型调用的边界）。
- 不做写入前软路径锁 `claim`（一楼已提供基于 Git 状态的客观文件重叠告警）。

## 考虑过的方案

- 把子代理直接接入主 AgentNave MCP 会打破单向编排与权限边界，允许递归派发与越权读取；采用进程私有薄 Sidecar + File-Drop 从物理上限制为 4 个纯数据原语，风险可控。
- 把受控邮箱和事实板写进 `agentnave.db` 会与会话 OS 锁及长事务产生竞争；分库到独立 `mail.db` 并使用短事务 WAL 可完全解耦，清理时同步按 `conversation_id` / `workspace_id` 联动删除。
- 对所有 CLI 强行向 stdin 写入实时引导会破坏单轮 CLI 与原生弹框协议；改为 Adapter 显式能力声明 + 可选降级入队，保证安全边界。

## 后果

- 新增独立持久化文件 `mail.db` 与受管隔离目录内的 `.agentnave-mail/`，Python `retention.py` 与 Rust 托盘 `apps/tray` 同步负责删除与隔离，预览版对 `mail.db` 只读不写。
- 队列项与 Sidecar token 仅存在于服务端进程内存，服务重启不恢复；有排队项时通过 `restart_safe: false` 阻止热切换丢队。
- 净增 boss MCP 工具为 2 个（`send_to_agent`、`workspace_board`），未膨胀全局规则块预算。
