# 安装与升级指南

[English](installation.md) | **中文**

标准安装会将同一版本的 MCP 运行时与 `agn-manager` Skill 配对安装。先检查本机现有安装，再按以下五个步骤只补齐缺失项或执行明确请求的更新。各 Provider CLI 需单独安装并登录。

在同一系统用户和 `uv` 工具目录下，所有宿主共用一份运行时安装与启动器。各宿主带着自己的环境变量注册同一启动器并启动独立的 STDIO 服务进程；任务句柄不跨进程共享。新增一个宿主通常只需写入该宿主的 MCP 注册与 Skill 发现项，无需重复安装运行时。

MCP 服务提供参数与生命周期契约；Skill 负责指导 CLI 选择、模型选项、等待、取消与会话续接。两者都不安装 Provider，也不替调用方决定规划、评审或重试策略。不支持 Skill 的宿主可单独使用 MCP，但需自行提供调用指导。

**配套版本**：`v1.23.0` 包含运行时源码、`agn-manager` Skill 以及全部 CLI 参考文件。请从同一版本标签安装两个组件。

## 本机 macOS 构建安装

在独立终端中运行以下命令（需已安装 Git、Rust、Apple 命令行工具、Node.js 和 `uv`）。安装脚本会从指定提交打出干净归档（该提交须包含新版安装脚本）。普通 `install` 只接受已合入 `origin/main` 的提交。

```sh
scripts/install_local.sh install --ref origin/main --dry-run
scripts/install_local.sh install --ref origin/main
scripts/install_local.sh install --ref <branch> --dogfood
scripts/install_local.sh status
scripts/install_local.sh rollback
scripts/install_local.sh cleanup
```

`install --dogfood` 会显示试跑徽标、关闭该构建的在线更新，并允许安装未合入分支或提交用于本机实机验收（无需另跑预览版）。`status` 显示当前生效服务版本、试跑标记以及需要重连的宿主。`cleanup --dry-run` 列出可清理的非活跃槽位与过期未引用备份。

本机只有试跑版（`--dogfood`）与正式版两种安装。切换版本时直接运行 `install`，无需先 `rollback`。试跑未合入改动须在包含新版 `scripts/install_local.sh` 的工作树中执行。仅在主动退回试跑前正式版或故障恢复时使用 `rollback`。

安装脚本会在应用支持目录的 `local-install/` 下保留上一个 App、服务指针和 Studio 数据备份。从试跑版继续装新试跑版或正式版时，会沿用首次试跑前的恢复点（若正式版替代试跑版且 schema 变更或基线未知，则会基于试跑前 App/控制文件与当前 Studio 数据快照新建恢复点）。若任何数据库 `PRAGMA user_version` 已升高，回滚会拒绝覆盖，避免旧版无法打开迁移后的数据库。演练数据库迁移时请用 `sqlite3 .backup` 备份到副本目录，并以 `AGENTNAVE_DATA_DIR=<copy> uv run agentnave-mcp` 运行；演练 App 安装时请使用独立 macOS 用户并同时设置 `AGENTNAVE_LOCAL_APP_PATH`、`AGENTNAVE_LOCAL_APP_ID` 和 `AGENTNAVE_DATA_DIR`。

## 子代理编排提示

运行时会在每个派发任务和会议席位提示词前附加固定说明：完成交办任务、向主管汇报，且不要通过 AgentNave 再次调用工具或派发。受阻时直接回报主管。这是面向模型的指令，不是工具权限边界；服务不靠检查进程树来禁用工具，宿主识别仍为尽力而为。

## 1. 检查并复用运行时

当前 AgentNave 源码支持 Windows、macOS 与 Linux。请先安装 `uv` 和 Git，并将 `AGENTNAVE_RELEASE` 设为目标发布标签（本版本对应 `v1.23.0`），第 4 步安装 Skill 时使用同一标签。

安装前先检查现有环境：

```bash
uv tool list
uv tool dir
AGENTNAVE_MCP="$(uv tool dir --bin)/agentnave-mcp"
```

确认已装版本、来源及启动器可执行状态，并按第 3 步核对目标宿主现有 MCP 配置：

- 版本与来源匹配且启动器正常：直接复用 `AGENTNAVE_MCP`，跳过安装。
- 无运行时且无自定义注册：执行下方安装命令。
- 版本不同、启动器损坏或来源不明：替换前先说明差异。新增宿主不自动授权升级或修复共享运行时；升级共享运行时会影响所有指向该启动器的宿主，重连后生效，不要把 `--force` 当成默认动作。

