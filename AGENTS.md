# AgentNave Agent Entry

行为以代码、类型、Schema 与测试（含 `tests/test_architecture_invariants.py`、`scripts/review_checks.py`）为真源；跨进程边界与合同见 `docs/context/architecture.md`，取舍历史见 `docs/adr/README.md`，评审要点见 `REVIEW.md`。不读取或同步仓库外的旧版上下文。

## 不可约架构边界与外部参考

- AgentNave 是薄本地 STDIO MCP 服务（无面向人的 CLI，无内置规划/重试/DAG 引擎），不是沙箱；安全边界由 Provider 原生权限承担。
- Invocation 仅存当前服务进程内存，不引入跨重启恢复；**任何新增进程内易失状态都必须计入 `restart_safe`**。
- Windows 必须挂起创建并先加入 kill-on-close Job Object 再恢复，不降级为 process group。
- 交互 TUI 参考 `herdr`（Apache-2.0）与 `magpie`（MIT）；办公室界面与 Git/PR 状态参考 Claude 桌面端与 `t3code`（MIT）。移植保留署名并在 PR 注明出处；与现行 ADR 冲突时先修订 ADR。

## 验证、实机验收与交付

- 校验门按需跑：先用 `uv run python scripts/ci_scope.py --base origin/main` 看本次范围（CI 用同一脚本，规则只在那里维护，新增分平台逻辑登记到其 `PLATFORM_CODE`），只跑它选中的项；结果为 `full`（共享/跨端/CI/发版/未知路径）才全量。Python 项：`uv run ruff format --check .`、`uv run ruff check .`、`uv run pyright`、`uv run pytest <选中用例>`；`uv run python scripts/review_checks.py --base origin/main` 每次都跑。Rust 项（`apps/tray`）：`cargo fmt --check`、`cargo clippy --all-targets -- -D warnings`、`cargo test`。界面项：`node --test apps/tray/ui/tests/*.test.cjs`。
- macOS 本地界面验收不需要预览，不再用 `scripts/preview_tray.sh`：本机只有试跑版与正式版两种安装，未合入的改动直接 `scripts/install_local.sh install --ref <ref> --dogfood`，已合入的直接 `install --ref <ref>`；无论当前装的是哪种都直接 install，不必先 `rollback`（从试跑版再装时沿用首次试跑前的正式版恢复点）；试跑未合入改动须在包含新版安装脚本的工作树里执行。装前用同一命令加 `--dry-run` 确认无在途任务，试跑还须确认 SQLite schema 未变。在真实托盘与设置页上把受影响操作走到结果，保存项重启核对；只在主动退回试跑前的正式版或必要故障恢复时 `rollback`。交付正式版前同样须亲自实机检查运行中的托盘与设置页；合并/放弃 PR 后清 worktree。
- 新增 Provider 须同时接员工与 boss，且取得当次授权后至少完成一次真实调用验收（平时测试一律用 fake executable，任何真实 CLI 调用须先获配额授权）。
- 改动默认走独立 worktree、分支与 PR，不直提 `main`；合并前按 `agentnave-review` + `REVIEW.md` 完成独立评审（零席自验不算），涉及未测平台须等其 CI 到终态。
- 发版须先读 `docs/agents/release-process.md`，只经 `.github/workflows/python.yml` 自动发布，不手动建/移 tag。
- 仅在边界或合同变化时同步文档（`README.md` 与 `README.en.md` 成对改）；不写临时路线、分支、commit 或实时状态进长期文档。GitHub Issue 仓库为 `TimWongUp/agentnave`。
