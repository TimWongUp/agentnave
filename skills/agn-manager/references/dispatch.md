# 派发参数

`start_agent` 始终用 `tasks` 数组。每项在自己的 `cwd` 执行，省略时用调用共用的 `cwd`。`title`、`manager_session_id`、`manager_model` 和 `wait` 写在数组外。多项调用可混排新任务与普通 `session_id` 续接（不传 `conversation_id`，批内 `session_id` 不可重复），各项字段与单项相同，结果按原顺序逐项返回，自动选位仅对新任务生效，见[决策模型选位](decision.md)。`wait=true` 在全部任务启动后立即等齐本批（最多 270 秒；支持 MCP Tasks 时按 ADR-0131 转为等待任务；已核实后台 `inbox_watch` 的非 T3 宿主及开启后台 `wait` 的非 T3 Antigravity 不阻塞前台，直接返回派发回执并由 `next` 引导）。多波次用 `wait=false` 保留各组的 `invocation_id`，独立组用 `wait(gather=false)`，按批对比用 `wait(ids=[该批句柄], gather=true)`，见[多波次收件](workflows.md#多波次收件)。

- **指定组员**：`seat` 取 `list_members` 的工位或评审槽位。任务标题 `role` 按[简报](briefs.md)填写，顶层会话名 `title` 不能代替它。传 `bot` 时固定专业员工身份（不可与 `seat`、`session_id`、`conversation_id`、`provider`、`account`、`provider_options` 同传），细则见[专业员工](bots.md)。点名 `provider`、`provider_options` 或具名 `account` 见[点名与冷却](models.md)。
- **续接与归档**：用原生 `session_id` 续接（支持单项或批量混排），同工作区旧线程继承目录与组员；受管隔离线程省略单项 `cwd` 时优先继承原 worktree，显式传源仓/主仓路径时自动纠偏回原 worktree。重传本轮 `access`，未知会话补传 `provider` 和 `cwd`。只改 `role` 不传 `seat` 视为换职责，不继承旧工位。要改名并保留工位，显式传原 `seat`。评审续接保持原槽位和只读。`conversation_id` 限单项，将新线程归入本工作区已有任务会话。
- **组长原地重派**：仅限同工作区内上次组长任务以 `failed`、`blocked` 或 `cancelled` 结束，整条线程无在途任务、专业员工和可续接的 `session_id`。单项传原 `conversation_id`、`swarm_role="sub_boss"`，按新任务传简报、工位、`cwd`、`access` 和所需隔离参数。已有会话就单用 `session_id` 续接（省略 `swarm_role` 自动继承组长身份，传 `swarm_role="worker"` 降级为普通员工）。
- **转发、隔离与受控通道**：`forward` 传已完成消息引用（来源见[会话与审核](studio.md)），`forward_mode` 取 `auto`/`inline`/`attach`；`isolation` 建受管 worktree（续接时省略，并发写自动隔离），验收与释放见[多任务编排](workflows.md)；`authorized_refs` 与 `enable_worker_channel` 见[蜂群分工与协作](collab.md)。
- **任务级蜂群模式与专业员工**：普通任务省略 `swarm_role`；显式 `swarm_role="sub_boss"` 启用非 T3 蜂群模式，见[蜂群分工与协作](collab.md)。点名专业员工直接用 `start_bot`，细则见[专业员工](bots.md)。
