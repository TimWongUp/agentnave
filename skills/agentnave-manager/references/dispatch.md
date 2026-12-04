# 派发参数

`start_agent` 始终用 `tasks` 数组。每项在自己的 `cwd` 执行，省略时用调用共用的 `cwd`。`title`、`manager_session_id`、`manager_model` 和 `wait` 写在数组外。决策模型档的多项调用遵循[选位及逐项回执](decision.md)，单项 `wait=true` 最多等 270 秒。

- **指定组员**。`seat` 取 `list_members` 的工位或评审槽位，`role` 是展示标签。`role` 最多 40 个字符，不能有控制字符或换行。点名 `provider`、`provider_options` 或 Claude 的命名 `account` 时，按[点名与冷却](models.md)查允许值。未点名的模型、推理档与权限沿用 App 设置。
- **续接与归档**。单项用原生 `session_id` 续接，同一工作区的旧线程可继承目录和组员。重传本轮 `access`。未知会话需指定 `provider` 和 `cwd`。`conversation_id` 将新线程归入当前工作区的已有任务会话。
- **转发和隔离**。`forward` 接收已完成消息引用，按[会话与审核](studio.md)选取来源。`forward_mode` 可用 `auto`、`inline` 或 `attach`。`isolation` 可指定创建 worktree 的 `ref`，续接时省略。目录验收与释放见[多任务编排](workflows.md)。
- **受控协作**。`board_keys` 挂载已经确认的事实。`enable_worker_channel=true` 开启工作进程的询问、里程碑、笔记和取材通道，`authorized_refs` 限定可读取的引用。按主 Skill 的「受控协作、轮间队列与工作区事实板」处理。
