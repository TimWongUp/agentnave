# Pi Coding Agent

等待方式一律按回执 `next` 执行。`provider: "pi"`；用户点名时 `model` 可用 `provider/model`，`effort` 映射为 `--thinking`（`off`、`minimal`、`low`、`medium`、`high`、`xhigh`、`max`）。

其他专有选项（完整列表查 `list_members(provider="pi")`）：`provider`（模型后端，须同时传 `model`）与 `tools`（原生工具允许列表）。Pi 没有内置文件或进程权限隔离，且会自动加载工作目录中的 `AGENTS.md`。

用结果返回的 `session_id` 在相同 `cwd` 续接。
