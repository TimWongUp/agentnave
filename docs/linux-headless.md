# Headless Linux host setup guide (v1.23.0, bot as supervisor)

**English** | [中文](linux-headless.zh.md)

> Draft. Target audience: bots running on headless Linux without a desktop environment (such as Grok Bot) that can only connect to AgentNave via an **MCP stdio connector** and **shell**, with no tray App.
> This guide shows how to hand-write the config files normally managed by the tray App, noting the source of every field (for v1.23.0).

## 0. Mental model

- `agentnave-mcp` is a stdio MCP server (`pyproject.toml` → `agentnave-mcp = "agentnave.relay:main"`), launched on demand by the host (bot).
- The data root defaults to `~/.agentnave/` and can be changed via the `AGENTNAVE_DATA_DIR` environment variable (`src/agentnave/members.py` `data_root()`).
- The service **reads but never writes** App config files (`members.py` header: "never create or modify the data root"). A missing file means unconfigured (starting in `v1.23.0`, when `members.json` is absent, the service falls back to read-only `PATH` detection of installed built-in CLIs without creating config files or launching CLIs to verify sign-in; `list_members()` returns `providers`, `discovery`, and `login_verified: false`, and `list_members(provider=...)` marks detected CLIs with `login_verified: false`, allowing explicit `provider` tasks, explicit `members` meetings, and `handoff` to run directly). A corrupted file returns an error with `Repair it in the AgentNave App, or fix or remove <full file path>.` (with `<full file path>` replaced by the actual path) and never falls back silently—on Linux, fix the JSON manually; removing the file restores the unconfigured state, so confirm the impact first.
- **Important**: Dispatched CLI processes live under this MCP session. When the stdio client exits, running tasks become `cancelled` or `interrupted (server_restarted)`. Therefore `start_agent` and `wait` must run within the same connection (see §6.7 for Grok Bot).

## 1. Installation

### 1.1 AgentNave

```bash
uv tool install --force --python 3.12 "git+https://github.com/TimWongUp/agentnave.git@v1.23.0"
which agentnave-mcp      # usually ~/.local/bin/agentnave-mcp
```

Headless Linux installs have no automatic preflight check: finish in-flight tasks before upgrading, then reconnect MCP per §2.2. `v1.19.1` is the transition release that still keeps legacy bots, steward, and room entry points; starting in `v1.20.1`, room posting, steward, and sub-delegation are removed, legacy `bots.json` fields `team` and `steward_enabled` (and `lead_bot` in `bot-rooms.json`) are read only for compatibility, and `start_bot` keeps working—finish collecting sub-delegation results on `v1.19.1` before upgrading. When upgrading from `v1.19.0` or earlier, install `v1.19.1` first to wrap up; from earlier than `v1.19.0`, also read the `v1.19.0` release notes. Upgrading `bots.json` to v3 is handled by the tray app; on headless installs, v1 specialists can still be dispatched but do not write new experience. See [v1.23.0 release notes](releases/v1.23.0.md), [v1.22.1 release notes](releases/v1.22.1.md), [v1.21.0 release notes](releases/v1.21.0.md), [v1.20.3 release notes](releases/v1.20.3.md), and [v1.20.1 release notes](releases/v1.20.1.md).

Bundled Skills are installed with the package under `~/.local/share/uv/tools/agentnave/lib/python3.12/site-packages/agentnave/skills/` (`pyproject.toml` force-include section).

### 1.2 CLI prerequisites (install as needed, at least one)

| CLI | Install | Sign-in / notes |
|---|---|---|
| Pi | Follow Pi official docs | Models use `provider/model`, e.g., `opencode-go/deepseek-v4.1-flash`; Pi has no approval prompt (`members.py` `PERMISSION_TIERS` comment) |
| CodeBuddy | `npm i -g @tencent-ai/codebuddy-code` | First-time `codebuddy` sign-in uses WeChat QR scan, requiring someone to view the screen; credentials live in `~/.codebuddy`. Runs non-interactively via `-p/--print`; see `--model` in `codebuddy --help` for available models |
| DeepSeek Harness (dsh) | `npm i -g @deepseek-ai/dsh` | **Requires Node ≥ 22.19**. If system Node is too old, install a standalone copy in `~/.local/node` and symlink `node`/`npm`/`npx` into `~/.local/bin` (ahead in `PATH`). Write your key to `$DSH_HOME/.env` (default `~/.dsh/.env`): `DEEPSEEK_API_KEY=...`, `chmod 600`, **never echo it**. Check `agent-default-model` in `dsh --profile headless --dump-config` for the default model |
| Codex | `npm i -g @openai/codex` | `codex login` (ChatGPT account); see §8.2 |
| Antigravity | Official installer | Unavailable in some regions; see §8.3 |

If the global npm prefix is not writable: `npm config set prefix ~/.local`.

After installing each CLI, run it once directly in the shell to confirm it responds before wiring it into AgentNave.

## 2. Connect the bot as an MCP host

### 2.1 stdio connector

Add a stdio server in the bot's connector config:

```json
{
  "command": "/home/<user>/.local/bin/agentnave-mcp",
  "args": [],
  "env": {}
}
```

Optional environment variables (`src/agentnave/host.py` `detect_host()`, `mcp_runtime.py` `_read_excluded_providers()`):

- `AGENTNAVE_HOST`: Host name; only `codex|claude|codebuddy|workbuddy|grok|antigravity|pi|deepseek|hermes|zcode` are valid. A bot is none of these—**do not set it**; `list_members` reporting `"host_source":"unknown"` is expected (`grok` refers to Grok CLI, not Grok Bot).
- `AGENTNAVE_HOST_SESSION_ID`: Current chat's session ID, taking precedence over host native env vars. Must be injected per chat—never share one value across chats. When set, `manager_session_id` can be omitted from tool calls.
- `AGENTNAVE_HOST_APP`: App host-row identifier; leave unset when there is no App (see §3.4).
- `AGENTNAVE_EXCLUDED_PROVIDERS=codex,antigravity`: Disallows these CLIs in `task` mode as an alternative way to pause them; entries matching `AGENTNAVE_HOST` have no effect.
- `AGENTNAVE_DATA_DIR`: Overrides the data root.

