# 无头 Linux 宿主接入指引（v1.23.0，bot 作主管）

[English](linux-headless.md) | **中文**

> 草稿。适用对象：跑在无图形界面 Linux 上的 bot（例如 Grok Bot），只能通过 **MCP stdio 连接器** 和 **shell** 接入 AgentNave，没有托盘 App。
> 托盘 App 平时替你写的配置文件，本文教你手写；每个字段都注明出处（适用于 1.23.0）。

## 0. 心智模型

- `agentnave-mcp` 是 stdio MCP 服务（`pyproject.toml` → `agentnave-mcp = "agentnave.relay:main"`），由宿主（bot）按需拉起。
- 数据根目录 `~/.agentnave/`，可用环境变量 `AGENTNAVE_DATA_DIR` 改（`src/agentnave/members.py` `data_root()`）。
- 服务**只读不写** App 的配置文件（`members.py` 文件头：“never create or modify the data root”）；文件缺失＝未配置（自 `v1.23.0` 起，缺 `members.json` 时服务会按本机 `PATH` 只读探测已安装的内置 CLI 回退，不创建任何配置文件、也不启动 CLI 验证登录，`list_members()` 返回 `providers`、`discovery` 与 `login_verified: false`，`list_members(provider=...)` 对已探测 CLI 标注 `login_verified: false`，此时显式传 `provider` 派活、显式传 `members` 开会和 `handoff` 均可直接工作）；文件损坏＝报错并提示 `Repair it in the AgentNave App, or fix or remove <文件完整路径>.`（`<文件完整路径>` 会替换为实际路径），绝不静默回退——在 Linux 上可手动修复 JSON；删除会恢复未配置状态，需先确认影响。
- **重要**：派出的 CLI 进程挂在这个 MCP 会话上。stdio 客户端退出，任务会变成 `cancelled` 或 `interrupted (server_restarted)`。所以 `start_agent` 和 `wait` 必须在同一个连接里完成（Grok Bot 的情况见 §6.7）。

## 1. 安装

### 1.1 AgentNave

```bash
uv tool install --force --python 3.12 "git+https://github.com/TimWongUp/agentnave.git@v1.23.0"
which agentnave-mcp      # 一般是 ~/.local/bin/agentnave-mcp
```

无 App 的 Linux 安装没有自动预检，升级前请先结束在途任务，升级后按 §2.2 重连 MCP。v1.19.1 是过渡版本，仍保留旧 Bot、总管和房间入口；v1.20.1 起撤掉房间发话、总管和下级派活，`bots.json` 的旧字段 `team`、`steward_enabled`（以及 `bot-rooms.json` 的 `lead_bot`）只为兼容读取，`start_bot` 照常可用，升级前请先在 v1.19.1 收完下级派活的结果；从 v1.19.0 或更早版本升级，先装 v1.19.1 收尾，从 v1.19.0 之前的版本升级还应先读 v1.19.0 的升级说明。`bots.json` 升到 v3 要由托盘完成，无 App 的安装里 v1 员工仍可派发，但不会写入新经验，详见 [v1.23.0 升级说明](releases/v1.23.0.md)、[v1.22.1 升级说明](releases/v1.22.1.md)、[v1.21.0 升级说明](releases/v1.21.0.md)、[v1.20.3 升级说明](releases/v1.20.3.md) 与 [v1.20.1 升级说明](releases/v1.20.1.md)。

自带的 skill 随包安装在 `~/.local/share/uv/tools/agentnave/lib/python3.12/site-packages/agentnave/skills/`（`pyproject.toml` 的 force-include 段）。

### 1.2 CLI 前置条件（按需装，至少一个）

| CLI | 安装 | 登录 / 备注 |
|---|---|---|
| Pi | 按 Pi 官方说明安装 | 模型写成 `provider/model`，例如 `opencode-go/deepseek-v4.1-flash`；Pi 没有审批环节（`members.py` `PERMISSION_TIERS` 注释） |
| CodeBuddy | `npm i -g @tencent-ai/codebuddy-code` | `codebuddy` 首次登录要用微信扫码，需要有人看屏幕；登录数据在 `~/.codebuddy`。用 `-p/--print` 非交互运行；可用模型见 `codebuddy --help` 的 `--model` 一行 |
| DeepSeek Harness (dsh) | `npm i -g @deepseek-ai/dsh` | **需要 Node ≥ 22.19**。系统 Node 太旧时，单独装一份到 `~/.local/node`，并把 `node/npm/npx` 软链到 `~/.local/bin`（要排在 PATH 前面）。Key 写到 `$DSH_HOME/.env`（默认 `~/.dsh/.env`）：`DEEPSEEK_API_KEY=...`，`chmod 600`，**不要 echo 出来**。默认模型看 `dsh --profile headless --dump-config` 里的 `agent-default-model` |
| Codex | `npm i -g @openai/codex` | `codex login`（ChatGPT 账号）；见 §8.2 |
| Antigravity | 官方安装 | 部分地区不可用，见 §8.3 |

npm 全局目录若无写权限：`npm config set prefix ~/.local`。

装完先各自在 shell 里直接跑一次，确认 CLI 本身能答，再接 AgentNave。

## 2. 把 bot 接成 MCP 宿主

### 2.1 stdio 连接器

在 bot 的连接器配置里加一个 stdio 服务器：

```json
{
  "command": "/home/<user>/.local/bin/agentnave-mcp",
  "args": [],
  "env": {}
}
```

可选环境变量（`src/agentnave/host.py` `detect_host()`、`mcp_runtime.py` `_read_excluded_providers()`）：

- `AGENTNAVE_HOST`：宿主名，只能取 `codex|claude|codebuddy|workbuddy|grok|antigravity|pi|deepseek|hermes|zcode`。bot 不属于这些，**不要设**；这时 `list_members` 报 `"host_source":"unknown"`，属正常。（`grok` 指 Grok CLI，不是 Grok Bot。）
- `AGENTNAVE_HOST_SESSION_ID`：当前聊天的会话 ID，优先于宿主原生环境变量；只能按聊天注入，不能给多个聊天共用同一个值。设置后可省略调用中的 `manager_session_id`。
- `AGENTNAVE_HOST_APP`：App 的接入行身份，没有 App 就不设（见 §3.4）。
- `AGENTNAVE_EXCLUDED_PROVIDERS=codex,antigravity`：在 task 模式下禁止这些 CLI，是暂停 CLI 的另一种做法；与 `AGENTNAVE_HOST` 相同的项不起作用。
- `AGENTNAVE_DATA_DIR`：改数据根目录。

