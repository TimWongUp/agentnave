<p align="center">
  <img src="docs/assets/readme-banner-en.webp" alt="AgentNave: your Agent becomes the supervisor, with a whole office of CLI workers" width="100%">
</p>

<p align="center">
  <a href="README.md">简体中文</a> · <b>English</b>
</p>

<p align="center">
  <a href="https://github.com/TimWongUp/agentnave/releases/latest"><img src="https://img.shields.io/github/v/release/TimWongUp/agentnave?color=ff8fab&label=release" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/TimWongUp/agentnave?color=c9b8ff" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/MCP-STDIO-ffd27a" alt="STDIO MCP">
  <img src="https://img.shields.io/badge/python-3.12-8fd3b6" alt="Python 3.12">
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-9cc9ff" alt="macOS, Linux and Windows">
</p>

**AgentNave (AGN for short) gets the AI coding assistants on your computer to work together.**

You may have Claude Code, Codex and Grok installed, but use them one at a time. With AGN you still chat with just one of them. It becomes the **supervisor**, hands work to the others (the **workers**), and tells you the results when they finish.

Supervisors receive full worker reports by default. Reports may arrive in batches. A long report arrives in numbered parts, with the next call in `next`. Team leads receive the entire report in their wake-up message.

AGN also comes with a small desktop app that works like an office: open it to see who is working, who is in a meeting and what everyone said.

## 🎬 Live demo

<p align="center"><img src="docs/assets/readme-demo.gif" alt="AgentNave live demo: the supervisor brings seven CLI workers into a meeting, with video characters, for two parallel rounds, then the supervisor sums up" width="100%"></p>

## 💬 How to use it: just ask

There are no commands to learn. Talk to the AI assistant you already use:

| You say | What happens |
| --- | --- |
| "Have Codex check the code I just wrote" | The supervisor gives the job to Codex and tells you the result |
| "Get three AIs in a meeting to discuss this plan" | Three workers each give their view, read each other's answers and add to them, then the supervisor sums up |
| "Use Swarm mode to finish this feature" | The supervisor splits a big task among team leads, who each get their part done and checked |
| "Hand off this chat", then "take over" in a new chat | A different AI assistant picks up where you left off |

## ✨ Highlights

### 👯 Tasks and meetings

Send out up to 8 jobs at once, or bring 2–7 workers into a meeting. AIs from different companies think differently, so having them check each other is more reliable than asking just one. Claude Code and Antigravity also take their questions to the supervisor first, so you don't have to keep watch.

### 🐝 Swarm mode

Once a team lead finishes, the supervisor confirms the result before the lead arranges any required review.

### 🧭 Easy work and hard work go to different AIs

In the app, choose who does the easy work, who does the hard work and who checks code, and jobs follow your plan. You can also set backups: if an AI is out of quota when a job is handed out, the next one steps in.

In Settings → Review, enable reviews per app and choose reviewers separately for AgentNave and T3 Code. Both clients share two switches. “Decision model picks depth” uses the change title, description and line counts per file to choose review depth. Turn it off to let the supervisor decide. Until you change it, it follows “Who picks seats”. “Prefer a different model family” is on by default. Turn it off to use the first available reviewer in your saved order.

### 🏢 An office you can see

In any member’s conversation, each task bubble shows tool progress, interim output, the final result and delivery updates by turn. Details vary by CLI. The office is read-only. Send follow-ups and handle approvals in your original assistant.

Each AI has its own cartoon character that works at a desk and walks into meetings. Click one to read the full conversation. You can also [use your own characters](docs/custom-characters.md).

The office comes in three looks, which you can switch in Settings → General. Clockwork is a running clock with everyone standing in meshing gears. Tide is the sea: the supervisor sits on an island under tonight’s moon, and water runs out along channels to whoever is at work. Fan is thin circles and straight lines, with each team opening like a folding fan around its lead.

<p align="center">
  <img src="docs/assets/readme-cast-en.webp" alt="The thirteen office characters: Claude, GPT, Gemini, Grok, DeepSeek, GLM, Qwen, Kimi, MiniMax, Hunyuan, Doubao, Muse and the Newcomer" width="100%">
