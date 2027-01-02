# Installation

**English** | [中文](installation.zh.md)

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

**Paired release:** `v1.23.0` contains the runtime source, `agn-manager` Skill and all CLI
reference files. Install both components from this tag.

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
value for the Skill in step 4. The paired release for this version is `v1.23.0`, which supports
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

Advanced orchestration seats are stored in `seats.json` under the same data root (default
`~/.agentnave/seats.json`), and the decision model is stored in `decision-model.json`;
`orchestration.json` stores only orchestration mode and related settings. Available CLI models and
worker confirmations are stored in `members.json`, and review slots are stored in
`review-slots.json` (legacy `review.json` is only derived read-only when the new file is absent;
see ADR-0140). Enable review per app in **Settings → Review** and configure the three slots
separately for AgentNave and T3 Code. Both share `review-settings.json` (ADR-0172). When
`auto_depth` is unset, it follows "Who picks seats"; toggling it manually takes effect
independently. `prefer_different_family` is enabled by default; when turned off, the first
available candidate in configured order is chosen. Older versions ignore this file. If a host
caches its tool list and `recommend_seat` does not appear after enabling auto depth, refresh the
host's tool list.

**Settings → Orchestration & Seats** in the App saves orchestration configuration and updates the
AgentNave rules block in connected supervisors' global rules. After editing, check
`list_members.orchestration` to verify the active preset and seats for the current host; editing
JSON files directly does not trigger the App to update host rules.

When developers add a new Provider CLI, wire both worker and supervisor support, verify
cross-process registry and zero-injection invariants with `tests/test_architecture_invariants.py`,
and complete a live invocation check after obtaining explicit authorization (see
[AGENTS.md](../AGENTS.md)).

Releases can also be published to PyPI when repository variable `PUBLISH_PYPI=true` is enabled
(see [docs/agents/release-process.md](agents/release-process.md)). Once a release is live on PyPI:

- **Long-term use (recommended)**: `uv tool install --python 3.12 agentnave` installs a persistent
  launcher and preserves the idle hot-update relay path.
- **Zero-install quick try (no automatic hot-updates)**: `uvx --from agentnave agentnave-mcp` runs
  the STDIO server directly without creating `~/.agentnave/members.json`.

Starting in `v1.23.0`, when `members.json` is absent, the server falls back to read-only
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
- OpenCode (requires `v1.23.0+`; `~/.config/opencode/opencode.json`):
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

On startup, the server reads `AGENTNAVE_HOST` first; if unset on macOS/Linux, it walks up to 32
ancestor processes to identify the host. Windows reads only the environment variable. Allowed
values are `codex|claude|codebuddy|workbuddy|grok|antigravity|pi|deepseek|hermes|opencode|zcode`.
An unknown value fails startup (`gemini` has been unsupported as a host since v0.46.0 and is
treated as unknown; see the upgrade notes below for legacy entries. Devin CLI is retired, so
`devin` is also unknown, and the App removes its previous integration on startup; historical
sessions from both remain readable). OpenCode supervisor configuration is written to
`mcp.servers.agentnave` in `$OPENCODE_CONFIG_DIR` (default `$XDG_CONFIG_HOME/opencode` or
`~/.config/opencode`) under `opencode.json` (or `opencode.jsonc` when `opencode.jsonc` exists and
`opencode.json` does not), strictly following OpenCode's local MCP schema: `type: "local"`,
`command: ["<launcher-path>"]`, `environment: {"AGENTNAVE_HOST": "opencode", ...}`, and
`timeout: 360000` (without `enabled`, `args`, or `env`). When the host cannot be identified, it
remains unknown and does not exclude itself. Check `host` and `host_source` in `list_members` to
verify detection.

Single tasks targeting the host's own CLI follow that supervisor's "Tasks for its own CLI" setting
in the App: hand off to the host's built-in subagent, launch via AgentNave, or skip (defaults
follow host capability: Antigravity launches via AgentNave, others use the host's built-in
subagent). `AGENTNAVE_EXCLUDED_PROVIDERS` only excludes other providers; entries matching the
current host have no effect. Older guides instructed each host to exclude itself; the App strips
that legacy entry automatically on connect or refresh, and manual setups no longer need it.
Exclusions apply only to single tasks; meetings still follow the roster configured in the App.
Aside from legacy `AGENTNAVE_HOST=gemini` entries, existing MCP configs need no changes.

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

