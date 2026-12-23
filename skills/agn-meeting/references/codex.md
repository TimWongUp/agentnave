# Codex CLI

`provider: "codex"`；用户点名时的写法示例：

```json
{"model": "gpt-6.1-sol", "effort": "high"}
```

Codex 一律经 `codex app-server` 运行，非 Git 目录也能直接运行，无需传参。

权限档位映射：
- 「自动」传 `"approve_for_me": true`（在 `workspace-write` 沙箱内由自动审核放行；不能与 `sandbox` 或 `dangerously_bypass_approvals_and_sandbox` 同传）。
- 「完全放开」（缺省）传 `"dangerously_bypass_approvals_and_sandbox": true`（跳过审批并关闭沙箱）。
- `sandbox` 支持 `read-only`、`workspace-write`、`danger-full-access`，续接同样生效。
