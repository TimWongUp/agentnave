# ADR-0136：Antigravity 只用交互模式、额度查询走 TUI，取消受限工具，隔离改由 prompt 约束

- 状态：部分修订
- [ADR-0141](0141-antigravity-runs-over-acp.md) 修订：Antigravity 员工派发改用 ACP，额度查询改回 `agy -p /usage`；退休选项及隔离约束继续适用。
- 日期：2026-11-29
- 修订 [ADR-0072](0072-antigravity-interactive-runtime.md)、[ADR-0134](0134-windows-antigravity-interactive.md)：Antigravity 不再有 `-p` 路径与「交互模式运行」开关。
- 修订 [ADR-0081](0081-account-cooldown-duration.md)：Antigravity 的用量查询从 `agy -p /usage` 改为交互界面的 `/usage`。
- 修订 [ADR-0006](0006-core-rounds-and-studio-split.md)、[ADR-0056](0056-claude-interactive-runtime.md)、[ADR-0013](0013-members-defaults-and-host-identity.md)、[ADR-0032](0032-cli-permission-tiers.md)、[ADR-0059](0059-claude-tier-fallback.md)、[ADR-0086](0086-windows-claude-interactive.md)、[ADR-0114](0114-tui-runtime-like-a-user.md) 第 1 节中关于 `restricted_tools`、受限工具席位与隔离会议席位的条款。

## 背景

Antigravity CLI（`agy`）的交互运行时已在 macOS、Linux、Windows 默认启用，剩下走 `agy -p` 的只有：受限工具席位与隔离会议席位、未放开权限的调用、App 关掉开关或显式 `interactive=false`、`print_timeout`／`disable_slash_commands` 这两个 `-p` 专有选项，以及用量查询 `agy -p /usage`。

受限工具（`restricted_tools`）本身挡不严：agy 的 `--settings` 拒绝规则拦不住 `search_web`、子代理入口等不走权限表的内置工具，zcode 不支持，架构基线也写明它不是操作系统沙箱；按 Skill 规定它只在用户明确要求时启用，日常讨论不用。它却要求七个 Adapter 各自维护受限分支、允许参数表和会议选位的受限路径，并且是 agy 与 Claude 在这类席位上保留 `-p` 的原因。

实测 agy 1.5.20 交互界面输入 `/usage` 会弹出「Models & Quota」面板，列出各额度组、每个时间窗的剩余百分比与「Refreshes in 3d 15h 19m」形式的相对重置时间，冷却所需信息齐全，不调模型、不耗额度。

## 决定

- **旧运行路径（已由 ADR-0141 修订）**。去掉 `-p` 路径、App 的「交互模式运行」开关与 `interactive`、`print_timeout`、`disable_slash_commands` 选项；没放开权限（`dangerously_skip_permissions` 不为真）的 agy 调用直接报错，App 两个权限档位对 agy 都写放开，正常派发不受影响。数据根 `settings.json` 里遗留的 `antigravity_interactive` 键被服务与托盘忽略，不报错。低于 `agy 1.5.10` 时只提示升级。
- **旧额度查询路径（已由 ADR-0141 修订）**。服务自带 helper 以与派发相同的伪终端／ConPTY 启动 agy，界面空闲后输入 `/usage`，读面板后退出，把相对重置时间换算成绝对时间交给现有冷却规则；精度为分钟。读不出面板或超时按 ADR-0081 的兜底冷却一小时。
- **取消受限工具**。删除 `restricted_tools` 选项及各 Adapter 的受限路径，调用方再传按未知选项报错。所有隔离统一用 prompt 约束：
  - `isolated=true` 会议只负责为每席建独立空目录并忽略调用方 `cwd`，席位照常套用权限档位与 App 默认值。
  - 约束范围由 boss 写进会议 prompt；服务不往 prompt 里自动增补内容。
  - 已存在的会议室续开时，席位记录里本版不再接受的选项（`restricted_tools`，以及 agy 的 `interactive`、`print_timeout`、`disable_slash_commands`）被剔除；原隔离席位按新开隔离席位的规则补套 App 设置。
- Claude 的交互开关与 `claude -p /usage` 不在本决定范围内，保持不变。

## 取舍

- 隔离会议的席位从受限工具变为按权限档位放开（通常完全放开），能读空目录以外的文件、运行命令和联网，只靠 prompt 约束；需要真正隔离不可信材料时，AgentNave 不再提供工具层的限制，应由用户另行使用操作系统层面的隔离。用户接受这一代价，换取各 Adapter 与会议选位去掉一整条受限路径。
- agy 不再有 `-p` 退路：交互界面因 agy 改版读不出时只能报 BLOCKED 或等修复，不能临时切回 `-p`。
- 额度面板读屏比 `-p` 的制表符输出脆弱，且只有分钟级精度；失败时多冷却一小时，不会把已无额度的工位继续派出。
