# 项目踩坑经验

只记本项目踩过的坑（现象、原因、避免方法、适用范围、日期与出处）；必须遵守的规则进 `AGENTS.md`，设计取舍进 ADR。

- 在设置了 `CLAUDE_CONFIG_DIR` 的宿主会话（如自定义 Claude 配置目录的 Claude Code）里跑托盘 `cargo test`，`hosts::tests::reload_guidance::native_copy_actions_use_resolved_fake_clis_and_preserve_host_files` 会把该目录读进假 CLI 的参数而失败（期望空行，实得配置目录路径），CI 没有该变量所以通过。避免方法：本机复跑该项时用 `env -u CLAUDE_CONFIG_DIR cargo test ...`，判断失败是否由改动引起前先在去掉该变量的环境或基线提交上复核。适用范围：本机在 AI 宿主里跑托盘 Rust 测试。（出处：加权真随机选位实施时的本机 cargo test 复核） [2026-12-18]
- 并行工作树共享 Cargo 构建目录时，托盘构建脚本可能沿用另一分支的产物，报当前分支从未引用的 Skill 目录不存在。先比对构建日志中的路径与当前 `apps/tray/build.rs`，若不符，为本次校验指定独立的 `CARGO_TARGET_DIR`，避免改动其他分支的文件或清空共享缓存。适用范围为多工作树并行构建托盘。（出处：ADR-0158 实施时的托盘构建与独立目录复跑） [2026-12-18]
- `seat_presets.json` 中带 `group` 的旧专项仍用于迁移历史规则。删除其 `access` 会使托盘在 `rules/roles.rs` 还原旧规则时因缺失字段而崩溃。保留旧分组的迁移元数据，界面只提取名称和职责。适用范围为专项预设和历史自定义规则迁移。（出处：`rules::roles::custom_migration_keeps_dispatch_and_cleans_generated_first_lines`） [2026-12-18]

- 托盘的 reqwest 客户端开着 `system-proxy` 时，macOS 系统代理的例外列表只有 `localhost` 没有 `127.0.0.1`，发往 `http://127.0.0.1:端口` 的请求也会交给代理；本机代理不转发回环地址就回 503，表现为语音摘要报「语音服务暂时不可用（503）」、`voice::summary` 测试在开着系统代理的 Mac 上失败而 GitHub 托管机器上通过。避免方法：发往本机地址的请求用 `.no_proxy()` 的客户端（判断用 `endpoint::is_loopback_url`），新建 HTTP 客户端时先想清楚目标是否可能在本机。适用范围：托盘里所有可能访问本机服务（Magpie、Ollama、本地回调）的 HTTP 客户端。（出处：PR #681） [2026-12-17]
- 测试轮询子进程用 `Path.write_text` 写的计数或标记文件时，`write_text` 先截断再写，读方可能在两步之间读到空字符串，`int('')` 抛 `ValueError`，表现为 `test_collab.py` 的 steer 用例在 Linux、Windows CI 上偶发失败、本机很难复现。避免方法：读方等到内容非空且合法再判断（只等 `exists()` 不够），或写方先写临时文件再 `os.replace`（Windows 上读方打开时替换可能失败，读方容错更稳）。适用范围：测试里跨进程用文件传递状态的轮询。（出处：PR #682） [2026-12-17]
- 在 Claude Code 等宿主里跑 pytest 时，服务在导入 `mcp_runtime` 时按父进程链判定宿主（`HOST = detect_host()`），并把宿主自己的 CLI 加进 `EXCLUDED_PROVIDERS`，用到该 CLI 的用例报 `Provider 'claude' is excluded by this host`；CI 没有宿主父进程所以通过，本机必现。`env -i` 清环境变量也没用，因为判定看的是进程祖先。避免方法：公共夹具让 `agentnave.host.read_process_parent`/`read_process_argv` 不可读，并清掉 `AGENTNAVE_HOST` 等变量，且要在 `tests/conftest.py` 导入任何服务模块之前做（导入时算好的 `HOST`、排除列表和工具说明逐个复位会漏）。适用范围：本机在任何 AI 宿主里跑 Python 测试。（出处：PR #684） [2026-12-17]
- macOS 和 Windows 的默认文件系统不区分大小写，按文件名做保护或权限判断时若区分大小写比较，`Profile.md` 会打开 `profile.md` 却绕过针对后者的保护。避免方法：涉及受保护文件名的判断统一用 ASCII 不分大小写匹配，列表展示与写入校验用同一套规则。适用范围：托盘和服务里所有按文件名决定能否改写、删除的地方。（出处：PR #676） [2026-12-17]
- Windows 上 `Path::join`（Python 的 `Path` 同理）遇到 `C:foo.md` 这类带盘符前缀的名字会改成盘符相对路径，落到目标目录之外；只检查有没有分隔符拦不住。避免方法：用户给的单层文件名在拼接前拒绝盘符前缀、路径分隔符和控制字符。适用范围：所有把用户输入的名字拼进目录的地方。（出处：PR #676） [2026-12-17]
- Windows 保留设备名 `CON`、`PRN`、`AUX`、`NUL`、`COM1`–`COM9`、`LPT1`–`LPT9`（不分大小写，带扩展名如 `con.notes` 也算）不能作文件名，在 Windows 上创建失败或跨端同步异常，macOS 上却正常。避免方法：新建文件时对首段去尾空格后按 ASCII 不分大小写拒绝这些名字，同时放行 `console`、`com0`、`com10`。适用范围：所有由用户命名并新建文件的地方。（出处：PR #676） [2026-12-17]
- macOS WKWebView 里的中文输入法按回车确认组字时，`KeyboardEvent.isComposing` 可能为 false，只判 `!e.isComposing` 会把确认组字的回车当成提交。避免方法：同时判断 `e.keyCode !== 229`。适用范围：托盘界面所有回车提交的输入框。（出处：PR #676） [2026-12-17]
- Windows 上 `os.open` 默认按文本模式写，`\n` 会被转成 `\r\n`，写入的字节与内存里的快照不一致，后续比对失败。避免方法：用 `os.open` 写文件时把 `getattr(os, "O_BINARY", 0)` 并入标志。适用范围：Python 里用 `os.open` 独占新建或写入、之后还要比对内容的文件。（出处：PR #675） [2026-12-17]
- Windows 文件名不能含 `<`、`>`、`:`、`"`、`|`、`?`、`*`，测试夹具建 `0001-<sessions>.md` 这类文件会抛 `OSError [Errno 22]`，macOS 和 Linux 上却正常。避免方法：这类特殊文件名的用例只在非 Windows 平台创建，其余平台照常校验。适用范围：跨平台测试夹具的文件命名。（出处：PR #675） [2026-12-17]
- Windows 上用 `Path.write_text` 写含 `\r\n` 的测试夹具，换行会再被转换一次，按行解析的用例因此失败。避免方法：需要精确换行的夹具用 `write_bytes` 按原始字节写，解析时忽略行尾空白（含 `\r`）。适用范围：涉及 CRLF 的测试夹具与按行解析的代码。（出处：PR #675） [2026-12-17]
- 没开开发者模式的 Windows 账户创建符号链接会抛 `WinError 1314`，相关测试在搭夹具时就失败。避免方法：测试创建符号链接时捕获 `OSError` 并跳过，拒绝符号链接的产品逻辑交给有权限的环境覆盖。适用范围：Windows 上运行的符号链接相关测试。（出处：PR #675） [2026-12-17]
