# 决策模型选位

蜂群主管按[蜂群分工](collab.md)派组长，不套用下文的主管自做兜底；`picker=decision` 时可对组长项（`swarm_role="sub_boss"`）传 `seat="auto"`，服务排除 `easy` 并在 `medium`、`hard` 与无档工位间按任务复杂度选位（不含专业员工与生图）。

`picker=decision` 时，服务把派发内容交给外部决策模型，在同一次判断中按方向与难度匹配全部已启用工位，并在编排开启「主动使用专业员工」且已配置员工时一并匹配专业员工（发现阶段仅提供员工 `id`、名称与职责，不传私有日志或项目材料；关闭该开关或未配置员工时，仅在用户点名 `bot` 时调用专业员工）。主管写简报、声明本次任务的读写权限 `access`、验收结果；选哪个方向、难度或专业员工交给服务，派发前不用先查 `list_members`。命中专业员工时，`start_agent` 直接进入与 `start_bot` 共用的专业执行路径，不再返回让主管重派；员工只用自己的固定工位，还没设好的也会参与匹配，命中后报告阻塞。拆成几项、能否并行写入、何时开会仍按规则块；会议席位和评审槽位的候选由配置决定。评审按 `agn-review` 读取目录回执的 `review_settings`。`auto_depth` 决定是否由决策模型定深，`prefer_different_family` 决定是否优先跨系列，两个开关独立于普通工位选法。

## 派发

| 情况 | 调用 |
| --- | --- |
| 一项任务 | `start_agent` 的单个 `tasks` 项填 `seat="auto"`，`access` 按是否改文件填；`role` 按[简报](briefs.md)填写，不传 `provider` 和模型；命中专业员工时直接启动 |
| 点名专业员工 | 直接调 `start_bot`，或在 `start_agent` 项内传 `bot`（不传 `seat`，员工只用自己的固定工位）；点名不增权，找不到或重名报告 |
| 几项互不依赖的任务（如一项调查拆成几份） | `start_agent` 的 `tasks` 传多项，每项各写 `role`、`access` 和 `prompt`，省略 `seat`；服务用一次决策请求为这些项选工位或专业员工并同时启动，点名工位、员工或 CLI 的项照单项规则启动 |
| 先调查、之后可能在同一线程转入实现 | `start_agent` 的单个 `tasks` 项填 `seat="auto"`、`access="read"`、带 `isolation`；简报只写调查这一步。服务按任务方向与难度从非生图工位中选位，任务仍按只读记录，回执 `recommendation.note` 说明原因；后续按主文件「先计划／调查后实现」 |
| 接着同一线程干活 | 传 `session_id`，不传 `seat`，沿用原工位 |
| 想先看选谁再定 | `recommend_seat`，`task` 直接传打算派发的 prompt，只返回选择、不启动；普通项按返回的 `seat` 派发，命中员工时把返回的 `bot` 交给 `start_bot`（开启同档候选随机选时，`native`、`model`、`effort` 只是按首个可用顺位的预测，以启动回执为准） |
| 生成图片 | `seat="auto"`、`access="write"`，决策模型按各生图卡的名称与职责挑一张；要自己挑时查 `list_members.orchestration.image_generation`（按 ID 列出全部生图卡），点名该卡 ID 并写清画风与产物路径。没有生图工位时报告缺项 |

可写项的自动隔离见[派发参数](dispatch.md)；所有启用方向（通用探索、通用执行与全部自定义专项）均按任务职责参与选位，`access` 控制本次执行权限，不按静态读写标签筛掉自定义专项（生图卡仅在 `access="write"` 且非分阶段时参与）。只读任务成功且完全无改动时服务自动释放，见[多任务编排](workflows.md)；保留下来的目录由主管验收合入后用 `isolated_dirs` 释放。

## 简报就是决策依据

决策模型读到的是 prompt 原文，超过 4000 字时只有开头 3000 字和结尾 1000 字。所以「目标」放在最前面，写清交付什么、哪些已定、哪些要它判断、主要靠读代码、上网查还是改文件；密钥和个人信息不写进 prompt。有 `forward` 时还会发送转发交付头。

## 读回执

成功启动回执的 `recommendation` 给出命中的 `seat`（或 `bot`）、`role`、`difficulty`、`confidence`（独立 `recommend_seat` 与未启动回执另含前几名 `candidates`）。选择是数据，主管照常对结果负责：

- **正常相近候选不轻易改派**：`confidence` 偏低时，若选中方向本身合理，不单独因此触发核对、查 `list_members` 或 `cancel`，照常等待，失败再升级；某专项缺目标难度档时服务选该专项最近档也不算选错，与顺位耗尽时的同难度回退分开处理。
- **两类明显错配先查再改派**：仅在（1）明显跨方向不对题，或（2）跨两档难度明显错配（如步骤已写明的机械小改选了 `hard`，或开放架构／未知根因的复杂任务选了 `easy`）时，先查 `list_members.orchestration` 的启用分组和 `custom_seats`，确认存在可用的更合适工位（优先选能完成任务的最低难度档）后，再 `cancel`（已启动时），按 `role`、`description`、`difficulty` 直接指定 `seat` 重派，并在回报里说明改选理由；若目标专项缺档或更合适档位不可用，则不 `cancel`。
- `seat_fallback`：按回执 `note` 均属于用户设置，不改派（生图工位始终按顺位；分组与自建工位开启随机选且传 `session_id` 续接同一工位时，若原模型仍在候选中则沿用原候选）。

## 没启动时

多项派发的 `results` 按原顺序逐项返回，`status` 为 `not_started` 的项按 `error.code` 处理，其余项照常等待。

| `code` | 处理 |
| --- | --- |
| `native_seat` | 选中的是宿主同类工位：按回执 `native_dispatch` 与 `message` 交给宿主自带子代理 |
| `no_candidates` | 没有能派的工位（工位有任一顺位可用即算可派，全部顺位都不可用才排除）：主管自己完成，或说明缺少能力 |
| `start_failed` | 这一项启动失败（如技能引用缺失、工位账号已删除或自动隔离建不成）：按报错原因修正或报告，不回落普通工位 |
| 其余（`no_key`、`network`、`rate_limited`、`auth`、`rejected`、`bad_response`、`config_error`、员工阻塞） | 决策失败或命中员工但它缺固定工位、环境或技能时，绝不冒充无匹配回落普通路径；决策接口报错时查 `list_members` 由主管显式指定 `seat` 或 `start_bot`，并把错误转告用户一次 |
