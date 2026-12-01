# ADR-0134：Windows Antigravity CLI 使用交互模式

- 状态：部分修订
- [ADR-0141](0141-antigravity-runs-over-acp.md) 修订：Windows 员工派发改用 ACP stdio，继续由 Windows Job Object 监督。
- 日期：2026-11-29
- `antigravity_interactive` 开关与 `-p` 退路由 [ADR-0136](0136-agy-interactive-only-and-prompt-isolation.md) 取消。
- 修订 [ADR-0072](0072-antigravity-interactive-runtime.md) 与 [ADR-0114](0114-tui-runtime-like-a-user.md) 第 1 节关于 Windows 不使用 `agy` 交互模式的例外。

## 背景

Windows 此前只能以 `-p`（`--input-format stream-json --output-format stream-json`）运行 Antigravity CLI（`agy`），员工页在 Windows 下也隐藏了 Antigravity 的「交互模式运行」开关。服务现已具备 Windows ConPTY 与 kill-on-close Job Object 监督基础设施（[ADR-0086](0086-windows-claude-interactive.md)），`agy` 交互模式也已切到原生 OSC 7501 状态事件与私有 `--log-file`（[ADR-0102](0102-agy-native-status.md)），不再依赖 Unix hooks 或共享日志，因此 Windows 上具备实现同一套交互运行时的条件。

## 决定

- **Windows 运行时**：`agentnave.agy_tui` 在 Windows 上通过系统 ConPTY（`WindowsTerminal`）启动 `agy.exe`/`.cmd`，并沿用现有 Windows supervisor 的 kill-on-close Job Object 管理 helper、ConPTY 子进程及其后代。事件输出按 UTF-8 字节原样写到 stdout；版本探测经 `popen_args` 兼容 `.cmd`/`.bat` 且不弹控制台窗口；括号粘贴中的非 ASCII 字符经 ConPTY `win32-input-mode`（`conpty_paste`）发送 UTF-16 码元，避免 ConPTY 将 `—`（U+2014）等标点转成 `KeyUp` 事件后被通过 `ReadConsoleInputW` 读取输入的 `agy.exe` 丢弃。Windows 无 POSIX `SIGTERM`，`close()` 跳过 `terminate()` 与 5 秒信号等待，在 `OSC 7501 done` 与 transcript 落盘等待完成后直接由 `WindowsTerminal.close()` 关闭并终止进程树（同 `claude_tui`，[ADR-0086](0086-windows-claude-interactive.md)；修订 [ADR-0072](0072-antigravity-interactive-runtime.md) 在 Windows 上的 5 秒 `SIGTERM` 宽限）。
- **私有临时目录与清理**：Windows 交互路径通过 `PreparedCommand.temp_dir_env="AGENTNAVE_AGY_TMP"` 在调用专属临时目录中放置 `agy.log`；helper 正常退出前先关闭 ConPTY 再尽力清理，正常结束或取消后由服务在进程树停止后兜底移除，避免文件句柄未释放覆盖已有结果或取消时泄漏目录。
- **开关、适用条件与界面**：Windows 与 macOS／Linux 共用 `settings.json` 的 `antigravity_interactive`（缺省打开），并在托盘员工页显示 Antigravity 的「交互模式运行」开关。仍只在 `dangerously_skip_permissions=true` 且未传 `print_timeout`、`disable_slash_commands`、非受限工具席位时启用；不放开权限、受限工具席位与显式 `interactive=false` 的行为不变；版本低于 `agy 1.5.10` 在开启交互模式时会因版本过低受阻（升级 `agy` 或在 App 中关闭「交互模式运行」／显式传 `interactive=false` 退回 `-p`）。

## 取舍

复用 `WindowsTerminal` 与 Job Object 不增加额外运行时依赖，也避免了双套交互逻辑；但终端行为与 OSC 7501 透传仍受 Windows ConPTY 与 `agy.exe` 版本影响。已完成本机 Windows `agy.exe 1.5.20` 真实交互模式验收（覆盖全新未信任目录、多行中文与破折号粘贴、OSC 7501 终态、`--conversation` 同会话续接及临时目录清理），以及 ConPTY 假 `agy.cmd` 自动化测试与取消清理测试。