### 2.2 Upgrading and reconnecting

Wait for tasks to finish and collect results before upgrading. When upgrading via the App, reconnect AgentNave MCP or open a new chat in the host for the new service to take effect. Without the App, an in-place `uv tool install --force` (§1.1) lets the relay hot-swap automatically when idle. When tool schemas change, the relay notifies the host to refresh regardless of protocol version. If the host still uses an old schema, reconnect and check with `list_members`; there is no need to routinely remove the connector.

**Upgrading from before 1.0: disconnect all old service connections using the same data directory, back up the entire data directory, then upgrade and reconnect.** The first time the new service opens the database (including read-only calls), it performs a one-way migration to v3 (adding `workspaces.origin`), deleting legacy identity records and their associated data and seat directories (records without a chat identity or whose chat identity does not start with `s-`); these records are not kept for display. If an old session still holds a lock, migration is blocked—disconnect old services and reconnect to retry. Do not keep old services connected during migration, and do not point old services at the migrated database afterward. Reconnecting ends any tasks still running on that connection.

**Upgrading from v1.12:** Disconnect all old service connections using the same data directory and back up the entire data directory before upgrading and reconnecting. The first time the new service opens a v2 database (including read-only calls), it likewise performs a one-way migration to v3, after which v1.12 and earlier services and Apps can no longer read or write it. To roll back to v1.12, disconnect all new service connections on that data directory and restore the pre-upgrade backup.

### 2.3 manager_session_id

`start_agent`, `run_round`, and workspace handoff release (`handoff(release=true)`) or claim (`handoff(workspace_id=...)`) require a chat identity: pass `manager_session_id` or provide it via the env var in §2.1. Calling `handoff()` with no arguments only lists claimable workspaces and does not need it. `wait` ignores `manager_session_id` when `ids` is passed; only when `ids` is omitted does it filter the current service's inbox. For unknown hosts, the service hint (`manager_identity.py` `session_id_hint`) is: read the native session ID from host context or shell first; **if the host provides none, generate a UUID and reuse it for the entire conversation**.

Bots typically cannot read a native session ID, so generate one once:

```bash
python3 -c "import uuid;print(uuid.uuid4())"   # generate once
```

Save one UUID per chat and reuse it on every call in that chat; never share across chats or regenerate per call, or inbox filtering, continuations, and handoffs will mismatch.

## 3. Hand-writing config without the App

> Starting in `v1.23.0`, if you only want a cold-start trial, you can skip writing `members.json`: the service performs read-only `PATH` detection of installed supported CLIs (no writes, no login checks), so dispatching with an explicit `provider` or opening a meeting with explicit `members` works immediately. When you want default models, allowlists, seats, or default meeting rosters, use the `agn-setup` Skill or follow this section.

All config files below live in the data root (default `~/.agentnave/`) with `version: 1`. If `AGENTNAVE_DATA_DIR` is set, pass the same directory to the connector. Create and back up the directory first:

```bash
mkdir -p "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
cp -a "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}" "$HOME/agentnave-backup-$(date +%m%d%H%M)"
```

### 3.1 members.json: members (`members.py` `MemberFile`/`CLIConfig`/`ModeCLI`/`MemberConfig`, strict schema—extra fields error)

```jsonc
{
  "version": 1,
  "clis": {                         // known models per CLI → MemberConfig
    "pi": {"models": {"opencode-go/deepseek-v4.1-flash": {"notes": "reviews, small edits, tests, reading code"}}},
    // Allowed MemberConfig fields: efforts[], effort, options{} (cannot contain model/effort), notes
    "codebuddy": {"models": {}},    // empty = use CLI's own default model
    "deepseek":  {"models": {}}
  },
  "modes": {                        // listing a mode acts as an allowlist: unlisted CLIs are rejected in that mode
    "task": {
      "pi": {"models": ["opencode-go/deepseek-v4.1-flash"], "default": "opencode-go/deepseek-v4.1-flash"},
      "codebuddy": {"models": []},  // [] = any model (list_members(provider=...) reports any_model)
      "deepseek":  {"models": []}
      // omitting codex / antigravity pauses them
    },
    "discussion": { /* same structure, used by run_round meetings */ }
  }
  // "defaults": {mode: {cli: model}} applies only to unrestricted modes omitted from modes
}
```

Validation rules (`MemberFile.references`): every model in `models`, `overrides`, and `default` must first be declared under `clis.<cli>.models`. `ProviderName` accepts only `antigravity|claude|codebuddy|codex|deepseek|grok|pi|zcode`.

`clis.<cli>.allowed_models` is optional and written by the desktop App: when present, it controls which models that CLI may use, superseding `modes.<mode>.<cli>.models`. `null` means unrestricted; a list must be non-empty, deduplicated, and contain only models declared in `models`.

### 3.2 Orchestration, seats, and decision model (ADR-0155)

Headless installs write the three files below in the data root. Reconfigure seats after upgrading; legacy `decision-seats.json` and seat fields inside `orchestration.json` are no longer read. To keep an old decision source, copy only `version` and the three `decision_*` fields into `decision-model.json`. Keys still live in `decision-keys.json`.

**orchestration.json** chooses the host preset: `off`, `meetings`, `split`, or `custom`. Legacy `parallel` and `decision` are treated as `split`. Meeting settings are optional. When a seat specifies only `provider` (and optional `account`), its model follows the `discussion` config in `members.json`; to pin a model, add `"pinned":{"model":"…","effort":"…"}` (`effort` optional), which is also allowed on fallbacks.

