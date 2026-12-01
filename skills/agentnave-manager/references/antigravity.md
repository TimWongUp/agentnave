# Antigravity CLI

Antigravity 作宿主时按回执 `next` 选择等待方式（App 内外终端一致，不再由 App 键入唤醒）：已验收版本的交互 `agy` CLI（1.5.14 及以上）会在 `next` 里给出只读等待命令，照常原样运行（超过 10 秒自动转入后台，不挂阻塞 `wait`），命令返回（含 10 秒内前台直接返回）后按输出行处理——`ready` 或 `expired` 调 `wait(wait_seconds=0)` 收取并按新回执续等，`already_watching` 或 `all_done` 直接结束本轮，`service_gone` 回到当前连接核对；Antigravity App、非交互模式或未确认版本的 `agy` 仍按 `next` 前台 `wait`。

通常省略 `model`、`effort`，由服务按 App 里的组员设置传入；用户点名模型或档位时才传，直接派；被拒时把报错里的候选告诉用户，换模型或账号须用户授权。

`provider: "antigravity"`；用户点名时的写法示例：

```json
{"model": "gemini-3.8-flash", "effort": "high"}
```

员工通过 `agy acp` 运行，要求 agy 1.5.1 或更新版本，沿用已有 CLI 登录。用同一原生 `session_id` 续接，可为本轮选择模型与推理档。

缺省「完全放开」由服务传入 `dangerously_skip_permissions=true`。「自动」传 `mode=auto`，agy 自动放行常规改动和安全命令，需确认时交 boss 代答。两档都可处理原生提问。见到 `prompt_pending` 按回执调用 `answer_prompt`，权限只答本次请求。档位套用值记在 `defaults_applied`；调用方显式传 `mode`、`sandbox`、`dangerously_skip_permissions` 任一个时，服务不套整档。仅在用户明确要求时显式传这些权限键。

后台工作仍能唤醒本轮时，派发会等后续回复。长时间等待按回执处理；只剩后台工作时取消，可交回已有回复。配额重置时间优先从错误读取，缺失时用 agy 的无界面用量查询。

## 项目规则

agy 在非空 `cwd` 中会加载项目规则（含 `@[label](path)` 文件引用）、hooks，子代理入口也会发现目录内的 `.agents/agents/*.md`。需要内容或规则隔离时用独立空目录或 `isolated=true`；服务不禁用工具，限制写进 prompt。

## 项目目录

在项目内执行任务时，将项目绝对路径传给 `cwd`，并在交接 prompt 中明确同一路径。要求 CLI 将终端工具的 `Cwd` 显式设为该绝对路径，先执行只读 `pwd`，确认一致后再进行项目操作；后续项目命令沿用该目录。目录不符或无法设置时，停止项目操作并报告实际目录。临时交接文件的位置不改变目标目录。

`cwd` 设置 CLI 进程启动目录与原生会话工作目录，不限制内部 Agent 为终端另选 `Cwd`；上述交接要求是行为约束，不是目录隔离或强制保证。验收时核对实际执行证据，不能仅凭启动参数判定目录正确。

ACP 用 `cwd` 选择工作目录。`project` 已退休，旧会议续开时自动剔除。不同目录的任务应分别核验实际终端路径。
