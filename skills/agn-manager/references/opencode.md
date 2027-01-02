# OpenCode

`provider: "opencode"`，首次使用先调用 `list_members(provider="opencode")`。OpenCode 同时支持主管和工位；作为主管时同类工位按 App 中「同款 CLI」设置处理，仍可参与会议。

工位通过 `opencode acp` 经 AgentNave 通用 `acp_core`（标准 ACP JSON-RPC 2.0）运行，支持流式进展、工具活动、用量透传、原生权限弹框代答与冷续接。

`permission_mode` 支持 `ask`、`allow_all`、`deny_all`。App 权限档位中「自动」对应 `ask`，「完全放开」对应 `allow_all`。省略参数保留原生默认，不注入隐式模型或环境变量。

使用结果返回的原生 `session_id` 在相同 cwd 经 `session/load` 续接。

宿主用户级 MCP：`$OPENCODE_CONFIG_DIR`（默认 `$XDG_CONFIG_HOME/opencode` 或 `~/.config/opencode`）下的 `opencode.json`（若已有 `opencode.jsonc` 且无 `opencode.json` 则读写 `opencode.jsonc`）中的 `mcp.servers.agentnave`，条目格式严格遵循 OpenCode 官方 local MCP schema（`type: "local"`、`command: [...]`、`environment: {...}`、`timeout: 360000`，不含 `enabled`/`args`/`env`）；全局规则为 `AGENTS.md`，Skill 目录为 `<opencode_root>/skills/agn-manager`。修改后重启 OpenCode。
