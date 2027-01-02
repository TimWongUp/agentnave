# Installation

The standard installation pairs the MCP runtime with the `agn-manager` Skill from the
same release. Check existing installations first, then complete only the missing or explicitly
requested updates in the five steps below. Provider CLIs are installed
and authenticated separately.

For the same OS user and `uv` tool directories, hosts share one runtime installation and launcher.
Each host registers that launcher with its own environment and starts an independent STDIO server
process; invocation handles are not shared. Adding another host normally requires only its MCP
registration and Skill discovery entry, not another runtime installation.

The MCP server supplies parameter and lifecycle contracts. The Skill teaches CLI selection,
model options, waiting, cancellation, and session continuation. Neither installs providers or
sets the calling Agent's planning, review, or retry workflow. Hosts without Skill support can
use MCP alone, but must supply their own calling guidance.

**Paired release:** `v1.22.1` contains the runtime source, `agn-manager` Skill and all nine
CLI reference files. Install both components from this tag.

## Local macOS builds

Run these commands from a standalone terminal with Git, Rust, Apple's command-line tools, Node.js
and `uv` available. The installer builds a clean archive of the selected commit, which must include
the local installer. A plain `install` accepts only commits already in `origin/main`.

```sh
scripts/install_local.sh install --ref origin/main --dry-run
scripts/install_local.sh install --ref origin/main
scripts/install_local.sh install --ref <branch> --dogfood
scripts/install_local.sh status
scripts/install_local.sh rollback
scripts/install_local.sh cleanup
```

`install --dogfood` shows the trial badge, disables online App updates for that build, and also
accepts unmerged branches or commits for local dogfooding (use it for end-to-end trials of any
unmerged change, tray included; no separate preview build is needed). `status` reports the active service version, the trial marker and hosts that need to
reconnect. `cleanup --dry-run` lists inactive build slots and expired, unreferenced backups
eligible for removal.

There are only two kinds of local install: a trial (`--dogfood`) and a formal build. To move to
another build, run `install` directly whatever is installed now; no rollback or preview is needed
first. Run a trial of an unmerged change from a checkout or worktree whose `scripts/` contains
this installer. Use `rollback` only to deliberately return to the build that ran before the
trials, or to recover from a failed switch.

The installer keeps the previous App, service pointer and Studio data backup under the App's
`local-install/` support directory. Installing over a trial (another trial or a merged build) keeps
the recovery point taken before the first trial instead of backing up the trial, after checking
that the installed App, service and control files still match the recorded trial and that the
saved backup is intact. When a merged build replaces a trial and schema files changed (or the
baseline is unknown), the installer instead takes one new recovery point before the switch: the
saved pre-trial App and control files with a fresh snapshot of current Studio data, so data written
during the trial is kept and rollback only judges changes made after the switch. The earlier
recovery point is left as it is. If the installed state does not match the record, or a trial
marker exists without a valid recovery record, the installer stops without taking a new backup;
restore the existing record from its backup before retrying. Rollback opens the saved
App with the saved service and leaves current Studio data in place. If hosts still reference a
fixed launcher created by a first install, remove or switch those registrations in the hosts
before rolling back.

A plain `install` of a merged commit may upgrade the default data root. The backup is taken
before the switch, and the installer warns when schema files changed or the previous schema
baseline is unknown. On any data root (default or copied), rollback always refuses if any saved
database reports a higher `PRAGMA user_version` than before the install, because the old build
cannot open a migrated database; when schema files changed or the previous schema baseline was
unknown, rollback also refuses if any non-transient Studio data changed after the switch. In both
cases, the error lists the affected files and the backup location.

`install --dogfood` on the default data root requires a known schema baseline and no schema file
changes. Run `git fetch --tags` if the installer cannot identify the previous release. To rehearse
a service migration, use `sqlite3 .backup` for each database and run
`AGENTNAVE_DATA_DIR=<copy> uv run agentnave-mcp` from the candidate checkout. This leaves the
installed App and fixed launcher alone.

To rehearse an App install, use a separate macOS user to isolate host configurations, and set all
three overrides for each command.
`AGENTNAVE_LOCAL_APP_PATH` selects the separate bundle, a distinct `AGENTNAVE_LOCAL_APP_ID` selects
its separate application support directory and `AGENTNAVE_DATA_DIR` selects the copied Studio data.

## Subagent orchestration guidance

The runtime prepends a fixed instruction to every dispatched task and meeting-seat prompt,
including native-session continuations: complete the assigned task, report back to the calling
manager, and do not call AgentNave tools or delegate through AgentNave. Blockers go back to the
manager. This is an instruction for the model, not a tool-permission boundary. The server does
not inspect process ancestry to disable tools; host identification remains best-effort.

## 1. Check and reuse the runtime

Current AgentNave source supports Windows, macOS, and Linux. Install `uv` and Git. Set
`AGENTNAVE_RELEASE` to a chosen published tag that supports the target platform, and use the same
value for the Skill in step 4. The paired release for this version is `v1.22.1`, which supports
Windows, macOS, and Linux.

Inspect the current installation before running an install command:

```bash
uv tool list
uv tool dir
AGENTNAVE_MCP="$(uv tool dir --bin)/agentnave-mcp"
```

Check the installed AgentNave version and source using the `uv` installation receipt or package
source metadata, and verify that the launcher is executable and belongs to that installation.
A matching version string alone does not establish the source release. Also inspect the target
host's existing MCP registration as described in step 3; it may use a custom launcher instead.

- Matching release/source and working launcher: reuse `AGENTNAVE_MCP` and skip installation.
- Neither a runtime nor an existing custom registration: install using the command below.
- Different version, broken launcher, custom installation, or uncertain source: report the
  difference before replacement. Adding a host does not authorize upgrading, repairing, or
  migrating the shared runtime. Reuse the confirmed existing release when it meets the requested
  requirements; otherwise follow an explicitly authorized upgrade or repair.

An upgrade changes the files used by every host pointing at the shared launcher. Identify known
consumers from the relevant host configurations, disclose any unknown coverage, and explain that
they must restart their MCP connections. Reuse current-session authorization when it already
covers that shared change; otherwise obtain it before replacing the runtime. Do not use `--force`
as a response to finding an existing installation.

For a missing runtime only:

```bash
: "${AGENTNAVE_RELEASE:?Set the chosen published release tag first}"
uv tool install --python 3.12 \
  "git+https://github.com/TimWongUp/agentnave.git@${AGENTNAVE_RELEASE}"

AGENTNAVE_MCP="$(uv tool dir --bin)/agentnave-mcp"
test -x "$AGENTNAVE_MCP"
```

Register `agentnave-mcp` under the `agentnave` name. It is the only launcher and includes saved
tasks, group rounds, optional review and viewing. History lives in `~/.agentnave/`, unless
`AGENTNAVE_DATA_DIR` sets another absolute directory. Provider sessions remain provider-owned.
The tray App reads `AGENTNAVE_DATA_DIR` from its own environment and uses `~/.agentnave` when the
variable is not set there. Launched from Finder it does not inherit shell variables; to use another
directory set in the shell, run the executable inside the App from a terminal.

高级编排的工位表保存在同一数据根的 `seats.json`（默认 `~/.agentnave/seats.json`），决策模型保存在 `decision-model.json`；`orchestration.json` 只保存编排模式等设置。CLI 可用模型与员工确认保存在 `members.json`，评审槽位
保存在 `review-slots.json`（旧版 `review.json` 只在新文件不存在时只读推导，见 ADR-0140）。在「设置 → 评审」按应用启用评审，并分别设置 AgentNave 和 T3 Code 的三个槽位。两端共用 `review-settings.json`（ADR-0172）。`auto_depth` 未设置时沿用「谁来挑工位」，手动切换后独立生效。`prefer_different_family` 默认开启，关闭后按配置顺序取第一个可用候选。旧版忽略这个文件。若宿主缓存了工具列表，打开自动定深后仍找不到 `recommend_seat`，请刷新工具列表。

