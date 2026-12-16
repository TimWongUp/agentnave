# Release Process

用户明确要求发版、核对本机正式版一致性或恢复失败发版时遵循本清单。CI 具体步骤以 `.github/workflows/python.yml` 为准。

## 不可绕过的边界

- 发版完成标准：版本 PR 经独立评审并合入 `origin/main` → `.github/workflows/python.yml` 全绿 → tag 与带全部安装包、`latest.json` 的 GitHub Release 已公开（用户明确缩小范围除外）。
- 严禁手动建/移 tag 或绕过 CI 手动发布 Release。
- 发版公开并复查 `Latest` 后，`.github/workflows/python.yml` 自动只保留最近 5 个稳定 GitHub Release 与过渡版 `v1.19.1`（更早的只删 Release，保留 git tag）。
- 发版提交须与本机正式版（`/Applications/AgentNave.app`）代码一致（版本元数据除外）；严禁在 `--dogfood` 试跑版状态下发版。安装或发布前须亲自实机检查托盘与设置页无报错。

## 版本 PR 同步清单（单 PR 内同步）

同一候选的运行代码已核实且未变化时，无需重复安装，门控不变。

1. **版本号**（严格递增稳定 `MAJOR.MINOR.PATCH`，一致性由自动化测试与 CI 强校验）：`pyproject.toml`、`src/agentnave/__init__.py`、`apps/tray/Cargo.toml`。
2. **锁文件**：`uv.lock`（`uv lock`）、`apps/tray/Cargo.lock`。
3. **文档与更新日志**：
   - `docs/releases/v<version>.md`（标题可选；正文非空；`## 升级` 独立成节。应用内只显示去掉可选标题、该节之前的正文，关键风险写在这段正文；`## 升级` 放详细步骤）。
   - `docs/installation.md`、`README.md`、`README.en.md`、`docs/linux-headless.md` 中的版本示例与升级说明。

## 失败恢复

- **临时/外部故障**（runner/网络抖动、补齐 secret）：在原提交重跑失败 workflow；`release` job 可续接同版本草稿，不移动已有 tag。已公开版本重跑时跳过构建上传、发布和历史清理，仍复查并按需校正 `Latest`。单独重跑下游任务时，上传前必须确认仍是草稿，禁止覆盖已公开附件。
- **代码或元数据缺陷**：新开版本递增 PR，重复推送同一版本号不会重触发发版。
