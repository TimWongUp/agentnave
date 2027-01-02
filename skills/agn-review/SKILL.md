---
name: agn-review
description: Independent code review workflow — run checks first, tier by risk, dispatch read-only `review-main`/`review-quick`/`review-verify` slots, adjudicate findings, and write a review record (代码评审/独立评审/PR评审/复核/评审记录). When to review and where to record follow user or project rules.
---

# AgentNave Review

Reply to the user in the user's language (unless they ask otherwise).

In **Swarm mode**, follow [Swarm & Collaboration](../agn-manager/references/collab.md): the Team lead runs this Skill inside its team ONLY after the Supervisor confirms the candidate and explicitly requests starting review, and accepts ONLY independent review conclusions it dispatched itself. The Supervisor NEVER dispatches `review-*` slots directly, while still verifying the review record and check results at final acceptance.

The executor (Team lead in Swarm mode; Supervisor otherwise) pins the candidate, adjudicates findings, and drives rework. When to review, whether to open a PR, and where to post the record follow user or project rules. Dispatch, waiting, and resuming follow tool descriptions and receipt `next`.

## Authorization

- During review, you may dispatch read-only review seats without the user naming a CLI. Every seat consumes quota—size seat count by risk rather than padding headcount. Reviewers MUST run in a fresh independent session, read-only, and NEVER delegate further. A session that wrote the current code MUST NOT act as reviewer, and a review session MUST NOT switch to implementation.
- NEVER append permission parameters on your own; read-only enforcement relies on the provider's native permissions (`access="read"` is declarative only).
- Under the meetings-only preset (rules block states Meeting rooms only), NEVER dispatch private review seats: tell the user to switch presets in the AgentNave App before reviewing, or let the user choose to discuss in a Meeting room instead.

## 1. Pre-Review Preparation

1. Pin the committed review range per [Review Brief](references/brief.md) and record full `base` and `head` SHAs. When a target branch exists, `base` is the merge-base; on a single branch, `base` is the verified task-start commit—NEVER guess. Stop and report if the range is unclear or the diff is empty. If the candidate is behind the target branch, verify a temporary merge against the latest target branch.
2. Pass necessary fast checks before dispatching reviewers, reusing still-valid results. Fix failures within authorization first; slow test suites and CI may run in parallel with review.
3. Read and follow project review rules first (e.g., root `REVIEW.md`), reviewing against relevant specs, Issues, ADRs, PRs, and confirmed user requirements and acceptance criteria.

## 2. Depth Tiering & Lens Selection

Starting from confirmed requirements, project commitments, and real usage scenarios, list the uneliminated **failure hypotheses** for this change (what input or state triggers what failure, phrased falsifiably). Do NOT escalate merely because a contrived edge case can be constructed; however, real permission boundaries, untrusted external inputs, and irreversible data loss MUST be evaluated even if rare.

Determine the project floor first, then read `review_settings` from the current catalog receipt: `list_members()` (without `provider`/`seat`) for non-T3 Supervisors, `list-seats` over the controlled channel for non-T3 Team leads, or `recommend_seat()` (without `tasks`) for T3 main threads and Team leads. `auto_depth` and `prefer_different_family` are already resolved effective values. On `error` or missing fields, report the issue—NEVER guess from ordinary seat `picker`.

When the user explicitly requests review or specifies a depth, skip the decision model, honor the request while respecting the project floor, and use the table below if depth was not specified. When `auto_depth=false`, tier manually using the table below without calling the decision model.

Otherwise, when `auto_depth=true`, run depth selection alone before dispatching anything. Provide ONLY the change title, a secret-free change description, and the full `git diff --numstat <base> <head>` output—do NOT pass code diffs. Pass `minimum` (`quick`, `standard`, or `deep`) if the project defines a floor; omit it otherwise.

- Non-T3 Supervisor: `recommend_seat(task="<title>", access="read", review={description, numstat, minimum})`.
- Non-T3 Team lead: pipe numstat output into controlled-channel `recommend-seat "<title>" --access read --numstat - --description "<description>" --minimum standard` (adjust or omit `--minimum` per project).
- T3: `recommend_seat(tasks=[{task:"<title>", access:"read", review:{description, numstat, minimum}}])` and read the corresponding result item.

Record `review.record`. ONLY when `review.depth=waived` AND you confirm the entire change is purely mechanical version/release-note updates, typos/formatting, code comments, or minor test tweaks that do not alter assertions or coverage, document the waiver reason and scope and end the workflow—NEVER record it as passing independent review. Changes to rules, Skills, guides, ADRs, test assertions/coverage, defaults, or runtime behavior MUST NEVER be waived. If misclassified or uncertain, run at least `quick`. On unavailability, timeout, or error, default to `standard` and record the reason. All outcomes MUST obey the project floor. Otherwise assign lenses per `review.slots` and the table below.