App 的「设置 → 编排与工位」负责保存编排配置，并按已接入的主管
更新其全局规则中的 AgentNave 块。修改后用 `list_members.orchestration` 核对当前宿主的
有效档位和工位；直接改 JSON 不会替 App 更新宿主规则。

开发者新增 Provider CLI 时，需同时接入员工与主管，按 `tests/test_architecture_invariants.py` 核对跨端注册表和默认零注入不变量，并在取得当次授权后完成真实调用验收（边界见 [AGENTS.md](../AGENTS.md)）。

Releases can also be published to PyPI when repository variable `PUBLISH_PYPI=true` is enabled
(see [docs/agents/release-process.md](agents/release-process.md)). Once a release is live on PyPI:

- **Long-term use (recommended)**: `uv tool install --python 3.12 agentnave` installs a persistent
  launcher and preserves the idle hot-update relay path.
- **Zero-install quick try (no automatic hot-updates)**: `uvx --from agentnave agentnave-mcp` runs
  the STDIO server directly without creating `~/.agentnave/members.json`.

In releases after `v1.22.1`, when `members.json` is absent, the server falls back to read-only
`PATH` detection for supported local CLIs (without writing config files or spawning CLIs to verify
login; `list_members()` reports `providers`, `discovery.source = "path_fallback"`, and
`login_verified = false`). Explicit `provider` tasks and explicit `members` meetings work
immediately; use the desktop App or the `agn-setup` Skill to save default models, seats, or
meeting rosters.

Minimal headless registrations (substitute the absolute launcher path from
`$(uv tool dir --bin)/agentnave-mcp`, or `uvx --from agentnave agentnave-mcp` for quick PyPI
trials):

- Claude Code: `claude mcp add agentnave --transport stdio --scope user -- "$AGENTNAVE_MCP"`
- Codex CLI: `codex mcp add agentnave -- "$AGENTNAVE_MCP"`
- OpenCode (requires a release after `v1.22.1`; `~/.config/opencode/opencode.json`):
  `mcp.servers.agentnave` with
  `{"type": "local", "command": ["/absolute/path/to/agentnave-mcp"], "environment": {"AGENTNAVE_HOST": "opencode"}, "timeout": 360000}`
- Generic `mcpServers` JSON hosts: `{"command": "/absolute/path/to/agentnave-mcp", "args": []}`

The remaining commands reuse these variables; run them in the same shell or define them again.
`uv` manages the isolated Python 3.12 runtime. Use a fixed release rather than mutable `main`, and
register the absolute launcher path rather than a source checkout or development `.venv`.

For a paired release that includes Windows support, locate its launcher in PowerShell with:

```powershell
$AgentNaveMcp = Join-Path (uv tool dir --bin) "agentnave-mcp.exe"
if (-not (Test-Path -LiteralPath $AgentNaveMcp -PathType Leaf)) {
    throw "AgentNave launcher not found: $AgentNaveMcp"
}
```

Use `$AgentNaveMcp` wherever the POSIX examples below use `$AGENTNAVE_MCP`. Native Windows
invocations use Job Object process-tree ownership; WSL is not required.

Provider CLIs are separate programs. Install and authenticate only those you intend to call, using
their official instructions. On macOS and Linux, AgentNave looks for each CLI on the inherited
`PATH`, then in `~/.local/bin`, `~/.grok/bin`, `/opt/homebrew/bin`, `/usr/local/bin`, `~/.bun/bin`,
`~/.npm-global/bin`, `~/.volta/bin` and `~/.cargo/bin`. For the provider process only, it puts the
CLI's directory first, then the inherited `PATH`, then those directories. Desktop hosts may have a
different environment from your terminal; set an explicit `PATH` in the server's host configuration
if a CLI or its runtime lives elsewhere, or on Windows.
AgentNave does not install providers or change their login. The App can maintain an AgentNave
rules block in host configuration. Antigravity workers use native ACP with agy 1.5.1 or later.
Full access is the default. Select Auto in Apps to let agy review operations and relay
remaining permission requests to the supervisor. Both tiers relay native questions. AgentNave uses
the CLI's existing login and queries quota with `agy -p /usage` when an error omits the reset time.

### Select installed CLIs before locating them

When an Agent assists with installation, reuse the user's current-session selection of installed
CLIs. If it is missing, ask which are already installed using the list below; accept multiple
numbers, for example `1, 3`:

1. Grok CLI (`grok`)
2. Claude Code (`claude`)
3. CodeBuddy Code (`codebuddy`)
4. Codex CLI (`codex`)
5. Antigravity CLI (`agy`)
6. Pi Coding Agent (`pi`)
7. DeepSeek Harness (`dsh`; on macOS bundled in `DeepSeek Harness.app`)
8. ZCode (`zcode app-server --stdio`; on macOS the official `ZCode.app` Node bundle is also supported with Node.js installed)

The user may also answer “none”. If a selection was requested, wait for the answer before locating provider executables; do not
probe every provider, scan the disk, or infer the selection from the host or model name.

For each selected CLI only, run `command -v <command>` on POSIX or
`(Get-Command <command> -CommandType Application).Source` in PowerShell, using the command in
parentheses above. For example, selection `1, 3` means checking only `grok` and `codebuddy`.
Confirm each result is an executable file or Windows command shim, not a shell alias or function.
If a selected command is missing, report that specific CLI and ask for its installation location
or let the user install it before checking again. Do not search unselected providers.

When registering the MCP server below, add the discovered executable directories to that server's
host-specific `PATH`, preserving any existing entries and the paths needed by the selected CLIs'
interpreters. Write resolved directory values, not literal `$PATH` or `~`, into JSON configuration.
This selection only scopes installation-time checks; it does not change provider exclusions.
If the user selected none, explain that provider calls require a separately installed CLI.

This is an Agent-assisted installation procedure, not an interactive prompt or automatic discovery
feature in the MCP server. AgentNave continues to inherit the configured `PATH` at runtime.

## 2. Host identity and provider exclusions

服务在启动时先读取 `AGENTNAVE_HOST`，否则在 macOS／Linux 沿祖先进程最多 32 层识别宿主；Windows 只读取该环境变量。允许值为 `codex|claude|codebuddy|workbuddy|grok|antigravity|pi|deepseek|hermes|opencode|zcode`，未知值使启动失败（v0.46.0 起不再支持 Gemini CLI 宿主，`gemini` 属未知值，旧配置的处理见下文升级说明；Devin CLI 已撤掉，`devin` 同为未知值，App 启动时会删除它先前写入的接入内容；两者的历史会话仍可读取）。OpenCode 主管配置写入 `$OPENCODE_CONFIG_DIR`（默认 `$XDG_CONFIG_HOME/opencode` 或 `~/.config/opencode`）下的 `opencode.json`（若已有 `opencode.jsonc` 且无 `opencode.json` 则优先读写 `opencode.jsonc`）中的 `mcp.servers.agentnave`，条目严格遵循 OpenCode 官方 local schema：`type: "local"`、`command: ["<launcher-path>"]`、`environment: {"AGENTNAVE_HOST": "opencode", ...}`、`timeout: 360000`（不写 `enabled`/`args`/`env`）。无法自动识别时保持未知、不自我排除。`list_members` 的 `host`／`host_source` 可核对识别结果。