### Connect via the App (manual steps remain below)

The **Apps** tab in the tray manages both version updates and user-level `agentnave` host
connections using the unified `agentnave-mcp` launcher. Config roots are detected automatically
(the App does not offer manual path entry; previously saved overrides can be reset to auto). Root
precedence is: App user override (`user`), GUI environment (`env`), login-shell probe (`shell`),
and default (`default`). Overrides, first-seen timestamps, and per-host reload confirmations live
in `hosts.json` under the App's data directory; resetting to auto removes only the override, never
host configs.

Each MCP config file occupies one card: when both CLI and desktop clients share a file, the card
lists both; a separate card appears only when their config directories differ. Detection does not
prove the client loaded the config: "Connected" means the `agentnave` entry is present in the
config file, while actual loading is shown by connection status. Connection receipts are matched
to config rows; legacy receipts without a row ID are accepted only when that supervisor has a
single row. Windows Store packages / common install directories and known Linux package paths
supplement desktop discovery; unrecognized installs can be verified in the host's native MCP
settings. WSL is an independent runtime and config environment and should be connected inside WSL.

After an update, host cards show "Restart pending" only when action is needed; UI-only updates
require no host restart. On every start, the App aligns the local service to the matching version
in a separate slot; hosts pick it up on MCP reconnect or in a new session. Connections still using
an older service prompt to reconnect immediately (reconnecting ends running tasks on that
connection), and a full host restart is needed only when required. Skill updates never prompt for
reload because agents read the latest file on use. Config changes prompt only connections that
were already running beforehand and clear automatically once reopened or reconnected. Legacy
relays that do not report their tool interface can be confirmed manually without overriding live
unsynced connections.

The login-shell probe runs a fixed allowlist print script with empty stdin and a 3-second timeout,
parsing only variable names and absolute paths (including proxy and `uv` mirror variables) without
executing user code; results are cached until the next **Refresh**. On failure or incomplete
output, the App does not auto-adopt and displays `root_unconfirmed`, allowing explicit connection
to the default root or a saved root. Service lookup, install, upgrade, and version checks share
cached effective `UV_TOOL_DIR` / `XDG_DATA_HOME` (GUI environment takes priority over shell).
Launcher bin directories check `UV_TOOL_BIN_DIR`, `XDG_BIN_HOME`, sibling `bin` of
`XDG_DATA_HOME`, then default, and pass both tool directories and detected proxy / `uv` mirror
variables explicitly to `uv`; update checks and downloads also honor detected proxies. The App
bundles a prebuilt wheel of the matching version and installs/upgrades the local service directly
from the local wheel (or the wheel extracted from a downloaded update archive), falling back to
`--offline` when an older service exists and online dependency resolution fails. First-run
installation waits until initial directory probing completes; post-restart auto-upgrade waits only
for the 3-second shell probe while full host refresh runs in the background. The App never edits
shell profiles, and `GET` endpoints never write files or run probes.

On startup, refresh, and post-install, the App adopts only existing entries: adding host identity
variables, stripping legacy self-exclusions from `AGENTNAVE_EXCLUDED_PROVIDERS`, and repairing a
missing unified launcher command once ready, while preserving original args, unrelated env vars,
enable flags, and tool filters. Antigravity, CodeBuddy, and Pi entries use each host's native
config to load dispatch entrypoints directly. T3 Code's Antigravity profile preloads
`recommend_seat`. On macOS and Linux, non-T3 Antigravity entries also set
`tools.wait.background: "always"` (preserving any existing user value). Intact but unadopted
entries show as connected with `has_host_env=false`. Bare commands resolve via the entry's own
`PATH` first; unresolved commands are marked `unknown` and left untouched. Newly detected hosts
require explicit connection; connecting adds the corresponding CLI as a worker
([ADR-0054](adr/0054-members-need-confirmation.md)), while other CLIs must be confirmed under
**Apps** before dispatch. Orphaned entries require explicit removal. Codex, Claude Code,
CodeBuddy, Grok, Antigravity (`agy`), Pi, and Hermes have been live-tested through App adoption
and `describe_provider`; WorkBuddy Desktop GUI has been live-tested with `list_members`; DeepSeek
Harness Desktop App has been live-tested with `list_members` and `start_agent` (all marked
tested). ZCode Desktop has been verified with a hand-written entry via `list_members` and remains
marked untested until App adoption is verified. WorkBuddy Desktop disables modified MCP entries
until you click **Trust** under its Custom Connectors › MCP Server Management; App notices mention
this. Live-testing does not guarantee compatibility with every model or host version.

