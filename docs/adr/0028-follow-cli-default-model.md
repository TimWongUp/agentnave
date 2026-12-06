# ADR-0028：默认模型与档位跟随 CLI 自身设置

- 状态：部分取代
- 由 [ADR-0144](0144-bots-on-clean-accounts.md) 修订：派发 bot 时，服务附上用户为该 bot 写的人设与记忆；用干净账号时按账号设置 CLI 配置目录变量（Antigravity 另设文件存储登录的变量），回执注明；Adapter 仍不增补 prompt、不静默设参数。
- 工位称呼不再使用当前默认模型补猜历史，由 [ADR-0062](0062-service-owned-member-names.md) 修订。
- 日期：2026-10-24
- 取代 [ADR-0020](0020-prefill-main-model-defaults.md)；修订 [ADR-0021](0021-keep-default-models-when-unrestricted.md) 中“重新开启自选时按检测补主力模型”。
- 档位条与“设为默认”的交互由 [ADR-0035](0035-member-cards-one-row-per-cli.md) 取代
- 跟随 CLI 档位及回执只报告 App 默认值的条款由 [ADR-0042](0042-pass-cli-default-effort.md) 修订

## 背景

ADR-0020 为了让办公室少出现“默认模型”工位，在首次启动、启用某个 CLI 和开启自选时，把探测到的“主力模型”写成 App 默认值。设置页新配置某个模型时，还会把档位的中间档写成默认档位。主力模型里混有猜测（Codex 取优先级最高的 `gpt-` 模型、Claude 取 `opus`、否则取列表第一项）。这些值一经写入就覆盖 CLI 自己的设置：用户改了 CLI 的模型或档位，App 仍按旧值传参，而用户并没有在 App 里设置过它们。

## 决定

- App 不替用户写默认模型或默认档位。没有在设置页设置时，boss 省略 model 或 effort 就使用 CLI 自身的默认值。
- 探测给出每个 CLI 自身的默认值 `native`：
  - **模型**：取 CLI 设置所写的模型，即 Codex `config.toml` 的 `model`、Claude `settings.json` 的 `model`、Pi 的 `defaultModel`、Antigravity CLI 的 `model` 标签、CodeBuddy `settings.json` 的 `model`、dsh headless 配置的 `agent-default-model`；没有设置时，取 CLI 列举中自己标为默认的模型（Grok 的 `(default)`、CodeBuddy 支持列表的第一项）。
  - **档位**：取 Codex 的 `model_reasoning_effort`、Claude 的 `effortLevel`（先看该模型的 `modelSettings`）、Pi 的 `defaultThinkingLevel`、dsh 的 `reasoningEffort`，以及 Grok 模型缓存为默认模型标注的默认档位；Antigravity 的档位已含在模型 ID 里。
  - 读不到就是未知，不做猜测。
- 设置页显示这些值：
  - 每张 CLI 卡片用一句话说明 boss 不指定时用什么，并标明每一项是谁定的：“boss 不指定时用 模型（你设的默认／CLI 默认）· 档位 …（你设的默认／CLI 默认）”；读不到时写“CLI 自己选的模型”“档位由 CLI 决定”。
  - CLI 自身的默认模型行标出“CLI 默认”；App 的选项叫“设为默认”，避免两个“默认”混淆。
  - 未设置默认档位时，档位条显示“CLI 默认 档位”或“档位由 CLI 决定”；设置后可一键“改回 CLI 默认”。
- 办公室里，没有请求模型、CLI 也尚未回报的工位，先按 CLI 自身的默认模型显示名字和形象，标记来源为 `cli_default`；CLI 回报后以回报为准。App 启动时在后台探测一次，供这一显示使用；办公室只读探测缓存，不为显示触发探测。
- 没有 `members.json` 时不再写出首份配置；旧档案迁移不变。
- 用户在 CLI 默认模型那一行设的档位与参数也要生效。服务不知道 CLI 的默认模型，所以 App 每次探测后把各 CLI 的 `native` 写到数据根的 `cli-defaults.json`（版本 1，`clis.<provider>.{model, effort}`；内容不变不写，不创建数据根；探测失败的 CLI 保留上次结果，未安装或读不到默认模型的不写）。调用未指定模型、App 也没设默认模型时，服务按该文件里的模型套用它的设置，但不传 `model`，模型仍由 CLI 自己选。文件缺失或损坏时按无设置处理。缓存只提供模型身份的参考，不能证明实际执行模型：这条回退路径不继承模型的权限、仓库检查绕过、工具、agent、mode 或 project 等执行控制，也不继承模型路由或已存认证选项；需要这些默认值时，须显式指定模型或在 App 中设定默认模型。显式传入的执行控制仍保留优先级。DeepSeek 只设档位时，Adapter 从实时 headless profile 复制实际模型与路由以满足整行 patch 协议，读取失败则要求显式指定模型。
- 2026-11-14 修订：回退路径仅对 DeepSeek 不继承模型路由（Pi 的模型后端 `provider` 选项照常继承）；若该默认模型保存了 `deepseek-account` 路由或 `stored_credentials=false`，无模型调用显式传 `stored_credentials=false` 并记入 `defaults_applied`，落到官方路由时按缺凭据失败，避免按 [ADR-0027](0027-deepseek-official-route-stored-credentials.md) 静默换用已存的官方 API Key。

## 取舍

- 已有 `members.json` 里的默认值不区分是预填还是用户设置，App 不清除；用户在设置页再次点击“默认”即可取消，改为跟随 CLI。
- 工位按 CLI 设置显示的模型可能与实际不同（例如账号侧改了默认模型），以 CLI 回报为准；Claude 未在设置中写档位时，其内置默认档位读不到，只显示模型。
- `members.json` 格式不变；`defaults_applied` 仍只报告用户在 App 里设置的值。`cli-defaults.json` 可能比 CLI 当前设置旧（用户改了 CLI 设置而 App 尚未重新探测），这时套用的是旧默认模型的设置；App 启动、打开设置页和回到前台时都会重新探测。