宿主自身 CLI 的私聊任务由 App 中该主管的「同款 CLI」选择决定：交给宿主自带子代理、由 AgentNave 启动或跳过（默认随宿主能力，Antigravity 由 AgentNave 启动，其他交给宿主自带子代理）。`AGENTNAVE_EXCLUDED_PROVIDERS` 只用来排除其他 Provider，与当前宿主相同的项不起作用；旧版文档让每个宿主写入排除自身的值，App 接入或自检时会自动从条目中去掉这一项，手动接入也无需再写。排除项仅限制 task；discussion 仍按 App 中的组员名单决定。除带 `AGENTNAVE_HOST=gemini` 的旧条目外，已有 MCP 配置无需修改。

Values are comma-separated provider IDs: `codex,claude` excludes both. Whitespace, letter case, and
duplicates are normalized; empty items are ignored. An unset or empty value excludes nothing.
Unknown IDs prevent server startup so a typo cannot silently disable the intended restriction.
Every other provider may be excluded; the tools remain discoverable, but `start_agent` then only
reaches the host's own CLI if the App lets AgentNave launch it.
Meetings still run, since exclusions apply to single tasks only.

Exclusions are fixed when the server starts. Restart it after changing configuration. MCP tool
metadata lists permitted and excluded providers. A permitted provider is not necessarily installed
or authenticated. `start_agent` rejects an excluded provider before creating an invocation; a call
cannot override the exclusion and the server never substitutes a different provider. If no permitted
provider is usable, the Manager reports the blocker. Exclusions apply to single tasks only, while
meetings may seat any provider, including the host's own CLI.

This is a restriction on calls through this MCP server, not a sandbox preventing the host from
executing commands through its other tools.

## 3. Register the MCP server

Any host that can launch a local STDIO MCP process can register the same absolute executable with
its own environment. Registration installs no Skill; continue to step 4 to install the shared
companion Skill. No global instruction edits are needed. A host that only accepts remote HTTP
MCP endpoints cannot directly use this local server.

Before any `add` command below, inspect the target host's MCP list/get interface and its effective
configuration in the intended project/session. Check user and project scopes, including entries
under another name that resolve to the same launcher; do not create a duplicate alias.

- If the effective entry already has the intended launcher, arguments, enabled state, provider
  exclusions and required `PATH`, leave it unchanged and proceed to Skill discovery.
- If it is absent, add it in the intended scope using the commands below.
- If it differs, preserve unrelated environment values and settings; update only the necessary
  fields through the host's supported interface. Respect existing permission/exclusion choices
  unless their change is authorized. A project entry can shadow a user entry, so editing only
  the user entry may not fix the effective configuration.

The examples below are for missing registrations, not commands to replay on every installation.

For hosts documenting the `mcpServers` JSON format:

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

Replace the path for your host. Configuration formats differ; this JSON is an
example for hosts that document this shape, not a universal MCP configuration standard. Preserve
unrelated server entries. JSON does not expand shell variables. Codex uses its own configuration
format; register it with the official CLI command below instead of copying this JSON into Codex.

### 由 App 接入（保留下方手动方式）

托盘顶部导航的“接入”分区同时展示版本更新和宿主接入，管理用户级 `agentnave`：统一使用 `agentnave-mcp`。配置根目录自动检测，App 不提供手填；以前手动指定过的可以“恢复自动”。根目录依次取 App 用户覆盖（`user`）、GUI 环境变量（`env`）、登录 shell 探测（`shell`）、默认值（`default`）。覆盖、首次发现时间及各宿主的重启确认保存在 App 自有数据目录的 `hosts.json`；恢复自动仅移除覆盖，不删除宿主配置。

一份 MCP 配置只占一张接入卡；CLI 与桌面端都被发现时，卡片列出两个客户端，配置目录不同才分卡。安装发现不证明客户端已读取配置；“已接入”表示配置中有 AgentNave 条目，实际加载另看连接状态。连接回执按配置行归属；旧回执没有行 ID 时，只有该主管仅有一行才采信。Windows 的 Store 包和常见安装目录、Linux 的已知软件包路径用于补足桌面端发现，未识别的安装可用宿主原生 MCP 设置核对。WSL 是独立的运行与配置环境，应在对应环境接入。

更新后宿主卡片只在需要操作时提示“需要重新加载”，没有提示就无需操作：界面更新无需重启宿主。App 每次启动都把服务对齐到配套版本，新版本装进独立目录，宿主重连 AgentNave MCP 或新开会话后才使用它；连接仍在用旧版本时卡片立即提示重连（重连会结束该连接上运行中的任务），必要时才完整退出并重新打开宿主。Skill 更新不提示重新加载，Agent 使用时会读取最新文件；接入配置变化后，只有变化之前就已在运行的连接会提示，重新打开宿主或新开会话后自动消除；当前没有活跃连接时不提示，下次连接自然使用新配置。不报告接口的旧中继无法自动检测，可在操作后手动确认；手动确认不会覆盖仍未同步的真实连接。

登录 shell 使用固定白名单打印脚本，空 stdin、三秒超时，输出只按变量名和绝对路径解析（同时读取代理与 uv 镜像环境变量），绝不执行；结果缓存至下次“刷新检测”。失败或输出不完整时不自动接管，界面显示 `root_unconfirmed`，可显式接入默认目录或保存根目录。服务定位、安装、升级与版本检查共用缓存的有效 `UV_TOOL_DIR` / `XDG_DATA_HOME`，同一变量优先取 GUI 环境、再取 shell 结果。命令链接目录依次取有效 `UV_TOOL_BIN_DIR`、`XDG_BIN_HOME`、`XDG_DATA_HOME` 的同级 bin、默认目录，并与工具环境目录及探测到的代理／uv 镜像变量一起显式传给 uv；更新检查与下载同样优先使用探测到的代理。App 内置同版本预构建 wheel，安装或升级本机服务（含从已下载的更新包中提取目标版本 wheel）直接由本地 wheel 安装，在已有旧版服务且联网解析失败时自动尝试 `--offline` 复用本机缓存。首次目录探测完成前不安装；重启后的自动升级仅等待三秒超时的 shell 目录探测，目录快照使用独立缓存，完整宿主刷新与接管在后台运行，不阻塞升级。App 不编辑 shell 配置。GET 不写文件、不运行探测。

启动、刷新检测及安装成功后只接管已有条目：补宿主标识，去掉 `AGENTNAVE_EXCLUDED_PROVIDERS` 中排除宿主自身的遗留项，统一运行时就绪后修复缺失的统一命令；保留原参数、其他环境、启停与工具过滤。Antigravity、CodeBuddy 和 Pi 的 AgentNave 条目用各宿主原生配置直接加载派发入口。T3 Code 的 Antigravity profile 预载 `recommend_seat`。macOS 与 Linux 上，非 T3 的 Antigravity 条目同时写入 `tools.wait.background: "always"`（保留用户已有值）。完好但未接管的条目为 connected，另标 `has_host_env=false`。裸命令优先按条目自己的 PATH 解析；无法确定为 unknown，不替换。新增宿主需显式接入；接入成功时把它对应的 CLI 加为员工（[ADR-0054](adr/0054-members-need-confirmation.md)），其他 CLI 要在「员工」里确认后才能被派发；孤留条目需显式移除。Codex、Claude Code、CodeBuddy、Grok、Antigravity（agy）、Pi 和 Hermes 已通过 App 接管及宿主真实调用 `describe_provider` 验收，WorkBuddy 桌面 GUI 已通过真实调用 `list_members` 验收，DeepSeek Harness 桌面 App 已通过真实调用 `list_members` 与 `start_agent` 验收，均标为已实测；ZCode Desktop 已用手写条目通过真实调用 `list_members` 验收，尚未经 App 接管验收，仍标为未实测。WorkBuddy 桌面会停用配置改动后的 MCP 条目，接入或接管后须在其“自定义连接器 › MCP 服务管理”里点“信任”，App 的结果提示会注明。接入配置变化时，已在运行的会话需要重开才会生效；需要时宿主卡片会提示具体方式，没有提示就无需操作。接管验收不代表所有模型或宿主版本都可用。

