# 蜂群协作、运行中引导与事实板

## 三层蜂群（总 Boss → 子 Boss → 叶子执行者）

用户对当前任务启用蜂群后，主 Boss 只在以下三个时点介入。按回执等事件，不轮询，不要求定时汇报。蜂群不增加推送、合并、发版或对外发送的授权。

1. **派出时**，按完整交付单元分组，只派子 Boss。只读摸底由主 Boss 在编排设置允许时自查，或交子 Boss。仅三类任务由主 Boss 直接安排，即用户点名的专业员工、跨机对等主 Boss 和生图工位。简报写清目标、范围、验收标准和下面的编排约束。多组并行时指定一位子 Boss 负责合并后的集成检查，仅合并产生新改动或跨组接口变化时补审增量。
2. **跑偏、阻塞或需授权时**，主 Boss 纠偏、协调或请用户决定。子 Boss 不开会，重大分歧上报。
3. **最终验收时**，主 Boss 核对产物和改动范围、评审记录的 `base..head` 是否覆盖交付且 head 等于当前候选、阻断项及复核结论、必要检查是否跑在最新 head 上。缺口交回原组，不重复组内评审。Windows 等跨机验证由各组提供 SHA、命令和预期结果，主 Boss 对最终候选统一派一次，失败项交回负责的子 Boss。

### 子 Boss 负责整组交付

- 以主 Boss 简报写明的当前生效设置为准，不套用子 Boss 所在 CLI 的编排偏好。开了「boss 只负责编排」，子 Boss 也只编排。其余情况自行决定是否派第三层，小任务可以自己做。
- 「并行写入」按整个任务计算。未开启且用户未另行授权时，全任务串行写。获准并行也默认组内串行，只有简报明确允许才在组内并行写，遵循[隔离要求](workflows.md)。
- 负责实现、按需独立评审、返工、复核与验收，向主 Boss 交付产物及评审记录。自己写完也要按要求另派评审者，加载 `agentnave-review`。纯调查等无评审要求的任务可自行验收。

### 入口与收件

- **非 T3 AGN 蜂群**：总 Boss 在 `start_agent` 某项显式传 `swarm_role="sub_boss"`（仅适用于非 T3 普通非生图、非评审工位，不能与 `bot`、关闭档或只开会档混用；续接 `session_id` 时须再次显式传才继续启用）。`picker=boss` 时，用户未点名工位就为子 Boss 点困难档工位。
- **受控通道原语**：AGN 子 Boss 不接入主 MCP，仅凭本轮服务端签发的进程私有通道（`AGENTNAVE_WORKER_AUTH`）调 `python -m agentnave.collab.worker_cli` 的 `list-seats`、`recommend-seat`、`dispatch`（`--seat ID|auto` 或 `--bot ID`，返工传 `--session-id`）、`status`、`reply`、`answer-prompt`（仅可拒绝或答复问题，需批准的权限申请须用 `ask` 上报总 Boss）与 `cancel`。
- 评审只用 `list-seats` 单列的 `review` 槽位，派法见 `agentnave-review`。
- **AGN 子 Boss 选专业员工**：`list-seats` 与 `recommend-seat` 复用同一 `auto_specialists` 规则，允许在自身 `access` 上限与目录边界内派普通执行者或专业员工；下级专业员工仍为深度 2 严格叶子，无 `SwarmSpec`。
- **低并发零死锁**：子 Boss 结束当前轮后自动释槽睡眠，服务拉起组内下级并在事件到达时唤醒原会话；取消子 Boss 立即级联取消全部活跃与排队下级。
- **T3 蜂群**：总 Boss 经 `recommend_seat(..., swarm_role="sub_boss")` 派 T3 子 Boss，细则见 [T3 混合编排](t3.md)。

## 运行中引导与受控信箱（`send_to_agent`）

- **`mode="queue"`**：对运行中任务排队下一轮指令；前序成功且有可续接 `session_id` 时自动续接，失败/取消/无 `session_id` 时自动作废并在 `wait` 回执回报。
- **`mode="steer"`**：支持实时插话的 CLI 直接投递当前轮；不支持的 CLI 自动停轮并用同一 `session_id` 带新消息重开一轮。有待答原生弹框时不停轮/不投递，可传 `fallback="queue"` 改入队。
- **`mode="reply"`**：回复子代理经受控通道发出的非权限澄清提问（`worker_ask_pending`，传 `ask_id` 与 `message`）；与 `answer_prompt` 物理隔离，绝不可互代。`worker_ask_pending` 不代表任务结束，回复后继续 `wait`。
- **`mode="cancel_queue"`**：清空排队中的后续指令。
- **数据通道白名单**：`start_agent` 单项可按需传 `enable_worker_channel=true` 与 `authorized_refs`（允许子代理 `fetch-ref` 的消息/章节引用）。

## 工作区事实板（`workspace_board`）

- 用 `workspace_board` 维护 `proposed`／`confirmed`／`invalidated` 分层事实；`propose` 必带 `evidence_ref`，同 key 冲突并列保留待 boss 裁决。
- 派发时传 `board_keys`（具体 key 或 `["*"]`）将已确认事实作为数据边界挂载；交接 `claim` 回执自动附带源工作区事实概览。T3 子线程仅允许 `list`/`get`，禁止写入。
