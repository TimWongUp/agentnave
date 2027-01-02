# Antigravity CLI

Always follow receipt `next` for waiting. `provider: "antigravity"`; example when specified by the user:

```json
{"model": "gemini-3.8-flash", "effort": "high"}
```

Workers run via `agy acp` (requires `agy` 1.5.1+) using the existing CLI login. Resuming the same native `session_id` may specify a model and reasoning effort for the turn; the service automatically appends a `cwd` anchoring note after the task prompt, though you MUST still verify actual execution evidence.

Permission tier mapping: default **Full access** passes `dangerously_skip_permissions=true`; **Auto** passes `mode=auto` (confirmations surface as `prompt_pending` for the Supervisor).

While background work can still wake the current turn, dispatch waits for follow-up replies; if only background work remains, cancelling returns the reply already written. Quota reset times are read from errors first, falling back to `agy` headless usage queries when missing.

## Project Rules

In a non-empty `cwd`, `agy` loads project rules (including `@[label](path)` references), hooks, and `.agents/agents/*.md`. When rule isolation is required, use a separate empty directory or `isolated=true` and state constraints in the prompt.