仅在缺少运行时时执行：

```bash
: "${AGENTNAVE_RELEASE:?Set the chosen published release tag first}"
uv tool install --python 3.12 \
  "git+https://github.com/TimWongUp/agentnave.git@${AGENTNAVE_RELEASE}"

AGENTNAVE_MCP="$(uv tool dir --bin)/agentnave-mcp"
test -x "$AGENTNAVE_MCP"
```

将 `agentnave-mcp` 注册为 `agentnave`。历史记录默认保存在 `~/.agentnave/`（可通过 `AGENTNAVE_DATA_DIR` 指定其他绝对目录）。托盘 App 只读取自身环境变量中的 `AGENTNAVE_DATA_DIR`，从 Finder 启动不继承 shell 变量。

高级编排的工位表保存在同一数据根的 `seats.json`（默认 `~/.agentnave/seats.json`），决策模型保存在 `decision-model.json`；`orchestration.json` 只保存编排模式等设置。CLI 可用模型与员工确认保存在 `members.json`，评审槽位保存在 `review-slots.json`（旧版 `review.json` 只在新文件不存在时只读推导，见 ADR-0140）。在「设置 → 评审」按应用启用评审，并分别设置 AgentNave 和 T3 Code 的三个槽位，两端共用 `review-settings.json`（ADR-0172）。`auto_depth` 未设置时沿用「谁来挑工位」，手动切换后独立生效。`prefer_different_family` 默认开启，关闭后按配置顺序取第一个可用候选。若宿主缓存了工具列表，打开自动定深后仍找不到 `recommend_seat`，请刷新工具列表。

App 的「设置 → 编排与工位」负责保存编排配置，并按已接入的主管更新其全局规则中的 AgentNave 块。修改后用 `list_members.orchestration` 核对当前宿主的有效档位和工位；直接改 JSON 不会替 App 更新宿主规则。

开发者新增 Provider CLI 时，需同时接入员工与主管，按 `tests/test_architecture_invariants.py` 核对跨端注册表和默认零注入不变量，并在取得当次授权后完成真实调用验收（边界见 [AGENTS.md](../AGENTS.md)）。

当仓库变量 `PUBLISH_PYPI=true` 启用时（见 [发版流程](agents/release-process.md)），发布版本也会同步到 PyPI。PyPI 上线后提供两种方式对比：

- **长期使用（推荐）**：`uv tool install --python 3.12 agentnave` 安装持久化启动器，并保留空闲热更新中继能力。
- **免安装快速体验（无自动热更新）**：`uvx --from agentnave agentnave-mcp` 直接运行 STDIO 服务，不创建 `~/.agentnave/members.json`。

自 `v1.23.0` 起，若缺少 `members.json`，服务会自动回退到只读 `PATH` 探测（不写配置文件、不启动 CLI 验证登录；`list_members()` 返回 `providers`、`discovery.source = "path_fallback"`、`login_verified = false`）。显式指定 `provider` 的任务与显式 `members` 的会议可直接运行；如需保存默认模型、工位或会议席位，可使用桌面 App 或 `agn-setup` Skill。

最小无头注册示例（将启动器路径替换为 `$(uv tool dir --bin)/agentnave-mcp`，或用 `uvx --from agentnave agentnave-mcp` 快速试用）：

- Claude Code：`claude mcp add agentnave --transport stdio --scope user -- "$AGENTNAVE_MCP"`
- Codex CLI：`codex mcp add agentnave -- "$AGENTNAVE_MCP"`
- OpenCode（需 `v1.23.0+`；`~/.config/opencode/opencode.json`）：`mcp.servers.agentnave` 写为 `{"type": "local", "command": ["/absolute/path/to/agentnave-mcp"], "environment": {"AGENTNAVE_HOST": "opencode"}, "timeout": 360000}`
- 通用 `mcpServers` JSON 宿主：`{"command": "/absolute/path/to/agentnave-mcp", "args": []}`

Windows PowerShell 获取启动器路径：

```powershell
$AgentNaveMcp = Join-Path (uv tool dir --bin) "agentnave-mcp.exe"
if (-not (Test-Path -LiteralPath $AgentNaveMcp -PathType Leaf)) {
    throw "AgentNave launcher not found: $AgentNaveMcp"
}
```

Windows 原生调用使用 Job Object 管理进程树，无需 WSL。

