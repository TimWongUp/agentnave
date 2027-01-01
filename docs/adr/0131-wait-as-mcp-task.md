# ADR-0131：支持 MCP Tasks 的连接上，`wait` 以懒收取的等待任务运行

- 状态：已接受
- 日期：2026-11-28
- 修订：
  - [ADR-0082](0082-claude-long-wait-terminal-only.md)：撤回「不把 `wait` 实现为 MCP task」一条；Claude Code 桌面端与 VS Code 改由等待任务在后台等。
  - [ADR-0077](0077-claude-long-wait.md)、[ADR-0084](0084-claude-terminal-default-long-wait.md)：1500 秒长等待只用于没有任务能力的 Claude Code 终端会话。
  - [ADR-0067](0067-wait-270s-window-and-host-background-limits.md)：「上游 Python SDK 未发版 SEP-2663 服务端类型」不再妨碍服务端实现。
  - [ADR-0114](0114-tui-runtime-like-a-user.md) 第 3 节：收件方式表增加「支持 MCP Tasks 的 Claude Code」一行。
  - [ADR-0064](0064-dispatch-receipts-steer-to-wait.md)：回执 `next` 在任务连接上指向等待任务，派发与等待回执引导收取的原则不变。
- 补充：[ADR-0007](0007-wait-any-ready-subset.md)（任务结果与就绪子集等价，每项仍只交付一次、只消费写进回复的阻塞）、[ADR-0010](0010-launcher-relay-swaps-upgraded-server.md)（中继不变，`restart_safe` 计入租约有效的进行中等待任务）。
- 2026-12-04 修订：`start_agent(wait=true)` 在本次任务全部启动后，把「等本次任务」也转为任务，等齐或有任务要 boss 处理时完成，派发回执随结果交付（第 1、2 节与取舍）；Claude Code 是否接受任务受它自己的远程开关控制，终端 Claude Code 的「分开派」与其他宿主相同，`start_agent(wait=false)` 后用 `wait` 收（背景、第 1 节与取舍）；派发后的等待任务收齐时，已有别的等待任务在跟的句柄不再引导 boss 调 `wait`（第 6 节）。
- 2026-12-14 修订：明确区分「请求级 MCP Tasks 协议能力」与「宿主 UI 后台化／自动开新轮唤醒」两层边界。服务端继续按请求级能力协商（2026-07-28 + `io.modelcontextprotocol/tasks` + 非 T3）返回等待任务并保留续等、`already_waiting`、终态交付与 `tasks/cancel` 合同，但回执 `next` 与 `already_waiting` 不再对所有 Tasks 请求一律承诺「立即转后台且由 Claude Code 自动开新一轮」，改用条件化简短提示；在 Claude 环境显式关闭任务后台化（`DISABLE_MCP_TASK_BACKGROUND=1`、`CLAUDE_CODE_DISABLE_MCP_TASK_BACKGROUND=1`、`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`、`CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS<=0`）时明确提示任务可能留在前台直至返回（第 6 节）。
- 2026-12-14 修订：`wait(gather=true)` 的等待任务按整批等齐判断就绪（[ADR-0007](0007-wait-any-ready-subset.md) 2026-12-14 修订）；派发后的等待任务改用同一判据，任务或打分以异常失败终态结束也提前完成；收件箱事件补上未读组员提问（第 2 节）。
- 2026-12-26 修订：非 T3 Codex 在支持 MCP Tasks 的连接上，派发与等待任务回执 `next`（含整批续等与 `seq` 续号）在保留原任务协议陈述的前提下复用统一的简短条件化 `functions.exec`／`functions.wait` 提示（不改变任务协议，不把 300000 当作 `wait_seconds`，也不承诺自动唤醒；T3 专用路径（服务说明、后台监听与 Tasks 路径）及其他宿主不变）。
- 2026-12-26 修订：同一连接同一会话在已实际下发过同模式完整 MCP Tasks 等待指引后的连续 `wait(again=True)` 改发短锚点（保留 MCP wait task 协议事实、`before ending your turn`、省略 `ids`/`wait_seconds`、`seq` 递增、非 T3 Codex 的 `yield_time_ms=300000` 与 `cell_id` 防短查动作句及 `gather=true` 短标记），首发指引与协议行为不变；已发状态作为去重缓存不阻塞 `restart_safe`（丢后仅重发一次完整版）。
- 2027-01-01 修订：Claude 桌面端的请求没有声明 `io.modelcontextprotocol/tasks` 时，不再只剩前台 270 秒 `wait`，回执改给 [ADR-0114](0114-tui-runtime-like-a-user.md) 的只读监听命令，由 `Bash(run_in_background=true)` 挂后台（第 8 节）；声明了的请求不变。中继在连接回执里记下工具调用是否声明过 Tasks（第 5 节）。
- 补充见 [ADR-0149](0149-generic-decision-scorer.md)：`wait` 任务同步监视 `score` 打分任务句柄并在终态交付统计与结果路径。
- 沿用：[ADR-0116](0116-progress-stall-reminder.md)（到限只提醒）、[ADR-0117](0117-private-dispatch-without-skill.md)（随宿主变化的用法写进回执）、[ADR-0121](0121-t3-code-orchestration.md)（T3 主线程的后台命令等收件箱）。

