# ADR-0139：去掉派生会话，内嵌终端只当终端，对话界面交给宿主

- 状态：部分修订
- 由 [ADR-0144](0144-bots-on-clean-accounts.md) 修订：（1）内嵌终端可以在 bot 的家目录里、用 bot 的干净账号打开 CLI，供用户调教 bot；（2）托盘仅为 Bot 单聊与按需唤醒群聊房设受限发话框与交互审批卡例外，走私有 STDIO 直连本机 `agentnave-mcp`，普通 boss 对话仍交给宿主，预览版仍严格只读拦截。
- 由 [ADR-0153](0153-specialist-identity-and-execution.md) 第一期修订：撤掉聊天终端与 Bot 调教终端，以及 Bot 房间的发话框例外；账号登录终端保留。
- 由 [ADR-0168](0168-read-only-office-task-timeline.md) 修订展示边界，仅允许只读观察已派发任务，不开放聊天、审批或代答入口。
- 日期：2026-11-30
- 取代：
  - [ADR-0109](0109-in-app-derived-sessions.md)（派生会话是开在 App 终端里的子代理）。
  - [ADR-0124](0124-derived-session-lifecycle.md)（派生会话的生命周期）。
  - [ADR-0130](0130-derived-office-and-boss-side-list.md)（派生办公室与两层左栏）。
  - [ADR-0105](0105-codex-app-server-terminal-push.md)（Codex 内嵌终端的私有 `app-server` 与结构化推送）。
  - [ADR-0128](0128-derived-session-full-conversation.md) 第 1、2、3、5 节；第 4 节「boss 工位按真实活动显示」保留。
- 修订：
  - [ADR-0103](0103-tray-embedded-terminal.md)：恢复「终端只由用户在办公室里开」，并恢复 Codex 在所有平台都用 `--no-daemon` 启动和续接。
  - [ADR-0104](0104-in-app-boss-push.md)：撤掉 `push/` 进程级文件和服务按 App 进程祖先判断推送能力，`inbox/` 保留。
  - [ADR-0114](0114-tui-runtime-like-a-user.md)：撤掉第 1 节的派生覆盖范围、第 3 节「App 内」的派生入口和 Codex 推送这一行、第 4 节的派生条款，其余不变。
  - [ADR-0132](0132-single-end-terminal-action.md)：撤掉派生终端的「结束派生终端」和「结束全部派生终端」。
  - [ADR-0025](0025-session-desks-and-running-limit.md)、[ADR-0127](0127-per-account-concurrency-limit.md)：并发计数不再有派生会话这一项。
  - [ADR-0085](0085-service-managed-isolated-dirs.md)：隔离目录租约不再有托盘为派生终端持有这一种。
  - [ADR-0113](0113-chat-desktop-split-out.md)：另立的聊天桌面端暂缓，对话界面用现有宿主。
  - [ADR-0122](0122-merge-split-and-parallel-presets.md)、[ADR-0133](0133-dispatch-by-context-and-deliverable-granularity.md)：规则块的适用范围不再含派生终端会话，派发说明不再有派生例外。
  - [ADR-0115](0115-tray-git-status-and-basic-ops.md)、[ADR-0116](0116-progress-stall-reminder.md)、[ADR-0121](0121-t3-code-orchestration.md)：其中提到派生会话的条款（派生行的 PR 角标与租约保留、派生不在服务监督内、派生按普通连接处理）随之失效。
- 沿用：[ADR-0103](0103-tray-embedded-terminal.md) 其余条款、[ADR-0108](0108-multi-account-isolation.md)、[ADR-0121](0121-t3-code-orchestration.md)、[ADR-0131](0131-wait-as-mcp-task.md)、[ADR-0132](0132-single-end-terminal-action.md) 对 boss 终端的条款。
- 由 [ADR-0149](0149-generic-decision-scorer.md) 补充：托盘新增只读「打分」页，读数据根 `scores/`，不走私有 STDIO 通道；「对话界面交给宿主」不变。

## 背景

派生会话的本意和 Claude 桌面端的 side session 一样：在不打扰主线的前提下另开一个独立 agent，由主 agent 和用户一起引导。但这件事只有在用户所在的界面里发生才有意义。boss 在 Claude 桌面端、T3 Code、Codex App 或普通终端里时，派生出来的会话落在 AgentNave 的 App 里，用户得换到另一个程序才能看到它、给它插话，主线和支线被拆到了两处。只有 boss 本身也开在 App 内嵌终端里，派生才成立。ADR-0114 提到的「App 内外功能不一致」，派生正是来源之一。