Provider CLI 需按各自官方文档单独安装与登录。macOS 和 Linux 上，AgentNave 依次在继承的 `PATH` 以及 `~/.local/bin`、`~/.grok/bin`、`/opt/homebrew/bin`、`/usr/local/bin`、`~/.bun/bin`、`~/.npm-global/bin`、`~/.volta/bin`、`~/.cargo/bin` 查找可执行文件。Antigravity 员工使用原生 ACP（需 `agy` 1.5.1 或更新版本），默认完全放开，可在「应用」里切换为「自动」由 `agy` 审批并把其余权限请求转发给主管。

### 先确认已安装的 CLI 再定位

由 AI 助手协助安装时，先复用用户当前会话已选择的 CLI；若未提供，请先询问以下列表中哪些已安装（可多选，也可答“无”），再仅针对所选 CLI 运行 `command -v <cmd>` 或 PowerShell `Get-Command` 定位，不要全盘扫描或探测未选中的 Provider：

1. Grok CLI（`grok`）
2. Claude Code（`claude`）
3. CodeBuddy Code（`codebuddy`）
4. Codex CLI（`codex`）
5. Antigravity CLI（`agy`）
6. Pi Coding Agent（`pi`）
7. DeepSeek Harness（`dsh`；macOS 随 `DeepSeek Harness.app` 提供）
8. ZCode（`zcode app-server --stdio`；macOS 也支持官方 `ZCode.app` 的 Node 包）

## 2. 宿主识别与 Provider 排除

服务在启动时先读取 `AGENTNAVE_HOST`，否则在 macOS／Linux 沿祖先进程最多 32 层识别宿主；Windows 只读取该环境变量。允许值为 `codex|claude|codebuddy|workbuddy|grok|antigravity|pi|deepseek|hermes|opencode|zcode`，未知值使启动失败（v0.46.0 起不再支持 Gemini CLI 宿主，`gemini` 属未知值；Devin CLI 已撤掉，`devin` 同为未知值，App 启动时会删除它先前写入的接入内容；两者的历史会话仍可读取）。OpenCode 主管配置写入 `$OPENCODE_CONFIG_DIR`（默认 `$XDG_CONFIG_HOME/opencode` 或 `~/.config/opencode`）下的 `opencode.json`（若已有 `opencode.jsonc` 且无 `opencode.json` 则优先读写 `opencode.jsonc`）中的 `mcp.servers.agentnave`，条目严格遵循 OpenCode 官方 local schema：`type: "local"`、`command: ["<launcher-path>"]`、`environment: {"AGENTNAVE_HOST": "opencode", ...}`、`timeout: 360000`（不写 `enabled`/`args`/`env`）。无法自动识别时保持未知、不自我排除。`list_members` 的 `host`／`host_source` 可核对识别结果。

宿主自身 CLI 的私聊任务由 App 中该主管的「同款 CLI」选择决定：交给宿主自带子代理、由 AgentNave 启动或跳过（默认随宿主能力，Antigravity 由 AgentNave 启动，其他交给宿主自带子代理）。`AGENTNAVE_EXCLUDED_PROVIDERS` 只用来排除其他 Provider，与当前宿主相同的项不起作用；旧版文档让每个宿主写入排除自身的值，App 接入或自检时会自动从条目中去掉这一项，手动接入也无需再写。排除项仅限制单人任务；会议仍按 App 中的组员名单决定。

`AGENTNAVE_EXCLUDED_PROVIDERS` 取逗号分隔的 Provider ID（如 `codex,claude`），未知 ID 会直接阻止服务启动；修改后需重启服务生效。

## 3. 注册 MCP 服务

任何支持本机 STDIO MCP 的宿主都可注册同一绝对路径启动器。写入前先检查用户级和项目级配置，避免重复别名或被项目级配置遮蔽。

通用 `mcpServers` JSON 示例：

```json
{
  "mcpServers": {
    "agentnave": {
      "command": "/absolute/path/from/uv/tool/dir/bin/agentnave-mcp",
      "args": [],
      "env": {}
    }
  }
}
```

### 由 App 接入（保留下方手动方式）

托盘顶部导航的「应用」分区同时管理宿主接入与状态检测，统一使用 `agentnave-mcp`。配置根目录自动检测（依次取用户覆盖 `user`、GUI 环境变量 `env`、登录 shell 探测 `shell`、默认值 `default`），以前手动指定过的可点「恢复自动」。