When tiering manually, judge by actual behavior changes and uneliminated independent risks (do NOT double-count symptoms of the same root cause). NEVER go below the project minimum; when borderline between two adjacent tiers, pick the higher one. File paths and line counts are clues only. Mechanical version bumps or release notes that do not alter release mechanics do NOT automatically trigger `deep`.

| Depth | Criteria | Seats |
| --- | --- | --- |
| Quick | Local, reversible, already covered by relevant verification, at most one clear low-risk failure hypothesis, and triggers no higher-tier criteria | 1× `review-quick`: correctness, spec, and that hypothesis (if any) |
| Standard | Multiple independent risks, substantive changes to user-visible behavior, public interfaces, or cross-module coordination, or ineligible for Quick without reaching Deep | 1× `review-main` on full diff, structured into Defects and Spec & Contracts sections (localized to the report language) |
| Deep | High-risk changes: trust/authorization boundaries, credential isolation, irreversible data operations, major compatibility risks, release/automation gates, process lifecycle, etc. | `review-main` (full diff) + `review-verify`: dispatch in parallel if high-risk hypotheses are clear up front, or defer `review-verify` for post-rework falsification if they depend on rework |

Pick lenses from [Review Lenses](references/lenses.md): **Correctness** is mandatory; pick the rest by failure hypotheses and list them in the brief. Lenses are focus areas, not seats—one seat may carry multiple lenses, and each hypothesis goes to one seat.

**Very large cross-subsystem changes** (e.g., ~1,500+ lines of production code) may be split into 2–3 parallel review groups along clean, independently verifiable subsystem boundaries, each tiered by risk. Purely non-behavioral docs use deterministic checks plus `quick` review (respecting the project minimum). Assign one seat to verify both sides of cross-group interfaces.

Done when: depth and rationale, failure hypothesis list, and seat + lens assignments for every hypothesis are defined.

## 3. Dispatch & Slots

Write one brief per seat using [Review Brief](references/brief.md), dispatch multiple seats in parallel (isolated from each other), and wait together.

- **Non-T3 Supervisor (non-Swarm)**: `start_agent(tasks=[{seat: "review-main"|"review-quick"|"review-verify", role: "<review title>", access: "read", prompt: ...}], cwd=...)`. `seat` determines the model. After dispatch, check receipt `provider`/`model`/`effort`, `review_family`, `seat_fallback`, and any inheritance/compatibility note in `defaults_applied`. Commit before review; if you need to keep editing the original directory during review, pass the candidate repo as `cwd` with `isolation={"ref": "<head>"}` to inspect the pinned commit in an isolated directory (auto-released when clean). Conclusions apply only to that commit; later edits require incremental review.
  - Inspect each result item. On `status="not_started"` with `reason="native_seat"`, hand that item to the host's native subagent read-only per the receipt and do NOT call AgentNave `wait` for it. Collect all other started items per `next` without re-dispatching.
- **Non-T3 Team lead**: Use ONLY the controlled channel: `dispatch "<brief>" --seat review-main --role "<review title>" --access read` (substituting the slot by depth). Commit before review; pass `--isolation` to pin the current `HEAD` at enqueue time (uncommitted edits are excluded; auto-released when clean). The Team lead sleeps while awaiting review and does not edit concurrently itself, while other Workers in the team may keep editing (later edits require incremental review). Check `model`, `reported_model` (if present), `inherited_from`, `seat_fallback`, and `isolation_base_oid` (with `--isolation`). If `review-main` is unconfigured or a user-named requirement cannot be satisfied by slots, stop and escalate to the Supervisor. NEVER pass arbitrary providers or models.
- **T3 Team lead or non-Swarm main thread**: Dispatch via `recommend_seat` + `delegate_task` per [T3 Review Dispatch](references/t3.md).

Supply implementers ONLY when launching a new named review slot; include your own model name if you participated in implementation. Non-T3 Supervisors pass `implementers` (model names or task IDs) on the task item; Team leads repeat `--implementer <model name or group task ID>` as needed. Write tasks inside the team and write tasks in AgentNave isolated directories are counted automatically.

When multiple write tasks share a checkout, list ALL write task IDs for this change in `implementers` or `forward` so the service uses those tasks plus reported models. If none are given, the service infers only the latest write task (and its group) in the same checkout of the current workspace, marking the receipt `latest_task`—verify it belongs to this change and pass explicit task IDs if inaccurate.

