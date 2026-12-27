# 性能基线与优化记录

本文档记录 AgentNave 的关键性能基线与优化前后对比，是仓库内性能数字的唯一存放处，其他文档只引用本文件，不重复罗列数字。凡涉及性能优化的 PR，合入前须按相同条件补齐前后对比并同步更新本文档。

## 测量方法

### macOS 托盘空闲 CPU（实测）

- 条件：托盘启动满 3 分钟后开始采样；切换状态后等待 20 秒稳定；每种状态连续测 3 次取中位数。
- 固定三种状态：办公室、设置页「应用」、窗口关闭。
- 测法：用 `ps -o time= -p <pid>` 间隔 50 秒取两次累计 CPU 时间，差值除以 50 秒得单核百分比：

```bash
t1=$(ps -o time= -p <pid>)
sleep 50
t2=$(ps -o time= -p <pid>)
echo "$t1 -> $t2"
```

### Windows 托盘空闲 CPU（实测）

- 条件：**必须记录窗口是否最小化以及当前所在页面**，不同窗口状态不可直接比较。
- 测法：用 PowerShell 间隔约 60 秒读取两次 `TotalProcessorTime`，按实际耗时间隔（秒）计算单核百分比：

```powershell
$p = Get-Process -Id <pid>
$t0 = Get-Date; $c0 = $p.TotalProcessorTime.TotalSeconds
Start-Sleep -Seconds 60
$p.Refresh()
$t1 = Get-Date; $c1 = $p.TotalProcessorTime.TotalSeconds
$dt = ($t1 - $t0).TotalSeconds
"{0:N3}% (dt={1:N2}s)" -f ((($c1 - $c0) / $dt) * 100), $dt
```

### 模拟基准（仅定位单项路径）

以下命令定义在托盘测试源码中，用于隔离评估单条代码路径的改动收益；**不能替代真机实测**。

- 真实规模空闲扫描与 5 轮中位数基准（`apps/tray/src/data/tests/idle_cpu.rs`）：
  ```bash
  cargo test --manifest-path apps/tray/Cargo.toml --release data::tests::idle_cpu::benchmark_idle_data_scan_realistic -- --ignored --nocapture
  ```
- 命中共享扫描后的 `route()` 分段耗时剖析（`apps/tray/src/data/tests/idle_cpu.rs`）：
  ```bash
  cargo test --manifest-path apps/tray/Cargo.toml --release data::tests::idle_cpu::profile_route_hit_breakdown -- --ignored --nocapture
  ```
- 宿主配置读取与空闲请求耗时基准（`apps/tray/src/hosts/tests/idle_cpu.rs`）：
  ```bash
  cargo test --manifest-path apps/tray/Cargo.toml --release hosts::tests::idle_cpu::bench_idle_cpu_requests -- --ignored --nocapture
  ```

## 记录规则

- 每条记录须注明：**日期、PR、受测版本、平台、状态、测法、改前、改后、实测或模拟、局限**。
- **实测与模拟分开记录，不混比**。
- 不同窗口状态、不同配置体积或不同采样口径的数据不可直接横向比较，必须写明局限。
- 采样中的异常值（如短暂后台任务）照实列出，不剔除。

## 实测记录

### macOS 托盘空闲 CPU（2026-12-25）

- **性质**：实测
- **平台**：Apple Silicon、macOS 27.2
- **单位与目标**：单核百分比；目标 `< 4.5%`
- **测法**：`ps -o time= -p <pid>` 间隔 50 秒，启动满 3 分钟、切换状态后等 20 秒，每状态测 3 次取中位数（括号内为 3 次原始值）
- **PR 与受测版本**：`#779`（`f3731d6c`）对比含 `#783` 的 `main`（`b3f39437`）

| 状态 | 改前 `f3731d6c`（#779） | 改后 `b3f39437`（含 #783） | 局限说明 |
| --- | --- | --- | --- |
| 办公室 | 8.8% | 3.24%（3.24 / 3.24 / 3.32） | — |
| 设置页「应用」 | 10.5% | 1.40%（1.38 / 1.40 / 1.40） | — |
| 窗口关闭 | 约 11.5%（仅参考） | 0.96%（3.46 / 0.96 / 0.96） | 改前窗口关闭口径仅参考；改后第 1 次 3.46% 照实保留 |