## 背景

ADR-0082 否决把 `wait` 做成 MCP task，理由是 Claude Code 桌面端和 VS Code 不支持 MCP Tasks、终端 CLI 本来就会在两分钟后把阻塞调用转入后台。Claude Code 2.1.331 起，终端 CLI、Agent SDK、VS Code 与桌面端本地会话都支持 2026-07-28 协议的 `io.modelcontextprotocol/tasks` 扩展（SEP-2663）。是否声明这一扩展由 Claude Code 自己的远程开关决定，同一版本的不同会话可能有的声明、有的不声明；客户端按能力声明决定是否接受任务，之后按 `pollIntervalMs` 轮询 `tasks/get`，用户在 `/tasks` 里按 `x` 或 Claude 停止时发 `tasks/cancel`；它不用 `tasks/result`、`tasks/list` 与任务通知，也不在 VS Code、桌面端与 `claude -p` 里支持任务内的 `input_required`。

现状的代价：桌面端和 VS Code 的 boss 每次 `wait` 在前台阻塞 270 秒，用户插话要等它返回；终端 CLI 的 `wait(1500)` 先在前台阻塞约两分钟，单次调用还受条目 `timeout` 与 stdio 空闲超时约束。

`mcp==2.1.1` 的 `CreateTaskResult` 等类型仍是 2025-11-25 的旧形状，但 SDK 自带的扩展接口（SEP-2133）可以新增 `tasks/get`、`tasks/cancel` 方法、包住 `tools/call` 并在 `server/discover` 中声明扩展；2026 连接上非核心 `resultType` 原样发出。服务端用它即可实现，不必等上游。

## 决定

### 1. `wait` 与派发后的等待返回任务，派发本身照旧同步

- 派发与执行类工具（`start_agent`、`run_round`、`answer_prompt` 等）照旧同步完成派发。派发本身不做成任务：创建任务的结果没有 `content`，参数错误、启动失败、`not_started` 若要等到终态才送到 boss，boss 无从及时改派。
- `wait` 同时满足以下条件才返回任务：连接为 2026-07-28 协议；本次请求的能力声明含 `io.modelcontextprotocol/tasks`；`wait_seconds` 不为 `0`；不在 T3 主线程或子线程（T3 主线程沿用 ADR-0121 的后台命令）。显式 `ids` 的等待（会议、指定句柄）同样适用。
- `start_agent(wait=true)` 满足前两条且不在 T3 时，先同步完成派发；本次任务全部启动后，把「等本次任务」转为任务，派发回执（句柄、warnings、隔离目录、推荐）随终态一起交付。参数错误照旧报错；有任务没启动（启动失败、`native_seat`）时当场同步返回已启动和未启动的项，不建任务。Claude Code 对未声明 `readOnlyHint` 的工具按顺序执行同一条消息里的多个调用，不接受任务的会话里每个 `start_agent(wait=true)` 要等完才轮到下一个；因此各宿主的「分开派」都是 `start_agent(wait=false)` 派出后用 `wait` 收，「整批派」是一次 `start_agent` 带全部任务并 `wait=true`。
- 参数错误、未知句柄、`nothing_pending`、`already_waiting`，以及首次不阻塞扫描已有就绪项的情况，照旧同步返回。`run_round` 的派发后先等仍同步等 270 秒。
- 服务在 `server/discover` 中声明扩展，设置为空；`tasks/get` 与 `tasks/cancel` 只在 2026-07-28 协议上提供，其他协议得 `-32601`。

### 2. 懒收取：后台只判就绪，`tasks/get` 时才收

