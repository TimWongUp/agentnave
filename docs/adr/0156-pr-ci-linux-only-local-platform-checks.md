# ADR-0156：PR CI 只在 Linux 上跑，macOS 与 Windows 改为本机定向验证

- 状态：已接受
- 日期：2026-12-17
- 修订：2026-12-19 缩小本机补跑整套的范围（§4 与取舍）。原先 PR 上跑整套的改动，本机两平台也一律跑整套，改一句服务规则文案也会触发。
- 不改变：main 推送的全部检查，包括三系统的打包与安装检查、Windows 安装包构建、全量改动在 main 上跑三系统整套测试与托盘 Rust 检查、发版与 `Publish …`、`Attach …` 步骤；`scripts/ci_scope.py` 仍是改动到检查的唯一映射。

## 背景

PR CI 原先还在 macOS 与 Windows 上跑 Python 测试矩阵和托盘 Rust 检查。用户决定不再把这两个平台的验证交给 PR CI：macOS 在本机跑定向测试，Windows 在 Tim-MiniPc（T3 远端环境）上跑定向测试。

## 决定

1. PR 阶段只在 Linux 上跑 Python 测试、ruff、pyright、托盘 Node 测试、发布元数据校验与 review checks。`python_os` 对 PR 恒为 Linux。
2. PR 不再跑 macOS 与 Windows 的 Python 测试矩阵和托盘 Rust 检查；`Tray / macos-latest`、`Tray / windows-latest` 只在 main 上运行。
3. `scripts/ci_scope.py` 对 PR 输出两份本机清单：`local_tests`（`PLATFORM_CODE` 登记的分平台测试，`tests` 表示整套）与 `local_tray`（托盘 Rust 项的范围，`none|macos|all`）。`PLATFORM_CODE` 保留，它是哪些改动需要本机验证的唯一登记处。
4. 需要跑全部检查的改动（`ci_scope.py` 输出的 `reason` 以 `full:` 开头）合并后都会在 main 的三系统上跑整套，它们的本机清单分两档，`local_tray` 都是 `all`：
   - `local_tests` 为整套 `tests`：发版、打包与依赖（`pyproject.toml`、`uv.lock`、`src/agentnave/__init__.py`）、所有测试共用的 `tests/conftest.py`、删除或改名 `PLATFORM_CODE` 登记的文件（含登记目录下的文件）及其测试、删除或改名 Python 文件的同时改了 `scripts/ci_scope.py`（登记项可能已随文件删掉）、算不出差异时。
   - 其余（服务的非 Python 文件、删除普通模块、`tests/fixtures/`、CI 与 `scripts/ci_scope.py` 自身、未知路径等）只列改动涉及的 `PLATFORM_CODE` 测试，没有就为空。

   普通 Python 代码改动在 PR 上也跑 Linux 整套，但不属于上面两档：本机只列登记的测试，合并后 main 不再跑测试。

## 取舍

- 合并前不再有 macOS 与 Windows 的自动信号，平台差异只能靠 `local_tests` 清单人工补跑。`tests/test_ci_scope.py` 保证新增的分平台分支已登记，但不能保证本机真的跑过。
- 第二档改动若引出只在 macOS 或 Windows 出现、又没有登记的问题，合并前发现不了，要等合并后 main 在三系统上跑整套时才暴露。接受这一点，是因为这类改动大多与平台无关，而每次补跑两平台整套耗时很长。
- 发版 PR 的 macOS 与 Windows 验证同样移到本机。发版推送后 main 仍在三系统上跑整套测试，`release` 依赖这一步，因此发版门槛未减。
- PR 上不再做 macOS 与 Windows 的安装检查，这两项只在 main 上做。
