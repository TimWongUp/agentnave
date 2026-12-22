# ADR-0149：决策模型做成通用打分器，供 agent、选工位与记忆分类共用

- 状态：部分修订
- 由 [ADR-0150](0150-seat-pick-records-and-quota-aware-candidates.md) 修订：第 6 节「打分」页新增「选位」视图，只读数据根 `seat-picks/`；`score` 工具描述补充 `agentnave-score` Skill 指针见 [ADR-0161](0161-t3-sub-boss-specialist-and-routing-skill.md)。
- 日期：2026-12-09
- 修订 [ADR-0087](0087-decision-model-recommends-seats.md)：决策模型不再只为选工位服务。客户端接口原先是"一段输入加候选项，返回选择和概率"，改为"一份共享输入加一组命名问题"，题型有是/否、单选、打分三种。选工位成为打分器的使用方之一，发出去的请求与改动前逐字相同。
- 修订 [ADR-0123](0123-multi-decision-model-providers.md)：
  - 新增 Perplexity 云端来源，移除本地来源 `ollama`（用户的决定）。
  - 三套协议原先只用单选子集，现在扩到三种题型。
  - 各来源的能力（单次请求的题数上限、可接受的模态）集中在一处。
  - 超时可以按调用传入，默认仍是 20 秒。
  - "调不通不跨平台回落"和"网络失败重试一次"不变。
- 修订 [架构文档](../context/architecture.md)「对外调用唯一边界」「`restart_safe` 合同」「T3 Code 混合路由」与「用户仓库与数据根跨进程合同」：服务对外的模型请求一律经打分器发出；新增工作区受限本地图片读取边界与数据根 `scores/` 产物。
- 第 2 期修订与补充：
  - [ADR-0002](0002-lightweight-cli-subagent-adapter.md)、[ADR-0003](0003-agent-only-stdio-mcp-server.md)：服务会读取允许工作区内的本地图片，按来源并发上限调用通用打分器。
  - [ADR-0024](0024-consolidated-tools-and-private-review.md)、[ADR-0137](0137-rule-block-budget-and-on-demand-members.md)：新增 `score` 工具；用法说明留在工具描述与回执中，不进入规则块；`wait` 与 `cancel` 同步接受 `score_id`。
  - [ADR-0067](0067-wait-270s-window-and-host-background-limits.md)、[ADR-0131](0131-wait-as-mcp-task.md)：打分任务走现有 `wait` 窗口与 MCP Tasks 等待机制。
  - [ADR-0121](0121-t3-code-orchestration.md)：T3 主线程可调用 `score`；T3 子线程在调用入口硬拒绝 `score`，工具列表与主线程保持一致。
  - [ADR-0046](0046-service-history-retention.md)：数据根 `scores/` 下的打分结果与状态文件沿用 `settings.json` 的历史保留天数自动清理（运行中任务豁免）。
- 第 3 期修订与补充：
  - [ADR-0113](0113-chat-desktop-split-out.md)、[ADR-0139](0139-remove-derived-sessions-plain-terminal.md)：托盘新增只读「打分」页。它是数据视图，不是对话视图，不发起任务，不为托盘增加宿主职责。
  - [ADR-0144](0144-bots-on-clean-accounts.md)：「打分」页只读数据根 `scores/`，不走私有 STDIO 通道，也不调用 MCP。
- 第 4 期服务端部分（4a）修订与补充：
  - [ADR-0002](0002-lightweight-cli-subagent-adapter.md)、[ADR-0003](0003-agent-only-stdio-mcp-server.md)：服务也读取允许工作区内的本地音频、视频与 PDF，经 Gemini Files API 上传后打分，用完删除远端文件。
  - [架构文档](../context/architecture.md)「对外调用与本地文件读取边界」：补媒体上传的做法与边界。
- 第 4 期托盘部分（4b）修订与补充：
  - 本篇 §4：视频结果行的 `object` 额外记录服务上传时打开的那个文件的身份（`file`），只写进 JSONL，`wait` 回执与 `top` 预览不出现；原先写的"只记调用方传入路径，不记真实路径"对视频行不再成立。
  - 本篇 §6 与 [ADR-0144](0144-bots-on-clean-accounts.md)：托盘「打分」页除数据根 `scores/` 外，还只读服务记录过身份的那一个视频文件，按身份核对后分段返回，供页面播放和拖动进度；托盘不另立"哪些目录能读"的规则。
  - [架构文档](../context/architecture.md)「数据根 `scores/`」：补托盘按身份只读视频文件的边界。
- 第 5 期修订与补充：
  - [ADR-0002](0002-lightweight-cli-subagent-adapter.md)、[ADR-0003](0003-agent-only-stdio-mcp-server.md) 与 [架构文档](../context/architecture.md)「对外调用与本地文件读取边界」「共写与隔离边界」：托盘在设置中新增独立「打分器」一节，将默认来源（`scorer.default_source`）与允许目录（`scorer.allowed_dirs`，上限 20 个）写入 `settings.json`；服务端读取并校验后，默认来源在未显式传 `source` 时优先于决策模型配置生效，允许目录以与 `cwd` 相同的 `(st_dev, st_ino)` 身份链与拒绝名单加入本地文件读取范围。
