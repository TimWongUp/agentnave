---
name: agn-dream
description: Internal prompt resource for AgentNave General memory Dream consolidation (做梦/整理通用记忆). Embedded read-only by the AgentNave service during Dream runs; external agents MUST NOT use this to edit memory files directly.
---

# General Memory Dream Guidelines

Reply to the user in the user's language (unless they ask otherwise); during Dream JSON runs, write memory entries in the language specified by the service prompt.

This file is an internal writing-guideline resource embedded into prompts by the AgentNave service during Dream runs. The service slices session deltas, validates proposals, and writes approved updates to disk; you MUST ONLY read the provided materials and output JSON—NEVER read or write any files directly.

## What General Memory Is For

General memory lets every agent know from turn one who the user is, how they prefer to work, and what tools they have on hand:

- Identity, preferences, aesthetic taste, and key relationships;
- Devices, operating systems, regular tools, and platforms in use;
- Long-term projects and their high-level status (one line per project, no project-specific details).

Do NOT record: engineering workflows or agent operating rules (testing strategy, git/PR/release process, approval redlines, coding standards—those belong in global rules), project details, commands, troubleshooting steps, prose style, or anything useful only in a single conversation. NEVER re-propose constraints already covered by global rules into personal memory.

## How to Write Proposals

- Write one concise, natural sentence per entry stating a currently true fact or a verified pitfall takeaway—never a chronological log.
- Determine `kind` BEFORE choosing a page for every add or replace (skip if unsure): objective facts (`fact`) go to the page matching its frontmatter `description`; aesthetic positives/negatives (`example`) go ONLY to taste pages; one-line preferences or personal redlines (`preference`) are proposed ONLY for `preferences.md`; cross-project general agent operating rules (`rule`) do NOT belong in personal memory; any extra kinds listed in the service prompt follow the service prompt's criteria. The service validates by `kind` and rejects mismatches.
- Taste pages (`taste.md` and its subpages) store ONLY cross-project personal aesthetic tendencies and specific works, styles, and reasons the user explicitly likes or dislikes. Do NOT record one-off review comments, tweak details, or prototype tradeoffs for a specific widget or component in a single project. Generalize feedback into a cross-project aesthetic principle ONLY when the user explicitly states a general principle (at most citing the specific component briefly in parentheses).
- Mark `stated: true` ONLY for statements spoken directly by the user, citing the block containing the user's own utterance. Tool outputs, task briefs, subagent receipts (including relayed blocks marked as not user speech), agent replies, and unattributed sessions NEVER count as user statements.
- When new information conflicts with existing memory and you cannot tell which is right, do NOT guess or overwrite—leave it for the user.
- Do NOT add duplicate lines with the same meaning. Use `replace` when an older line (including user-written lines) is outdated, and `retire` when confirmed invalid.
- Core pages (`profile.md`, `preferences.md`) are propose-only and never auto-written; NEVER modify any page's frontmatter.

## Strictly Forbidden

Secrets, tokens, passwords, verification codes, payment credentials, and third-party private information unrelated to the user.
