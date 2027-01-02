# Review Lenses

Lenses are focus areas, not seats or models. **Correctness** is mandatory on every review; pick additional lenses by failure hypotheses and list them in the brief. One seat may carry multiple lenses. Custom lenses defined in a project's `REVIEW.md` carry equal weight and take precedence on conflict.

## Correctness (Mandatory)

Inspect the full diff for concrete bugs, regressions, boundary failures, and error-handling gaps. Work through every angle without letting one suppress another:

- **Line-by-line**: Read every hunk, then read the entire enclosing function (untouched lines inside modified functions are in scope). Ask what input, state, timing, or platform breaks it.
- **Removed behavior**: For every deletion or replacement, identify what invariant it previously enforced and where the new code re-enforces it—missing guards, lost error paths, narrowed validation, or deleted valid tests are prime candidates.
- **Callers & callees**: Check whether callers break under new preconditions, return shapes, exceptions, or ordering assumptions, and whether other changes in the same diff make callees unsafe.
- **Language traps**: Falsy zero/empty values, mutable defaults, loop-variable closures, timezone and floating-point comparisons, and other language/framework pitfalls.
- **Wrappers & forwarding**: Verify new or edited caches, proxies, decorators, and adapters forward every method to the wrapped object rather than bypassing to globals or registries.
- **Final sweep**: Re-read the diff with your list in hand purely for omissions—dropped guards on moved code, flipped config defaults, narrowed lock scopes, side-effecting predicates, asymmetric test setup/teardown.

## Spec & Scope

Check against specs, Issues, ADRs, and PR descriptions: missing or partial implementations, literal compliance with wrong behavior, unrequested contract changes, and out-of-scope drive-by edits.

## Trust & Data

Trace real data flows across trust boundaries: authorization, credential and environment isolation, injection, path traversal, irreversible writes, and data loss. State the attack prerequisite or trigger path, impact, and evidence location; do NOT escalate theoretical risks with no viable path.

## Concurrency & State

Races, re-entrancy, lock scope, partial failure and retries, cancellation and cleanup, process/file ownership, and post-crash residual state.

## Contracts & Compatibility

Public interfaces, config and data file formats, cross-process/cross-language contracts, migration and rollback, compatibility with older clients and data, and whether shared definitions and fixtures stay in sync across sides.

## Platform

Differences across OS, shell, encoding, path separators, line endings, permission models, and process models—especially behavior on platforms not tested locally.

## Tests

Verify whether tests actually protect target behavior: do assertions verify outcomes, are isolation and determinism trustworthy, and are failure paths and regressions guarded? Flag coverage-chasing, duplicated production logic, or implementation-coupled tests without demanding new test frameworks for a single change. Specifically check whether the change quietly relaxes verification standards (deleting or weakening assertions, adding gate exemptions, loosening thresholds, turning failures into skips, shrinking check scope, or altering golden baselines) without justification; ordinary test additions or justified contract evolution do not count.

## Architecture & Docs

Misplaced responsibilities, hidden coupling, duplicated sources of truth, or deviations from the current architectural baseline or ADRs without matching ADR updates. Where the project defines doc ownership, check that required docs were updated and do not contradict code behavior.

## Excluded from Pre-Merge Gating

Simplification refactors (`simplicity` suggestions such as removing abstractions or merging forwarding layers) are NOT pre-merge review lenses—review them as separate tasks when wanted. Personal style, line counts, and file counts are never findings by themselves.
