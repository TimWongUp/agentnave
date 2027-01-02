# AgentNave: conversations and review

**English** | [中文](studio.zh.md)

Tasks, collaboration, history, and review are all provided through `agentnave-mcp`, with no separate core vs. studio entry point. Existing data roots, conversation IDs, and history formats remain unchanged; see [ADR-0016](adr/0016-single-core-and-mcp-entrypoint.md).

## Tools

| Tool | Description |
| --- | --- |
| `start_agent` | Dispatches private tasks from the `tasks` array; results return only to the supervisor. Supports multi-item dispatch in one call. Single tasks can resume with a native `session_id`; when `title` is omitted, it is derived from the first line of the prompt |
| `run_round` | Without `group_id`, opens a meeting with `title`, 2–7 `members`, and `cwd` (optional `review`, `isolated`) and returns `group_id` as the conversation ID; with `seats`, runs a round; without `seats`, posts a host message; `forward` forwards completed messages into the meeting room |
| `wait`, `cancel` | Accept both task `invocation_id` and round `round_id`; if one seat fails or blocks while others are still running, `wait` returns `seat_lost` once (without delivering answers; use `retry_seats` on `run_round` to rerun those seats in the same round); in reviewed meetings, rounds return `review_needed` and seat statuses include `pending_review` and `private` |
| `decide_answers` | `round_id` + `{seat_id: publish/private}`, validated and persisted as an atomic batch |
| `list`, `read_conversation` | List handles and conversations; read back a conversation's final messages the same way the App does |
| `list_members` | Read-only catalog tool ([ADR-0174](adr/0174-list-members-slim-overview-and-on-demand-expansion.md)); with no arguments returns available task/discussion providers, compact seat and review summaries (candidate/available counts, picker mode, `native` hand-back models, and unavailability reasons/alternatives), `review_settings`, meetings, and specialists, omitting top-level account, permission, and model details by default; pass `seat` to deterministically expand all candidates, ordering/weights, and cooldown recovery times for one seat or review slot; pass `provider` to expand one provider or `"all"` to return merged details for every provider (models, effort tiers, defaults, `any_model`, accounts, permissions, allow flags, and freeze/cooldown state); `seat` and `provider` are mutually exclusive |
| `handoff` | Hands the current chat's entire workspace to another supervisor chat only when requested by the user: `release=true` releases it (with optional handoff notes), no arguments lists claimable workspaces, and `workspace_id` claims one; once claimed, the old supervisor's `start_agent`, `run_round`, and `handoff` calls are rejected; pending answers from before the handoff are still decided by the old supervisor via `decide_answers` on the original server, treated as private on graceful exit, and handed over to the new supervisor only if the old server crashes or is forcefully terminated ([ADR-0033](adr/0033-boss-workspace-handover.md)) |

Titles are set at creation and renamed only in the App; MCP does not expose a rename tool. `list_invocations`, used by the relay for idle probing, remains callable but is omitted from the tool list ([ADR-0024](adr/0024-consolidated-tools-and-private-review.md)).

Legacy `open_discussion`, `start_discussion_turn`, `decide_discussion_turn`, `decide_discussion_round`, `mark_discussion_absent`, `continue_discussion`, `reset_discussion_seat`, and `open_workbench` have been removed: turn-by-turn speaking is replaced by serial rounds, blind-reveal is replaced by parallel rounds with review, absences are recorded automatically, uncertain post-failure sessions start fresh via cursor rules, and changing identities requires opening a new meeting.

## How a meeting runs

