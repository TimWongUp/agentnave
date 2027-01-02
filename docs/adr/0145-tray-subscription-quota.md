# ADR-0145：托盘用量页显示各 CLI 的订阅额度

- 状态：部分修订
- 由 [ADR-0150](0150-seat-pick-records-and-quota-aware-candidates.md) 修订：托盘把查到的额度写成数据根 `quota.json`，服务把已用满、尚未重置的账号当作不可用；高低额度仍不影响排序，查询节奏不变。
- 由 [ADR-0182](0182-quiet-menu-bar-panel.md) 修订：菜单栏面板的额度条移到底部，用完和冻结只变灰，刷新只在用量页。
- 2026-12-17 自身修订：额度常因偶发超时整块消失、失败原因标红。改为参照 T3 Code（MIT）：查询失败时保留该账号上次查到的额度（§3），托盘启动先从 `quota.json` 读回上次结果；Claude、Codex 兼容新版字段（§1）；失败只用灰字轻提示，没有订阅额度的账号不显示（§5）。
- 日期：2026-12-06
- 补充 [ADR-0106](0106-tray-usage-panel.md)：用量页除本机 Token 与折算花费外，另显示订阅额度。

## 背景

用量页只统计本机会话日志里的 Token，看不出订阅还剩多少。服务只在撞额度时查一次重置时间（[ADR-0081](0081-account-cooldown-duration.md)），结果不给人看。

2026-12-05 调研了 CodexBar、ClaudeBar、ccstatusline、Antigravity-Manager、antigravity-panel、claudecodeusage、Claude-Code-Usage-Monitor，以及 T3 Code 与 Orca 的现行做法，并逐个查了 AgentNave 支持的 8 个 CLI：

- 社区最常见的做法是读出 CLI 存的登录凭据，直连未公开的 HTTP 接口（Claude `api/oauth/usage`、Codex `wham/usage`、Google `v1internal:*`）。这些接口容易被限流，凭据格式和存放位置随版本变化，Google 正式环境的接口还会给出与实际相反的 Antigravity 额度。
- 更稳的做法是让 CLI 自己回答，登录与续期都由 CLI 管：T3 Code 用 Claude Agent SDK 的 `get_usage` 控制请求和 `agy usage --json`，Orca 与 ClaudeBar 用 `codex app-server` 的 `account/rateLimits/read`。
- Grok 有 `grok usage --json`，但要先有 Grok 后台服务在跑。1.0.104 没有后台服务时直接报错，让人进 TUI 里敲 `/usage`。Orca 与 magpie 都读 Grok CLI 的 `auth.json`，发 CLI 自己 `/usage` 用的那条账单请求。
- ZCode 3.18 的 app-server 没有额度方法，桌面版自己查额度要用 Coding Plan Key。Key 存在 `~/.zcode/v2/credentials.json`，用钥匙串里的密钥加密；Orca 只认未加密或旧加密格式的 Key，magpie 另外登录 ZCode。DeepSeek 只有余额，也要 API Key。CodeBuddy 与 Pi 没有任何查询入口。

2026-12-06 在本机实测（Claude Code 2.1.334、Codex CLI 0.174.0、Antigravity CLI 1.5.25）：三条入口和 Grok 的账单请求都在几秒内返回结构化结果，不花额度、不建会话；Claude 干净账号查到的数与原账号相同。

## 决定

1. 托盘跑各 CLI 自己的只读查询命令；只有 Grok 读 CLI 的登录文件，不存任何凭据：
   - **Claude**：`claude --output-format stream-json --verbose --input-format stream-json --no-session-persistence --strict-mcp-config --settings {"disableAllHooks":true}`，依次写入 `initialize` 与 `get_usage`（`skip_behaviors`）控制请求，读到 `get_usage` 的回复即结束进程。后两个参数让查询不启动 MCP 服务、不跑用户的钩子。新版读 `rate_limits.five_hour`（5 小时窗口）、`seven_day`（每周窗口）与 `model_scoped[]`（单个模型的每周窗口），已用比例取 `utilization`；没有这些字段时读旧版 `rate_limits.limits[]`：`session` 是 5 小时窗口，`weekly_all` 是每周窗口，`weekly_scoped` 是单个模型的每周窗口。`rate_limits_available` 为假表示账号没有订阅额度，与查询失败分开处理。
   - **Codex**：`codex app-server`，握手后发 `account/rateLimits/read`，读到回复即结束进程。按 `rateLimitsByLimitId` 每个额度一行，`windowDurationMins` 决定窗口名；缺这个字段时按位置算：`primary` 是 5 小时（`planType` 为 `free`、`go` 时是 30 天），`secondary` 是每周。`individualLimit` 是按月的额度，已用比例为 100 减 `remainingPercent`。
   - **Antigravity**：`agy usage --json`（需 1.5.22 或更新版本），设 `AGY_CLI_DISABLE_AUTO_UPDATE=true`。每个额度组一行，已用比例由 `remaining_fraction` 换算；重置时间为 1970 年表示窗口尚未开始计时。
   - **Grok**：只读 `~/.grok/auth.json` 里 `https://auth.x.ai` 那条登录（别家签发的令牌账单接口不认），离过期不到 5 分钟就提示打开一次 `grok` 续期，不自己续。带上令牌与用户 id 请求 `https://cli-chat-proxy.grok.com/v1/billing?format=credits`，读 `creditUsagePercent` 与当期 `currentPeriod`；没有百分比时按 `used / monthlyLimit` 算月度。令牌只在这一次请求的内存里，报错文字由托盘自拟，不带请求内容。等 `grok usage --json` 不依赖后台服务后改用它。
   - 不显示 ZCode、DeepSeek、CodeBuddy、Pi：ZCode 要解密它的凭据库，DeepSeek 只有余额，后两个没有入口。
