# 会话与审核

开会议室、审核、补跑席位，或回读保存的会话时读本文。

## 保存与查看

AgentNave 把私聊任务和会议室都保存到数据目录（默认 `~/.agentnave/`，由服务启动环境 `AGENTNAVE_DATA_DIR` 指定），只保存任务元信息、原生会话绑定、条目和最终回复，不保存思考或原始工具事件。记录跨重启保留，进程和句柄不恢复；中断后由 boss 检查再决定，不自动重试。

- `start_agent` 的 `title` 是新任务会话名，在第一次派发时给出，最多 48 列（中文算 2 列）；本聊天的第一个会话标题同时是工作区名，见 SKILL 主文件；之后改名由用户在 App 办公室里右键进行，boss 不改。`conversation_id` 把新线程归入已有任务会话；续用原生 `session_id` 会归入对应会话。同一原生会话不可同时执行两个任务。
- `list` 默认只列本聊天工作区的会话，按最近活动排序（`kind`、`limit` 过滤，默认 10 个、最多 50 个，`offset` 翻页，`total` 是总数），另附本 boss 运行中的调用和最后启动的 10 条已结束调用；`scope=all` 改为按工作区列出本机工作区（`limit` 计工作区数），每个附名称、`mine`、会话数和最近一个会话，用来找其他聊天的历史；再传 `workspace_id` 按同样格式分批列出该工作区的会话；`writable=false` 表示其他服务占用：可读不可写，回到占用它的宿主继续或等会话空闲，不另开会话拆散历史。
- `read_conversation` 默认返回会话信息和最终消息：任务、已公开回答、缺席、转发、主持人发言和待审回答（`pending_answer`）；`include_private=true` 另含各席私密指令（`instruction`）和不公开的回答（`private_answer`）；`since_round` 只取某轮之后；`limit` 只取最近若干条，略去的条数在 `omitted`。私聊会话返回每个任务的 prompt、最终回复和原生 `session_id`。结果只给 boss。
- `read_conversation(mode="index")` 找交付头和目录，`mode="artifacts"` 核对 Git 事实、作者声明和文件存在性。按 `refs` 一次读取所需正文，例如 `conv:e:2#s3@sha8` 或 `conv:t:task#L10-20`。版本不符时重读目录。需要定位时用 `query` 搜索字面文本，可加 `regex=true` 或 `file_filter`。结构化模式（`mode="index"`/`artifacts`、`refs`、搜索）和 `scope="workspace"` 按工作区校验权限，非自动注入宿主需传 `manager_session_id`；`scope="workspace"` 搜本工作区和直接认领来源且可省略会话 ID。用 `cursor` 续读时沿用原调用的 `manager_session_id`。目录、引用、账本与搜索只使用公开来源。
- 回读时间线可用 `since_round`、`limit` 和 `max_chars_per_item` 控制范围。
- 会话不需要结束，boss 也不删除会话；清理由用户在 App 中进行。

## 开会议室

`run_round(title, cwd, prompt, manager_session_id, members?, seats?, order?, review?, isolated?)` 一次新建会议室并启动第 1 轮，返回的 `group_id` 也是会话 ID；只准备会议室时传 `members`、省略 `prompt` 和 `seats`。省略 `members` 和 `seats` 时服务按 App 的开会席位和备选开会、全体答第 1 轮，席位 id 按 App 席位主选 CLI 依次命名（codex、claude、claude-2…），用了备选也不变，续会和 `instructions` 按这些 id 写；App 未配席位或有空位时被拒。之后用 `run_round(group_id, seats, order, prompt, manager_session_id)` 继续，重启后仍可用同一 ID，各席续接自己的原生会话；只能继续本聊天 `manager_session_id` 建的会议室，无归属的旧会议室只读，需新建。