</p>

### Also included

- **Specialists**: give a role you use often, such as a copywriter or video editor, its own personality and skills, and let it build up experience from past work.
- **Shared memory**: turn it on in settings and your AIs remember the same things about you, so you don't have to repeat yourself.
- **Batch scoring**: score a batch of text or images to pick out the ones you want. With Gemini, audio, video and PDFs work too.
- **Voice**: hear the AIs' conversations read aloud. This needs your own ElevenLabs or MiniMax key.

Specialists, general memory (the shared memory above), batch scoring and voice playback are optional built-in extensions. They are off on a new install; turn on the ones you want in Settings → Extensions. Any you already use stay on, with their records intact.

## 🚀 Install

### macOS and Windows

**What you need first:**

- At least one AI coding assistant, installed and signed in; see [the list below](#-supported-ai-assistants). To have them work together, you need two or more.
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/), a small tool AGN uses to install and update itself. If you don't have it, follow the link or ask your AI assistant to install it for you.

**Then:**

1. Get the installer from the [download page](https://github.com/TimWongUp/agentnave/releases/latest): the file ending in `.dmg` for Mac, or `.exe` for Windows.
2. Open AgentNave and choose the AI assistants you use. It sets up the rest.
3. Reopen your AI assistant. If it asks whether to trust `agentnave`, choose Trust; in WorkBuddy, open 自定义连接器 (custom connectors) › MCP 服务管理 (MCP services) and click 信任 (Trust) yourself. Then try:

   ```text
   Use AgentNave to have two workers each answer: what does this project do?
   ```

The app is available in English and Chinese; choose under Settings → General.

### Linux, or without the app

You can also cold-start AgentNave directly as a local STDIO MCP server without the desktop app. In releases after `v1.22.1`, when `members.json` is absent, the server performs read-only `PATH` detection of supported local CLIs (without writing any config files or assuming CLIs are signed in; `list_members()` reports `providers`, `discovery`, and `login_verified: false`). You can dispatch tasks with an explicit `provider` or open meetings with explicit `members` right away, and configure default models, seats, or meeting rosters later via the desktop app or the `agn-setup` Skill.

**Install options:**

- **Long-term use (recommended, keeps the hot-update relay working)**: install a persistent launcher with `uv tool install` (use the package name once published to PyPI; install from the GitHub tag for now):
  ```bash
  # Install the current release from its GitHub tag
  uv tool install --python 3.12 "git+https://github.com/TimWongUp/agentnave.git@v1.22.1"
  # Once published to PyPI:
  # uv tool install --python 3.12 agentnave
  ```
- **Zero-install quick try (no automatic hot-updates; available once published to PyPI)**:
  ```bash
  uvx --from agentnave agentnave-mcp
  ```

**Minimal MCP setup for common hosts** (replace the launcher with the absolute path from `$(uv tool dir --bin)/agentnave-mcp`; once published to PyPI, `uvx --from agentnave agentnave-mcp` also works for quick trials):

- **Claude Code**:
  ```bash
  claude mcp add agentnave --transport stdio --scope user -- "$(uv tool dir --bin)/agentnave-mcp"
  ```
- **Codex CLI**:
  ```bash
  codex mcp add agentnave -- "$(uv tool dir --bin)/agentnave-mcp"
  ```
- **OpenCode** (requires a release after `v1.22.1`; `~/.config/opencode/opencode.json`):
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
- **Generic JSON hosts** (`mcpServers` format):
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

Or send this to your AI assistant and it will follow the full guide:

```text
Follow https://github.com/TimWongUp/agentnave/blob/v1.22.1/docs/installation.md to install AgentNave v1.22.1 for me
```

For a Linux server without a desktop, see the [headless Linux guide](docs/linux-headless.md).

### Updating

Click Update in the app, then reconnect your AI assistants when prompted.

> **Still on v1.19.0 or older?** Don't update straight to the latest version. Finish or stop your current tasks, install [v1.19.1](https://github.com/TimWongUp/agentnave/releases/tag/v1.19.1), make sure nothing is left unfinished there, then update to the latest version. Skipping this may interrupt tasks and lose unsaved output. For manual installs, see the [upgrade guide](docs/installation.md#upgrade-repair-and-rollback).

## 👀 Supported AI assistants

| Role | Supported |
| --- | --- |
| **Supervisor** (the one you chat with) | Claude desktop app, Claude Code, Codex CLI, CodeBuddy Code, WorkBuddy desktop app, Grok CLI, Antigravity, Pi, DeepSeek Harness, ZCode, OpenCode, Hermes, Grok Bot (Linux only) |
| **Worker** (the ones who help) | Claude Code, Codex CLI, CodeBuddy Code, Grok CLI, Antigravity CLI, Pi Coding Agent, DeepSeek Harness, ZCode, OpenCode, Custom ACP CLIs (`acp.json`) |

## ❓ Questions you may have

**Does it cost anything?** AGN is free and open source. Workers use your own accounts, so they spend your quota with each provider: the more you send out, the faster it goes.

**Can a read-only task change files?** `access="read"` instructs workers to avoid edits and allows checks and tests. It leaves native permissions unchanged and provides no OS sandbox. AGN makes a best-effort comparison of the Git working tree and HEAD before and after the task. It excludes ignored files and skips non-Git directories and checkouts with overlapping writers in this service. Changes appear in `warnings` without attributing them to the worker or changing the outcome.

**Is it safe?** By default, workers can change files and run commands without asking you each time. If you'd rather be careful, set the permissions of Claude Code, Codex, Grok and Antigravity to Auto in the app, so clearly dangerous actions are blocked or go to the supervisor first (on some computers or accounts Claude Code can't use it and keeps full access); the others can't be changed for now. AGN doesn't isolate workers from the rest of your computer, so back up important files first.