- 第 6 期修订与补充（打分可读性）：
  - 本篇 §3：`score` 新增必填任务标题 `title`，检查项新增可选短标签 `label`（均不超过 48 列，超长拒绝不截断）；`score` 题的档位全是纯数字时服务端直接拒绝。
  - 本篇 §4：新增只写一次的检查项元信息文件 `scores/<score_id>.checks.json`；状态文件记 `title`；JSONL 结果行在原英文 `reasons` 之外新增结构化原因 `why`。
  - 本篇 §6：托盘显示任务标题与检查项短标签，直方图按理论档位绘制，门槛滑条默认停在 `min_score`，按 `why` 把原因翻成人话（托盘实现随后续托盘改动落地）。
  - [架构文档](../context/architecture.md)「数据根 `scores/`」：补 `scores/<score_id>.checks.json` 的跨进程合同。
- 第 7 期修订（2026-12-17，精简打分边界）：
  - 撤除第 5 期的设置页「打分器」一节及 `settings.json` 的 `scorer` 对象（`default_source`、`allowed_dirs`）：`score` 选源改为「显式 `source` → 决策模型配置」；旧文件里残留的 `scorer` 两端都静默忽略，托盘下次保存设置时删掉它。
  - 本篇 §5：去掉 `cwd` 与允许目录的白名单门槛，`cwd` 只在传相对路径时需要；拒绝名单收窄为数据根、默认 `~/.agentnave`、`~/.ssh`、`~/.gnupg`、`~/Library/Keychains`，不再按文件名、后缀、其他点目录或 `accounts.json`/`bots.json`/记忆根拦截。文件头魔数校验保证读进来的只能是媒体。
  - 新增内置 `agentnave-score` Skill：决策模型就绪时托盘把它装到已接入宿主，不再就绪时移除 App 自己的副本（见 §3）。
  - [ADR-0123](0123-multi-decision-model-providers.md)：TypeSafe 默认模型改为 `jev-1.16.0`，OpenRouter 默认模型改为 `liquid/d1.3-ultra`。
  - [ADR-0002](0002-lightweight-cli-subagent-adapter.md)、[ADR-0003](0003-agent-only-stdio-mcp-server.md) 与[架构文档](../context/architecture.md)「对外调用与本地文件读取边界」「共写与隔离边界」同步。
- 第 8 期修订（2026-12-22，`score` 支持 JSONL 清单文件 `items_path`）：
  - 本篇 §3：`score` 新增可选 `items_path`，与内联 `items` 二选一互斥，避免主模型把大批文本对象逐字写进 MCP 工具入参；绝对路径不需 `cwd`，相对路径（以及清单内带相对 `path` 的媒体条目）仍按 `cwd` 解析。
  - 本篇 §5：`items_path` 复用同一套四条路径底线（Windows 语法拦截、数据根与系统凭据拒绝名单、`O_NOFOLLOW | O_NONBLOCK` 打开、`fstat` 普通文件校验与 16 MiB 上限），并以严格 UTF-8 JSONL + `ScoreItemInput`（`extra="forbid"`）充当结构化校验，拒绝 `.env`、代码与普通文档，报错不回显文件内容与真实路径。
  - 内置 `agentnave-score` Skill 同步补充 `items_path` 用法、临时数据落系统临时目录的约定，以及对磁盘既有文件传入前的范围与隐私核对要求。
  - [架构文档](../context/architecture.md)「对外调用与本地文件读取边界」同步。
- 本篇分期落地。各期落地时，在被修订的 ADR 头部补注；第 1 期修订 0087、0123 和架构文档，第 2 期修订 0002、0003、0024、0046、0067、0121、0131、0137 和架构文档，第 3 期修订 0113、0139、0144 和架构文档，第 4a 期修订 0002、0003 和架构文档，第 4b 期修订 0144 和架构文档，第 5 期修订 0002、0003 和架构文档，第 6 期只修订本篇和架构文档，第 7 期修订 0002、0003、0123 和架构文档，第 8 期修订本篇和架构文档。

## 背景

决策模型这一类接口只做判断、不生成文字，输出不计费。ADR-0087 和 ADR-0123 只拿它给 boss 选工位。用户要把它做成通用打分器，要求是：

- 打分过程和统计要能实时看到。参考的是一段公开演示：对 160 个视频片段各做 9 项检查，网格里逐格出结果，被淘汰的格子标上原因，最后留下前 7 名，全程显示判断次数和累计花费。
- 能处理文字，以及图片、音频、视频、PDF。
- agent 能把它当工具调用，用来筛选信息或打分。
- AGN 自己的选工位，以及后面的记忆分类，用同一套。

调研结论（2026-12-09，均出自官方文档；URL 见"参考"）：

- Google、OpenAI、TypeSafe、Perplexity、OpenRouter 的请求结构一致，都是"一份共享输入加多道带类型的题"。是/否、单选、打分三种题型各家都有。
- 只有 Gemini 能接收音频、视频和 PDF，并且能在同一个请求里混用。TypeSafe、Perplexity、OpenAI 只到图片，OpenRouter 取决于具体模型。
- 各家都没有提供"实时看打分过程"的官方接口或组件，只有试玩页、演示面板和命令行报表。
- 各家反复推荐的做法：
  - 每个对象一次请求，要问的题全挂上；
  - 题目拆到最小，组合交给代码；
  - 概率与把握度同时设门槛；
  - 有序判断用打分、无序分类用单选、过门槛用是/否；
  - 拒答、缺字段、类型不符都当"没回答"，不能当"否"；
  - 不同请求之间的单选概率不能直接比大小。