十一个宿主全部由 App 定点编辑文件，不调用宿主 CLI 写配置。接管只编辑变更字段：JSON/JSONC 保留原键序与对象缩进，TOML 保留表的位置和原键序并在表末尾追加新键，Hermes 在块式 env 中按原缩进追加标识，DeepSeek Harness 只增删自己的 `- insert:` 列表项；新建条目采用现有缩进风格的可读块。读取字节与哈希后在内存编辑、暂存；替换前重读比较，变化时基于最新内容重做，最多三次，仍冲突报 conflict。替换前备份至 App 数据目录 backups/，宿主配置文件与 Skill 文件分开计数，各保留最近 30 份。写后重新解析并校验其他语义不变；仅当文件仍等于本次写入字节才回滚，否则保留外部新内容并报 conflict。替换前比对与 rename 之间仍有极短竞态窗口，不能保证跨应用的完整事务。

MCP 配置路径的全部祖先（家目录本身除外）及目标都拒绝符号链接，显示 `symlink_path` 并要求手动处理。Skill 所在目录经过符号链接时显示“无法安装”、不写入，不影响宿主接入状态或 MCP 接入、移除。本服务的 Skill 只由 App 管理：Skill 路径上不是 App 副本的内容（包括符号链接）会在接入或刷新时整体移入备份目录再替换，移除宿主时同样整体移走；目录未知返回 manual。接入时自动安装缺失的 App Skill；启动和刷新检测还会为已有 `agentnave` 用户级入口的宿主自动补装，并更新 App 管理的旧版副本。安装失败会在下次刷新检测时继续自动重试。服务缺失时，“安装本机服务”复用 uv 安装逻辑，进度由 `/app/status` 返回，不运行 Provider 会话。

| 宿主 ID | App 写入格式 | 默认 MCP 配置 | Skill 根目录 | tested |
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
| zcode | JSON/JSONC 定点编辑 | `~/.zcode/cli/config.json`，`mcp.servers` | `~/.zcode/skills` | false |

layers 返回用户、覆盖和已知项目层。移除删除所有用户级定义，逐文件备份并在回执列出；不会在移除高层后悄然退回另一用户层。项目级只读检查限于 App 启动目录及其祖先，实际宿主的其他项目目录仍须手动核对。多文件不是原子整体，冲突时保留外部新内容，依据回执重试余下层。

Pi 的 `agentDir/skills` 已从安装包代码核实；Hermes 新条目 `enabled: true` 且省略工具过滤表示启用全部工具，接管保留原 `include/exclude`，尤其 `include: []`。DeepSeek Harness 的家目录级补丁层对桌面 App 与 `dsh` 各 profile 都生效（桌面 App 自己的设置写在 `profiles/desktop/cordis.patch.yml`，App 不碰）；新条目带 `toolCallTimeoutMs: 360000`，否则 dsh 默认 60 秒就截断 `wait`；接入与刷新已有 AgentNave 条目时补足六分钟，已有更长值保留。补丁文件必须是 YAML 列表，移除最后一项时留下 `[]`，空文件会让 dsh 启动失败；dsh 会热重载这一层，改动后自动换新 MCP 连接。其他列表项（含 `!!js` 表达式）不解析、原样保留；以下情况交回手动处理：`agentnave` 行与其他条目合在同一个 `insert` 里；`id: agentnave` 的 `name` 不是 `@deepseek-ai/dsh-mcp-client`；文件不是顶格书写的块式列表，比如整表缩进、带 BOM、以 `---` 开头，或写成 `[{...}]` 流式列表。要恢复自动接入，去掉 BOM 和 `---`，把每个列表项改成从行首 `- ` 开始的块式写法即可。Hermes 流式 MCP 映射、锚点/别名、文档指令等结构仍拒绝自动写入并提示手动处理。真正的 MCP/Skill 发现须按第 5 节验证。

`wait` 省略 `wait_seconds` 时最多等待 270 秒（Claude Code 终端交互会话为 1500 秒），任务结束、阻塞、弹框或待审时提前返回；这不是子任务的总运行时限。`wait_seconds` 接受 `0`、`270`；Claude Code 终端交互会话还接受 `1500`（25 分钟，即省略时的窗口），桌面 App 与 VS Code 省略仍是 270，其他宿主传入 `1500` 会被拒绝。升级后停止传旧值 `240`、`600`；连续等待使用递增的 `seq`（1、2、3……），它只区分调用，不保证所有宿主都停止重复调用警告。

App 在接入与刷新已有用户级 AgentNave 条目时，将工具超时补到下列下限；已有更长值保留，Claude Code 和 Antigravity 的 `-1` 无上限也保留。只改 `agentnave` 服务，项目配置和其他服务不动。手动接入时设置相同字段，并在升级后重连宿主：

| 宿主 | AgentNave 服务条目的工具超时 |
| --- | --- |
| Codex（包括桌面与其他配置目录） | `tool_timeout_sec = 360` |
| Claude Code／Claude 桌面 Code 页 | `timeout: 1620000`（毫秒，27 分钟） |
| Antigravity | `timeoutSeconds: 1620`（macOS/Linux 非 T3 且未显式关闭 `tools.wait.background` 时配套，升级旧默认 `360`，保留 `-1`、更长值与用户显式设置的 `> 360` 值；Windows、T3 及显式关闭后台 `wait` 仍为 `360`） |
| Pi、Hermes | `timeout: 360`（秒） |
| DeepSeek Harness | `toolCallTimeoutMs: 360000` |
| ZCode | `timeoutMs: 360000` |
| Grok | 原生默认 6000 秒保留；已有较短 `tool_timeout_sec` 和 `wait`／`start_agent`／`run_round` 的 `tool_timeouts` 补至 360 秒 |
| CodeBuddy | 保留已核实的一小时原生默认值；若用户设置过更短的 `MCP_TOOL_TIMEOUT`，需在宿主进程环境调整，不能写到子服务 `env` 代设 |
| WorkBuddy | 同样使用 270 秒等待；工具超时配置尚未核实，App 不写猜测字段，遇到超时再单独处理 |


### Codex

```bash
codex mcp add agentnave -- "$AGENTNAVE_MCP"
codex mcp get agentnave
```

PowerShell uses the same Codex interface with the Windows launcher variable:

```powershell
codex mcp add agentnave -- $AgentNaveMcp
codex mcp get agentnave
```

Start a new session and confirm the eleven tools.
Reference: [Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).

### Claude Code

```bash
claude mcp add agentnave --transport stdio --scope user -- "$AGENTNAVE_MCP"
claude mcp get agentnave
```