- **历史参照（未分状态）**：`#779` 之前的旧版 `466c4a38` 为 `22.3%`，当时未分状态，只能大致对比；同口径下的 `f3731d6c` 为 `9.4%`。

### Windows 托盘空闲 CPU（2026-12-25）

- **性质**：实测
- **平台**：Windows（锁屏状态）
- **单位**：单核百分比
- **测法**：`TotalProcessorTime` 差值除以实际采样间隔（秒）
- **PR 与受测版本**：`466c4a38` → `f3731d6c`（`#779`）→ `b3f39437`（含 `#783`）

| 状态 | 改前 | 改后 | 测法与局限 |
| --- | --- | --- | --- |
| 未最小化 | `466c4a38`：3.999% → `f3731d6c`：2.249% | `b3f39437`：1.306%（1.312 / 1.251 / 1.306） | 前两版各测 1 次、50 秒、办公室页；`b3f39437` 间隔约 65–70 秒且页面未能确认，只能大致对比 |
| 最小化 | `f3731d6c`：0.357%（0.405 / 0.356 / 0.357） | `b3f39437`：0.091%（2.712 / 0.071 / 0.091） | `b3f39437` 第 1 次 2.712% 为短暂后台任务，照实列出、不剔除 |

### #785 启动 `git` 多耗的进程（2026-12-25）

- **性质**：实测
- **平台**：macOS
- **PR 与受测版本**：`#785`（head `e066b42f` / merge `85d622fb`）

| 场景 | 状态与测法 | 改前 | 改后 | 局限 |
| --- | --- | --- | --- | --- |
| 单条代表性用例 | `isolated::tests::clean_isolated_directory_is_deleted_along_with_branch_ignored_files_and_registry`（`--test-threads=1`），运行前后进程号差值 | 700 个进程号 | 69 个进程号 | 仅反映本机测试环境 `PATH` 顺序（`git` 前有 10 个目录） |
| 托盘整套 Rust 测试 | 统计一整遍 `cargo test` 时间段内 macOS 系统日志中由测试程序发起、主要来自逐目录查找失败的新进程条数（`kernel` / `AppleSystemPolicy`，命令见下） | 约 24,600 | 99 | 两次运行的 `PATH` 与代码版本不同，不是严格对比；该日志不一定覆盖所有成功启动的进程，只适合看同一方法下的变化；修复后整套 `960 passed`、约 60 秒（合并前在 PR 最终 head `e066b42f` 上实测） |

整套测试系统日志统计命令（起止时间与测试程序名按当次运行替换）：

```bash
/usr/bin/log show --start '<开始时间>' --end '<结束时间>' --style compact \
  --predicate 'process == "kernel" AND sender == "AppleSystemPolicy" AND eventMessage CONTAINS "Unable to apply provenance sandbox" AND eventMessage CONTAINS "<托盘测试程序名>"' \
  | wc -l
```

### #786 Windows 结束进程树耗时（2026-12-25）

- **性质**：实测
- **平台**：Windows
- **PR 与受测版本**：`#786`（最终 head `36d39f21` / merge `b3f39437`）
- **测法**：同一 Windows 机器对比原外部 `taskkill /T /F` 与进程内 `kill_tree` 耗时（中位 / 最大）

| 状态 | 改前（`taskkill /T /F`） | 改后（进程内实现，`36d39f21`） | 局限 |
| --- | --- | --- | --- |
| 空闲（n=20） | 235.1 / 249.6 ms | 13.50 / 15.40 ms | 受测为单机样本，不含极端系统负载 |
| 8 路并行（n=16） | 370.9 / 395.4 ms | 28.42 / 43.39 ms | 同上 |

### #805 子代理回执真机实测（2026-12-26）

- **性质**：实测（与下方「2026-12-26 子代理回执字符数」模拟基准分开记录，不混比）
- **平台**：macOS
- **PR 与受测版本**：`#805`（`d2be85ed`）
- **状态与测法**：Claude 主管（Sonnet 5.6，medium）同时派 3 个子代理，每组 1 次；字符数为派发回执加结果，不含工具定义

