# Specialists (`bot`)

A Specialist has a persistent identity, persona (`PERSONA.md`), skill list, project-isolated experience, and its own **Fixed seat** (CLI, account, model, and fallbacks).

## Dispatch Limits & Fixed Seats

- **NEVER delegate further**: Whether launched by the Supervisor, an AGN Team lead, or a T3 Team lead, a Specialist NEVER receives a `SwarmSpec`, has `T3CODE_*` stripped by the service, and MUST NEVER call `delegate_task`, `start_agent`, `start_bot`, `recommend_seat`, `run_round`, `handoff`, `score`, or any delegation primitive.
- **Fixed seats are strictly isolated**: A Specialist runs ONLY on the Fixed seat saved for it in the App, picking the first available candidate in fallback order (never random). NEVER pass `seat`, `provider`, `account`, or `provider_options` when dispatching a Specialist. If no Fixed seat is configured or all candidates are unavailable, fail immediately and report the reason to the user—NEVER substitute an ordinary seat.
- **Stop and report missing MCPs**: If a Specialist cannot finish because its client lacks a required MCP, it MUST stop, report the gap, and ask the user to adjust its Fixed seat in the App.

## Creating a Specialist

When the user explicitly asks to create a Specialist, draft a name, an unused English `id`, and a responsibility from their description and submit a proposal immediately—ask at most one question only if the responsibility is unclear. Fill in any user-specified account, model, effort, and habits; if a specified choice is unavailable, report the blocker and NEVER silently replace it.

1. Call `list_members()` to check the host and existing Specialists. On ordinary hosts, inspect `providers` from `list_members(provider="all")`: prefer the current CLI, otherwise take the first dispatch-capable CLI. Check `specialist_accounts` for accounts capable of dispatching a Specialist for each model; omission means no verified combination exists. Ordinary task `available_modes`, accounts, and model rows may exclude the host itself—do NOT filter Specialists by them. Prefer the default account (`default`, omit `account` when submitting) if it can dispatch; otherwise take the first dispatch-capable account in returned order. Report if no usable combination exists.
2. Choose the model in priority order: user-specified, task default (`default` is `true` or contains `task`), another mode's default on the same CLI, then the first key in `selectable_models`. Verify availability; NEVER guess defaults from row order. In T3, query `list_members(provider=...)` per CLI (do NOT pass `all`) and inspect `default` in `members` and `provider_details.selectable_models` in the same priority order. Meeting rosters cannot verify task accounts or task defaults—note unverified items explicitly. Explain the reason whenever a substitution occurs.
3. If skills or MCPs are needed, call `specialist_library(action="list")`, recommend directly, and describe their purpose in the user's language. Call `specialist_library(action="propose")` once, placing the Specialist and Fixed seat in `new_bots` and its skills/MCPs in `bot_assignments` under the same `id`.
4. Tell the user the chosen seat and any substitution reason, and ask them to review and click **Approve & apply** in the App under **Settings → Specialists**. The `id` cannot be changed after creation. NEVER click on the user's behalf and NEVER dispatch the Specialist before approval.

## Selection & Launch Entry Points

- **`auto_specialists` toggle**: Enabled by default; controls ONLY whether Specialists enter automatic seat-picking candidates. When disabled, automatic picking considers only ordinary seats, while explicitly naming `bot` (stable `id` or unique display name; disambiguate duplicates, report missing) still works normally.
- **Non-T3 entry points**:
  - When a Specialist is named or decided, call `start_bot(bot=..., prompt=..., cwd=...)` directly (`cwd` may be omitted when resuming the same Specialist's `session_id`), with optional `title`, `access` (defaults to `read`; concurrent writes auto-isolate), `forward`/`forward_mode`, and `wait`; NEVER pass permission parameters.
  - A `start_agent` single or batch item may also pass `bot`, or `seat="auto"` matching a Specialist enters the exact same Specialist execution path directly (no host-native subagent mapping even for the same client).
- **T3 entry point**: Pick uniformly via `recommend_seat`; Specialist items return `start_bot` parameters—pass them verbatim to `start_bot` and collect with `wait` (see [T3 Hybrid Orchestration](t3.md)). Remote tasks NEVER carry local Specialists or local memory.
- **Meetings-only restriction**: The `meetings` preset forbids starting or resuming Specialists and forbids `queue`/`steer`, permitting only in-flight completion (`reply`/`cancel_queue`, `wait`/`cancel`/`answer_prompt`).

## Skill Verification, Memory & Resume

- **Skill verification**: Before launch and queued resume, the service verifies all selected `SKILL.md` references and stops with the missing list if any are absent or unreadable. Only verified canonical absolute paths are passed for on-demand reading—never auto-installed or privilege-escalated.
- **Memory boundaries**: The service builds context from `PERSONA.md`, verified Specialist methods, and current-project experience. General memory is attached read-only (with read-only `recall-memory`) ONLY when the initiating host has memory enabled; dispatched Specialists NEVER write General memory.
- **Resume checks**: Resuming (including queued follow-up turns) requires the same Specialist, same project, same workspace, same memory layout, no tightened General memory access, and the original CLI/account still present in the current Fixed seat. Otherwise resume is rejected and the Supervisor opens a new thread with `forward` as needed.
- **Closing**: `wait`, `cancel`, `answer_prompt`, and `send_to_agent` are shared with ordinary tasks; upon success, the service automatically records the Specialist's project observations.
