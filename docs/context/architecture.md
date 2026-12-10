# 架构与边界

本文仅记录**不可由静态检查推导的所有权、安全边界与跨进程合同**；参数、字段、路由、常量与错误文本以代码、MCP Schema 和测试为准，取舍背景见 [docs/adr/README.md](../adr/README.md)。

## 所有权划分

- **Manager（boss）**：目标解释、任务拆解、模型/工位选择、并行与重试决策、会议审核、结果综合、隔离目录决策与合入。AgentNave 不内置 DAG、调度器或自动重规划。
- **AgentNave 服务**：Provider 进程树启动与取消、入口默认值与权限档位套用、终态归一化、进程内 Invocation 与打分任务句柄、会议轮次、受限工作区内本地图片、音频、视频与 PDF 批量打分、SQLite 会话历史与数据根自动清理、受管隔离目录生命周期。
- **托盘 App（`apps/tray`，独立进程）**：宿主接入与 Skill/规则块维护、多账号目录、会话只读展示（仅同锁改名/删除）、Git/PR 只读状态、内嵌 PTY 终端、本机用量统计与订阅额度（查询返回时写数据根 `quota.json`）、数据根 `scores/` 打分任务的只读展示（含按服务记录的身份播放被打分的视频）、语音播报、应用与服务版本更新；普通页面不调 MCP，仅 Bot 房间与记忆页可按需通过受控本地 STDIO 私有通道（`AGENTNAVE_TRAY_PRIVATE_CLIENT=1`，子进程环境自动剥离，预览模式禁止启动）调用隐藏的 `run_bot_room` / `bot_memory_action`。运行记录失去活跃证据时仅展示标记中断，**绝不回写历史**。
- **Provider CLI**：安装、认证、原生配置、原生权限边界与原生 Session。

## 核心进程与 MCP 合同

