# ADR-0170：账号登录弹窗改为原生界面优先、内嵌终端作后备

- 状态：已接受
- 日期：2026-12-25
- 修订：[ADR-0103](0103-tray-embedded-terminal.md)（内嵌终端从默认直接展示改为登录弹窗的可展开后备视图）、[ADR-0108](0108-multi-account-isolation.md)（独立账号登录弹窗与添加账号向导第 2 步默认展示原生登录界面而非直接展示终端）

## 背景

ADR-0103 与 ADR-0108 将账号登录做成在弹窗内直接展示内嵌 xterm.js 终端。实际使用中，长 OAuth URL 在窄终端内频繁折行、难以点选，验证码粘贴体验差（且 Windows WebView2 中 xterm 默认将 `Ctrl+V` 吞为 `\x16` 而无法粘贴），用户难以直观判断登录处于等待浏览器、校验中还是失败状态。

同时，三个需要独立登录的 CLI（Claude Code、Codex、Antigravity）行为各不相同：
- Claude (`claude auth login`) 会自动打开浏览器，并在终端以 OSC 8 输出链接与可选验证码提示；
- Codex (`codex login`) 启动本地回调服务并尝试打开浏览器，无需手动填码；
- Antigravity (`agy acp --login`) 不自动打开浏览器，输出 Google OAuth 链接并等待用户粘贴验证码或落地页完整 URL。

## 决定

- **原生界面优先，共用一套控制器**：单独的登录弹窗与添加账号向导第 2 步共用 `account-login.js` 提供的原生登录界面与状态机（`starting` / `waiting` / `verifying` / `succeeded` / `failed` / `cancelled`，交互和状态划分参考 MIT 协议的 `t3code`）。仍沿用现有 CLI 登录命令与 PTY 会话，不引入额外后端状态机或第三方依赖。
- **前端解析输出流与严格链接校验**：隐藏的登录终端 iframe 保持运行（确保 Windows ConPTY 光标查询正常应答、展开时不重启 CLI 且不丢输出），并在 `stream=1` 模式下把输出流转发给父窗口。前端解析器处理分块到达、ANSI 控制码、折行 URL 与 OSC 8 超链接；只接受 `https://` 且命中各 CLI 已知登录域名白名单的链接，多次出现时采用最新有效链接。CLI 已自行打开浏览器时前端不重复打开。
- **验证码提交与敏感信息保护**：需要或支持手动填码的 CLI（Antigravity、Claude）提供单行验证码输入框，去除首尾空白与换行、非空才能提交，经现有 `/app/terminal/input` 写入并回车，提交后进入校验中防重复提交；CLI 报错并再次索要时允许重填。登录链接与验证码均不写日志、不落盘、不进入错误信息。
- **状态核对与退出码兜底**：登录是否成功以现有登录状态读取（`/app/accounts/status`）为准；对于没有状态可读的账号（`tellsState === false`），严格依据 CLI 退出码判定（仅退出码 0 视为成功），不谎报已登录。
- **后备终端默认收起、异常自动展开，并修复 Windows 剪贴板快捷键**：后备终端默认折叠，超时未识别到有效链接或出现无法识别的交互提问时自动展开，用户也可随时手动展开或收起。在 `terminal-view.js` 中为非 macOS 平台注册自定义键盘处理，放行 `Ctrl+V`、`Ctrl+Shift+V` 与有选区时的 `Ctrl+C` 给浏览器原生剪贴板事件（无选区 `Ctrl+C` 仍发 `\x03` 中断，保留 bracketed paste、无重复粘贴，不影响 macOS `Command+V`）。关闭弹窗、点击取消或按 Escape 沿用既有 `/app/terminal/close` 进程树清理路径。

## 取舍

- **优先前端解析现有 PTY 输出流，而非重写三套后端登录协议**：保持后端薄且不引入跨重启易失状态；代价是依赖各 CLI 输出中的 OAuth URL 与常见错误提示特征，因此在超时或遇到未知交互时自动展开后备终端兜底。
- **后备终端 iframe 保持挂载而非按需销毁重建**：保证切换显示/隐藏不重启 CLI、不丢失历史输出，且 Windows ConPTY 启动查询始终有应答；代价是登录弹窗打开期间后台多维护一个隐藏 iframe，弹窗关闭即销毁。
