# Antigravity CLI

等待方式一律按回执 `next` 执行。`provider: "antigravity"`；用户点名时的写法示例：

```json
{"model": "gemini-3.8-flash", "effort": "high"}
```

员工通过 `agy acp` 运行（需 agy 1.5.1+），沿用已有 CLI 登录。同一原生 `session_id` 续接可为本轮指定模型与推理档；服务已在任务正文后自动附加工作目录 `cwd` 锚定说明并记入 `defaults_applied`，验收时仍核对实际执行证据。

权限档位映射：缺省「完全放开」传 `dangerously_skip_permissions=true`，「自动」传 `mode=auto`（需确认时交 boss 代答 `prompt_pending`）。

后台工作仍能唤醒本轮时，派发会等后续回复；只剩后台工作时取消可交回已有回复。配额重置时间优先从错误读取，缺失时用 agy 无界面用量查询。

## 项目规则

agy 在非空 `cwd` 中会加载项目规则（含 `@[label](path)` 引用）、hooks 及 `.agents/agents/*.md`。需要规则隔离时用独立空目录或 `isolated=true`，限制写进 prompt。