要让终端里的会话守住和后台子代理一样的结果合同，代价很高。这包括 `spawn-requests/` 握手、托盘提交首条任务、按 CLI 判断回合并用起止锚点结算、续派忙、托盘持有隔离目录租约、空闲回收、随 boss 关闭，以及派生办公室和两层左栏。专用的生产代码约 1 万行，一周内连续修订了 6 篇 ADR，覆盖面也只有 Claude、Codex、Antigravity 三家。截至 2026-11-30，历史里 46 条终端模式派发全部是验收测试，没有真实使用。

主流宿主已经自带同类能力：Claude 桌面端有 side session，T3 Code 有子线程（ADR-0121 已经让 T3 主线程的单独指派交给 T3 执行）。ADR-0113 定下 AgentNave 以 MCP 编排为主、托盘不长成第二个宿主，派生却要托盘承担驱动 TUI、判定回合、结算结果、管理进程的宿主职责。

内嵌终端里 Codex 的私有 `app-server` 推送（ADR-0105）是另一项只在 App 里才有的能力。去掉派生之后，它是终端里唯一还替 CLI 做事的部分。

## 决定

### 1. 去掉派生会话

- `start_agent` 去掉 `terminal` 参数，只剩后台执行一种方式。服务不再为托盘准备启动配置，不再读派生会话的原生日志来结算，`read_conversation` 也不再合并用户在终端里自己发起的回合。
- 托盘不再开派生终端，不再领取 `spawn-requests/`，不再判断派生回合或持有派生终端的隔离目录租约，也不再画派生办公室、派生行和 boss 旁的派生列表，左栏回到「项目 → agent」。
- 规则块和 Skill 里所有关于派生终端的措辞一并删除。
- 用户要的「不打扰主线、可以一起引导的独立 agent」交给宿主自己的能力，例如 Claude 桌面端的 side session、T3 Code 的子线程。AgentNave 不再另做一份。

### 2. 内嵌终端只当终端

- ADR-0103 的其余部分保留：在项目里开 CLI、真终端加皮肤、续接 boss 聊天、单活防重、别处打开时先确认、显示名取 CLI 会话名、终端与工作区按进程树对应、桌面聊天转交到终端，以及 ADR-0132 的「结束终端」。
- Codex 在所有平台都用 `--no-daemon` 启动和续接。托盘不再作为 `app-server` 客户端投递唤醒，App 内的 Codex boss 和普通终端里的一样，按回执的方式等待。
- 撤掉 `push/` 进程级文件，服务也不再按 App 进程祖先判断能否推送。回执 `next` 只按宿主和连接能力给出（ADR-0114、ADR-0131）。
- 未收结果的角标与通知保留，照旧只读 `inbox/`、只提醒用户、不写终端。`inbox/` 和服务包里的只读等待模块不变。

### 3. 旧数据

- 历史里已有的终端模式任务照常显示为普通任务记录；服务读取时忽略旧记录里的执行方式与轮次锚点字段，新记录不再有这两个字段。
- boss 用原生 `session_id` 续接一个旧的终端模式线程时，按后台任务续接；该线程若是宿主自己的 CLI，按宿主自有 CLI 的现行规则处理。
- 升级后，托盘删除自己配置目录里的派生启动配置；服务和托盘各自删掉自己写在数据根里的 `spawn-requests/`、`push/` 残留。用户仓库和会话记录都不动。
- 派生终端原来持有的隔离目录不再有托盘租约，按现有规则由 boss 释放，或由托盘手动删除、按规则自动清理（ADR-0085、ADR-0098）。

### 4. 对话界面交给宿主

- 托盘不做自绘对话界面，这一点仍按 ADR-0113 执行。
- ADR-0113 另立的聊天桌面端暂缓。需要对话界面时，用 T3 Code 这类现有宿主，AgentNave 作为其中的编排层。托盘继续负责办公室展示、组员与账号、设置、用量和语音。

## 取舍

- **不保留派生，也不降级成 herdr 那种松耦合的终端窗格。** 松耦合版（只看忙闲状态，结果读屏幕）能省掉结算这一块，但「主线和支线分在两个程序里」的问题还在，因为它仍然只对 App 内的 boss 成立。
- **不换成「后台员工跑完后在终端里打开」。** 这能保住事后插话，但需要新做入口。宿主自己的子线程或 side session 已经覆盖这个需求，暂不另做。
- **Codex 推送跟着去掉，App 内的 Codex boss 改为等待。** 代价是 App 内的 Codex 不再由托盘唤醒，需要自己等。换来的是内嵌终端不再依赖 Codex 的实验接口和双进程 wrapper，而且 App 内外的 Codex 行为一致。
- **暂缓另立的界面项目。** 照着 T3 Code 自己做，等于维护一个大型桌面端，fork 又跟不上上游的提交速度。先用现有宿主，等确实缺什么再评估。
