# ADR-0182: 正式接入内置 OpenCode 与通用自定义 ACP CLI

- 状态：已接受（合并前须完成真实 `opencode` CLI 配额授权实测验收）
- 日期：2027-01-01
- 关联：[ADR-0141](0141-antigravity-runs-over-acp.md)、[ADR-0155](0155-decision-model-in-front-and-one-seat-catalog.md)、[ADR-0165](0165-merge-apps-settings-and-two-step-onboarding.md)

## 背景

在 P1-2a 将 `agy_acp` 抽离为协议无关的通用 `src/agentnave/acp_core/` 后，AgentNave 已具备标准的 Agent Client Protocol（ACP）JSON-RPC 2.0 传输、握手、权限/表单代答、Token 用量透传与会话续接能力。此前 OpenCode 曾因未经实测而暂撤；同时，越来越多第三方编程代理 CLI 开始原生支持标准 ACP，用户希望无需为每个新 CLI 单独等待发版就能将其接入为员工。

## 决策（路线 A）

1. **正式恢复并完整支持内置 `opencode` Provider（员工 + 主管）**：
   - **员工侧**：新增共享基类 `AcpBaseAdapter`（`src/agentnave/adapters/acp.py`）与 `OpenCodeAdapter`（`src/agentnave/adapters/opencode.py`），经 `python -m agentnave.acp_core --one-shot -- opencode acp` 驱动 OpenCode，支持流式事件、工具活动、`TokenUsage`、原生权限弹窗与 `answer_prompt` 代答、`session/load` 冷续接与密钥脱敏；空 `provider_options` 下绝不注入隐式默认值或隐藏环境变量。
   - **主管侧**：`HostName` 恢复 `"opencode"`（从 `RetiredHostName` 移除），支持 `AGENTNAVE_HOST=opencode` 与祖先进程识别（`opencode` / `OpenCode.app`）；托盘按 OpenCode 官方 `$defs["Mcp.LocalConfigEncoded"]`（`additionalProperties: false`）写入 `~/.config/opencode/opencode.json`（若存在 `opencode.jsonc` 且无 `opencode.json` 则优先读写 `opencode.jsonc`，支持 `OPENCODE_CONFIG_DIR` / `XDG_CONFIG_HOME`）的 `mcp.servers.agentnave`：
     - 仅写入 `type: "local"`、`command: ["<launcher-path>"]`、`environment: {...}`、`timeout: 360000`，**严禁写入 `enabled`、`args` 或 `env` 键**。
     - 全局规则目标为 `AGENTS.md`，Skill 目录为 `<opencode_root>/skills/agn-manager` 等。

2. **新增通用自定义 ACP 员工桥接 Provider（`acp` + `<data_root>/acp.json`）**：
   - 由 `<data_root>/acp.json`（`version: 1`、`default_profile`、`profiles`）管理用户自定义的第三方 ACP CLI 配置，Python 与托盘 Rust 双端共享完全一致的严格 Schema 校验：
     - `id` 仅允许 `^[a-z0-9][a-z0-9-]{0,31}$`，拒绝保留名 `default`、`opencode`；
     - `command` 必须为非空字符串数组（拒绝 shell 字符串拼接、空串与控制字符）；
     - `resume_method` 仅允许 `^[a-zA-Z0-9_/-]{1,64}$`（默认 `session/load`）；
     - `env` 键值均为字符串且绝不泄漏到日志、错误或工具描述。
   - `SeatChoice` 新增可选字段 `acp_profile`（仅在 `provider == "acp"` 时允许设置，未设置时序列化完全省略，对已有非 `acp` 席位零改动），派发时自动转为 `provider_options["profile"]`，避免与 `ollama/llama3:8b` 类含冒号/斜杠模型名冲突。
   - **架构不对称性说明**：ACP 协议仅定义 Client → Agent（员工执行）侧标准，未统一各客户端作为主管接入外部 MCP 服务器的配置文件路径与格式。因此 `acp` 明确定位为**仅员工侧通用桥接**（与 `hermes` 仅作主管侧形成对称），不设固定主管配置路径，在托盘「设置 → 应用」底部提供独立的「自定义 ACP CLI」管理卡片（`GET/PUT/DELETE /api/acp-profiles`，预览模式写操作返回 `403`）。

3. **保留原生协议适配器不退化**：
   - `src/agentnave/adapters/codebuddy.py` 与 `src/agentnave/adapters/grok.py` 保持完全不动，保留各自更丰富的原生协议能力（如原生 `steer` 控制帧、原生状态/权限语义等），不退化为通用 ACP。

4. **合并前真实 CLI 验收门控**：
   - 日常与 CI 回归一律使用 fake ACP 可执行脚本，零真实外部 CLI 调用。
   - 依 `AGENTS.md` 新增 Provider 门控，本改动合并前须取得当次配额授权，完成至少一次真实 `opencode` CLI（及可选第三方 ACP CLI）端到端调用验收。

## 后果

- 零 SQLite schema 变更，所有既有会话、工位与配置完全向后兼容。
- 托盘 UI 新增 OpenCode 主管接入与自定义 ACP CLI 卡片，不污染常规主管卡片区。
- 任何符合标准 ACP 的新 CLI 均可由用户在 `acp.json` 或托盘设置中自助接入并绑定至工位，不再阻塞于服务发版。
