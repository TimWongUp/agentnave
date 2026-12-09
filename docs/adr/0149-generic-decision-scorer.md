# ADR-0149：决策模型做成通用打分器，供 agent、选工位与记忆分类共用

- 状态：已接受
- 日期：2026-12-09
- 修订 [ADR-0087](0087-decision-model-recommends-seats.md)：决策模型不再只为选工位服务。客户端接口原先是"一段输入加候选项，返回选择和概率"，改为"一份共享输入加一组命名问题"，题型有是/否、单选、打分三种。选工位成为打分器的使用方之一，发出去的请求与改动前逐字相同。
- 修订 [ADR-0123](0123-multi-decision-model-providers.md)：
  - 新增两个来源：Perplexity 云端，以及 Perplexity 本机（Decider for Mac）。
  - 三套协议原先只用单选子集，现在扩到三种题型。
  - 各来源的能力（单次请求的题数上限、文字上限、可接受的模态）集中在一处。
  - 超时可以按调用传入，默认仍是 20 秒。
  - "调不通不跨平台回落"和"网络失败重试一次"不变。
- 修订 [架构文档](../context/architecture.md)「对外调用唯一边界」：服务对外的模型请求一律经打分器发出。
- 本篇分期落地。各期落地时，在被修订的 ADR 头部补注；第 1 期修订 0087、0123 和架构文档。后续各期预计修订：
  - [ADR-0002](0002-lightweight-cli-subagent-adapter.md)、[ADR-0003](0003-agent-only-stdio-mcp-server.md)：服务会读取允许范围内的本地文件，并发去打分。
  - [ADR-0024](0024-consolidated-tools-and-private-review.md)、[ADR-0137](0137-rule-block-budget-and-on-demand-members.md)：新增 `score` 工具。
  - [ADR-0067](0067-wait-270s-window-and-host-background-limits.md)、[ADR-0131](0131-wait-as-mcp-task.md)：打分任务走现有的等待机制。
  - [ADR-0121](0121-t3-code-orchestration.md)：T3 子线程拒绝调用 `score`。
  - [ADR-0113](0113-chat-desktop-split-out.md)、[ADR-0139](0139-remove-derived-sessions-plain-terminal.md)、[ADR-0144](0144-bots-on-clean-accounts.md)：托盘新增一个只读的打分页。
  - [ADR-0046](0046-service-history-retention.md)：打分结果的保留期。

## 背景

决策模型这一类接口只做判断、不生成文字，输出不计费。ADR-0087 和 ADR-0123 只拿它给 boss 选工位。用户要把它做成通用打分器，要求是：

- 打分过程和统计要能实时看到。参考的是一段公开演示：对 160 个视频片段各做 9 项检查，网格里逐格出结果，被淘汰的格子标上原因，最后留下前 7 名，全程显示判断次数和累计花费。
- 能处理文字，以及图片、音频、视频、PDF。
- agent 能把它当工具调用，用来筛选信息或打分。
- AGN 自己的选工位，以及后面的记忆分类，用同一套。

调研结论（2026-12-09，均出自官方文档；URL 见"参考"）：

- Google、OpenAI、TypeSafe、Perplexity、OpenRouter 的请求结构一致，都是"一份共享输入加多道带类型的题"。是/否、单选、打分三种题型各家都有。
- 只有 Gemini 能接收音频、视频和 PDF，并且能在同一个请求里混用。TypeSafe、Perplexity、OpenAI 只到图片，OpenRouter 取决于具体模型。
- Perplexity 的 Decider for Mac 在本机 `127.0.0.1:8080/v1/decisions` 提供同样的接口，不要密钥，不计费，数据不出本机，可以处理文字和图片。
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

- **来源**：原有的 `gemini`、`openai`、`typesafe`、`openrouter`、`ollama`、`custom`，再加两个：
  - `perplexity`：云端，要密钥；
  - Perplexity 本机：Decider for Mac，本机回环地址，不要密钥。
- **能力表**：每个来源可接受的模态、单次请求的题数上限、已知的文字上限，集中写在一处。
- **拆分**：题数超过上限时，按上限拆成几次请求，每次带同一份输入，结果按原来的键合并；任何一次失败，整次调用就失败。
- **超限文字**：已知文字上限的来源，超限时发出前就拒绝。
- **配置**：来源配置和密钥仍在 `decision-seats.json` 和 `decision-keys.json`，格式不变。打分器不要求哪个 boss 开着"决策模型档"。预览版不读正式密钥的规则不变（另见 #621）。

### 3. agent 用的 `score` 工具（第 2 期）

- **传入**：
  - 一批对象：文字、本地文件路径或网址；
  - 检查项；
  - 留下、扔掉、待复核的规则；
  - 取前 N；
  - 可选：指定来源。