- 建任务时登记为该 boss 的阻塞等待，`already_waiting` 与托盘角标的语义与普通阻塞等待相同。
- 后台协程只按收件箱快照用的同一套事件（终态、待答弹框、组员提问、阻塞含 `progress_stalled`、待审、席位丢失）判断范围内是否有就绪项，不消费任何东西。
- 收到 `tasks/get` 且已就绪时，先撤掉阻塞登记，再按阻塞等待的返回形状（不附运行中正文尾部，`next`、`follow_up`、`seq` 照常）收取；收取结果与同步 `wait` 一致，缓存为 `completed`，之后重复轮询返回同一份。收取时发现其实没有就绪项，就重新登记、保持 `working`。
- 这样交付与 `tasks/get` 的应答是同一次：任务被取消、客户端不再轮询或进程退出时，结果都还留在收件箱里，下一次 `wait` 照常收到。
- 派发后的等待任务与 `wait(gather=true)` 的等待任务换一种就绪判断（整批等齐）：范围内工作全部结束；或任一运行中的任务／轮次有待答弹框、组员提问、待审、阻塞或席位丢失；或任一任务以 `failed`／`blocked`、轮次以失败、打分以 `error` 结束。只正常结束一部分时不收取。派发后的等待任务收取结果与同步的派发后先等同形状（派发回执带 `wait` 字段），整份按 8000 字节打包；`wait(gather=true)` 的收取结果与同步 `wait(gather=true)` 一致。
- 后台协程判断就绪用的事件包含未读的受控组员提问，组员提问能立即让等待任务就绪。

### 3. `tasks/cancel` 只取消等待

按 SEP-2663（2026-07-28）：

- 进行中的任务：停止后台判断、撤掉阻塞登记、置为 `cancelled`，返回空确认；不消费结果，不结束子代理，派发后的等待任务也一样。之后的 `tasks/get` 返回 `cancelled`。
- 已终态的任务保持原状态，同样返回空确认。
- 未知或过期的 `taskId` 返回 `-32602`。

### 4. 窗口、租约与清理

- 任务模式不套用 270／1500 秒窗口，`pollIntervalMs` 为 2000、`ttlMs` 为 `null`。创建满 2 小时后的下一次 `tasks/get` 无论有无就绪项都完成（无就绪项时 `reason=wait_elapsed`，boss 照 `next` 再等），只防孤儿任务。
- 轮询租约：超过 60 秒没收到 `tasks/get`，撤掉阻塞登记，防止失联的客户端让之后的 `wait` 一直得到 `already_waiting`；恢复轮询时若该收件箱没有别的阻塞等待就重新登记。租约失效且过了 2 小时的任务直接丢弃。
- 终态任务交付 10 分钟后清理；之后的 `tasks/get` 得 `-32602`，提示重新调用 `wait` 收件。宿主重连或 `--resume` 后旧 `taskId` 同样得 `-32602`；旧服务进程随 stdin 关闭退出，历史已落盘。

### 5. `restart_safe` 与中继

- 任务只存在服务进程内存。存在租约有效的 `working` 任务时，`restart_safe` 为假，中继不换进程；租约失效的任务不阻止切换，客户端恢复轮询时得到 `-32602`，再 `wait` 即可。
- 中继不拦截：`tasks/*` 当作普通请求透传，热切换复用的 envelope 已带客户端能力。
- 中继在 `connections/*.json` 里写 `tasks_declared: {"yes": n, "no": n}`，即本连接的 `tools/call` 中声明与未声明 Tasks 扩展的次数，不记能力内容、工具名或参数。宿主没把 `wait` 转后台时，先看这里。计数在中继进程里，换服务进程不丢，不计入 `restart_safe`；它随连接回执清理，宿主退出后不长期保留。

### 6. 回执与状态文字

- 回执 `next` 按本次请求有无任务能力选择；任务的终态回执用建任务时记下的能力。任务连接上的 `next` 只陈述协议事实并给条件化简短提示（「调用 `wait`，它以 MCP 等待任务运行；若宿主将其转后台则等宿主送回结果，否则在前台等其返回」），不再假定宿主必为 Claude Code 或必自动开新一轮；当 Claude 环境显式关闭后台化（`DISABLE_MCP_TASK_BACKGROUND=1`、`CLAUDE_CODE_DISABLE_MCP_TASK_BACKGROUND=1`、`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` 或 `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS<=0`）时，提示任务后台化已关闭、该等待任务可能留在前台直至返回。`already_waiting` 同样只陈述已有等待任务在跑、不要再开阻塞 `wait`（若宿主将其放后台则结束本轮），不承诺新轮唤醒。派发后的等待任务收齐时，其余未收的句柄若都有另一个进行中的等待任务在跟，`next` 同样使用 `already_waiting` 提示，不再要求调用 `wait`。
- `statusMessage` 只用状态图标与服务自有的成员称呼（ADR-0062 的 `spoken_name`，模型未记录时用 CLI 名），不带任务标题、提示词或输出。优先级：已就绪 > 待答弹框 > 疑似卡住 > 开会与干活。语言按服务进程的 locale：依次看 `LC_ALL`、`LC_MESSAGES`、`LANG`（`C`／`POSIX` 视为未设），macOS 都未设时读系统首选语言，`zh` 开头用中文，其余用英文；进程内缓存一次，不读托盘的私有偏好文件。

