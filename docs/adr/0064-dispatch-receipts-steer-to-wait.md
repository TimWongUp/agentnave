# ADR-0064：派发回执引导收取，可选派发后先等

- 状态：部分修订
- 日期：2026-11-07
- 由 [ADR-0131](0131-wait-as-mcp-task.md) 修订：支持 MCP Tasks 的连接上，回执 `next` 指向转入后台的等待任务；引导收取的原则不变。
- 回执 `next` 的收件方式按宿主自唤醒能力选择，由 [ADR-0114](0114-tui-runtime-like-a-user.md) 修订。
- 推送边界由 [ADR-0104](0104-in-app-boss-push.md) 修订：App 内可推送的 boss 可由 App 提示收件，App 外保持原等待方式。
- 修订 ADR-0007：等待仍由 boss 主动发起，派发调用可以顺带等一次。
- 2026-12-04 修订：`start_agent(wait=true)` 改为等齐本次的全部任务，有任务要 boss 处理时提前返回；支持 MCP Tasks 的 Claude Code 上转为后台任务（[ADR-0131](0131-wait-as-mcp-task.md)）。
- 2026-12-15 修订：`start_agent(wait=true)` 定位为「一次派齐且派完即等齐本批」的快捷方式，与 `start_agent(wait=false)` + `wait(gather=true)` 解耦；在已核实后台 `inbox_watch` 能力的非 T3 宿主（Grok CLI、CodeBuddy 交互 CLI、macOS DeepSeek 桌面版）以及确认开启后台 `wait` 的非 T3 Antigravity（交互 `agy` CLI 与 macOS `Antigravity.app >= 2.40.1`）上，`start_agent(wait=true)`／`start_bot(wait=true)` 不在前台同步等 270 秒，直接返回派发回执并由 `next` 给出后台监听命令或后台 `wait` 引导（仅收件箱剩余未交付项全属本批时带 `--gather` 或 `gather=true`；取舍为复用全收件箱监听／等待，若等待期间用户插话新派任务，会并入本次等待直至全部正常结束或遇决策／异常，与 `wait(gather=true)` 一致）；本批已收齐或仍有本批之外未交付工作时，回执 `next` 回退普通等待，不扩大等待范围（见 [ADR-0007](0007-wait-any-ready-subset.md) 2026-12-15 修订）。

结束结果只能由 `wait` 收取（ADR-0007），boss 漏掉 `wait` 就会在任务还在跑时结束回合。真实使用中多个模型出现过这种情况：派发回执只写 `running`，模型把它当成会自动回报的后台任务；`unreceived` 只附在下一次派发回执上，模型不再调用时没有机会出现。同类应用（Paseo、t3code、Cindy、Lody）托管 boss 会话，能在子任务结束后把结果注入 boss 并唤醒它；AgentNave 挂在用户自己的宿主上，没有这条通道，各宿主的推送能力也不一致，所以不依赖推送。

派发回执在仍有待收结果时带 `next`，写明结束回合前先 `wait`；`wait` 返回时若仍有待收句柄，同样带 `next` 要求再次等待。这是模型做决定时一定会读到的位置，比只写在 Skill 中可靠。

`start_agent` 和 `run_round` 提供可选的 `wait`：为真时派发后最多等 270 秒，并在回执的 `wait` 字段返回结果。`run_round` 的收取语义与单独调用 `wait` 相同；`start_agent` 等到本次任务全部结束才返回，中途有任务提问或受阻时提前返回，有任务没启动时不等（在已核实后台 `inbox_watch` 能力的非 T3 宿主及确认开启后台 `wait` 的非 T3 Antigravity 上不阻塞前台，直接返回派发回执并在 `next` 中给出带 `--gather`／`gather=true` 或普通等待引导）。它默认关闭，派发仍立即返回；适合一次派齐且派完立即等齐本批（在 Claude Code、Codex 等宿主可省去额外一次 `wait` 调用与工具搜索，支持 MCP Tasks 时按 ADR-0131 转为等待任务），而在仅对 `wait` 启用后台化的 Antigravity 宿主、以及需要「先派出去、boss 继续处理其他工作或分次派发后再等齐」的场景，推荐用 `start_agent(wait=false)` 配 `wait(gather=true)`；逐个尽快处理或混跑时用 `start_agent(wait=false)` 配普通 `wait`。

App 写入宿主全局规则的编排段落加入同样的收取要求（ADR-0037），让每轮都可见；自定义规则不改写。

不做：托管 boss 会话或依赖某个宿主的推送通道；在托盘提示未收取结果。宿主 Stop 钩子能拦住结束回合，但各宿主的信任和入参不同，另行决定。

## 修订：收口时补待跟进清单

- 日期：2026-11-18

`unreceived` 只覆盖还没交付的结果；已被某次 `wait` 交付的 `failed`／`blocked` 任务和席位、还没释放的隔离目录，之后没有任何回执再提，多路派发、多次 `wait` 后 boss 容易漏掉。`unreleased_isolation_count` 只在派发回执出现，且按工作区累计存量计数，不适合放进 `wait`。

不收件的 `wait` 收口时（不带 `ids`、`all_finished=true`，含 `nothing_pending`），回执补 `follow_up`，只列早先已交付、当前仍需 boss 处理的项：

- 任务终态为 `failed`／`blocked`，且同工作区没有同一原生 `session_id` 的更新任务（续接即视为已处理）。
- 已结束轮次中仍为 `failed`／`blocked` 的席位，或整轮 `failed`。
- 本进程交付过、未被自动释放、登记仍在且无任务占用的隔离目录。

边界与去重：账本只在服务进程内存，按工作区记录，只记 `wait` 已交付的项；重启即清空，与 Invocation 不跨重启一致。清单按当前状态重算，每项最多出现一次，报过即移出；同一回执的 `updates` 已带的结果不重复列，显式 `ids` 的 `wait` 只记账、不出清单。`cancelled` 是 boss 自己的动作，不列。接手只建关联（[ADR-0099](0099-handover-links-workspaces.md)），账本跟着原工作区走，接手的 boss 不收到。清单最多 20 条，超出的留在账本，`follow_up_omitted` 给出剩余条数，下次收口再列；隔离目录正被租约占用时也留着，空闲后再列。

取舍：换工位或另起线程重派无法确定性关联到原失败项，仍会报一次，所以措辞只说「仍是失败」，不说「未处理」；不为此引入按提示词或角色的猜测匹配。不做后台监控、定时器和自动重跑。
