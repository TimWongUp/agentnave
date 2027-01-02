# Briefs & Steering

## Initial Dispatch

An ordinary dispatch brief only requires a task name and body. State clearly what to do in a short phrase; do NOT include model names. With `start_agent`, put the task name in `role` and the body in `prompt`. A fresh recipient cannot see the main conversation—make the brief self-contained, specify the exact scope and boundaries, and restate mandatory rules.

The four items below are optional guidance—adapt to the task. None are mandatory, headings are not required, and a single paragraph is fine:

- **Goal**: What to do and why?
- **Context**: What facts, decisions, or materials help the recipient judge?
- **Constraints**: What rules apply, and what MUST NOT be touched?
- **Acceptance criteria**: What defines done, and what should be returned?

NEVER include secrets or sensitive information. When authorization is involved, state explicitly how far the recipient may go. For independent verification, provide the question and raw evidence without revealing your hypothesis or conclusion up front.

## Dispatch & Resume

- For new AGN tasks, `role` MUST be 1–40 printable characters and is required for Team leads, reviews, and automatic seat picking. Group-channel `dispatch` uses `--role`. Named Specialists omit `role` (the service uses the Specialist's own name). `session_id` resumes and [in-place Team lead retries](dispatch.md) may omit `role` to keep the original name. See [T3 Hybrid Orchestration](t3.md) for T3 task naming and `brief_suffix`. See `agn-review`'s `references/brief.md` for review briefs.
- When resuming or requesting rework on the same thread, include only new information and what to do in this turn. You may attach completed messages such as review findings via [`forward`](workflows.md#pipelines).
- Long reports are delivered in chunks by the service. Each invocation retains up to 1 MiB of stdout and 64 KiB of stderr; exceeding the limit fails with `output_limit_exceeded` and terminates the task.

## Steering & Interrupting

Use [`send_to_agent`](collab.md) to steer or queue instructions for a running private task. Interrupt-and-resend terminates in-flight commands and background processes without undoing already-executed side effects. Collect both the interrupted turn and the new turn via `wait` per receipt `next`. If a queued instruction is voided, `voided_queue` in `wait` explains why. Answer native prompts with `answer_prompt`; for meeting seats, see [Sessions & Meetings](studio.md).