### 7. 不做

- 不用 `input_required` 承载 `answer_prompt`：VS Code、桌面端与 `claude -p` 遇到它会直接取消任务。
- 不提供 `tasks/list`、`tasks/result` 与任务通知；Claude Code 不用它们。
- 不删除 1500 秒长等待与托盘写入的 Claude 条目超时下限，留给不支持任务的 Claude Code 版本与关闭任务的环境。

### 8. 没有声明 Tasks 的 Claude 桌面端

Claude 是否声明扩展不由服务决定，同一版本的不同连接也会不同。桌面端没声明时 `wait` 只能在前台阻塞，用户也没有可靠的设置能改。因此按请求选择：

- 请求声明了 Tasks：照第 1～6 节，行为与文字不变。
- 没声明，且确认是 Claude 桌面端自己开的会话：回执 `next` 给 `inbox_watch` 命令，要求用 `Bash(run_in_background=true)` 运行，确认挂上后台才结束本轮；`start_agent(wait=true)` 直接返回回执，不先等 270 秒。启动被拒、失败或监听返回 `watch_unavailable` 时退回前台 `wait`。主管仍直接调用 `wait` 时照旧阻塞，因为它就是这条退路。
- 其他情况不变。

「Claude 桌面端自己开的会话」须同时满足：macOS；非 T3；`CLAUDE_CODE_ENTRYPOINT=claude-desktop`；没有显式关闭后台（与第 6 节同一组变量）；Claude Code 不低于 2.1.299；进程链是 `Claude.app` 主程序（可隔一层同包 `disclaimer`）直接启动 `claude`，再由它直接启动本服务。入口变量不能单独作准：在桌面会话的 shell 里跑 `claude -p` 或 SDK 会继承它，而桌面端的启动参数经环境传入，命令行里看不出是否交互。任一项读不到就走前台 `wait`。

服务说明在连接时生成，那时不知道后续请求是否声明，所以桌面端只多一句「回执给了监听命令就运行它，不调 `wait`」。

## 取舍

- **只让等待成为任务**：派发回执和 `cancel` 的含义不变，boss 的循环（派发、等、处理就绪项、再等）也不变，只是等的那一步在后台进行；派发后的等待任务只用于整批派，代价是成功派发的回执要到等齐才送达；分开派仍要多调一次 `wait`，换来不依赖宿主是否接受任务。
- **懒收取**：交付延迟最多一个轮询间隔（2 秒），换来取消与失联都不丢结果。后台直接收取虽然少一次扫描，但 `tasks/cancel` 晚于收取就会让已交付的结果永远到不了 boss。
- **租约失效不阻止换进程**：失联客户端不会无限期拦住升级；代价是它恢复轮询时要重新 `wait`。
- **按 locale 选语言**：服务不读托盘的私有偏好；代价是终端 `LANG` 与系统语言不一致时，以 `LANG` 为准。

## 考虑过的方案

- **派发工具直接返回任务（派发也在任务里做）**：见第 1 节，启动失败和 `not_started` 延迟到终态才送达；现做法先同步派发，只把等待转为任务，`tasks/cancel` 也只停止等待。
- **一个任务一直等到 `all_finished`**：待答弹框、待审与卡住提醒必须中途交给 boss，不能攒到最后。
- **让桌面端用户改设置来转后台**：无法替其他用户设置，见 ADR-0082 对 `CLAUDE_AUTO_BACKGROUND_TASKS` 的否决。
- **没声明时让 `wait` 立即返回监听命令**：监听起不来时就没有可用的前台等待了。
- **按宿主名或入口判断是否发任务**：客户端已在每次请求里声明能力，按声明判断不会误判版本；只排除 T3，因为那里已有验证过的后台命令方案。