- **席位**：每席沿用原生权限和工具、各自 `cwd` 与显式 `provider_options`；席位只共享已提交条目，私密指令只给对应席位。席位参数只能在新建会议时给，可选传有序备选 `fallbacks`（每项 `provider` 与可选 `account`，最多 3 项，开会创建且未显式指定 `model` 时由服务按顺序挑第一个可用候选，实际改用备选时回执附 `seat_fallback`）。并联写代码的席位各用 boss 事先准备好的独立 worktree（席位不能用 `isolation` 新建）。
- **轮次**：同组同时一轮；`run_round` 保持默认 `wait=false`，先返回 `round_id`，再按回执 `next` 收结果；不自动重试，不设每席截止时间。串联轮只占一个运行名额，但到最后一席启动前（包括等待审核时）一直占着。会议室可跨服务重启继续，运行中的进程和句柄不恢复。
- **委员会**：两轮 `parallel`，先各自给根因与方案，再看过上一轮公开的答案后补充或修正；boss 汇报结论、共识、保留的异议及如何收敛。用户要求最终收束时再加一轮 `serial`，后发言者在前者基础上回应、收束。
- **boss 主动开会**（全局规则的档位允许时）：成员和人数都没指定、且 App 席位配齐时省略 `members` 和 `seats`；人数另有指定或席位未配齐时传完整 `members`，保留适用的已配席位与备选（从 `list_members` 的 `meeting` 取），其余由 boss 从会议默认组员里选，App 未配时默认 3 席，不要求不同 CLI 或不同模型。不传 `model` 和 `effort`，派发后核对 `defaults_applied` 与 `seat_fallback`。两轮 `parallel` 后由 boss 综合，仍有实质分歧就在总结里列出分歧和各方理由交用户决定，不另加轮次，也不另派模型裁决。用户点名的人数、成员、轮数优先。
- **主持人**：`run_round(group_id, prompt, manager_session_id)` 不带 `seats` 时，在轮次之间发一条公开发言，不启动组员，也不增加轮次，所有席位下一轮作为数据收到。主持发言可加 `checkpoint=true`。新开或重置的席位从最近的检查点接收增量。在 `instructions` 里单独交付私密信息。
- **会议总结**：收齐本场轮次终态并处理完审核后，boss 综合各轮写总结，汇报结论、共识与保留的异议；席位列出的待决定项写进总结，随总结交给用户，需要席位补做时下一轮点名。把准备发给用户的总结正文原样写入同一会议：`run_round(group_id, prompt="会议总结\n\n" + 总结正文, manager_session_id=...)`，省略 `seats`。收到保存成功的 `message_id` 后，把同一份总结回复用户；写入失败时如实说明总结未保存到会议。

## 讨论范围与回复

- 日常讨论保留 CLI 原生环境，用 prompt 约定范围；不因“讨论”“各自答”或“只看给定材料”自动启用 `isolated`。
- 派发时写清：允许查证时只读核验，要求只看给定材料时仅据此作答；只讨论和核验，不改文件、发送或部署；查证附出处，推测标注，声称执行成功时核对实际产物。
- 服务不禁用席位的工具，也不替 boss 往会议 prompt 里加约束；席位不得做的事（改文件、执行命令、联网、读目录外内容等）由 boss 写进 prompt。用户要求服务准备独立席位目录时才用 `isolated=true`。
- **隔离**（`isolated=true`）：每席使用服务准备的独立空目录，调用方 `cwd` 被忽略；席位选项只能指定 `model`、`effort`（Pi、DeepSeek 另可 `provider`），App 权限档位与默认值照常套用，工具不受限，prompt 要写明席位不得做什么。会议室（隔离与否）都可加入宿主被排除的 CLI；排除项只约束 `start_agent`。需要读代码或改文件的协作不要隔离。
- 席位给结论、理由和分歧，不复述题目和他人观点。要席位查证、读代码或跑检查的轮次，要求说明出处、未验证范围与待决定事项；只是交换看法的讨论照常作答即可。字数上限只在席位多、boss 上下文紧张或只要一句判断时作为参考给出，多席时写明是每席的上限。