- 没有成熟的通用打分器开源产品。界面上值得借鉴的有：
  - FiftyOne（Apache-2.0）：媒体网格、直方图、门槛滑条；
  - promptfoo（MIT）：通过率和分数直方图；
  - Inspect AI（MIT）：结果逐条实时出现；
  - yt-decision-scout（MIT）：缩略图角标，调权重时只在本地重算。

## 决定

### 1. 一套打分引擎，放在服务里

- **请求**：一份共享输入，加一组命名问题。问题的键名取各家规则的交集。题型有三种：
  - 是/否：带指令；
  - 单选：带指令，以及"选项 id → 说明"；
  - 打分：带指令，以及有序档位。
- **答案**：
  - 是/否：返回概率、把握度；
  - 单选：返回选中项、各项概率、把握度；
  - 打分：返回分数，以及可选的各档概率、把握度。
- **失败**：
  - 整个请求失败就报错；
  - 某一题答坏、被拒答、缺字段或类型不符，只让这一题成为错误，并且按"没回答"处理。
- 选工位专用的东西都留在选工位一侧：指令、4000 字截断、`[seatN]` 标记、候选说明。
- 以后的记忆分类也是这套引擎的使用方。

### 2. 来源与能力表

- **来源**：原有的 `gemini`、`openai`、`typesafe`、`openrouter`、`custom`，再加云端的 `perplexity`（要密钥）。
- **不支持本地决策模型**（用户的决定）：移除 `ollama` 来源。仍写着 `ollama` 的 `decision-seats.json` 照常读取，工位照常可用；所有决策模型调用（选工位、打分）都以 `config_error` 拒绝，提示到 设置 → 编排 → 决策模型 重新选择，绝不改用别的来源；设置页显示为未选来源，选定并保存后才写回，保存 `ollama` 仍被拒绝。其他不认识的来源名照旧判为坏文件。
- **能力表**：每个来源可接受的模态、单次请求的题数上限、图片与媒体的 MIME 和大小上限，集中写在一处。
  - 只有 `gemini` 接受音频、视频、PDF（第 4 期）。PDF 单文件 50 MiB，页数上限 1000 交给 Gemini 自己报错，服务不解析页数；音频、视频单文件 2 GiB（Files API 上限）。超限开跑前拒绝，不做切分。
  - 媒体 MIME 只收 Gemini Decisions API 官方列表里、服务能按文件头认出的几种：视频 `video/mp4`、`video/mov`、`video/webm`；音频 `audio/wav`、`audio/mp3`、`audio/flac`、`audio/ogg`、`audio/m4a`、`audio/aac`；文档 `application/pdf`。
- **拆分**：题数超过上限时，按上限拆成几次请求，每次带同一份输入，结果按原来的键合并；任何一次失败，整次调用就失败。
- **配置与来源优先级**：来源配置和密钥在 `decision-model.json` 和 `decision-keys.json`。`score` 选择来源按「调用显式传入 `source` → 决策模型配置的来源」决定，所选来源未配好密钥时按现有方式报错，绝不自动切换来源。打分器不要求哪个 boss 开着"决策模型档"。第 5 期曾在 `settings.json` 加 `scorer.default_source`，第 7 期撤除（见头部修订）。预览版不读正式密钥的规则不变（另见 #621）。

### 3. agent 用的 `score` 工具（第 2 期）

- **传入**：
  - 一批对象（`items` 或第 8 期起的本地 JSONL 清单文件 `items_path`，**二选一互斥**）：文字（`kind="text"`），或本机文件路径（第 7 期起绝对路径不需要 `cwd`，相对路径按 `cwd` 解析；`items_path` 自身及清单内带相对 `path` 的媒体条目同样按 `cwd` 解析）：图片（`kind="image"`），以及第 4 期起的音频（`kind="audio"`）、视频（`kind="video"`）、PDF（`kind="pdf"`）。**网址对象（`kind="url"`）不支持**，传入即报错「暂不支持网址」（见 §8 第 4 期的评估结论）；
  - 任务标题（`title`，第 6 期，必填）：用用户的语言简述这次在评什么，与派发标题同一套宽度校验，不超过 48 列（约 24 个汉字），超长直接拒绝、不截断；
  - 检查项（`checks`）：沿用引擎的是/否（`yes_no`）、单选（`choice`）、打分（`score`）三种题。第 6 期起每题可带短标签 `label`（用用户的语言，供界面展示；同样不超过 48 列，空串或超长拒绝）。模型看不到检查项的键名，题意必须完整写进 `instructions`；`score` 题的档位（`levels`）全部是纯数字（如 `0`、`1`、`3.5`）时直接拒绝，提示每档写具体情境，因为模型看不到档位编号；
  - 判定规则（`rules`）：按检查项名配置最少门槛——是/否题给 `min_probability`，单选题给 `allowed` 集合与可选 `min_probability`，打分题给 `min_score`，三类均支持可选 `min_confidence`。逐项先得出是否通过与失败原因（区分断言不通过与模型坏答案/未作答）：全部检查项有效作答且通过 → `keep`；全部有效作答但存在不通过 → `drop`；任一题未答、拒答、缺字段、把握度不足或对象整次请求出错 → `review`。坏答案绝不落入 `keep` 或 `drop`；
  - 取前 N（`top_n` + 可选 `rank_by`，仅有一个 `score` 题时自动选用），仅对 `keep` 且有有效分数的对象按降序排；
  - 可选：指定来源（`source`），缺省用用户已配置的决策来源（不要求 boss 开启决策模型档）。
