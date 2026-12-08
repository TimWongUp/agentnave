# ADR-0146：受控通道凭据改为进程级槽位加轮间开关，并按父留子杀接通 WarmPool 复用

- 状态：已接受
- 日期：2026-12-08
- 修订 [ADR-0120](0120-idle-keep-for-resume.md)：受控通道启用后的保活进程允许跨轮复用；Bot 派活委派的一次性下级（无自身团队的叶子子任务）不进入 `WarmPool`，两层中继子任务在最终回合结算后主动移出 `WarmPool`，睡眠等待下级的父 Bot 保留在 `WarmPool` 中受既有 15 分钟／2 GiB／6 进程预算约束。
- 修订 [ADR-0143](0143-layer2-controlled-collab-and-queue.md)：受控通道环境变量由每轮轮换改为绑定保活进程槽位（`AGENTNAVE_WORKER_ENDPOINT`、`AGENTNAVE_WORKER_AUTH`、`AGENTNAVE_WORKER_DROPBOX`、`AGENTNAVE_WORKER_PYTHON`，去掉每轮变化的 `AGENTNAVE_WORKER_INVOCATION` 并将 `AGENTNAVE_WORKER_TOKEN` 更名为 `AGENTNAVE_WORKER_AUTH` 避开 Codex 默认 `*TOKEN*` 过滤）；回合结束时服务端立即停用当前回合绑定（空闲与等待期间一律返回 `401` 并清空待答 `ask` 与投递箱），槽位随保活进程退出／淘汰或非保活运行结束时彻底销毁。
- 修订 [ADR-0144](0144-bots-on-clean-accounts.md)：Bot 单聊、群聊续接与团队派活结果叫醒复用同一保活进程及通道槽位；父 Bot 睡眠等下级时照常释放并发槽位但不再强行驱逐保活进程，取消时立刻驱逐。

## 背景

[ADR-0143](0143-layer2-controlled-collab-and-queue.md) 在 Bot 出现前设计，当时受控通道仅按需开启，因此给每个 `invocation_id` 签发一次性 `AGENTNAVE_WORKER_TOKEN`、`AGENTNAVE_WORKER_INVOCATION` 与按 `invocation_id` 命名的 `AGENTNAVE_WORKER_DROPBOX` 并写入 `extra_env`：目的是单轮结束即吊销令牌、按回合记配额、并在隔离目录 `auto_release` 前清理 `.agentnave-mail/<invocation_id>`。

[ADR-0144](0144-bots-on-clean-accounts.md) 上线后，所有 Bot 运行均默认启用受控通道，实机压测暴露了三处联动问题：

1. **`WarmPool` 命中率为 0%**：[ADR-0120](0120-idle-keep-for-resume.md) 将全部 `extra_env` 计入启动签名，上述三个每轮必变的环境变量导致 Antigravity（`agy acp`）与 Codex（`codex app-server`）的续接、轮间队列续跑与结果叫醒次次签名不匹配——旧进程白占约 300–550 MB 内存，新回合仍付 7–9 秒冷启动。
2. **父 Bot 睡眠等下级被强制打冷**：`bot_delegation` 因下一轮会换令牌而被迫在睡眠前主动 `evict_warm_session`，使 15–25 秒内的短子任务叫醒也必须冷启父进程；与此同时，不会被再次续接的一次性叶子下级反倒有机会占掉 `WarmPool` 预算。
3. **Codex 默认过滤 `*TOKEN*`**：Codex CLI 的 `shell_environment_policy` 默认规则按 `KEY`、`SECRET`、`TOKEN` 过滤子命令环境变量，`AGENTNAVE_WORKER_TOKEN` 命中过滤规则而 `AUTH` 不会。

参考 `t3code`（MIT）的 `ProviderSessionManager`／`McpSessionRegistry`／`Orchestrator` 取舍：通道令牌绑定到进程或会话生命周期（经持有者引用计数保证进程彻底退出且无接班者时才吊销），等待子任务的父进程走普通空闲回收，而一次性子任务结束后立刻断开释放。

## 决定

### 1. 进程级通道槽位与服务端轮间开关

