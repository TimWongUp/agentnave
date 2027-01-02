# Codex CLI

`provider: "codex"`; example when specified by the user:

```json
{"model": "gpt-6.1-sol", "effort": "high"}
```

Codex always runs through `codex app-server` and works directly in non-git directories with no extra flags.

Permission tier mapping:
- **Auto** passes `"approve_for_me": true` (approved by automatic review inside the `workspace-write` sandbox; MUST NOT be combined with `sandbox` or `dangerously_bypass_approvals_and_sandbox`).
- **Full access** (default) passes `"dangerously_bypass_approvals_and_sandbox": true` (skips approvals and disables the sandbox).
- `sandbox` supports `read-only`, `workspace-write`, and `danger-full-access`, and applies on resume as well.