- **返回**：一个任务编号。
- **收结果和停止**：用现有的 `wait` 收，内容是统计、前 N 和完整结果文件的路径；用现有的 `cancel` 停。只有几条的纯文字小任务，可以当场等出结果。
- **用法说明**：写在工具描述和回执里，不进规则块。
- **T3**：主线程可以调用。子线程在调用入口硬拒，工具列表仍按 ADR-0121 主、子线程保持一致。

### 4. 任务、实时进度与结果

- **执行**：每个对象发一次请求，所有检查项挂在同一个请求里；对象之间的并发按来源限制。
- **任务一个只用一个来源**，这样结果才可比。开跑前先按能力表检查对象的模态，不支持的直接拒绝，并在报错里写明哪个来源支持。不按模态自动换来源。
- **进行中**：打分任务计入 `restart_safe`，期间不允许自动换新服务。
- **实时进度**：照现有 `live/*.json` 的做法写实时状态文件，约 1 秒更新一次，托盘只读轮询。
- **结果**：每个任务一个 JSONL 文件放在数据根，每行是一个对象的全部答案、判定和原因。不进 SQLite。
- **中断**：服务中断后，任务显示为已中断，已打完的结果保留。不做跨重启续跑。

### 5. 文件读取边界（第 2 期）

- 服务只读调用方当前工作区里的文件，以及用户在设置里允许的目录。
- 解析符号链接后再判断归属。数据根、密钥文件、`~/.ssh` 这类目录一律拒绝。
- 大的媒体文件走来源自己的上传接口，或按来源上限拒绝，不把整段大视频读进内存再转 base64。

### 6. 托盘「打分」页（第 3 期）

- 顶栏在"用量"和"设置"之间加一个"打分"入口。页面和用量面板同类，只读，照用量面板的做法用原生 SVG 自画，不引入图表库。
- 页面内容：
  - **对象网格**：每格显示缩略图或文字片段。排队中、打分中、留下、淘汰（标出原因）、待复核，各有不同样式。
  - **当前对象的逐项检查条**。
  - **主分数的直方图和门槛滑条**：拖动只在本地重新筛选，不重新打分。
  - **前 N 名视图，以及历史任务**。
- 页面标明数据去向：本机，或发往哪个厂商。界面只显示接口返回的实际用量。
- 不能从托盘发起任务。发起任务都经 agent 调用 `score`。

### 7. 不做费用估算

不估算费用，也不设预算上限。这类接口只收输入，单个对象的花费极低，按用户决定不做。

### 8. 分期

1. **引擎**：三种题型、能力表与拆分、Perplexity 云端与本机两个来源，选工位迁到引擎上且行为不变。托盘的来源列表加上这两个新来源。
2. **`score` 工具**：先支持文字和图片，加上文件读取边界、实时状态文件、JSONL 结果，以及与 `wait`、`cancel` 的衔接。
3. **托盘「打分」页**。
4. **音频、视频、PDF**：经 Gemini 上传，页面里视频可以拖进度。
5. **设置独立成「打分器」一节**：允许目录、默认来源。文字和图片默认用 Perplexity 本机（已装时），音频、视频、PDF 默认用 Gemini。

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
- 暂不接 Perplexity 独有的 `locate` 题型。

## 参考

- Google Gemini Decisions：https://aistudio.google.com/docs/decisions-api 、https://aistudio.google.com/docs/models/gemini-decision-1 、https://aistudio.google.com/docs/rate-limits 、https://github.com/google-gemini/cookbook/blob/main/quickstarts/Get_started_decisions.ipynb
- OpenAI Decisions：https://developers.openai.com/api/docs/guides/decisions 、https://developers.openai.com/api/reference/resources/decisions/methods/create/
- TypeSafe Jev / System One：https://docs.typesafe.ai/introduction 、https://docs.typesafe.ai/models 、https://docs.typesafe.ai/images 、https://docs.typesafe.ai/api/system-one
- Perplexity Decisions：https://docs.perplexity.ai/docs/decisions/decisions.md 、https://docs.perplexity.ai/docs/decisions/decider-for-mac.md
- OpenRouter Decisions：https://openrouter.ai/docs/guides/features/decisions 、https://openrouter.ai/docs/guides/community/multimodal-decisions
- Ollama System One：https://docs.ollama.com/api/systemone 、https://docs.ollama.com/capabilities/decision
- 界面参考：https://github.com/voxel51/fiftyone （Apache-2.0）、https://github.com/promptfoo/promptfoo （MIT）、https://github.com/UKGovernmentBEIS/inspect_ai （MIT）、https://github.com/Return7-T/yt-decision-scout （MIT）