- **返回**：一个任务编号（`score_id`）。
- **收结果和停止**：用现有的 `wait` 收（统计、各判定数量、前 N 和完整结果文件路径 `results_path`）；用现有的 `cancel` 停。不超过 5 条的纯文字小任务当场短暂等待（最多 15 秒；含图片或媒体对象的任务一律不当场等待），在窗口内完成则直接返回完整结果，未完成则退回 `score_id` 供 `wait`/`cancel` 收取。
- **用法说明**：写在工具描述和回执里，不进规则块；第 7 期起，决策模型就绪时托盘同步向已接入宿主安装内置 `agentnave-score` Skill（见 §8 第 7 期）。
- **T3**：主线程可以调用。子线程在调用入口硬拒，工具列表仍按 ADR-0121 主、子线程保持一致。

### 4. 任务、实时进度与结果

- **执行**：每个对象发一次请求，所有检查项挂在同一个请求里（超限时由引擎自动拆分）；对象之间的并发由挂在任务上的信号量按来源能力表 `max_concurrency` 限制，不做自适应调度。
- **任务一个只用一个来源**，这样结果才可比。开跑前先按能力表检查对象的模态（以及图片、媒体的 MIME 与字节上限），不支持的直接拒绝，并在报错里写明哪个来源支持（音频、视频、PDF 只写 `gemini`）。不按模态自动换来源。
- **媒体对象（第 4 期）**：上传与打分都在该对象自己的 worker 里，受同一个信号量限制；媒体对象跨任务共用一个上限为 4 的专用上传线程池，超出的排队，不占全进程共用的默认线程池。取消时不再发起新的上传；正在上传或等待处理的对象在下一个分块或下一次轮询前停下，尚未发出的打分请求跳过，直接删除已建好的远端文件。
- **进行中**：**运行中**的打分任务，以及从开始上传到删除结束之间的媒体对象（任务已取消或结束也算，远端文件可能还在），计入 `restart_safe`；期间不允许中继自动换新服务；任务进入终态（`finished`/`cancelled`/`interrupted`/`error`）后结果已落盘，立即释放内存中的输入原文与规则等大数据，不再阻挡 `restart_safe`，后续 `wait`/状态查询从进度与结果文件读取。中继热切换或重启后，新服务收到 `wait(ids=[score-...])` 时先按严格编号格式（`^score-[0-9a-f]{12}$`）校验，内存中没有则回读 `scores/<score_id>.json` 终态，文件不存在或损坏时才报未知编号。
- **实时进度**：数据根 `scores/<score_id>.json` 按现有 `live/*.json` 的思路写实时状态（总数、已完成、各判定数、出错数、状态、更新时间与 `pid`），约 1 秒检查一次，内容没变时不重写文件（写盘成功后再更新指纹），供后续托盘只读轮询。
- **任务标题（第 6 期）**：状态文件记 `title`；`wait` 回执不带。旧状态文件没有 `title` 照常回读。
- **检查项元信息（第 6 期）**：任务开跑时服务一次性写入 `scores/<score_id>.checks.json`（`version: 1`，`checks` 按键名记每题的 `type`、`instructions`，以及有则记的 `label`、`options` 或 `levels`、该题的判定规则 `rule`），之后只读不改。序列化后超过 256 KiB 就不写，只记日志，任务照常执行。它与状态文件、结果文件同属一个 `score_id`，按编号前缀一起过期清理；启动时找中断任务只扫严格匹配 `score-<12 位十六进制>.json` 的状态文件，不会误读它。
- **结果**：每个任务一个 JSONL 文件放在数据根 `scores/<score_id>.jsonl`，每完成一个对象立即追加一行（`id`、`object`、`source`、`status`、`answers`、`verdict`、`reasons`、`why`、可选 `score`；图片、音频、PDF 对象的 `object` 只记 `{kind, path}`，`path` 是调用方传入路径；视频对象另加 `file`，见下）。不进 SQLite。`wait` 回执遵循 8000 字节上限，`scores` 的 `top` 预览超预算时优先裁剪并指向 `results_path`，不挤占同次 `wait` 的 `pending_ids`、`updates` 与 `rounds`。
- **结构化原因 `why`（第 6 期）**：原英文 `reasons` 保持不变，另加 `why` 数组供界面按中英文翻成人话。`keep` 行为 `[]`；单题未通过或未作答各记一条 `{"check": <键名>, "code": <受控代码>}`，代码与附带门槛字段为：`missing_answer`、`provider_error`（`error_code`）、`missing_confidence`（`min`）、`low_confidence`（`min`）、`below_min_probability`（`min`）、`choice_not_allowed`（`allowed`）、`missing_choice_probability`、`below_min_score`（`min`）、`answer_type_mismatch`。整个对象失败（读文件、上传、整次请求出错或取消）记一条 `{"check": null, "code": <错误码>}`，取消为 `cancelled`，文件读取与路径错误为 `file_error`。实际数值与错误信息不重复写进 `why`，界面从 `answers` 与 `reasons` 取。
- **视频行的文件身份（第 4b 期）**：视频对象上传完成后，结果行的 `object` 额外记 `file`：`path`（服务校验后打开的那个绝对路径）、`size`、`mtime_ns`、`dev`、`ino`（都取自上传时打开的同一个 fd 的 `fstat`，不另外 `stat` 路径）和 `mime`。原来的 `path` 仍是调用方传入路径。没走到上传完成的视频行（路径被拒、打开失败、上传前取消或上传失败）不带 `file`。`file` 只写进 JSONL，供托盘核对后播放；`wait` 回执与 `top` 预览按 `{kind, path}` 重建对象，不出现 `file`。
- **取消、异常、中断与保留期**：取消时停止发新请求，已写行保留，任务标为 `cancelled`；任一 worker 发生未预期异常（含写盘 `OSError`）时取消其余 worker、停止进度任务并将任务标为 `error`（附原因）以恢复 `restart_safe`；服务关闭或崩溃重启后未完成任务标为 `interrupted`，已写结果保留，不做跨重启续跑。`scores/` 下非运行中的结果与状态文件沿用 `settings.json` 的历史保留天数由服务 `retention` 自动清理（ADR-0046）。