```json
{"version":1,"preset":"split","meeting":{"count":3,"seats":[{"provider":"codex"},null]}}
```

**seats.json** controls who picks seats. Default is `picker=boss` (named by seat ID). Switching to `decision` enables `seat="auto"` with `access`, in which case the service may send the task prompt to the selected decision provider. Both modes support named seats. When this file is missing, no seats are configured.

```json
{
  "version": 1,
  "picker": "boss",
  "random_candidates": false,
  "enabled_roles": ["explorer", "worker"],
  "seats": [
    {"id":"explorer-easy","kind":"explorer","role":"General exploration","description":"Search docs and code","access":"read","difficulty":"easy","provider":"pi","model":"opencode-go/deepseek-v4.1-flash"},
    {"id":"worker-hard","kind":"worker","role":"General execution","description":"Edit code and files","access":"write","difficulty":"hard","provider":"codebuddy","model":"deepseek-v4-pro"},
    {"id":"s-42","kind":"custom","role":"Rust","description":"Edit Rust code","access":"write","difficulty":"hard","provider":"codex","model":"gpt-6.3-astra"}
  ]
}
```

- Built-in group cards use `<kind>-<difficulty>` IDs such as `worker-easy`. Custom specialties (UI, writing, web research, etc.) use `kind=custom` with custom name, description, and read/write access; all tiers of the same card share `kind`, `role`, and `access`. Give custom seats unique IDs that avoid built-in group IDs, `auto`, image, and review names. Image cards use `kind=image`, `access=write`, and omit `difficulty`; multiple image cards are allowed with distinct names—the first uses ID `image-generator` and additional ones use random IDs (avoiding built-in group IDs, `auto`, and review names), dispatched by ID.
- `enabled_roles` accepts only `explorer` and `worker`; omitting it enables both. Legacy specialty kinds (such as `worker_frontend`) are rejected by newer builds: opening the new tray app converts them to `custom` cards automatically, while headless upgrades should change their `kind` to `custom`. `random_candidates` is off by default; when on, both picker modes and T3 pick randomly among available candidates in the same tier (image and review seats never randomize; see §3.3 for review order).
- Every seat (`ReviewSeat`) requires `provider` and a non-empty `model`, with optional `effort`. Seats cannot use "default model"—specify an actual CLI model ID.
- Seats accept up to 3 `fallbacks`, each with `provider`, `model`, and optional `effort`. When starting a new thread, if the primary candidate is unavailable the service tries fallbacks in order; explicit CLI/model calls, continuations, and post-launch failures do not fall back. Hard quota blocks cool down by the CLI's declared quota group, falling back to model or CLI cooldown if unmapped.

**decision-model.json** is shared by seat picking and batch scoring. It can be configured even when the supervisor picks seats manually. The example uses the default provider and model:

```json
{"version":1,"decision_provider":"gemini","decision_model":"gemini-decision-2"}
```

- Besides `version`, `decision-model.json` accepts only `decision_model`, `decision_provider` (`gemini` | `openai` | `typesafe` | `openrouter` | `custom` | `perplexity`, default `gemini`; removed `ollama` remains readable so seats still work, but every decision call fails with `config_error` prompting to pick another provider; other values are rejected as corrupt), and `decision_base_url` (allowed and required only for `custom`; allows only `https://` or `http://` on loopback `localhost`/`127.0.0.1`/`::1`, rejects userinfo/query/fragment, max 512 chars). `decision_model` is validated per provider: `gemini` defaults to `gemini-decision-2` (saved `gemini-decision-1` still reads), `openai` defaults to and only allows `gpt-6-luna`, `typesafe` defaults to `jev-1.16.0` (pinned; saved `jev-1.14.0` and `jev-latest` still read), `openrouter` defaults to `liquid/d1.3-ultra` (saved `liquid/d1.2-ultra` still reads), `perplexity` defaults to `pplx-decider-v1.3`, and `custom` requires a 1–200 char printable ASCII model name.
- `decision-keys.json` (`{"version": 1, "keys": {"<provider>": "<key>"}}`): required for `gemini`, `openai`, `typesafe`, `openrouter`, and `perplexity`; optional for `custom` (reads `keys.custom`, sending unauthenticated requests when absent; corrupted files still return `config_error`).
- **Do not write `apps` or `effective_apps` on headless hosts**: `enabled()` keys on `host.app_id or host.name`. A bot leaves both empty and falls back to `preset` when missing from `apps`, but if `effective_apps` is present in the file, any connection without an `app_id` is treated as disabled (ADR-0041).
- Role keys are only the general groups `explorer` and `worker`; specialties use `kind=custom` cards. Role descriptions live in `scope_zh` of `src/agentnave/orchestration_roles.json`, and `list_members.orchestration.scopes` lists scopes for enabled roles. `worker_code` and `worker_data` were removed and are rejected by the App.
- Each group may also define an optional `medium` tier (same structure as `easy`/`hard`), dispatched with `<prefix>-medium` (e.g., `worker-medium`, `explorer-medium`); groups without it reject `-medium`.
- Tiers without cards are unconfigured. When all candidates of a configured specialty are unavailable, the service falls back only to the same-difficulty general seat and returns `seat_fallback` (read-only custom cards fall back to explorer; writable ones fall back to worker). Disabled groups cannot be named.
- English rule templates and assembly order ship at the top level inside the Python package at `agentnave/orchestration_rules.json` (find its path with `"$(uv tool dir)/agentnave/bin/python" -c 'from pathlib import Path; import agentnave; print(Path(agentnave.__file__).with_name("orchestration_rules.json"))'`; role catalog data is in `orchestration_roles.json` alongside it). With the App, the App writes the assembled text per `order.<preset>` into each host's global rules file. Bot hosts skip that step: for non-meetings presets with `agn-manager` installed, default behavior without a rules block is defined in [`references/headless.md`](../skills/agn-manager/references/headless.md); the meetings-only preset installs `agn-meeting`, which has no headless reference file and requires writing rules manually as follows. To enable decision-model seat picking, supervisor-judged parallel writes, proactive meetings on disagreement, `lead_only` (supervisor delegates even single-block work), `boss_core` (supervisor keeps core design and mainline code), meetings-only (`meetings`, which sets `orchestration.enabled=false` for the service), or default `meeting` seats (`count` 2–6, optional `seats` up to `count` entries of `{"provider": ...}` or `null`, with models and effort filled from discussion member settings), confirm with the user and assemble the text from `sections`, `switches`, `meeting_defaults`, and `enabled_roles` according to `order.<preset>` in `orchestration_rules.json`, then place it in the bot's instructions entry. Bots follow the assembled instructions for toggles. Both the App and the service read `meeting` when choosing defaults. If `run_round` omits `members`, the service uses the configured seats. Legacy `preset: "parallel"` remains readable and behaves like `split`. In meetings-only mode, proactive supervisor meetings default to off after upgrade; to re-enable, set `"meetings_options": {"meetings": true}` in `orchestration.json` and include the corresponding text per `order.meetings` in the bot's instructions.
- Dispatching: `start_agent(tasks=[{"seat": "explorer-easy", "role": "specific duty", "prompt": ...}], cwd=...)` without `provider`, `access`, or `model`—the service fills them in (`explorer` sets `access=read` automatically).

