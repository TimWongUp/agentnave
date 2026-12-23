# CodeBuddy Code

`provider: "codebuddy"`；用户点名时的写法示例：

```json
{"model": "glm-5.3-flash", "effort": "max"}
```

## 非交互权限与验收

AgentNave 通过 `--print` 调用 CodeBuddy，无法弹出交互确认。因为 CodeBuddy 的 `auto` 在 `--print` 下仍会拒绝命令，其「自动」与「完全放开」两档均映射为 `bypassPermissions`。

CodeBuddy 可能把权限拒绝写入工具结果和最终回答，同时以 `succeeded` 结束；按主 Skill 验收实际执行证据，拒绝后未完成的操作按未完成处理。