When `prefer_different_family=true`, the service prefers usable candidates from a different model family than the implementers, preserving user order within each group (or original order if all are unknown). When disabled, it takes the first usable candidate strictly in primary/fallback order. In both cases, check `review_family` and the actual model, record the family relationship in the review record, and state the reason if same-family or unknown. User-named models take precedence.

Select the model source using the first applicable tier in order:

1. **User override for this review**: CLI, account, model, or effort specified by the user in this conversation (scoped to a specific slot if named). Reused for re-checks in this review.
2. **App review slots**: If `review-quick` or `review-verify` is unconfigured, the service explicitly inherits `review-main` (`review-verify` inheritance opens a fresh independent thread and MUST note in the user's language that it used the same model in a fresh context). Receipts noting candidate fallback still belong to this source—record the actual model.
3. **Automatic** (except non-T3 Team leads): ONLY when the receipt explicitly returns `not_configured` (meaning `review-main` is unconfigured), pick from available members (non-T3) or the T3 model list (T3) and note automatic model selection in the user's language in the record. Broken configs or unavailable candidates do NOT count as `not_configured`.

Automatic selection for unconfigured slots still respects family preference. Switching CLI, account, or version/effort within the same family does NOT count as a different family; when only the same model is available, a fresh independent session on the same model is permitted with a note in the user's language that it used the same model in a fresh context.

**Hard Limits**:

- When a task is confirmed to have ended due to a quota limit, switch to the next fallback candidate in the same slot per the receipt (applies to user-named models too). When T3 explicitly rejects a non-user-named candidate (instance, model, or effort) without creating a task, you may switch to the next fallback in the same slot per the receipt. Record the actual model and inform the user on every swap.
- NEVER blindly re-dispatch or swap models on timeout, disconnect, permission denial, or when a task may still be running.
- If the user forbade substitution, no usable fallback remains in the slot, or a user-named model is unavailable for a non-quota reason, stop and report the reason, known reset time, and options for the user to decide. NEVER substitute across slots.
- If configured review slots exhaust quota with no fallback, no independent reviewer is available, or independent review cannot be completed for any other reason, note in the user's language that independent review was not completed and escalate. NEVER substitute across slots, use an ordinary seat, or self-approve.

Done when: every assigned failure hypothesis has a terminal report, or its absence reason and user decision are recorded.

## 4. Adjudication

Check every finding against the pinned candidate and cited evidence, assigning one verdict:

- **CONFIRMED**: Can pinpoint the triggering input/state, the erroneous outcome, and exact lines.
- **PLAUSIBLE**: Mechanism holds, while trigger conditions are uncertain (timing, environment, config); state what would confirm it. Realistically reachable states (races, nulls on rare paths, unguarded boundaries) MUST NOT be dismissed as "speculative".
- **REFUTED**: Requires concrete counterevidence—code, tests, or specs proving the claim false, existing guards eliminating the risk, or purely stylistic with no observable impact. Failure to reproduce does NOT equal refuted.

Resolve conflicting reviewer opinions by evidence quality, coverage, and reproducibility—NEVER by majority vote. For undecided blocking disputes, verify via targeted test or repro first; if still unresolved, send them together to `review-verify` for independent verification (at most one dispute verification per review, excluded from §5's 3-round cap).

Before deciding to fix, check how the trigger occurs in real environments, who is affected, and how severe the impact is. Weigh new guards against risk of breaking normal behavior and maintenance cost. NEVER block or expand scope based solely on contrived examples or unconfirmed promises an agent wrote into docs.

For each issue, decide: fix, add evidence, record, or escalate to the user.

- **Blocking**: Confirmed medium/high-severity issues introduced, amplified, or newly made reachable by this change; substantive errors violating explicit requirements or breaking normal use; and major security, authorization, or data-loss risks with realistic trigger evidence.
- **Major pre-existing risk**: Notify the user promptly; pause release if it threatens the safety of the current delivery, without unilaterally expanding rework scope.
- **Non-blocking**: Remaining low-severity issues, unrelated pre-existing issues, hypothetical risks without realistic basis, and out-of-scope extremes with recoverable consequences.
- Escalate to the user when ambiguous requirements or support scope affect release.
- Merge findings sharing the same root cause. Re-adjudicate ONLY when new evidence reveals a missed supported scenario, a changed real risk, or a new substantive consequence. NEVER expand rework scope by repeatedly contriving input variants.

Done when: every finding has a verdict and disposition.

## 5. Rework, Targeted Re-Check & Stop Conditions

1. Rework within existing authorization and pass affected checks and regression tests before dispatching re-check.
2. **Re-check conditions**:
   - **Mandatory re-check**: Fixing any medium/high blocking issue OR modifying production code logic requires at least one independent targeted re-check—even if all tests pass.
   - **Re-check may be waived**: No medium/high blocking issues in the round, rework touches only low-severity obvious fixes, pure docs, comments, or tests without changing actual functional logic, and relevant checks pass on the new head.
   - Targeted re-check checks ONLY whether original issues are resolved and whether rework introduced or amplified substantive regressions.
3. **3-round cap & context**: At most **3 rounds** total (initial review + up to 2 targeted re-checks). Parallel seats, deferred seats, and split groups share the round count. Stop as soon as no unresolved blockers remain and re-check requirements are met—never pad rounds.
   - Subsequent rounds dispatch ONLY the original seat(s) owning pending re-check items, deferred `review-verify`, and any seat newly added after risk escalation. A seat entering for the first time inspects its assigned scope per "First Review" in [Review Brief](references/brief.md) without resetting the round count.
   - **Round 1 (Initial review)**: Clean independent context.
   - **Round 2 (First re-check)**: Open a fresh independent context in the same slot (no slot change, no silent model swap) with minimal self-contained context per [Review Brief](references/brief.md) to verify original failure mechanisms are fixed and the delta has no substantive regressions.
   - **Round 3 (Second re-check / closing)**: In Swarm mode and T3, open a new task in the same slot per §3. For other tasks, resume Round 2's thread to close (falling back to a fresh thread in the same slot with a note in the record if lost/unresumable; if Round 2 used `isolation`, resuming a released session rebuilds the worktree at the old commit and is only suitable for `git diff`—open a new task with the new `ref` per §3 if you need to inspect the new tree or run checks). The reviewer checks ONLY whether pending items are resolved and whether the last rework directly introduced blocking regressions, without expanding scope.
     If a major security, authorization, or data-loss risk with solid realistic trigger evidence is discovered incidentally and threatens the current delivery, pause release and escalate to the user; record any other out-of-scope issues as residual risk without blocking.
4. **Early stop & hard stop**: Stop repeating review if a re-check round produces no new evidence that changes judgment. If blockers remain after 3 rounds, NEVER keep patching the same approach—re-analyze the root cause and choose an alternative approach within confirmed requirements and authorization (escalate to the user only for major tradeoffs or out-of-scope authority). NEVER reset the round counter via cosmetic tweaks. **Exhausting rounds does NOT equal passing.**
5. **Re-tiering**: If rework or re-check changes actual risk, re-evaluate depth per §2. Adjusting risk tier, adding fixes, or swapping reviewer seats within the same approach NEVER resets the round counter. Restart from Round 1 ONLY after replacing the solution substantively upon hitting the 3-round cap, or when explicitly requested by the user.

When read-only review uses a shared directory, the executor MUST verify `git status --porcelain` afterward to confirm no accidental writes occurred.

Reuse still-valid live test results and supplement only key flows affected by rework or not yet covered. When real user interactions are involved, prefer dispatching a live-testing seat and verifying as executor.

Verify in side-effect-free environments by default. Real-environment testing MUST obey project rules and user authorization, recording tested identity, outcome, and restoration state. Document anything unverifiable as residual risk.

## 6. Review Record

Write a review record upon completion. Write user-facing reports and PR comments in the user's language. Default PR comment format is three lines:

1. Verdict, depth, and actual round count.
2. Verification results, noting any failures, unverified items, or release-affecting CI status.
3. Review range `base → head`, linking short SHAs to full commits (or writing full SHAs when links are unavailable).

Add substantive findings, dispositions, or residual risks as needed; omit empty sections. Expand seats, models, and execution details only on anomalies or user request.

Keep in the execution record: full `base` and `head` SHAs, tiering rationale, each finding's verdict and disposition, commits corresponding to checks and CI status, live-test environment/commit and its delta from `head` (and whether runtime artifacts are affected). Seats, actual models, and required exception notes may reference the execution record without repeating them in PR comments.

In Swarm mode, return the review record with the delivery summary—stating full `base..head`, blockers, re-check verdicts, and checked SHAs—for the party with publish authority to post to the PR. For other tasks, follow user or project rules, or include it in your reply to the user if unspecified. Verify against this record before merging or handing off.

Before merging, confirm that the current head of the candidate/source branch being merged (not the target branch) matches the exact full SHA approved in review (prefer merge tools' head-SHA verification flags). If the commit changes, re-verify affected parts per the section below and update the review record before merging.

## CI & Candidate Changes

- Review does NOT depend on CI; follow delivery workflow and project rules on whether to wait for CI. Distinguish newly introduced failures from pre-existing ones; NEVER treat unrun checks as passing; NEVER create new CI for review.
- When `head` or `base` changes, reuse prior conclusions ONLY where risk coverage, findings, and verification evidence still hold: inspect the new diff and integration impact, re-tier, supplement only affected parts, and write a new review record.
