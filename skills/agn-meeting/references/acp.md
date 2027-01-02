# 通用自定义 ACP CLI (`acp`)

`provider: "acp"`，仅作员工侧通用桥接（不作主管宿主）。首次使用先调用 `list_members(provider="acp")`。

配置保存在数据根 `<data_root>/acp.json`（也可在托盘「设置 → 应用 → 自定义 ACP CLI」中可视化管理），支持登记任意遵循标准 Agent Client Protocol (ACP) 的第三方 CLI（如 Goose ACP 等）。

参数说明：
- `profile`：指定 `acp.json` 中的配置 ID（工位可通过 `acp_profile` 绑定）；省略时自动选用 `default_profile` 或唯一配置，若 `acp.json` 未配置则回退 PATH 中的 `acp`。
- `permission_mode`：支持 `ask`、`allow_all`、`deny_all`（App「自动」对应 `ask`，「完全放开」对应 `allow_all`）。
- `model` / `effort`：透传为标准 ACP 会话配置项，省略时不注入隐式默认值。

续接默认使用 `session/load`（可在 `acp.json` 对应配置中通过 `resume_method` 自定义）。OpenCode 已作为内置 Provider（`provider: "opencode"`）直接管理，无需在 `acp.json` 中重复配置。