- `WorkerSidecar` 引入内部**通道槽位**（channel slot），持有一组固定凭据 `(channel_id, token, dropbox_dir, managed_parent)` 与固定的安全作用域 `(workspace_id, bot_memory)`，并注入 4 个环境变量：`AGENTNAVE_WORKER_ENDPOINT`、`AGENTNAVE_WORKER_AUTH`、`AGENTNAVE_WORKER_DROPBOX`、`AGENTNAVE_WORKER_PYTHON`。
- 不再通过子进程环境变量传递每轮变化的 `AGENTNAVE_WORKER_INVOCATION`：`worker_cli` 仅凭 `Authorization: Bearer <token>`（及 File-Drop 信封中的 `token`）访问 Sidecar，由服务端映射到该槽位**当前活跃**的 `WorkerBinding`（含本轮真实的 `invocation_id`、`allowed_refs`、`delegation`/`wake_result_ids` 与归零后的本轮配额计数）。
- `AGENTNAVE_WORKER_AUTH` 仍匹配 `mask_secrets` 与 `_extract_private_secrets` 的 `AUTH` 规则，并在槽位整个存活期内登记于 `_EPHEMERAL_SECRETS`，输出、进度、错误与历史打码边界不变。
- **回合结束即停用，双归零才销毁**：
  - 回合结束或父 Bot 进入等待态时，服务端立即解除槽位上的 `active_binding`（空闲与等待期所有 HTTP 请求一律返回 `401 unauthorized`，取消在途投递箱任务、关闭未答 `ask`；File-Drop 休眠期不轮询，并于回合停用与下次复用激活前清空投递箱内残留文件）。
  - 槽位同时记录当前在 `WarmPool` 中持有它的 `KeptProcess`（`kept_owner`）。仅当 `active_binding` 与 `kept_owner` **同时为空**时，才永久注销 `_EPHEMERAL_SECRETS` 中的令牌并删除 `dropbox_dir`：
    - 隔离目录运行（`isolated=True`）、失败／取消／阻断、非 `keep_alive` CLI 以及一次性下级子任务永不进入 `WarmPool`（`kept_owner` 恒为空），回合结束立刻彻底销毁，完全保留隔离工作树在 `auto_release` 前回收 `.agentnave-mail/<id>` 的契约。
    - 复用保活进程续接时，仅当存在同 `(provider, session_id)` 的在池保活进程且其通道槽位作用域 `(workspace_id, bot_memory)` 完全一致、且本轮非隔离运行时，才复用该槽位并挂载本轮全新 `WorkerBinding`；否则签发全新槽位，自然触发 `LaunchSignature` 不匹配而冷启动新进程。
    - 若复用槽位但在 `_launch` 时因其他签名项变化而关闭旧 `KeptProcess` 并改起新进程，旧 `KeptProcess` 的淘汰回调清空 `kept_owner` 时发现 `active_binding` 仍在，不会误毁运行中回合的通道。
- **休眠槽位不阻断 `restart_safe`**：仅由 `WarmPool` 空闲进程持有的休眠通道槽位不含未落盘业务状态，与 [ADR-0120](0120-idle-keep-for-resume.md) 一致，不阻止中继热重启；存在活跃 `active_binding` 时仍按既有规则判定。

### 2. Bot 团队派活的「父留子杀」生命周期

- `InvocationManager.start`／`Conversations.start_task` 支持 `keep_warm: bool = True`（默认沿用 [ADR-0120](0120-idle-keep-for-resume.md)）。
- **父 Bot 等待下级期间**：第一轮正常结束后照常进入 `WarmPool`，进入等待态时**不再调用 `evict_warm_session`**，仅停用当前回合通道绑定并照常释放单账号并发槽位（避免与同账号子任务死锁）。短子任务在保活窗口内完成时直接热唤醒；长子任务超时或内存预算吃紧时由 `WarmPool` 自然淘汰，唤醒自动退回冷启动续接；父任务被取消时立即驱逐保活进程并销毁槽位。
- **Bot 派出的下级子任务**：
  - 叶子子任务（无团队名单、`child_spec is None`，含所有工位下级）以 `keep_warm=False` 启动，答完即退不进 `WarmPool`。
  - 允许继续向下派活的 2 层中继子 Bot 在等 3 层下级期间可暂留暖池以便热唤醒；在其最终回合结束、不再等待下级时立即移出 `WarmPool`，不残留一次性子进程占用预算。

## 考虑过的方案

- **维持每轮轮换环境变量令牌**：继续牺牲全部 Bot 与受控通道任务的 `WarmPool` 复用，不可接受。
- **`0600` 权限每进程临时凭证文件（每轮原子轮换）**：可让上一轮残留后台命令在下一轮活跃期也因旧字符串失效，但会把凭据短时落盘，在 Windows 上增加文件权限与异常残留清理复杂度；考虑到同保活进程本就严格限定于同一原生会话、同一账号、同一目录与同一权限，进程级内存槽位加轮间停用更简单且保持零凭据落盘。
- **等待子任务期间强行 Pin 父进程不淘汰**：长子任务并行时会把 2 GiB 预算锁死，交由既有 `WarmPool` 15 分钟／2 GiB／6 进程预算自然淘汰更稳妥。

## 后果

- 唯一新增的理论安全边界差异：若某可保活进程在上一轮留下一个脱离回合继续存活的后台子命令，它虽在空闲／等待期间会被 `401` 拒绝、也无法跨会话／跨 Bot／跨工作区调用，但若恰好在**同一原生会话的下一活跃回合运行期间**苏醒，可凭同一 `AGENTNAVE_WORKER_AUTH` 访问当前这轮同 Bot 的受控通道。隔离目录写任务、失败／取消任务及一次性叶子下级不受影响（终态即永久销毁）。
- 非隔离保活进程的 `<data_root>/mail-drop/<channel_id>` 空目录在进程留在 `WarmPool` 期间保留，淘汰／关闭服务时删除，轮间自动清零 `inbox/` 与 `outbox/`。
