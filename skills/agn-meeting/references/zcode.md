# ZCode

`provider: "zcode"`; call `list_members(provider="zcode")` on first use. ZCode supports both Supervisor and Worker roles; as Supervisor, same-CLI seats are excluded from private dispatch but can still join meetings.

Workers run via ZCode's native `app-server --stdio`, preserving native auth and sessions. On macOS without a standalone CLI, the official Node bundle inside ZCode.app can be used (requires an executable `node`). Windows and Linux use `zcode` on `PATH`.

`model` uses `providerId/modelId` from ZCode's model catalog (e.g., `my-route/my-model`); bare model names work only when uniquely matched. `effort` maps to native `thoughtLevel`, with allowed values depending on the chosen model. Some routes require `effort` whenever `model` is specified; on native rejection, return the original error without substituting models. Omitted fields preserve native defaults, and per-session model settings are not written as workspace defaults.

`permission_mode` supports `auto`, `build`, `edit`, `plan`, `yolo`, and `guarded`. Because ZCode's `auto` is an unimplemented reserved mode, both **Auto** and **Full access** map to `yolo` (including on resume).

Resume in the same `cwd` using the returned native `sess_...` `session_id` (NEVER the invocation ID). Ordinary tasks keep native configs and tools. When the host provides no native Supervisor session ID, generate and reuse a per-chat UUID per `SKILL.md`—NEVER hardcode a fixed chat ID in shared MCP config.

Host user-level MCP: `mcp.servers.agentnave` in `~/.zcode/cli/config.json`; Skill: `~/.zcode/skills/agn-manager`. Start a new session or restart ZCode after changes.