### 2.2 升级与重连

升级前先等任务结束并收取结果。用 App 安装的新版服务，需让宿主重连 AgentNave MCP 或新开会话才会生效；没有 App、用 §1.1 的 `uv tool install --force` 原地升级时，中继会在空闲时自动切换。工具 schema 有变化时，中继会通知宿主刷新，不按协议版本区分。若宿主仍用旧 schema，先重连，再用 `list_members` 检查；不必例行删除连接器。

**从 1.0 以前升级：先断开所有使用同一数据目录的旧服务连接，再备份整个数据目录，然后升级、重连。** 新服务首次打开会话库（包括只读调用）时会把它单向迁移到 v3（新增 `workspaces.origin`），迁移会删除旧身份记录及其关联数据和席位目录（没有聊天身份，或聊天身份不以 `s-` 开头的记录），这些记录不会保留展示。若仍有旧版会话被占用，迁移会被阻止，断开旧服务后重连即可重试。迁移期间不要让旧服务继续连接，迁移后的库也不能再供旧服务使用。重连会结束该连接上仍在运行的任务。

**从 v1.12 升级：** 先断开所有使用同一数据目录的旧服务连接并备份整个数据目录，再升级、重连。新服务首次打开 v2 库（包括只读调用）时同样单向迁移到 v3，之后 v1.12 及更早版本的服务与 App 不能再读写该库；要回退到 v1.12，须先断开所有使用该数据目录的新服务连接并还原升级前的备份。

### 2.3 manager_session_id

`start_agent`、`run_round`，以及交出（`handoff(release=true)`）或接手（`handoff(workspace_id=...)`）工作区时，需要聊天身份：传 `manager_session_id`，或由 §2.1 的环境变量提供。无参 `handoff()` 只查询待接手列表，不需要它。`wait` 指定 `ids` 时会忽略 `manager_session_id`；省略 `ids` 时，它才用于筛选当前服务的收件箱。服务对未知宿主的提示（`manager_identity.py` `session_id_hint`）是：先从宿主上下文或 shell 读取本对话的原生会话 ID；**宿主一个都没提供时，生成一个 UUID，并在这个对话里一直用它**。

bot 一般拿不到原生会话 ID，所以：

```bash
python3 -c "import uuid;print(uuid.uuid4())"   # 只生成一次
```

为每个聊天保存各自的 UUID，并在该聊天的调用中复用；不同聊天不能共用，调用时也不能重新生成，否则收件箱、续接和交接都会对不上。

## 3. 不用 App，手写配置

> 自 `v1.23.0` 起，如果只想先冷启动试用，可以暂不写 `members.json`：服务会只读探测本机 `PATH` 中已安装的受支持 CLI（不写盘、不验证登录），显式指定 `provider` 派活或显式传 `members` 开会即可运行。需要默认模型、白名单、分工工位或默认会议席位时，推荐通过 `agn-setup` Skill 引导完成，或按本节手写。

下面的配置文件都放在数据根目录（默认 `~/.agentnave/`），均为 `version: 1`。设过 `AGENTNAVE_DATA_DIR` 时，连接器也要传入同一目录。动手前先创建目录并备份：

```bash
mkdir -p "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
cp -a "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}" "$HOME/agentnave-backup-$(date +%m%d%H%M)"
```

### 3.1 members.json：组员（`members.py` `MemberFile`/`CLIConfig`/`ModeCLI`/`MemberConfig`，严格模式，多写字段会报错）

```jsonc
{
  "version": 1,
  "clis": {                         // 各 CLI 已知的模型 → MemberConfig
    "pi": {"models": {"opencode-go/deepseek-v4.1-flash": {"notes": "评审、小修、测试、读代码"}}},
    // MemberConfig 可写的字段：efforts[]、effort、options{}（不能放 model/effort）、notes
    "codebuddy": {"models": {}},    // 空 = 用 CLI 自己的默认模型
    "deepseek":  {"models": {}}
  },
  "modes": {                        // 写了某个 mode 就是白名单：没列出的 CLI 在该 mode 下被拒
    "task": {
      "pi": {"models": ["opencode-go/deepseek-v4.1-flash"], "default": "opencode-go/deepseek-v4.1-flash"},
      "codebuddy": {"models": []},  // [] = 不限模型（list_members(provider=...) 显示 any_model）
      "deepseek":  {"models": []}
      // 不写 codex / antigravity = 暂停它们
    },
    "discussion": { /* 同上，用于 run_round 会议 */ }
  }
  // "defaults": {mode: {cli: model}} 只用于没写在 modes 里的、不受限的 mode
}
```

校验规则（`MemberFile.references`）：`models`、`overrides` 和 `default` 里的模型必须先在 `clis.<cli>.models` 里声明。ProviderName 只能取 `antigravity|claude|codebuddy|codex|deepseek|grok|pi|zcode`。

`clis.<cli>.allowed_models` 可选，桌面 App 会写：一旦出现就由它决定这个 CLI 能用哪些模型，不再看 `modes.<mode>.<cli>.models`。`null` 表示不限，列表须非空、不重复且都已在 `models` 里声明。

### 3.2 编排、工位和决策模型（ADR-0155）

无头安装在数据根分别写下面三个文件。升级后重新配置工位，旧 `decision-seats.json` 和 `orchestration.json` 中的工位字段不会被读取。要保留旧决策来源，只把版本和三个 `decision_*` 字段复制到 `decision-model.json`。密钥仍放在 `decision-keys.json`。

**orchestration.json** 选择宿主模式，可选 `off`、`meetings`、`split`、`custom`。旧 `parallel` 和 `decision` 按 `split` 处理。可省略会议设置。席位只写 `provider`（可加 `account`）时，模型跟随 `members.json` 的开会设置；要固定模型就加 `"pinned":{"model":"…","effort":"…"}`（`effort` 可省略），备选项同样可写。