### 5. 文件读取边界（第 2 期，第 7 期精简）

- 图片、音频、视频、PDF 共用一份检查，不另立第二套。**服务不是沙箱**，第 7 期起只保留四条底线，去掉 `cwd`/允许目录白名单、敏感文件名与后缀、其他点目录、`accounts.json`/`bots.json`/记忆根这些拦截（用户的决定）：Agent 放在 `.t3`、`.gemini`、`.agentnave-worktrees` 或 `~/Downloads` 里的截图、视频、PDF 都能直接打分，文件头魔数校验只放行匹配受支持媒体签名的普通文件，普通文本、代码与密钥文件无法通过格式校验。
  1. 普通文件：POSIX 用 `O_NOFOLLOW | O_NONBLOCK` 打开，防 FIFO/设备文件挂住事件循环和末段符号链接；`fstat` 确认普通文件。
  2. 大小上限加严格文件头魔数（见下），声明的 `kind` 须与实际格式一致。
  3. Windows 路径语法拦截（见下）。
  4. 极简拒绝名单：按文件身份 `(st_dev, st_ino)` 逐级向上比对原始路径与 `realpath` 的每一层，命中当前数据根、默认 `~/.agentnave`、`~/.ssh`、`~/.gnupg`、`~/Library/Keychains` 即拒（身份比对顺带覆盖 macOS firmlink、大小写与 NFC/NFD 差异）。`data_dir` 不可读时宁拒勿放，且不回显其真实路径；其余报错也只回显调用方传入路径。
- `cwd` 只用来解析相对路径：传绝对路径不需要它，传相对路径却没给 `cwd` 时直接报错并提示传 `cwd` 或改用绝对路径。
- 真正读取前再次执行完整路径校验（语法 + 拒绝名单），校验与打开使用同一个字符串，POSIX 打开时同时加 `O_NOFOLLOW | O_NONBLOCK` 防止检查后末段被替换或 FIFO/慢设备阻塞事件循环，同步文件预检放入后台线程执行；经 `fstat` 确认普通文件且不超过来源图片字节上限后有界读入，不把超大文件整段读进内存。**已知局限**：`O_NOFOLLOW` 只防护路径最后一段，若同目录下存在恶意本地进程在校验与打开的窄窗口内将中间父目录替换成指向外部的符号链接，护栏无法阻断——服务不是沙箱，不为此引入平台相关的 fd 反查代码。
- 图片格式仅接受 **PNG、JPEG、GIF、WebP**，按完整魔数签名判定（不接受 BMP、TIFF 等过弱魔数）。
- 媒体格式同样只看文件头、不信扩展名：PDF 认 `%PDF-`；视频认 MP4/MOV（`ftyp` 按品牌区分）与 WebM（EBML 头且 DocType 为 `webm`）；音频认 WAV（RIFF…WAVE）、MP3（ID3 或帧同步）、FLAC（`fLaC`）、OGG（`OggS`）、M4A（`ftyp` 的 `M4A ` 品牌）与 AAC（ADTS）。认不出，或声明的 `kind` 与实际格式不符（例如 `kind="pdf"` 但文件是 MP4），都在开跑前拒绝。
- **JSONL 批量清单文件（第 8 期，`items_path`）**：复用同一套路径语法检查、极简拒绝名单、`O_NOFOLLOW | O_NONBLOCK` 打开与普通文件检查，总大小上限 **16 MiB**、最多 1000 条非空记录；要求严格 UTF-8（允许首行 UTF-8 BOM，忽略空行与 `\r\n`），每条非空行必须是合法的 JSON 对象且逐条通过 `ScoreItemInput`（`extra="forbid"`）校验（含禁止 `kind="url"`），任意行不合法即整体拒绝，报错仅回显调用方传入路径与行号，绝不回显行内正文或真实路径。清单内若包含媒体对象路径，仍照常走上面的媒体路径与文件头魔数检查。
- Windows 在任何 `stat`/`realpath` 之前先将 `/` 统一为 `\` 并经 `ntpath.splitdrive` 对 `cwd` 与目标路径做语法检查：拒绝一切 UNC 共享（含 `/\srv\share`、`\/srv/share` 等混合斜杠写法）与设备命名空间（`\\?\`、`\\.\`、`\??\`）、驱动器相对路径、NTFS 备用数据流（`name:stream`）、保留设备名（含 `CON`/`NUL`/`COM0`–`COM9`/`LPT0`–`LPT9` 及上标形式 `COM¹`–`COM³`/`LPT¹`–`LPT³`）及末尾为点或空格的组件。
- **音频、视频、PDF 统一走 Gemini Files API，只有这一条路，不做内联分支**（第 4 期）：
  - 可续传上传：先 `POST https://generativelanguage.googleapis.com/upload/v1beta/files`（`X-Goog-Upload-Protocol: resumable`、`X-Goog-Upload-Command: start`，声明长度与 MIME），从响应头 `x-goog-upload-url` 取上传地址，再按 8 MiB 分块 `upload`，最后一块 `upload, finalize`；
  - 上传地址由服务端返回，只接受与 API 同协议、同主机、同端口（即 `https://generativelanguage.googleapis.com`）的地址，否则拒绝；沿用 stdlib 客户端：不跟随重定向、有超时、报错不含密钥，不引入新依赖；
  - 字节从 `O_NOFOLLOW` 打开的同一个 fd 分块流式读取，不整段读进内存；读之前按上面的做法再完整校验一次路径；
  - 轮询 `files.get` 约每 2 秒一次，等 `state` 从 `PROCESSING` 变成 `ACTIVE`，总超时 10 分钟；`FAILED` 或超时时该对象记为出错（`review`）；
  - 打分请求仍是 Decisions API，只把输入换成 `{"type": "audio"|"video"|"document", "uri": <文件 URI>, "mime_type": ...}`，题目与其余构造不变；
  - 无论成功、出错、超时还是取消，都在 `finally` 里调 `files.delete`；删除失败只记日志，不影响结果（Files API 也会在 48 小时后自动删除）。
  - 最后一块的回包没有 `final` 状态或解析失败时，回包里若能读出合法的 `files/...` 名字就先删除再报错；读不出名字则无从删除，交给 Files API 48 小时自动过期。
  - 上传中途读到的字节少于应读块长（文件变短）时立即报错，不发出不完整的块。