Reference: [Claude Code MCP](https://code.claude.com/docs/en/mcp).

### CodeBuddy Code and WorkBuddy desktop

CodeBuddy Code's native command manages its CLI registration:

```bash
codebuddy mcp add agentnave --transport stdio --scope user -- "$AGENTNAVE_MCP"
codebuddy mcp get agentnave
```

Do not assume this also registers WorkBuddy desktop. In the checked macOS versions
(CodeBuddy Code 2.142.0, WorkBuddy 5.5.3), the CLI used `.mcp.json` under its effective
configuration directory, while WorkBuddy desktop used `mcp.json` under its configuration
directory. With the CLI configured to use `~/.workbuddy`, these were respectively
`~/.workbuddy/.mcp.json` and `~/.workbuddy/mcp.json`. Preserve `CODEBUDDY_CONFIG_DIR` when
configured; WorkBuddy's own root follows `WORKBUDDY_CONFIG_DIR`. Do not copy this machine's override as a universal default. Use WorkBuddy's MCP
settings to locate and edit its effective entry, preserving other servers and environment values.
Restart each host's connection separately.

### Grok CLI

```bash
grok mcp add agentnave --scope user --transport stdio -- "$AGENTNAVE_MCP"
grok mcp list
```

Grok 1.0.13 documents the user configuration as `~/.grok/config.toml`; project configuration
can override the effective entry. Recheck `grok mcp add --help` for the installed version.

### Antigravity

Use Antigravity's MCP settings to register the launcher.
The checked CLI version 1.1.27 uses the shared MCP configuration at
`~/.gemini/config/mcp_config.json`. Verify the effective path in the installed product before
editing it; preserve sibling entries. Restart the MCP connection and check discovery from a
new host session rather than treating the existence of the file as proof of loading.

### Hermes

```bash
hermes mcp add agentnave --command "$AGENTNAVE_MCP"
hermes mcp test agentnave
```

Hermes 0.21.0 writes `mcp_servers` in `~/.hermes/config.yaml`. Its `add` flow connects and discovers
tools, then asks whether to enable them. Complete that choice for all AgentNave tools (eleven); a
successful connection alone does not prove tools are enabled. On upgrade, recheck any saved
per-tool selection so it includes newly added tools. In noninteractive
installation, handle the documented prompt explicitly and verify the saved enabled-tool
selection. Restart the host and verify Skill discovery separately.

### DeepSeek Harness

在 `${DSH_HOME:-~/.dsh}/cordis.patch.yml`（顶层 YAML 列表，不存在时新建）追加：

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

`toolCallTimeoutMs` matters: dsh ends each MCP tool call after 60 seconds by default, while `wait`
blocks for up to 270 seconds. This home-level patch applies to the desktop App and every `dsh` profile. dsh clears inherited
`DSH_*` and secret-looking variables before starting stdio servers; the `env` block above is
merged back on top. Restart DeepSeek Harness, then check that the tools appear as
`mcp__agentnave__*`.

### ZCode

Use `~/.zcode/cli/config.json`, keeping any other settings and servers:

```json
{
  "mcp": {
    "servers": {
      "agentnave": {
        "type": "stdio",
        "command": "/absolute/path/to/agentnave-mcp",
        "args": [],
        "env": {"AGENTNAVE_HOST": "zcode"},
        "timeoutMs": 360000
      }
    }
  }
}
```

Use the installed release launcher's absolute path. ZCode stops an MCP tool call after 30
seconds unless the entry sets `timeoutMs`; 360000 covers `wait`'s 270-second window with 90 seconds for the reply. The App
raises it to this minimum on connection and refresh, including existing entries, and preserves longer limits.
ZCode reads `~/.agents/mcp.json` only while `~/.zcode/cli/config.json` names no MCP server, so
the App refuses a first connection while that fallback holds servers: move them under
`mcp.servers` first. New sessions load this entry; in Desktop,
inspect the connection under Settings → MCP. ZCode's native permission prompts still apply to
supervisor tool calls. This host configuration does not change its permission mode.

### Other hosts

Use the host's documented MCP registration interface. Configure the absolute command and empty
arguments. These are configuration requirements, not claims that every host/version combination
has been live-tested.

## 4. Install the matching Skill

Use the host's Skill installer or existing deployment manager to install
`skills/agn-manager/` from the **same `AGENTNAVE_RELEASE` tag** as the runtime. Install the user-invoked `agn-swarm` shortcut alongside it when bundled. Update and remove them together.
Install the whole directory, including `SKILL.md` and every file in `references/`.
The Skill content is shared across hosts; the destination and discovery scope belong to the host.
When the user picks the meetings-only orchestration preset, install `skills/agn-meeting/`
instead of `skills/agn-manager/` (never both); see `skills/agn-manager/references/headless.md`.

The checked macOS user-level discovery locations are listed below as examples; use the host's
installed-version settings and your deployment manager as authority, especially with custom
configuration directories.

| Host | User Skill directory |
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

First inspect the host's effective Skill discovery locations and any existing deployment-manager
entry. Check the selected `agn-manager` or `agn-meeting` in both user and project
scopes, its source/release, and all of
`references/`; an existing name or `SKILL.md` alone is not sufficient.

- Matching source/release and complete content: reuse it and skip copying or re-registering.
- A managed shared source already exists but this host lacks an entry: add only this host's
  discovery entry through that manager, preserving the source and other hosts' entries.
- No installation exists: install from the selected source below.
- Different, incomplete, or uncertain content: compare against the selected release tree and
  preserve user additions. Update only when required and authorized; do not create a second
  copy that shadows it. Changes to a shared source also affect every host linked to that source.

If installing manually, set `AGENTNAVE_SKILLS_DIR` to the absolute Skill directory supported by
that host and desired scope. The installed `agentnave` wheel already bundles `skills/agn-manager`,
`skills/agn-meeting`, `skills/agn-handoff`, `skills/agn-review` and `skills/agn-setup`.
Releases with Swarm mode support also bundle `skills/agn-swarm`. You can locate the bundled source directly from the runtime's
Python environment (or fall back to a shallow checkout of the selected release tag):

```bash
: "${AGENTNAVE_RELEASE:?Set the same tag used for the runtime}"
: "${AGENTNAVE_SKILLS_DIR:?Set the absolute Skill directory for the host}"
# Set to agn-meeting for the Meetings only preset.
AGENTNAVE_MAIN_SKILL="${AGENTNAVE_MAIN_SKILL:-agn-manager}"
case "$AGENTNAVE_MAIN_SKILL" in
  agn-manager|agn-meeting) ;;
  *) echo "Choose agn-manager or agn-meeting" >&2; exit 1 ;;
esac
AGENTNAVE_BUNDLED="$("$(uv tool dir)/agentnave/bin/python" -c \
  'import agentnave, pathlib; print(pathlib.Path(agentnave.__file__).resolve().parent)' 2>/dev/null || true)"
if test -n "$AGENTNAVE_BUNDLED" && test -f "$AGENTNAVE_BUNDLED/skills/$AGENTNAVE_MAIN_SKILL/SKILL.md"; then
  AGENTNAVE_SOURCE="$AGENTNAVE_BUNDLED"
else
  AGENTNAVE_SOURCE="$(mktemp -d)"
  git clone --depth 1 --branch "$AGENTNAVE_RELEASE" \
    https://github.com/TimWongUp/agentnave.git "$AGENTNAVE_SOURCE"
fi
```

Then copy the selected main Skill and handoff Skill if missing, or leave identical content unchanged.
Before switching presets, inspect and move the other main Skill out of discovery after backing it up.
Differing content is reported for the update procedure instead of being overwritten:

```bash
(
  set -eu
  case "$AGENTNAVE_SKILLS_DIR" in
    /*) ;;
    *) echo "Use an absolute Skill directory" >&2; exit 1 ;;
  esac
  case "$AGENTNAVE_MAIN_SKILL" in
    agn-manager) other=agn-meeting ;;
    agn-meeting) other=agn-manager ;;
    *) echo "Choose a main Skill first" >&2; exit 1 ;;
  esac
  if test -e "$AGENTNAVE_SKILLS_DIR/$other" || test -L "$AGENTNAVE_SKILLS_DIR/$other"; then
    echo "Inspect and move the other main Skill out of discovery first: $other" >&2; exit 1
  fi
  for old in manager meeting fleet handoff handover; do
    if test -e "$AGENTNAVE_SKILLS_DIR/agentnave-$old" || test -L "$AGENTNAVE_SKILLS_DIR/agentnave-$old"; then
      echo "Back up and move agentnave-$old out of discovery first: these Skills are now named agn-*" >&2; exit 1
    fi
  done
  swarm=agn-swarm
  if test "$AGENTNAVE_MAIN_SKILL" = agn-meeting; then
    if test -e "$AGENTNAVE_SKILLS_DIR/$swarm" || test -L "$AGENTNAVE_SKILLS_DIR/$swarm"; then
      echo "Back up and move $swarm out of discovery with agn-manager first" >&2; exit 1
    fi
    swarm=
  elif ! test -f "$AGENTNAVE_SOURCE/skills/$swarm/SKILL.md"; then
    swarm=  # Older releases do not include the shortcut.
  fi
  for skill in "$AGENTNAVE_MAIN_SKILL" $swarm agn-handoff; do
    test -f "$AGENTNAVE_SOURCE/skills/$skill/SKILL.md"
    test "$skill" = agn-swarm || test -d "$AGENTNAVE_SOURCE/skills/$skill/references"
    if test -e "$AGENTNAVE_SKILLS_DIR/$skill" ||
       test -L "$AGENTNAVE_SKILLS_DIR/$skill"; then
      if test -d "$AGENTNAVE_SKILLS_DIR/$skill" &&
         diff -qr "$AGENTNAVE_SOURCE/skills/$skill" \
           "$AGENTNAVE_SKILLS_DIR/$skill" >/dev/null; then
        echo "Reuse existing $skill Skill"
        continue
      fi
      echo "Existing $skill Skill differs or is broken; inspect before updating" >&2
      exit 1
    fi
    mkdir -p "$AGENTNAVE_SKILLS_DIR"
    cp -R "$AGENTNAVE_SOURCE/skills/$skill" "$AGENTNAVE_SKILLS_DIR/"
  done
)
```

A missing source Skill means that release does not provide the paired installation. A differing target
requires inspection through the update procedure below, preserving user additions. After a successful copy or comparison,
the temporary checkout is no longer needed; remove only that temporary directory. If a deployment
manager owns the Skill, register the source and scope there instead of creating a competing copy.

### Development checkout option

Use a local checkout containing this Skill as `AGENTNAVE_SOURCE`, then run the copy block above,
or register that directory with the existing deployment manager. A managed symlink may point at
`skills/agn-manager/` in the development checkout, but must not point at a temporary directory.
The target must remain present when switching branches. Record this as a development Skill,
not as part of a release. Keep the installed runtime's stable launcher registration.

## 5. Verify MCP and Skill discovery

主管先调用 `list_members()` 查看可用平台与紧凑工位/评审/会议总览，按需传 `seat=...` 展开单个工位全部候选，或传 `provider=...`（单平台名或 `"all"`）核对登记模型、默认、账号、权限、允许/冻结冷却与支持参数。App 将默认值存于数据根（`AGENTNAVE_DATA_DIR`，默认 `~/.agentnave`）下的 `members.json`；服务每次调用现读，未传的 model／effort／options 自动补齐（成功启动回执直接返回生效的 `model`/`effort`，`defaults_applied` 仅在自动隔离、兼容提醒等实质变更，或续接沿用了上一轮的档位、`fast` 时出现）。显式参数优先，但超出模式范围会拒绝。未配置字段继续继承 CLI 原生设置，其中档位由服务按 CLI 自身设置显式传入；要请求完全原生的对应字段，须同时移除 App 默认值，单纯省略调用参数并不跳过默认值。

配置文件缺失时保留原有行为、不创建目录；损坏时返回明确错误，需在 App 修复。工具为 16 个。已有 PATH 不需改写；排除宿主自身的遗留排除项由 App 自动去掉。

After registration or upgrade:

1. Use the host's MCP list/get interface to verify the command and environment.
2. Restart the server/session and confirm `start_agent`, `wait`, `answer_prompt`, `cancel`, `list`,
   `list_members`, `set_provider_cooldown`, `clear_provider_cooldown`, `run_round`,
   `decide_answers`, `handoff`, `read_conversation`, `isolated_dirs`, `specialist_library`,
   `send_to_agent` and `score` are visible (16 total).
   Confirm the host discovers the selected `agn-manager` or `agn-meeting` and
   `agn-handoff` in the intended scope and can read the selected Skill's nine CLI reference
   files. With `agn-manager`, also verify `agn-swarm` when bundled.
   Check for older or mutually exclusive user/project copies that could shadow it. For hosts without Skill support, record the installation as MCP-only.
3. Call `list_members(provider=...)` only for the selected CLI to confirm its permitted status and supported
   options. This read does not launch a CLI.
4. A `start_agent` call selecting an excluded provider must return a Tool error without starting a CLI.
5. With authorization for any provider quota consumption, run a small task through a permitted
   provider and verify its final result using `wait`. Check actual task evidence as well as
   status: a provider can finish its conversation successfully after a tool was denied.

For Antigravity project work, use the absolute project directory as `cwd` and follow the
[directory handoff guidance](../skills/agn-manager/references/antigravity.md): require the
terminal's explicit `Cwd`, verify it with `pwd`, and stop project operations on a mismatch.
ACP selects the workspace via `cwd`; the legacy `provider_options.project` option is retired.
For CodeBuddy, `--print` cannot display permission prompts and its own `auto` mode still denies
commands, so its permission tier passes `bypassPermissions`. A terminal result's `warnings` reports
tool calls a CLI denied while still finishing successfully.
The companion Skill's provider references give the calling guidance for these cases.

Report installation results per host as **added**, **reused**, **updated**, or **pending** for
runtime, MCP registration, and Skill separately. Keep four verification levels distinct:
configuration inspection; protocol connection/tool discovery; actual host loading in a new session;
and an authorized real provider invocation. A standalone MCP client test proves only its own
protocol/provider path, not every desktop host's discovery or long-result rendering. The macOS
versions above are observations from 2026-09-08, not an all-version compatibility guarantee.

Repository tests verify MCP contracts with fake providers, including STDIO startup, exclusions,
and the allowed-provider lifecycle. CI checks that the Git source archive contains the runtime and complete Skill with all nine CLI
references, matching the source-tag installation route. The workflow also installs a built wheel and lists tools
through its installed launcher on Windows, macOS, and Linux. These checks do not establish live compatibility
with every host or availability of each account's models.

## Settings without the App

To register accounts by hand, write `accounts.json` in the AgentNave data directory.
Use `"version": 1` and an `"accounts"` array. Each entry needs a unique `id`, a
`provider`, a short `label`, a unique absolute `dir`, and a boolean `managed`.

- Omit `kind` for a regular Claude named account. Leave the default CLI account out of the file.
- Set `"kind": "clean"` and `"managed": true` for a clean account. Supported providers are
  `claude`, `codex`, and `antigravity`. Antigravity clean accounts are supported on macOS and Linux.
- Set `"shares"` on a clean account to the `id` of a regular account of the same CLI to spend that
  account's quota; omit it to spend the CLI's default account's. A clean account counts toward that
  account's concurrency limit and cooldown instead of its own.
- Create the clean account directory at `~/.agentnave-accounts/<provider>/<id>` and log in there
  separately. Claude uses `CLAUDE_CONFIG_DIR` (the logged-in path and `dir` must be the same
  string, so write `dir` as a real absolute path), Codex uses `CODEX_HOME`, and Antigravity
  uses `HOME`. The directory starts without a copy of your personal settings or AgentNave setup.
- For Claude, Claude also reads `CLAUDE.md` files in the folders above the working directory, so a
  repository under your home would load `~/.claude/CLAUDE.md`. The App writes `claudeMdExcludes`
  for `~/.claude/CLAUDE.md` and `~/.claude/rules/**` into the account's `settings.json`; do the same
  when you create the directory by hand.
- For Antigravity, keep `Library` out of that directory, and sign in with the same Google account
  you normally use. AgentNave sets `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1` for it. To sign in by hand,
  run `agy acp --login` with that `HOME` and variable set, open the link, and paste back the code.
- Use `list_members(provider=...)` (or `provider="all"`) to find the account id and set `account` on a `start_agent.tasks` item, a
  meeting member, or a seat. A resumed task keeps its original account.

Without the App (Linux, or a host that skips it), the service runs on defaults: each CLI uses its
own model and effort, the permission tier is `full`, at most 12 CLI runs are active at once (and at
most 6 per account of each CLI), no
review or orchestration seats exist (the review Skill picks members itself), and saved history is
kept forever. App-only features (voice, notifications, appearance, updates) are not available.

To change the run limits or turn on automatic history cleanup, write `settings.json` in the data
root (`~/.agentnave/`, or `AGENTNAVE_DATA_DIR`). Do not hand-edit it when the App is installed;
change the setting in the App instead.

```json
{"version": 1, "max_running": 12, "history_retention_days": 90}
```

`version` must be `1`. `max_running` is an integer from 1 to 32. `history_retention_days` is 30, 90
or 180; omit it to keep history forever. `account_concurrency` is optional and maps a CLI to the
number of runs one of its accounts may have at once across all AgentNave servers: 1 to 10, or
`null` for no limit, as in `{"claude": 2, "codex": null}`; an omitted CLI defaults to 6. Running services read the file without a restart: the
run limits on the next call, cleanup at its next daily pass or when a service starts. A
cleanup deletes whole workspaces whose last activity is older than the limit and cannot be undone.
Invalid `version`, `max_running` or `account_concurrency` makes calls fail with the file's path and disables history
cleanup until fixed. Invalid `history_retention_days` only disables history cleanup and logs a
service warning; calls still work. Orphan resource cleanup and expiration of empty pending
handoffs after 90 days run independently of the history retention setting. For hand-written
`seats.json`, `decision-model.json`, `members.json`, `orchestration.json`, `review-slots.json`, `review-settings.json` and `permissions.json` on a headless host
without the App, see [linux-headless.md](linux-headless.md).

## Upgrade, repair, and rollback

This section replaces an existing installation; it is not part of merely registering another
host. Confirm the shared impact and applicable authorization from step 1 before proceeding.

Choose a published tag containing both components. Set `AGENTNAVE_RELEASE` to that tag and
reinstall the runtime through `uv`:

```bash
: "${AGENTNAVE_RELEASE:?Set the desired published release tag}"
uv tool install --force --python 3.12 \
  "git+https://github.com/TimWongUp/agentnave.git@${AGENTNAVE_RELEASE}"
```

Then update the Skill from that same tag through its installer or deployment manager. For a manual
copy, stage the new Skill outside the discovered directory, preserve user-authored additions, and
replace the selected main Skill (`agn-manager` or `agn-meeting`) and `agn-handoff`, including their `references/` directories.
Releases up to v1.22.1 named these Skills `agentnave-*` (`agn-swarm` was `agentnave-fleet`, `agn-handoff` was `agentnave-handover`): back up those directories and move them out of discovery, then reconnect MCP. The App does the first part itself.
Update `agn-swarm` alongside `agn-manager` when bundled. Back up and move the shortcut out of discovery when switching to meetings only or rolling back to a release without it.
Replace each tree in full to avoid leaving stale references behind. A managed symlink is updated through its source
registration, without deleting the source directory, then repeat step 5. Agents read the updated
Skill from disk on use, so a Skill update needs no restart. The launcher relays switch to a
reinstalled runtime on their own when idle; reconnect MCP only when the tool interface changed.
Updating the runtime alone does not update the Skill.

Use this paired procedure for repair and rollback too. Host registrations retain the stable
launcher path. Recheck configuration and restart after changes. There is no cross-host
transaction or automatic host configuration update.

### Upgrading to v1.22.1

v1.22.1 changes the seat files, removes the Scorer settings page and adds the `agentnave-score`
Skill. From v1.21.0, update in the App or replace it, then reconnect each host's MCP. Until a host
reconnects, its older AgentNave service can reject the saved `seats.json` or `t3-seats.json`
(custom seats no longer store `access`, and a non-default `weight` is new), so `recommend_seat` is
unavailable there. Batch scoring now follows the decision model; the App installs `agentnave-score`
into connected hosts while that model is ready and never overwrites a copy you wrote yourself.
`agentnave-manager` and `agentnave-review` changed and `agentnave-score` is new; a manual
installation reinstalls the runtime from `@v1.22.1`, replaces both existing Skill folders and copies
`skills/agentnave-score` if you want batch scoring. `agentnave.db` stays at schema v6, `mail.db` at
v1, `bots.json` at v3 and `usage.db` at v3. Before rolling back to v1.21.0, set every non-default
seat `weight` back to 1, turn "actively use specialists" back on and save, and turn off the project
lessons switch or delete its `repo_lessons` key. See the [v1.22.1 release notes](releases/v1.22.1.md)
for the full steps.

### Upgrading to v1.21.0

v1.21.0 merges the AgentNave seats into `seats.json`, moves the decision model into
`decision-model.json`, and changes dreaming and memory pages. From v1.20.3, update in the App or
replace it and reconnect each host's MCP. After the first start the AgentNave seat table is empty,
so configure seat models again; the T3 Code seat table is kept, with its legacy specialist groups
converted to custom seats. `agentnave.db` stays at schema v6, `mail.db` at v1 and `bots.json` at
v3. The dream state file `dreams/general-state.json` moves from v1 to v2 on the first new dream,
and older builds cannot read it afterwards. `agentnave-manager` and `agentnave-review` changed; a
manual installation reinstalls the runtime from `@v1.21.0` and replaces both Skill folders. From
v1.19.1 or older, follow the v1.20.1 section below first, then update or install directly to
`@v1.21.0`. See the [v1.21.0 release notes](releases/v1.21.0.md) for the full steps.

### Upgrading to v1.20.3

v1.20.3 retires the `agent` option on Antigravity (`agy acp`), rejecting `--agent` on new
dispatches and ignoring/dropping it automatically from older `members.json` defaults and saved
meeting seats. From v1.20.1, update in the App or replace it and reconnect each host's MCP; a
manual installation reinstalls the runtime from `@v1.20.3` and reconnects MCP. Skills and database
schemas (`agentnave.db` v6, `mail.db` v1) are unchanged. From v1.19.1 or older, wrap up in v1.19.1
first (see the v1.20.1 section below), update or install directly to `@v1.20.3` and reconnect all
hosts (no separate v1.20.1 install is needed), and then upgrade `bots.json` to v3 in the tray as
described below if you want specialist experience recording. See the
[v1.20.3 release notes](releases/v1.20.3.md).

### Upgrading to v1.20.1

v1.20.1 removes chat from the tray: new, resumed and handed-over CLI chat
terminals, the Bot coaching terminal, the steward and its proposals, sending in Bot rooms, team
rosters and multi-level dispatch. Account sign-in terminals, `start_bot`, `start_agent`, memory
import, ordinary meetings and workspace handoff stay. Old room history and the steward's assets
stay on disk and are not deleted, but the office no longer shows old Bot or steward rooms. Old Bot
configuration files still load.

Install v1.19.1 first and wrap up there, following the next section: answer approvals and
questions, collect results, finish or cancel room turns and child tasks, drain queued messages
and close terminals. From v1.19.0 or older, download v1.19.1 from its release page instead of
using the in-App update, which would offer the latest version. Manual installs have no
preflight, so check these by hand. Skipping v1.19.1, replacing files by hand or force-quitting
may interrupt tasks and lose unsaved output; later versions show only the interruption and the
saved history, and never write back, restore or re-dispatch those calls.

After wrapping up, update in the App or replace it and reconnect every host. A manual
installation reinstalls the runtime from `@v1.20.1`, replaces the full `agentnave-manager` and
`agentnave-review` Skill directories and reconnects MCP. `agentnave.db` stays at schema v6 and
`mail.db` at v1.

Saving a specialist or relocating the specialist root in the tray upgrades `bots.json` to v3 once
the local service and all connected hosts run the new version. Until then, specialists still run
but record no new experience; an installation without the App has no tray to perform the upgrade.
v1.19.1 and older cannot read a v3 file, and the original specialist folders kept after the
upgrade are not up-to-date copies to restore on rollback.

See the [v1.20.1 release notes](releases/v1.20.1.md) for the behavior changes.

### Upgrading to v1.19.1

v1.19.1 starts providing an update preflight in the tray: before replacing the service or App it
pauses new work and checks in-flight tasks, approvals, queues, unread results, embedded terminals
and live host connections under the current data root; unsettled work defers the update with
wrap-up steps. Old Bot, steward and room entries remain available.

The first tray upgrade from v1.19.0 or an older build still runs the old updater, which has no
preflight: finish or cancel in-flight work, answer approvals and questions, collect unread
results, drain queues and close embedded terminals first. The preflight covers only tray updates
and managed processes and connections under the current data root; manual installs, another
`AGENTNAVE_DATA_DIR`, unmanaged processes, a skipped version and a force quit are not covered and
can still interrupt tasks or lose unsaved output. A failed App install after the service
replacement leaves the tray paused with a retry prompt, but does not restore interrupted tasks or
unsaved output. Reconnect the host's AgentNave MCP after upgrading (reconnecting ends tasks running
on that connection); a manual installation reinstalls the runtime and Skills from `@v1.19.1` and
then reconnects MCP. Upgrading from a version before v1.19.0 still requires the
[v1.19.0 upgrade notes](releases/v1.19.0.md), including their database and configuration steps.