All eleven hosts are edited in-place by the App without invoking host CLIs to write config files.
Adoption modifies only changed fields: JSON/JSONC preserves key order and indentation; TOML
preserves table position and key order while appending new keys at table end; Hermes appends env
keys at existing indentation; DeepSeek Harness inserts or removes only its own `- insert:` list
item. New entries use readable blocks matching existing indentation. Files are hashed on read,
edited in memory, staged, and re-verified before replacement (retrying up to three times on
concurrent changes, then reporting `conflict`). Backups are saved under the App data directory's
`backups/` folder, keeping the latest 30 config backups and 30 Skill backups separately. After
writing, files are re-parsed to verify unrelated semantics remain intact; rollback occurs only if
the file bytes still match what was written, otherwise external edits are preserved and `conflict`
is reported. A tiny race window still exists between pre-replace comparison and `rename`, so full
cross-app transactions are not guaranteed.

Symlinks in any ancestor of an MCP config path (except the home directory itself) or at the target
are rejected with `symlink_path` for manual handling. A Skill directory reached through a symlink
shows "Cannot install" without writing and does not affect MCP connection or removal. AgentNave
Skills are App-managed: any non-App copy (including symlinks) at the Skill path is moved whole
into `backups/` before replacement, and similarly moved away on host removal; an unknown directory
returns `manual`. Missing App Skills are installed automatically on connect, and startup/refresh
re-installs or updates App-managed Skills for hosts with existing user-level `agentnave` entries,
retrying failures on the next refresh. When the service is missing, "Install local service" reuses
the `uv` install path and reports progress via `/app/status` without starting provider sessions.

| Host ID | App write format | Default MCP config | Skill root | tested |
| --- | --- | --- | --- | --- |
| codex | Targeted TOML edit | `${CODEX_HOME:-~/.codex}/config.toml` | `skills` under config root | true |
| claude | Targeted JSON edit | `~/.claude.json` (or `.claude.json` in `CLAUDE_CONFIG_DIR`) | `${CLAUDE_CONFIG_DIR:-~/.claude}/skills` | true |
| codebuddy | Targeted JSON edit | `${CODEBUDDY_CONFIG_DIR:-~/.codebuddy}/.mcp.json` | `skills` under config root | true |
| workbuddy | Targeted JSON edit | `${WORKBUDDY_CONFIG_DIR:-~/.workbuddy}/mcp.json` | `skills` under config root | true |
| grok | Targeted TOML edit | `${GROK_HOME:-~/.grok}/config.toml` | `skills` under config root | true |
| antigravity | Targeted JSON edit | `~/.gemini/config/mcp_config.json` | `~/.gemini/config/skills` | true |
| pi | Targeted JSON edit | `${PI_CODING_AGENT_DIR:-~/.pi/agent}/mcp.json` | `skills` under config root | true |
| deepseek | YAML patch list item | `${DSH_HOME:-~/.dsh}/cordis.patch.yml` (`- insert:` with `id: agentnave` for `@deepseek-ai/dsh-mcp-client`) | `skills` under config root | true |
| hermes | Targeted YAML block edit | Active profile `config.yaml`, or `${HERMES_HOME:-~/.hermes}/config.yaml` when no profile is active | `skills` under active config root | true |
| opencode | Targeted JSON/JSONC edit | `${OPENCODE_CONFIG_DIR:-~/.config/opencode}/opencode.json` (or `opencode.jsonc`) | `skills` under config root | false |
| zcode | Targeted JSON/JSONC edit | `~/.zcode/cli/config.json`, `mcp.servers` | `~/.zcode/skills` | false |

