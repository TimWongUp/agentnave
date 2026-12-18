# ADR-0003：只提供面向 Agent 的 STDIO MCP 接口

- 状态：部分取代
- 日期：2026-08-30
- 服务包内新增 boss 可在后台运行的只读等待模块（不是 MCP 入口），由 [ADR-0114](0114-tui-runtime-like-a-user.md) 修订。
- 三个 MCP 工具的名称与工具集合由 [ADR-0024](0024-consolidated-tools-and-private-review.md) 修订
- 由 [ADR-0149](0149-generic-decision-scorer.md) 修订：服务通过 `score` 工具读取调用方工作区内的本地图片并并发调用通用打分器；第 4 期起也读取本地音频、视频与 PDF，经 Gemini Files API 上传、打分后删除远端文件；第 5 期起除 `cwd` 外也放行 `settings.json` 中 `scorer.allowed_dirs` 内的本地文件；第 7 期撤除 `scorer` 与工作区白名单，`cwd` 只用于解析相对路径。

AgentNave 的唯一用户是上层 Agent Manager。公开接口因此只保留 STDIO MCP 的 `start_agent`、`wait_agent` 和 `cancel_agent`，不再维护面向人的前台 `run` 命令；`agentnave-mcp` 仅是 MCP Host 启动 server 进程的入口。

同时维护 CLI 与 MCP 会形成两套生命周期和错误合同，还会让产品被误解为人用 CLI。失去前台单次调用的便利是可接受代价，开发和诊断通过官方 MCP Client、Inspector 与自动化测试完成。ADR-0002 的轻量适配器和 Manager 所有权边界继续有效，仅其中的双公开接口决定被本 ADR 取代。