### 3.3 review-slots.json: agn-review review slots (ADR-0140)

```json
{"version": 1,
 "local": {
   "review-main":   {"provider": "pi", "model": "opencode-go/deepseek-v4.1-flash"},
   "review-quick":  {"provider": "pi", "model": "opencode-go/deepseek-v4.1-flash"},
   "review-verify": {"provider": "codebuddy", "model": "<another model>",
                     "fallbacks": [{"provider": "pi", "model": "opencode-go/deepseek-v4.1-flash"}]}
 },
 "t3": {}}
```

- There are 3 slots: `review-main` (full diff primary review), `review-quick` (small local changes), and `review-verify` (independent verification, high-risk second opinion, and post-fix verification). Slot structure matches orchestration seats (`provider`, optional `account`, `model`, `effort`, up to 3 `fallbacks`). By default, review prefers a different model family from the author and takes the first available candidate in order without randomization.
- You may define only `review-main`: omitted `review-quick` and `review-verify` inherit `review-main` (`review-verify` starts an independent fresh thread when inheriting). If all candidates in a configured slot are unavailable, the service errors instead of falling back to another slot.
- If `review-main` is also omitted, `agn-review` automatically picks an available member from a different model family than the author and notes it in the review record.
- The `t3` section is only for T3 Code; leave it as an empty object on headless hosts.
- Legacy `review.json` (9 review roles) is no longer written. When `review-slots.json` does not exist, the service derives slots read-only from the legacy file: `correctness-reviewer` → `review-main`, `correctness-reviewer-easy` → `review-quick`, and the first configured of `adversarial-verifier` / `security-reviewer` / `architecture-reviewer` → `review-verify`. Once `review-slots.json` exists, it is authoritative and errors if corrupted.

Optional `review-settings.json` stores the two switches separately, e.g., `{"version":1,"auto_depth":true,"prefer_different_family":false}`. Enabling `auto_depth` lets the decision model pick review depth, disabling it lets the supervisor decide, and omitting it follows `picker` in `seats.json`. Disabling `prefer_different_family` strictly picks the first available candidate in configured order. A missing file treats both switches as omitted; a corrupted file errors. Check effective values via `list_members().review_settings`.

### 3.4 permissions.json: permission tiers (`members.py` `PermissionFile`/`PERMISSION_TIERS`)

```json
{"version": 1, "clis": {"pi": "auto", "codebuddy": "auto", "deepseek": "auto"}}
```

- Only `auto` and `full` exist; unlisted CLIs default to `full`. Write `auto` only when the user asks to set a CLI to auto.
- For CodeBuddy, DeepSeek, and ZCode, `auto` is equivalent to full access and `list_members` reports `full`. Claude, Grok, Codex, and Antigravity support a distinct `auto` tier. Antigravity uses native ACP `auto`, forwarding permission prompts and native questions to the supervisor. Pi has no permission tier.
- In `list_members(provider="all")`, the 7 tiered CLIs (`claude`, `grok`, `codex`, `codebuddy`, `deepseek`, `antigravity`, `zcode`) each include `permission` regardless of selected members; Pi omits the field.
- Passing any parameter in `PERMISSION_KEYS` overrides the tier, so bots should not append permission flags themselves.

### 3.5 Other optional files

- `settings.json`: `{"version":1,"max_running":12}`, maximum concurrent CLI runs (1–32, default 12); `history_retention_days` accepts `30`, `90`, `180`, or omitted/`null` for indefinite retention (`read_max_running`, `read_history_retention_days`); optional `account_concurrency` sets per-CLI single-account concurrency across server processes (`{"claude":2,"codex":null}`, 1–10 or `null` for unlimited, default 6 for unlisted CLIs via `read_account_concurrencies`).
- `cli-defaults.json`: CLI default and available models detected by the App; optional.

Codex can be dispatched directly in non-Git directories without extra config; 1.0 ignores legacy `cli-options.json`.

No restart is needed after config edits: dispatch settings are read on the next call, and history retention settings are read at startup or the next cleanup cycle.

## 4. Install bundled Skills

