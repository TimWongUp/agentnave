# Custom ACP CLI (`acp`)

`provider: "acp"`; Worker-side generic bridge only (not a Supervisor host). Call `list_members(provider="acp")` on first use.

Configuration lives in `<data_root>/acp.json` (also manageable in the tray under **Settings → Apps → Custom ACP CLIs**), allowing any third-party CLI implementing the standard Agent Client Protocol (ACP) (e.g., Goose ACP).

Options:
- `profile`: Profile ID in `acp.json` (seats may bind via `acp_profile`); omitting uses `default_profile` or the sole profile, or falls back to `acp` on `PATH` if `acp.json` is unconfigured.
- `permission_mode`: Supports `ask`, `allow_all`, and `deny_all` (App **Auto** maps to `ask`, **Full access** maps to `allow_all`).
- `model` / `effort`: Passed through as standard ACP session options; omitting injects no implicit defaults.

Resume defaults to `session/load` (customizable per profile via `resume_method` in `acp.json`). OpenCode is managed directly as a built-in provider (`provider: "opencode"`) and does not need to be duplicated in `acp.json`.