```json
{"version":1,"preset":"split","meeting":{"count":3,"seats":[{"provider":"codex"},null]}}
```

**seats.json** 决定谁挑工位。默认 `picker=boss`，按 ID 点名。改用 `decision` 后才可传 `seat="auto"` 和 `access`，服务可能把任务简报发送给所选来源。两种选法都能点名。缺少该文件时没有已配工位。

```json
{
  "version": 1,
  "picker": "boss",
  "random_candidates": false,
  "enabled_roles": ["explorer", "worker"],
  "seats": [
    {"id":"explorer-easy","kind":"explorer","role":"通用探索","description":"查资料和代码","access":"read","difficulty":"easy","provider":"pi","model":"opencode-go/deepseek-v4.1-flash"},
    {"id":"worker-hard","kind":"worker","role":"通用执行","description":"改代码和文件","access":"write","difficulty":"hard","provider":"codebuddy","model":"deepseek-v4-pro"},
    {"id":"s-42","kind":"custom","role":"Rust","description":"修改 Rust 代码","access":"write","difficulty":"hard","provider":"codex","model":"gpt-6.3-astra"}
  ]
}
```

- 分组卡片的 ID 用目录前缀加难度，例如 `worker-easy`。专项（界面制作、写作、网页调研等）写成 `kind=custom` 的自建卡片，名称、职责与读写自定，同一张卡的各档 `kind`、`role`、`access` 相同。自建工位用唯一 ID，避开分组 ID、`auto`、生图和评审名称。生图卡用 `kind=image`、`access=write`，省略难度，可以有多张、名称各不相同：最早那张的 ID 是 `image-generator`，后加的用随机 ID（避开分组 ID、`auto` 和评审名称），派发时按 ID 点名。
- `enabled_roles` 只能写 `explorer`、`worker`，省略时两组都开启。旧版的专项分组（`kind` 为 `worker_frontend` 等）新版拒读：有托盘时打开一次新版托盘会自动转成自定义卡片，无托盘环境升级时请把这些卡片的 `kind` 改为 `custom`。`random_candidates` 默认关闭，开启后两种选法与 T3 都在同档可用候选中随机挑选，生图和评审不随机，评审顺序见 §3.3。
- 工位（`ReviewSeat`）必须有 `provider`、非空的 `model`，`effort` 可选。工位不能写“默认模型”，要填 CLI 实际的模型 ID。
- 工位可写 `fallbacks`，最多 3 项，每项含 `provider`、`model` 和可选 `effort`；新线程启动前主选不可用时按顺位尝试，显式指定 CLI 或模型、续接及启动后失败不切换。配额硬阻断按 CLI 声明的额度组冷却，无法对应时按模型或 CLI 冷却。

**decision-model.json** 供选位和打分共用。即使由主管点名，也可以配置。示例使用默认来源与模型。

```json
{"version":1,"decision_provider":"gemini","decision_model":"gemini-decision-2"}
```

- `decision-model.json` 除版本外只接受 `decision_model`、 `decision_provider`（`gemini`｜`openai`｜`typesafe`｜`openrouter`｜`custom`｜`perplexity`，缺省 `gemini`；已移除的 `ollama` 仍可读取、工位照常可用，但所有决策调用以 `config_error` 拒绝并提示重新选择来源；其他值判为坏文件）与 `decision_base_url`（仅 `custom` 允许且必填；只允许 `https://` 或本机回环地址 `localhost`/`127.0.0.1`/`::1` 上的 `http://`，禁止 userinfo、query 与 fragment，长度不超过 512）。`decision_model` 按来源校验：`gemini` 缺省 `gemini-decision-2`（已保存的 `gemini-decision-1` 照常读取），`openai` 缺省且仅允许 `gpt-6-luna`，`typesafe` 缺省 `jev-1.16.0`（固定版本；已保存的 `jev-1.14.0`、`jev-latest` 照常读取），`openrouter` 缺省 `liquid/d1.3-ultra`（已保存的 `liquid/d1.2-ultra` 照常读取），`perplexity` 缺省 `pplx-decider-v1.3`，`custom` 必填 1–200 位可见 ASCII 模型名。
- `decision-keys.json`（`{"version": 1, "keys": {"<provider>": "<key>"}}`）：`gemini`、`openai`、`typesafe`、`openrouter`、`perplexity` 必填对应密钥；`custom` 密钥可选（读取 `keys.custom`，缺失时无认证请求，文件损坏仍报 `config_error`）。
- **无头宿主不要写 `apps` 和 `effective_apps`**：`enabled()` 用 `host.app_id or host.name` 作 key。bot 两者都为空，`apps` 里找不到就回落到 `preset`；但只要文件里有 `effective_apps`，没有 `app_id` 的连接就一律视为关闭（ADR-0041）。
- 角色键只有通用组 `explorer`、`worker`，专项用 `kind=custom` 的卡片写。每个角色管什么写在 `src/agentnave/orchestration_roles.json` 的 `scope_zh`，`list_members.orchestration.scopes` 会列出开启角色的范围。`worker_code`、`worker_data` 已删除，写了会被 App 拒绝。
- 每个分组可另写可选的 `medium`，结构同 `easy`/`hard`，派发用连字符形式的工位前缀加 `-medium`（如 `worker-medium`、`explorer-medium`）；没写的分组不提供中等档，派发 `-medium` 会报错。
- 没有卡片的档位视为未配置。已配置专项所有顺位都不可用时，服务只退到同难度通用工位并返回 `seat_fallback`。自建卡片只读退到探索，可写退到执行。停用分组不能点名。
- 各档英文规则模板与拼装顺序位于 Python 包的 `agentnave/orchestration_rules.json` 顶层（用 `"$(uv tool dir)/agentnave/bin/python" -c 'from pathlib import Path; import agentnave; print(Path(agentnave.__file__).with_name("orchestration_rules.json"))'` 查看路径；角色目录数据在同目录 `orchestration_roles.json`）。有 App 时由 App 按其中的 `order.<档位>` 把正文写进宿主的全局规则文件；bot 宿主没有这一步：非只开会档安装 `agn-manager` 后，没有规则块时的默认行为见该 skill 的 [`references/headless.md`](../skills/agn-manager/references/headless.md)；只开会档安装 `agn-meeting`，它没有这个参考文件，须按下述方法手写规则。要让决策模型选位、并行写入由主管判断、有分歧时主动开会、`lead_only`（主管只负责编排）、`boss_core`（主干保守）、「只开会」（`meetings`，对服务算 `orchestration.enabled=false`）或 `meeting`（`count` 为 2–6，`seats` 可选且长度不超过 `count`，每席为 `{"provider": ...}` 或 `null`，模型与档位由服务按开会场景的员工设置补上）默认席位时，须经用户确认后，按 `orchestration_rules.json` 的 `order.<档位>` 从 `sections`、`switches`、`meeting_defaults`、`enabled_roles` 拼出对应文字放进 bot 的指令入口；bot 按指令入口的文字执行开关。App 和服务都会读取 `meeting`，`run_round` 省略 `members` 时服务使用配置的默认席位。旧配置里的 `preset: "parallel"` 服务仍可读，行为等同 `split`。只开会档的「主管可主动开会」默认关闭，升级后不再主动开会；要恢复，在 `orchestration.json` 设 `"meetings_options": {"meetings": true}`，并按 `order.meetings` 将对应的开启文字写入 bot 指令入口。
- 派发：`start_agent(tasks=[{"seat": "explorer-easy", "role": "具体职责", "prompt": ...}], cwd=...)`，不传 `provider`、`access` 和模型，由服务补齐（Explorer 自动 `access=read`）。

