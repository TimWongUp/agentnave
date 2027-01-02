<p align="center">
  <img src="docs/assets/readme-banner-zh.webp" alt="AgentNave：让你的 Agent 当上主管，带一屋子 CLI 员工一起干活" width="100%">
</p>

<p align="center">
  <b>简体中文</b> · <a href="README.en.md">English</a>
</p>

<p align="center">
  <a href="https://github.com/TimWongUp/agentnave/releases/latest"><img src="https://img.shields.io/github/v/release/TimWongUp/agentnave?color=ff8fab&label=release" alt="最新版本"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/TimWongUp/agentnave?color=c9b8ff" alt="MIT 许可证"></a>
  <img src="https://img.shields.io/badge/MCP-STDIO-ffd27a" alt="STDIO MCP">
  <img src="https://img.shields.io/badge/python-3.12-8fd3b6" alt="Python 3.12">
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-9cc9ff" alt="支持 macOS、Linux、Windows">
</p>

**AgentNave（简称 AGN）让你电脑上的几个 AI 编程助手一起干活。**

你可能装了 Claude Code、Codex、Grok 好几个，平时只能一个一个地用。有了 AGN，你还是只跟其中一个聊天，它就成了**主管**，会把活分给另外几个（**员工**），等它们做完，再把结果告诉你。

主管默认直接收到员工报告全文。多份报告可以分批送达，单份过长时按原文分段，主管跟着回执的 `next` 继续收取。组长直接收到下级的完整报告。

AGN 还带一个桌面小程序，像一间小办公室：谁在干活、谁在开会、说了什么，打开就能看到。

## 🎬 实机演示

<p align="center"><img src="docs/assets/readme-demo.gif" alt="AgentNave 实机演示：主管请 7 位 CLI 员工开会，视频小人在会议室里开两轮并联，最后由主管总结" width="100%"></p>

## 💬 怎么用：直接说就行

不用学命令，在你平时用的 AI 助手里说话就可以：

| 你说 | 会发生什么 |
| --- | --- |
| 「让 Codex 检查一下我刚写的代码」 | 主管把活派给 Codex，做完把结果告诉你 |
| 「找三个 AI 开会，看看这个方案行不行」 | 三位员工先各说各的，再看彼此的意见补充，最后由主管总结 |
| 「这次用蜂群模式，把这个功能做完」 | 主管把大任务分给几个组长，每个组长带人做完并检查 |
| 「转交这个会话」，然后到新聊天说「接手」 | 换一个 AI 助手，接着刚才的活干 |

## ✨ 重点功能

### 👯 派活和开会

一次可以同时派出 8 件事，也可以请 2–7 位员工坐下来开会。不同公司的 AI 想法不一样，互相挑错比只问一个更靠谱。Claude Code 和 Antigravity 做到一半有疑问，还会先问主管，不用你一直守着。

### 🐝 蜂群模式

组长做完后，主管先确认成果，需要评审时再由组长组织。

### 🧭 简单的活和难的活，分给不同的 AI

在小程序里设好谁做简单的、谁做难的、谁负责检查代码，之后派活就按你的安排来。还可以设替补：派活时发现某个 AI 的额度用完了，就自动换下一个。

在「设置 → 评审」为各应用开启评审，分别为 AgentNave 和 T3 Code 选择评审模型。两端共用两个开关。「决策模型自动选」开启时，决策模型根据改动标题、说明和各文件增删行数判断评审深度，关闭时由主管判断。首次调整前沿用「谁来挑工位」的选择。「优先不同模型系列」默认开启，关闭后按你排的顺序选第一个可用模型。

### 🏢 看得见的小办公室

在任一成员的对话里，可以直接在任务气泡中按轮次看到工具进度、中间输出、最终结果和插话送达状态。不同客户端能提供的细节各有不同。办公室只读，追问和审批仍在原来的助手里完成。

每个 AI 都有自己的卡通形象，在工位上干活、去会议室开会，点开就能看完整对话。形象也可以[换成你自己的](docs/custom-characters.zh.md)。

办公室有三套外观，在「设置 → 通用」里换：「机芯」是一座会走的钟，大家站在互相咬合的齿轮上；「潮汐」是一片海，主管坐在岛上，海水沿着水道流到正在工作的人身边，岛边是今晚的月亮；「扇形」是细圆环和直线，组员像一把折扇围着组长展开。

<p align="center">
  <img src="docs/assets/readme-cast-zh.webp" alt="办公室里的十三位小人：Claude、GPT、Gemini、Grok、DeepSeek、GLM、Qwen、Kimi、MiniMax、混元、豆包、Muse 和新同事" width="100%">
</p>

