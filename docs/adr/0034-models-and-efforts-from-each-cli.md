# ADR-0034：模型与档位以 CLI 自己给出的为准

- 状态：部分修订；Claude「失败时退回别名」及设置页列表的组成见 [ADR-0075](0075-model-lists-only-what-the-cli-lists.md)
- 由 [ADR-0171](0171-one-fast-option-for-codex-and-claude.md) 修订：从同一份信息里再读「有没有 fast」。
- 日期：2026-10-30
- 修订 [ADR-0014](0014-tray-members-and-one-click-update.md) 第 2 条的“只运行列举／帮助命令、档位用静态表”。

## 背景

设置页的努力档位原先按 CLI 用一张静态表给出，只有 Codex 按模型取自缓存。实际各 CLI 按模型给档位：agy 的模型 ID 已含档位，配上别的 `--effort` 直接报错；Claude 的 Haiku 4.5 没有档位，Opus 4.6 没有 xhigh，不支持的档位被静默降级；Grok、CodeBuddy、Pi、dsh 声明的网关模型与 ZCode 也各有每个模型的档位。Claude 也不止四个别名，它自己的模型选单还列出各个固定版本。页面给出 CLI 不提供的档位，用户选了会失败或不生效。

## 决定

设置页的模型和每个模型的档位都取 CLI 自己给出的，与它自己的模型选单一致：

- Claude：以 stream-json 发 `initialize` 控制请求，取回执里的模型选单（除 `default`）与各自的 `supportedEffortLevels`；启动时用 `--settings` 关闭 hooks、不保存会话，拿到回执即终止。失败时退回别名。
- Pi：以 `--mode rpc --no-session` 发 `get_available_models`，按 Pi 自己的规则从 `reasoning` 与 `thinkingLevelMap` 算出每个模型的档位；失败时退回 `--list-models`。
- Grok 取 `models_cache.json` 中每个模型的 `reasoning_efforts`；CodeBuddy 取其缓存的产品配置中的 `reasoning.supportedEfforts`，没有列出的模型按 CodeBuddy 的做法给全部档位；dsh 声明的模型取 `reasoningEfforts` 的键，没有即不推理，官方模型沿用路由的档位；ZCode 取模型规则里的 `reasoningLevel`；Codex 照旧取缓存；Antigravity 不给档位，档位就是模型 ID 的一部分。
- 模型自带的档位列表（包括空列表）优先于 CLI 级的列表；只有一档或没有档位时不显示档位条。

## 取舍

- Claude 与 Pi 的探测从“空 stdin 跑列举命令”变成“启动 CLI 发一条元数据请求后终止”，比列举命令慢、启动面更大，但仍不发起模型调用；为此关掉 Claude 的 hooks，避免用户的 SessionStart 钩子随每次探测运行。不用 `--bare`，因为它换掉认证与设置后列出的模型和用户看到的不同。
- CodeBuddy 的产品配置缓存不是公开接口，读取失败时退回 CodeBuddy 的全部档位，与它没有列出档位时的行为一致。

## 修订（2026-11-12）

Codex 的模型列表与档位优先读 `config.toml` 中 `model_catalog_json` 指向的目录（绝对路径直接用，`~/` 按用户主目录展开，其余相对 `CODEX_HOME`），即 Codex 自己渲染选单用的那份；未配置或读不到时才回退 `models_cache.json`。缓存可能落后于 CLI 或网关已改写的目录，只读缓存会留下已下线的模型、漏掉新上的模型。

Pi 只从环境变量和 `auth.json` 取凭据，托盘从程序坞启动时拿不到 shell 启动文件里的 API key，列出的模型为空。托盘探测 Pi 时改经用户的登录 shell 启动（POSIX shell 与 fish；其他 shell 照旧直接启动），变量只交给 Pi，托盘不读取。代价是每次 Pi 探测都会执行登录 shell 的启动文件（zsh 不读只给交互 shell 的 `.zshrc`，fish 会读 `config.fish`）；启动文件改写 `PATH` 时，Pi 找到的 `node` 可能与直接启动时不同。服务派发 Pi 时继承的是宿主进程的环境，宿主若同样拿不到这些变量，员工页能列出的 Pi 模型在派发时仍会认证失败，此时应把凭据写进 Pi 自己的 `auth.json`。