### 3.3 review-slots.json：agn-review 评审槽位（ADR-0140）

```json
{"version": 1,
 "local": {
   "review-main":   {"provider": "pi", "model": "opencode-go/deepseek-v4.1-flash"},
   "review-quick":  {"provider": "pi", "model": "opencode-go/deepseek-v4.1-flash"},
   "review-verify": {"provider": "codebuddy", "model": "<另一个模型>",
                     "fallbacks": [{"provider": "pi", "model": "opencode-go/deepseek-v4.1-flash"}]}
 },
 "t3": {}}
```

- 只有 3 个槽位：`review-main`（主审，完整 diff）、`review-quick`（快审，小型局部改动）、`review-verify`（独立验证，高危二意见与整改后反证）。槽位结构与编排工位相同（`provider`、可选 `account`、`model`、`effort`、最多 3 个 `fallbacks`），评审默认优先选择与实现者不同系列的模型，同组按顺位取第一个可用，不随机。
- 可以只写 `review-main`：没写的 `review-quick`、`review-verify` 由服务继承 `review-main`（`review-verify` 继承时开独立新线程）。已写的槽位全部不可用时服务报错，不退到别的槽位。
- `review-main` 也没写时，`agn-review` 会从可用组员里自动选一个与作者不同的模型，并在评审记录里注明。
- `t3` 段只给 T3 Code 用，无头宿主留空对象即可。
- 旧版的 `review.json`（9 个评审角色）不再写；`review-slots.json` 不存在时服务从旧文件只读推导：`correctness-reviewer` → `review-main`，`correctness-reviewer-easy` → `review-quick`，`adversarial-verifier`／`security-reviewer`／`architecture-reviewer` 中第一个已配的 → `review-verify`。`review-slots.json` 一旦存在就只认它，损坏时报错。

可选的 `review-settings.json` 单独保存两个开关，例如 `{"version":1,"auto_depth":true,"prefer_different_family":false}`。开启 `auto_depth` 由决策模型定深，关闭由主管定深，省略则沿用 `seats.json` 的 `picker`。关闭 `prefer_different_family` 后严格按配置顺序选首个可用候选。缺文件等同两个开关都省略，文件损坏时报错。用 `list_members().review_settings` 核对生效值。

### 3.4 permissions.json：权限档位（`members.py` `PermissionFile`/`PERMISSION_TIERS`）

```json
{"version": 1, "clis": {"pi": "auto", "codebuddy": "auto", "deepseek": "auto"}}
```

- 只有 `auto` 和 `full` 两档，没写的 CLI 按 `full`。用户要求把某个 CLI 改为自动时才写 `auto`。
- CodeBuddy、DeepSeek、ZCode 的 `auto` 等同完全放开，`list_members` 显示 `full`。Claude、Grok、Codex 和 Antigravity 支持独立的自动档。Antigravity 用 ACP 原生 `auto`，权限请求与原生提问由主管代答。Pi 没有档位。
- `list_members(provider="all")` 里 7 个有档位的 CLI（claude、grok、codex、codebuddy、deepseek、antigravity、zcode）各带 `permission`，不按已选组员过滤；Pi 无档位、省略该字段。
- 调用方传了 `PERMISSION_KEYS` 里的任何参数，档位就不再生效，所以 bot 不要自己追加权限参数。

### 3.5 其余可选文件

- `settings.json`：`{"version":1,"max_running":12}`，同时运行的 CLI 数量上限，取值 1–32，默认 12；`history_retention_days` 取 30、90 或 180，省略或写 `null` 表示永久保留（`read_max_running`、`read_history_retention_days`）；`account_concurrency` 可选，按 CLI 设单账号跨服务进程的并发上限（`{"claude":2,"codex":null}`），取 1–10 或 `null`（不限），未写的 CLI 默认 6（`read_account_concurrencies`）。
- `cli-defaults.json`：App 检测到的各 CLI 默认模型与可选模型，可以不写。

Codex 在非 Git 目录也可直接派发，无需额外配置；1.0 忽略旧的 `cli-options.json`。

配置改完不用重启：派发设置在下次调用时读取，历史清理设置在服务启动或下一轮清理时读取。

## 4. 安装自带 skill

按档位安装 `agn-manager`（调用、开会、续接）和 `agn-swarm`（用户点选蜂群模式）或 `agn-meeting`（只开会）；同时安装 `agn-setup`（新装、升级、迁移修复与配置修改指引）；`agn-review`（分级评审）可选。`agn-manager` 与 `agn-meeting` 不同时装（ADR-0091）；切档时先备份并移走另一份。包里还带了 `agn-handoff`（桌面 App 宿主交接工作区用），Linux 上不需要装。复制到 bot 的 skill 仓库读取的目录，每个 skill 一个目录，目录里有 `SKILL.md`（部分还带 `references/`）：

