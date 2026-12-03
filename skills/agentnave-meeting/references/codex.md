# Codex CLI

通常省略 `model`、`effort`，由服务按 App 里的组员设置传入；用户点名模型或档位时才传，直接派；被拒时把报错里的候选告诉用户，换模型或账号须用户授权。

`provider: "codex"`；用户点名时的写法示例：

```json
{"model": "gpt-6.1-sol", "effort": "high"}
```

Codex 一律经 `codex app-server` 运行，非 Git 目录也能直接运行，无需传参。

`sandbox`（`read-only`、`workspace-write`、`danger-full-access`）设定本次调用的原生沙箱模式，续接同样生效；它是权限类参数，只能来自 App 默认值或用户明确要求。

`"approve_for_me": true` 由 Codex 的自动审核批准工具调用，命令在 `workspace-write` 沙箱内运行（服务以 `--config` 设定，新任务与续接相同）；不能与 `sandbox` 或 `dangerously_bypass_approvals_and_sandbox` 同传。它是权限档位「自动」对应的选项，也是权限类参数。

`"dangerously_bypass_approvals_and_sandbox": true` 开启原生 YOLO，本次调用及续接都跳过审批并关闭沙箱。它是权限档位「完全放开」（缺省）对应的选项，由服务套用；boss 自己显式传它时，仅在用户同时授权这两项时使用。传 `false` 或省略（且无 App 默认值）不加参数、继承原生设置，不会强制恢复沙箱或审批；CLI 已存配置不变。