Install `agn-manager` (dispatch, meetings, continuations) and `agn-swarm` (user-requested Swarm mode) or `agn-meeting` (meetings only) according to your preset, plus `agn-setup` (fresh install, upgrade, migration repair, and config edits); `agn-review` (tiered review) is optional. Do not install `agn-manager` and `agn-meeting` together (ADR-0091); back up and move away the other when switching presets. The package also includes `agn-handoff` (for desktop App workspace handoffs), which is not needed on Linux. Copy them into the directory read by your bot's Skill repository—one folder per Skill containing `SKILL.md` (and `references/` where present):

```bash
SRC="$("$(uv tool dir)/agentnave/bin/python" -c 'import agentnave, pathlib; print(pathlib.Path(agentnave.__file__).resolve().parent / "skills")')"
DEST=<bot skills directory> # see §6.5 for Grok Bot
MAIN=agn-manager            # use agn-meeting for meetings-only preset
EXTRA="agn-review"          # leave empty to skip review
mkdir -p "$DEST"
BAK="$(mktemp -d "$HOME/agentnave-skill-backup-$(date +%Y%m%d)-XXXXXX")"   # fresh backup dir each run
SWARM=""
[ "$MAIN" = agn-manager ] && SWARM=agn-swarm
for s in "$MAIN" $SWARM agn-setup $EXTRA; do
  # Verify the new copy exists before moving the old one: older releases did not ship agn-setup
  [ -f "$SRC/$s/SKILL.md" ] || { echo "Skipping $s: not shipped in this release"; continue; }
  [ -d "$DEST/$s" ] && mv "$DEST/$s" "$BAK/"
  cp -a "$SRC/$s" "$DEST/$s"
done
# Skills were previously named agentnave-*: back up and remove legacy copies once replaced
for s in manager meeting fleet setup review; do
  now="$MAIN"; case $s in setup|review) now="agn-$s" ;; esac
  [ -d "$DEST/$now" ] && [ -d "$DEST/agentnave-$s" ] && mv "$DEST/agentnave-$s" "$BAK/"
done
# agn-manager and agn-meeting are mutually exclusive: back up and remove the other after installing
OTHER=agn-meeting; [ "$MAIN" = agn-meeting ] && OTHER=agn-manager
[ -d "$DEST/$MAIN" ] && [ -d "$DEST/$OTHER" ] && mv "$DEST/$OTHER" "$BAK/"
if [ "$MAIN" = agn-meeting ] && [ -d "$DEST/$MAIN" ] && [ -d "$DEST/agn-swarm" ]; then
  mv "$DEST/agn-swarm" "$BAK/"
fi
echo "Previous Skill backup: $BAK"
```

Re-copy the Skills after every AgentNave upgrade so Skill and service versions stay paired.

## 5. Self-check

### 5.1 list_members

Call `list_members` (with no arguments) and verify:

- `configured: true`, and `providers.task` / `providers.discussion` list the expected available CLIs (e.g., `pi`, `codebuddy`, `deepseek`)
- Under `split`, `orchestration.enabled: true`, enabled roles and seats appear, and `orchestration.scopes` lists their scopes; under `meetings`, `false`. Check `orchestration.picker` and `orchestration.custom_seats`
- `review` returns all three review slots and configured slots do not have `configured: false`; to inspect permissions or model details, call `list_members(provider="all")` and check `permission` and `models`
- All `*_error` fields and `provider_errors` are empty

### 5.2 Dispatch a small task

When `preset` is `off` or `meetings`, do not pass `seat`—replace `seat` below with `"provider": "<enabled CLI>"`.

```
start_agent(tasks=[{"prompt": "Reply: OK", "seat": "explorer-easy", "role": "self-check"}],
            cwd="/workspace", manager_session_id="<UUID for this chat>")
wait(ids=["<invocation_id>"], wait_seconds=270, include_output=true)
```

For this class of bot, pass `wait_seconds` as `0` or `270` (Claude Code interactive terminal sessions also support `1500`). Keep waiting until `status` is `succeeded`, `failed`, or `cancelled` and `all_finished: true`.

### 5.3 When the connector is broken: standalone stdio client

Use the `mcp` package inside AgentNave's own venv to run `start_agent` and `wait` **over the same connection**:

```python
# ~/.local/share/uv/tools/agentnave/bin/python check.py
import asyncio, json
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SID = "<UUID for this chat>"
txt = lambda r: "\n".join(getattr(c, "text", "") for c in r.content)


async def main():
    p = StdioServerParameters(command="/home/<user>/.local/bin/agentnave-mcp", args=[])
    async with stdio_client(p) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        print(txt(await s.call_tool("list_members", {})))
        st = json.loads(
            txt(
                await s.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {"prompt": "Reply: OK", "seat": "explorer-easy", "role": "self-check"}
                        ],
                        "cwd": "/tmp",
                        "manager_session_id": SID,
                    },
                )
            )
        )
        while True:
            w_ = json.loads(
                txt(
                    await s.call_tool(
                        "wait",
                        {
                            "ids": [st["invocation_id"]],
                            "wait_seconds": 270,
                            "include_output": True,
                        },
                    )
                )
            )
            if w_.get("all_finished"):
                print(w_)
                break


asyncio.run(main())
```

Reference output (verified locally on 2026-11-03): `provider: pi`, `defaults_applied` includes `explorer-easy seat` and `access (explorer-easy seat)`, `succeeded` after ~5 seconds with output `"OK"`.

## 6. Grok Bot integration

This section maps the general steps above onto Grok Bot. Items marked ⚠️ have not been individually verified yet.

### 6.1 Install location
Grok Bot's box is a Linux machine shared by all bots belonging to the same user, along with its files, tools, and sign-in state. Install AgentNave with `uv` per §1.1; the binary is `/home/box/.local/bin/agentnave-mcp`, and config under `~/.agentnave/` applies to all bots.

