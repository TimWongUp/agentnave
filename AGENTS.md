# AgentNave Agent Entry

行为以代码、类型、Schema 与测试（含 `tests/test_architecture_invariants.py`、`scripts/review_checks.py`）为真源；跨进程边界与合同见 `docs/context/architecture.md`，取舍历史见 `docs/adr/README.md`，评审要点见 `REVIEW.md`。不读取或同步仓库外的旧版上下文。

## 不可约架构边界与外部参考

- AgentNave 是薄本地 STDIO MCP 服务（无面向人的 CLI，无内置规划/重试/DAG 引擎），不是沙箱；安全边界由 Provider 原生权限承担。
- Invocation 仅存当前服务进程内存，不引入跨重启恢复；**任何新增进程内易失状态都必须计入 `restart_safe`**。
- Windows 必须挂起创建并先加入 kill-on-close Job Object 再恢复，不降级为 process group。
- 交互 TUI 参考 `herdr`（Apache-2.0）与 `magpie`（MIT）；办公室界面与 Git/PR 状态参考 Claude 桌面端与 `t3code`（MIT）。移植保留署名并在 PR 注明出处；与现行 ADR 冲突时先修订 ADR。

## 验证、实机验收与交付

- 校验门按需跑：先用 `uv run python scripts/ci_scope.py --base origin/main` 看本次范围（CI 用同一脚本，规则只在那里维护，新增分平台逻辑登记到其 `PLATFORM_CODE`），只跑它选中的项；结果为 `full`（共享/跨端/CI/发版/未知路径）才全量。Python 项：`uv run ruff format --check .`、`uv run ruff check .`、`uv run pyright`、`uv run pytest <选中用例>`；`uv run python scripts/review_checks.py --base origin/main` 每次都跑。Rust 项（`apps/tray`）：`cargo fmt --check`、`cargo clippy --all-targets -- -D warnings`、`cargo test`（预览改动再跑 `AGENTNAVE_PREVIEW=1 CARGO_TARGET_DIR="$HOME/.cache/cargo-target-preview" cargo clippy --all-targets -- -D warnings`）。界面项：`node --test apps/tray/ui/tests/*.test.cjs`。
- 界面预览（macOS）用 `scripts/preview_tray.sh`（仅用于前端/UI 验收，不改正式数据）；未合并后端真机试跑仅在用户明确要求且不改 SQLite schema 时走 `scripts/install_local.sh install --ref <ref> --dogfood`，事后 `rollback`。交付预览版或正式版前须亲自实机检查运行中的托盘与设置页；合并/放弃 PR 后先退出并删 `~/Applications` 对应预览版再清 worktree。
- 新增 Provider 须同时接员工与 boss，且取得当次授权后至少完成一次真实调用验收（平时测试一律用 fake executable，任何真实 CLI 调用须先获配额授权）。
- 改动默认走独立 worktree、分支与 PR，不直提 `main`；合并前按 `agentnave-review` + `REVIEW.md` 完成独立评审（零席自验不算），涉及未测平台须等其 CI 到终态。
- 发版须先读 `docs/agents/release-process.md`，只经 `.github/workflows/python.yml` 自动发布，不手动建/移 tag。
- 仅在边界或合同变化时同步文档（`README.md` 与 `README.en.md` 成对改）；不写临时路线、分支、commit 或实时状态进长期文档。GitHub Issue 仓库为 `TimWongUp/agentnave`。
