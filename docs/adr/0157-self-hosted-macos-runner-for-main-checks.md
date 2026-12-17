# ADR-0157：main 上的 macOS 检查改用维护者 Mac 上的自托管 runner

- 状态：已接受
- 日期：2026-12-17
- 不改变：PR 只在 Linux 上跑（ADR-0156）；Windows 检查与 Windows 安装包仍在 GitHub 托管机器上；签名打包 `Attach macOS tray app` 仍在 GitHub 托管的 `macos-latest` 上；`scripts/ci_scope.py` 的输出与系统名不变。

## 背景

GitHub 托管的 macOS 机器经常排不上队，main 上的 `Python 3.12 / macos-latest` 多次在排队 15 分钟后被取消、一步未跑，挡住发版。

## 决定

1. main 推送时的 `Python 3.12 / macos-latest` 与 `Tray / macos-latest` 改在带 `agentnave-mac` 标签的自托管 runner 上跑，任务名不变。
2. runner 装在维护者 Mac 的独立隐藏标准用户下，作为系统服务开机运行；该用户不是管理员，读不到维护者主目录。
3. 仓库要求所有外部贡献者的 PR 经批准后才运行工作流，避免别人的 PR 借工作流在这台机器上执行代码。
4. 选用自托管 runner 的条件写在工作流里，并要求事件是 `push`：PR 能改 `scripts/ci_scope.py` 的输出，不能靠它挡住 PR 代码。

## 取舍

- Mac 关机、休眠或 runner 离线时，这两项会一直排队（最长 24 小时），不自动退回托管机器。`release` 依赖 Python 的整个 `verify`，所以发版也会等 runner 回来。
- 批准外部 PR 运行前要看它改了哪些工作流、脚本和测试：获批的 PR 代码会在这台 Mac 上以 runner 用户运行。若误批过不可信代码，停用并重新注册 runner，从干净的用户目录重建。
- 每次任务开始时 `actions/checkout` 会清掉工作目录里的未跟踪文件；跨任务保留的是 runner 用户目录和工具缓存（uv 下载的 Python、Cargo 依赖），可复用，也可能被之前的任务改过。
- runner 用户没有 sudo，`actions/setup-python` 在 macOS 上要 sudo 安装，所以自托管时跳过它，由 uv 按 `UV_PYTHON` 把 Python 3.12 下载到用户目录。
- 签名打包留在托管机器上，签名密钥不进入维护者的 Mac，打包所需的 Finder 布局也不依赖图形会话。