2. 查哪些账号：每个已安装 CLI 的默认账号，加上 Claude 的每个具名账号（[ADR-0108](0108-multi-account-isolation.md)），后者以 `CLAUDE_CONFIG_DIR` 指向账号目录。干净账号（`kind` 为 `clean`）与原账号共用额度，不单独查。
3. 节奏：用量页或菜单面板打开时取结果，后台按 CLI 并行查询；每个账号的结果（含失败）在托盘内存里保留 5 分钟，刷新按钮可提前重查，但同一账号至少间隔 1 分钟。查询失败时保留该账号上次查到、还没到重置时间的窗口和当时的查询时间，另记下失败原因；没有订阅额度的账号不保留任何窗口。托盘启动后第一次取结果时，先从数据根 `quota.json` 读回各账号上次的结果（预览版不读），超过 5 分钟照常重查，本周期花费等下一次查到时再补。普通 CLI 命令最多 30 秒，Antigravity 最多 60 秒且读到完整额度 JSON 即结束进程；超时结束整个进程树。结果只给页面，不写日志；落盘的只有第 4 条的周期记录。
4. 本周期花费：查到额度时，按每周窗口的重置时间倒推本周期起点，从本机用量统计（ADR-0106，原始记录保留 7 天）汇总这段时间的折算花费与 Token，随额度一起保留。只算订阅付费的调用：Claude 只算 `claude-` 开头的模型，Codex 不算转给别家的模型（`google/…` 这类带前缀的），Antigravity 按 Gemini 与其他模型分属两个额度组。Claude 有多个账号时，按会话日志所在的账号目录归属，干净账号的会话算给它共用额度的账号；Claude 桌面版的会话按它所在的账号文件夹（`claude-code-sessions/<账号 id>/…` 里的 `cliSessionId`，以及 `local-agent-mode-sessions/<账号 id>/…` 下的日志）算给 `.claude.json` 里登的是同一账号 id 的那个账号。桌面版代码会话的日志不管哪个账号都写进默认的 `~/.claude`，所以元数据写明归属的会话以元数据为准，不按日志所在目录算；其他 CLI 只有一个额度账号，算该 CLI 的全部会话。Codex 按模型单列的额度不算花费。
   - 周期预估额度：已花费 ÷ 每周窗口已用比例，花费与 Token 各算一个。已用不到 10% 时，CLI 取整的百分比会让结果偏得太远，不估。只数得到本机的会话：同一账号在别的电脑或网页上用掉的部分不在已花费里，预估会偏低。
   - 记录：每个账号、每个额度组、每个周期（按每周窗口的重置时间取整到分钟）在用量库 `quota_periods` 表留一行，每次查到额度都用最新的已用比例、已花费与预估覆盖，周期结束时留下的就是这个周期的最终估计，用来逐周跟踪订阅给的量。这张表不随用量统计的 92 天保留期清理。
5. 显示（参考 T3 Code）：
   - 用量页顶部按 T3 Code 的做法，每个 CLI 一张卡，同一 CLI 的账号合在一起，卡里每个额度组的每个窗口一行。行左写各账号剩余比例的平均值、消耗快慢图标（平均已用与平均已过时间相差超过 5 个百分点算偏快或偏慢），多个账号时再写「+N% 还需多久」：最早重置的那个账号重置后，这一行能回来的份额。行右各账号的进度条并排，每段填色的是剩余部分、斜纹是已用部分，写账号名（App 里的叫法，Claude 另带打码的登录邮箱，只留开头两个字符和域名，邮箱读自账号目录的 `.claude.json`；只有一个账号时不写）与剩余百分比，右端写它离重置还有多久；没有这个窗口的账号留空段。条上的竖线是匀速消耗此刻应剩的位置。剩余不超过 20% 标橙、不超过 10% 标红。每周窗口那一行在各账号的进度条下面写它的已花费与周期预估额度（还不能估时不写）。超过 100 的百分比按坏数据丢弃。查询失败但有保留结果的账号照常画进度条，CLI 名旁只用灰字「显示上次结果」，悬停看失败原因；从没查到过的账号用灰字写一句失败原因；没有订阅额度的账号不显示，CLI 只剩这类账号时整块不显示。失败一律不标红。
   - 菜单面板顶部一条：每个 CLI 的图标与它剩余最少那个窗口的平均剩余百分比，悬停看窗口、各账号的剩余与重置时间（显示的是上次结果时注明并附失败原因），点击打开用量页，末尾是刷新按钮。没有订阅额度的账号不占位置。
6. 服务撞额度时的重置时间查询（ADR-0081、ADR-0141）不变。

## 不做

- 除 Grok 外不直连未公开的 HTTP 额度接口；不读钥匙串，不解密任何 CLI 的凭据。
- 不按额度高低调整派发或冷却。

## 取舍

`get_usage` 在 SDK 里标为实验接口，`agy usage`、`account/rateLimits/read` 与 Grok 账单接口也没有稳定承诺；字段一变，这一行就显示读取失败，不影响其他统计。每次查询要启动一个 CLI 进程，比直连接口慢、占资源，所以缓存 5 分钟并只在页面打开时查。做法参考 [T3 Code](https://github.com/pingdotgg/t3code)（MIT）与 [Orca](https://github.com/stablyai/orca)（MIT），未复制代码。
