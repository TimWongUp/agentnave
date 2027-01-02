# Review Brief

Review seats do NOT inherit the main conversation. Every new review dispatch (including re-checks) MUST include a short task title naming the review target (without model names). Write one brief per seat, delete unused lines, and leave no placeholders.

For user-facing summaries and PR review records, write in the user's or project's language rather than hardcoding a fixed language. Because reviewers do not inherit the main conversation (and the service matches its appended instructions to the brief's language), write the brief or set `Report language` to match the user's language; localize section headings and status labels (such as Defects / Spec & Contracts and resolved / still reproducible / insufficient evidence) to that language while keeping protocol identifiers verbatim.

## First Review

```text
Report language: <user's language>
Candidate: head <full SHA>, base <full SHA>; with a target branch, base is the merge-base (`git diff <base>...<head>`); on a single branch, base is the full SHA recorded before work started and verified with `git merge-base --is-ancestor` (`git diff <base>..<head>`)—NEVER guess HEAD~1. `cwd` is the candidate repo root.
Intent: <what this change solves, 1–2 sentences>
Behavior changes: <what observable behavior changed, and what was intentionally kept unchanged>
Checks already passed: <lint, typecheck, tests, project check scripts with exact commands; do not re-report issues these already catch>
Evidence boundary: <paths or URLs to REVIEW.md, specs, Issues, ADRs, PRs; if none exist, state the confirmed requirements and acceptance criteria from this session>
Lenses: <lenses selected from lenses.md; correctness is mandatory>
Failure hypotheses: <grounded in real operations, supported configs, or external inputs, naming concrete entry points and consequences; do not invent hypotheses without basis>
Stop rule: If verifying a hypothesis requires going outside the evidence boundary (disassembly, reading unrelated subsystems), mark it unverified and stop digging; finish checking everything else normally.
Bug-fix changes: Verify whether the root cause is eliminated rather than merely suppressing symptoms.
Out of scope / do not report: <REVIEW.md exclusion list; items already covered by passed checks above; pure style>
Output format: Write in the report language, organized into two sections — Defects and Spec & Contracts (localize headings to the report language). List major pre-existing risks separately and state whether they threaten current delivery safety. Combine remaining pre-existing and low-severity items at the end in at most 3 lines. If there are no substantive issues, say so directly and list unreviewed scope. Do not quote code or specs verbatim.
```

`review-quick` checks correctness and spec, plus any explicit low-risk failure hypothesis. `review-main` (Standard and above) inspects the full diff—failure hypotheses are focus points, and issues outside the list MUST still be reported.

## Targeted Re-Check

Choose context per §5 of `SKILL.md`. New tasks MUST use the full self-contained brief below. ONLY when resuming the Round 2 thread in Round 3 may you omit already-shared `Baseline`, `Stop rule`, `Out of scope`, and original failure scenarios—while ALWAYS keeping `Round`, pending items, dispositions, delta, verification, and the Round 3 `Output` rules.

```text
Report language: <user's language>
Round: <Round 2 (first re-check, fresh independent context) / Round 3 (second re-check, final closing)>
Baseline: base <full SHA>, prev_head <full SHA>, new_head <full SHA>; intent & evidence boundary (1–2 sentences, with REVIEW.md / spec paths)
Re-check checklist: <each item with original finding ID, location, original failure scenario (1–2 sentences), and disposition (fixed / evidenced / won't-fix + rationale). Verify along the original scenario and check whether new guards break normal usage>
Closed items summary (optional): <1–3 lines of items marked REFUTED or known limitations in prior rounds; do not reopen without new evidence overturning the prior conclusion>
Delta: `git diff <prev_head>..<new_head>`
Verification: <deterministic checks and regression test results run on new_head>
Stop rule: If checking goes outside the evidence boundary, mark unverified and stop digging; finish checking everything else normally.
Out of scope / do not report: <REVIEW.md exclusion list; items already covered by passed checks above; pure style>
Output (write in the report language; report any new regressions using the Finding Format below):
- Round 2: Confirm item by item whether each original failure mechanism is fixed and whether the delta introduces or amplifies substantive regressions. Do not re-review untouched code.
- Round 3: Report each item as resolved, still reproducible, or insufficient evidence (localized to the report language), and check ONLY whether the final rework directly introduced blocking regressions without expanding scope. If you incidentally encounter a major security, authorization, or data-loss risk, state its realistic trigger basis and impact on current delivery; record any other out-of-scope issues only as residual risk.
```

## Finding Format

Every finding MUST include:

- `id`: Unique within the seat, e.g. `M1`, `V2`
- `location`: `file:line`; list all locations for repeated instances
- `category`: Lens name, e.g. `correctness`, `spec`, `trust`, `concurrency`, `contract`, `platform`, `test`, `architecture`
- `severity`: `high`, `medium`, or `low`
- `vs_base`: `introduced`, `amplified_or_newly_reachable`, `pre_existing`, or `insufficient_evidence`
- `failure_scenario`: Actual source of input/state → trigger condition → erroneous outcome and impact. If reproduced only via a contrived example, state which premises remain unconfirmed.
- `evidence_type`: `code`, `spec`, `repo_rule`, or `judgment` (explicitly label judgment calls)

Conclude by stating whether any substantive findings exist, plus unreviewed scope and open decisions—if none, say so directly without padding.