| 任务 | 自带子代理（字符） | AgentNave（字符） | 自带子代理（耗时） | AgentNave（耗时） | 局限 |
| --- | ---: | ---: | ---: | ---: | --- |
| 短数字 | 9,576 | 2,307 | 19.4 s | 28.9 s | 样本仅 1 次，耗时差别不能下结论 |
| 报告 | 12,915 | 6,956 | 45.7 s | 54.8 s | 同上 |
| 长清单 | 14,410 | 6,894 | 37.8 s | 39.9 s | 同上 |

两边答案都对，AgentNave 没有再打开附件。宿主上限与分段验收详见[工具返回测量](wait-receipts.md)。

## 模拟基准记录

### 2026-12-26 子代理回执字符数

本地候选，未建 PR。macOS 27.2 arm64，Python 3.14.5。以 `403648f1` 时代的 Claude Sonnet 5.6 medium 主管实收记录为基线，用 `9bb0b2da`（Claude 上限 36,000 字节）的 `budget_wait` 离线回放，属模拟。每次派 3 人，每类 2 轮。以原启动回执为外层，从只读 SQLite（`mode=ro`、`query_only`）按消息号补齐冻结正文、耗时和任务名，按同一宿主重算整份回执，并去掉旧回执的附件、摘要字段。原记录计入补读报告的 Read 工具结果，排除工具查找、测试环境 Bash 和一次作废的账号拒绝。自带子代理计启动回执和完成通知。下表为每轮主管读到的平均字符数，非 token、费用或速度。正文和用户会话不入库。

| 任务 | 自带实收 | AGN 原实收 | AGN 改后模拟 | 改后 / 自带 |
|---|---:|---:|---:|---:|
| 只回数字 | 9,576 | 2,447 | 2,414.5 | 25.2% |
| 自由汇报 | 12,855 | 7,127 | 6,541.5 | 50.9% |
| 长清单 | 13,907 | 6,794 | 6,747.5 | 48.5% |

三类都低于 60%。自由汇报原先 6 份中另读 3 份，回放时全部内联。这批回执在上限 16,000 时已能一次装下，放宽后结果不变。任务本身的输出和启动参数固定，未模拟附言改变模型回答的影响，样本量不足以推断日常分布。宿主上限与实际分段验收见[工具返回测量](wait-receipts.md)。

放宽上限影响的是长回执。对本机会话库 3,279 份已结束任务正文只读估算（每份另加 700 字节固定字段，未计同批合并），单份仍需分段的比例如下。

| 整份上限（字节） | 需分段的份数 | 占比 |
|---:|---:|---:|
| 8,000 | 427 | 13.02% |
| 16,000 | 101 | 3.08% |
| 36,000 | 12 | 0.37% |

> 模拟基准仅覆盖单条 Rust 请求或扫描路径，不包含 WebView 渲染、IPC 序列化、系统安全检查及其他后台线程开销，**不得与上方实测记录混比**。

### #779 宿主配置请求耗时（2026-12-25）

- **性质**：模拟
- **平台**：macOS ARM64（`--release`）
- **PR 与受测版本**：`#779`（head `30c30e34` / merge `f3731d6c`）
- **测法**：`hosts::tests::idle_cpu::bench_idle_cpu_requests`（自造合成配置；单请求耗时取 20 次采样中位数，估算空闲 CPU 按 20 次平均值以「应用页 10s + 后台办公室 5s」口径推算）

| 指标 | 改前（519 KB + 368 KB） | 改后（447 KB + 316 KB） | 局限 |
| --- | --- | --- | --- |
| `GET /app/hosts` 中位耗时 | 233.2 ms | 4.05 ms | 前后合成配置体积不同，PR 中有按体积折算说明（~58x，折算约 ~50x） |
| `GET /app/orchestration` 中位耗时 | 233.6 ms | 3.20 ms | 同上（~73x，折算约 ~63x） |
| 模拟估算空闲 CPU | 4.68%（2808.1 ms/min） | 0.076%（45.5 ms/min） | **严重低估真机占用**：同版本 `f3731d6c` 真机实测为未分状态 9.4%、设置页「应用」10.5%（见「macOS 托盘空闲 CPU（2026-12-25）」），模拟未覆盖真实数据规模与其他热点 |

