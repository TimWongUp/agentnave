# 项目踩坑经验

只记本项目踩过的坑（现象、原因、避免方法、适用范围、日期与出处）；必须遵守的规则进 `AGENTS.md`，设计取舍进 ADR。

- 托盘的 reqwest 客户端开着 `system-proxy` 时，macOS 系统代理的例外列表只有 `localhost` 没有 `127.0.0.1`，发往 `http://127.0.0.1:端口` 的请求也会交给代理；本机代理不转发回环地址就回 503，表现为语音摘要报「语音服务暂时不可用（503）」、`voice::summary` 测试在开着系统代理的 Mac 上失败而 GitHub 托管机器上通过。避免方法：发往本机地址的请求用 `.no_proxy()` 的客户端（判断用 `endpoint::is_loopback_url`），新建 HTTP 客户端时先想清楚目标是否可能在本机。适用范围：托盘里所有可能访问本机服务（Magpie、Ollama、本地回调）的 HTTP 客户端。 [2026-12-17，出处：fix/voice-loopback-proxy]
- 测试轮询子进程用 `Path.write_text` 写的计数或标记文件时，`write_text` 先截断再写，读方可能在两步之间读到空字符串，`int('')` 抛 `ValueError`，表现为 `test_collab.py` 的 steer 用例在 Linux、Windows CI 上偶发失败、本机很难复现。避免方法：读方等到内容非空且合法再判断（只等 `exists()` 不够），或写方先写临时文件再 `os.replace`（Windows 上读方打开时替换可能失败，读方容错更稳）。适用范围：测试里跨进程用文件传递状态的轮询。 [2026-12-17，出处：test/collab-steer-counter-race]
- 在 Claude Code 等宿主里跑 pytest 时，服务在导入 `mcp_runtime` 时按父进程链判定宿主（`HOST = detect_host()`），并把宿主自己的 CLI 加进 `EXCLUDED_PROVIDERS`，用到该 CLI 的用例报 `Provider 'claude' is excluded by this host`；CI 没有宿主父进程所以通过，本机必现。`env -i` 清环境变量也没用，因为判定看的是进程祖先。避免方法：公共夹具让 `agentnave.host.read_process_parent`/`read_process_argv` 不可读，并清掉 `AGENTNAVE_HOST` 等变量，且要在 `tests/conftest.py` 导入任何服务模块之前做（导入时算好的 `HOST`、排除列表和工具说明逐个复位会漏）。适用范围：本机在任何 AI 宿主里跑 Python 测试。 [2026-12-17，出处：test/host-isolation]