`layers` reports user, override, and known project layers. Removing a host deletes all user-level
definitions, backing up each file and listing it in the receipt so removing a higher layer never
silently falls back to another user layer. Read-only project-layer checks cover only the App's
working directory and its ancestors; check other project directories manually. Multi-file edits
are not atomic as a group; on conflict, external changes are preserved and remaining layers can be
retried from the receipt.

Pi's `agentDir/skills` path has been verified from its package source; new Hermes entries set
`enabled: true` and omit tool filters to enable all tools, while adoption preserves existing
`include`/`exclude` (including `include: []`). DeepSeek Harness's home-level patch layer applies
to both the desktop App and every `dsh` profile (the App never touches
`profiles/desktop/cordis.patch.yml`); new and refreshed entries ensure `toolCallTimeoutMs: 360000`
(preserving longer values) so `dsh`'s default 60-second timeout does not cut off `wait`. The patch
file must be a YAML block list (removing the last item leaves `[]`, since an empty file prevents
`dsh` from starting); `dsh` hot-reloads this layer and swaps the MCP connection automatically.
Unrelated list items (including `!!js` expressions) are preserved verbatim; cases where `agentnave`
shares an `insert` block with other items, uses a different `name`, or sits in an indented / BOM /
`---` / flow-style `[{...}]` file are handed back for manual editing. Hermes flow-style MCP
mappings, anchors/aliases, and YAML directives are also refused for automatic edits. Always verify
actual MCP and Skill discovery using step 5.

When `wait_seconds` is omitted, `wait` blocks for up to 270 seconds (1500 seconds in interactive
Claude Code terminal sessions) and returns early on completion, blocker, prompt, or pending review;
this is not a total runtime limit for child tasks. `wait_seconds` accepts `0` and `270`;
interactive Claude Code terminal sessions also accept `1500` (25 minutes), while Claude Desktop
and VS Code keep 270 and other hosts reject `1500`. Stop passing legacy values `240` and `600`
after upgrading; consecutive waits use incrementing `seq` (`1, 2, 3...`), which differentiates calls
without guaranteeing every host suppresses duplicate-call warnings.

On connect and refresh of existing user-level AgentNave entries, the App raises tool timeouts to
the minimums below while preserving longer limits (and `-1` unlimited on Claude Code and
Antigravity). Only the `agentnave` server entry is modified; project configs and sibling servers
are untouched. Manual setups should apply the same fields and reconnect after upgrading:

| Host | Tool timeout on the AgentNave server entry |
| --- | --- |
| Codex (including Desktop and extra config dirs) | `tool_timeout_sec = 360` |
| Claude Code / Claude Desktop Code tab | `timeout: 1620000` (ms, 27 min) |
| Antigravity | `timeoutSeconds: 1620` (macOS/Linux non-T3 when `tools.wait.background` is not explicitly off; upgrades legacy default `360`, preserves `-1`, longer values, and explicit user values `> 360`; Windows, T3, and explicit background-off stay `360`) |
| Pi, Hermes | `timeout: 360` (seconds) |
| DeepSeek Harness | `toolCallTimeoutMs: 360000` |
| ZCode | `timeoutMs: 360000` |
| OpenCode | `timeout: 360000` (ms) |
| Grok | Keeps native 6000s default; raises shorter `tool_timeout_sec` and `tool_timeouts` for `wait`/`start_agent`/`run_round` to 360s |
| CodeBuddy | Keeps verified 1-hour native default; if a shorter `MCP_TOOL_TIMEOUT` is set, adjust it in the host process environment rather than the child server `env` |
| WorkBuddy | Uses the same 270s `wait` window; tool timeout field is unverified, so the App writes no guessed field |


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

Append to `${DSH_HOME:-~/.dsh}/cordis.patch.yml` (top-level YAML list; create it if missing):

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

The supervisor first calls `list_members()` to inspect available providers and a compact overview
of seats, review slots, and meeting rosters. Pass `seat=...` to expand all candidates of a single
seat, or `provider=...` (a single provider ID or `"all"`) to inspect registered models, defaults,
accounts, permissions, allowlists/cooldowns, and supported options. The App saves defaults to
`members.json` under the data root (`AGENTNAVE_DATA_DIR`, default `~/.agentnave`); the service
reads it on each call and fills omitted `model`/`effort`/`options` automatically (start receipts
return the effective `model`/`effort` directly, while `defaults_applied` appears only for
substantive changes such as auto-isolation, compatibility notices, or resumed effort/`fast`
inheritance). Explicit parameters take precedence, though out-of-scope values are rejected.
Unconfigured fields continue to inherit CLI native settings, with effort passed explicitly
according to the CLI's own setting; to request a completely native field, remove the App default
rather than merely omitting the call parameter.

