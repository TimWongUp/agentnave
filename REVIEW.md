# 评审要点

供 `agn-review` 定深、选视角和写简报。静态门与不变量已由 ruff/pyright/pytest/`tests/test_architecture_invariants.py`/`scripts/review_checks.py --base <base>` 覆盖，不重复汇报。

## 失败定义（人工/评审聚焦）

- **文档撒谎**：面向用户或主管的文档/Skill/工具描述与实际行为不符，或改了行为未同步对应文档。
- **权限与参数越界**：调用路径把权限或默认值下沉到 Adapter，或主管未授权追加权限类参数。
- **跨端行为漂移**：服务与托盘共用配置文件、锁顺序或夹具（`tests/fixtures/app-files/`）一端改了另一端没跟上。
- **预览版污染正式态**：预览版写入正式数据根、宿主配置/Skill 或读取正式 `decision-keys.json`。
- **凭据与环境泄漏**：环境变量、账号目录、API Key 跨 Provider/账号/进程泄漏，或落入日志/历史/回执。
- **进程树与生命周期漏洞**：supervisor 漏杀/误杀进程树；新增进程内易失状态未计入 `restart_safe`。
- **评判标准被悄悄放宽**：删除或弱化有效断言、新增门控豁免、调宽阈值、把失败改成跳过或修改基准数据，却未在 PR 说明中逐条交代理由。
- **不可逆迁移未声明**：改动 SQLite schema 或持久化 JSON 导致旧正式版无法读写，却未在 PR 说明中标注。

## 敏感行为与最低深度

仅改注释、文案或日志措辞不自动抬级（在记录写明理由）。

| 位置 | 触发升级的行为变化 | 最低深度 | 必看视角 |
| --- | --- | --- | --- |
| `.github/workflows/`、发版脚本 | 触发、权限、产物、tag 或发布步骤 | 深审 | 信任与数据、契约与兼容 |
| 进程树 supervisor（POSIX / Windows Job Object） | 创建、监督、终止或清理逻辑 | 深审 | 并发与状态、平台 |
| 凭据/环境变量隔离、账号目录 | 传入 Provider 的环境、登录态或配置目录 | 深审 | 信任与数据、平台 |
| 数据根文件、SQLite schema 与迁移 | 字段、版本、迁移、写入方或锁顺序 | 深审 | 契约与兼容、并发与状态 |
| `apps/tray/src/hosts/`、`apps/tray/src/update/` | 宿主接管写入事务、Skill/规则块正文与替换、更新回滚 | 深审 | 信任与数据、并发与状态、平台、架构与文档 |
| Adapter 权限/参数映射；MCP schema、回执与 Skill 正文 | CLI 参数映射、公开字段或主管可见指令 | 标准 | 契约与兼容、规格与范围 |
| `tests/test_architecture_invariants.py`、`scripts/review_checks.py`、`scripts/review_cjk.py`、`scripts/ci_scope.py`（含 `PLATFORM_CODE`）、`docs/testing/dispatch-baseline.json` | 放宽断言、新增豁免、调宽阈值、缩小扫描或本机补跑范围、修改基准；普通新增测试或重构不自动抬级 | 标准（改变检查机制本身为深审） | 规格与范围、测试 |

## 不报

- ruff/pyright/pytest/cargo/`review_checks.py` 已报项；存量超限函数/文件；纯风格 nit。