一份 MCP 配置只占一张接入卡；CLI 与桌面端共用文件时列在同一张卡里，配置目录不同才分卡。更新后宿主卡片只在需要操作时提示「待重开」或「需要重新加载」，没有提示则无需重启宿主。App 每次启动都会把本机服务对齐到配套版本并装进独立槽位，连接仍在用旧版本时卡片立即提示重连（**注意：重连会结束该连接上正在运行的任务**），必要时才完整退出并重开宿主。Skill 更新不提示重开，AI 使用时会直接读取最新文件。

登录 shell 探测使用固定白名单脚本（空 stdin、3 秒超时），只解析变量名与绝对路径（含代理与 `uv` 镜像变量），绝不执行用户脚本。App 内置同版本预构建 wheel，安装或升级本机服务直接从本地 wheel 安装，在已有旧版服务且联网解析失败时自动尝试 `--offline`。

十一个宿主全部由 App 定点编辑文件，不调用宿主 CLI 写配置。写入前会记录字节哈希并在内存编辑、暂存，替换前重读比对，若文件被外部修改则基于最新内容重做（最多三次，仍冲突报 `conflict`）；替换前备份至 App 数据目录 `backups/`（配置文件与 Skill 文件分开各保留最近 30 份）；写后重新解析校验其他语义不变，仅当文件字节仍等于本次写入结果才回滚，否则保留外部新内容并报 `conflict`。MCP 配置路径祖先（家目录除外）或目标为符号链接时拒绝写入并报 `symlink_path`；Skill 目录经过符号链接时显示「无法安装」且不写入。

DeepSeek Harness 的家目录级补丁层（`${DSH_HOME:-~/.dsh}/cordis.patch.yml`）对桌面 App 与 `dsh` 各 profile 都生效，且 `dsh` 会热重载该文件；文件须为顶格书写的块式 YAML 列表（移除最后一项时保留 `[]`，空文件会导致 `dsh` 启动失败）。若 `agentnave` 行与其他条目合在同一个 `insert`、`id: agentnave` 的 `name` 不是 `@deepseek-ai/dsh-mcp-client`，或文件带缩进、BOM、`---` 或写成 `[{...}]` 流式列表，App 会交回手动处理；Hermes 的流式 MCP 映射、锚点/别名或 YAML 指令同样拒绝自动写入并提示手动处理。

| 宿主 ID | App 写入格式 | 默认 MCP 配置 | Skill 根目录 | 已实测 |
| --- | --- | --- | --- | --- |
| codex | TOML 定点编辑 | `${CODEX_HOME:-~/.codex}/config.toml` | 同配置根目录的 `skills` | true |
| claude | JSON 定点编辑 | `~/.claude.json`；设置 `CLAUDE_CONFIG_DIR` 时为该目录的 `.claude.json` | `${CLAUDE_CONFIG_DIR:-~/.claude}/skills` | true |
| codebuddy | JSON 定点编辑 | `${CODEBUDDY_CONFIG_DIR:-~/.codebuddy}/.mcp.json` | 同配置根目录的 `skills` | true |
| workbuddy | JSON 定点编辑 | `${WORKBUDDY_CONFIG_DIR:-~/.workbuddy}/mcp.json` | 同配置根目录的 `skills` | true |
| grok | TOML 定点编辑 | `${GROK_HOME:-~/.grok}/config.toml` | 同配置根目录的 `skills` | true |
| antigravity | JSON 定点编辑 | `~/.gemini/config/mcp_config.json` | `~/.gemini/config/skills` | true |
| pi | JSON 定点编辑 | `${PI_CODING_AGENT_DIR:-~/.pi/agent}/mcp.json` | 同配置根目录的 `skills` | true |
| deepseek | YAML 补丁列表项 | `${DSH_HOME:-~/.dsh}/cordis.patch.yml`，`- insert:` 插入 `id: agentnave` 的 `@deepseek-ai/dsh-mcp-client` | 同配置根目录的 `skills` | true |
| hermes | YAML 定点块编辑 | 活动 profile 的 `config.yaml`，未启用 profile 时为 `${HERMES_HOME:-~/.hermes}/config.yaml` | 同活动配置根目录的 `skills` | true |
| opencode | JSON/JSONC 定点编辑 | `${OPENCODE_CONFIG_DIR:-~/.config/opencode}/opencode.json`（或 `opencode.jsonc`） | 同配置根目录的 `skills` | false |
| zcode | JSON/JSONC 定点编辑 | `~/.zcode/cli/config.json`，`mcp.servers` | `~/.zcode/skills` | false |

