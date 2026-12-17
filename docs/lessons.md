# 项目踩坑经验

只记本项目踩过的坑（现象、原因、避免方法、适用范围、日期与出处）；必须遵守的规则进 `AGENTS.md`，设计取舍进 ADR。

- 托盘的 reqwest 客户端开着 `system-proxy` 时，macOS 系统代理的例外列表只有 `localhost` 没有 `127.0.0.1`，发往 `http://127.0.0.1:端口` 的请求也会交给代理；本机代理不转发回环地址就回 503，表现为语音摘要报「语音服务暂时不可用（503）」、`voice::summary` 测试在开着系统代理的 Mac 上失败而 GitHub 托管机器上通过。避免方法：发往本机地址的请求用 `.no_proxy()` 的客户端（判断用 `endpoint::is_loopback_url`），新建 HTTP 客户端时先想清楚目标是否可能在本机。适用范围：托盘里所有可能访问本机服务（Magpie、Ollama、本地回调）的 HTTP 客户端。 [2026-12-17，出处：fix/voice-loopback-proxy]
