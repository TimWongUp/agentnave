<p align="center">
  <img src="docs/assets/readme-banner-zh.webp" alt="AgentNave：让你的 Agent 当上 boss，带一屋子 CLI 员工一起干活" width="100%">
</p>

<p align="center">
  <b>简体中文</b> · <a href="README.en.md">English</a>
</p>

<p align="center">
  <a href="https://github.com/TimWongUp/agentnave/releases/latest"><img src="https://img.shields.io/github/v/release/TimWongUp/agentnave?color=ff8fab&label=release" alt="最新版本"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/TimWongUp/agentnave?color=c9b8ff" alt="MIT 许可证"></a>
  <img src="https://img.shields.io/badge/MCP-STDIO-ffd27a" alt="STDIO MCP">
  <img src="https://img.shields.io/badge/python-3.12-8fd3b6" alt="Python 3.12">
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-9cc9ff" alt="支持 macOS、Linux、Windows">
</p>

**AgentNave 是一个本地 MCP 服务。** 让你正在用的 Agent（Claude Code、Codex……）当 boss，把活派给本机装好的其他 CLI。配套的托盘 App 是这个服务的可视化部分，本身不是 Agent，也不在里面聊天：你照常在 boss 里说话，App 负责设置，也是一间小办公室，谁在干活、谁在开会、大家说了什么，都看得见，也听得到。

## 🎬 实机演示

<p align="center"><img src="docs/assets/readme-demo.gif" alt="AgentNave 实机演示：boss 请 7 位 CLI 员工开会，视频小人在会议室里开两轮并联，最后由 boss 总结" width="100%"></p>

## ✨ 几大特点

### 🧑‍💼 一个 boss，一屋子 CLI

13 种宿主能当 boss，9 种 CLI 能当员工，派活用的是同一套工具。每个 CLI 继续用自己的登录和配置，聊过的会话之后还能接着聊。

### 👯 私聊和会议