WorkBuddy 桌面会停用配置改动后的 MCP 条目，接入或接管后须在其「自定义连接器 › MCP 服务管理」里点「信任」。

`wait` 省略 `wait_seconds` 时最多等待 270 秒（Claude Code 终端交互会话为 1500 秒），任务结束、阻塞、弹框或待审时提前返回。App 在接入与刷新已有用户级 AgentNave 条目时，会将工具超时补到下表下限（已有更长值以及 Claude Code / Antigravity 的 `-1` 均保留）：

| 宿主 | AgentNave 服务条目的工具超时 |
| --- | --- |
| Codex（包括桌面与其他配置目录） | `tool_timeout_sec = 360` |
| Claude Code／Claude 桌面 Code 页 | `timeout: 1620000`（毫秒，27 分钟） |
| Antigravity | `timeoutSeconds: 1620`（macOS/Linux 非 T3 且未显式关闭 `tools.wait.background` 时配套，升级旧默认 `360`，保留 `-1` 与更长值；Windows、T3 及显式关闭后台 `wait` 仍为 `360`） |
| Pi、Hermes | `timeout: 360`（秒） |
| DeepSeek Harness | `toolCallTimeoutMs: 360000` |
| ZCode | `timeoutMs: 360000` |
| OpenCode | `timeout: 360000`（毫秒） |
| Grok | 保留原生默认 6000 秒；已有较短 `tool_timeout_sec` 及 `wait`/`start_agent`/`run_round` 的 `tool_timeouts` 补至 360 秒 |
| CodeBuddy | 保留已核实的一小时原生默认值；若用户设了更短的 `MCP_TOOL_TIMEOUT`，须在宿主进程环境调整 |
| WorkBuddy | 同样使用 270 秒等待；工具超时字段尚未核实，App 不写猜测字段 |

### 各宿主手动注册命令

- **Codex**：`codex mcp add agentnave -- "$AGENTNAVE_MCP"`（Windows PowerShell 将变量换为 `$AgentNaveMcp`），再用 `codex mcp get agentnave` 核对。
- **Claude Code**：`claude mcp add agentnave --transport stdio --scope user -- "$AGENTNAVE_MCP"`，再用 `claude mcp get agentnave` 核对。
- **CodeBuddy Code / WorkBuddy 桌面**：CLI 用 `codebuddy mcp add agentnave --transport stdio --scope user -- "$AGENTNAVE_MCP"`；WorkBuddy 桌面独立使用其配置目录下的 `mcp.json`，需在 WorkBuddy MCP 设置中核对并信任。
- **Grok CLI**：`grok mcp add agentnave --scope user --transport stdio -- "$AGENTNAVE_MCP"`。
- **Antigravity**：在 `~/.gemini/config/mcp_config.json` 中注册，保留其他条目并重启连接。
- **Hermes**：`hermes mcp add agentnave --command "$AGENTNAVE_MCP"` 并确认启用全部 AgentNave 工具。
- **DeepSeek Harness**：在 `${DSH_HOME:-~/.dsh}/cordis.patch.yml`（顶层 YAML 列表）追加：

```yaml
- insert:
    - id: agentnave
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: "agentnave"
        transport: "stdio"
        command: "/absolute/path/to/agentnave-mcp"
        env:
          AGENTNAVE_HOST: "deepseek"
        toolCallTimeoutMs: 360000
```

- **ZCode**：在 `~/.zcode/cli/config.json` 的 `mcp.servers` 下添加 `agentnave`（含 `"timeoutMs": 360000` 与 `"AGENTNAVE_HOST": "zcode"`）。

## 4. 安装配套 Skill

从与运行时相同的 `AGENTNAVE_RELEASE` 标签安装完整 `skills/agn-manager/` 目录（含 `SKILL.md` 和全部 `references/`），以及配套的 `agn-handoff` 和 `agn-swarm`（若仅使用会议模式，改用 `skills/agn-meeting/`，不要同时安装两个主 Skill）。已安装的 `agentnave` wheel 已内置这些 Skill 目录。

各宿主默认用户级 Skill 目录：

