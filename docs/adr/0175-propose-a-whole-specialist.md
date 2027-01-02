# ADR-0175：主管问完后一次提议整位专业员工

- 状态：部分修订（[ADR-0177](0177-specialist-creation-defaults.md) 修订提问流程与标识生成）
- 日期：2026-12-25
- 修订 [ADR-0162](0162-specialist-skill-and-mcp-library.md)、[ADR-0174](0174-list-members-slim-overview-and-on-demand-expansion.md)（按平台展开时附带 `selectable_models`），并部分恢复 [ADR-0153](0153-specialist-identity-and-execution.md) 撤除的「由 Agent 提议新建员工」

## 背景

提议只能引用已存在的员工，主管又没有新建员工的入口。用户得先在 App 里建好员工，再确认另一份技能提议。确认卡逐条列技能路径，随后按员工重复一遍 ID，不显示说明。主管展开 `list_members` 只看到保存过设置的模型，让用户选模型时会漏项。

## 决定

- `library-proposals/<id>.json` 增加可选的 `new_bots`（最多 8 位），每项含 `id`、`name`、`description`、`persona` 与固定工位（`provider`、`account`、`model`、`effort`、可选 `fast`、`fallbacks`）。技能和 MCP 仍写在同 `id` 的 `bot_assignments` 里，格式版本不变。没有新员工时不写这个字段，旧版 App 照常读取其他提议。
- 服务在提交时就拒绝已占用的 `id`、未登记的账号和不在该 CLI 已配置的可用模型名单（`allowed_models`）里的模型。托盘仍是唯一写入者，展示待确认提议时校验文件名与 `id` 一致并附带提议内容摘要（`proposal_sha256`）；用户点「同意并应用」后在统一写锁下校验摘要、原子补齐 `members.json` 缺失模型并按设置页保存员工的同一路径落盘，任一步失败（含删除提议文件失败）都撤回这次确认的全部写入且不触碰既有符号链接。已有员工的 v1/v2 文件须先在设置页保存一次完成升级，迁移目录无法随提议撤回。
- 确认卡按员工分组，新员工显示职责、工位、备选与人设。每个技能和 MCP 只出现一次并带说明；MCP 的启动命令始终可见，技能路径收进悬停提示。
- 托盘在 `cli-defaults.json` 的各 CLI 条目中加写 `models`（CLI 自己列出的模型 ID 与名称）。`list_members(provider=...)` 的 `provider_details.selectable_models`（及 `list_members(provider="all")` 各平台的 `selectable_models`）返回其中 App 允许使用的全部模型，无参默认总览保持精简不变。
- 设置页新建员工时，标识放在名称下方。名称得不出英文标识时由用户填写，不再统一填 `specialist`，因为标识建后不可改。

## 取舍

ADR-0153 撤除的是总管自动提议。本次只在用户主动要求建员工时使用，写入仍以用户在 App 中的确认为准，Agent 不增权。

没有在新建表单里列出本机技能供勾选。同名技能可能有多个版本，ADR-0163 已定由能读文件的 Agent 判断。