### #783 路由请求耗时与空闲扫描基准（2026-12-25）

- **性质**：模拟（真实规模夹具：2,424 views / 23.0 MB DB / 467 workspaces / 3,622 会话文件）
- **平台**：macOS ARM64（`--release`）
- **PR 与受测版本**：`#783`（PR 内部优化对比 `792305eb` → `46dd01c8`，merge `9e6a1be7`）

| 指标 | 测法与状态 | 改前（`792305eb`） | 改后（`46dd01c8`） | 局限 |
| --- | --- | --- | --- | --- |
| `GET /app/chats` | `profile_route_hit_breakdown`（20 次平均） | 6.56 ms | 3.34 ms | 仅为 PR 内部单次优化前后对比，非与 `main` 对比 |
| `GET /app/chats/<id>` | `profile_route_hit_breakdown`（20 次平均） | 5.78 ms | 3.41 ms | 同上 |
| 最终版模拟空闲 CPU | `benchmark_idle_data_scan_realistic`（5 轮中位数，开窗按聚焦态 1.5s 轮询，含 4 次/分 15s TTL 重扫） | — | 开窗 0.56%、隐藏 0.02% | 仍显著低于含 `#783` 的 `b3f39437` 真机实测（办公室 3.24%、窗口关闭 0.96%，见「macOS 托盘空闲 CPU（2026-12-25）」），不可代替真机验收 |

### 精简选位工具返回体积（2026-12-25）

- **性质**：模拟（合成假配置，不依赖用户真实配置）
- **平台**：macOS ARM64、Python 3.14
- **受测版本**：基线 `origin/main`（`2dadd72c`）对比 PR `#791`（`perf/slim-seat-catalog`）
- **测法与估法**：使用同一份接近真实规模的合成假配置（17 个岗位：通用探索 3 档、通用执行 3 档、3 个自定义专项各 3 档、1 个单档自定义专项、1 个生图岗位；3 个评审槽位；3 个会议席位各带备选；3 个 CLI 与 1 位专业员工），统计经 `without_empty_fields` + `compact_json` 序列化后的实际工具返回字符数；token 数为**经验估算**（ASCII 字符按 `4 字符/token`、非 ASCII 字符按 `1.5 字符/token` 折算后四舍五入）。

| 工具返回 | 改前 `2dadd72c`（字符 / 估算 token） | 改后（字符 / 估算 token） | 变化 | 局限 |
| --- | --- | --- | --- | --- |
| T3 `recommend_seat()` 完整岗位列表 | 7,722 / ~2,038 | 1,302 / ~373 | -83.1% 字符 / -81.7% token | 全部候选可用；存在整档不可用或未配置槽位时会附原因与恢复时间 |
| T3 `recommend_seat(tasks)`（3 项同附言写任务，每项 3 候选） | 2,798 / ~796 | 2,441 / ~652 | -12.8% 字符 / -18.1% token | 混合不同附言任务或含专业员工时每项保留各自 `brief_suffix`，收益主要来自对象格式 `target.options` |
| 非 T3 `list_members()` | 6,008 / ~1,624 | 3,345 / ~899 | -44.3% 字符 / -44.6% token | 仅测省略 `provider` 的总览；保留 `native=true` 与模型/档位、会议精简备选、不可用原因与替代 |

### ChatGPT 语音摘要模型列表缓存（2026-12-25）

- **性质**：模拟（本地 `127.0.0.1` 假 HTTP 服务器计数，非真实网络请求）
- **平台**：macOS ARM64（`cargo test --manifest-path apps/tray/Cargo.toml voice::summary::`）
- **受测版本**：基线 `2dadd72c` 对比 `04517440`
- **测法**：
  - **改前（`2dadd72c`）**：由基线源码路径核对得出——`summary::summarize_at` 在查摘要缓存前每次都会调用 `chatgpt::effort`，而 `chatgpt::effort` 每次无条件调用 `chatgpt::models` 发起 1 次 `GET /models`（基线未提供测试端点覆盖接缝，未对基线直接运行假服务器）。
  - **改后（`04517440`）**：运行 `voice::summary::tests::chatgpt_summary_reuses_cached_models_and_refresh_still_hits_network`——同一 ChatGPT 账号、同一模型在 5 分钟 TTL 内连续发起 2 次不同文本摘要（第二次前模拟 `access` token 轮换）+ 1 次命中摘要缓存的同文本重播，统计本地假服务器收到的 `GET /models` 与 `POST /responses` 请求次数（设置页主动刷新另计 1 次 `GET /models` 并更新缓存）。