### Upgrading to v1.19.0

Update or replace the App and reconnect hosts as prompted. This release keeps `agentnave.db` at schema v6 and `mail.db` at v1; the tray adds a `quota_periods` table to `usage.db` automatically on open. For rollback compatibility, note that Bot room conversations (`host="bot-room"`) and Bot proposal cards (`kind="bot_offer"`) fail validation and appear unavailable in v1.18.0, and creating clean accounts, renaming default accounts (`kind`/`shares`/`default_labels`), or selecting the new Perplexity decision provider causes v1.18.0 to reject `accounts.json` or `decision-seats.json` unless pre-upgrade configs are restored. On first launch without existing AgentNave memory settings, a valid Keepygaga memory root is adopted automatically; regardless of Keepygaga, startup syncs memory rules to connected hosts with memory enabled (and syncs directory permissions for Claude and Codex). Eligible legacy Bot directories in `bots.json` are moved into `~/.agentnave-bots/<id>` with custom `dir` cleared when the destination is free; if occupied, the old folder and `dir` are kept and retried on a later start. For a manual installation, reinstall the runtime and Skills from `@v1.19.0` (replacing the full Skill directories to pick up updated `agentnave-manager`, `agentnave-meeting`, `agentnave-handover` and `agentnave-review` instructions) and reconnect MCP. Single-task, resume, and batch dispatch are now unified under `start_agent(tasks=[...])` (move single-task fields such as `prompt`, `seat`, `provider`, and `session_id` into `tasks[0]`); old top-level single-task arguments and the separate `start_agents` tool have been removed. On CLIs without native live steer, `send_to_agent(mode="steer", fallback="queue")` now cancels the active turn and attempts resume when eligible (rather than always queuing); use `mode="queue"` if you rely on queuing. The built-in `ollama` decision source has been removed (custom loopback endpoints remain supported); switch to a cloud provider or a compatible custom endpoint in Settings if you used `ollama` before.

