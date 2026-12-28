# 蜂群模式、运行中引导与事实板

## 蜂群分工（主管 → 组长 → 员工）

启用蜂群后，主管只监管、调度和验收，覆盖「小活自做」和「主干保守」。只读查看限于拆分任务、写简报和核验，不改源码或交付物。除用户点名的专业员工、跨机主管和生图工位外，只派组长，禁止直派普通员工或 `review-*` 槽位。

实现、返工、补修、补审都优先续接负责该单元的原组长，无归属或无法续接时另派组长。按回执等事件，不轮询，不要求定时汇报。蜂群模式不增加推送、合并、发版或对外发送的授权。

1. **派出时**，按完整交付单元分组，按[简报](briefs.md)给每组起名，交代生效的编排设置和授权边界。多组并行时指定一位组长负责集成检查，仅合并产生新改动或跨组接口变化时补审增量。
2. **跑偏、阻塞或需授权时**，主管纠偏、协调或请用户决定。组长不开会，重大分歧上报。
3. **最终验收时**，主管核对产物和改动范围、评审记录的 `base..head` 是否覆盖交付且 head 等于当前候选、阻断项处理与复核结论、最新 head 的必要检查结果。Windows 等跨机验证由各组提供 SHA、命令和预期结果，主管对最终候选统一派一次，失败项交回负责的组长。

### 组长选位与交付

- 按交付复杂度选档。中小型单点任务可用 `medium`，组长自行完成，不再派第三层实施。复杂或需拆解的大单元用 `hard`，由组长按需拆派。
- 新派组长显式传 `swarm_role="sub_boss"`。用户未点名且 `picker=boss` 时查工位目录（AGN 用 `list_members`，T3 用 `recommend_seat()`），指定对应档的 `seat`，无合适工位则报告；`picker=decision` 时可交给自动选位（AGN 传 `seat="auto"`，T3 省略 `seat`），服务排除 `easy`，在 `medium`、`hard` 与无档工位间按任务复杂度选位（缺档时自动落到另一可用档，均不可用则报无候选）。
- 组长按主管简报中的生效设置执行，不套用所在 CLI 的偏好。蜂群的只编排限制仅适用于主管。若另行开启「主管只负责编排」，组长也只编排，单点任务也派员工实施。
- 「并行写入」按整个任务计算。未开启且用户未另行授权时，全任务串行写。获准并行也默认组内串行，只有简报明确允许才在组内并行写，遵循[隔离要求](workflows.md)。
- 组长负责返工、复核和验收，向主管交付产物及评审记录。需独立评审时，交付组长或专派的审查组长在组内运行 `agn-review`，按风险另派只读评审者（符合快审条件用 `review-quick`），自行实现也不例外。纯调查等无评审要求的任务可自行验收。

### 入口与收件

- **非 T3 AGN 蜂群模式**：在 `start_agent` 任务项传 `swarm_role="sub_boss"`，续接 `session_id` 时须再传，组长的结果回执带同名字段提示。仅限普通非生图、非评审工位，不能与 `bot`、关闭档或只开会档混用。
- **主管多波次收件**：并发额度和隔离条件允许时可随时加派组长。独立交付组用 `wait(gather=false)` 逐组收，先完成的先验收、先交付。需整批对比时从第一批起就用 `wait(ids=[该批句柄], gather=true)`，后派组长不会拖住旧批。省略 `ids` 的整箱等齐会纳入后派任务，详见[多波次收件](workflows.md#多波次收件)。
- **组长启动重试**：有 `session_id` 时用它续接。未取得会话就结束时，按[派发参数](dispatch.md)核对条件后用原 `conversation_id` 重派。
- **受控通道原语**：AGN 组长不接入主 MCP，仅凭本轮服务端签发的进程私有通道（`AGENTNAVE_WORKER_AUTH`）调 `python -m agentnave.collab.worker_cli` 的 `list-seats`、`recommend-seat`、`dispatch`（`--seat ID|auto --role "<标题>"` 或 `--bot ID`，返工传 `--session-id`）、`status`、`reply`、`answer-prompt`（仅可拒绝或答复问题，需批准的权限申请须用 `ask` 上报主管）与 `cancel`。
- 评审从 `list-seats` 读取 `review_settings`，只用单列的 `review` 槽位，派法见 `agn-review`。先提交再派，`--isolation` 在入队时固定当前 `HEAD`（未提交改动不在评审内）；组长等评审会睡眠，同组其他员工可继续改。
- **AGN 组长选专业员工**：`list-seats` 与 `recommend-seat` 复用同一 `auto_specialists` 规则，允许在自身 `access` 上限与目录边界内派员工或专业员工；下级专业员工仍为深度 2 的员工，不得再派人，无 `SwarmSpec`。
- **低并发零死锁**：组长结束当前轮后自动释槽睡眠，服务拉起组内下级并在事件到达时唤醒原会话；取消组长立即级联取消全部活跃与排队下级。
- **T3 蜂群模式**：主管经 `recommend_seat(..., swarm_role="sub_boss")` 派 T3 组长，细则见 [T3 混合编排](t3.md)。

## 运行中引导与受控信箱（`send_to_agent`）

- **`mode="queue"`**：对运行中任务排队下一轮指令；前序成功且有可续接 `session_id` 时自动续接，失败/取消/无 `session_id` 时自动作废并在 `wait` 回执回报。
- **`mode="steer"`**：支持实时插话的 CLI 直接投递当前轮；不支持的 CLI 自动停轮并用同一 `session_id` 带新消息重开一轮。有待答原生弹框时不停轮/不投递，可传 `fallback="queue"` 改入队。
- **`mode="reply"`**：回复子代理经受控通道发出的非权限澄清提问（`worker_ask_pending`，传 `ask_id` 与 `message`）；与 `answer_prompt` 物理隔离，绝不可互代。`worker_ask_pending` 不代表任务结束，回复后继续 `wait`。
- **`mode="cancel_queue"`**：清空排队中的后续指令。
- **数据通道白名单**：`start_agent` 单项可按需传 `enable_worker_channel=true` 与 `authorized_refs`（允许子代理 `fetch-ref` 的消息/章节引用）。

## 工作区事实板（`workspace_board`）

- 用 `workspace_board` 维护 `proposed`／`confirmed`／`invalidated` 分层事实；`propose` 必带 `evidence_ref`，同 key 冲突并列保留待主管裁决。
- 派发时传 `board_keys`（具体 key 或 `["*"]`）将已确认事实作为数据边界挂载；交接 `claim` 回执自动附带源工作区事实概览。T3 子线程仅允许 `list`/`get`，禁止写入。
