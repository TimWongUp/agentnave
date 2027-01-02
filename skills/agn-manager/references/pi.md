# Pi Coding Agent

Always follow receipt `next` for waiting. `provider: "pi"`; when specified by the user, `model` accepts `provider/model`, and `effort` maps to `--thinking` (`off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`).

Other provider-specific options (check `list_members(provider="pi")` for the full list): `provider` (model backend; MUST be passed together with `model`) and `tools` (native tool allowlist). Pi has no built-in file or process permission isolation and automatically loads `AGENTS.md` from `cwd`.

Resume in the same `cwd` using the returned `session_id`.