```bash
SRC="$("$(uv tool dir)/agentnave/bin/python" -c 'import agentnave, pathlib; print(pathlib.Path(agentnave.__file__).resolve().parent / "skills")')"
DEST=<bot 的 skill 目录>          # Grok Bot 见 §6.5
MAIN=agn-manager            # 只开会档改成 agn-meeting
EXTRA="agn-review"          # 不装评审时设为空
mkdir -p "$DEST"
BAK="$(mktemp -d "$HOME/agentnave-skill-backup-$(date +%Y%m%d)-XXXXXX")"   # 每次一个新目录
SWARM=""
[ "$MAIN" = agn-manager ] && SWARM=agn-swarm
for s in "$MAIN" $SWARM agn-setup $EXTRA; do
  # 先确认新版存在再动旧版：较早的版本没有随附 agn-setup
  [ -f "$SRC/$s/SKILL.md" ] || { echo "跳过 $s：这个版本没有随附"; continue; }
  [ -d "$DEST/$s" ] && mv "$DEST/$s" "$BAK/"
  cp -a "$SRC/$s" "$DEST/$s"
done
# Skill 原名 agentnave-*：换上新名后，备份并移走旧名那份
for s in manager meeting fleet setup review; do
  now="$MAIN"; case $s in setup|review) now="agn-$s" ;; esac
  [ -d "$DEST/$now" ] && [ -d "$DEST/agentnave-$s" ] && mv "$DEST/agentnave-$s" "$BAK/"
done
# agn-manager 与 agn-meeting 互斥：新的装好后，备份并移走另一份
OTHER=agn-meeting; [ "$MAIN" = agn-meeting ] && OTHER=agn-manager
[ -d "$DEST/$MAIN" ] && [ -d "$DEST/$OTHER" ] && mv "$DEST/$OTHER" "$BAK/"
if [ "$MAIN" = agn-meeting ] && [ -d "$DEST/$MAIN" ] && [ -d "$DEST/agn-swarm" ]; then
  mv "$DEST/agn-swarm" "$BAK/"
fi
echo "旧版 Skill 备份: $BAK"
```

每次升级 AgentNave 都要重新复制一遍，因为 skill 和服务的版本要一致。

## 5. 自检

### 5.1 list_members

调用 `list_members`（不带参数），检查：

- `configured: true`，`providers.task` 与 `providers.discussion` 里包含预期的可用 CLI（如 pi、codebuddy、deepseek）
- 分工档下 `orchestration.enabled: true`，开启的角色和工位都在，`orchestration.scopes` 列出它们的范围；只开会档为 `false`。核对 `orchestration.picker` 和 `orchestration.custom_seats`
- `review` 返回三个评审槽位且已写入的槽位不含 `configured: false`；需要核对权限或模型明细时再调用 `list_members(provider="all")` 检查各平台的 `permission` 与 `models`
- 各 `*_error` 字段与 `provider_errors` 为空

### 5.2 派一个小任务

`preset` 为 `off` 或 `meetings` 时不能传 `seat`，把下面的 `seat` 换成 `"provider": "<已启用的 CLI>"`。

```
start_agent(tasks=[{"prompt": "回复：好了", "seat": "explorer-easy", "role": "自检"}],
            cwd="/workspace", manager_session_id="<本聊天的 UUID>")
wait(ids=["<invocation_id>"], wait_seconds=270, include_output=true)
```

此类 bot 的 `wait_seconds` 取 0 或 270；Claude Code 终端交互会话另支持 1500。一直等到 `status` 是 `succeeded`、`failed` 或 `cancelled`，并且 `all_finished: true`。

### 5.3 连接器坏了时：独立 stdio 客户端

用 AgentNave 自带 venv 里的 `mcp` 包，**在同一个连接里**完成 start 和 wait：

```python
# ~/.local/share/uv/tools/agentnave/bin/python check.py
import asyncio, json
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SID = "<本聊天的 UUID>"
txt = lambda r: "\n".join(getattr(c, "text", "") for c in r.content)


async def main():
    p = StdioServerParameters(command="/home/<user>/.local/bin/agentnave-mcp", args=[])
    async with stdio_client(p) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        print(txt(await s.call_tool("list_members", {})))
        st = json.loads(
            txt(
                await s.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {"prompt": "回复：好了", "seat": "explorer-easy", "role": "自检"}
                        ],
                        "cwd": "/tmp",
                        "manager_session_id": SID,
                    },
                )
            )
        )
        while True:
            w_ = json.loads(
                txt(
                    await s.call_tool(
                        "wait",
                        {
                            "ids": [st["invocation_id"]],
                            "wait_seconds": 270,
                            "include_output": True,
                        },
                    )
                )
            )
            if w_.get("all_finished"):
                print(w_)
                break


asyncio.run(main())
```

参考结果（2026-11-03 在本机实测）：`provider: pi`，`defaults_applied` 里有 `explorer-easy seat`、`access (explorer-easy seat)`，约 5 秒后 `succeeded`，输出“好了”。

## 6. Grok Bot 接入

本节把前面的通用步骤落到 Grok Bot 上。打 ⚠️ 的地方尚未逐项核实。

### 6.1 安装位置
Grok Bot 的 box 是一台 Linux 机器，同一用户的所有 bot 共用它，文件、工具和登录状态也都共享。AgentNave 按 §1.1 用 uv 装在 box 上，二进制是 `/home/box/.local/bin/agentnave-mcp`。`~/.agentnave/` 下的配置因此也对所有 bot 生效。

### 6.2 添加连接器
- 在聊天里让 bot 用它的 `AddMcpServer` 工具添加连接器：`name` 填连接器名（如 `agentnave`），`command` 填完整路径 `/home/box/.local/bin/agentnave-mcp`，不带参数，传输方式为 stdio。不要只写 `agentnave-mcp`，宿主的 PATH 里不一定有 `~/.local/bin`。
- 添加以后，宿主会把它显示为 `user-<name>`，例如 `agentnave (server id: user-agentnave) · transport=stdio · tools=9`。
- 添加用 bot 的 `AddMcpServer`，参数是 `name`、`command`（填完整路径 `/home/box/.local/bin/agentnave-mcp`），需要时再加 `args`、`env`；bot 会先请用户确认。这个命令也会在用户的其他 bot 里运行。新工具要到下一条消息才会出现。
- 实测（北京时间 2026-11-03 18:46）：`AddMcpServer(name="agentnave", command="/home/box/.local/bin/agentnave-mcp")`，不需要 `args` 和 `env`，加完马上显示 connected、9 个工具，server id 为 `user-agentnave`，同一轮里就能调用。