### 6.2 Add the connector
- In chat, ask the bot to add the connector with its `AddMcpServer` tool: set `name` to the connector name (e.g., `agentnave`), `command` to the full path `/home/box/.local/bin/agentnave-mcp`, no args, stdio transport. Do not pass bare `agentnave-mcp`, as `~/.local/bin` may not be on the host's `PATH`.
- After adding, the host displays it as `user-<name>`, e.g., `agentnave (server id: user-agentnave) · transport=stdio · tools=9`.
- `AddMcpServer` takes `name`, `command` (full path `/home/box/.local/bin/agentnave-mcp`), and optional `args` / `env`; the bot asks the user to confirm first. This command also runs across the user's other bots. New tools appear on the next message.
- Verified (2026-11-03 18:46 CST): `AddMcpServer(name="agentnave", command="/home/box/.local/bin/agentnave-mcp")` required no `args` or `env`, immediately showed connected with 9 tools and server ID `user-agentnave`, and was callable in the same turn.

### 6.3 Connector naming and upgrades
- Always name it `agentnave` without a version suffix. Upgrade and reconnect per §2.2; Grok Bot can reconnect via `RestartMcpServers` and verify tool refresh.
- If removal is truly needed, use the bot's `UninstallMcpServer` with `server_id` (the ID shown in `GetMcpServerStatus`, e.g., `user-agentnave`). Because this deletes the connector, the bot only runs it when the user explicitly types a removal request (clicking a button or replying "yes" does not count). This connector is not a plugin and does not use `UninstallPlugin`.

### 6.4 manager_session_id
- Grok Bot is not a valid `AGENTNAVE_HOST` value and has no native session ID env var. **Generate one UUID per bot chat and reuse it long-term**, stored in that bot's memory or Skill.
- `start_agent` returns a `Supervisor model unknown` warning (see §8.4). To silence it, also pass `manager_model`; it does not affect execution, and never repeat the call because of it.

### 6.5 Install Skills
Grok Bot's global Skill repository is `/home/box/agent-data/workflows/<name>/SKILL.md`, shared by all bots. Install from tag `v1.23.0`:

```bash
TAG=v1.23.0; DEST="$HOME/agent-data/workflows"; TMP=$(mktemp -d)
git clone -q --depth 1 --branch $TAG https://github.com/TimWongUp/agentnave.git "$TMP/an"
SRC="$TMP/an/skills"
MAIN=agn-manager            # use agn-meeting for meetings-only preset
EXTRA="agn-review"          # leave empty to skip review
mkdir -p "$DEST"
BAK="$(mktemp -d "$HOME/agentnave-skill-backup-$(date +%Y%m%d)-XXXXXX")"   # fresh backup dir each run
SWARM=""
[ "$MAIN" = agn-manager ] && SWARM=agn-swarm
for s in "$MAIN" $SWARM agn-setup $EXTRA; do
  # Verify the new copy exists before moving the old one: older releases did not ship agn-setup
  [ -f "$SRC/$s/SKILL.md" ] || { echo "Skipping $s: not shipped in this release"; continue; }
  [ -d "$DEST/$s" ] && mv "$DEST/$s" "$BAK/"
  cp -a "$SRC/$s" "$DEST/$s"
done
# Skills were previously named agentnave-*: back up and remove legacy copies once replaced
for s in manager meeting fleet setup review; do
  now="$MAIN"; case $s in setup|review) now="agn-$s" ;; esac
  [ -d "$DEST/$now" ] && [ -d "$DEST/agentnave-$s" ] && mv "$DEST/agentnave-$s" "$BAK/"
done
# agn-manager and agn-meeting are mutually exclusive: back up and remove the other after installing
OTHER=agn-meeting; [ "$MAIN" = agn-meeting ] && OTHER=agn-manager
[ -d "$DEST/$MAIN" ] && [ -d "$DEST/$OTHER" ] && mv "$DEST/$OTHER" "$BAK/"
if [ "$MAIN" = agn-meeting ] && [ -d "$DEST/$MAIN" ] && [ -d "$DEST/agn-swarm" ]; then
  mv "$DEST/agn-swarm" "$BAK/"
fi
echo "Previous Skill backup: $BAK"
rm -rf "$TMP"
```

(If you already have a local checkout, you can also run `git -C <repo> archive v1.23.0 skills/ | tar -x -C "$TMP"`, or copy directly from the `uv` install path in §4.)

### 6.6 Orchestration
For default split orchestration, no separate host rules are needed: write `seats.json` and `orchestration.json` per §3.2 (`preset: "split"`, without `apps` or `effective_apps`) and install `agn-manager` (§6.5). Without a rules block, the bot follows `agn-manager`'s [`references/headless.md`](../skills/agn-manager/references/headless.md) and picks seats from `list_members.orchestration`. To enable decision-model picking, meetings-only, supervisor-judged parallel writes, proactive meetings, `lead_only`, `boss_core`, or default meeting seats, confirm with the user and assemble the rules text per `orchestration_rules.json`'s `order` into the bot's instructions entry (§3.2).

### 6.7 Run start and wait over one connection
- Dispatched CLIs stay alive only for the lifetime of their MCP connection (§0, §8.6).
- Calling `start_agent` then `wait` via Grok Bot's connector within the same turn works in practice: verified across two consecutive connector calls (`start_agent` then `wait`), the task succeeded (~4.7 s), confirming the server process stays alive between calls. Persistence across separate user turns is untested; `cancelled` or `server_restarted` indicates the connection restarted.
- When the connector is broken (stale schema or call failure), fall back to the standalone client `/workspace/an-client/client.py`, which runs `list_members`, `start_agent`, and `wait` in one process:

```bash
PY="$HOME/.local/share/uv/tools/agentnave/bin/python"
$PY /workspace/an-client/client.py list   # inspect members only
$PY /workspace/an-client/client.py run    # dispatch explorer-easy and wait until terminal state
```

