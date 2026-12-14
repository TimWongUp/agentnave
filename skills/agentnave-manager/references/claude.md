# Claude Code

等待方式一律按回执 `next` 执行。如果 `wait` 报的是宿主的工具超时（而不是正常返回 `wait_elapsed`），说明这条连接的超时还没补到 1500 秒以上：任务仍在运行，本会话改传 `wait_seconds=270` 并先对相关 `ids` 调 `wait(wait_seconds=0)` 或 `read_conversation` 核对；重连或重启 Claude Code 后恢复省略。

`provider: "claude"`；用户点名时的写法示例：

```json
{"model": "claude-opus-5-5", "effort": "medium"}
```

权限档位「自动」传 `permission_mode=auto`，「完全放开」传 `bypassPermissions`，另附 `permission_fallback` 指向另一档；所选模式不可用时服务自动改用另一档重跑并在 `warnings` 注明。

各平台一律以交互模式运行，任务与会议席位都可能收到 `prompt_pending`；出现时按主 Skill 代答边界调用 `answer_prompt`。准备阶段目录相符的信任屏和外部 CLAUDE.md 导入由服务自动确认（Claude 会写进 `~/.claude.json`，属持久放行先问用户的限定例外）。

```json
{"invocation_id":"<wait 中的句柄>","prompt_id":"<弹框编号>","manager_session_id":"<本聊天原生 ID>","decision":"allow"}
```

提问框改传 `answers={"题目原文":"选项或填写的答案"}`，省略 `decision`。计划确认（`ExitPlanMode`）按权限框答：允许即批准计划，拒绝附理由。画面出现弹框但 hook 通道未收到时会报受阻，由 boss 检查，不猜按键。
