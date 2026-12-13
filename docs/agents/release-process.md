# Release Process

用户明确要求发版、核对本机正式版一致性或恢复失败发版时遵循本清单。CI 具体步骤以 `.github/workflows/python.yml` 为准。

## 不可绕过的边界

- 发版完成标准：版本 PR 经独立评审并合入 `origin/main` → `.github/workflows/python.yml` 全绿 → tag 与带全部安装包、`latest.json` 的 GitHub Release 已公开（用户明确缩小范围除外）。
- 严禁手动建/移 tag 或绕过 CI 手动发布 Release。
- 发版提交须与本机正式版（`/Applications/AgentNave.app`）代码一致（版本元数据除外）；严禁在 `--dogfood` 试跑版状态下发版。安装或发布前须亲自实机检查托盘与设置页无报错。

## 版本 PR 同步清单（单 PR 内同步）

标准发版只开一份版本 PR，版本号、锁、更新日志和文档在同一个候选内同步。同一候选已跑完整门控并完成实机验收、且待复用安装包或产物未变化时，可复用该次证据，不重复安装；候选或产物变化后重新验证。完整项目门控不能省略。

1. **版本号**（严格递增稳定 `MAJOR.MINOR.PATCH`，一致性由自动化测试与 CI 强校验）：`pyproject.toml`、`src/agentnave/__init__.py`、`apps/tray/Cargo.toml`。
2. **锁文件**：`uv.lock`（`uv lock`）、`apps/tray/Cargo.lock`。
3. **文档与更新日志**：
   - `docs/releases/v<version>.md`（首行标题；正文非空；`## 升级` 独立成节。应用内只显示去掉首行标题、该节之前的正文，关键风险写在这段正文；`## 升级` 放详细步骤）。
   - `docs/installation.md`、`README.md`、`README.en.md`、`docs/linux-headless.md` 中的版本示例与升级说明。

## 失败恢复

- **临时/外部故障**（runner/网络抖动、补齐 secret）：在原提交重跑失败 workflow；`release` job 自动续接草稿 tag/Release，不移动已有 tag。
- **代码或元数据缺陷**：新开版本递增 PR，重复推送同一版本号不会重触发发版。