### 6.8 Optional: Auto-review allow rules
Some Grok Bot shell and MCP calls go through Auto-review. With this guide's setup, permission tiers are applied by the service from `permissions.json` so the bot does not pass dangerous permission flags. If you genuinely need to pass flags like `dangerously_bypass_approvals_and_sandbox` explicitly and get blocked, you can save an allow rule in settings (Settings → General → `auto-review-rules`). ⚠️ Exact rule syntax is unverified. Keep the rule scope as narrow as possible, allowing only `agentnave-mcp` calls.

## 7. Service settings on Grok Bot (replacing App settings)

Every option in the tray App's settings pages maps to editing files under `~/.agentnave/` on Linux. Dispatch settings are read on the relevant tool call and usually require no restart or reconnect; exceptions such as history cleanup are noted below.

### 7.0 General workflow

```bash
mkdir -p "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
cd "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
cp -a members.json members.json.bak.$(date +%m%d%H%M)      # 1) back up the file first
python3 - <<'PY'                                             # 2) edit with python (or jq)
import json

p = "members.json"
d = json.load(open(p))
# ... modify d ...
json.dump(d, open(p + ".tmp", "w"), ensure_ascii=False, indent=2)
PY
mv members.json.tmp members.json                             # 3) atomic replace
```

Then call `list_members` to verify: `configured`, all `*_error` fields empty, and contents as expected. If a file is malformed, the service errors directly without silently falling back (`_read_app_file`); simply `mv` the backup back in place.

### 7.1 Settings reference table

| App setting (page) | File / key | Source | Verification | Restart / reconnect |
|---|---|---|---|---|
| Workers, per-mode allowlists, default models | `members.json`: `clis.<cli>.models`, `modes.{task,discussion}.<cli>.{models,default,overrides}`, `defaults` | `members.py` `MemberFile`; `apps/tray/src/members.rs` | `list_members().providers`, `restricted`, and `list_members(provider=...)` | No |
| Per-model default effort and options | `members.json`: `clis.<cli>.models.<m>.{efforts,effort,options,notes}` | `MemberConfig` (`options` cannot hold `model`/`effort`) | `options`/`effort` in `list_members(provider=...)` `members` (or `provider="all"` `models`) | No |
| Per-CLI permission tier | `permissions.json`: `clis.<cli>` = `auto`/`full` | `PermissionFile`, `PERMISSION_TIERS` | `permission` in `list_members(provider="all")` / `list_members(provider=...)` (CLIs whose `auto` is full access report `full`) | No |
| Orchestration preset (off / meetings / split / custom) | `orchestration.json`: `preset` (legacy `parallel` still reads as `split`), `custom` (custom text), `split_options` (`parallel_writes` and `meetings` switches, both default off), `meetings_options.meetings` (proactive supervisor meetings in meetings-only mode, default off), `lead_only` (default off; delegates even single-block work), `boss_core` (default off; keeps core design and mainline code with supervisor, mutually exclusive with `lead_only`), `meeting` (default count and seats), `apps`/`effective_apps` | `OrchestrationFile`; `orchestration_rules.json`; `members.rs` `validate_orchestration`; ADR-0041/0073/0083/0122/0133 | `list_members.orchestration.enabled` (`false` for `off` and `meetings`) | No; **do not write `apps` or `effective_apps`** (§3.2); the service reads `meeting` defaults. For switches and `meetings` text, headless hosts write instructions per `orchestration_rules.json` and `references/headless.md` (§3.2) |
| Seats and seat picker | `seats.json`, `decision-model.json`, `decision-keys.json` (§3.2) | `SeatsFile`, `DecisionModelFile` | `list_members.orchestration` | No |
| Review slots (Review settings) | `review-slots.json`: three slots under `local` (§3.3) | `review_seats.json` (slot defs); ADR-0140 | `list_members.review` / `review_error` | No |
| Review switches | `review-settings.json` (§3.3) | ADR-0172 | `list_members.review_settings` | No |
| Review gate (enabling `agn-review`) | **No service config file**. The App toggles this Skill per host (`ui/skills.js`, `/app/hosts/skill`); on a bot, install or remove the Skill folder (§6.5) | `apps/tray/src/hosts.rs` | Check the bot's Skill list | Effective next time the bot reads Skills |
| Max concurrent runs (default 12) | `settings.json`: `max_running`, 1–32 | `settings.rs`; `members.py` `read_max_running`; read before each launch in `conversations.py` | Returns `CapacityError` when exceeded; invalid `version`, `max_running`, or `account_concurrency` raises `SettingsFileError` with file path. Not shown in `list_members` | No |
| Per-account concurrency limit (default 6 per CLI) | `settings.json`: `account_concurrency`, `<cli>` = 1–10 or `null` (unlimited) | `settings.rs`; `members.py` `read_account_concurrencies`; `account_limits.py` (counted across server processes per account) | New-thread seats and `auto` fall back to next candidate; named calls, continuations, and meetings return `AccountCapacityError` | No |
| Automatic history retention | `settings.json`: `history_retention_days`, `null`/30/90/180 | `settings.rs`; `retention.py` (runs once at startup, then every 24 hours) | Invalid `version`, `max_running`, or `account_concurrency` blocks dispatch and disables cleanup; invalid retention days alone disables cleanup with a warning while dispatch still works | Effective at next cleanup cycle (up to 24 h); restart service for immediate effect |
| Manual delete or rename of conversations | No config file. The App edits `agentnave.db` directly while holding the conversation lock (`manage.rs`, ADR-0012/0026) | — | — | ⚠️ Manual DB edits not recommended |
| CLI default model detection | `cli-defaults.json` (written by App after probing; optional) | `detect.rs` `NATIVE_FILE`; `members.py` `cli_default_model` | `model`/`effort` in start receipt | No |
| Supervisor global rules file | With App, written per `orchestration_rules.json` into host rules files; headless hosts default to `agn-manager`'s `references/headless.md`, and other presets write instructions per `orchestration_rules.json` (§3.2, §6.6) | `orchestration_rules.json` | — | — |
| Host wiring (MCP config, Skill toggles) | App edits each host's own config files (`hosts.rs`); on a bot, use §6.2 and §6.5 | — | — | Re-add connector |
| Language, appearance, model name display (short/full), avatars, notifications, voice, launch at login | App-only: `preferences.json` and `avatars.json` in the App config dir (`preferences.rs`, `avatars.rs`, `ui/*-settings.js`), **never read by the service** | — | — | No effect in headless environments |
| Version and updates | Built-in App updater (`update.rs`); on a bot, use `uv tool install --force` (§1.1) | — | `list_members` succeeds | App install requires reconnect; in-place `uv` hot-swaps when idle; pre-1.0 upgrades disconnect old servers first (§2.2) |