1. `run_round(title, members, cwd, review=true)` opens a meeting (omitting `members` uses the App's meeting seats); the user watches in the App while participating CLIs receive only published entries.
2. Optionally call `run_round(group_id, prompt)` to open as host, then `run_round(group_id, seats, order, prompt, instructions)` to pose a question. In parallel rounds everyone answers independently at once; in serial rounds seats answer in order and later seats see earlier published answers. Private instructions go only to their target seat.
3. When `wait` returns `review_needed` for a round, inspect pending answers via the returned `output`, `attachment_path`, or `read_conversation`, then call `decide_answers`. Parallel rounds review all seats together after everyone finishes and publish in roster order once all decisions are made; serial rounds review one seat at a time before moving to the next.
4. Answers marked `private` never enter the meeting room or any other seat's input; they remain between the supervisor and that seat, shown in the App as a "🔒 Private" reply to the supervisor. That seat's own native session still remembers it and is told on its next turn that the previous answer was not published. Failed, blocked, and cancelled seats are recorded as absent automatically and need no review.
5. You cannot start a new round or post a host message while answers are pending review. On `cancel(round_id)` or server exit, already-published answers stay published and undecided answers become private.
6. After collecting the round results and finishing review, the supervisor calls `run_round(group_id, prompt="Meeting summary\n\n" + summary)` without `seats` to save the same summary given to the user as a meeting message, then replies to the user once the save receipt returns. The summary appears directly in the App message list and works with voice summaries.

When review is disabled (`review=false`), successful answers commit automatically according to parallel/serial rules and history is saved as usual.

`start_agent` uses the `task` configuration and each meeting seat uses `discussion`. Omitted `model`, `effort`, or other options fall back to the App's member defaults, and if effort is still unset, to the CLI's own detected default effort ([ADR-0042](adr/0042-pass-cli-default-effort.md)). Explicit arguments take precedence, while mode model allowlists and valid effort ranges are still enforced; if a model allowlist is non-empty, no default model is set, and the caller omits `model`, the call is rejected with the allowed list. Continuations re-read and apply current defaults as well. Meeting creation receipts include each seat's `model`, `effort` (omitted when unset), and `defaults_applied` (a successful `start_agent` start receipt returns `defaults_applied` only for substantive changes such as auto-isolation or deprecated aliases, or when a continuation carries over the previous turn's effort or `fast`). A missing mode means unrestricted; an empty mode object disallows all seats. Host exclusion sets do not restrict `discussion`, though `discussion` member lists still apply. When config files are corrupted, task, meeting, and provider queries return an App repair error directly without suggesting parameter edits. `show_permitted` re-reads whether `discussion` permits that CLI on each call, returning `true` when the file is missing or `discussion` is unrestricted.

`wait(include_output=false)` checks status without returning answer text or running tails; finished results are still claimed and not returned again, with `omitted_note` explaining how to fetch them by ID. The default `true` delivers full text, writing overflow beyond the receipt budget to `attachment_path`. Review controls publication only; it does not roll back file edits or clear the author's native memory. Within one server process, a meeting seat and a regular task cannot resume the same provider's native session concurrently. If round execution or persistence fails, the round ends in `failed` with an `error`, distinct from a normally completed `finished` round.

## Isolated seats

Regular discussions keep the native environment by default and rely on prompts to agree on material scope and read-only behavior; see [Skill discussion scope and replies](../skills/agn-manager/references/studio.md#discussion-scope-and-replies). AgentNave does not disable seat tools at the tool layer and does not inject extra constraints into meeting prompts; the supervisor writes any restrictions into the prompt (ADR-0136). Use `isolated` only when the user explicitly asks AgentNave to prepare isolated seat directories—never enable it automatically just because seats answer independently or only inspect given materials.

With `isolated=true`, AgentNave creates an empty per-seat directory under the conversation directory and ignores the caller's `cwd`; seats still receive App permission tiers and default options. Seat options accept only `model` and `effort` (plus optional `provider` for Pi and DeepSeek); other options are rejected. Meetings (isolated or not) may include CLIs excluded by `AGENTNAVE_EXCLUDED_PROVIDERS`, including the host's own CLI; exclusions apply only to `start_agent`. Resuming legacy meetings strips retired seat options (`restricted_tools`, Claude `interactive`, and agy `interactive`, `print_timeout`, `disable_slash_commands`, `project`), and previously isolated seats inherit current App settings for isolated seats.

Isolated directories do not erase prior session history or stop CLIs from loading user-level native rules or context files, and are not an OS sandbox. Start a fresh session when you need to exclude prior history. Private instructions are never forwarded directly, but if a seat repeats them in its reply they will leak into published text—check for this during review.

## Visibility

| Area | Visible content |
| --- | --- |
| Participating CLI | Its own native session, unseen published entries and their attachments, the current task, and its own private instructions |
| `read_conversation` | The same final message timeline as the App (tasks include native session IDs); `include_private=true` adds private instructions and private answers; supervisor only |
| Data directory | Full conversation state; supervisor only |

Renaming and deleting conversations happens in the tray App's office.

## Persistence and recovery

The data root defaults to `~/.agentnave` and can be overridden with an absolute path via `AGENTNAVE_DATA_DIR`; it is created only on the first saved conversation. Conversations live in `agentnave.db` (SQLite) under the data root, with one `locks/<conversation_id>.lock` file lock per conversation; legacy directory-based conversations are not read ([ADR-0026](adr/0026-sqlite-conversation-store.md)). New tasks and meetings record their creator's `host`, `host_source`, and supervisor chat identity `manager_session`, which later handoffs do not overwrite; legacy records missing these fields read back as `null` / `unknown` / `null`. Pass the host's current chat ID as `manager_session_id` to `start_agent` and `run_round`, reusing it across all calls in the same chat and changing it in a new chat; if the host does not expose a native ID, the supervisor generates one UUID per chat and reuses it. When omitted, the service checks per-chat `AGENTNAVE_HOST_SESSION_ID` first, then the host's native session env var (currently only Claude Code's `CLAUDE_CODE_SESSION_ID`; Codex does not pass `CODEX_THREAD_ID` to MCP processes), and rejects the call if still unknown. The service deterministically hashes host and raw ID into a `s-`-prefixed grouping key without storing the raw ID ([ADR-0017](adr/0017-manager-chat-session-identity.md)). View snapshots and live session summaries carry the same ownership; the top-level live snapshot also carries the current server's `connection_id` and start time, which is not used for chat grouping.

