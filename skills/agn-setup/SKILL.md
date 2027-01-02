---
name: agn-setup
description: Setup, configuration, upgrade migration, and troubleshooting guide for headless Linux AgentNave hosts (no tray App; agent as Supervisor over MCP stdio + shell) — fresh setup, post-upgrade migration and reconnect checks, rebuild/migration repair, or editing config (enable/pause CLIs, default model, reasoning effort, model allowlist/all models, orchestration preset, seats, decision model, review slots, Skill switching) (配置/安装/初始化/升级迁移/排障修复/配置规则). Always summarize existing settings in plain language first and change only requested items. Do not trigger for ordinary dispatch, meetings, or code review.
---

# AgentNave Headless Host Setup & Repair

Reply to the user in the user's language (unless they ask otherwise).

This Skill is for a Supervisor running on a headless Linux host to handle fresh setup, upgrade checks, post-rebuild/migration repair, and configuration edits. All JSON field definitions, validation rules, troubleshooting details, and upgrade migrations follow [docs/linux-headless.md](https://github.com/TimWongUp/agentnave/blob/main/docs/linux-headless.md) (replace `main` in the URL with the installed version tag, e.g. `v1.22.1`, shown by `uv tool list`); this file defines the interactive workflow and safety boundaries without duplicating schema specs. All `§` references below refer to `docs/linux-headless.md`.

## Core Rules

- **Inspect current state before asking**: Read existing configs in the data root (`${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}`) and verify via `list_members` (if the connector is unavailable, use a standalone stdio client per §5.3). When configs already exist, summarize in plain language what is enabled and what is paused, then ask ONLY about what the user wants to change—NEVER overwrite old files from scratch. Mark previously paused tools as paused and NEVER modify them unless the user explicitly asks to re-enable them.
- **Host-agnostic, beginner-friendly UX**: Use native interactive cards (single-select, multi-select, custom input) if the host supports them; otherwise use numbered options. **Ask one thing at a time**, marking whether each option is recommended with a brief reason. Phrase all user-facing questions, option labels, and role descriptions in everyday language localized to the user's language explaining what the setting actually does—NEVER use internal identifiers (`explorer-easy`, `review-verify`, `orchestration preset`, `picker`, `any_model`, `list_members`) as primary labels (at most mention them lightly in parentheses when helpful). For authorization-related questions (enabling automatic delegation, re-enabling paused tools, changing permissions, changing history retention days), state the consequences right in the question.
- **Options MUST come from local probing**: Prepend `export PATH="$HOME/.local/bin:$PATH"` before detection commands so non-login headless shells do not miss local installs. List ONLY tools installed on this machine, and query each CLI's own command for actual available models, defaults, and reasoning efforts. Without `members.json`, `list_members` shows read-only `PATH` probe results (`configured: false`, `login_verified: false`), which neither confirms configuration nor verifies login or models—NEVER treat that as configured or as a model allowlist. NEVER copy another machine's setup or list uninstalled tools; if the user explicitly asks for an uninstalled tool, guide installation per §1.2.
- **User MUST decide—NEVER decide on their behalf**: Which CLIs to enable, each CLI's model scope (specific list vs. "enable all models for this CLI"), default model, default reasoning effort, collaboration/orchestration preset, who picks seats, research and execution seats, and whether to enable code review plus all three review slots MUST all be decided by the user. NEVER choose for them, skip questions, or pre-select "enable all models".
- **Use defaults for the rest; NEVER write `permissions.json`**: Keep defaults for max concurrency, history retention days, and per-account concurrency, mentioning them in one sentence during pre-write confirmation and final summary. Do NOT create or edit `permissions.json` and do NOT write an explicit `permissions` field—when absent, the service defaults to `full` (§3.4). If `permissions.json` already exists on disk, preserve it verbatim and report each tool's actual `permission` from `list_members(provider="all")`. Modify a CLI's permission ONLY if the user explicitly asks and confirms the consequences (§3.4 / §7.3).
- **Concise pre-write confirmation, backup, atomic write, post-write check**: Before writing, send a brief plain-language summary of what will change (do NOT dump filenames, JSON keys, `.tmp` atomic-write details, or `apps`/`effective_apps` unless the user asks), and state permissions clearly ("**Permissions stay on default `full`**" if uncustomized, or "**Permissions stay unchanged**" with the current list if customized). Only after user confirmation: back up first, write via `.tmp` and atomic rename, then verify immediately.
- **NEVER echo secrets**: When checking `decision-keys.json` or `$DSH_HOME/.env`, report ONLY whether the file exists and which key names are present—NEVER print values.

## Identify Scenario & Current State

Determine which scenario applies from local state before proceeding:

- **Fresh install**: Data root is empty or has no `members.json` → start from **Check Installation & Connection** and run the full workflow.
- **Upgrade**: Installed with existing configs, just upgraded or version-mismatched → remind the user to finish in-flight tasks per §2.2, back up the whole data root, confirm any one-way DB migrations (e.g. pre-1.0 or v1.12 upgrades migrate `agentnave.db`), reconnect MCP after upgrade, copy matching-version Skills (including this Skill), then diff and configure any newly added options the user wants.
- **Post-rebuild or migration repair**: Verify `agentnave-mcp` path and version, host connector status, `AGENTNAVE_DATA_DIR`, config corruption (`*_error` fields), CLI presence and login, and Skill directory completeness/version match; repair ONLY what is missing or broken.
- **Edit config**: Summarize current settings in plain language, list editable areas, and ask/edit incrementally ONLY for what the user selects.

Inspect installation and existing configs (read-only, never prints secret values):

```bash
export PATH="$HOME/.local/bin:$PATH"
which agentnave-mcp; uv tool list | grep agentnave
ROOT="${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
ls -la "$ROOT" 2>/dev/null || echo "Data directory does not exist yet: $ROOT"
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
        keys = "corrupted file, contents omitted"
    print(f"=== decision-keys.json (keys only) === {keys}")
PY
```

Then call `list_members()` (supplementing with `list_members(provider="all")` or `list_members(seat=...)` as needed) and report current state to the user in plain language: enabled vs. paused tools, each tool's default model and reasoning effort (or all-models mode), current collaboration mode and seat picker, research/execution seats, code review slots, permissions ("default `full`" if uncustomized), and any errors.

## Check Installation & Connection

Confirm `agentnave-mcp` is executable and at the expected version; if not, install or upgrade per §1.1 while obeying §2.2 pre-upgrade checks.

Host-side connection:
- If an `agentnave` stdio connector already exists and is `connected`, do NOT recreate or routinely delete it; if just upgraded or tools mismatch, reconnect first and re-check `list_members`.
- If not connected, add a stdio connector whose command is the full absolute path to `agentnave-mcp` (e.g. `/home/<user>/.local/bin/agentnave-mcp`) with empty `args`. See §2.1 and §6.2 for Grok Bot and other hosts.
- Handle `manager_session_id` per §2.3: prefer the host's native session ID; otherwise generate one UUID per chat and reuse it for that chat—NEVER share across chats and NEVER hardcode a fixed chat ID in shared MCP config.

## Detect Local CLIs & Select Members

Check only which CLIs are installed locally (do NOT trigger login in this step):

```bash
export PATH="$HOME/.local/bin:$PATH"
for c in pi codebuddy dsh codex agy claude grok zcode; do
  printf "%-10s " "$c"
  command -v "$c" || echo "not installed"
done
```

Map command names that differ from AgentNave internal member names: `dsh` → `deepseek`, `agy` → `antigravity`. Config files and `list_members` ALWAYS use internal member names (§3.1).

Ask the user which tools to enable in a dedicated card or numbered list (when editing config, ask only which to add or pause):
- List ONLY detected installed tools using recognizable names (command name in parentheses if helpful).
- Mark previously paused tools as paused and do NOT pre-select them; change only if the user explicitly asks to re-enable.
- Do NOT include uninstalled tools; if the user names one, guide installation per §1.2 (e.g. `dsh` requires Node ≥ 22.19).

## Login Check & Safe Credential Collection

Verify login one CLI at a time ONLY for CLIs being enabled in this run. Prepend `export PATH="$HOME/.local/bin:$PATH"` and run a minimal non-interactive check:
- `pi -p "Reply: OK"`
- `codebuddy -p "Reply: OK"`
- `dsh --profile headless --json "Reply: OK"`
- `codex exec "Reply: OK"`
- `claude`, `grok`, `agy`: run the same prompt with each CLI's `-p` non-interactive mode (§1.2)
- `zcode`: invoked by the service via its `app-server` rather than a one-shot CLI call; verify login via ZCode's own flow, then verify with a minimal dispatch after setup

Skip login prompts if the CLI replies normally. If not logged in, ask whether to log in now or skip this CLI for now (if skipped, omit it from the enabled list).

Login uses ONLY two paths: handing the desktop/terminal to the user for QR/web login (e.g. WeChat QR, `codex login`), or running the CLI's built-in login command. Obey these security rules in all cases:

- **NEVER collect long-lived credentials in chat**: NEVER ask the user to paste passwords, API keys, refresh tokens, or other persistent credentials into chat. Collect API keys ONLY through the host's secure secret form or masked input, write to the target file (e.g. `$DSH_HOME/.env` or `decision-keys.json`), immediately `chmod 600`, and NEVER echo them.
- **When a headless flow requires returning an auth code (e.g. `--no-browser`)**:
  1. Prefer handing the desktop/browser to the user, or collecting the code via the host's secure form / masked input.
  2. Without a secure form, guide the user to submit it via a local one-time restricted channel or a private temp file created under `umask 077` with mode `600`, read by the login command over stdin or redirection, and **`rm -f` immediately after**. NEVER pass auth codes on the command line (avoids shell history and process lists).
  3. Only as a last resort, if a **single-use, short-lived OAuth auth code** must be sent in chat, warn the user it expires on use and can be revoked if needed; **NEVER repeat or quote the code, NEVER log it or include it in transcripts, command echoes, or summaries**, pass it only via stdin or a restricted temp file, and clean up immediately.
- **Accidental exposure**: If the user accidentally pastes a long-lived token, password, or API key into chat, stop using it immediately, advise them to rotate/revoke it right away, and NEVER repeat or save it.

Re-run the minimal reply check after login succeeds.

## Ask Required User Decisions One by One

Ask one thing at a time via native cards (if supported) or numbered options. When editing config, ask ONLY about items the user chose to change.

### Models per Tool (written to `members.json`)

Query each tool's actual available models and default locally (with `export PATH="$HOME/.local/bin:$PATH"`):
- `pi --list-models`
- `codebuddy --help` (check the `--model` line)
- `dsh --profile headless --dump-config` (check `agent-default-model`)
- `agy models`
- Other CLIs: use their own model-list command or UI; if unavailable, ask the user for model IDs—NEVER guess

For each tool being enabled or modified, **always ask in two fixed steps** (do NOT add a separate extra question for "allow all models"):

1. **Step 1: Multi-select which models to enable**
   - Include an option right inside this tool's model card (localized to the user's language): **"Enable all models for this tool (new models work automatically)"** (maps to `modes.<mode>.<cli>.models: []`; NEVER pre-select). If the user only wants the tool's built-in default, also offer **"Use tool's built-in default only"** (maps to `clis.<cli>.models: {}`).
   - **Group reasoning-effort variants**: If a tool encodes effort into model IDs (e.g. `agy`'s `gemini-helium-low` / `gemini-helium-medium` / `gemini-helium-high` / `gemini-helium-xhigh`), show **one option per distinct model** (e.g. `gemini-helium`); selecting it enables all locally detected effort variants. **NEVER** merge distinct models into one option (e.g. `glm-5.3` and `glm-5.3-flash` are distinct models and MUST be listed separately).
   - **More than 6 models**: Print the full locally detected model ID list in plain text above the card and allow custom input so the card stays readable.
2. **Step 2: Pick default model** (and default reasoning effort if applicable)
   - Single-select one default from Step 1's selected models, marking the tool's own default as recommended.
   - **Automatically skip** this step if Step 1 selected only 1 model (or "Use tool's built-in default only").
   - If Step 1 selected "Enable all models", let the user pick a default from the locally detected models (or keep the tool's built-in default).
   - If the default model supports multiple locally detected reasoning efforts (either as a separate effort field or encoded in model IDs), ask once for the default effort (list only detected efforts, marking tool default as recommended); skip if only one or keeping tool default.

Agent write-validation reminders:
- Every concrete model referenced in `modes`, `overrides`, or `default` inside `members.json` MUST first be declared in `clis.<cli>.models` (§3.1).
- If an existing config contains `clis.<cli>.allowed_models` (written by the desktop App), the service reads ONLY that field and ignores `modes.<mode>.<cli>.models`: set it to `null` for "all models" or to the same list for specific models (§3.1). Do not add it if absent.
- Confirm whether ordinary task dispatch and meetings (`task` / `discussion`) share the same tools and models; edit existing files incrementally.

### Collaboration Mode & Seat Assignments (`orchestration.json` / `seats.json` / `decision-model.json`)

Ask each question below in a **separate card/turn—NEVER bundle research and execution seats into one combined option**:

1. **Collaboration mode** (`preset` in `orchestration.json`), explained in plain language:
   - **Off (`off`)**: Ask you which assistant to use before every delegation.
   - **Meetings only (`meetings`)**: Only hold multi-assistant discussions; no private task delegation (installs the mutually exclusive `agn-meeting` Skill and requires adding the matching rules text from `orchestration_rules.json` into the agent's instruction entry point; see §3.2).
   - **Split work (`split`, recommended)**: Within tasks you confirm, delegate directly to the configured seats below; parallel code edits and proactive meetings still ask you first.
   - **Custom rules (`custom`)**: Use your own collaboration rules text.
   - *Agent note*: Legacy configs may contain `parallel` or `decision`, which the service reads for backward compatibility as equivalent to `split`. **NEVER** offer them as separate choices; if present in an existing config, explain in plain language that they are legacy names behaving like Split work.

After choosing **Split work** or **Custom rules**, continue asking separately (**NEVER write `apps` or `effective_apps`**; see §3.2):

2. **Who picks the seat** (`picker` in `seats.json`):
   - **Supervisor picks by seat (`boss`, recommended default)**: Dispatch directly using the seats configured below—simple and predictable.
   - **Decision model picks automatically (`decision`)**: A dedicated decision model chooses the best seat before each dispatch. State consequences clearly: task briefs may be sent to the selected decision provider, and extra endpoint/key config is required (`decision-model.json` and `decision-keys.json`).
3. **Research seats** (read-only: looking up info, reading code, diagnosing causes; maps to `explorer-easy` / `explorer-medium` / `explorer-hard`):
   - Confirm by easy / medium / hard (`medium` optional, omit if unneeded) in plain language: easy = quick lookups/file searches; medium = reading a subsystem/tracing logic; hard = complex debugging/deep analysis.
4. **Execution seats** (edits files: coding, bug fixes, docs, data processing; maps to `worker-easy` / `worker-medium` / `worker-hard`):
   - Ask independently from research seats by easy / medium / hard (`medium` optional): easy = small tweaks/docs; medium = routine features and bug fixes; hard = complex refactors/tricky changes.
   - Agent constraint: Seat choices MUST come from enabled CLIs with locally verified concrete model IDs (seats MUST specify a concrete model ID, never "default model"; see §3.2). Do not offer multi-CLI setups if only one CLI is enabled. Ask about custom/image seats (`custom` / `image`), `fallbacks`, or `random_candidates` only if the user needs them.
5. **Rules block toggles (optional)**: ONLY when the user requests decision-model picking, Supervisor-decided parallel writes, proactive meetings, Supervisor-orchestrates-only (`lead_only`), Write the core (`boss_core`), or default meeting seats: for generated presets (`meetings`, `split`, or `split` + `picker="decision"`), assemble the rules text from `orchestration_rules.json` using `order.meetings`, `order.split`, or `order.decision` respectively (Chinese is at top level and English overrides live under the top-level `en` object, matching `rules_language` in `settings.json`—or matching the user's language when `rules_language` is absent, which is typical on headless Linux) and place it in the agent's instruction entry point (§3.2). For `preset="custom"`, keep the user's own hand-written rules text and apply ONLY confirmed targeted edits—NEVER overwrite from a nonexistent `order.custom`. Under default Split work without a rules block, the agent follows `references/headless.md` in `agn-manager`.

During upgrades, if an old `orchestration.json` still contains seat fields or a legacy `decision-seats.json` exists, ask the user to confirm migrating to `seats.json` and `decision-model.json` per §3.2.

### Code Review & Three Review Slots (`agn-review` / `review-slots.json`)

First ask in a dedicated card **whether to enable independent code review** (plain language: after code edits, dispatches read-only reviewers scaled by change size to catch bugs, at extra quota cost).

When enabled, ask the user in **separate cards/questions** to decide all three review slots using everyday primary labels (internal names lightly in parentheses; see §3.3):
- **Primary reviewer** (inspects full diff for bugs, edge cases, and risks; `review-main`)
- **Quick reviewer** (fast pass for small, localized edits; `review-quick`)
- **Independent verifier** (second perspective or fresh thread for high-risk changes and verifying fixes; `review-verify`)

Options MUST use only enabled tools and verified models (e.g. same model for all three, separate verifier model, or pick each individually). If the user explicitly chooses "configure primary reviewer only and let the other two inherit it", explain the effect clearly (inheriting `review-verify` still opens a fresh independent conversation). NEVER decide quick reviewer or independent verifier on the user's behalf, and NEVER leave them blank by default.

### Defaults (Do Not Ask One by One)

Keep these defaults without interrupting the user, noting them in one sentence in the summary as changeable anytime:
- Max 12 concurrent runs, 90-day history retention (remind the user conversations older than 90 days are auto-cleaned; changeable to 30 days, 180 days, or forever anytime), default max 6 concurrent runs per account (`max_running: 12`, `history_retention_days: 90`, omit `account_concurrency` in `settings.json`; §3.5).
- Do NOT write `permissions.json` or explicit `permissions`; defaults to `full` (§3.4).

When editing an existing `settings.json`, modify only the needed keys and preserve all others.

## Pre-Write Confirmation

After collecting all decisions and **before writing any file**, send a concise plain-language confirmation (using a card if available) covering:
- Which tools will be enabled, changed, or paused, plus their model scope, default model, and default reasoning effort (for incremental edits, only what changes);
- Collaboration mode, seat picker, and research/execution seats by tier;
- Whether code review is enabled and the primary / quick / independent verifier assignments;
- Whether Skills will be installed or switched (e.g. switching between Split work and Meetings-only swaps the main Skill);
- Permissions: "**Permissions stay on default `full`**" if uncustomized; or list current per-tool permissions and confirm they stay unchanged (or state explicitly if the user asked to change one);
- One sentence covering defaults (max 12 concurrent, 90-day auto-cleanup; secure key storage if a decision provider needs a key).

Do **NOT** clutter the confirmation with filenames, JSON keys, `.tmp` atomic-write internals, or terms like `apps`/`effective_apps` unless the user asks. Write files ONLY after explicit user confirmation.

## Backup & Atomic Writes

Back up the entire data directory before writing. Because backups include secret files such as `decision-keys.json`, store them in a new user-private directory and remind the user in the summary that old backups can be deleted once verified:

```bash
ROOT="${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
mkdir -p "$ROOT"
B="$(mktemp -d "$HOME/agentnave-backup-$(date +%Y%m%d)-XXXXXX")"   # New directory every time, mode 700
cp -a "$ROOT" "$B/"
echo "Backup directory: $B"
```

Writing rules:
- Use `python3` or `jq` to write `<file>.tmp` in the same directory, then atomically replace via `mv` (or `Path.replace`) to prevent partial-write corruption (§7.0).
- **Incremental edits on existing files**: Load existing JSON first, update ONLY user-confirmed keys/sub-entries, and preserve untouched fields (other CLIs, custom seats, `t3`, `account_concurrency`, etc.).
- **Write initial structures only for new files** per §3.1–§3.5. NEVER write `apps`, `effective_apps`, or legacy `review.json` / `decision-seats.json`; write `permissions.json` ONLY when the user explicitly requested and confirmed a permission change (§3.4, §7.3).
- Immediately `chmod 600` any file containing secrets (`decision-keys.json`, `$DSH_HOME/.env`).

## Install or Update Skills

Copy Skills from the installed Python package per §4 / §6.5 so they match the running service version; resolve the path dynamically instead of hardcoding Python minor versions:

```bash
export PATH="$HOME/.local/bin:$PATH"
SRC="$("$(uv tool dir)/agentnave/bin/python" -c 'import agentnave, pathlib; print(pathlib.Path(agentnave.__file__).resolve().parent / "skills")')"
DEST="<host global skill directory>"  # e.g., "$HOME/agent-data/workflows" for Grok Bot
MAIN=agn-manager                      # Change to agn-meeting for meetings-only preset
EXTRA=""                              # Change to agn-review when review is enabled
mkdir -p "$DEST"
BAK="$(mktemp -d "$HOME/agentnave-skill-backup-$(date +%Y%m%d)-XXXXXX")"   # New directory every time
SWARM=""
[ "$MAIN" = agn-manager ] && SWARM=agn-swarm
for s in "$MAIN" $SWARM agn-setup $EXTRA; do
  # Confirm the new copy exists before moving the old one: older versions did not bundle agn-setup
  [ -f "$SRC/$s/SKILL.md" ] || { echo "Skipping $s: not bundled in this version"; continue; }
  [ -d "$DEST/$s" ] && mv "$DEST/$s" "$BAK/"
  cp -a "$SRC/$s" "$DEST/$s"
done
# Former agentnave-* names: back up and remove once the new name is installed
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
echo "Old Skill backup: $BAK"
```

`agn-handoff` is for desktop App workspace handoffs and is usually unnecessary on headless Linux.

## Post-Write Verification & Summary

First validate every config file with the service's own readers (`list_members` does not read decision model, keys, or `settings.json`, so corruption there would otherwise go unnoticed):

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
        raise ValueError(f"Decision-model picking is enabled, but no key is configured for {source}")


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
        print(f"OK     {name}")
    except Exception as exc:
        failed = True
        print(f"ERROR  {name}: {exc}")
raise SystemExit(failed)
PY
```

1. **Config check** (internal): Once every line above prints `OK`, call `list_members` (or the standalone client per §5.3). Expect:
   - `configured: true`, all `*_error` fields empty;
   - Unparameterized call returns per-CLI summaries; inspect concrete models and `effort` via `list_members(provider=...)`;
   - When orchestration is enabled, `list_members` no longer lists the ordinary-task allowlist—verify enabled/paused state directly from `modes` in `members.json`;
   - `orchestration` matches expectations (`enabled: true` with `picker` and seats for `split`/`custom`; `enabled: false` for `off`/`meetings`);
   - When review is enabled, `list_members`'s `review` field shows all three review slots (`review-main`, `review-quick`, `review-verify`) matching configuration.
2. **Skill check**: Confirm `ls "$DEST"/agn-*/SKILL.md` shows the expected Skills (`agn-swarm` alongside `agn-manager`), `agn-manager` and `agn-meeting` are NOT both present, and no renamed legacy `agentnave-*` directories remain.
3. **Optional minimal dispatch smoke test**: On fresh install, post-migration repair, or when the user approves spending a small amount of quota, run one minimal `start_agent` + `wait` on the same connection (§5.2; when orchestration is off or meetings-only, pass `provider="<enabled CLI>"` instead of `seat`; a `Supervisor model unknown` warning is normal—do NOT re-dispatch for it). For routine config edits without quota approval, `list_members` verification is sufficient.
4. **Final summary** (in plain language to the user):
   - Enabled tools (and paused tools), each tool's model scope, default model, and default reasoning effort
   - Collaboration mode, seat picker, and research/execution seat assignments (and whether rules text was written to the instruction entry point)
   - Whether code review is enabled and primary / quick / independent verifier assignments
   - Actual permissions (**default `full`** if uncustomized) and defaults (max 12 concurrent, 90-day auto-cleanup, default max 6 per account; editable anytime)
   - Connector status and Skill install location
   - Verification and smoke-test results (note why if live smoke test was skipped)
   - Backup directory path (for easy rollback if needed)

Trigger this Skill again whenever changing config, upgrading, or repairing later (see §7, §8).
