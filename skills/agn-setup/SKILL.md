---
name: agn-setup
description: AgentNave（AGN）的无头 Linux 宿主（没有托盘 App，bot 作主管，经 MCP stdio 和 shell 接入）安装、配置与排障修复指引：新装完成后初始化、升级后迁移与重连检查、实例重建或迁移后修复、修改配置（启用或暂停 CLI、默认模型、思考档位、模型范围（指定或全部）、编排方式、分工工位、判断模型、评审分工、Skill 切档）时必须加载。已有配置时先用大白话展示当前设置并只改要改的部分。普通派活、开会和代码评审不触发。
---

# AgentNave 无头宿主设置与修复

本 Skill 给无头 Linux 宿主上的 bot 读，用于新装初始化、升级检查、实例重建或迁移后修复、修改配置。所有 JSON 字段定义、校验规则、故障排查与升级迁移细节都以 [docs/linux-headless.md](https://github.com/TimWongUp/agentnave/blob/main/docs/linux-headless.md) 为准，读取时把链接里的 `main` 换成已装版本的标签（如 `v1.22.1`，版本见 `uv tool list`）；本文件只定交互流程和安全边界，不复制字段规范。下文的“§”均指 `docs/linux-headless.md`。

## 总规则

- **先看现状，再决定问什么**：开始前先读取数据根目录（`${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}`）的现有配置，并用 `list_members` 核对（连接器不可用时改用独立 stdio 客户端，见 §5.3）。已有配置时先用大白话告诉用户当前开了什么、哪些处于暂停，再只问用户要改的部分；严禁整份重写覆盖旧文件。用户暂停过的工具标为“已暂停”，未经用户明确说恢复不得改动。
- **宿主无关、小白友好的交互**：宿主有原生交互卡片（单选、多选、可自填）就用卡片；没有就用编号选项。**一次只问一件事**，每个选项标注是否推荐及简短理由。面向用户的提问、选项标签和角色说明一律用日常语言写清楚“这项设置实际做什么”，不要把内部术语（如 `explorer-easy`、`review-verify`、`orchestration preset`、`picker`、`any_model`、`list_members`）当主标签，最多在有帮助时用括号轻轻带一下。涉及授权（开启自动分工、恢复暂停的工具、调整权限、改旧记录自动清理天数）的问题，把后果写在题面里。
- **选项只来自本机实测**：检测命令前先补上 `export PATH="$HOME/.local/bin:$PATH"`，避免无头非登录 shell 漏掉本地安装路径。只列出本机已装的工具，并用各 CLI 自己的命令读取实际可用模型、默认模型与思考档位；无 `members.json` 时 `list_members` 虽会展示只读 `PATH` 探测结果（`configured: false`、`login_verified: false`），但既不代表已配置也不验证登录或探测模型，不能误当已配置或可选模型清单。不要照搬其他机器的组合，也不要列出未安装的工具；用户点名要用未安装的再按 §1.2 引导安装。
- **必须问用户，不得代决**：启用哪些 CLI、每个 CLI 要启用的模型范围（指定列表或“启用这个 CLI 的全部模型”）、默认模型、默认思考档位、协作/编排方式、由谁来挑助手、调研类与执行类工位、是否开启代码审校及三个审校分工，一律由用户拍板。bot 不得擅自选定、省略提问，也不得默认勾选“启用这个 CLI 的全部模型”。
- **其余用默认值，不写 `permissions.json`**：同时运行上限、旧记录自动清理天数、单账号并发上限等直接沿用默认值，在写前确认和最终总结里一句话说明即可。不要创建或修改 `permissions.json`，也不要显式写 `permissions` 字段；未写时服务按默认 `full`（完整权限）运行（§3.4）。本机已有 `permissions.json` 时原样保留，并按 `list_members(provider="all")` 里各平台的 `permission` 如实告诉用户每个工具现在的权限。只有用户主动要求调整某个 CLI 的权限时，单独确认后果后再按 §3.4 / §7.3 处理。
- **写前简洁确认、写前备份、原子写入、写后校验**：写入前用几句简短的大白话总结要改什么（不要堆文件名、JSON 键、`.tmp` 原子写入等内部细节，也不要提 `apps`/`effective_apps` 这类术语；只有用户追问时才展开），并说明权限：没有单独设过就说“**权限沿用默认 full**”，设过就说“**权限保持现在的设置**”并列出来。用户确认后再先备份、用 `.tmp` 写完再替换落盘，改完立刻校验。
- **绝不回显密钥**：读取 `decision-keys.json` 或 `$DSH_HOME/.env` 检查现状时，只汇报文件是否存在、包含哪些 key 名，不打印值。

## 确认场景与现状

先按本机状态确定本次是哪一类场景，再决定后续步骤：

- **新装**：数据根为空或没有 `members.json`，从「检查安装与接入」开始走完整流程。
- **升级**：已安装且已有配置，但刚升级或版本不一致。先提醒按 §2.2 结束在途任务、备份整个数据根、确认是否涉及跨版本数据库迁移（如 1.0 以前或 v1.12 升级会单向迁移 `agentnave.db`）；升级后重连 MCP，重新复制匹配版本的 Skill（包括本 Skill 自身），再对比并补齐用户需要调整的新增配置。
- **实例重建或迁移后修复**：先核对 `agentnave-mcp` 路径与版本、宿主连接器状态、`AGENTNAVE_DATA_DIR` 是否指向正确目录、现有配置文件是否损坏（`*_error` 字段）、CLI 是否仍在且已登录、Skill 目录是否完整且版本匹配，只修复缺失或损坏的环节。
- **修改配置**：先用大白话展示当前设置，列出可改项，只针对用户选中的项目提问和做增量修改。

查看安装和现有配置（不会修改文件，也不打印密钥值）：

```bash
export PATH="$HOME/.local/bin:$PATH"
which agentnave-mcp; uv tool list | grep agentnave
ROOT="${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
ls -la "$ROOT" 2>/dev/null || echo "数据目录尚未创建: $ROOT"
python3 - "$ROOT" <<'PY'
import json, sys
from pathlib import Path

root = Path(sys.argv[1])
for name in (
    "members.json",
    "orchestration.json",
    "seats.json",
    "decision-model.json",
    "review-slots.json",
    "permissions.json",
    "settings.json",
    "cli-defaults.json",
):
    p = root / name
    if p.exists():
        print(f"=== {name} ===")
        print(p.read_text(encoding="utf-8"))
dk = root / "decision-keys.json"
if dk.exists():
    try:
        keys = sorted((json.loads(dk.read_text(encoding="utf-8")).get("keys") or {}).keys())
    except (ValueError, AttributeError):
        keys = "文件损坏，未显示内容"
    print(f"=== decision-keys.json (keys only) === {keys}")
PY
```

再调用 `list_members()`（按需辅以 `list_members(provider="all")` 或 `list_members(seat=...)`），结合文件内容用大白话向用户汇报现状：哪些工具在用、哪些已暂停、各自的默认模型和思考深度（或是否开放全部模型）、当前的协作方式和挑助手方式、调研/执行分工、代码审校分工、权限情况（没单独改过就说“沿用默认 full”），以及有没有报错。

## 检查安装与接入

确认 `agentnave-mcp` 可执行且版本符合预期；不对时按 §1.1 安装或升级，并确保遵守 §2.2 的升级前检查。

宿主侧接入：
- 已存在 `agentnave` stdio 连接器且状态为 `connected` 时不重复创建，不要例行删除连接器；若刚升级或工具对不上，先重连再查 `list_members`。
- 未接入时添加 stdio 连接器，命令填 `agentnave-mcp` 的完整绝对路径（如 `/home/<user>/.local/bin/agentnave-mcp`），`args` 为空。Grok Bot 等宿主的具体操作见 §2.1 和 §6.2。
- 会话身份 `manager_session_id` 按 §2.3 处理：优先读宿主原生会话 ID；没有时为每个聊天生成一次 UUID 长期复用，不要跨聊天共享，不要把固定聊天 ID 写进共享 MCP 配置。

## 检测本机 CLI 与选组员

只看本机装了哪些 CLI（不在此步触发登录）：

```bash
export PATH="$HOME/.local/bin:$PATH"
for c in pi codebuddy dsh codex agy claude grok zcode; do
  printf "%-10s " "$c"
  command -v "$c" || echo "未安装"
done
```

命令名与 AgentNave 内部组员名不一致的项必须转换：`dsh` → `deepseek`，`agy` → `antigravity`。配置文件和 `list_members` 一律使用组员名（§3.1）。

用卡片或编号选项单独问用户要启用哪些工具（修改配置时只问要新增或暂停哪些）：
- 选项只列上面检测到的已装工具，用大家认得的名字（可括号注明命令名）。
- 曾被用户暂停的工具标为“已暂停”，不默认勾选；用户明确说恢复才动。
- 未安装的工具不放进选项；用户点名要用时再按 §1.2 引导安装（例如 `dsh` 需要 Node ≥ 22.19）。

## 登录检查与安全收集凭据

只对本次准备启用且需要验证的 CLI 逐个检查，一次一个。跑命令前同样带上 `export PATH="$HOME/.local/bin:$PATH"`，用非交互最小请求测试是否已登录，例如：
- `pi -p "回复：好了"`
- `codebuddy -p "回复：好了"`
- `dsh --profile headless --json "回复：好了"`
- `codex exec "回复：好了"`
- `claude`、`grok`、`agy` 用各自的 `-p` 非交互模式跑同一句（§1.2）
- `zcode` 由服务经它的 `app-server` 调用，不用这种单次命令测试；登录按它自己的方式确认，接入后再用最小派发自检

能正常回复就跳过登录提问。未登录时问用户现在登录还是暂不接入；选择暂不接入时，本次不将该 CLI 写进启用名单。

登录只有两种途径：把桌面或终端交给用户自己扫码和网页登录（如微信扫码、`codex login`）；或运行 CLI 自带的登录命令。所有场景遵守以下安全规则：

- **禁止在聊天中收集长期凭据**：绝不让用户把密码、API key、refresh token 或其他持久性凭据贴进聊天。API key 必须通过宿主的安全密钥表单或掩码输入收集，写入目标文件（如 `$DSH_HOME/.env` 或 `decision-keys.json`）后立即 `chmod 600`，绝不回显。
- **无头环境必须走 `--no-browser` 等需回传授权码的流程时**：
  1. 优先把桌面或浏览器交给用户本人完成登录，或使用宿主提供的安全表单、掩码输入收集授权码。
  2. 没有安全表单时，引导用户通过本地一次性受限通道或临时文件提交：在 `umask 077` 下创建权限 `600` 的用户私有临时文件，由用户在终端写入，登录命令经 stdin 或重定向读取后**立即 `rm -f` 删除**。不要把授权码放进命令行参数，避免留在 shell history 或进程列表里。
  3. 万不得已必须经聊天回传**一次性、短时效 OAuth 授权码**时，先提示用户该码用完即失效、并在完成后视需要撤销；**收到后绝不复述或引用授权码原文，绝不写入日志、临时记录、命令回显或最终总结**，只通过 stdin 或受限临时文件交给登录命令，用完立刻清理。
- **意外泄露处置**：用户若误将长期 token、密码或 API key 贴进聊天，立刻停止使用并提醒尽快轮换或吊销，不要复述其内容，不要写进任何文件或总结。

登录完成后再跑一次最小回复验证。

## 逐项询问必须由用户决定的配置

一次只问一件事，每个问题都用原生卡片（若支持）或编号选项。修改配置时只问用户要改的项。

### 每个工具用哪些模型（写入 `members.json`）

先用本机命令（同样带 `export PATH="$HOME/.local/bin:$PATH"`）查出该工具可用的模型和默认模型：
- `pi --list-models`
- `codebuddy --help`（看 `--model` 一行）
- `dsh --profile headless --dump-config`（看 `agent-default-model`）
- `agy models`
- 其他 CLI 用它自己的模型列表命令或界面查；查不到就请用户给出模型 ID，不要猜

对每个本次启用或要修改的工具，**固定分两步问**（不要再额外单独问一次“要不要不限模型”）：

1. **第一步：多选要启用哪些模型**
   - 直接在这个工具的模型选择卡里放一个选项：**“启用这个工具的全部模型（以后新增模型也能直接用）”**（对应内部 `modes.<mode>.<cli>.models: []`，绝不默认勾选）。若用户只想用工具自带的默认模型，也可提供“只用工具自带默认模型”（对应 `clis.<cli>.models: {}`）。
   - **思考档位变体分组**：如果某工具把思考档位编码进模型 ID（例如 `agy` 的 `gemini-helium-low` / `gemini-helium-medium` / `gemini-helium-high` / `gemini-helium-xhigh`），**每个不同模型只给一个选项**（例如 `gemini-helium`），选中即启用它在本机检测到的全部档位变体。**绝不能**把不同模型合并成一个选项（例如 `glm-5.3` 和 `glm-5.3-flash` 是两个不同的模型，必须分开列）。
   - **超过 6 个模型时**：在卡片上方用纯文字列出本机检测到的全部模型 ID，并允许用户自定义输入，避免卡片太长看不全。
2. **第二步：选默认模型**（以及必要的默认思考深度）
   - 从第一步已选的模型里单选一个作为默认模型，把工具自身默认标为推荐。
   - **第一步只选了 1 个模型**（或选了“只用工具自带默认模型”）时，**自动跳过**选默认模型这一步。
   - 第一步选了“启用这个工具的全部模型”时，让用户从实测模型里挑一个默认（或沿用工具自带默认）。
   - 如果默认模型实测支持多种思考深度（无论是独立档位字段还是编码在模型 ID 里的变体），再单独问一句平时默认用哪一档（只列实测支持的档位，工具默认标为推荐）；只有一种或沿用工具默认时跳过。

面向 bot 的写入校验提醒：
- `members.json` 中 `modes`、`overrides`、`default` 引用的具体模型必须先声明在 `clis.<cli>.models` 中（§3.1）。
- 已有配置里若有 `clis.<cli>.allowed_models`（桌面 App 会写），服务只认它，不看 `modes.<mode>.<cli>.models`：用户选“全部模型”时把它改成 `null`，选指定模型时把它改成同一份列表（§3.1）。没有这个键就不用加。
- “平时派活”和“开会讨论”（`task` / `discussion`）两个场景是否用同一组工具和模型，按现状一起核对；改旧文件时只增量改用户指定的部分。

### 协作方式与任务分工（写入 `orchestration.json` / `seats.json` / `decision-model.json`）

以下问题必须**拆成独立的卡片/问题依次问，绝不把调研和执行工位塞进同一个组合选项**：

1. **协作方式**（`orchestration.json` 的 `preset`），用日常语言向用户解释：
   - **关闭自动分工**（`off`）：每次派活前都先问你用哪个助手。
   - **只开会讨论**（`meetings`）：只让你选的几个助手一起出主意、讨论，不私下派活（安装互斥的 `agn-meeting` Skill，且须按包内 `orchestration_rules.json` 把对应规则写进 bot 指令入口，见 §3.2）。
   - **分工协作**（推荐常用，`split`）：在你确认的任务里，按下面分好的工位直接派合适的助手干活；不过同时改同一批代码、或主动开会仍会先问你。
   - **自定义规则**（`custom`）：自己写一套协作规则正文。
   - *给 bot 的说明*：旧配置里可能还能见到 `parallel` 或 `decision` 这两个旧名字，服务端只作向后兼容读取、行为等同「分工协作」（`split`）。**不要**把它们当成独立选项推荐给用户；在现有配置里看到时，用大白话告诉用户“这是旧写法，效果跟分工协作一样”。

选了「分工协作」或「自定义规则」后，继续分开问（**绝不要写 `apps` 和 `effective_apps`**，原因见 §3.2）：

2. **由谁来挑助手**（`seats.json` 的 `picker`）：
   - **由我按分工点名**（推荐默认，`boss`）：直接按下面配好的工位派人，简单透明。
   - **交给判断模型自动挑**（`decision`）：每次派活前先让专门的判断模型选最合适的助手。要向用户说清楚后果：这可能会把任务简报发给所选的判断服务商，并且需要额外填服务商接口和密钥（`decision-model.json` 与 `decision-keys.json`）。
3. **调研类任务派谁做**（只读：查资料、读代码、找原因，对应 `explorer-easy` / `explorer-medium` / `explorer-hard`）：
   - 分开或按简单 / 中等 / 困难确认（中等可选，用不到可不设），用大白话说明难度怎么分：简单 = 快速查文件、找信息；中等 = 读一块代码、梳理逻辑；困难 = 复杂问题排查、深入分析。
4. **执行类任务派谁做**（会改文件：写代码、修 bug、改文档、处理数据，对应 `worker-easy` / `worker-medium` / `worker-hard`）：
   - 同样独立于调研类来问，按简单 / 中等 / 困难确认（中等可选）：简单 = 小修改、补文档；中等 = 常规功能开发与修 bug；困难 = 复杂重构、棘手改动。
   - 面向 bot 的约束：工位选项只能从已启用且已实测到具体模型 ID 的 CLI 里选（工位必须填具体模型 ID，不能填“默认模型”，结构见 §3.2）。只接入一个 CLI 时不给多 CLI 方案。用户有需要时再问专项/生图助手（`custom` / `image`）、备选顺位（`fallbacks`）或同档随机挑（`random_candidates`）。
5. **规则块开关（可选）**：仅在用户要求判断模型选位、并行写入由主管决定、主动开会、主管只统筹不动手（`lead_only`）、主干自己写（`boss_core`）或开会默认席位时，按包内 `orchestration_rules.json` 的 `order.<档位>` 拼出规则放进 bot 指令入口（§3.2）；默认分工协作档不写规则块，bot 按 `agn-manager` 的 `references/headless.md` 执行。

升级场景若发现旧 `orchestration.json` 里仍含工位字段或存在旧 `decision-seats.json`，按 §3.2 提示用户确认迁移到 `seats.json` 与 `decision-model.json`。

### 代码审校与三个审校分工（`agn-review` / `review-slots.json`）

先用一张独立卡片问**要不要开启写完代码后的自动审校**（用大白话说明：开启后每次改完代码会按改动大小派只读审校员查问题，能少漏 bug，但会多花一点额度）。

开启时，**用独立卡片/问题**让用户拍板全部三个审校分工，主标签用日常语言（括号里轻轻带上内部名供排查对照，见 §3.3）：
- **写完代码后的主审校**（看完整改动，查逻辑、边界和隐患；`review-main`）
- **小改动的快速检查**（改动很小、只动局部时快速过一遍；`review-quick`）
- **高风险改动的独立验收**（换个助手或新开一条线复核高风险改动、并在修完后验证问题确实解决；`review-verify`）

选项只能由用户已启用工具和实测模型组成（例如三个都用同一个、主审校/快速检查与独立验收分开用不同模型、或逐个自选）。如果用户明确选择“只配主审校，另两项跟着它走”，必须讲清效果（独立验收继承主审校时也会新开一条独立对话来查）。bot 不得替用户决定快速检查或独立验收的归属，也不得默认留空。

### 默认设置（不逐项提问）

以下设置不打扰用户，写入时沿用默认值，只在总结里一句话说明随时可改：
- 同时运行上限 12 个、旧记录保留 90 天（提醒用户：超过 90 天的旧对话会自动清理，想改 30 天、180 天或永久保留随时说）、单个账号默认同时最多 6 个。对应 `settings.json` 的 `max_running: 12`、`history_retention_days: 90` 及默认不写的 `account_concurrency`（§3.5）。
- 不写 `permissions.json`，也不显式写入 `permissions`；默认按 `full`（完整权限）运行（§3.4）。

修改已有 `settings.json` 时只增量改需要改的键，保留其余已有键。

## 写入前确认

收集完所有决定后，**在写任何文件前**给用户发一段简短的大白话确认（有确认卡片就用卡片），包含：
- 要开启、改动或暂停哪些工具及各自的模型/默认思考深度（如果是增量修改，只说这次改哪一项）；
- 协作方式、由谁挑助手、调研类与执行类各难度派谁做；
- 是否开启代码审校，以及主审校 / 快速检查 / 独立验收各自派谁；
- 是否安装或切换对应的助手技能（如从分工协作切到只开会时会换掉另一份）；
- 权限：没有单独设过时写**“权限沿用默认 full（完整权限）”**；已有设置时写明各工具现在的权限并说本次不改（用户主动要求改某工具的权限时，单独写清楚）；
- 一句话带过默认值（同时最多跑 12 个、旧记录 90 天后自动清理；有需要密钥的判断服务时会提示安全保存）。

**不要**在确认文案里堆文件名、JSON 键名、`.tmp` 原子写入等内部细节，也**不要**出现 `apps`/`effective_apps` 这类术语。用户追问“具体改哪个文件、哪些字段”时再展开说明。用户明确确认后，才执行写入。

## 备份与原子写入

写前先备份整个数据目录。备份里会包含 `decision-keys.json` 等密钥文件，所以放在只有本人能读的新目录里，并在总结里提醒用户确认无误后可以删掉旧备份：

```bash
ROOT="${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
mkdir -p "$ROOT"
B="$(mktemp -d "$HOME/agentnave-backup-$(date +%Y%m%d)-XXXXXX")"   # 每次一个新目录，权限 700
cp -a "$ROOT" "$B/"
echo "备份目录: $B"
```

写入与修改原则：
- 用 `python3` 或 `jq` 读写 JSON，先写到同目录 `<文件>.tmp`，再用 `mv`（或 `Path.replace`）原子替换，避免半截文件损坏配置（§7.0）。
- **已有文件做增量修改**：先读现有 JSON，只改用户确认的键和子项，保留未涉及的字段（如已有其它 CLI、自定义工位、`t3` 段、`account_concurrency` 等）。
- **仅新建时写初始结构**；按 §3.1–§3.5 的格式写入，严禁写入 `apps`、`effective_apps` 或旧版 `review.json` / `decision-seats.json`；`permissions.json` 只在用户主动要求改权限并确认后才写（§3.4、§7.3）。
- 含密钥文件（如 `decision-keys.json`、`$DSH_HOME/.env`）写入后立刻执行 `chmod 600`。

## 安装或更新 Skill

按 §4 / §6.5 从已安装的 Python 包内复制 Skill，保证与当前运行的服务版本一致；使用动态命令查路径，避免写死 Python 次版本号：

```bash
export PATH="$HOME/.local/bin:$PATH"
SRC="$("$(uv tool dir)/agentnave/bin/python" -c 'import agentnave, pathlib; print(pathlib.Path(agentnave.__file__).resolve().parent / "skills")')"
DEST="<bot 的全局 skill 目录>"       # 例如 Grok Bot 为 "$HOME/agent-data/workflows"
MAIN=agn-manager                # 选「只开会」档时改为 agn-meeting
EXTRA=""                              # 确认启用评审时改为 agn-review
mkdir -p "$DEST"
BAK="$(mktemp -d "$HOME/agentnave-skill-backup-$(date +%Y%m%d)-XXXXXX")"   # 每次一个新目录
SWARM=""
[ "$MAIN" = agn-manager ] && SWARM=agn-swarm
for s in "$MAIN" $SWARM agn-setup $EXTRA; do
  # 先确认新版存在再动旧版：较早的版本没有随附 agn-setup
  [ -f "$SRC/$s/SKILL.md" ] || { echo "跳过 $s：这个版本没有随附"; continue; }
  [ -d "$DEST/$s" ] && mv "$DEST/$s" "$BAK/"
  cp -a "$SRC/$s" "$DEST/$s"
done
# Skill 原名 agentnave-*：换上新名后，备份并移走旧名那份
for s in manager meeting fleet setup review; do
  now="$MAIN"; case $s in setup|review) now="agn-$s" ;; esac
  [ -d "$DEST/$now" ] && [ -d "$DEST/agentnave-$s" ] && mv "$DEST/agentnave-$s" "$BAK/"
done
# agn-manager 与 agn-meeting 互斥：新的装好后，备份并移走另一份
OTHER=agn-meeting; [ "$MAIN" = agn-meeting ] && OTHER=agn-manager
[ -d "$DEST/$MAIN" ] && [ -d "$DEST/$OTHER" ] && mv "$DEST/$OTHER" "$BAK/"
if [ "$MAIN" = agn-meeting ] && [ -d "$DEST/$MAIN" ] && [ -d "$DEST/agn-swarm" ]; then
  mv "$DEST/agn-swarm" "$BAK/"
fi
echo "旧版 Skill 备份: $BAK"
```

`agn-handoff` 供桌面 App 交接工作区用，无头 Linux 上通常不需要安装。

## 写后校验与总结

先用服务自己的读取代码检查每个配置文件。`list_members` 不读判断模型、密钥和 `settings.json`，这些文件写坏了它也不报错：

```bash
export PATH="$HOME/.local/bin:$PATH"
"$(uv tool dir)/agentnave/bin/python" - <<'PY'
from agentnave import members, review_slots, seats
from agentnave.decision_model import read_decision_key


def decision():
    saved = seats.read_decision_model()
    source = saved.decision_provider if saved else "gemini"
    needed = seats.read_seats().picker == "decision" and source != "custom"
    if read_decision_key(source) is None and needed:
        raise ValueError(f"由判断模型挑助手，但没有 {source} 的密钥")


failed = False
for name, check in {
    "members.json": members.read_members,
    "permissions.json": members.read_permissions,
    "settings.json": members.read_account_concurrencies,
    "seats.json": seats.read_seats,
    "review-slots.json": review_slots.read_review_slots,
    "decision-model.json / decision-keys.json": decision,
}.items():
    try:
        check()
        print(f"正常  {name}")
    except Exception as exc:
        failed = True
        print(f"有错  {name}: {exc}")
raise SystemExit(failed)
PY
```

1. **配置校验**（bot 内部执行）：上面的脚本全部显示“正常”后，调用 `list_members`（连接器不可用时用 §5.3 的独立客户端）。期望：
   - `configured: true`，所有 `*_error` 字段为空；
   - 不带参数只返回每个 CLI 的汇总；具体模型、`effort` 用 `list_members(provider=...)` 逐个核对；
   - 开启分工后 `list_members` 不再单列“平时派活”的白名单，启用与暂停以写回的 `members.json` 的 `modes` 为准，直接读文件核对；
   - `orchestration` 符合预期（`split`/`custom` 时 `enabled: true` 且 `picker` 与各工位在列；`off`/`meetings` 时 `enabled: false`）；
   - 启用评审时，`review` 三个槽位（`review-main`、`review-quick`、`review-verify`）状态与配置一致；
2. **Skill 校验**：确认 `ls "$DEST"/agn-*/SKILL.md` 列出本次应装的 Skill（`agn-swarm` 随 `agn-manager` 安装），`agn-manager` 与 `agn-meeting` 没有同时存在，也没有留下已换新名的 `agentnave-*` 旧目录。
3. **可选最小派发自检**：新装、迁移修复后，或在用户同意消耗少量配额时，在同一连接内做一次最小 `start_agent` + `wait`（见 §5.2；关闭自动分工或只开会时不能传 `seat`，改传 `provider="<已启用的 CLI>"`；注意 `Supervisor model unknown` 警告属正常，不要因此重复调用）。修改普通设置项时，若用户未授权额外配额消耗，完成 `list_members` 校验即可。
4. **最终总结**（用大白话发给用户）：
   - 启用了哪些工具（哪些保持暂停），各自的模型范围、默认模型和默认思考深度
   - 协作方式、由谁挑助手、调研类与执行类工位分配（以及是否已把规则文字写进指令入口）
   - 是否开启代码审校，及主审校 / 快速检查 / 独立验收分配
   - 权限的实际情况（没单独设过就是**沿用默认 full（完整权限）**），以及默认值（同时最多跑 12 个、旧记录 90 天后自动清理、单账号默认最多 6 个；想改随时说）
   - 连接器状态与 Skill 安装位置
   - 校验与自检是否通过（没做真实小任务测试时说明原因）
   - 备份目录位置（出问题随时可回退）

以后要改配置、升级或修复时，直接再次触发本 Skill（并参照 §7、§8）。