⚠️ Unverified: the mapping between App UI items and the table above was compiled from `ui/*.js` header comments and `settings.html` headings rather than clicking every control; Rust/Python validators are authoritative.

### 7.2 Examples

Change max concurrent runs to 4:
```bash
mkdir -p "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
cd "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"; [ -f settings.json ] && cp -a settings.json settings.json.bak.$(date +%m%d%H%M)
jq -n --argjson old "$(cat settings.json 2>/dev/null || echo '{}')" '$old + {version:1, max_running:4}' > settings.json.tmp && mv settings.json.tmp settings.json
```

Replace the `worker-hard` seat:
```bash
mkdir -p "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
cd "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}" || exit 1
cp -a seats.json seats.json.bak.$(date +%m%d%H%M)
jq -e 'if any(.seats[]; .id == "worker-hard") then (.seats[] | select(.id == "worker-hard")) |= (del(.account,.effort) + {"provider":"pi","model":"opencode-go/deepseek-v4.1-flash"}) else error("worker-hard not configured") end' seats.json > s.tmp && mv s.tmp seats.json
```

Pause a CLI (remove it from allowlists):
```bash
mkdir -p "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
cd "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"; cp -a members.json members.json.bak.$(date +%m%d%H%M)
jq 'del(.modes.task.codebuddy, .modes.discussion.codebuddy)' members.json > m.tmp && mv m.tmp members.json
```

Call `list_members` after every change to verify.

### 7.3 Ask the user before changing

- **Permission tiers** (`permissions.json`, especially switching to `full`), or adding any permission flags to tool arguments: always require explicit user consent.
- **Enabling or re-enabling a CLI** (adding back to `modes`, or removing from `AGENTNAVE_EXCLUDED_PROVIDERS`): ask first. Do not re-enable CLIs the user paused (currently Codex and Antigravity) until the user asks.
- Enabling orchestration (changing `preset` from `off` to another mode) authorizes the bot to dispatch proactively—ask first.
- Changing history retention days deletes old records—ask first.
- Minor edits within an already-approved task (such as swapping a seat model or adjusting concurrency limits) can be applied directly and reported back.

## Uninstall

After finishing all AgentNave tasks, remove the `agentnave` entry from each host's user-level MCP configuration, remove AgentNave Skills installed via your deployment manager, and strip the `<!-- AGENTNAVE:START -->` … `<!-- AGENTNAVE:END -->` block from host rules files. Check `~/.gemini/config/hooks.json` and remove only the `agentnave-interactive` key, keeping other keys intact (delete the file only if it becomes an empty object).

Once no host uses the service, run `uv tool uninstall agentnave`. Task and meeting records in `~/.agentnave` (or `AGENTNAVE_DATA_DIR`), project configs, workspace trust markers, and per-repo `.agentnave-worktrees` are preserved by default.

## 8. Common errors

### 8.1 Stale connector schema
Confirm the upgrade path and reconnect the host per §2.2, then verify with `list_members`. See §6.3 for Grok Bot, or use the standalone client in §5.3 if the connector is temporarily unavailable.

### 8.2 Codex: `workspace routing discovery failed`
After signing in with a ChatGPT account, Codex queries the backend for the account's workspace; this request failed transiently and local config is fine. Retry after a moment, or re-run `codex login` if it persists.

### 8.3 Antigravity: `User location is not supported`
The machine's egress IP region is not supported; AgentNave config cannot work around this. Omit `antigravity` from `modes` in `members.json` or set `AGENTNAVE_EXCLUDED_PROVIDERS=antigravity`.

### 8.4 `Supervisor model unknown` warning
`start_agent` returns `warnings: ["Supervisor model unknown: ..."]` (`manager_identity.py` `model_warnings`) because the service cannot infer the supervisor's model from session logs. Bot hosts **see this warning even with a fixed `manager_session_id`** (verified). It is informational only and the task runs normally; pass `manager_model="<bot name>"` to silence it. **Do not repeat the call because of this warning**—the warning itself states "Do not repeat this call".

### 8.5 OpenAI cyber-risk filter
Codex returns `provider_error` for cyber-risk blocks when task content (such as reproducing a vulnerability or writing exploit code) triggers OpenAI's safety filter; this is unrelated to AgentNave. Do not rewrite prompts to bypass the filter—hand the task to another CLI (such as Pi) or handle it directly in the bot.

### 8.6 Task `cancelled`, or `server_restarted; previous invocation cannot resume`
The stdio connection that launched the task exited. Keep `start_agent` and `wait` on the same connection (§0, §5.3).

### 8.7 `... is not allowed in task; allowed members: ...`
That CLI is not in the `modes.task` allowlist in `members.json`. If you intentionally paused it, this error is expected.