| 场景（同一账号、同一模型，5 分钟内） | 改前（`2dadd72c`，源码路径核对） | 改后（`04517440`，假服务器实跑） | 局限 |
| --- | --- | --- | --- |
| 连续 2 次不同文本摘要 | `GET /models` 2 次 + `POST /responses` 2 次（共 4 次） | `GET /models` 1 次 + `POST /responses` 2 次（共 3 次） | 模拟假服务器仅验证请求次数变化，不反映真实网络延迟或端到端耗时 |
| 第 3 次同文本摘要（命中本地摘要缓存） | `GET /models` 1 次 + `POST /responses` 0 次（共 1 次） | `GET /models` 0 次 + `POST /responses` 0 次（共 0 次） | 同上；超过 5 分钟 TTL、换账号、换套餐或设置页主动刷新后会重新请求 1 次 `GET /models` |

### 非 T3 Codex 等待提示覆盖、回执体积与理论短查模拟（2026-12-26）

- **性质**：本地离线实测（入口/回执长度与覆盖，无真实模型调用）+ 理论算术模拟（125 秒单任务调用数）
- **平台**：macOS ARM64、Python 3.14.5
- **受测版本**：基线 `d2be85ed` 对比实现 `a1b068fb`
- **状态与测法**：`Host("codex", "env")`、`t3_mode="none"`、`orchestration.json` 为 `preset="split"`，在同条件下分别运行基线与实现代码统计 MCP `instructions`、普通与 MCP Tasks（`2026-07-28` + `io.modelcontextprotocol/tasks`）回执 `next` 的字符数、UTF-8 字节数与提示覆盖；另对改前缺失提示的路径按单任务固定等待 125 秒、无其他工作计算理论调用数对照。

| 路径（非 T3 Codex，`preset="split"`） | 改前 `d2be85ed`（字符 / 字节 / 提示覆盖） | 改后 `a1b068fb`（字符 / 字节 / 提示覆盖） | 变化 |
| --- | --- | --- | --- |
| MCP `instructions`（覆盖调用前 `start_agent(wait=true)`） | 402 / 416 / 无 | 731 / 745 / 含条件提示 | +329 字符，补齐调用前覆盖 |
| 普通派发 `next`（`start_agent(wait=false)`） | 304 / 304 / 旧提示（无条件/无禁短查） | 440 / 440 / 含条件提示 | +136 字符 |
| 普通续等 `next`（`wait(seq=1)` 未完） | 356 / 356 / 旧提示 + `seq=2` | 492 / 492 / 含条件提示 + `seq=2` | +136 字符 |
| 普通显式整批续等 `next`（`wait(ids=…, gather=true, seq=1)`） | 417 / 417 / 旧提示 + `seq=2` | 553 / 553 / 含条件提示 + `seq=2` | +136 字符 |
| MCP Tasks 派发 `next`（`start_agent(wait=false)`） | 217 / 217 / 无 | 546 / 546 / 含条件提示 | +329 字符，补齐遗漏 |
| MCP Tasks 续等 `next`（`wait(seq=1)` 未完） | 386 / 388 / 无（有 `seq=2`） | 657 / 659 / 含条件提示 + `seq=2` | +271 字符，补齐遗漏 |
| MCP Tasks 整批续等 `next`（`wait(gather=true, seq=1)`） | 521 / 523 / 无（有 `GATHER_NOTE` + `seq=2`） | 792 / 794 / 含条件提示 + `GATHER_NOTE` + `seq=2` | +271 字符（低于 `PAGE_RESERVE=1024` 字节） |
| MCP Tasks 显式整批续等 `next`（`wait(ids=…, gather=true, seq=1)`） | 439 / 441 / 无（有 `seq=2`） | 710 / 712 / 含条件提示 + `omit wait_seconds` + `seq=2` | +271 字符，补齐遗漏 |
| 常规发现预算（`instructions + start_agent.description + wait_guidance()`，上限 `< 2,000`） | 1,030 字符 | 1,495 字符 | +465 字符（余量 505 字符） |