| 宿主 | 用户级 Skill 目录 |
| --- | --- |
| Codex | `~/.codex/skills` |
| Claude Code | `~/.claude/skills` |
| CodeBuddy Code | `${CODEBUDDY_CONFIG_DIR:-~/.codebuddy}/skills` |
| WorkBuddy | `~/.workbuddy/skills` |
| Grok CLI | `~/.grok/skills` |
| Antigravity | `~/.gemini/config/skills` |
| Hermes | `~/.hermes/skills` |
| ZCode | `~/.zcode/skills` |
| Pi | `${PI_CODING_AGENT_DIR:-~/.pi/agent}/skills` |
| DeepSeek Harness | `${DSH_HOME:-~/.dsh}/skills` |

手动安装时先设置 `AGENTNAVE_RELEASE`（与运行时同标签）和 `AGENTNAVE_SKILLS_DIR`（宿主用户级 Skill 绝对路径），优先直接从已装 `agentnave` wheel 中复制（若不可用则浅克隆对应标签）：

```bash
: "${AGENTNAVE_RELEASE:?请先设置与运行时一致的发布标签}"
: "${AGENTNAVE_SKILLS_DIR:?请先设置宿主 Skill 绝对目录}"
AGENTNAVE_MAIN_SKILL="${AGENTNAVE_MAIN_SKILL:-agn-manager}" # 仅会议模式设为 agn-meeting
AGENTNAVE_BUNDLED="$("$(uv tool dir)/agentnave/bin/python" -c \
  'import agentnave, pathlib; print(pathlib.Path(agentnave.__file__).resolve().parent)' 2>/dev/null || true)"
if test -n "$AGENTNAVE_BUNDLED" && test -f "$AGENTNAVE_BUNDLED/skills/$AGENTNAVE_MAIN_SKILL/SKILL.md"; then
  AGENTNAVE_SOURCE="$AGENTNAVE_BUNDLED"
else
  AGENTNAVE_SOURCE="$(mktemp -d)"
  git clone --depth 1 --branch "$AGENTNAVE_RELEASE" \
    https://github.com/TimWongUp/agentnave.git "$AGENTNAVE_SOURCE"
fi
mkdir -p "$AGENTNAVE_SKILLS_DIR"
for skill in "$AGENTNAVE_MAIN_SKILL" agn-swarm agn-handoff; do
  test -f "$AGENTNAVE_SOURCE/skills/$skill/SKILL.md" && cp -R "$AGENTNAVE_SOURCE/skills/$skill" "$AGENTNAVE_SKILLS_DIR/"
done
```