### 6. 托盘「打分」页（第 3 期）

- **入口**：顶栏在"用量"和"设置"之间加"打分"，和用量页一样嵌在办公室里。页面只读，画图照用量面板的做法用原生 SVG，不引入图表库。不能从托盘发起或取消任务，发起任务都经 agent 调用 `score`；页面里没有手填输入。
- **只读路由**（托盘 `scores.rs`；只接受 GET；预览版照旧只读正式数据根，不写任何东西）：
  - `GET /app/scores`：列出任务，新的在前，每项含 `score_id`、`status`、`source`、`total`、`completed`、`counts`、`errors`、`created_at`、`updated_at`，以及有则返回的 `elapsed_ms`、`top_n`、`rank_by`、`error`。
  - `GET /app/scores/<score_id>?from=<字节偏移>`：返回 `task`（同上）、`rows`（从偏移处起的完整行）、`next`（下次从哪里读）、`more`（现在还能立即继续读）、`skipped`（跳过的坏行数）和 `truncated`（结果文件超过读取上限）。结果文件只追加，页面拿 `next` 增量读取，每次只收新行。
  - 不返回 `results_path` 和 `pid`。结果行只留页面要画的字段：`id`、`object`（文字为 `{kind, text}`，图片、音频、视频、PDF 为 `{kind, path}`，不带视频行的 `file`）、`status`、`answers`、`verdict`、`reasons`、`why`（第 6 期）、可选 `score`，不带每行重复的 `source`。
  - 第 6 期：任务项另带有则返回的 `title`；首次读任务详情（`from=0`）时一并带出 `scores/<score_id>.checks.json` 的内容（文件缺失、超过 256 KiB 或损坏时不带），页面按任务缓存，之后增量读取不再重复返回。
  - `GET /app/scores/<score_id>/media/<编码后的对象 id>`（第 4b 期，另接受 `HEAD`）：播放该任务里一个视频对象，见下面「播放被打分的视频」。
