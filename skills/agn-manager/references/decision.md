# Decision-Model Picking

A Swarm Supervisor dispatches Team leads per [Swarm & Collaboration](collab.md) and does NOT apply the Supervisor self-execution fallbacks below. Under `picker=decision`, you may pass `seat="auto"` on Team lead items (`swarm_role="sub_boss"`); standalone `recommend_seat` calls MUST also pass `swarm_role="sub_boss"`. Both read-only and writable Team leads are picked at `medium` or `hard` from General Worker and matching custom seats; General Explorer is used ONLY when General Worker is disabled.

Under `picker=decision`, the service sends the dispatch brief to an external decision model to match all enabled seats by domain and difficulty in a single judgment—and also matches Specialists when **Auto-use specialists** is enabled and Specialists are configured (discovery shares only Specialist `id`, name, and responsibility, never private logs or project files; when disabled or unconfigured, Specialists are used only when explicitly named via `bot`). The Supervisor writes the brief, declares `access` for the turn, and verifies results; seat domain, difficulty, and Specialist selection are handled by the service without needing `list_members` first. When a Specialist matches, `start_agent` enters the same execution path as `start_bot` directly rather than returning for re-dispatch; Specialists use only their Fixed seats (unconfigured Specialists still participate in matching and report a blocker if matched). Splitting, parallel writes, and meetings still follow the rules block; meeting seats and review slots follow configuration. For reviews, read `review_settings` from the catalog receipt per `agn-review`: `auto_depth` controls whether the decision model selects review depth and `prefer_different_family` controls cross-family preference—both are independent of ordinary seat picking.

## Dispatching

| Scenario | Call |
| --- | --- |
| Single task | `start_agent` with one `tasks` item: `seat="auto"`, `access` per file-edit need, `role` per [Briefs & Steering](briefs.md), omit `provider` and model; launches directly if a Specialist matches |
| Named Specialist | Call `start_bot` directly, or pass `bot` inside `start_agent` (omit `seat`; runs on its Fixed seat only); naming grants no extra authority; report missing or ambiguous names |
| Multiple independent tasks (e.g., splitting research) | Pass multiple items in `start_agent`'s `tasks`, each with `role`, `access`, and `prompt`, omitting `seat`; one decision call picks seats or Specialists and launches all at once, while items naming a seat, Specialist, or CLI follow their own rules |
| Investigate first, possibly implement later in the same thread | Single `start_agent` item with `seat="auto"`, `access="read"`, and `isolation` (read-only authorized for this turn); the service picks from non-image seats by domain and difficulty, records the task as read-only, and explains in `recommendation.note`; after plan confirmation, resume the same `session_id` with `access="write"` |
| Continue the same thread | Pass `session_id` without `seat` to keep the original seat |
| Preview seat choice before launching | Call `recommend_seat` with the planned prompt in `task` (returns choice without launching); dispatch ordinary items with the returned `seat`, or pass returned `bot` to `start_bot` (when same-tier random selection is enabled, `native`, `model`, and `effort` are only a preview of the first available candidate; the launch receipt is authoritative) |
| Image generation | `seat="auto"` and `access="write"` lets the decision model pick by card name and responsibility; to pick manually, inspect `list_members.orchestration.image_generation`, pass that card's ID, and specify style and output path. Report if no image-generation seat is configured |

See [Dispatch Parameters](dispatch.md) for automatic write isolation. All enabled domains (General Explorer, General Worker, and all custom seats) participate in selection by responsibility; `access` controls execution permission for the turn rather than filtering out custom seats by static read/write labels (image-generation cards participate ONLY when `access="write"` and not staged). Successful read-only tasks with zero changes auto-release their isolated directory (see [Multi-Task Workflows](workflows.md)); retained directories are released via `isolated_dirs` after integration and verification.

## The Brief Is the Decision Input

The decision model reads the raw prompt (truncated to the first 3,000 and last 1,000 characters if over 4,000 characters), plus forwarded delivery headers when `forward` is used. NEVER include secrets or personal data.

## Reading Receipts

Successful launch receipts include `recommendation` with the chosen `seat` (or `bot`), `role`, `difficulty`, and `confidence` (standalone `recommend_seat` and `not_started` receipts also include top `candidates`). Selection is data; the Supervisor remains responsible for outcomes:

- **Do NOT second-guess reasonable picks**: Low `confidence` alone does NOT justify inspecting `list_members` or calling `cancel` when the chosen domain is reasonable—wait normally and escalate only on failure. Choosing the nearest available tier when a custom seat lacks the target tier is expected behavior, separate from same-tier fallback after exhausting candidates.
- **Re-dispatch ONLY on clear mismatch**: Only when (1) the domain is clearly off-topic, or (2) difficulty is off by two tiers (e.g., `hard` for a spelled-out mechanical tweak, or `easy` for open-ended architecture or unknown root cause), inspect enabled groups and `custom_seats` in `list_members.orchestration`, confirm a better available seat exists (preferring the lowest tier capable of the task), then `cancel` (if launched), re-dispatch with explicit `seat` per `role`/`description`/`difficulty`, and explain why in your report. Do NOT `cancel` if the target custom seat lacks that tier or no better tier is available.
- `seat_fallback`: Any fallback noted in receipt `note` reflects user configuration—do NOT re-dispatch (image-generation seats always use strict order; when random selection is enabled on groups/custom seats and you resume via `session_id`, the previous model is kept if still in the candidate pool).

## Handling `not_started`

Multi-item `results` return in original order. Handle any `status="not_started"` item by `error.code`, and wait for the remaining items normally:

| `code` | Action |
| --- | --- |
| `native_seat` | Selected seat is the host's own CLI: hand off to the host's native subagent per receipt `native_dispatch` and `message` |
| `no_candidates` | No dispatchable seat (a seat is dispatchable if any candidate is usable, excluded only when all candidates are unavailable): complete it as Supervisor or report the missing capability |
| `start_failed` | Launch failed (e.g., missing skill reference, deleted account, or auto-isolation error): fix or report the cause—NEVER fall back to an ordinary seat |
| Other (`no_key`, `network`, `rate_limited`, `auth`, `rejected`, `bad_response`, `config_error`, Specialist blocked) | When decision picking fails or a matched Specialist lacks a Fixed seat, environment, or skill, NEVER pretend there was no match and fall back silently; on decision API errors, inspect `list_members`, pick an explicit `seat` or `start_bot` as Supervisor, and report the error to the user once |