Upgrading from v1.17 or earlier still requires the applicable earlier upgrade instructions, including the `agentnave.db` v4-to-v6 migration in [v1.18.0](releases/v1.18.0.md), plus [v1.17.0](releases/v1.17.0.md), [v1.16.0](releases/v1.16.0.md), [v1.14.0](releases/v1.14.0.md) and [v1.13.0](releases/v1.13.0.md).


## Uninstall

### macOS and Windows App

Open **Settings → About → Uninstall AgentNave**, then choose **Uninstall**. On Windows,
**Settings → Apps → AgentNave → Uninstall** opens the same confirmation page; cancelling keeps
AgentNave installed. Running tasks must finish first. If a host cannot be cleaned up, the App
lists it and offers **Retry**.

The App removes its user-level MCP entries from every registered host, its own unmodified copies
of companion Skills (Skills you wrote or edited stay in place), the marked AgentNave global rules
blocks and agy's `agentnave-interactive` hook. It disables login startup and removes its own application
data after exit. Files still in use may remain. macOS moves the currently running `.app` to the
Trash, including an App installed outside `/Applications`; Windows runs the installed NSIS
uninstaller. A development executable outside an `.app` is not moved to the Trash. On Windows,
upgrading with a newer installer is not an uninstall, and a silent `/S` uninstall run without the
App only removes the program files; neither cleans up hosts.