- **`restart_safe` 合同**：中继热切换依赖服务 `restart_safe` 与在途请求共同判定。持有会话锁、未落盘回写、未送达终态、有效租约等待任务、运行中的打分任务（终态已落盘并释放内存，不再挡热切换）、已开始上传但远端文件尚未删除完的媒体对象（任务取消或结束后也算）、待执行轮间队列、在途实时投递、待保存的投递记录，或**任何新增进程内易失状态**，都必须令 `restart_safe` 返回 `false`（可安全冷启动的保留期空闲进程及其休眠通道槽位、丢后仅多补发一次的上下文去重缓存与已失效等待任务除外）。
- **严格 Schema 与错误分级**：MCP 入参禁止未声明参数（整批拒绝不静默丢弃）；调用方可修错误返回带指引的 ToolError；Provider 业务终态尽量保全输出与原生 `session_id`。
- **工作区归属与隔离边界**：派发/收件/续接/转发严格绑定确定 `manager_session_id`（磁盘只存哈希，不跨工作区串用）；转发与交接来源工作区单向、不传递，且内容对接收方始终标注为**数据边界而非指令**。
- **单向编排与受控通道**：每次派发附用户口吻单向约束（依赖模型遵守，不构成安全边界），除用户在 Bot 房间发起的那一轮外，都说明这是派来的任务、不要写用户的共享记忆；子代理绝不接入主 AgentNave MCP，仅经进程私有薄 Sidecar 或 File-Drop 使用 4 个纯数据原语（绑定了 Bot 记忆目录的 invocation 另开放只读 `recall-memory` 原语，查这只 Bot 的私域日志，读得到通用记忆时连同记忆根下除 `bots/` 外的 `.md`；团队名单非空且未到第 3 层的 Bot 另开放单向 `dispatch` 原语，下级没有 `ask`，见 ADR-0144 §8；内置总管 `steward` 在单聊中另开放只出提议卡不落盘的 `propose-bot` 原语，其名单自动等于除总管外的全部 Bot、不含工位，见 ADR-0147），凭据仅走子进程私有环境（`AGENTNAVE_WORKER_AUTH`，绑定到保活进程槽位），回合结束即停用绑定并在进程退出或非保活运行终态彻底销毁（见 ADR-0146）。实时 `steer` 仅在 Adapter 显式声明支持且无待答原生弹框时投递；未声明支持的 CLI 由服务停轮并在同一会话带消息重开一轮。Codex 桥接进程在轮次终态前发出 `agentnave_steer_ack`、轮间保持静默；Claude 交互 helper 在无弹框且首条任务已确认后经 PTY 投递、按 transcript 正文匹配发出 `agentnave_steer_ack` 并追踪入队子回合至终态；Antigravity ACP helper 在无待答弹框且回合活跃或等待后台任务时发新 `session/prompt` 接管（不发 `session/cancel`）并发出 `agentnave_steer_ack`、暖池轮间静默丢弃迟到控制帧。Pi RPC helper 以 `prompt` + `streamingBehavior="steer"` 投递、按 Pi 的 `success:true` 回执发出确认（见 ADR-0148）；CodeBuddy 以 stream-json 输入直接写原生 `steer` 控制帧，依 `control_response` 判定送达或拒绝，`result` 后由服务停止进程。
- **生命周期与并发**：Invocation 仅存进程内存（不跨重启恢复），`wait` 返回就绪子集；无总运行时限，停止靠显式 `cancel`。原生会话锁禁止并发续接与跨工作区/跨账号续接；同时运行上限与单账号并发上限仅在接纳时检查。
- **入口默认值与权限档位**：默认值、工位配置与权限档位只在服务入口套用、不下沉到 Adapter（唯一例外：DeepSeek 官方路由恢复已存认证）；显式参数优先且受模型池校验，超出直接拒绝不静默替换；显式传任一权限键时该 CLI 整档不套用。
- **T3 Code 混合路由**：服务区分 T3 主/子线程；开启 T3 编排的主线程用选位交 T3 委派且不入 AgentNave 历史（已配置 Bot 时照常公布并放行 `start_bot`，由服务在干净账号中启动并写入历史；`send_to_agent` 仅操作这些调用及其排队续接，只开会档同样适用；`score` 照常放行）；子线程在调用入口硬拒选位、打分（`score`）、派发（含 Bot）、开会、交接、运行中发送与事实板写入。
- **对外调用与本地文件读取边界**：服务对外的模型请求一律经通用打分器（决策模型）发出，目前使用方为选工位与 `score` 批量打分，不主动抓取任意网址（`kind="url"` 一律拒绝）；生图由所选 CLI 自行完成。`score` 默认来源按「显式 `source` → `settings.json` 中 `scorer.default_source` → `decision-seats.json` 决策来源」决定（不自动切源）。`score` 仅可读取调用方声明的工作区 `cwd` 或 `settings.json` 中 `scorer.allowed_dirs`（最多 20 个有效允许目录；`cwd` 仍必填且校验规则不变）内的本地文件：图片（PNG、JPEG、GIF、WebP 完整魔数签名）内联发送；音频、视频、PDF 只交 `gemini` 来源，按文件头识别格式且须与声明的 `kind` 一致，经 Gemini Files API 可续传上传（上传地址须与 API 同协议同主机）、轮询到 `ACTIVE` 后按 URI 打分，用完即删远端文件——**工作区与允许目录均不是沙箱，服务只拦过宽目录和拒绝名单**：在任何 `stat`/`realpath` 前先将 `/` 归一为 `\` 并经 `ntpath.splitdrive` 按语法拦截 Windows UNC（含混合斜杠）、设备命名空间（`\\?\`/`\\.\`/`\??\`）、NTFS 备用数据流、保留设备名（含上标 `COM¹`–`COM³`/`LPT¹`–`LPT³`）与末尾点/空格组件；随后统一按文件身份 `(st_dev, st_ino)` 逐级向上校验过宽目录（文件系统根、macOS 数据卷根、主目录及其上级、盘符根、UNC 根；`allowed_dirs` 中命中过宽或拒绝名单的条目在服务端直接忽略，托盘保存时拒绝）、工作区/允许目录归属与拒绝名单（当前数据根与默认 `~/.agentnave`、托盘 `accounts.json` 已登记外部账号目录、外部 Bot 目录、配置的记忆根、`~/.ssh`/`~/.gnupg`/`~/.aws`/`~/.codex`/`~/.claude`/`~/.gemini`/`~/Library/Keychains` 等凭据目录及密钥文件），`data_dir`/`accounts.json` 不可读或损坏时宁拒勿放；读取前再次完整校验并用同一路径字符串加 `O_NOFOLLOW | O_NONBLOCK`（POSIX）打开，图片有界读入、媒体从同一 fd 分块上传，报错只回显调用方传入路径（中间父目录竞速替换属护栏已知局限，见 ADR-0149 §5）。

## 用户仓库与数据根跨进程合同

默认数据根 `~/.agentnave`（`AGENTNAVE_DATA_DIR` 覆盖）。跨语言共享配置由 `tests/fixtures/app-files/` 双端黄金夹具共验。

- **用户仓库唯一写入边界**：仅限主工作树根 `.agentnave-worktrees/`、`info/exclude`、`agentnave/` 受管分支、git 公共目录下 `agentnave/` 锁与租约，以及受管隔离目录下排除的 `.agentnave-attach/` 与 `.agentnave-mail/`。检查与删除绝不触发 git hooks/filter/fsmonitor，不进入嵌套仓库。
- **SQLite 锁与迁移**：`agentnave.db` 每会话一把跨语言 OS 锁（托盘改名/删除同锁，工作区批量清理除外）；`agentnave.db`、`worktrees.db`、`mail.db` **仅服务执行 schema 迁移**，托盘遇旧库只读展示并提示重连。
- **共写与隔离边界**：
  - `settings.json`（含 `max_running`、`history_retention_days`、`account_concurrency` 与 `scorer` 的 `default_source`/`allowed_dirs`）：由托盘独占写入并经双端黄金夹具共验，服务只读；其中 `scorer` 单独校验，损坏或含已退役来源时服务仅拒绝 `score`、托盘仅按默认值展示并在「打分器」一节报错，两端均不作废其他设置（托盘保存其他字段时会删去坏掉的 `scorer`）。`memory`（ADR-0151）同样单独校验、坏了不连累其他设置：`root` 为绝对路径或 `null`（默认 `~/.agentnave-bots`），`apps` 为 `{boss 宿主行 id: bool}`，存托盘算好的每行实际开关；默认值只在托盘维护，服务读不到某行时按关闭处理。
  - `provider-health.json`：**服务与托盘同锁共写**，认证按账号、配额按额度组冷却；顶层另记服务在 `clear_provider_cooldown` 时写下的额度清除时间（`quota_cleared`），托盘改写时原样保留。
  - `quota.json`：**托盘独占写入、服务只读**。托盘每次额度查询返回时整份原子替换（失败的账号不写，预览版不写），无查询不写；服务读不到、版本不对或字段坏掉都按没有快照处理，只把已用满且重置时间晚于现在的窗口当作不可用（见 ADR-0150）。
  - `seat-picks/`：每次选位一行的 `seat-picks/<本地日期>.jsonl` 由**服务独占追加、托盘只读**，只含任务摘要，不含完整提示词、密钥或登录信息；要调决策模型的选位先写一行 `running`，出结果后再写同一 `id` 的结果行；写失败只记日志，固定只留最近 7 天（按日文件整个删除，不跟 `settings.json` 的历史保留天数）。
  - 托盘协议写操作一律要求 `X-AgentNave-Action: 1`；不开放非约定监听端口（除 ChatGPT 登录临时回环与 macOS 带令牌视频回环）。
  - `~/.agentnave-accounts/<provider>/<id>` 位于数据根外，卸载不自动删外部已登记目录；干净账号只建目录，不同步接入、规则块与 Skill；它与登记的原账号共用单账号并发计数和配额冷却。
  - `bots.json`、`bot-rooms.json` 存数据根且由双端黄金夹具共验；`bots.json` 顶层含 `steward_enabled`（默认真）并保留内置总管 id `steward`（不进 `start_bot`、`list_members`、群聊房、其他 Bot 的 `team` 与 `lead_bot`，总管自身 `team` 须为空；托盘用 `steward-offers.json` 保证同一 `offer_id` 仅创建一次，见 ADR-0147）。Bot 资产与通用记忆位于数据根外的记忆根（`settings.json` 的 `memory.root`，默认 `~/.agentnave-bots`），每只 Bot 的家目录一律推导为 `<记忆根>/bots/<id>`（结算时按当时的记忆根重新推导），`bots.json` 不再存目录、改存 `memory` 开关（默认真，见 ADR-0151）；清历史与卸载默认保留。旧 `bots.json` 里的 `dir` 由托盘启动时迁移一次（旧目录存在且新位置空着才移过去并删掉 `dir`，否则保留 `dir` 下次再试；预览版不迁移），服务读到 `dir` 一律忽略。Bot 人设与私域记忆由服务经独立 `bot_context` 字段注入；任务成功后由服务在数据根跨进程锁内脱敏、读取、比对后直接写入私域档案与日志，读取后文件被改过就放弃这次写入并在回执说明（不排队重试），没有待审队列；`记忆[全局]` 只在用户在 Bot 房间发起的那一轮、且这只 Bot 开着记忆时接受，只收日志写入，标 `[stated]` 追加到 `<记忆根>/inbox.md`，任务、下级 Bot、导入与被下级结果叫醒的房间轮一律丢弃；长期 Bot 房间以 `host = "bot-room"` 豁免按天数自动过期清理。
  - **通用记忆（ADR-0151）**：`<数据根>/memory-l0.md` 是**托盘独占写入、服务只读**的完整常驻块（L0，不含标记）；文件不存在或为空即当没有。只有干净账号的运行才附 L0：经 boss 宿主派发须该宿主在 `memory.apps` 中打开（Bot 及 Bot 派出的工位还须这只 Bot 开着记忆），托盘私有通道发起的派发只看这只 Bot 的开关；服务把它放进请求的 `memory_context`，与 `bot_context` 一起标为数据边界、按原生会话去重发送。`<数据根>/memory-history/` 存按行改动历史，**服务独占写 `bot-<id>.jsonl`、托盘独占写 `general.jsonl`**，每行 `{"at": ISO8601 UTC, "by": "task:<id>|room:<id>|import:<id>|app|…", "file": 相对记忆根的路径, "added": [行], "removed": [行]}`，写完只留 90 天内、最多 1000 行，预览版不写；服务追加到 `inbox.md` 的通用记忆行由托盘盯文件记历史，服务不另记。
  - `scores/`：每个 `score` 任务的逐行结果 `scores/<score_id>.jsonl` 与约 1 秒增量更新的实时状态 `scores/<score_id>.json` 由服务独占写入，不进 SQLite；服务正常退出或崩溃重启后将未完成任务标为 `interrupted` 并保留已写结果，不做跨重启续跑，但热切换后 `wait(ids=[score-...])` 在严格校验编号格式后可回读磁盘终态；非运行中文件按 `settings.json` 的历史保留天数由服务自动清理。托盘「打分」页只读这些文件（仅 GET，只认 `score-<12 位小写十六进制>` 的普通文件、不跟符号链接，逐行读取并设大小上限，细节见 ADR-0149 §6），绝不写入、不发起或取消任务。除数据根外，托盘还只读一种文件：视频结果行 `object.file` 记录了服务上传时打开的那个文件的身份（绝对路径、大小、`mtime_ns`、`dev`/`ino`、MIME，只写进 JSONL，不进 `wait` 回执），托盘以 `O_NOFOLLOW` 打开该路径，核对身份一致（修改时间按整秒比较；Windows 只比大小与修改时间）后按 HTTP Range 每次最多返回 4 MiB 供页面播放，不一致返回 409；托盘不另立可读目录规则。
  - **预览版（`AGENTNAVE_PREVIEW`）**：只读正式数据根，**拒绝一切改写正式数据根、宿主配置/Skill、账号生命周期、更新与清理的操作，且绝不读取正式 `decision-keys.json`**；偏好/`usage.db`/语音写入独立预览目录（已知例外：内嵌终端内启动的 CLI 仍连正式服务）。
