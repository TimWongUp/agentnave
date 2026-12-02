# 评审要点

供 `agentnave-review` 定深、选视角和写简报时读取。边界与合同以 `AGENTS.md`、`docs/context/architecture.md` 和现行 ADR 为准，这里只列评审时要盯的失败和触发条件。

## 失败定义

以下任一发生即算缺陷，按影响定严重度：

- **文档撒谎**：README、Skill、架构文档或工具描述写的行为与代码不符，或改了行为没同步该同步的文档（分工见 `AGENTS.md`「Context change gate」）。
- **Adapter 静默设参**：Provider Adapter 设置了协议必需、调用方显式或回执注明的 App 默认值以外的模型、effort、权限、工具或 prompt 增补；boss 未授权却追加了权限类参数。
- **跨端不一致**：服务、托盘、设置页共用的配置文件、数据根文件或 JSON 真源在一端改了另一端没跟上；测试夹具与真实格式不一致。
- **预览版写正式数据**：预览版构建写入正式数据根、宿主配置或 Skill。
- **凭据与环境泄漏**：环境变量、账号配置目录、API Key 跨 Provider、跨账号或跨进程泄漏，或被写进日志、历史、回执。
- **进程树失控**：supervisor 漏杀或误杀 Provider 进程树；Windows 用 process group 冒充树级所有权。
- **迁移不可逆却未声明**：改动了 SQLite 库结构（`SCHEMA_VERSION` / 迁移逻辑）或持久化 JSON 数据格式，导致旧正式版无法继续读写，却未在 PR 说明中明确标注。

## 敏感行为与最低深度

路径只是线索，按实际行为变化触发；只改注释、文案或日志措辞不自动抬级，在记录里写明。

| 位置 | 触发升级的行为变化 | 最低深度 | 必看视角 |
| --- | --- | --- | --- |
| `.github/workflows/`、发版脚本 | 触发条件、权限、产物、tag 或发布步骤变化 | 深审 | 信任与数据、契约与兼容 |
| 进程树 supervisor（POSIX 进程组、Windows Job Object） | 创建、监督、终止或清理逻辑变化 | 深审 | 并发与状态、平台 |
| 凭据与环境变量隔离、账号目录 | 传入 Provider 的环境、登录态或配置目录变化 | 深审 | 信任与数据、平台 |
| 数据根文件、SQLite schema 与迁移 | 字段、版本、迁移、写入方或读写时序变化 | 深审 | 契约与兼容、并发与状态 |
| `apps/tray/src/hosts/` | 宿主配置接管、写入事务与 Skill/规则块替换逻辑 | 深审 | 信任与数据、并发与状态 |
| `apps/tray/src/update/` | 服务安装、版本切换、回滚与更新逻辑 | 深审 | 契约与兼容、平台 |
| Provider Adapter 的权限与参数映射 | 新增或改变传给 CLI 的参数、权限档位映射 | 标准 | 契约与兼容、规格与范围 |
| MCP 工具 schema、回执字段、Skill 与规则块正文 | 公开字段或 boss 可见指令变化 | 标准 | 契约与兼容、架构与文档 |

## 不报

- ruff、pyright、pytest、`cargo fmt`、`cargo clippy`、`cargo test` 与 `scripts/review_checks.py` 已覆盖的问题。
- 存量超过 100 行的函数或 1000 行的文件（`AGENTS.md`「Code readability」规定存量不汇报）；新增超限由 `review_checks.py --base` 提示。
- 纯风格、命名偏好和不影响行为的 nit。

## 确定性检查

派评审工位前先跑：

```bash
uv run ruff format --check .
uv run ruff check .
uv run pyright
uv run pytest            # 或只跑受影响的测试
uv run python scripts/sync_skills.py --check
uv run python scripts/review_checks.py --base <base>
```

改动 `apps/tray` 时另在 `apps/tray` 下跑 `cargo fmt --check`、`cargo clippy --all-targets -- -D warnings`、`cargo test`。