### 6.3 连接器命名与升级
- 名字固定用 `agentnave`，不加版本后缀。升级与重连按 §2.2；Grok Bot 可用 `RestartMcpServers` 重连，再检查工具是否刷新。
- 确需移除时，用 bot 的 `UninstallMcpServer`，传 `server_id`（即 `GetMcpServerStatus` 里显示的 id，如 `user-agentnave`）。这一步会删掉连接器，所以 bot 只会在用户亲手打字要求移除时执行；点按钮、回答「是」都不算。这类连接器不属于插件，不适用 `UninstallPlugin`。

### 6.4 manager_session_id
- Grok Bot 不在 `AGENTNAVE_HOST` 的取值范围里，也没有原生会话 ID 的环境变量。所以**每个 bot 聊天生成一个 UUID，长期复用**，写进该 bot 的记忆或 skill。
- `start_agent` 会返回 `Supervisor model unknown` 警告，原因见 §8.4。不想看到它，就同时传 `manager_model`；它不影响执行，也不要因为它重复调用。

### 6.5 安装 skill
Grok Bot 的全局 skill 仓库在 `/home/box/agent-data/workflows/<name>/SKILL.md`，所有 bot 共用。从 v1.23.0 标签安装：

```bash
TAG=v1.23.0; DEST="$HOME/agent-data/workflows"; TMP=$(mktemp -d)
git clone -q --depth 1 --branch $TAG https://github.com/TimWongUp/agentnave.git "$TMP/an"
SRC="$TMP/an/skills"
MAIN=agn-manager            # 只开会档改成 agn-meeting
EXTRA="agn-review"          # 不装评审时设为空
mkdir -p "$DEST"
BAK="$(mktemp -d "$HOME/agentnave-skill-backup-$(date +%Y%m%d)-XXXXXX")"   # 每次一个新目录
SWARM=""
[ "$MAIN" = agn-manager ] && SWARM=agn-swarm
for s in "$MAIN" $SWARM agn-setup $EXTRA; do
  # 先确认新版存在再动旧版：较早的版本没有随附 agn-setup
  [ -f "$SRC/$s/SKILL.md" ] || { echo "跳过 $s：这个版本没有随附"; continue; }
  [ -d "$DEST/$s" ] && mv "$DEST/$s" "$BAK/"
  cp -a "$SRC/$s" "$DEST/$s"
done
# Skill 原名 agentnave-*：换上新名后，备份并移走旧名那份
for s in manager meeting fleet setup review; do
  now="$MAIN"; case $s in setup|review) now="agn-$s" ;; esac
  [ -d "$DEST/$now" ] && [ -d "$DEST/agentnave-$s" ] && mv "$DEST/agentnave-$s" "$BAK/"
done
# agn-manager 与 agn-meeting 互斥：新的装好后，备份并移走另一份
OTHER=agn-meeting; [ "$MAIN" = agn-meeting ] && OTHER=agn-manager
[ -d "$DEST/$MAIN" ] && [ -d "$DEST/$OTHER" ] && mv "$DEST/$OTHER" "$BAK/"
if [ "$MAIN" = agn-meeting ] && [ -d "$DEST/$MAIN" ] && [ -d "$DEST/agn-swarm" ]; then
  mv "$DEST/agn-swarm" "$BAK/"
fi
echo "旧版 Skill 备份: $BAK"
rm -rf "$TMP"
```

（已经有本地仓库的话，也可以用 `git -C <repo> archive v1.23.0 skills/ | tar -x -C "$TMP"` 导出，或者直接从 §4 的 uv 安装目录复制。）

### 6.6 编排
只用默认的分工协作时，不需要另写宿主规则：按 §3.2 写好 `seats.json` 和 `orchestration.json`（`preset` 设为 `split`，且不写 `apps` 和 `effective_apps`），再装上 `agn-manager`（§6.5），bot 在看不到规则块时会按 `agn-manager` 的 [`references/headless.md`](../skills/agn-manager/references/headless.md) 执行，从 `list_members.orchestration` 选工位传 `seat`。要用决策模型、只开会、并行写入由主管判断、主动开会、`lead_only`、`boss_core` 或开会默认席位时，在用户确认后按 `orchestration_rules.json` 的 `order` 拼出规则文字放进 bot 的指令入口（§3.2）。

### 6.7 一个连接里完成 start 和 wait
- 派出的 CLI 只在它所属的 MCP 连接里存活（§0、§8.6）。
- 用 Grok Bot 的连接器调用时，同一个对话轮次里先 `start_agent`、再 `wait` 按理可行。本次实测用的是独立客户端：在同一个连接里，start 和 wait 都顺利完成。实测：通过 Grok Bot 连接器分两次调用，先 `start_agent`、再 `wait`，任务正常 succeeded（约 4.7 秒），说明两次调用之间服务进程保持不变。跨对话轮次能否保持还没测，遇到 `cancelled` 或 `server_restarted` 就说明连接被重启过。
- 连接器坏了（schema 过期、调用失败）时，改用独立客户端 `/workspace/an-client/client.py`。它在一个进程里完成 `list_members`、`start_agent` 和 `wait`：

```bash
PY="$HOME/.local/share/uv/tools/agentnave/bin/python"
$PY /workspace/an-client/client.py list   # 只查组员
$PY /workspace/an-client/client.py run    # 派 explorer-easy 并等到终态
```

### 6.8 可选：Auto-review 放行规则
Grok Bot 的部分 shell 和 MCP 调用会先经过 Auto-review 检查。按本文配置，权限档位由服务从 `permissions.json` 自动补齐，bot 不需要传危险的权限参数。若你确实要显式传 `dangerously_bypass_approvals_and_sandbox` 这类参数，被拦截后可以在设置里保存一条放行规则（Settings → General → `auto-review-rules`）。⚠️ 规则的具体写法没有核实。规则范围要尽量窄，只放行 `agentnave-mcp` 的调用。