## 等待、审核与补跑

- **等待**：普通会议中，单席成功不单独唤醒等待，未就绪快照也不交付该席完整答案；每席全文每轮只给一次，再看用 `read_conversation`。收到 `delivered=head` 或 `index` 时先看概要和省略清单，按目录引用复取，或对待审席位用 `wait(detail="full", max_output_chars=…)` 取完整答复。若有 `cursor`，在同一服务继续读取固定快照。 `capture_incomplete=true` 表示原始捕获触及上限。`prompt_pending` 对席位同样适用，按主文件的代答边界处理。
- **审核**（`review=true`）：成功回答先待审，`wait` 以 `reason=review_needed` 提前返回，席位状态为 `pending_review`；不先裁决，继续 `wait` 会立即返回。读取正文后用 `decide_answers(round_id, {seat_id: "publish"|"private"})` 决定；并联轮全部决定后一次提交，串联轮决定后才轮到下一席。`private` 的回答只在 boss 与该席之间：其他席位看不到，原文保留，App 显示为该席对 boss 的未公开回复；该席下一轮会被告知它的回答没有公开。有待审回答时不能开新轮次或发主持人发言；`cancel` 或服务退出时未决回答按不公开处理。只能公开或不公开原文，不改写答案；需要重答就不公开后再开一轮。
- **席位失败**：`seat_lost` 表示某席已失败或受阻而其他席仍在跑，只给状态和错误、不交付答案，按 `error` 决定补跑或继续等。席位刚收到 `execution_blocked` 时不急着取消，等下一次结果看是否转为 `seat_lost`。`progress_stalled` 表示该席连续 6 分钟没有实质进展、仍在跑，先 `wait(wait_seconds=0)` 看公开进度，疑似卡死再取消该席并补跑。`background_tasks_pending` 表示该席已写出回答、只剩本轮后台任务，取消该轮时已写出的回答照常提交。不要另开私聊顶替，私聊线程接不回席位。
- **补跑失败席位**：并联轮还在跑时，等 `seat_lost` 或看到席位 `failed`、`blocked`；若是席位参数配错（如模型名写错），`retry_seats` 沿用该席位建会时的参数会再失败一次，这种情况要新开会议；其余情况排除原因后调用 `run_round(group_id, retry_seats=[席位], manager_session_id=...)`。它沿用本轮的输入和私密指令，仍看不到其他席位本轮的答案，答案记入本轮，线程绑定在该席位上。全员结束后这一轮就不能补跑，也不能用于串联轮：参数无误时在新一轮点名该席，它以新线程从最近的主持检查点补读已提交条目；要保持独立时用私密指令说明。
- **取消与插话**：可单独 `cancel` 某席的 `invocation_id`，该席本轮记缺席，串联轮继续。被取消的席位不能续接原线程，也不能用 `retry_seats`（它只补跑仍在运行的并联轮里失败或受阻的席位，被取消的会被拒绝）；要引导它，就在下一轮点名该席，把引导写进它的私密指令。

回执保持简短：主持人发言返回条目的 `message_id`，审核返回已保存决定、剩余待审、实际提交的席位和轮次 `status`，失败时另含 `error`。`status=finished` 已完成提交，可直接开始下一轮；`running` 或 `review` 时按回执 `next` 指示的等待方式继续收结果。

## 边界

席位按提示用普通文件工具打开受管附件的 `INDEX.md`，按折叠条目的引用读取章节。附件只包含该席本次收到的已提交条目。附件不可用时，boss 可补发所需章节。`read_conversation` 结果、待审或不公开的回答、其他席位的私密指令和原生 ID 不交给参会 CLI。工具限制和独立目录不清除旧会话历史，也不统一禁止原生规则或上下文文件加载，不等于操作系统沙箱。
