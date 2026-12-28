# AgentNave Agent Entry

行为以代码、类型、Schema 与测试（含 `tests/test_architecture_invariants.py`、`scripts/review_checks.py`）为真源；跨进程边界与合同见 `docs/context/architecture.md`，托盘界面的字号、字重与颜色规范见 `docs/context/ui-typography.md`（改界面前先读），取舍历史见 `docs/adr/README.md`，评审要点见 `REVIEW.md`。不读取或同步仓库外的旧版上下文。

## 不可约架构边界与外部参考

- AgentNave 是薄本地 STDIO MCP 服务（无面向人的 CLI，无内置规划/重试/DAG 引擎），不是沙箱；安全边界由 Provider 原生权限承担。
- Invocation 仅存当前服务进程内存，不引入跨重启恢复；**任何新增进程内易失状态都必须计入 `restart_safe`**。
- Windows 必须挂起创建并先加入 kill-on-close Job Object 再恢复，不降级为 process group。
- 交互 TUI 参考 `herdr`（Apache-2.0）与 `magpie`（MIT）；办公室界面与 Git/PR 状态参考 Claude 桌面端与 `t3code`（MIT）。移植保留署名并在 PR 注明出处；与现行 ADR 冲突时先修订 ADR。

## 验证、实机验收与交付

- 校验门先快后慢、本地只跑定向：统一用 `uv run python scripts/review_checks.py --all --base origin/main [--pytest <受影响测试...>] [--xdist [N]] [--cargo | --cargo-test <filter>]` 并行跑静态检查（`review_checks`、`ruff format --check`、`ruff check`、`pyright`）与定向测试，按需追加 `tests/test_architecture_invariants.py`（触及架构/契约边界时），不接 `| tail`/`| grep`；日常开发中本地不跑全量 `pytest`（全量回归交由 PR CI 的 Linux 检查）。单个定向测试文件明显偏慢（如 `test_entrypoints.py`、`test_conversations.py` 等超过数秒的用例集）可加 `--xdist 4`（或 `pytest -n 4 --dist worksteal`），1 秒左右的小文件不加（起进程反而更慢），同机多组并行时调低进程数；命令行含通配符的参数（如 `--include='*.rs'`）加引号。PR CI 只在 Linux 上跑，macOS 与 Windows 不再进 PR CI：`uv run python scripts/ci_scope.py --base origin/main` 输出的 `local_tests`（分平台定向测试，`tests` 表示整套）与 `local_tray`（托盘 Rust 项：`cargo fmt --check`、`cargo clippy --all-targets -- -D warnings`、受影响或必要的 `cargo test`；`macos` 只在本机跑，`all` 还要在 Windows 跑）即本机补跑清单，macOS 在本机跑，Windows 在 Tim-MiniPc 上跑，等评审无阻塞问题后对候选 head 派一次；`local_tests=tests` 时按 ADR-0156 在两平台补跑整套 `pytest`，否则只跑列出的文件，不自行加跑整套。两份清单有项时（`local_tests` 非空或 `local_tray` 不为 `none`），在评审记录中逐项写明平台、受测 SHA、结果或未执行原因。`PLATFORM_CODE` 登记哪些分平台 Python 改动要进 `local_tests`（改了它或新增分平台分支时跑 `tests/test_ci_scope.py`）。仅在改动 `apps/tray/ui/` 或 CSP 时跑界面项（`node --test apps/tray/ui/tests/*.test.cjs`）。
- macOS 本地装包验收（仅限改动托盘、设置页、宿主接管或安装更新逻辑时执行，纯服务内部逻辑改动不必重装本机运行态托盘；不需要预览，不再用 `scripts/preview_tray.sh`）：本机只有试跑版与正式版两种安装，未合入的改动直接 `scripts/install_local.sh install --ref <ref> --dogfood`，已合入的直接 `install --ref <ref>`；无论当前装的是哪种都直接 install，不必先 `rollback`（从试跑版再装时沿用首次试跑前的正式版恢复点）；试跑未合入改动须在包含新版安装脚本的工作树里执行。装前用同一命令加 `--dry-run` 确认无在途任务，试跑还须确认 SQLite schema 未变。在真实托盘与设置页上把受影响操作走到结果，保存项重启核对；只在主动退回试跑前的正式版或必要故障恢复时 `rollback`。交付正式版前同样须亲自实机检查运行中的托盘与设置页；合并/放弃 PR 后清 worktree。
- Windows 本地装包（Tim-MiniPc，只装已合入的正式版，无试跑与回滚）：`uv run --no-project --python 3.12 python scripts/install_windows.py install --ref <ref>`，装前同一命令加 `--dry-run` 确认无在途任务；它以提交号作构建号单独装一个服务槽位再切换，CI 安装包版本号相同、不会替换已装服务，不用于本机同步。
- 新增 Provider 须同时接员工与主管，且取得当次授权后至少完成一次真实调用验收（平时测试一律用 fake executable，任何真实 CLI 调用须先获配额授权）。
- 改动通过任务分支和 PR 交付，不直提 `main`。工作区隔离遵循全局流程。合并前按 `agn-review` 和 `REVIEW.md` 完成独立评审。
- 发版须先读 `docs/agents/release-process.md`，只经 `.github/workflows/python.yml` 自动发布，不手动建/移 tag。
- 仅在边界或合同变化时同步文档（`README.md` 与 `README.en.md` 成对改）；不写临时路线、分支、commit 或实时状态进长期文档。性能优化须在 PR 附同条件的前后对比并更新 `docs/testing/performance.md`（性能记录需写受测版本 commit 以便复现，属本条例外）。GitHub Issue 仓库为 `TimWongUp/agentnave`。