## 7. Grok Bot 这边的服务设置（替代 App 设置页）

托盘 App 设置页里的每一项，在 Linux 上都要靠改 `~/.agentnave/` 下的文件来完成。服务在相关调用时读取派发设置，改完通常不用重启或重连；历史清理等例外见下表。

### 7.0 通用做法

```bash
mkdir -p "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
cd "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
cp -a members.json members.json.bak.$(date +%m%d%H%M)      # 1) 先备份要改的文件
python3 - <<'PY'                                             # 2) 用 python（或 jq）改
import json

p = "members.json"
d = json.load(open(p))
# …… 修改 d ……
json.dump(d, open(p + ".tmp", "w"), ensure_ascii=False, indent=2)
PY
mv members.json.tmp members.json                             # 3) 原子替换
```

然后调用 `list_members` 检查：`configured`、各 `*_error` 字段为空、内容符合预期。文件写坏了，服务会直接报错，不会悄悄回退到别的设置（`_read_app_file`）。这时把备份 `mv` 回去即可。

### 7.1 设置对照表

| App 设置（页面） | 文件 / 键 | 出处 | 校验 | 重启/重连 |
|---|---|---|---|---|
| 员工、各模式白名单、默认模型 | `members.json`：`clis.<cli>.models`、`modes.{task,discussion}.<cli>.{models,default,overrides}`、`defaults` | `members.py` 的 `MemberFile`；`apps/tray/src/members.rs` | `list_members().providers`、`restricted` 与 `list_members(provider=...)` | 不需要 |
| 某个模型的默认档位和参数 | `members.json`：`clis.<cli>.models.<m>.{efforts,effort,options,notes}` | `MemberConfig`（`options` 里不能放 model/effort） | `list_members(provider=...)` 的 `members`（或 `provider="all"` 的 `models`）里对应 `options`/`effort` | 不需要 |
| 每个 CLI 的权限档位 | `permissions.json`：`clis.<cli>` = `auto`/`full` | `PermissionFile`、`PERMISSION_TIERS` | `list_members(provider="all")` / `list_members(provider=...)` 的 `permission`（auto 本身就是全权限的 CLI 会显示为 full） | 不需要 |
| 编排档位（关闭/只开会/分工协作/自定义） | `orchestration.json`：`preset`（旧值 `parallel` 仍可读、等同 `split`）、`custom`（自定义正文）、`split_options`（分工协作的 `parallel_writes` 与 `meetings` 开关，默认都关）、`meetings_options.meetings`（只开会档下主管可主动开会，默认关）、`lead_only`（默认关；打开后主管自己做的那块单块工作也派出）、`boss_core`（默认关；打开后核心设计和主干代码主管自己写，与 `lead_only` 不能同时打开）、`meeting`（开会默认人数与席位）、`apps`/`effective_apps` | `OrchestrationFile`；`orchestration_rules.json`；`members.rs` 的 `validate_orchestration`；ADR-0041/0073/0083/0122/0133 | `list_members.orchestration.enabled`（`off` 与 `meetings` 为 `false`） | 不需要；**不要写 `apps` 和 `effective_apps`**（§3.2）；服务读取 `meeting` 默认席位。开关和 `meetings` 正文由无头宿主按 `orchestration_rules.json` 与 `references/headless.md`（§3.2）写指令入口 |
| 工位与选位 | `seats.json`、`decision-model.json`、`decision-keys.json`（§3.2） | `SeatsFile`、`DecisionModelFile` | `list_members.orchestration` | 不需要 |
| 评审槽位（评审设置） | `review-slots.json`：`local` 下的三个槽位（§3.3） | `review_seats.json`（槽位定义）；ADR-0140 | `list_members.review`/`review_error` | 不需要 |
| 评审开关 | `review-settings.json`（§3.3） | ADR-0172 | `list_members.review_settings` | 不需要 |
| 评审门（是否启用 agn-review） | **没有对应的服务配置文件**。App 会把这个 skill 按宿主开关（`ui/skills.js`，`/app/hosts/skill`），bot 这边就是装或卸 skill 目录（§6.5） | `apps/tray/src/hosts.rs` | 看 bot 的 skill 列表 | bot 下次读 skill 时生效 |
| 同时运行上限（默认 12） | `settings.json`：`max_running`，1–32 | `settings.rs`；`members.py` 的 `read_max_running`；`conversations.py` 在每次启动前读取 | 超出时报 `CapacityError`；`version`、`max_running` 或 `account_concurrency` 非法时派发报 `SettingsFileError` 并给出文件路径。`list_members` 不显示这个值 | 不需要 |
| 单账号并发上限（每个 CLI 默认 6） | `settings.json`：`account_concurrency`，`<cli>` = 1–10 或 `null`（不限） | `settings.rs`；`members.py` 的 `read_account_concurrencies`；`account_limits.py`（跨服务进程按账号计数） | 新线程的工位与 `auto` 选位跳到备选；点名、续接和会议报 `AccountCapacityError` | 不需要 |
| 历史自动清理 | `settings.json`：`history_retention_days`，取 `null`/30/90/180 | `settings.rs`；`retention.py`（服务启动时执行一次，之后每 24 小时一次） | `version`、`max_running` 或 `account_concurrency` 非法会阻止派发并关闭清理；仅保留天数非法时关闭清理、记录 warning，派发仍可用 | 下一轮清理时生效，最长要等 24 小时；想立刻生效就重启服务 |
| 手动清理或重命名对话 | 没有对应文件。App 直接改 `agentnave.db`，同时持有对话锁（`manage.rs`，ADR-0012/0026） | — | — | ⚠️ 不建议手改数据库 |
| CLI 默认模型检测 | `cli-defaults.json`（App 检测到后写入，可以不写） | `detect.rs` 的 `NATIVE_FILE`；`members.py` 的 `cli_default_model` | 启动回执 `model`/`effort` | 不需要 |
| 主管全局规则文件 | 有 App 时按 `orchestration_rules.json` 写进各宿主的规则文件；无头宿主默认见 `agn-manager` 的 `references/headless.md`，其他档位按 `orchestration_rules.json` 写进 bot 指令入口（§3.2、§6.6） | `orchestration_rules.json` | — | — |
| 宿主接入（MCP 配置、skill 开关） | App 会改各宿主自己的配置文件（`hosts.rs`）。bot 这边就是 §6.2 和 §6.5 | — | — | 重新添加连接器 |
| 语言、外观、模型名称显示（简短/完整）、头像、提醒、语音、开机自启 | 只给 App 自己用：`preferences.json`、`avatars.json` 放在 App 的配置目录（`preferences.rs`、`avatars.rs`、`ui/*-settings.js`），**服务不读** | — | — | 无头环境下没有效果 |
| 版本与更新 | App 自带的更新器（`update.rs`）。bot 这边就是 §1.1 的 `uv tool install --force` | — | `list_members` 能正常调用 | App 安装需重连；uv 原地升级空闲切换；跨 1.0 升级先断开旧服务（§2.2） |