- **理论短查调用数对比（模拟，仅适用于改前无提示路径）**：仅针对改前完全未收到 `yield_time_ms=300000` 提示的路径（调用前首次 `start_agent(wait=true)` 与 MCP Tasks 派发／等待回执）；改前普通派发与续等回执已含旧版 `yield_time_ms=300000` 提示（本次将其改为条件化并明示仅在确有其他工作时提前让出、禁止短查与重复开 AgentNave `wait`，不计入以下调用数降幅）。假设单任务固定等待 125 秒、主管无其他工作、宿主可用 `functions.exec`，并按约定模拟参数 `exec 30s + wait 10s` 计算（注：[ADR-0067](../adr/0067-wait-270s-window-and-host-background-limits.md) 记录的历史默认让出为 10 秒，若按 10 秒计算则改前为 `1 + ceil((125 - 10) / 10) = 13` 次）：
  - **改前无提示设定（模拟）**：`functions.exec(yield_time_ms=30000)` 30 秒让出后，按 `functions.wait(cell_id, yield_time_ms=10000)` 每 10 秒轮询，共 `1` 次 `exec` + `ceil((125 - 30) / 10) = 10` 次 `wait` = **11 次**调用。
  - **按新提示设定（模拟）**：向 `functions.exec` 传 `yield_time_ms=300000` 直接等待至 125 秒返回，共 `1` 次 `exec` + `0` 次 `wait` = **1 次**调用（理论减少 10 次 / -90.9%）。
- **局限**：上述调用数为纯理论算术模拟，前提是宿主提供 `functions.exec`、等待期间无其他工作且模型严格遵守提示；本次未执行真实 Codex CLI 或真实模型调用，**不得据此宣称已实测模型遵循率、真实轮询降幅或额度节省**。

### 批量派发启动耗时（2026-12-26）

- **性质**：模拟（临时数据目录与临时仓库；`agy` 换成假程序，`InvocationManager._execute` 换成空等，不启动真实 CLI、不调用模型）
- **平台**：macOS 27.2 ARM64（Apple M5）、Python 3.14.5、git 2.53.0
- **受测版本**：基线 `7aad5f56` 对比实现 `6eae7b6b`
- **测法**：进程内 MCP 客户端调用一次 `start_agent`，同批 3 个 `antigravity` 的 `sub_boss` 任务，计整次调用耗时。每个样本用新进程和新数据目录，两版本交替运行，各 7 次取中位数（括号内为最小–最大）。`ws=94/197` 指同一工作区已有 94 个会话、197 个任务；隔离场景的仓库有 1,200 个已跟踪文件，每个任务带 `isolation={}`、`access="write"`。每次运行后把全部会话的已存视图与重新生成的结果逐条比较，两版本均无差异。

| 场景（3 个任务一批） | 改前耗时 | 改后耗时 | `db.load` | 视图写入事务 | `private_conversations` | `git` 子进程 |
| --- | --- | --- | --- | --- | --- | --- |
| 只读，`ws=94/197` | 91.1 ms（83.2–113.6） | 31.7 ms（30.6–42.8） | 1,238 → 100 | 285 → 3 | 10 → 10 | 0 → 0 |
| 只读，`ws=185/274` | 141.6 ms（133.3–321.7） | 48.3 ms（43.1–75.5） | 2,421 → 191 | 558 → 3 | 10 → 10 | 0 → 0 |
| 写入加隔离，`ws=94/197` | 827.8 ms（739.2–1,867.6） | 607.0 ms（544.1–961.1） | 1,238 → 100 | 285 → 3 | 10 → 10 | 72 → 39 |

- **说明**：`private_conversations` 的调用次数不变，但同一次派发内只先查各会话的修订号，修订号未变的会话不再重读。
- **局限**：不含宿主封装、选位模型请求、真实 CLI 启动及并行任务的磁盘竞争；临时仓库没有未提交文件和大量既有工作树。隔离场景剩余耗时主要是 `git worktree add` 检出文件，仍按仓库锁串行。数字不能当作真机回执耗时。

