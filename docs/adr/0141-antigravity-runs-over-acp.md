# ADR-0141：Antigravity 员工派发改用 ACP

- 状态：部分修订
- 日期：2026-12-01
- 2026-12-08 修订：支持运行中及后台等待期的并发 `session/prompt` 实时引导（见 [ADR-0143](0143-layer2-controlled-collab-and-queue.md) 第 4 节），并过滤暖池轮间迟到控制帧；相关交棒与避坑做法参考 [T3 Code](https://github.com/pingdotgg/t3code)（MIT，commits `cfd24da4a7`、`e24f0c7154`、`479c0424b3`、`e389f8cbcc`）。
- 2026-12-15 修订：退休派发选项 `agent`，不再向 `agy acp` 传递 `--agent`，旧 `members.json` 模型默认选项与旧会议续开时同样自动忽略／剔除。

Google 已允许第三方驱动通过 ACP 或无界面模式调用原版 agy。仓库在 macOS 实测过 ACP 与交互会话可相互续接，两种方式共用额度。agy 1.5.21 的实测还确认了完整模型 ID、推理档、模式、原生表单、冷续接和后台唤醒更新。

## 决定

- 服务通过专用 helper 驱动原版 `agy acp`，沿用 Provider supervisor 及默认 CLI 登录目录。要求 agy 1.5.1 或更新版本。会话续接使用原生 ID，显式模型、档位和模式由协议设置并核对。退休派发选项 `project`，旧会议续开时剔除。工作目录仍由调用方提供。
- 完全放开仍是默认档，调用原生跳过权限开关。自动档选择 agy 的 auto 模式。逐次权限请求和原生提问交由拥有该任务的 boss 代答。答复不改变持久规则。
- 保留能唤醒同一 Invocation 的本轮后台工作。ACP 回合响应与后台结算分别判断。已有回复、只余后台工作时沿用等待提醒和取消后交回回复的合同。原生会话记录只读，用来识别本轮静默上游失败、后台工作及实际模型。读不到时按协议所见结算。
- **运行中受控实时引导（Live Steer）**。`agy >= 1.5.0` 在回合运行中或后台等待／唤醒期收到新 `session/prompt` 时，会给旧请求返回 `stopReason="end_turn"` 并在不发 `session/cancel`、不中断在途工具与子代理的前提下切到新请求继续执行（参考 T3 Code `cfd24da4a7`、`e24f0c7154`）。helper 经同一 stdin 管道接收带 `turn_seq` 的 `agentnave_steer`：轮次号过期、存在待答原生权限／提问弹框（`turn.prompts.pending`）或旧请求已结束且无活跃后台／唤醒工作（仅余收尾静默窗口）时，立即回 `agentnave_steer_ack(status="rejected")` 而不向 `agy` 写入；其余活跃与后台等待态发新 `session/prompt`、忽略被取代旧请求的 `end_turn`／非传输错误、不重置本回合 `NativeTurn` 快照基线（避免中途插话后瞬态 404 误判，参考 T3 Code `479c0424b3`）、并依赖现有 `usage_update` 分界避免回复拼串（参考 T3 Code `e389f8cbcc`）。ACP 协议本身无 `expectedTurnId` 校验：若插话在旧请求自然结束的极短窗口内落地，新 `session/prompt` 会在同一调用内顺带执行完，不丢消息也不双发。
- 完全放开且符合 ADR-0120 条件时，允许同一会话暖续接。隔离目录、依赖或会话状态变化、工作未结清、失败、取消及由 agy 解析权限的请求走一次性进程。保留中的进程仍归原 supervisor。轮间 `_next_turn` 静默丢弃迟到的 `agentnave_steer` 与 `agentnave_answer` 控制帧，不向 stdout 写任何内容，避免破坏保活进程。
- 先从原生错误提取重置时间，缺失时查询 `agy -p /usage` 的绝对时间。冻结 `agy_tui` 和测试，保留历史实现以应对上游变化。宿主等待和托盘终端继续使用各自原有的入口。

## 取舍

ACP 直接提供权限请求、表单和流式事件。后台唤醒及少数错误仍需结合原生记录，依赖 agy 的私有数据格式。未知数据或读写竞争时只使用可核实的协议证据。相关格式、后台唤醒判定与并发 `session/prompt` 实时引导参考 [T3 Code](https://github.com/pingdotgg/t3code/tree/6c54e7d9ecc0d242ddff634b8461d887aafac540/apps/server/src/provider/acp)（及后续 `origin/main` commits `cfd24da4a7`、`e24f0c7154`、`479c0424b3`、`e389f8cbcc`），版权归 T3 Tools Inc.，按 MIT 许可使用（见 `src/agentnave/agy_acp/LICENSE-t3code.txt`）。