Every write acquires the lock and reloads database state inside the lock; active rounds/tasks, pending review answers, and unflushed write-backs hold the lock until all writes settle and the conversation is idle, then release it and clear the write cache. While locked, other servers can read (seeing `writable=false` in `list`) and receive an error on write or resume; once idle, another server can acquire the lock and write. If a conversation was deleted, the next write forgets it and returns an unknown-conversation error instead of recreating history. When supervisor identity is known, native child-CLI continuation automatically links only to that supervisor's task records and cannot merge into another supervisor's record via `conversation_id`; unowned legacy records remain readable, and resuming them with a native `session_id` creates a new record under the current supervisor.

After a restart, meetings resume from their saved entries, seat sessions, and cursors. Continuing rounds or posting host messages requires matching creator ownership (from arguments or per-chat injection); unowned legacy meetings are read-only and require starting a new meeting. Seats that were running are marked interrupted and catch up on missed entries in a fresh session on the next turn, while interrupted rounds do not resume. Answers that were pending review at crash time can still be decided via `decide_answers`. Running tasks are marked interrupted; old `invocation_id` handles are not restored, while native `session_id` values are preserved.

Conversations have no "ended" state and supervisors do not delete them; users clean them up via right-click in the tray App's office. Legacy `archived` fields are ignored on read.

Data for the tray app is written by AgentNave: view snapshots in the database `views` table, plus live running files under `live/` in the data root (removed when work finishes); see [ADR-0008](adr/0008-tray-app-reads-studio-snapshots.md).

## Tray app

For an overview and installation of the tray app, see [README.en.md](../README.en.md); for building and previewing from source, see [CONTRIBUTING.md](../CONTRIBUTING.md). UI behavior is defined by the app itself, and cross-process boundaries and contracts live in [architecture.md](context/architecture.md).

## On-demand meeting content

Host messages can be marked with `checkpoint=true`, so newly started or reset seats receive committed messages from the latest checkpoint onward. When long entries are folded and attachments are provided in the prompt, seats can open `INDEX.md` with normal file tools and read full sections by entry reference. Attachments contain only committed entries sent to that seat; if an attachment is unavailable, the seat can ask the supervisor to resend the needed section.

Supervisors use `read_conversation` to inspect the table of contents, artifact ledger, specific sections or line ranges, or search within the current workspace and directly claimed sources. Pending answers, private answers, and private instructions are excluded from search and slice forwarding. When `refs` bodies exceed a single page budget, they split into contiguous line-aligned chunks paged by `cursor` without truncation. Existing private timeline reads remain available for review.