**Where are my conversations stored?** AGN keeps task and meeting records on your own computer, in the `~/.agentnave/` folder. Memory and specialists are next to it, in `~/.agentnave-memory/` and `~/.agentnave-bots/`. Whatever you send to a worker goes to that AI's provider, just as when you use it directly.

**What if I close the supervisor's window?** Workers that are still running stop. Saved records are kept, and you can continue later.

**How does it work?** AGN is an MCP server that runs on your computer; MCP is a common way for AI assistants to connect to outside tools. AGN only starts the workers and brings back their results. The supervisor decides how to split a task and who gets it. See [Conversations and review](docs/studio.md) for the MCP tools and [Specialists](docs/specialists.md) for how specialists use project experience.

## 🤝 Contributing

Issues and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). Please don't report security vulnerabilities in a public Issue; follow [SECURITY.md](SECURITY.md) to report them privately.

## 🙏 Acknowledgements

- [magpie](https://github.com/yetone/magpie) (MIT): viewing sessions from the tray, reading Claude and Codex session records to tell which app a supervisor chats in, and Claude interactive TUI (`claude_tui`) compatibility hardening plus busy-mode paste prefixing and transcript queue acknowledgement for live steer.
- [T3 Code](https://github.com/pingdotgg/t3code) (MIT): Antigravity ACP (`agy_acp`) protocol driving, background wakeup tracking, concurrent `session/prompt` live steering and edge-case mitigations, Pi RPC mode (`pi_rpc`) live-steer queue acknowledgement, holding messages during compaction, and clearing the queue before stop, restarting the turn to steer CLIs without live steer, as well as bots, clean accounts, and login isolation when swapping CLI config directories.
- [Orca](https://github.com/stablyai/orca) (MIT): bot and clean-account design, plus separating mid-turn live steer from post-turn queueing and recording steers in the current turn's history.
- [DS-Bot](https://github.com/Fei-Craft/DS-Bot) (Apache-2.0): bot presets, long-lived sessions, and delegation that wakes the parent with results.
- [LobeHub Icons](https://github.com/lobehub/lobe-icons) (MIT): CLI icons.

## 📄 License

AgentNave is licensed under the [MIT License](LICENSE).