⚠️ 未核实：App 界面每一项和上表的对应关系，是按 `ui/*.js` 文件头注释和 `settings.html` 的标题整理的，没有逐个按钮核对；以 Rust/Python 里的校验函数为准。

### 7.2 示例

把并发上限改成 4：
```bash
mkdir -p "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
cd "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"; [ -f settings.json ] && cp -a settings.json settings.json.bak.$(date +%m%d%H%M)
jq -n --argjson old "$(cat settings.json 2>/dev/null || echo '{}')" '$old + {version:1, max_running:4}' > settings.json.tmp && mv settings.json.tmp settings.json
```

换掉 `worker-hard` 工位：
```bash
mkdir -p "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
cd "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}" || exit 1
cp -a seats.json seats.json.bak.$(date +%m%d%H%M)
jq -e 'if any(.seats[]; .id == "worker-hard") then (.seats[] | select(.id == "worker-hard")) |= (del(.account,.effort) + {"provider":"pi","model":"opencode-go/deepseek-v4.1-flash"}) else error("worker-hard 未配置") end' seats.json > s.tmp && mv s.tmp seats.json
```

暂停一个 CLI（从白名单里去掉）：
```bash
mkdir -p "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"
cd "${AGENTNAVE_DATA_DIR:-$HOME/.agentnave}"; cp -a members.json members.json.bak.$(date +%m%d%H%M)
jq 'del(.modes.task.codebuddy, .modes.discussion.codebuddy)' members.json > m.tmp && mv m.tmp members.json
```

每改一次都调用一次 `list_members` 检查。

### 7.3 改之前要先问用户

- **权限档位**（`permissions.json`，尤其是改成 `full`），以及往调用参数里加任何权限类参数：必须用户明确同意。
- **启用或恢复 CLI**（往 `modes` 里加回去，或者从 `AGENTNAVE_EXCLUDED_PROVIDERS` 里去掉）：要问。用户暂停过的 CLI（目前是 Codex 和 Antigravity），要等用户说恢复才动。
- 开启编排（把 `preset` 从 `off` 改成别的），等于授权 bot 主动派活，也要先问。
- 改历史保留天数会删掉旧记录，同样要先问。
- 其他像换工位模型、调整并发上限这类小改动，在用户已确认的任务范围内可以直接做，做完告诉用户。

## 卸载

结束所有 AgentNave 任务后，从各宿主的用户级 MCP 配置中移除 `agentnave` 条目，移除通过部署管理器安装的 AgentNave Skill，并从宿主规则文件中摘除 `<!-- AGENTNAVE:START -->` 到 `<!-- AGENTNAVE:END -->` 的标记块。检查 `~/.gemini/config/hooks.json`，只删除 `agentnave-interactive` 键，保留其他键；文件变成空对象时可删除该文件。

确认所有宿主不再使用服务后执行 `uv tool uninstall agentnave`。`~/.agentnave`（或 `AGENTNAVE_DATA_DIR`）中的任务和会议记录默认保留，项目配置、工作区信任标记和各仓库的 `.agentnave-worktrees` 也保留。

## 8. 常见报错

### 8.1 连接器 schema 过期
先按 §2.2 确认升级方式并重连宿主，再调用 `list_members` 检查。Grok Bot 的操作见 §6.3；连接器暂时不可用时可用 §5.3 的独立客户端检查。

### 8.2 Codex：`workspace routing discovery failed`
Codex 用 ChatGPT 账号登录后，会去后台查询账号所属的工作区，这次请求临时失败了，本地配置没有问题。等一会儿重试即可；一直失败的话重新 `codex login`。

### 8.3 Antigravity：`User location is not supported`
机器出口 IP 所在的地区不在服务范围内，改 AgentNave 配置解决不了。在 `members.json` 的 `modes` 里不写它，或者设置 `AGENTNAVE_EXCLUDED_PROVIDERS=antigravity`。

### 8.4 `Supervisor model unknown` 警告
`start_agent` 返回 `warnings: ["Supervisor model unknown: ..."]`（`manager_identity.py` `model_warnings`）。这是因为服务从会话记录里推断不出主管用的是什么模型。bot 宿主**即使传了固定的 manager_session_id 也会出现这条警告**（实测）。它只是提醒，任务照常运行；想消掉它就同时传 `manager_model="<bot 名称>"`。**不要因为这条警告重复调用**，提示原文也说了 “Do not repeat this call”。

### 8.5 OpenAI 网络安全过滤
Codex 会返回 `provider_error`，内容是 cyber-risk 拦截。原因是任务内容（例如复现漏洞、写利用代码）被 OpenAI 判为网络安全风险，和 AgentNave 无关。不要改写 prompt 去绕过拦截，把任务交给别的 CLI（例如 Pi）或者 bot 自己做。

### 8.6 任务被 cancelled，或 `server_restarted; previous invocation cannot resume`
发起任务的 stdio 连接已经退出。start 和 wait 要放在同一个连接里（§0、§5.3）。

### 8.7 `... is not allowed in task; allowed members: ...`
这个 CLI 不在 `members.json` 的 `modes.task` 白名单里。如果是故意暂停的，这条报错就是预期结果。
