# ADR-0176：AGN 新派任务必填工作标题

- 状态：已接受
- 日期：2026-12-28
- 修订 [ADR-0018](0018-office-workspace-desks-and-meeting-rooms.md) 的私聊可选角色、[ADR-0117](0117-private-dispatch-without-skill.md) 的新任务参数与 [ADR-0160](0160-task-scoped-three-tier-swarm.md) 的组内派发合同。
- 修订 [ADR-0133](0133-dispatch-by-context-and-deliverable-granularity.md) 和 [ADR-0137](0137-rule-block-budget-and-on-demand-members.md) 在普通派发 Skill 和全局编排规则块中的简报写法。

## 背景

办公室里只看到模型名时，主管很难分辨同一模型在做哪项工作。私聊的角色标签常被省略，组长的受控通道也没有传入标题的入口。标题由派发者填写，避免从可能含敏感信息的正文猜测。

## 决定

- `start_agent` 新派每项工作都填 `role`，包括组长、评审和自动选位。它是工作短标题，沿用去首尾空白后 1–40 个可打印字符的校验。顶层 `title` 仍为可选的会话名。服务在选位和启动前检查整批，缺名或标题无效时指出任务项并拒绝整批。其他启动失败的逐项回执不变。
- 组内 `dispatch` 新增 `--role`，服务端在自动选位和入队前执行相同校验。两条路径均用既有任务记录和办公室视图，无需迁移。点名专业员工免填，`start_bot` 和匹配到专业员工的派发都用员工本名。
- `session_id` 续接和符合条件的组长 `conversation_id` 原地重派省略标题时沿用原名，旧的无名线程仍可继续。普通新任务仅归入已有会话仍须填名。因有这些例外，工具在字段说明中提示条件，在调用时检查。
- 显式工位决定选位和评审身份。识别实现者时也按 [ADR-0140](0140-review-slots-and-lens-decoupling.md) 解析工位，未填工位时只保留旧评审别名的兼容行为。标题不授予权限。会议和 T3 接口不变。

## 简报写法与依据

用户的原则是「简报应该参考其他两家的，他们没做的我们尽量也不去约束」。普通派发的简报只要求任务名和正文。接手的人看不到主对话，需要足够具体的任务和清楚的边界。目标和原因、背景、限制、完成标准和期望返回的内容都可按需说明，不设必写项、小标题或固定顺序。续接与整改只需补充变化和本次任务。安全与授权边界、工具用法仍然适用。全局编排规则块要求简报自包含、说清边界，不放密钥和敏感信息，具体写法见 `agn-manager`。专用评审简报和服务附言保持不变。

- Claude 的 [Agent 输入类型](https://code.claude.com/docs/en/agent-sdk/typescript#agent) 只有 `description` 和 `prompt` 必填。[Claude Code 子代理文档](https://code.claude.com/docs/en/sub-agents) 说明普通新子代理看不到主对话，必须遵守的规则要随任务重述，继承对话的 fork 例外。[Anthropic 的研究系统实践](https://www.anthropic.com/engineering/multi-agent-research-system) 建议交代目标、输出格式、可用工具与来源、任务边界。
- Codex 的 [`spawn_agent` 定义和派发说明](https://github.com/openai/codex/blob/966b4b19/codex-rs/core/src/tools/handlers/multi_agents_spec.rs) 只要求 `task_name` 和 `message`，强调子任务具体、自包含、边界清楚，聚焦下一步需要的产出。并行改代码时分开写入范围，返回改过的文件路径。[Codex 通用建议](https://learn.chatgpt.com/guides/best-practices) 给出目标、背景、限制和完成标准四个提示，作为[普通简报参考](../../skills/agn-manager/references/briefs.md)的依据。
