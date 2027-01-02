# Claude Code

Always follow receipt `next` for waiting. If `wait` fails with a host tool timeout (rather than returning `wait_elapsed` normally), this connection's timeout has not yet been raised above 1500 seconds: the task is still running, so pass `wait_seconds=270` for the rest of this session and inspect via `wait(ids=[affected handles], wait_seconds=0)` or `read_conversation` first; resume omitting `wait_seconds` after reconnecting or restarting Claude Code.

`provider: "claude"`; example when specified by the user:

```json
{"model": "claude-opus-5-5", "effort": "medium"}
```

Permission tier mapping: **Auto** passes `permission_mode=auto`, **Full access** passes `bypassPermissions`, each with `permission_fallback` pointing to the other tier; if the selected mode is unavailable, the service automatically retries with the fallback and notes it in `warnings`.

Claude runs interactively on all platforms, so both tasks and meeting seats may emit `prompt_pending`; handle via `answer_prompt` per the prompt-answering rules in `SKILL.md`. Matching-directory trust screens and external `CLAUDE.md` imports during startup are auto-confirmed by the service (Claude persists them to `~/.claude.json`, a narrow exception to asking the user before persistent grants).

```json
{"invocation_id":"<handle from wait>","prompt_id":"<prompt id>","manager_session_id":"<chat native id>","decision":"allow"}
```

For question prompts, pass `answers={"<exact question text>":"<option or answer>"}` and omit `decision`. Answer plan confirmations (`ExitPlanMode`) like permission prompts: `allow` approves the plan, `deny` includes a reason. If a prompt appears on screen without arriving over the hook channel, the service reports blocked for the Supervisor to inspect—NEVER guess keystrokes.
