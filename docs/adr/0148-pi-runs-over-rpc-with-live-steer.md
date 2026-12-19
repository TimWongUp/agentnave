# ADR-0148：Pi 员工派发改用 RPC 模式并支持运行中插话

- 状态：已接受
- 日期：2026-12-09
- 补充 [ADR-0143](0143-layer2-controlled-collab-and-queue.md) 第 4 节：`PiAdapter` 改为 `supports_steer=True`，按本篇的确认口径回 `agentnave_steer_ack`；送达、超时与入队合同不变。

## 背景

Pi 员工原先走一次性 `pi --print --mode json`：stdin 只送一次 prompt 就关上，运行中没有入口再递消息。Pi 1.8.0 的 `--mode rpc` 是长驻 JSONL 协议，`prompt` 带 `streamingBehavior: "steer"` 时，运行中会排进队列、在当前助手回合跑完工具后、下一次调用模型前读入；空闲时则直接开一轮。T3 Code 的 Pi 适配器已经用这条路做运行中插话，并踩过几处坑。

本机实测（Pi 1.8.0，2026-12-09）：

- RPC 模式不输出 `session` 事件，会话 ID 只能从 `get_state` 的 `sessionId` 取。
- 运行中发 steer：立即回 `success: true, disposition: "queued"`（同时有 `queue_update`），等工具跑完，Pi 才发出 `role=user` 的 `message_start`，即真正读到；最终回复按插话内容作答。
- `switch_session` 换到另一目录的会话会成功，但工具仍在**原会话目录**里执行，换目录续接并不成立。启动时带 `--session <id>` 续接同目录会话正常；会话属于其他目录时，Pi 先在 stderr 问是否 fork，再从 stdin 读一行作答。
- 运行中收到 SIGTERM，Pi 立即退出（143），队列里没读的 steer 不会执行。

## 决定

### 1. 一次性 RPC helper

- 服务启动 `python -I -m agentnave.pi_rpc -- pi --mode rpc [--session <id>] [选项…]`，stdin 第一行是 `{"prompt": …}`，之后同一管道只送 `agentnave_steer` 帧。一个进程只跑一轮（`turn_seq` 恒为 1），本次不做暖池。
- helper 先发 `get_state`：取会话 ID，补写 print 模式那样的 `{"type":"session","id":…}`；这条 JSON 也恰好是对 fork 询问的回答（不是 `y`），所以别的目录的会话会被拒绝，stderr 原样交给服务，沿用原有的「会话属于其他工作目录」报错。续接因此用启动参数 `--session`，不用 `switch_session`。
- 首轮及续接如遇斜杠开头的任务文本，在传输时前置 `[AgentNave]` 行，避免 Pi 将正文当作扩展命令或模板。之后发首条 `prompt`（同样带 `streamingBehavior: "steer"`，忙则排队、闲则开跑），把 Pi 的会话事件按原样逐行转给服务，`response` 与 `extension_ui_request` 不转。`PiAdapter` 的 `parse`、结果过滤、会话 ID、模型与额度识别、权限档和参数映射都不变。
- 本轮结束以 `agent_settled` 为信号，再发 `get_state` 确认 `isStreaming`、`isCompacting` 为假且 `pendingMessageCount` 为 0 才退出；不空闲时每秒再查，`agent_start` 撤销等待，`compaction_end` 后立即再查。首条 prompt 被扩展吃掉（`disposition: "handled"`）时可能没有 `agent_settled`，也走同一查询收尾。helper 结束后关 Pi 的 stdin 让它自己退出，5 秒不退就杀掉。
- 扩展的阻塞弹框（`select`、`confirm`、`input`、`editor`）一律立即回 `cancelled`。扩展拿到的是 `undefined`／`false`，与 print 模式没有界面时完全相同；不新增把弹框转给 boss 代答的能力。

### 2. 插话确认口径

- 以下情况立即回 `rejected`，不写入 Pi：消息为空、`turn_seq` 不是 1、首条 prompt 还没被 Pi 接受（启动中）、本轮已确认空闲结束。弹框都被立即取消，不会出现「待答弹框」状态。
- 其余情况发 `prompt` + `streamingBehavior: "steer"`，**以这条命令的 `success: true` 回执为准回 `accepted`**（`provider_ref` 为 helper 的命令 ID），不等 `role=user` 的 `message_start`。理由：ADR-0143 的确认窗口只有 5 秒，而 Pi 要等在途工具跑完才读入，常超过 5 秒；排进 Pi 队列后，只有取消会清掉它（见下条），回合正常收尾前 Pi 一定会读入（T3 Code 在回合结束时把未读插话一律记为已读，也是这个判断）。三种 `disposition` 都算送达：`queued` 排在当前回合，`started` 表示原回合已结束、这条开了新一轮（helper 继续等新一轮的 `agent_settled`，不提前退出），`handled` 表示被扩展的输入处理器接收。
- `success: false` 只拒绝这一条，回 `rejected` 并带上 Pi 的错误，回合继续。
- Pi 压缩上下文期间会拒绝一切 prompt：helper 见到 `compaction_start` 后先扣住插话，`compaction_end` 后按顺序发出，再按上条回执确认；若插话在 `compaction_start` 被看到之前已经发出、随后被以 `Cannot submit a prompt while compaction is in progress` 拒绝，就放回扣住队列最前面重发。压缩期间超过 5 秒时服务按 `delivery_unknown` 记，迟到确认原位更新。Pi 在压缩中途退出时，扣住的插话一律回 `rejected`（从未写入）。
- 取消时服务向进程组发 SIGTERM：helper 先发 `clear_queue` 再发 `abort`，最多等 1 秒后退出，免得 abort 后 Pi 把队列里的插话当新一轮跑起来。

## 取舍与参考

- 参考 [T3 Code](https://github.com/pingdotgg/t3code)（MIT，`origin/main` `723d7cfbb7`）的 `packages/provider-pi/src/server/adapter.ts`：插话能力声明、`prompt` + `streamingBehavior: "steer"` 发送、`queued` 与 `role=user` `message_start` 的区分、`success: false` 只拒一条；修坑提交照做了 `18ac394ee4`（压缩期扣住并重发被拒的那条）、`afb8619e1d`（停止前先 `clear_queue`）、`f255158370`（被吃掉的输入不发 `agent_settled`，主动 `get_state` 收尾）、`871b00907d`（排队不等于已读；本仓库仍以排队回执确认，理由见上）。`962ed9cbca` 修的是 T3 时间线把插话前后两段回答并成一条，本仓库只取最后一条助手消息作结果，不存在该问题；`f999eb2a8e` 处理回合结束后扩展唤醒的续接回合，本仓库一次性进程收尾即退出，不适用。版权归 T3 Tools Inc.，按 MIT 许可使用（见 `src/agentnave/pi_rpc/LICENSE-t3code.txt`）。
- 与 T3 的差异：T3 以 `sessionFile` 路径为原生 ID、用 `switch_session` 续接并把别处会话 fork 进当前目录；本仓库继续以 Pi 的会话 UUID 为 ID、启动时 `--session` 续接，换目录续接照旧报错，不做隐式 fork。
- 多一层 Python helper 进程。取消在 Windows 上由 Job Object 直接结束整棵进程树，不经过 `clear_queue`；Pi 本身也随之结束，队列不会执行。