- **读取边界**：只读 `scores/` 下名字严格匹配 `score-[0-9a-f]{12}` 的普通文件，不跟符号链接（目录和文件都一样；POSIX 打开时加 `O_NOFOLLOW`）。状态文件超过 64 KiB 视为损坏。列表最多看 1000 个状态文件、返回最新的 100 个。结果文件每次响应最多 4 MiB、每个任务最多读到 32 MiB（超出标 `truncated`）；单行超过 256 KiB、不是合法 JSON、`verdict` 不是 `keep/drop/review` 或对象类型不认识的行跳过并计入 `skipped`；文字对象超过 4000 个字符的截断。没写完换行的最后一行留到下次读。
- **播放被打分的视频（第 4b 期）**：托盘只播放服务检查过、并且已经上传打过分的那一个视频文件，不另立"哪些目录能读"的规则。
  - 按对象 id（URL 解码，最多 128 个字符）在该任务的结果文件里找第一条同 id 的行，沿用上面的读取上限与坏行跳过（超过 256 KiB 的行边读边丢，不整行留在内存里）；播放器会频繁发小段 Range 请求，找到的记录按（任务、对象）留在托盘进程内存里（最多 32 条，满了整表清空），之后每次请求只重新打开文件核对身份，查不到的行不留；只接受 `kind` 为 `video` 且 `file` 各项齐全、`mime` 是服务认的三种视频格式的行，否则 404。
  - 用 `O_NOFOLLOW`（POSIX；Windows 先查末段不是链接）打开 `file.path`，`fstat` 确认是普通文件，且 `size`、`mtime_ns` 与记录一致，Unix 上 `dev`、`ino` 也一致。修改时间按整秒比较（`mtime_ns` 两边都截到秒），因为系统工具可能改动内容未变的文件的亚秒位。Unix 上 `dev`、`ino` 允许是有符号数（macOS 的 `dev_t` 可为负），按平台类型换算后比较。**Windows 上 Rust 稳定版拿不到文件索引，只比 `size` 和修改时间，`dev`、`ino` 缺失也不影响。** 文件不存在返回 404；末段是链接、不是普通文件或任何一项不一致返回 409，页面显示「文件已变动」。
  - 支持单段 HTTP Range（参照 Tauri 官方 `examples/streaming`）：回 `206`，带 `Content-Range`、`Accept-Ranges: bytes`、`Content-Length`，`Content-Type` 取记录的 MIME（`video/mov` 按播放器的叫法发 `video/quicktime`）；没带 Range 按 `bytes=0-` 处理；每次响应最多 4 MiB，只读请求的那一段，不把整个文件读进内存；越界、多段或格式不对返回 `416` 与 `Content-Range: bytes */<长度>`。`HEAD` 只回头部。读到的字节少于应读长度（文件刚被截短）也按 409 处理。
  - 只读，不写任何文件；预览版同样可用（`HEAD` 也放行），仍只读正式数据根。
- **运行状态**：状态文件写着 `running` 但服务进程已经不在时，页面按 `interrupted` 显示，与服务下次启动时的标记一致，托盘不改文件。
- **轮询**：页面可见时每秒读一次当前任务（运行中，或还有没读完的行），任务进入终态并读完后不再读；任务列表每 5 秒刷新一次。页面被隐藏时全部暂停。
- **页面内容**：
  - **任务选择**：下拉，沿用设置页的控件，固定在下方展开；第 6 期起以任务标题 `title` 标识任务（旧任务没有标题时退回编号）；页面标明本任务的来源（`provider · model`）、状态、进度和用时。
  - **对象网格**：文字对象显示片段；**图片、音频、视频、PDF 对象只显示各自的图标加文件名，不做缩略图**——托盘不读工作区文件，只有视频按上面的身份记录播放。网格里留下、淘汰（标出第一条原因）、待复核各有样式；还没有结果的对象画成虚线占位格（最多 120 格，多出的合并成"+N"）。结果文件不记录每个对象是排队还是正在请求，所以不分"排队中"和"打分中"：任务运行中占位格闪动，任务已结束而没有结果的占位格变灰。
  - **当前对象的视频**（第 4b 期）：当前对象是视频时，逐项检查条上方放原生 `<video controls preload="metadata">`，拖进度用原生控件，不引入播放器库；切换对象或任务时清掉旧视频的 `src` 停止加载；加载失败时在原位置显示一行短提示：服务端回 409 显示「文件已变动」，其他情况显示「无法播放」。
  - **当前对象的逐项检查条**：默认打开最新一行，点网格或名次切换。是/否题显示概率，单选题显示各选项概率并标出所选，打分题显示分数和各档概率，每题带把握度；整题出错显示错误码与信息；原因里提到的检查项标红。第 6 期起检查项有 `label` 时显示短标签代替键名，原因按 `why` 的受控代码翻成用户语言的人话，没有 `why` 的旧行退回显示英文 `reasons`。
  - **主分数直方图和门槛滑条**：主分数默认是任务的 `rank_by`，没有就用第一个打分题，有多个打分题时可在页面选。直方图把最低分到最高分平均分成 10 档（借鉴 promptfoo）；第 6 期起有检查项元信息时按该题的理论档位 `0..N-1` 逐档绘制，门槛滑条默认停在该题规则的 `min_score`（没有规则时停在最低档）。拖动门槛只在页面内重新筛选：低于门槛的对象变淡，名次视图同步变化；不重新打分，不写回文件，也不改服务端的前 N 名。
  - **前 N 名视图**：留下且有主分数、不低于门槛的对象，按分数降序、同分先完成的在前；N 可选 5、10、20、50，默认用任务的 `top_n`。
  - 界面只显示接口返回的数据，不估算费用。
- **借鉴**：FiftyOne 的"媒体网格加直方图加门槛滑条"、promptfoo 的分数直方图、yt-decision-scout 的"分数角标和只在本地重算"，只借界面模式，没有移植代码。

### 7. 不做费用估算

不估算费用，也不设预算上限。这类接口只收输入，单个对象的花费极低，按用户决定不做。

### 8. 分期

1. **引擎**：三种题型、能力表与拆分、新增 Perplexity 云端来源并移除 `ollama`，选工位迁到引擎上且行为不变。托盘的来源列表同步。
2. **`score` 工具**：支持文字与工作区内本地图片（网址对象留待后续期，本期明确报错「暂不支持网址」），加上文件读取边界、数据根 `scores/` 实时状态与 JSONL 结果、按历史保留天数清理，以及与 `wait`、`cancel`、`restart_safe` 的衔接。
3. **托盘「打分」页**。
4. **音频、视频、PDF（及可选网址边界评估）**：经 Gemini 上传，页面里视频可以拖进度。
   - 4a（服务端，已落地）：`score` 支持 `audio`、`video`、`pdf` 对象，按 §2、§3、§5 的做法上传打分。
   - 4b（托盘，已落地）：页面展示音频、视频、PDF 对象（图标加文件名），并按 §4 记录的文件身份播放视频、拖动进度（§6）。
   - 网址边界评估结论：本期不做。由服务主动拉取任意网址是新的出网边界，而目前没有需求；`kind="url"` 继续报「暂不支持网址」。
