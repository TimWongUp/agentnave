# ADR-0150：记录每次选位并在「打分」页可视化；候选按托盘查到的额度过滤

- 状态：已接受
- 日期：2026-12-10
- 修订 [ADR-0145](0145-tray-subscription-quota.md)：「不做」里的「不按额度高低调整派发或冷却」改为：托盘把查到的额度写成数据根 `quota.json`，服务选位时把已用满、尚未重置的账号当作不可用。高低额度仍不影响排序，只有用满才挡。查询节奏不变（页面或菜单面板打开时查，不加后台轮询）。
- 修订 [ADR-0087](0087-decision-model-recommends-seats.md)、[ADR-0089](0089-seat-fallback-order.md)、[ADR-0090](0090-quota-group-cooldown-and-host-cli-choice.md)：候选可用性除冷却、账号并发上限外，再看 `quota.json`。
- 修订 [ADR-0121](0121-t3-code-orchestration.md)：T3 模式下候选先按 T3 缓存判断，T3 缓存说可用或不知道时，再按 `quota.json` 判断；T3 实例只在能确定对应哪个 AgentNave 账号时才查。
- 修订 [ADR-0149](0149-generic-decision-scorer.md) §6、[ADR-0144](0144-bots-on-clean-accounts.md)：「打分」页新增「选位」视图，只读数据根 `seat-picks/`。
- 修订 [ADR-0046](0046-service-history-retention.md)：`seat-picks/` 自动清理，固定只留最近 7 天，不跟历史保留天数。
- 2026-12-10 自身修订（用户的决定）：选位记录原定按历史保留天数清理，保留天数为「永久」时会一直增长；改为固定只留最近 7 天。打分结果 `scores/` 仍按 App 里的历史保留天数清理。
- 修订 [架构文档](../context/architecture.md)「用户仓库与数据根跨进程合同」：新增托盘写、服务读的 `quota.json`，以及服务写、托盘读的 `seat-picks/`。`restart_safe` 合同不变：两者都是磁盘文件，不新增进程内易失状态。

## 背景

用户想看每次选位是怎么挑出来的，参照 magpie（MIT）的路由视图：来源 → 中枢 → 各候选账号与额度，加上「最近一次是怎么走的」逐步列表和计数。AgentNave 现在只把选位结果回给调用的 boss，不留记录。

