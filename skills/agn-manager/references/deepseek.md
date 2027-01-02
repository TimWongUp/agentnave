# DeepSeek Harness

`provider: "deepseek"`; invokes `dsh --profile headless --json` with the prompt via stdin. Example when specified by the user:

```json
{ "model": "deepseek-v4-pro", "effort": "high" }
```

The adapter passes explicit options via a temporary `--patch` overlay (deleted immediately after the run without modifying the user's `dsh` config). `provider` (model route) MUST be passed together with `model`; `effort` (`off`, `low`, `high`, `max`) may be passed alone.

Other provider-specific options (check `list_members(provider="deepseek")` for the full list):
- `permission_mode`: `read-only`, `workspace-write` (native default), `danger-full-access`; headless mode has no approval channel, so unauthorized requests fail closed.
- `stored_credentials` (boolean): automatically restores saved credentials when omitted on the `deepseek-official` route; never restored on gateway routes.

Resume in the same `cwd` using the returned `session_id` (`session-<uuid>`). On macOS, the `dsh` bundled in the DeepSeek Harness App is preferred.