### 方案 B：成功启动回执与连续 `wait` `next` 平衡瘦身（2026-12-26）

- **性质**：模拟（离线 fake CLI + 假决策模型，无真实模型调用）
- **平台**：macOS ARM64、Python 3.14.5
- **受测版本**：基线 `origin/main`（`7aad5f56`）对比本分支候选实现（提交前工作树同口径离线对比）
- **测法与状态**：同一离线脚本经 `Client(mcp)` + fake Claude CLI + 假决策模型，对 `without_empty_fields` + `compact_json` 序列化后的实际回执统计字符数与 UTF-8 字节数。
  - **场景 1（3 人批派 + 3 次连续 `wait`）**：3 个 `seat="auto"` 任务 `start_agent(wait=false)`，随后连续执行 2 次 `wait(wait_seconds=0, seq=1/2)` 与 1 次 `wait(wait_seconds=0, gather=true, seq=3)`，分别测 `Host("codex", "env")` 与开启 `tools.wait.background="always"` 的 `Host("antigravity", "env")`。
  - **场景 2（单次 `seat="auto"` + `seat_fallback`）**：`Host("codex", "env")`，3 候选自定义工位（第 1 候选用户冻结、第 2 候选 quota 冷却、第 3 候选成功启动），决策模型返回 16 位小数 `confidence=0.8333333333333334`，执行单次 `start_agent(wait=false)`。

| 场景与指标 | 改前 `7aad5f56`（字符 / 字节） | 改后（字符 / 字节） | 变化 |
| --- | ---: | ---: | ---: |
| 场景 1（Codex）：`start_agent(wait=false)` 3 人批派回执 | 3,533 / 3,674 | 2,031 / 2,088 | -42.5% 字符 / -43.2% 字节 |
| 场景 1（Codex）：3 次连续 `wait` 的 `next` 合计（`seq=1,2,3+gather`） | 1,611（492/492/627） | 977（317/317/343） | -39.4% 字符（首发 `next` 440 字符不变） |
| 场景 1（Codex）：整轮累计（`start_agent` + 3 次 `wait` 完整回执） | 7,301 / 7,568 | 5,165 / 5,348 | -29.3% 字符 / -29.3% 字节 |
| 场景 1（Antigravity 后台等待）：`start_agent(wait=false)` 3 人批派回执 | 3,324 / 3,467 | 1,834 / 1,905 | -44.8% 字符 / -45.1% 字节 |
| 场景 1（Antigravity 后台等待）：3 次连续 `wait` 的 `next` 合计 | 1,185（350/350/485） | 728（234/234/260） | -38.6% 字符（首发 `next` 224 字符不变） |
| 场景 1（Antigravity 后台等待）：整轮累计 | 6,666 / 6,941 | 4,717 / 4,914 | -29.2% 字符 / -29.2% 字节 |
| 场景 2（Codex，`seat="auto"` + 冻结/冷却 `seat_fallback`）：单次启动回执 | 2,266 / 2,333 | 1,461 / 1,500 | -35.5% 字符 / -35.7% 字节 |

- **场景 2 分项拆解（字符）**：`defaults_applied` `103 → 0`（无实质变更省略）、`recommendation` `368 → 101`（-72.6%，保留命中摘要与 2 位小数 `confidence`，省略未中标 `candidates` 与重复 `provider`）、`seat_fallback` `734 → 331`（-54.9%，保留 `position`、`skipped` 事实原因与 `ADR-0107` 防重派 `note`，完整保留含小数秒的时间戳）、`notice` `29 → 17`。
- **刻意保留的效率/防返工项**：不压缩子代理交付正文；MCP `instructions` 与首发 `next` 保持完整；连续 `wait` 短锚点保留 `prompt_pending`/`worker_ask_pending`/`review_needed`、`before ending your turn`、`seq` 递增、`gather=true` 短标记，以及非 T3 Codex 的 `yield_time_ms=300000 on functions.exec and functions.wait for a running cell_id, no short polls or duplicate waits` 与 Antigravity 的 `end your turn without re-dispatching`；独立 `recommend_seat`、`not_started`/`native_seat` 与 `list_members`/失败报错的完整解冻指引保持不变。
- **局限**：属离线合成配置与 fake CLI 模拟，仅度量回执序列化体积，未包含真实模型推理、真实子代理正文输出或真实宿主短查遵循率验证。

