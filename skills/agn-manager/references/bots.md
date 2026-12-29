# 专业员工（Bot）

专业员工拥有独立身份、人设（`PERSONA.md`）、技能清单、项目隔离经验与自己的固定工位（CLI、账号、模型与备选）。

## 派发限制与固定工位

- **不得再派人**：专业员工无论由主管、AGN 组长还是 T3 组长启动，都不获得 `SwarmSpec`，服务端剥离 `T3CODE_*`，绝不能调用 `delegate_task`、`start_agent`、`start_bot`、`recommend_seat`、`run_round`、`handoff`、`score` 或任何下派原语。
- **固定工位互不相通**：员工只运行在 App 里为它保存的固定工位上，按备选顺位取第一个可用（不随机）。派发时禁止传 `seat`、`provider`、`account`、`provider_options`；没设固定工位或全部候选不可用时直接报错，把原因告知用户，绝不拿普通工位顶替。
- **缺少 MCP 时停下报告**：员工因客户端缺少所需 MCP 无法完成时，应停下报告并请用户在 App 调整该员工的固定工位。

## 新建员工

用户明确要建员工时，从一句话拟名称、未占用的英文 `id` 和职责，直接提交提议。仅职责不清时问一句。按用户指定的账号、模型、档位和习惯填写，指定项不可用就说明阻塞，不擅自替换。

1. 用 `list_members()` 核对宿主和已有员工。普通宿主查 `list_members(provider="all")` 的 `providers`，优先当前 CLI，否则取首个能派活的。先看 `available_modes` 是否含 `task`，再核对 `accounts` 和 `models` 行的 `accounts`、`modes`，排除 `available=false`。模型行省略 `modes` 表示两种模式都可用，省略 `accounts` 表示适用所有账号。默认账号（`default`，提交时省略 `account`）能派活就优先，否则按返回顺序取首个能派活的账号。没有可用组合就报告。
2. 模型按用户点名、任务默认（`default` 为 true 或含 `task`）、同 CLI 其他模式默认、`selectable_models` 首个键的顺序选，核对可用性，不按模型行顺序猜默认。T3 按 CLI 查 `list_members(provider=...)`，不传 `all`，同序看 `members` 的 `default` 和 `provider_details.selectable_models`。会议名单无法核实任务账号和任务默认，说明未核实项。发生替换时说明原因。
3. 需要技能或 MCP 时查 `specialist_library(action="list")`，直接推荐并用用户的语言写清用途。调一次 `specialist_library(action="propose")`，将员工和固定工位写进 `new_bots`，技能与 MCP 写进同 `id` 的 `bot_assignments`。
4. 告知所选工位和替换原因，请用户在 App「设置 → 专业员工」核对并点「同意并应用」。标识建后不可改。不代点，确认前不派活。

## 选位与启动入口

- **`auto_specialists` 开关**：默认开启，仅控制专业员工是否进入自动选位候选；关闭后自动选位只看普通工位，显式点名 `bot`（稳定 `id` 或唯一显示名；重名须消歧，缺失报告）仍照常可用。
- **非 T3 入口**：
  - 点名或已确定员工时直接调 `start_bot(bot=..., prompt=..., cwd=...)`（续接同一员工 `session_id` 时可省 `cwd`），可选 `title`、`access`（默认 `read`，并发写自动隔离）、`forward`/`forward_mode`、`wait`；不传权限参数。
  - `start_agent` 批内或单项也可传 `bot`，或 `seat="auto"` 命中专业员工后由服务直接走同一专业执行路径（同客户端不做宿主原生子代理映射）。
- **T3 入口**：统一经 `recommend_seat` 选位，专业员工项返回 `start_bot` 参数，原样交给 `start_bot` 并用 `wait` 收件（见 [T3 混合编排](t3.md)）；远端任务不外带本机专业员工与记忆。
- **只开会档限制**：`meetings` 档禁止新开或续接专业员工及 `queue`/`steer`，仅保留在途收尾（`reply`/`cancel_queue`、`wait`/`cancel`/`answer_prompt`）。

## 技能核验、记忆与续接

- **技能核验**：启动与排队续接前服务核验所选 `SKILL.md` 引用，缺失或不可读即停并列出缺项；仅传递核对后的规范绝对路径供员工按需读取，不自动安装或扩权。
- **记忆边界**：服务按 `PERSONA.md` 与本员工验证方法/当前项目经验组织上下文；通用记忆仅在发起宿主已开启记忆开关时只读附带并开放只读 `recall-memory`，派出的员工不写通用记忆。
- **续接核对**：续接（含排队下一轮）须满足同员工、同项目、同工作区、同记忆布局、通用记忆未收紧，且原 CLI/账号仍在当前固定工位内；否则拒绝续接，由主管新开线程按需 `forward`。
- **收口**：`wait`、`cancel`、`answer_prompt`、`send_to_agent` 与普通任务共用；任务成功后服务自动收口本员工项目观察。