5. **设置独立成「打分器」一节（已落地，第 7 期撤除）**：在托盘设置页新增「打分器」一节（默认来源与允许目录），配置写入 `settings.json` 的 `scorer` 对象；`score` 按「显式 `source` → `scorer.default_source` → 决策模型配置」选源，本地文件除 `cwd` 外放行有效允许目录；音频、视频、PDF 仍走 Gemini。
6. **打分可读性（第 6 期）**：`score` 必填任务标题 `title`、检查项支持可选短标签 `label` 并拒绝纯数字档位；开跑时一次性写入 `scores/<score_id>.checks.json`（上限 256 KiB）并按编号前缀整组清理；结果行新增结构化 `why`；托盘按元信息与 `why` 展示标题、短标签、理论档位直方图与用户语言原因。
7. **精简打分边界（第 7 期）**：撤除「打分器」设置与 `scorer` 字段；`score` 按「显式 `source` → 决策模型配置」选源；`cwd` 改为只在相对路径时需要，拒绝名单收窄为数据根与系统凭据目录（§5）；新增内置 `agentnave-score` Skill，托盘在决策模型就绪时装到已接入宿主（来源仍在提供、模型非空、需要密钥的来源已配密钥，`custom` 须地址与模型齐全；配置或密钥文件读不出时不装也不删，只更新已有的 App 副本），不再就绪时移除 App 自己的副本，用户自建的副本不动；决策模型或密钥保存后立即同步一次，宿主解绑与卸载时一并清理；预览版不碰它；TypeSafe 与 OpenRouter 默认模型升级。
8. **JSONL 清单文件入口（第 8 期）**：`score` 新增与 `items` 互斥的可选参数 `items_path`，从本机 UTF-8 JSONL 文件（上限 16 MiB、每行严格校验 `ScoreItemInput`）批量载入待打分对象，消除批量纯文本经主模型内联复制的耗时与输出开销；内置 `agentnave-score` Skill 同步明确「临时数据写系统临时目录、磁盘既有文件先核对范围与隐私」。

## 取舍

- **一套引擎，而不是各功能各写一个客户端。** 题型、拆分、拒答处理、能力检查只写一次，三个使用方行为一致。代价是选工位的请求要经过一层通用组包，所以用逐字相同的报文测试锁住。
- **一个任务一个来源，而不是按模态自动分派。** 不同模型的概率不能直接比。代价是混着音视频和文字的一批对象，要么全交给 Gemini，要么拆成两个任务。
- **结果用 JSONL 文件，而不是 SQLite。** 不用操心表结构以后怎么升级，跨语言读起来也简单。上万行在页面里筛选仍然够快。以后要跨任务查询，再改 ADR。
- **托盘只看不发起。** 发起任务需要像 Bot 房间那样开私有 STDIO 例外。第一版由 agent 发起已经够用，以后确实需要再修订 ADR。
- **不估算费用。** 少一套价格表要维护。代价是开跑前看不到花费，只能看实际用量。
- **不整段移植开源界面。** FiftyOne 和 promptfoo 的前端框架塞不进托盘的原生页面，只借鉴界面模式。小段 MIT 代码（例如 yt-decision-scout 的角标）可以移植，移植时保留署名，并在 PR 里注明出处。

## 不做

- 不生成文字，不做规划、重试编排或 DAG。
- 不跨平台回落，也不按模态自动换来源。
- 不做跨重启续跑。
- 不估算费用，不设预算上限。
- 不从托盘发起打分任务。
- 不支持本地决策模型（用户的决定）。
- 暂不接 Perplexity 独有的 `locate` 题型。

## 参考

- Google Gemini Decisions：https://aistudio.google.com/docs/decisions-api 、https://aistudio.google.com/docs/models/gemini-decision-1 、https://aistudio.google.com/docs/rate-limits 、https://github.com/google-gemini/cookbook/blob/main/quickstarts/Get_started_decisions.ipynb
- OpenAI Decisions：https://developers.openai.com/api/docs/guides/decisions 、https://developers.openai.com/api/reference/resources/decisions/methods/create/
- TypeSafe Jev / System One：https://docs.typesafe.ai/introduction 、https://docs.typesafe.ai/models 、https://docs.typesafe.ai/images 、https://docs.typesafe.ai/api/system-one
- Perplexity Decisions：https://docs.perplexity.ai/docs/decisions/decisions.md
- OpenRouter Decisions：https://openrouter.ai/docs/guides/features/decisions 、https://openrouter.ai/docs/guides/community/multimodal-decisions
- 界面参考：https://github.com/voxel51/fiftyone （Apache-2.0）、https://github.com/promptfoo/promptfoo （MIT）、https://github.com/UKGovernmentBEIS/inspect_ai （MIT）、https://github.com/Return7-T/yt-decision-scout （MIT）