### `list_members` 默认总览精简与按需展开（2026-12-27）

- **性质**：模拟（离线合成假配置与假安装探测，不依赖本机真实配置或外部模型）
- **平台与环境**：macOS 27.2.1 ARM64、Python 3.14.5
- **受测版本**：基线 `c7c06345`（`c7c06345d5cabf24f87c8a482d144c85e5988f44`）对比实现 `4ded1637`（`4ded1637ccf9fdb5aae295dd80a5d0548414cca4`，[ADR-0174](../adr/0174-list-members-slim-overview-and-on-demand-expansion.md)）
- **测法与配置**：在同一临时数据目录、同一合成配置下（`Host("claude", "env")`、`EXCLUDED_PROVIDERS={"claude"}`、17 个工位：通用探索 3 档、通用执行 3 档、3 个自定义专项各 3 档、1 个单档自定义专项、1 个生图工位；3 个评审槽位；3 个带备选的会议席位；3 个已装 CLI 共 15 个登记模型；2 个具名/干净账号；1 位专业员工），通过进程内 MCP `Client(mcp)` 分别调用基线与新版，统计实际发布工具定义与 `without_empty_fields` + `compact_json` 回执文本的字符数、UTF-8 字节数与经验估算 token（ASCII 按 `4 字符/token`、非 ASCII 按 `1.5 字符/token` 四舍五入）。

| 测量项 | 改前 `c7c06345`（字符 / 字节 / 估算 token） | 改后 `4ded1637`（字符 / 字节 / 估算 token） | 变化 |
| --- | ---: | ---: | ---: |
| 默认 `list_members()` 总览回执 | 3,290 / 3,590 / ~885 | 2,233 / 2,525 / ~619 | -32.1% 字符 / -29.7% 字节 |
| `list_members` 发布工具定义总计（名称+说明+Schema+注解） | 1,202 / 1,202 / ~300 | 888 / 888 / ~222 | -26.1% 字节 |
| └ 工具说明 `description` | 728 / 728 / ~182 | 336 / 336 / ~84 | -53.8% 字节 |
| └ 参数 `inputSchema`（新增 `seat` 与 `provider="all"`） | 273 / 273 / ~68 | 355 / 355 / ~89 | +30.0% 字节 |
| 单平台 `list_members(provider="codex")`（非宿主平台） | 1,916 / 1,966 / ~489 | 1,247 / 1,251 / ~313 | -34.9% 字符 / -36.4% 字节 |
| 单平台 `list_members(provider="claude")`（宿主 CLI 含具名账号 `work`） | 1,605 / 1,617 / ~404 | 1,745 / 1,749 / ~437 | +8.7% 字符 / +8.2% 字节 |
| 按工位展开 `list_members(seat="explorer-medium")`（新增） | — | 348 / 356 / ~89 | 按需展开（2 候选） |
| 按工位展开 `list_members(seat="review-main")`（新增） | — | 319 / 319 / ~80 | 按需展开（2 候选） |
| 全平台合并 `list_members(provider="all")`（新增） | — | 4,703 / 4,711 / ~1,177 | 一次返回 8 家 CLI 合并详情 |

- **说明与局限**：
  - `provider="claude"` 略增 140 字符是因为基线在编排开启时清空了内部 `task` 行、漏报了具名账号 `work` 的任务可用性；新版如实保留了默认账号（仅讨论）与 `work` 账号（任务+讨论）的差异并在 `accounts` 上标出差异 `modes`，同时仍去掉了重复的 `provider`、`host`、`bots` 与合成 `*` 行。
  - 上述为离线合成配置模拟（未含真实模型推理或真实多宿主端到端会话 token 计费），不可直接等同于线上真实会话总开销；存在大段不可用原因、冻结提示或更多自定义卡片时体积会相应增加。