### 还能做什么

- **专业员工**：给常用的角色（比如写文案的、剪视频的）设好性格和技能，还能让它把做过的经验攒下来。
- **共用记忆**：在设置里打开后，几个 AI 会记住同一份关于你的信息，不用每个都重新交代。
- **批量打分**：给一批文字、图片打分，帮你挑出合适的；用 Gemini 打分时，音视频和 PDF 也可以。
- **语音**：把 AI 之间的对话读给你听，需要你自己的 ElevenLabs 或 MiniMax 密钥。

专业员工、通用记忆（即上面的共用记忆）、批量打分和语音播报是内置的可选扩展，新安装默认关闭，在「设置 → 扩展」里按需打开。以前用过的会自动保持开启，已有记录不受影响。

## 🚀 安装

### macOS 和 Windows

**先准备好：**

- 至少一个已经装好、登录过的 AI 编程助手，支持哪些见[下面的列表](#-支持哪些-ai-助手)。想让它们分工合作，就要两个或更多。
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/)，AGN 安装和更新时会用到的小工具。没装过的话，点开链接照着装，或者让你的 AI 助手帮你装。

**然后：**

1. 到[下载页](https://github.com/TimWongUp/agentnave/releases/latest)下载安装包：Mac 选 `.dmg` 结尾的文件，Windows 选 `.exe` 结尾的文件。
2. 打开 AgentNave，按提示选好你在用的 AI 助手，其他的它会自动装好。
3. 重新打开你的 AI 助手，如果它问要不要信任 `agentnave`，点信任。WorkBuddy 要自己到「自定义连接器 › MCP 服务管理」里点「信任」。然后说一句试试：

   ```text
   用 AgentNave 让两位员工各自回答一遍：这个项目是做什么的？
   ```

### Linux，或者不想装小程序

不装桌面 App 也可以直接以 STDIO MCP 冷启动：在 `v1.22.1` 之后的版本中，缺失 `members.json` 时服务会只读探测本机 `PATH` 中已安装的受支持 CLI（不写配置文件，也不假设已登录，`list_members()` 会返回 `providers`、`discovery` 与 `login_verified: false` 标注），你可以直接显式指定 `provider` 派活或显式传 `members` 开会。需要默认模型、分工工位或固定会议席位时，再用桌面 App 或 `agn-setup` Skill 配置。

**安装方式对比：**

- **长期使用（推荐，支持热更新链路）**：通过 `uv tool install` 安装固定启动器（公开发布到 PyPI 后可直接用包名；当前从 GitHub 标签安装）：
  ```bash
  # 当前版本从 GitHub 标签安装
  uv tool install --python 3.12 "git+https://github.com/TimWongUp/agentnave.git@v1.22.1"
  # 公开发布到 PyPI 后可改用：
  # uv tool install --python 3.12 agentnave
  ```
- **零安装快速试用（无自动热更新，适用于公开发布到 PyPI 后）**：
  ```bash
  uvx --from agentnave agentnave-mcp
  ```

**主流宿主最小 MCP 接入示例**（将 `/absolute/path/to/agentnave-mcp` 替换为 `$(uv tool dir --bin)/agentnave-mcp` 的绝对路径；公开发布到 PyPI 后试用也可用 `uvx --from agentnave agentnave-mcp`）：

- **Claude Code**：
  ```bash
  claude mcp add agentnave --transport stdio --scope user -- "$(uv tool dir --bin)/agentnave-mcp"
  ```
- **Codex CLI**：
  ```bash
  codex mcp add agentnave -- "$(uv tool dir --bin)/agentnave-mcp"
  ```
- **OpenCode**（需要 `v1.22.1` 之后的版本；`~/.config/opencode/opencode.json`）：
  ```json
  {
    "mcp": {
      "servers": {
        "agentnave": {
          "type": "local",
          "command": ["/absolute/path/to/agentnave-mcp"],
          "environment": { "AGENTNAVE_HOST": "opencode" },
          "timeout": 360000
        }
      }
    }
  }
  ```
- **通用 JSON 宿主**（`mcpServers` 格式）：
  ```json
  {
    "mcpServers": {
      "agentnave": {
        "command": "/absolute/path/to/agentnave-mcp",
        "args": []
      }
    }
  }
  ```

也可以直接把下面这句话发给你的 AI 助手，它会照着文档装好：

```text
按照 https://github.com/TimWongUp/agentnave/blob/v1.22.1/docs/installation.md 帮我安装 AgentNave v1.22.1
```

没有桌面的 Linux 服务器，请看[无头 Linux 指引](docs/linux-headless.zh.md)。

### 更新

在小程序里点「更新」，再按提示重新连接你的 AI 助手。

> **还在用 v1.19.0 或更早的版本？** 不要直接更新到最新版。先把手上的任务做完或停掉，装 [v1.19.1](https://github.com/TimWongUp/agentnave/releases/tag/v1.19.1) 过渡，确认里面没有没做完的事，再更新到最新版。跳过这一步可能中断任务、丢失没保存的内容。手动安装的更新步骤见[升级说明](docs/installation.zh.md#升级修复与回滚)。

## 👀 支持哪些 AI 助手

| 角色 | 支持 |
| --- | --- |
| **主管**（跟你聊天的） | Claude 桌面端、Claude Code、Codex CLI、CodeBuddy Code、WorkBuddy 桌面端、Grok CLI、Antigravity、Pi、DeepSeek Harness、ZCode、OpenCode、Hermes、Grok Bot（仅 Linux） |
| **员工**（帮忙干活的） | Claude Code、Codex CLI、CodeBuddy Code、Grok CLI、Antigravity CLI、Pi Coding Agent、DeepSeek Harness、ZCode、OpenCode、自定义 ACP CLI（`acp.json`） |

## ❓ 你可能想问

**要另外花钱吗？** AGN 免费开源。员工用的是你自己的账号，会消耗你在各家的额度，派得越多用得越快。

**只读任务会改文件吗？** `access="read"` 要求员工只读，允许运行检查和测试。它不改变原生权限，也不提供操作系统沙箱。AGN 会尽量在结束时对比 Git 工作树和 HEAD，在回执 `warnings` 中提示变化。忽略文件不计，非 Git 目录或本服务有并发写任务的同一工作树会跳过。告警不判定是谁改的，也不改变任务结果。

**安全吗？** 员工默认可以直接改文件、运行命令，不会每一步都问你。不放心的话，可以在小程序里把 Claude Code、Codex、Grok 和 Antigravity 的权限改成「自动」，明显危险的操作会被拦下，或者先问主管（Claude Code 在部分电脑或账号上用不了，仍会完全放开）；其他几家暂时不能调。AGN 不会把员工关在隔离环境里，重要的文件请先备份。

**聊天记录存在哪？** AGN 的任务和会议记录存在你自己电脑的 `~/.agentnave/` 文件夹里，记忆和专业员工放在旁边的 `~/.agentnave-memory/` 和 `~/.agentnave-bots/`。派给员工的内容会发给对应的 AI 公司，跟你平时直接用它们一样。

**关掉主管的窗口会怎样？** 还在干活的员工会停下来，已经保存的记录不会丢，之后可以接着聊。

**它是怎么工作的？** AGN 是一个装在你电脑上的 MCP 服务，MCP 是 AI 助手连接外部工具的通用方式。AGN 只负责启动员工、把结果带回来，任务怎么拆、交给谁，由主管决定。MCP 工具见[会话与审核](docs/studio.zh.md)，项目经验的用法见[专业员工](docs/specialists.zh.md)。技术细节见[架构说明](docs/context/architecture.md)。

## 🤝 参与贡献

欢迎提 Issue 和 Pull Request，开发说明见 [CONTRIBUTING.md](CONTRIBUTING.md)。发现安全漏洞请不要公开发 Issue，按 [SECURITY.md](SECURITY.md) 私下报告。

## 🙏 致谢

- [magpie](https://github.com/yetone/magpie)（MIT）：托盘查看会话的思路、读取 Claude／Codex 会话记录判断主管所在应用的做法，以及 Claude 交互终端（`claude_tui`）的兼容加固与运行中实时引导的粘贴前缀／转录队列确认做法。
- [T3 Code](https://github.com/pingdotgg/t3code)（MIT）：Antigravity ACP（`agy_acp`）协议驱动、后台唤醒判定、并发 `session/prompt` 实时引导与避坑实践，Pi RPC 模式（`pi_rpc`）运行中插话的排队确认、压缩期扣住与停止前清队列做法，不支持插话的 CLI 停轮重发的做法，以及 bot、干净账号与各 CLI 换配置目录时的登录隔离做法。
- [Orca](https://github.com/stablyai/orca)（MIT）：bot 与干净账号设计，以及实时引导与轮后排队分离、当前回合历史落盘的交互语义。
- [DS-Bot](https://github.com/Fei-Craft/DS-Bot)（Apache-2.0）：bot 预设、长期会话与单向派活叫醒设计参考。
- [LobeHub Icons](https://github.com/lobehub/lobe-icons)（MIT）：CLI 图标。

## 📄 许可证

AgentNave 以 [MIT 许可证](LICENSE)发布。

<!-- mcp-name: io.github.timwongup/agentnave -->
