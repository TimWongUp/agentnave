# CodeBuddy Code

`provider: "codebuddy"`; example when specified by the user:

```json
{"model": "glm-5.3-flash", "effort": "max"}
```

## Non-Interactive Permissions & Acceptance

AgentNave invokes CodeBuddy via `--print`, which cannot display interactive prompts. Because CodeBuddy's `auto` mode still denies commands under `--print`, both **Auto** and **Full access** map to `bypassPermissions`.

CodeBuddy may record permission denials inside tool outputs and its final reply while still finishing as `succeeded`; verify actual execution evidence per `SKILL.md` and treat denied operations as incomplete.
