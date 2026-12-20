# ADR-0162：专业员工 Skill 与本地 MCP 共享库

- 状态：已接受
- 日期：2026-12-20
- 修订 [ADR-0153](0153-specialist-identity-and-execution.md) 与 [ADR-0159](0159-specialists-run-on-their-own-seat.md)

## 决定

专业员工的 Skill 和本地 MCP 统一由数据根下的 `library.json` v1 管理，密钥单独放在 `library-keys.json` v1，Agent 提议写入 `library-proposals/<id>.json`。托盘是唯一写入正式库和密钥的进程，Python 服务只读正式库与密钥。Agent 的 Skills、stdio MCP 和 Bot 绑定都只能通过原子提议文件进入，提议须在 App 的 Specialists 设置中由用户一次点击确认。

设置页位于 Specialists 页面，包含 Specialists、Skills、MCPs 三个标签。服务公开一个主助手 MCP 工具 `specialist_library`，支持 `list` 与 `propose`。T3 子线程拒绝调用该工具。MCP V1 只支持本地 `stdio + env`，不支持 HTTP、SSE 或 OAuth。任何回执、错误和日志都不能包含原始密钥。

Skill 绑定继续存于 `bots.json` 的 `bot.skills`，不修改 bots.json v3 schema。服务注入已核验的 `SKILL.md` 绝对路径，并读取有限 frontmatter，仅加入 `name` 与 `description` 的简短摘要，不内联正文，也不丢失技能脚本。

## Phase 2：本地 stdio MCP bridge

派发已绑定 MCP 的专业员工时，服务按任务通过八家 CLI 原生方式附加本地 stdio bridge `agentnave-lib`（`python -I -m agentnave.mcp_bridge --data-dir <dir> --bot <bot_id>`），不修改用户原生 CLI 配置，密钥仅由 bridge 直接从 `library-keys.json` 读取并注入下游子进程环境，不进入命令行参数或临时文件。bridge 随 CLI 退出通过既有进程树监督器回收，不开 daemon 或 HTTP 端口，禁止启动指向 `agentnave` 自身的命令。bridge 在 `initialize` 时即时返回、首次 `tools/list` / `tools/call` 时并发懒启动下游，提供单下游隔离与直接 `<mcp_id>__<tool>` passthrough（名称规范化并截断至 64 字符、冲突追加 `_2`/`_3` 后缀），对错误和元数据中的已注入密钥做 `[REDACTED]` 脱敏，不提供 `find_tools` 或 `call_tool`。Codex 与 Antigravity 通过 `launch_inputs` 指纹维持 WarmPool 复用并在 MCP 或密钥变更时自动失效。UI 提示重复 MCP 及 ZCode 的原生 MCP 覆盖行为。未绑定 MCP 的专业员工与非员工任务不启动 bridge。

## 取舍

首版采用 App 单写者与服务只读，避免 `library.json` 的跨进程共写锁和迁移复杂度。提议文件既保留用户确认点，也让 Agent 不能直接修改正式配置。密钥只使用键名进入 Agent 快照，实际值留在 App 管理的密钥文件中。