覆盖前请先备份并移出旧版 `agentnave-*` 目录或互斥主 Skill（`agn-manager` 与 `agn-meeting` 不可共存）；带冲突检查的完整脚本见 [英文安装指南第 4 节](installation.md#4-install-the-matching-skill)。

## 5. 验证 MCP 与 Skill 发现

主管先调用 `list_members()` 查看可用平台与紧凑工位/评审/会议总览，按需传 `seat=...` 展开单个工位全部候选，或传 `provider=...`（单平台名或 `"all"`）核对登记模型、默认、账号、权限、允许/冻结冷却与支持参数。App 将默认值存于数据根（`AGENTNAVE_DATA_DIR`，默认 `~/.agentnave`）下的 `members.json`；服务每次调用现读，未传的 `model`/`effort`/`options` 自动补齐。配置文件缺失时保留原有行为、不创建目录；损坏时返回明确错误。

注册或升级后核对：

1. 通过宿主的 MCP 列表/查看接口核对命令与环境变量。
2. 重启会话并确认全部 16 个工具可见：`start_agent`、`wait`、`answer_prompt`、`cancel`、`list`、`list_members`、`set_provider_cooldown`、`clear_provider_cooldown`、`run_round`、`decide_answers`、`handoff`、`read_conversation`、`isolated_dirs`、`specialist_library`、`send_to_agent`、`score`。确认已发现配套的 `agn-manager`（或 `agn-meeting`）、`agn-handoff`（以及 `agn-swarm`）。
3. 仅对已选 CLI 调用 `list_members(provider=...)` 核对状态（不启动 CLI）。
4. 对已排除 Provider 调用 `start_agent` 应直接返回工具错误而不启动 CLI。
5. 获得配额授权后，运行一次小任务并通过 `wait` 验证结果。

## 无 App 时的配置

在 Linux 无头环境或不使用桌面 App 时，服务默认按各 CLI 原生模型/档位与 `full` 权限运行（全局并发上限 12、单账号并发上限 6，不自动清理历史），可在数据根（`~/.agentnave/` 或 `AGENTNAVE_DATA_DIR`）手动编写：

- `accounts.json`（`"version": 1`，`"accounts": [...]`）：登记 Claude 命名账号或 `claude`/`codex`/`antigravity` 独立运行环境（`"kind": "clean", "managed": true`，可用 `"shares"` 指向共用额度的账号 ID；目录位于 `~/.agentnave-accounts/<provider>/<id>` 并单独登录）。
- `settings.json`：调整运行并发与历史保留天数（`max_running` 为 `1..32`，`history_retention_days` 为 `30`/`90`/`180`，可选 `account_concurrency` 按 CLI 映射，每项为 `1..10` 或 `null`，如 `{"claude": 2, "codex": null}`；清理会不可逆删除超期工作区）：

```json
{"version": 1, "max_running": 12, "history_retention_days": 90}
```

已安装桌面 App 时请直接在 App 中修改，不要手改 `settings.json`。更多无头配置（`seats.json`、`members.json`、`orchestration.json` 等）见 [linux-headless.zh.md](linux-headless.zh.md)。

## 升级、修复与回滚

升级共享运行时会影响所有指向它的宿主。先确认影响范围与授权，再以同一发布标签重装运行时并同步替换完整 Skill 目录（`agn-manager` 或 `agn-meeting`、`agn-handoff`、`agn-swarm`）：

```bash
: "${AGENTNAVE_RELEASE:?Set the desired published release tag}"
uv tool install --force --python 3.12 \
  "git+https://github.com/TimWongUp/agentnave.git@${AGENTNAVE_RELEASE}"
```

`v1.22.1` 及之前版本曾将 Skill 命名为 `agentnave-*`（如 `agentnave-fleet`、`agentnave-handover`），请先备份并移出发现目录再重连 MCP（App 会自动处理）。启动器中继在空闲时会自动切换到新装运行时；仅当工具接口变化时需要重连 MCP。

### 升级到 v1.23.0

v1.23.0 将 8 个内置 Skill 统一缩短为 `agn-*` 英文单真源（`agentnave-fleet` → `agn-swarm`、`agentnave-handover` → `agn-handoff`），MCP 工具 `handover` 改名为 `handoff`、移除 `workspace_board`、新增 `set_provider_cooldown`，接入内置 OpenCode 与通用自定义 ACP CLI，将专业员工、通用记忆、批量打分与语音播报收口为内置可选扩展，专业员工改用各自固定工位（移除 `start_bot` 的 `seat` 参数），并将宿主规则块与 L0 记忆头统一为英文（遗留 `rules_language` 字段静默忽略）。从 v1.22.1 升级请在 App 内更新或替换后按提示重连各宿主 MCP；桌面 App 会自动替换它安装的旧名 Skill 副本（不覆盖自建副本），手动安装请从 `@v1.23.0` 重装运行时，备份并移走旧 `agentnave-*` 目录后复制新的 `agn-*` 目录再重连 MCP。已有记录的存量用户会自动保持对应扩展开启；此前未绑定 CLI 与模型的专业员工须到「设置 → 专业员工」逐个设好固定工位后才能派活。全部数据库与核心配置 schema 保持不变（`agentnave.db` v6、`mail.db` v1 保留空的 `workspace_facts` 兼容表、`worktrees.db` v1、`bots.json` v3、`usage.db` v3、`dreams/general-state.json` v2）。如需回滚到 v1.22.1，先移除配置中（含 `permissions.json`）的 `opencode`/`acp` 及 `acp_profile` 并断开 OpenCode 宿主连接，清除 `bots.json` 中的 `fallbacks` 与非 `claude`/`codex`/`antigravity` 主选，清除开会席位固定模型（使 `orchestration.json` 写回 `meeting`），并关闭工位、评审槽位与专业员工的 Codex/Claude `fast` 开关。详情见 [v1.23.0 更新说明](releases/v1.23.0.md)。

### 升级到 v1.22.1

v1.22.1 调整了工位文件、移除独立打分设置页并新增 `agentnave-score` Skill。从 v1.21.0 升级请在 App 内更新或替换后重连各宿主 MCP；重连前旧服务可能拒绝新版 `seats.json` / `t3-seats.json`。数据库 schema 保持不变（`agentnave.db` v6、`mail.db` v1、`bots.json` v3、`usage.db` v3）。如需回滚到 v1.21.0，先将非默认工位 `weight` 调回 1、重新开启「主动使用专业员工」并保存、关闭项目踩坑经验开关（或删除 `repo_lessons`）。详情见 [v1.22.1 更新说明](releases/v1.22.1.md)。

### 升级到 v1.21.0 / v1.20.3 / v1.20.1 / v1.19.1

- **从 v1.19.0 或更早版本升级**：**不要直接跳到最新版！** 请先在发布页下载并安装 [v1.19.1](https://github.com/TimWongUp/agentnave/releases/tag/v1.19.1) 过渡，答复全部审批与提问、收取未读结果、结束或取消房间回合与子任务、清空排队消息并关闭嵌入式终端后，再升级到最新版。跳过 v1.19.1 或强退可能中断任务并丢失未保存输出。**注意**：v1.19.1 的更新前状态核验仅覆盖托盘内更新及当前数据根下受管进程与连接，**不覆盖手动安装、其他 `AGENTNAVE_DATA_DIR`、未受管外部进程、跳过过渡版本或强制退出**。
- **v1.21.0**：将工位合并到 `seats.json`、决策模型移至 `decision-model.json`；**首次启动后 AgentNave 工位表会清空，需要重新配置工位模型**（T3 Code 工位表保留）；且首次新做梦会将 `dreams/general-state.json` 从 v1 升至 v2（旧版无法再读取）。详见 [v1.21.0 更新说明](releases/v1.21.0.md)。
- **v1.20.3**：退役 Antigravity 的 `agent` 参数。详见 [v1.20.3 更新说明](releases/v1.20.3.md)。
- **v1.20.1**：移除托盘聊天终端与总管；在托盘保存专业员工或迁移目录会将 `bots.json` 升至 v3（v1.19.1 及更早版本不可读）。详见 [v1.20.1 更新说明](releases/v1.20.1.md)。
- **v1.19.1 / v1.19.0**：引入更新前状态核验与 `start_agent(tasks=[...])` 统一派发；更早版本请按序参考 [v1.19.0](releases/v1.19.0.md)、[v1.18.0](releases/v1.18.0.md) 等历史升级说明。

## 卸载

### macOS 与 Windows App

打开 **设置 → 关于 → 卸载 AgentNave** 并确认（Windows 也可经 **设置 → 应用 → AgentNave → 卸载** 打开同一确认页）。需等待运行中的任务结束。App 会自动移除其写入的用户级 MCP 条目、未改动的配套 Skill、带标记的 AgentNave 全局规则块及 `agy` 的 `agentnave-interactive` hook，并关闭开机自启。默认不删除历史记录（勾选「同时删除任务与会议记录」才会删除 `~/.agentnave/`）。

### 手动安装卸载

1. 在各宿主移除用户级 `agentnave` MCP 注册（如 `codex mcp remove agentnave`、`claude mcp remove --scope user agentnave`）。
2. 移除配套 Skill、带标记的 `AGENTNAVE` 规则块及 `~/.gemini/config/hooks.json` 中的 `agentnave-interactive` 项。
3. 确认所有宿主不再使用后运行 `uv tool uninstall agentnave`。
4. 如需保留历史，保留 `~/.agentnave/` 目录即可。

## 中国大陆网络

本机服务是单独安装的 Python 运行时。首次安装需要从 PyPI 下载依赖（`mcp` 等），这一步在直连 PyPI 很慢或不通的网络里会失败。App 的处理顺序是：

1. 直接 `uv tool install`（使用系统代理，若已配置）
2. 失败则 `--offline`（依赖 wheel 已在 `uv` 缓存里时可用，常见于升级）
3. 仍失败且没有显式指定软件源时，用清华镜像重试一次（`UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`）；已有 UV/PIP 软件源环境变量设置时保留原源并报告失败，不自动换源。

也可以在启动宿主前自行设置 `UV_DEFAULT_INDEX` 或 `HTTPS_PROXY`，这两种都会被继承。依赖 wheel 已在 `uv` 缓存里时，升级可通过第 2 步离线完成；缓存缺失或新版本需要尚未缓存的依赖时，仍需联网。

App 自身的自动更新从 GitHub Releases 下载，国内通常需要代理。

### 自动更新源

App 的自动更新默认先直连 GitHub；直连失败后，依次尝试 `ghfast.top`、`gh-proxy.com`。命中镜像时，清单里指向 GitHub 的安装包地址也会经同一前缀改写，所以下载安装包同样不走 GitHub。全部失败才报告检查失败。

用户不需要配置任何东西。高级用法：设置 `AGENTNAVE_UPDATE_ENDPOINT` 可指定自己的清单地址，它会排在最前面；清单格式与 Tauri updater 一致，签名必须与 `tauri.conf.json` 的 `pubkey` 配对。