普通任务可单独派一位员工，结果只回给 boss。需要分组时，可对当前任务启用[三级蜂群](#-三级蜂群与分工)，由子 Boss 负责各组交付。也可以请 2–7 位员工开会：默认两轮并联，第一轮各自给方案，第二轮看过大家的回答再补充，最后由 boss 总结；想接力收尾就加一轮串联。开了审核，每条回答由 boss 决定公开还是留作私聊，不公开的回答其他席位看不到。私聊统一从 `start_agent` 派出，一次可交 1–8 项；在「设置 → 专业员工」配置了专业员工（`bots.json`）后，服务还会按需公布 `start_bot` 供点名派发：员工的身份、人设和档案不随客户端、账号或模型改变，创建时填名称和职责、选好它的固定工位，并可从已有技能库选择 `SKILL.md` 引用（启动前核验，缺失或不可读即停）。专业员工的经验按项目隔离：换项目只带走已验证的通用方法（`methods.md`），项目观察只留在该项目（`projects/<key>/logs/`，关联工作树共用项目键），未知项目不猜归属也不写新观察，旧无归属记录仅保留查阅。选择「决策模型帮挑」后，服务会一次匹配普通工位与专业员工（非 T3 `start_agent` 命中员工直接执行，T3 `recommend_seat` 只选位不启动并逐项互斥返回 `target`、`start_bot` 或阻塞，远端不外带本机员工与记忆；判断失败或阻塞不回落普通路径），选择「boss 自己挑」时由 boss 按简介选员工并调 `start_bot`。每位员工只用自己的固定工位（CLI、账号、模型，可加备选），与普通工位互不相通，没设好之前不能派活。默认账号不用另外登录，八家 CLI 都可以；默认账号会带上你的全局规则、记忆和 MCP，要隔离就选独立运行环境。旧版绑定的客户端、账号和模型直接就是它的固定工位。服务是否向员工附带通用记忆，取决于发起任务的宿主有没有开启记忆开关。派出去的员工不能再派下级。

用户可用 `start_agent` 或 `start_bot` 的 `forward`，把已有任务或会议结果作为数据带进新任务，也可以和 `session_id` 一起用于续接。

### 🏢 看得见的小办公室

工位、会议室和完整对话一目了然，菜单栏随时能看谁在干活。长消息先显示预览，点「展开全文」查看原文。小人按模型家族出场，也可以上传自己的一套。宿主退出时，它派出的任务随之取消，会议席位记为本轮缺席；服务进程被强杀、来不及收尾时，下次打开显示为已中断。失联的任务都不会一直挂着运行中。

### 💬 聊天在宿主里，旧数据保留

从 v1.20.1 起，聊天都在宿主里进行：托盘不再新开、续接或转交 CLI 聊天终端，也撤掉了 Bot 调教终端、总管与建 Bot 提议、办公室中全部旧 Bot 房间界面路径（含总管、列表、搜索、旧链接与状态恢复等）、团队名单与多层派活，不开放新入口。账号登录终端保留。

照常可用：办公室普通任务、会议与工作区、`start_bot` 派出的后台员工（沿用原有人设和记忆）、`start_agent` 派发、记忆页的历史导入、记忆做梦（在托盘记忆页独立直选本机客户端、账号、文本模型与可选推理档，默认关闭，开启后在后台空闲时自动增量整理，手动入口收进高级区，通用记忆在隔离工作副本校验 `[stated]` 保护与并发修改后再落盘，日记写入数据根 `dreams/`）以及跨宿主的工作区交接。原有员工、原绑定和旧目录都保留；新建员工不必先配客户端或账号。

**旧数据保留**：旧 Bot 房间的本地历史、原有员工与总管资产、旧房间按天清理豁免及服务收尾兼容仍保留在本地，不会自动删除，但办公室不再展示旧 Bot 房间或总管房间。总管不能被派发。以前在内嵌终端里聊过的原生会话仍归各 CLI 管，要继续就用该 CLI 自己的续接。

### 🎧 听得到的办公室

点一下「收听」，App 就把会议、私聊或整个工作区读给你听，默认听 1 小时，到时自动停。每场会议或私聊是一张专辑，点说话人能跳到正在读的消息。语音用你自己的 ElevenLabs 或 MiniMax 密钥，发言文本会发给所选的云端引擎。

### 🙋 弹框由 boss 代答

Claude 以交互模式运行，会话可在 Claude Code 中续接。运行中的权限框、提问框和计划确认交给 boss 回答，不用你守着。CLI 权限档位默认完全放开，也可以在 App 里改成自动审批。

### 🧭 工位和评审

在 App 里给通用探索、通用执行的简单、困难两档选好模型（可再加中等档），添加自定义工位时可选空白卡或界面制作、写作、网页调研等预设，再编辑名称、职责和各档模型。读写权限由本次任务指定。「主动使用专业员工」默认开启，有员工时按职责匹配，关闭后只在你点名时使用。默认由 boss 点名工位。「谁来挑工位」切换到「决策模型」后，服务可把任务简报发给所选模型，一次判断方向和难度。两种选法共用工位表，「同档随机」每次派活按各候选的权重（1–10）独立抽取，也适用于 T3，生图和评审始终按顺位。生图工位可以加多张，各自的名称和职责（如画风方向）可改，不分难度，由所选 CLI 的对话模型调用自身的生图服务。还可以加一道[合并前评审](skills/agentnave-review/SKILL.md)：按风险大小决定派谁来看，评审的员工只读不改，结论留作记录。

### 🧠 记忆与做梦

「设置 → 记忆」里可以配置做梦：独立直选已配置的本机客户端、账号、具体文本模型及可选推理档（默认沿用原生设置），复用已有模型选择器，没有工位也能配置，也不改动其他工位；自动整理默认关闭，开启后复用托盘巡检在后台空闲时低频增量整理（跳过近 2 小时仍活跃的会话；距上次通用整理满 6 小时且攒够 3 个新空闲会话触发，满 24 小时有 1 个即兜底，最多回看开启后 7 天），手动「立即整理」收进高级区并与自动整理共用同一份选择。存量只配置了旧工位的设置仍按原权限和原来源兼容并明确标示，界面不再提供选工位，重选后切为直选；旧选择或当前配置不可用时会明确提示，不会擅自替换或回落。每次先出计划再逐项跑：只列有新增待处理来源或待恢复提交的项（无新来源时不列入通用记忆，零模型调用），专业员工按项目范围各一项；一项一个独立上下文，按项串行，某项结果未知就停下，不排队也不重试。通用记忆按消息级水位线增量追踪，由服务校验后落盘，用户原话受保护，改动历史与撤销在托盘内透明可见；打开「补写项目踩坑经验」（默认关闭，手动与自动整理都遵守）后，会话中漏记的 Git 项目踩坑经验也会在对照该仓库现有文档查重后直接补写进对应仓库主工作目录的 `docs/lessons.md`（不暂存、不提交，留给后续会话随改动提交）；关闭时不读也不写任何仓库。这些改动在记忆页单独的折叠块里查看，不混进通用记忆的动态与记录。员工经验只由本机服务写入，模型只交建议，没核实过的观察留在原项目日志。梦境日记在数据根 `dreams/`，预览版不跑也不写。

### 📊 批量打分

boss 可以用 `score` 工具，把一批文字（支持直接内联或经本机 JSONL 清单文件 `items_path` 传入）或本机图片交给你在「设置 → 编排与工位 → 决策模型」里选好的来源逐项打分（本机音频、视频和 PDF 只能交给 Gemini，上传打分后即删除；本机媒体按文件头识别格式，清单按严格 JSONL 结构校验，不读 AgentNave 自身数据与系统凭据目录）。决策模型就绪时，已接入的宿主会自动装上 `agentnave-score` Skill，教 Agent 怎么拆题和设门槛：是/否、单选、打分三种检查，按调用时给的门槛判出留下、淘汰或待复核，也能取前 N 名。托盘顶栏的「打分」页只读展示每个任务：对象网格逐格出结果，当前对象的逐项检查条，主分数直方图加门槛滑条（拖动只在页面里重新筛选，不会重新打分），以及前 N 名；被打分的视频可以直接在页面里播放、拖动进度。

### 🤝 换个聊天接着干

对 boss 说「转交这个会话」，到新聊天说「接手」。额度用完写不了交接文档时，也能让新 boss 接手那个宿主的会话。

### 🧹 App 替你管杂事

首次打开时自动安装本机服务，办公室里弹出的两步新手引导带你选择要用的应用（一次完成安装服务、接入和开启可执行）并选好协作方式；模型先跟着各 CLI 自己的设置，引导可在「设置 → 关于」重新打开。接入应用时顺便装好 Skill，并自动开启可执行任务（可单独开关且关掉不丢原有模型设置）。CLI 有新版本时一键更新，没装的给出官方安装命令。App 和本机服务在 App 里更新（从 v1.19.1 起，更新前会先暂停新工作并检查在途任务、审批、排队、未收结果及内嵌终端，有未结项或未升级宿主连接会先暂缓并提示收尾，已替换服务但 App 失败时会保持暂停新工作并可重试，但不会恢复已中断任务或未落盘内容；自动检查只覆盖托盘更新和当前数据根内受管进程与连接，使用其他 `AGENTNAVE_DATA_DIR`、手动安装或未受管进程需自行确认收尾；从 v1.19.1 之前的旧版本首次升级、跨版本安装或强制退出可能中断在途任务并丢失未落盘内容，步骤见[从旧版升级](#从旧版升级)），旧工作区和员工留下的隔离目录一键清理，历史按你设的天数自动清理。

## 👀 谁当 boss，谁当员工

| 角色                              | 支持                                                                                                                                |
| --------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| **boss**（接入 AgentNave、负责派活） | Claude 桌面端、Claude Code、Codex CLI、CodeBuddy Code、WorkBuddy 桌面端、Grok CLI、Antigravity、Pi、DeepSeek Harness、ZCode、Hermes、Grok Bot（仅 Linux） |
| **员工**（被派活的 CLI）          | Claude Code、Codex CLI、CodeBuddy Code、Grok CLI、Antigravity CLI、Pi Coding Agent、DeepSeek Harness、ZCode                         |

宿主不会把单个任务派给自己的 CLI，但会议里可以有它的席位。

Codex 同时检测到桌面端内置 CLI 和独立 CLI 时，可在「设置 → 应用」页的 Codex「高级」里选择运行来源。默认「自动」优先使用内置版；固定选择的安装不可用时，派发会报错，不会改用另一份。

Antigravity 员工通过 agy 1.5.1 或更新版本的 ACP 运行。默认为「完全放开」。选择「自动」后，agy 会将需要确认的操作交给 boss，原生提问在两档都可代答。

在「设置 → 应用」页的 Claude Code、Codex 和 Antigravity 详情里可以新建独立运行环境（旧称干净账号）：App 只建一个干净的配置目录，不装接入、规则、Skill，也不写通用记忆的常驻块或记忆根写权限，在弹出的终端里登录一次即可；它和所选的原账号共用额度，多位专业员工的固定工位可选同一环境（已登记不代表已登录，同源已有环境时会提示复用），工位和会议成员都可以选它，名字后面会自动带上「· 干净」（Windows 上暂不支持 Antigravity，Antigravity 只能登录和平时同一个 Google 账号）。这三个 CLI 的默认账号也可以起显示名，账号列表、终端标题和工位选择里都用它。旧版本给干净账号写过的目录写权限没有逐项归属记录，升级后原样保留并提示，不会自动撤销。

Grok Bot 只能在 Linux 上接入，不支持 macOS 和 Windows App，也看不到它的模型和会话记录，详见[无头 Linux 宿主指引](docs/linux-headless.md)。

收件与唤醒按宿主可核实的运行环境自动选择：支持 MCP Tasks 的连接以等待任务运行（是否转后台或开新轮取决于宿主与环境）；Claude Code 交互终端未关闭自动后台时使用 1500 秒长等并在满阈值后转后台唤醒；非 T3 的交互 Antigravity CLI 与 macOS `Antigravity.app`（`>= 2.40.1`）在确认开启 `tools.wait.background="always"` 时走后台 `wait`（且 `start_agent(wait=true)` 免前台阻塞直接返回回执并引导后台 `wait`），其中有效 `timeoutSeconds` 足够且配置未晚于宿主启动修改时复用 1500 秒后台长等；非 T3 的 Grok CLI、CodeBuddy 交互 CLI 与 macOS DeepSeek Harness 桌面版在核对进程链、版本与后台能力后通过只读 `inbox_watch` 后台监听自唤醒，收到信号后用 `wait(0)` 收取结果；其余宿主或未核实环境（含禁后台、非交互或经共享 gateway 运行的 Hermes）保守走前台 `wait`。需要整批等齐时（如多路探索或对比汇总），可一次 `start_agent(wait=true)` 立即等齐本批（Claude Code／Codex 等宿主可少走一轮；上述后台监听宿主则直接返回派发回执并给出 `--gather` 监听命令，不卡前台）或在 `wait=false` 后给 `wait` 传 `gather=true`（仅对 `wait` 后台化的 Antigravity 及先派后等、分次混派场景适用）：部分任务正常结束不打扰，全部结束、需要决策或出现失败与阻塞时才唤醒一次收齐；耗时差异大的执行任务或混跑时继续用普通 `wait` 逐个收。员工写完答复却留着后台任务挂满 6 分钟时会提醒一次，并附上已写答复预览，方便判断是继续等还是直接取消收尾。

`wait` 默认在整份回执的 8000 字节预算内返回全文。放不下的答复会写入 Markdown 附件，回执附上摘要和章节行号供查阅。自动摘录会标明来源，章节目录放不下时省略。

## 🎀 员工图鉴

<p align="center">
  <img src="docs/assets/readme-cast-zh.webp" alt="办公室里的十三位小人：Claude、GPT、Gemini、Grok、DeepSeek、GLM、Qwen、Kimi、MiniMax、混元、豆包、Muse 和新同事" width="100%">
</p>

小人按**模型家族**分配，不看用的是哪个 CLI：用 Codex CLI 跑 GPT，出场的就是 GPT 那位小龙娘。没有专属形象的模型由「新同事」代班。
在 App 的「设置 → 角色形象」页可以切换 CSS 小人与视频小人包，也可以按模型家族上传一套自定义 CSS 小人，见[自制与更换办公室 CSS 小人教程](docs/custom-characters.md)。

## 🚀 快速开始

先准备好 [`uv`](https://docs.astral.sh/uv/)、Git，以及至少一个已经登录的 CLI。AgentNave 不帮你安装或登录 CLI。

### 方式一：托盘 App（macOS、Windows，推荐）

1. 到 [Releases](https://github.com/TimWongUp/agentnave/releases/latest) 下载安装包：macOS 用 `AgentNave_<版本>_universal.dmg`，拖进「应用程序」；Windows 用 `AgentNave_<版本>_x64-setup.exe`。
2. 打开 App，本机服务会自动安装，按办公室里弹出的两步新手引导选择应用并选好协作方式。配套 Skill 在接入时自动装好。
3. 回到宿主里说一句试试：

   ```text
   用 agentnave 让两位员工各自回答一遍：这个仓库是做什么的？
   ```

从源码构建并在本机切换到已合入的提交，可以用 [macOS 安装与回滚脚本](docs/installation.md#local-macos-builds)。

### 方式二：手动安装（Linux，或不装 App）

当前配套版本是 **`v1.22.1`**，运行时和 Skill 都要从这个 tag 安装：

```bash
uv tool install --python 3.12 "git+https://github.com/TimWongUp/agentnave.git@v1.22.1"
```

v1.19.1 开始提供更新前检查；首次通过托盘从 v1.19.0 或更早版本升级时仍由旧版更新器执行，请先手工收尾。托盘更新会自动预检，手动安装、手动跳版、其他数据根和未受管进程没有自动预检，需自行收尾；失败时不会恢复已中断任务或未落盘内容。更新后按提示重连 MCP。从 v1.19.0 之前的版本升级，仍应先读 [v1.19.0 的升级说明](docs/releases/v1.19.0.md)。v1.19.1 仍保留旧 Bot、总管和房间入口；升到 v1.22.1 前，见[从旧版升级](#从旧版升级)、[v1.22.1 的升级说明](docs/releases/v1.22.1.md)、[v1.21.0 的升级说明](docs/releases/v1.21.0.md)、[v1.20.3 的升级说明](docs/releases/v1.20.3.md)和 [v1.20.1 的升级说明](docs/releases/v1.20.1.md)。

然后按[安装指南](docs/installation.md)注册 MCP、安装 [agentnave-manager](skills/agentnave-manager/SKILL.md)（只开会档改装 [agentnave-meeting](skills/agentnave-meeting/SKILL.md)）和 [agentnave-handover](skills/agentnave-handover/SKILL.md) Skill，再做验证。
安装指南本来就是写给 Agent 看的，可以直接交给你的 Agent，让它照着检查和安装。
**无头 Linux（没有 App）**：比如 Grok Bot 这类跑在 Linux 上、只能以 MCP 连接器接入的 bot，加载 [agentnave-setup](skills/agentnave-setup/SKILL.md) 完成新装初始化、升级检查、迁移修复或配置修改，配置文件的细节见 [无头 Linux 宿主接入指引](docs/linux-headless.md)。

任务和会议的历史保存在 `~/.agentnave/`（也可以用 `AGENTNAVE_DATA_DIR` 指定别的目录）。各 CLI 的登录、配置和原生会话仍归 CLI 自己管。

### 从旧版升级

v1.19.1 是过渡版本：它仍能处理旧房间，并在托盘内更新前检查未结项。要升到 v1.22.1，按顺序做：

1. **还在 v1.19.0 或更早**：不要用 App 内更新直接跳到最新版。先手工结束在途工作，再从 [v1.19.1 发布页](https://github.com/TimWongUp/agentnave/releases/tag/v1.19.1)下载安装过渡版。
2. **在 v1.19.1 里收尾**：答复审批和提问，收取结果，等房间发言和下级派活结束（或取消），排空排队消息，关掉聊天、调教和登录终端。想按总管的提议卡建 Bot，也在这一步做。
3. **再升级**：更新到 v1.22.1，并按提示重连 MCP。在托盘第一次保存员工或在「记忆」设置里更换专业员工根目录时，App 会核验本机服务与所有已连接端均报告 `bots_version: 3` 后把 `bots.json` 升到 v3（记录顶层 `root`，默认 `~/.agentnave-bots`，与通用记忆根默认 `~/.agentnave-memory` 禁止重合或嵌套）；旧 v1/v2 仍可读历史但不自动升级，未升级前不能写入新的项目经验或导入，旧版（含 v1.19.1 及仅支持 v1/v2 的版本）也会拒绝 v3 写入。升级或切根期间会写入 `bots-migration.json` 暂停员工写入和新启动，原目录保留不自动删除；若中途中断，重启托盘即可自动核验恢复或撤回复制件，回退旧版后切勿把旧目录当作最新副本回填。

手动安装没有自动检查，第 2 步要自己核对。跳过过渡版、手动覆盖安装或强制退出，可能中断在途任务并丢失未落盘内容。升级后的版本只显示任务已中断和已保存的历史，不回写、不恢复旧调用、不自动重派；需要继续请重新派发。

## 🐝 三级蜂群与分工

普通任务默认单向派发。用户为当前任务启用蜂群后，主 Boss 按交付单元派子 Boss，只有用户点名的专业员工、跨机任务和生图工位由主 Boss 直接安排。子 Boss 按简报自行决定是否派第三层，负责实现、按需独立评审、返工、复核和验收。评审者使用只读新会话，和普通执行者、专业员工一样不能再派人。主 Boss 核对产物、评审记录和检查结果。

主 Boss 在 `start_agent` 的任务项或 T3 的 `recommend_seat` 里显式传 `swarm_role="sub_boss"`。T3 使用原生委派。其他宿主须开启任务编排，子 Boss 只经本轮受控通道派发，令牌绑定组归属、目录边界和读写上限。等待下级时释放运行槽位与账号名额，结果和提问逐级回传。任务视图保留 `invocation_id`、`parent_invocation_id`、`root_invocation_id`、`dispatched_by`、`delegation_depth`、`swarm_role`、`turn_index`，并可提供 `swarm_phase` 与 `swarm_pending_asks`。

## 🧭 分工：AgentNave 管什么

AgentNave 只负责把活派出去、管好进程、把结果原样带回来。怎么拆任务、找谁、要不要复核，都由 boss 来定，因为完整的上下文在 boss 手里。

| AgentNave                | boss                           |
| ------------------------ | ------------------------------ |
| 启动和停止各家 CLI       | 规划和拆分任务                 |
| 盯着任务跑完，不留残余进程 | 选谁来做、用什么模型           |
| 把结果原样带回来         | 同时派几位、要不要复核         |
| 保存任务和会议记录       | 失败了要不要重试               |
| 主持会议的轮次           | 谁来答、按什么顺序、答得行不行 |

AgentNave 默认让派出去的 CLI 完全放开权限，也可以在 App 里选择自动审批。Claude 交互模式与 Antigravity ACP 运行时，仍要确认的弹框由 boss 代答。
AgentNave 没有给人用的命令行，你只需要跟 boss 说话。

<details>
<summary>🔒 任务的去留与安全</summary>

宿主关闭时，AgentNave 会停掉还在跑的员工，已保存的记录还在，保存的会议和聊过的会话之后都能继续。

**AgentNave 不是沙箱。** 它只负责管好进程，员工能做什么取决于各 CLI 自己的权限设置。需要严格隔离时，请用操作系统级别的隔离。

</details>

<details>
<summary>🛠️ 开发与验证</summary>

下面的检查用于开发用的 checkout，不适用于上面的 `uv tool` 安装。完整流程见 [CONTRIBUTING.md](CONTRIBUTING.md)。

```bash
uv sync --locked --all-groups
uv run ruff format --check .
uv run ruff check .
uv run pyright
uv run pytest
```

</details>

## 🤝 参与贡献

欢迎通过 GitHub Issue 和 Pull Request 参与，开发流程和验证要求见 [CONTRIBUTING.md](CONTRIBUTING.md)。
安全漏洞请不要发公开 Issue，按 [SECURITY.md](SECURITY.md) 走仓库的私密报告渠道。

## 🙏 致谢

- [magpie](https://github.com/yetone/magpie)（MIT）：托盘查看会话的思路、读取 Claude／Codex 会话记录判断 boss 所在应用的做法，以及 Claude 交互终端（`claude_tui`）的兼容加固与运行中实时引导的粘贴前缀／转录队列确认做法。
- [T3 Code](https://github.com/pingdotgg/t3code)（MIT）：Antigravity ACP（`agy_acp`）协议驱动、后台唤醒判定、并发 `session/prompt` 实时引导与避坑实践，Pi RPC 模式（`pi_rpc`）运行中插话的排队确认、压缩期扣住与停止前清队列做法，不支持插话的 CLI 停轮重发的做法，以及 bot、干净账号与各 CLI 换配置目录时的登录隔离做法。
- [Orca](https://github.com/stablyai/orca)（MIT）：bot 与干净账号设计，以及实时引导与轮后排队分离、当前回合历史落盘的交互语义。
- [DS-Bot](https://github.com/Fei-Craft/DS-Bot)（Apache-2.0）：bot 预设、长期会话与单向派活叫醒设计参考。
- [LobeHub Icons](https://github.com/lobehub/lobe-icons)（MIT）：CLI 图标。

## 📄 许可证

AgentNave 以 [MIT 许可证](LICENSE)发布。
