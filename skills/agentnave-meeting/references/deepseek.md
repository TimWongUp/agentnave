# DeepSeek Harness

`provider: "deepseek"`；对应 `dsh --profile headless --json`，prompt 经 stdin 传入。用户点名时示例：

```json
{ "model": "deepseek-v4-pro", "effort": "high" }
```

Adapter 通过临时 `--patch` 覆盖层传递显式选项（调用结束即删除，不改用户的 dsh 配置）。`provider`（模型路由）须与 `model` 同传；`effort`（`off`、`low`、`high`、`max`）可单传。

其他专有选项（完整列表查 `list_members(provider="deepseek")`）：
- `permission_mode`：`read-only`、`workspace-write`（原生默认）、`danger-full-access`；headless 无审批通道，越权请求失败关闭。
- `stored_credentials`（布尔）：路由为 `deepseek-official` 且未传时自动恢复已保存认证，网关路由不恢复。

用结果返回的 `session_id`（`session-<uuid>`）在相同 `cwd` 续接。macOS 优先使用 DeepSeek Harness App 内置的 `dsh`。