**Also delete task and meeting history** is off by default. Enable it only to delete the data
root (`~/.agentnave/` or `AGENTNAVE_DATA_DIR`) as well. Claude and agy trust records, project-level
MCP configuration and repositories' `.agentnave-worktrees` directories remain. Preview builds
cannot uninstall AgentNave.

### Manual runtime installation

1. Remove AgentNave's user-level MCP registration in each configured host. For example:

   ```bash
   codex mcp remove agentnave
   claude mcp remove --scope user agentnave
   ```

   For other hosts, use their documented removal interface. Project-level entries must be
   removed separately in the corresponding project.
2. Remove `agn-manager` with `agn-swarm` (if present) or `agn-meeting`, `agn-handoff` and other installed
   companion Skills through their deployment manager. When removing directories or symlinks
   manually, preserve user-authored additions. Remove only the marked `AGENTNAVE` rules blocks
   and agy's `agentnave-interactive` key in `~/.gemini/config/hooks.json`; keep unrelated entries.
3. Once all hosts stop using the shared runtime, run `uv tool uninstall agentnave`. Disable any
   manually configured login startup, and remove any manually installed App and its own data.
4. Keep `~/.agentnave/` (or `AGENTNAVE_DATA_DIR`) unless task and meeting history should also be
   deleted. Provider CLIs, authentication, sessions, trust records and user projects remain.

## 中国大陆网络

本机服务是单独安装的 Python 运行时。首次安装需要从 PyPI 下载依赖（`mcp` 等），这一步在直连 PyPI 很慢或不通的网络里会失败。App 的处理顺序是：

1. 直接 `uv tool install`（使用系统代理，若已配置）
2. 失败则 `--offline`（依赖 wheel 已在 uv 缓存里时可用，常见于升级）
3. 仍失败且没有显式指定软件源时，用清华镜像重试一次（`UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`）；已有 UV/PIP 软件源环境变量设置时保留原源并报告失败，不自动换源。

也可以在启动宿主前自行设置 `UV_DEFAULT_INDEX` 或 `HTTPS_PROXY`，这两种都会被继承。

依赖 wheel 已在 uv 缓存里时，升级可通过第 2 步离线完成；缓存缺失或新版本需要尚未缓存的依赖时，仍需联网。

App 自身的自动更新从 GitHub Releases 下载，国内通常需要代理。
### 自动更新源

App 的自动更新默认先直连 GitHub；直连失败后，依次尝试 `ghfast.top`、`gh-proxy.com`。
命中镜像时，清单里指向 GitHub 的安装包地址也会经同一前缀改写，所以下载安装包同样不走 GitHub。
全部失败才报告检查失败。

用户不需要配置任何东西。高级用法：设置 `AGENTNAVE_UPDATE_ENDPOINT` 可指定自己的清单地址，
它会排在最前面；清单格式与 Tauri updater 一致，签名必须与 `tauri.conf.json` 的 `pubkey` 配对。
