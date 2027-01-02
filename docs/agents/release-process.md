# Release Process

用户明确要求发版、核对本机正式版一致性或恢复失败发版时遵循本清单。CI 具体步骤以 `.github/workflows/python.yml` 为准。

## 不可绕过的边界

- 发版完成标准：版本 PR 经独立评审并合入 `origin/main` → `.github/workflows/python.yml` 全绿 → tag 与带全部安装包、`latest.json` 的 GitHub Release 已公开（用户明确缩小范围除外）。
- 严禁手动建/移 tag 或绕过 CI 手动发布 Release。
- 发版公开并复查 `Latest` 后，`.github/workflows/python.yml` 自动只保留最近 5 个稳定 GitHub Release 与过渡版 `v1.19.1`（更早的只删 Release，保留 git tag）。
- 发版提交须与本机正式版（`/Applications/AgentNave.app`）代码一致（版本元数据除外）；严禁在 `--dogfood` 试跑版状态下发版。安装或发布前须亲自实机检查托盘与设置页无报错。

## 版本 PR 同步清单（单 PR 内同步）

同一候选的运行代码已核实且未变化时，无需重复安装，门控不变。

1. **版本号**（严格递增稳定 `MAJOR.MINOR.PATCH`，一致性由自动化测试与 CI 强校验）：`pyproject.toml`、`src/agentnave/__init__.py`、`apps/tray/Cargo.toml`、`server.json`（顶层 `version` 与 PyPI `packages[].version`）。
2. **锁文件**：`uv.lock`（`uv lock`）、`apps/tray/Cargo.lock`。
3. **文档与更新日志**：
   - `docs/releases/v<version>.md`（单文件双语格式，必须同时包含 `<!-- lang:zh -->` 与 `<!-- lang:en -->` 两段：中文段以 `## 升级` 分节、英文段以 `## Upgrade` 分节，各自节前正文非空；应用内按当前界面语言选用对应段正文，`latest.json` 同时保留 `notes` 字符串与 `notes_i18n` 映射以兼容旧客户端；关键风险写在正文，`## 升级` / `## Upgrade` 放详细步骤）。
   - `docs/installation.md`、`docs/installation.zh.md`、`README.md`、`README.en.md`、`docs/linux-headless.md` 中的版本示例与升级说明。

## PyPI 与 MCP Registry 分发（可选启用）

- **首次启用 PyPI 自动发布**：
  1. 在 PyPI（`https://pypi.org`）为包 `agentnave` 登记 OIDC Trusted Publisher：Repository 为 `TimWongUp/agentnave`、Workflow 为 `python.yml`、Environment 为 `pypi`。
  2. 在 GitHub 仓库创建 `pypi` Environment，并将仓库变量 `PUBLISH_PYPI` 设为 `true`。
  3. 启用后，版本 PR 合入 `main` 且 `publish-release` 公开 GitHub Release 后，`.github/workflows/python.yml` 中的 `publish-pypi` job 仅持最小 `id-token: write` 权限，下载上游无 OIDC 权限的 Linux `verify` job 已校验的 `pypi-dist`（sdist/wheel）并通过 OIDC 上传（`skip-existing: true`，且使用显式 `!cancelled()` 与上游结果检查，重跑幂等、位于 GitHub Release 之后，绝不阻塞桌面安装包发布）。
- **MCP Registry 发布**：首次启用前，先确认 `mcp-publisher` 对 GitHub 账号 `TimWongUp` 授予的命名空间大小写（当前 `server.json` 与 `README.md` 归属注释为全小写 `io.github.timwongup/agentnave`，若实际鉴权区分大小写需在首次上传 PyPI 前同步调整）。对应版本已在 PyPI 公开且 `README.md` 包含与 `server.json` `name` 一致的 `<!-- mcp-name: ... -->` 归属注释后，由维护者核对根目录 `server.json` 并运行 `mcp-publisher publish`（需经明确发版授权，不在常规开发分支执行）。

## 失败恢复

- **临时/外部故障**（runner/网络抖动、补齐 secret）：在原提交重跑失败 workflow；`release` job 可续接同版本草稿，不移动已有 tag。已公开版本重跑时跳过构建上传、发布和历史清理，仍复查并按需校正 `Latest`。单独重跑下游任务时，上传前必须确认仍是草稿，禁止覆盖已公开附件。
- **代码或元数据缺陷**：新开版本递增 PR，重复推送同一版本号不会重触发发版。
