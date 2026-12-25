# ADR-0171：Codex 与 Claude 共用一个 `fast` 选项，默认不开，只在有依据的模型上可用

- 状态：已接受
- 日期：2026-12-25
- 修订：[ADR-0034](0034-models-and-efforts-from-each-cli.md)（CLI 自己给出的模型信息里再取一项「有没有 fast」）、[ADR-0120](0120-idle-keep-for-resume.md)（Codex 每轮随输入传的参数除模型、档位外增加速度档）

## 背景

Codex 有 Fast 速度档，Claude Code 有 fast 模式，都用更高的消耗换更快的输出。用户要能在派发和工位上打开它，同时不能让主管自行多花额度，也不能在不支持的模型上悄悄按标准速度跑。

## 决定

- **一个名字**：`provider_options.fast`（布尔值）对 Codex 与 Claude 同义。`true` 打开，`false` 明确关闭，不传就不碰 CLI 自己的设置，启动参数与输入和以前逐字节一致。其他 CLI 没有这个选项，传了报错。
- **传给 CLI 的值**：
  - Codex：`turn/start` 的 `serviceTierForTurn`，开为 `priority`（目录里 Fast 档的 `id`），关为 `default`。不用 `serviceTier`，它会写进线程设置，影响用户之后自己续接这个会话。
  - Claude：本次运行的 `--settings` 文件里写 `fastMode: true/false`，只对这次会话生效，不改用户的 `settings.json`。
- **哪些模型能开**：
  - Codex 看所用账号自己的模型目录（配置的 `model_catalog_json`，否则 `models_cache.json`），`service_tiers` 含 `priority` 才算。Codex 对不支持的档位只会静默忽略，所以在派发前拒绝；目录读不到时也拒绝开启并说明原因，不猜。关闭和不传不受影响。
  - Claude 用官方设置文档列出的完整型号，加上托盘从 Claude Code 自己的模型列表（`supportsFastMode`）读到并写进 `cli-defaults.json` 的名字，别名因此跟着 CLI 走。官方还没普遍开放的 Opus 5.6 会显示已开却按标准速度跑，所以拒绝。
  - 开启时必须有明确的模型（调用、工位或会话历史给出），否则拒绝。
- **同一处校验**：派发、续接、会议席位、专业员工与蜂群下级都走 `validate_provider_options`。
- **续接**：与思考档位一样，沿用会话上一次的模型时也沿用它的 `fast`；换了模型就不带过去；显式的 `true` / `false` 优先。工位派出的会话续接时按工位当前的开关走，唯一例外是用户在这个会话里明确关掉过：同一模型下保持关闭，工位不会把它重新打开。在没开 `fast` 的工位上临时传的 `true` 只管那一轮，续接要开需再传。
- **工位**：任务工位、生图工位、评审槽位、专业员工的固定工位及各自的备选共用同一个选择控件和同一种记录，一起支持 `fast`。只在打开时写入文件；换 CLI 或模型即清除。工位的模型后来不再支持时，这个候选显示为不可用并轮到下一个，开关仍可见，方便关掉。开会席位的固定模型是另一套记录，本次不加开关，会议可在单席 `provider_options` 里传。
- **宿主原生子代理**没有这个设置，工位开了 `fast` 也只能按宿主的速度跑，回执用提醒说明。
- **看得见**：派发回执、会议席位回执、任务记录、`list_members` 的工位行和办公室的 `desks[].fast` 标明是否开启。
- **花费由用户决定**：工具说明写明只有用户明确要求时才传，工位自带的除外。界面只写「更耗额度」：倍率随模型和套餐变，没有一个数字对所有用户都成立。
- 记忆整理（做梦）借用旧工位配置时不带 `fast`：后台任务不赶时间。
- T3 工位继续禁用 `fastMode` 与 `serviceTier`；`ultracode` 与 Codex 的其他速度档不开放。

## 取舍

- 真正生效与否由 CLI 和账号决定：Claude 额度用完或限流时会自动回到标准速度，AgentNave 记录的是「请求了 fast」，不是「确实以 fast 计费」。
- 旧版服务和旧版托盘会拒绝含 `fast` 的 `seats.json`、`review-slots.json` 或 `bots.json`（与权重字段先例一致），重开到新版即可；不打开开关就不会写出这个字段。任务记录与 `cli-defaults.json` 里多出的字段旧版会忽略。
