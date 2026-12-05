# ADR-0145：托盘用量页显示各 CLI 的订阅额度

- 状态：已接受
- 日期：2026-12-06
- 补充 [ADR-0106](0106-tray-usage-panel.md)：用量页除本机 Token 与折算花费外，另显示订阅额度。

## 背景

用量页只统计本机会话日志里的 Token，看不出订阅还剩多少。服务只在撞额度时查一次重置时间（[ADR-0081](0081-account-cooldown-duration.md)），结果不给人看。

2026-12-05 调研了 CodexBar、ClaudeBar、ccstatusline、Antigravity-Manager、antigravity-panel、claudecodeusage、Claude-Code-Usage-Monitor，以及 T3 Code 与 Orca 的现行做法，并逐个查了 AgentNave 支持的 8 个 CLI：

- 社区最常见的做法是读出 CLI 存的登录凭据，直连未公开的 HTTP 接口（Claude `api/oauth/usage`、Codex `wham/usage`、Google `v1internal:*`）。这些接口容易被限流，凭据格式和存放位置随版本变化，Google 正式环境的接口还会给出与实际相反的 Antigravity 额度。
- 更稳的做法是让 CLI 自己回答，登录与续期都由 CLI 管：T3 Code 用 Claude Agent SDK 的 `get_usage` 控制请求和 `agy usage --json`，Orca 与 ClaudeBar 用 `codex app-server` 的 `account/rateLimits/read`。
- Grok 有 `grok usage --json`，但要先有 Grok 后台服务在跑。1.0.104 没有后台服务时直接报错，让人进 TUI 里敲 `/usage`。ZCode 和 DeepSeek 只能由第三方读出 API Key 后直连接口，DeepSeek 还只有余额。CodeBuddy 与 Pi 没有任何查询入口。

2026-12-06 在本机实测（Claude Code 2.1.334、Codex CLI 0.174.0、Antigravity CLI 1.5.25）：三条入口都在几秒内返回结构化结果，不花额度、不建会话；Claude 干净账号查到的数与原账号相同。

## 决定

1. 托盘只跑各 CLI 自己的只读查询命令，不读、不存任何凭据：
   - **Claude**：`claude --output-format stream-json --verbose --input-format stream-json --no-session-persistence --strict-mcp-config --settings {"disableAllHooks":true}`，依次写入 `initialize` 与 `get_usage`（`skip_behaviors`）控制请求，读到 `get_usage` 的回复即结束进程。后两个参数让查询不启动 MCP 服务、不跑用户的钩子。读 `rate_limits.limits[]`：`session` 是 5 小时窗口，`weekly_all` 是每周窗口，`weekly_scoped` 是单个模型的每周窗口。`rate_limits_available` 为假时显示「没有订阅额度」。
   - **Codex**：`codex app-server`，握手后发 `account/rateLimits/read`，读到回复即结束进程。按 `rateLimitsByLimitId` 每个额度一行，`windowDurationMins` 决定窗口名。
   - **Antigravity**：`agy usage --json`（需 1.5.22 或更新版本），设 `AGY_CLI_DISABLE_AUTO_UPDATE=true`。每个额度组一行，已用比例由 `remaining_fraction` 换算；重置时间为 1970 年表示窗口尚未开始计时。
   - 不显示 Grok、ZCode、DeepSeek、CodeBuddy、Pi：前一个要等 CLI 不依赖后台服务也能查，后几个没有 CLI 自己的入口。
2. 查哪些账号：每个已安装 CLI 的默认账号，加上 Claude 的每个具名账号（[ADR-0108](0108-multi-account-isolation.md)），后者以 `CLAUDE_CONFIG_DIR` 指向账号目录。与原账号共用额度的账号不单独查。
3. 节奏：用量页打开时取结果，后台按 CLI 并行查询；每个账号的结果（含失败）在托盘内存里保留 5 分钟，页面的刷新按钮可提前重查，但同一账号至少间隔 1 分钟。每条命令最多 30 秒，超时结束整个进程树。结果只给页面，不写文件、不写日志。
4. 显示：用量页顶部每个账号或额度组一行，各窗口给出已用百分比与重置时间；超过 100 的百分比按坏数据丢弃。查不到时这一行只写失败原因。
5. 服务撞额度时的重置时间查询（ADR-0081、ADR-0141）不变。

## 不做

- 不直连任何未公开的 HTTP 额度接口，不读钥匙串或凭据文件。
- 不按额度高低调整派发或冷却。
- 不显示 DeepSeek 余额或 ZCode 额度。

## 取舍

`get_usage` 在 SDK 里标为实验接口，`agy usage` 与 `account/rateLimits/read` 也没有稳定承诺；字段一变，这一行就显示读取失败，不影响其他统计。每次查询要启动一个 CLI 进程，比直连接口慢、占资源，所以缓存 5 分钟并只在页面打开时查。做法参考 [T3 Code](https://github.com/pingdotgg/t3code)（MIT）与 [Orca](https://github.com/stablyai/orca)（MIT），未复制代码。
