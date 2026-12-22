# 蜂群协作、运行中引导与事实板

## 三层蜂群（总 Boss → 子 Boss → 叶子执行者）

只有子 Boss 拥有下派权限；普通 worker 与专业员工始终是第 3 层叶子，绝不能再建任何子代理。

- **非 T3 AGN 蜂群**：总 Boss 在 `start_agent` 某项显式传 `swarm_role="sub_boss"`（仅适用于非 T3 普通非生图、非评审工位，不能与 `bot` 或只开会档混用；续接 `session_id` 时须再次显式传才继续启用）。`picker=boss` 时，用户未点名工位就为子 Boss 点困难档工位。
- **受控通道原语**：AGN 子 Boss 不接入主 MCP，仅凭本轮服务端签发的进程私有通道（`AGENTNAVE_WORKER_AUTH`）调 `python -m agentnave.collab.worker_cli` 的 `list-seats`、`recommend-seat`、`dispatch`（`--seat ID|auto` 或 `--bot ID`，返工传 `--session-id`）、`status`、`reply`、`answer-prompt`（仅可拒绝或答复问题，需批准的权限申请须用 `ask` 上报总 Boss）与 `cancel`。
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
