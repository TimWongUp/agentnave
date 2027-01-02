# OpenCode

`provider: "opencode"`; call `list_members(provider="opencode")` on first use. OpenCode supports both Supervisor and Worker roles; as Supervisor, same-CLI seats follow the App's **Tasks for its own CLI** setting and can still join meetings.

Workers run via `opencode acp` over AgentNave's generic `acp_core` (standard ACP JSON-RPC 2.0), supporting streaming progress, tool activity, usage pass-through, native permission prompts, and cold resume.

`permission_mode` supports `ask`, `allow_all`, and `deny_all`. In App permission tiers, **Auto** maps to `ask` and **Full access** maps to `allow_all`. Omitting options preserves native defaults without injecting implicit models or environment variables.

Resume in the same `cwd` via `session/load` using the returned native `session_id`.

Host user-level MCP: `mcp.servers.agentnave` in `opencode.json` under `$OPENCODE_CONFIG_DIR` (defaults to `$XDG_CONFIG_HOME/opencode` or `~/.config/opencode`; if `opencode.jsonc` exists without `opencode.json`, read/write `opencode.jsonc`). Entry format strictly follows OpenCode's official local MCP schema (`type: "local"`, `command: [...]`, `environment: {...}`, `timeout: 360000`—no `enabled`, `args`, or `env`). Global rules live in `AGENTS.md`, and the Skill directory is `<opencode_root>/skills/agn-manager`. Restart OpenCode after changes.