同时有 [#623](https://github.com/TimWongUp/agentnave/issues/623)：T3 模式只看 T3 缓存里的额度。Codex 经 magpie 接入时 T3 报「不支持」，服务就当它可用，选中一个额度早已用完的账号。托盘用量页其实查得到这个账号已用满、何时重置，但服务不读。

用户的决定：选位视图放进「打分」页（选位本身就是决策模型给候选打分），#623 一起做。

## 决定

### 1. 托盘写额度快照 `quota.json`

- 托盘每查到一个账号的额度（成功或失败），把全部账号的最新结果整份原子替换写入数据根 `quota.json`。只在查询返回时写，没有查询就不写。
- 结构：

  ```json
  {"version": 1, "accounts": [
    {"provider": "codex", "account": null, "checked_at": 1765340000000,
     "groups": [{"name": "…", "windows": [
       {"minutes": 10080, "model": null, "used_percent": 100, "resets_at": 1765500000000}]}]}
  ]}
  ```

  `account` 为 `null` 表示默认账号，否则是 [ADR-0108](0108-multi-account-isolation.md) 的账号 id。时间都是毫秒。查询失败的账号不写进 `accounts`（失败不等于用满）。
- 服务只读这个文件，读不到、版本不对或字段坏掉都按「没有快照」处理，行为与改动前相同。没有托盘的 Linux 因此不变。

### 2. 用满才挡，重置即放

- 一个候选（CLI、账号、模型）在快照里有一个窗口满足下面三条，就不可用：已用 ≥ 100；有 `resets_at` 且晚于现在；这个窗口管得到该模型。
- 「管得到」：带 `model` 的窗口只管那个模型；不带的管该账号全部模型，只有 Antigravity 例外：额度组按模型家族分（Gemini 一组，其余一组），认不出家族就不挡。规则与 `t3_quota` 对 T3 缓存的判断保持一致。
- 没有重置时间、认不出、对不上账号的，一律当可用：宁可让派发撞一次额度，也不误挡。
- 解除：时间过了 `resets_at` 自动放行；用户在用量页刷新，新快照没满就放行；用户让 boss 调 `clear_provider_cooldown` 时，服务在健康文件里记下清除时间，此后忽略该账号在这之前查到的快照（与清冷却同样按 CLI、账号、可选模型）。
- 不可用的候选在回执里写清原因和恢复时间，例如「额度用尽（每周），12-12 07:01 恢复」。

### 3. T3 实例怎么对上账号

- 驱动对应 CLI：`codex` → Codex，`claudeAgent` → Claude，`antigravity` → Antigravity；其他驱动不查快照。
- 实例 id 等于驱动名（默认实例）对应该 CLI 的默认账号。自定义实例只在它配置的主目录与某个具名账号的目录是同一个目录时，才对应那个账号；否则不查快照。
- T3 缓存已判不可用的，以 T3 为准；T3 缓存说可用或不知道时才看快照。

### 4. 每次选位留一条记录 `seat-picks/`

- 服务在每次选位后，向数据根 `seat-picks/<本地日期>.jsonl` 追加一行。范围：非 T3 模式的 `recommend_seat`、T3 模式 `recommend_seat` 的每一项任务、`start_agent` 自动选位。写失败只记日志，不影响选位结果。
- 一行的结构：

  ```json
  {"version": 1, "id": "…", "at": 1765340000000, "host": "claude", "mode": "agn|t3",
   "access": "read|write", "task": "回执里的同一份任务摘要",
   "decider": {"source": "gemini", "model": "…"},
   "outcome": "picked|unavailable|failed", "error": null,
   "picked": "seat id",
   "seats": [{"id": "…", "name": "…", "probability": 0.82,
     "candidates": [{"provider": "codex", "instance": null, "model": "…", "effort": "high",
       "account": null, "status": "skipped|first|backup",
       "reason": "额度用尽（每周）", "resets_at": 1765500000000, "by": "quota|cooldown|limit|t3"}]}]}
  ```

  - 只有一个可用工位、没调决策模型时，`decider` 为 `null`，`probability` 为 `null`。
  - `failed` 时 `error` 是决策调用的原始错误码和原文；`unavailable` 时 `seats` 写出每个工位为什么没有可用候选。
  - `first` 是这次实际排第一、boss 会先派的候选；`backup` 是可用的后备；`skipped` 是被挡下的，`by` 说明挡它的是额度快照、冷却、账号并发上限还是 T3 缓存。
- 记录只含任务摘要，不存完整提示词、密钥或登录信息。只留最近 7 天，按日文件整个删除，不跟历史保留天数。

### 5. 「打分」页的「选位」视图

- 「打分」页顶部加「打分 ｜ 选位」切换，默认停在上次看的那个。选位视图只读 `seat-picks/`，不发起任何调用。
- 布局参考 magpie 路由视图（MIT，保留署名）：
  - 左边按时间倒序列出选位记录：时间、任务摘要、选中的工位、结果图标。
  - 右边是选中那条的走向图：boss → 决策模型 → 各工位卡片（概率条），卡片里按顺位列候选，被挡的灰掉并写原因与恢复时间。
  - 图下是「这一次是怎么挑的」逐步列表：● 选中，○ 跳过并写原因，✕ 失败并写原始错误。
  - 计数（最近 7 天）：选位次数、改道（选中工位的第一顺位被挡）、失败。
- 新记录写入后页面自动出现，沿用打分页现有的刷新方式。

## 取舍

- **快照文件而不是读用量库**：`usage.db` 只存每周窗口，不含 5 小时和按模型的窗口；Python 只读打开缺 `-wal` 的库会失败。单独一份 JSON 由托盘单写、服务单读，边界最清楚。
- **不加后台轮询**：每次查询都要起 CLI 进程（ADR-0145 的理由仍在）。用满的窗口要等到重置才恢复，快照晚一点也不会误挡；没打开过托盘时服务还有原来的撞额度冷却兜底。
- **记录写 JSONL 而不是数据库**：选位是只追加、按天清理的流水，和 `scores/` 一样用文件，托盘只读，不需要跨进程锁。
