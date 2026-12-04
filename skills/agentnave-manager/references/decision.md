# 决策模型档

用户选了「决策模型」档时，工位是用户自建的目录，由服务把派发内容交给外部决策模型来选。boss 写简报、声明读写类型、验收结果；选哪个工位、用哪个模型交给服务，派发前不用先查 `list_members`。拆成几项、能否并行写入、何时开会仍按规则块；开会席位和评审工位不走决策模型，按主文件。

## 派发

| 情况 | 调用 |
| --- | --- |
| 一项任务 | `start_agent` 的单个 `tasks` 项填 `seat="auto"`，`access` 按是否改文件填；`role` 写具体职责，不传 `provider` 和模型 |
| 几项互不依赖的任务（如一项调查拆成几份） | `start_agent` 的 `tasks` 传多项，每项各写 `access` 和 `prompt`，省略 `seat`；服务用一次决策请求为各项选工位并同时启动 |
| 先调查、之后可能在同一线程转入实现 | `start_agent` 的单个 `tasks` 项填 `seat="auto"`、`access="read"`、带 `isolation`；简报只写调查这一步。服务在执行类（可写）工位里选，任务仍按只读记录，回执 `recommendation.note` 说明原因；后续按主文件「先计划／调查后实现」 |
| 接着同一线程干活 | 传 `session_id`，不传 `seat`，沿用原工位 |
| 想先看选谁再定 | `recommend_seat`，`task` 直接传打算派发的 prompt；再按返回的 `seat` 派发（开启同档候选随机选时，`native`、`model`、`effort` 只是按首个可用顺位的预测，以 `start_agent` 回执为准） |
| 生成图片 | 先查 `list_members`，目录里有 `kind` 为 `image` 的工位才派：`seat="auto"`、`access="write"`，简报开头写明要生成图片和画风，写清产物路径；没有生图工位时告诉用户缺这个工位 |

`start_agent` 的 `tasks` 有两个及以上可写项时，服务自动给每个可写项建隔离目录（显式传了 `isolation` 的以它为准）；声明 `access="read"` 且带 `isolation` 的项在执行类工位里选，不带 `isolation` 的只读项在只读工位里选。只读任务成功且完全无改动时服务自动释放，见[多任务编排](workflows.md)；保留下来的目录由 boss 验收合入后用 `isolated_dirs` 释放。

## 简报就是决策依据

决策模型读到的是 prompt 原文，超过 4000 字时只有开头 3000 字和结尾 1000 字。所以「目标」放在最前面，写清交付什么、哪些已定、哪些要它判断、主要靠读代码、上网查还是改文件；密钥和个人信息不写进 prompt。`forward` 带上的内容不会发给决策模型。

## 读回执

回执的 `recommendation` 给出选中的 `seat`、`role`、`difficulty`、`confidence` 和前几名 `candidates`（各带 `difficulty`）。选择是数据，boss 照常对结果负责：

- **同专业相邻档分流不改派**：`confidence` 偏低或前两名概率接近，但前两名都在同一专业相邻难度档（如 `easy`/`medium`）时，属于正常概率分流，不单独因此触发核对、查 `list_members` 或 `cancel`，照常等待，失败再升级；某专业缺档时服务选同专业最接近的一档也不算选错，不按固定档「兜底不跨难度」改派。
- **两类明显错配先查再改派**：仅在（1）明显跨专业不对题（或前两名分属不同专业且概率接近、核对后确认不对题），或（2）跨两档难度明显错配（如步骤已写明的机械小改选了 `hard`，或开放架构／未知根因的复杂任务选了 `easy`）时，先查 `list_members` 的 `custom_seats`，确认存在可用的更合适工位（优先选能完成任务的最低难度档）后，再 `cancel`（已启动时），按 `role`、`description`、`difficulty`、`access` 直接指定 `seat` 重派，并在回报里说明改选理由；若目标专业缺档或更合适档位不可用，则不 `cancel`。
- `seat_fallback`：按回执 `note` 均属于用户设置，不改派（生图工位始终按顺位；自定义任务工位开启随机选且传 `session_id` 续接同一工位时，若原模型仍在候选中则沿用原候选）。

## 没启动时

报错即任务没有启动，同一请求不重发。多项派发的 `results` 按原顺序逐项返回，`status` 为 `not_started` 的项按它自己的 `error.code` 处理，其余项照常等待。

| `code` | 处理 |
| --- | --- |
| `native_seat` | 选中的是宿主同类工位：按回执里给出的模型和推理档交给宿主自带子代理 |
| `no_candidates` | 没有能派的工位（自定义工位有任一顺位可用即算可派，全部顺位都不可用才排除）：boss 自己完成，或说明缺少能力 |
| `start_failed` | 这一项启动失败（如自动隔离建不成）：按报错原因修正后单独重派 |
| 其余（`no_key`、`network`、`rate_limited`、`auth`、`rejected`、`bad_response`、`config_error`） | 查 `list_members`，从 `custom_seats` 里直接指定 `seat` 派发，并把错误转告用户一次 |