When the config file is absent, default behavior is preserved without creating directories; when
corrupted, an explicit error is returned for repair in the App. There are 16 tools in total.
Existing `PATH` entries do not need to be rewritten, and legacy self-exclusions are removed by the
App automatically.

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

### Upgrading to v1.23.0

v1.23.0 unifies all eight built-in Skills under the `agn-*` English single-source prefix
(`agentnave-fleet` → `agn-swarm`, `agentnave-handover` → `agn-handoff`), renames the `handover`
MCP tool to `handoff`, removes `workspace_board`, adds `set_provider_cooldown`, adds built-in
OpenCode and generic custom ACP CLI support, introduces optional built-in extensions
(Specialists, General Memory, Batch Scoring, Voice), requires each specialist to have its own
fixed seat (`start_bot`'s `seat` parameter is removed), and unifies host rule blocks and L0 memory
headers in English (silently ignoring any legacy `rules_language` key). From v1.22.1, update in
the App or replace it, then reconnect each host's MCP so hosts refresh the updated tool list. The
App replaces its own legacy `agentnave-*` Skill copies automatically without overwriting copies
you wrote yourself; manual installs should reinstall from `@v1.23.0`, back up and move legacy
`agentnave-*` folders out of discovery, copy the full `agn-*` folders, and reconnect MCP. Existing
installs automatically keep extensions they already use enabled; assign a fixed seat under
**Settings → Specialists** to any specialist that previously had no bound CLI/model before
dispatching. All database and core schemas stay unchanged (`agentnave.db` v6, `mail.db` v1 with
the empty `workspace_facts` compatibility table kept, `worktrees.db` v1, `bots.json` v3,
`usage.db` v3, `dreams/general-state.json` v2). Before rolling back to v1.22.1, remove any
`opencode`/`acp` entries (including in `permissions.json` and `acp_profile`), disconnect the
OpenCode host, clear any specialist `fallbacks` and non-`claude`/`codex`/`antigravity` specialist
providers in `bots.json`, clear pinned meeting models (`meeting_pinned` → `meeting` in
`orchestration.json`), and turn off any Codex/Claude `fast` toggles on seats, review slots, or
specialists. See the [v1.23.0 release notes](releases/v1.23.0.md) for the full steps.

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

## Mainland China networks

The local service is a standalone Python runtime. First-time installation downloads dependencies
(`mcp`, etc.) from PyPI, which can fail where direct PyPI access is slow or blocked. The App
attempts installation in this order:

1. Direct `uv tool install` (using the system proxy, if configured).
2. On failure, `--offline` (succeeds when dependency wheels are already in `uv`'s cache, common
   during upgrades).
3. If still failing and no custom package index is set, retry once with the Tsinghua mirror
   (`UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`). If any `UV`/`PIP` index
   environment variable is already configured, the App keeps it and reports the failure without
   switching mirrors.

You can also set `UV_DEFAULT_INDEX` or `HTTPS_PROXY` before launching your host; both are
inherited. When dependency wheels are already cached by `uv`, upgrades can finish offline in step
2; missing caches or newly added dependencies still require network access.

The App's own auto-updater downloads from GitHub Releases, which typically requires a proxy or
mirror from mainland China.

### Automatic update sources

The App's auto-updater tries direct GitHub first; if direct access fails, it tries `ghfast.top`
and `gh-proxy.com` in order. When a mirror responds, the GitHub installer URL inside the manifest
is rewritten through the same mirror prefix so the download also bypasses GitHub. Only if all
sources fail does the update check report an error.

No configuration is required. Advanced usage: set `AGENTNAVE_UPDATE_ENDPOINT` to specify your own
manifest URL first in the fallback order; the manifest must follow the Tauri updater format and
its signature must match the `pubkey` in `tauri.conf.json`.
