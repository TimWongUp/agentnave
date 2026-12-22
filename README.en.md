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

**AgentNave is a local MCP server.** The Agent you already use (Claude Code, Codex, …) becomes the supervisor and hands work to the other CLIs installed on your machine. The tray App is the visual side of that server, not an agent, and you don't chat in it: you keep talking to your supervisor, while the App handles the settings and works as a small office where you can see who is working, who is in a meeting and what everyone said, and listen in too.

## 🎬 Live demo

<p align="center"><img src="docs/assets/readme-demo.gif" alt="AgentNave live demo: the supervisor brings seven CLI workers into a meeting, with video characters, for two parallel rounds, then the supervisor sums up" width="100%"></p>

## ✨ Highlights

### 🧑‍💼 One supervisor, a whole office of CLIs

13 hosts can be the supervisor and 9 CLIs can be workers, all driven through the same tools. Each CLI keeps its own login and configuration, and you can pick up any past conversation later.

### 👯 Private tasks and meetings

Send one worker a task and the result goes back only to the supervisor. Enable Fleet mode for a task to assign each deliverable to a team lead. Meetings remain separate. Bring 2–7 workers into a meeting: by default two parallel rounds, where everyone proposes on their own, then revises after reading all the answers, and the supervisor sums up. Add a serial round to finish in turns. With review on, the supervisor decides for each answer whether it is published or kept private; other seats never see a private answer. The `start_agent` tool handles private dispatch, and one call can carry up to eight tasks; when specialists are configured under Settings → Specialists (`bots.json`), the server also publishes `start_bot` on demand: a specialist's identity, persona and profile stay the same across clients, accounts and models; creating one takes a name, a description and its own seat, and it can bind `SKILL.md` references from existing skill libraries (verified before launch; missing or unreadable refs block). Specialist experience is scoped by project: switching projects carries only verified reusable methods (`methods.md`), project observations stay in that project (`projects/<key>/logs/`, shared across worktrees of the same Git repository), unknown projects are neither guessed nor written to, and legacy unscoped records stay read-only for lookup. With the decision model picking seats, one request matches both normal seats and specialists (non-T3 `start_agent` launches a matched specialist directly; T3 `recommend_seat` only recommends without starting and returns mutually exclusive per-item `target`, `start_bot`, or blocked results, never carrying local specialists or memory to remote machines; failures or blocks never fall back to normal seats). With manual selection, the supervisor selects from specialist summaries and calls `start_bot`. Each specialist runs only on its own seat (CLI, account and model, with optional fallbacks), fully apart from ordinary seats, and cannot be dispatched until one is set. The default account needs no extra sign-in and all eight CLIs work; it brings your global rules, memory and MCP servers along, so choose an isolated environment to keep them apart. The client, account and model an older version bound to a specialist are its own seat as they stand. Whether the server attaches general memory depends on whether the host that started the worker has memory enabled. A dispatched worker cannot dispatch further.

Use `forward` with `start_agent` or `start_bot` to pass task or meeting results as data. You can also combine it with `session_id` when resuming.

### 🏢 An office you can see

Desks, the meeting room and every conversation at a glance, and the menu bar shows who is working at any time. Select “Show more” on a long message to open its full text. Characters follow the model family, or upload your own set. When a host exits, the tasks it started are cancelled and its meeting seats are marked absent for that round; if the service itself is killed before it can clean up, they show as interrupted the next time you open the app. Orphaned tasks never stay running forever.

### 💬 Chat stays in the host; legacy data is kept locally

From v1.20.1 on, you chat in your host. The tray no longer opens, resumes or hands over CLI chat terminals, and the Bot coaching terminal, the steward and its Bot proposals, all legacy Bot room UI paths in the office (including steward, room lists, search, old links and state restoration), team rosters and multi-level dispatch are removed, with no new UI entry opened. The account sign-in terminal stays.

Still available: ordinary office tasks, meetings and workspaces, background workers through `start_bot` (with their existing persona and memory), dispatch through `start_agent`, history import on the Memory page, memory dreaming (independently pick a configured local client, account, text model and optional reasoning effort under Settings → Memory; auto-organize is off by default and runs incrementally in the background when idle once enabled, with manual run tucked under Advanced; verified on an isolated working copy for `[stated]` protection and concurrent edits before landing, with non-leaking journals under data root `dreams/`), and cross-host workspace handover. Existing workers, legacy bindings and old folders are kept; a new worker no longer needs a client or account configured first.

**Legacy data kept**: local history of old Bot rooms, existing worker and steward assets, the history-cleanup exemption for old rooms and service wrap-up compatibility remain preserved locally, though the office no longer shows old Bot or steward rooms. The steward cannot be dispatched. Native sessions from earlier embedded terminals still belong to each CLI; use that CLI's own resume to continue them.

### 🎧 An office you can hear

Click Listen and the App reads a meeting, a private chat or a whole workspace aloud, for 1 hour by default, then stops on its own. Each meeting or private chat is an album, and clicking the speaker jumps to the message being read. Voice uses your own ElevenLabs or MiniMax key, and message text is sent to the cloud engine you choose.

### 🙋 The supervisor answers prompts

Claude runs interactively, so its sessions can be resumed in Claude Code. Permission prompts, questions and plan confirmations go to the supervisor, so you don't have to sit and watch. CLI permission tiers default to full access; the App can switch them to automatic approval.

### 🧭 Seats and review

Pick models for the easy and hard tiers of general exploration and execution in the App (a medium tier can be added), then add custom seats from a blank card or a preset such as interface work, writing or web research. You can edit the name, duty and models for each tier. Each task specifies its own access. Auto-use specialists is on by default and matches configured specialists by responsibility. Turn it off to use specialists only when you name them. By default the supervisor names a seat. Setting "Who picks seats" to the decision model lets the service send task briefs to the configured model to assess role and difficulty together. Both pickers share one catalog. Random selection within a tier draws each dispatch on its own by each candidate's weight (1–10) and also applies to T3, while image and review seats always keep their saved order. You can add several image seats, each with its own editable name and duty (such as an art style) and no difficulty level. The selected CLI’s conversation model calls its own image service. You can also add a [review before merging](skills/agentnave-review/SKILL.md): how much review a change gets depends on its risk, reviewers read but never edit, and their conclusions are kept as a record.

### 🧠 Memory and dreaming

Configure dreaming under Settings → Memory: directly pick a configured local client, account, specific text model and optional reasoning effort (native default when unset), reusing the existing model picker without requiring or altering any office seats. Background idle auto-organization is off by default; once enabled, it reuses the tray poll loop to organize incrementally when idle (skipping sessions active within the last 2 hours, batching after 6 hours with at least 3 new idle sessions or falling back after 24 hours with 1, and looking back up to 7 days since enabled), while manual “Organize now” lives under Advanced and shares the same selection. Existing legacy seat-only settings remain compatible under their original permissions and execution source and are clearly labeled as legacy until re-selected (the UI no longer offers seat picking, and saving a new direct selection atomically removes `seat`); if a legacy or direct choice is unavailable, the App reports it explicitly without substituting or falling back. Each run asks the service for a plan and then works through it one item at a time, listing only items with new unprocessed sources or pending recovery commits (general memory is omitted when there are no new sources, making zero model calls), plus one per specialist project scope with new material, each in its own context and strictly serial; if one item's result is unknown, the run stops there with no queueing or retries. General memory tracks processed messages incrementally via message-level watermarks and is validated by the service before landing, keeping the user's own words protected with transparent history and undo in the tray; with "Backfill project lessons" turned on (off by default; manual and automatic runs both follow it), an unrecorded project pitfall from a session in a Git repository is also deduplicated against that repo's docs and written directly to `<main worktree>/docs/lessons.md` without staging or committing, leaving it for the next session in that repo; when off, no repository is read or written. These changes show in their own folded block on the memory page, apart from general-memory activity and records. Specialist experience is written only by the local service, the model only submits proposals, and observations that cannot be verified stay in the project log. Dream journals live under the data root `dreams/`, and preview builds neither run nor write.

### 📊 Batch scoring

The supervisor can hand a batch of text (inline or via a local JSONL manifest file `items_path`) or local images to the source you chose under Settings → Orchestration & seats → Decision model with the `score` tool (local audio, video and PDF go to Gemini only, uploaded for scoring and deleted afterwards; local media files are recognized by their header, manifests require strict JSONL item records, and AgentNave's own data and system credential directories are never read). While the decision model is ready, connected hosts get the `agentnave-score` Skill, which teaches agents how to split checks and set thresholds: yes/no, single-choice and score checks, thresholds that sort each object into kept, dropped or needs review, and an optional top N. The tray's Scoring page shows each task read-only: a grid that fills in object by object, per-check bars for the open object, a histogram of the main score with a threshold slider (dragging only re-filters the page, nothing is scored again), and the top N; a scored video plays right on the page, with a seekable progress bar.

### 🤝 Continue in another chat

Tell the supervisor to hand this chat over, then say take over in a new chat. If quota ran out before a note could be written, the new supervisor can take over that host's session.

### 🧹 The App handles the chores

On first launch the App installs the local service, and a two-step guide over the office walks you through choosing the apps you use (installing the service, connecting them, and enabling task execution in one step) and picking how they collaborate; models follow each CLI’s own settings for now, and Settings → About opens the guide again. Connecting an app installs its Skills and enables task execution (you can toggle it off without losing saved model settings). CLIs with a new version update in one click, and missing ones come with the official install command. The App and the local service update inside the App (starting with v1.19.1, before replacing the service or App, new work is paused while in-flight tasks, approvals, queues, unread results, embedded terminals, and connected hosts are checked; unsettled or unverified hosts defer the update with wrap-up steps, and a failed App install after a service upgrade keeps new work paused across restarts until retried but does not restore interrupted tasks or unsaved output; this automatic check covers only tray updates and managed processes and connections under the active data root—manual installs, instances using a different `AGENTNAVE_DATA_DIR` or unmanaged processes must be wrapped up manually; upgrading from builds before v1.19.1, skipping versions, or force-quitting may still interrupt in-flight tasks and lose unsaved output; see [Upgrading from an older version](#upgrading-from-an-older-version)), old workspaces and the isolated directories workers leave behind clear in one click, and history cleans up after the number of days you set.

## 👀 Who can be the supervisor, who can be a worker

| Role                                                | Supported                                                                                                                                     |
| --------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| **Supervisor** (connects to AgentNave and hands out work) | Claude desktop app, Claude Code, Codex CLI, CodeBuddy Code, WorkBuddy desktop app, Grok CLI, Antigravity, Pi, DeepSeek Harness, ZCode, Hermes, Grok Bot (Linux only) |
| **Worker** (the CLI that gets the work)           | Claude Code, Codex CLI, CodeBuddy Code, Grok CLI, Antigravity CLI, Pi Coding Agent, DeepSeek Harness, ZCode                                   |

A host never sends a single task to its own CLI, though its CLI can take a seat in a meeting.

When both a desktop bundled and a standalone Codex CLI are detected, select the CLI source under Settings → Apps → Codex → Advanced. Automatic uses the bundled CLI first. If a selected installation is unavailable, dispatch fails instead of switching to the other one.

Antigravity workers run over ACP with agy 1.5.1 or later. Full access is the default. Auto lets agy ask the supervisor for approval when needed, and both tiers relay native questions.

Under Settings → Apps, the Claude Code, Codex and Antigravity details can add isolated environments (formerly clean accounts): the App only makes a clean configuration folder, with no connection, rules, Skills, general-memory block or write access to the memory root, which you sign in to once in the terminal it opens. A clean account spends the quota of the account you pick, the seats of several specialists can use the same environment without signing in again (registered does not mean signed in, and adding a duplicate for the same origin account warns you), and seats and meeting members can choose it, its name marked “· clean” (Antigravity is not offered on Windows, and signs in only with the Google account you normally use). The default accounts of these three CLIs can take a display name too, shown in the account lists, terminal titles and seat pickers. Any directory write access old versions added to a clean account has no per-entry ownership record: it is kept as-is with a warning and never revoked automatically.

Grok Bot connects only on Linux, not through the macOS or Windows App, and its model and sessions can't be read back. See the [headless Linux host guide](docs/linux-headless.md) (in Chinese).

Result delivery adapts to each verified host environment: connections that negotiate MCP Tasks run `wait` as a wait task (whether the host backgrounds it or opens a new turn depends on the host UI and environment); interactive Claude Code terminal sessions with auto-backgrounding enabled use the 1500s long wait window; non-T3 interactive Antigravity CLI and macOS `Antigravity.app` (`>= 2.40.1`) use background `wait` (and return immediately from `start_agent(wait=true)` with background `wait` guidance instead of blocking the foreground) when `tools.wait.background="always"` is verified, and reuse the 1500s window when a sufficient `timeoutSeconds` (not modified after host startup) is also verified; non-T3 Grok CLI, CodeBuddy interactive CLI, and macOS DeepSeek Harness desktop self-wake via the read-only `inbox_watch` background command after process-chain, version, and background checks pass, then collect results with `wait(0)`; other hosts or unverified environments (including disabled backgrounding, non-interactive runs, or Hermes via its shared gateway) fall back conservatively to foreground `wait`. When gathering a whole batch makes sense (such as parallel exploration or comparison), use `start_agent(wait=true)` to wait right away in one call (saves a round-trip on Claude Code/Codex, and on verified background-watch hosts returns immediately with the `--gather` watch command without blocking) or pass `gather=true` to `wait` after `wait=false` (preferred on Antigravity where only `wait` runs in the background, or when working first / mixing dispatches): normal completions of some tasks do not wake you, and it wakes once when everything ends, a decision is needed, or something fails or blocks; for mixed runs or execution tasks with uneven durations, use plain `wait` to handle each result as it arrives. When a worker has written its reply but leaves a background task running for 6 minutes, you get one reminder with a preview of the written reply, so you can decide whether to keep waiting or cancel and settle.

By default, `wait` returns full replies within its 8,000-byte response budget. Longer replies are saved as Markdown attachments, with a summary and section line ranges when space allows. The receipt marks derived summaries and omits the table of contents when it does not fit.

## 🎀 Meet the team

<p align="center">
  <img src="docs/assets/readme-cast-en.webp" alt="The thirteen office characters: Claude, GPT, Gemini, Grok, DeepSeek, GLM, Qwen, Kimi, MiniMax, Hunyuan, Doubao, Muse and the Newcomer" width="100%">
</p>

Characters follow the **model family**, not the CLI: run GPT through Codex CLI and the little dragon girl shows up. A model
without a character of its own is covered by the Newcomer. Under Settings → Characters you can switch between CSS characters and video packs, or replace a model family's CSS character with your own set; see the [custom CSS characters guide](docs/custom-characters.md) (in Chinese).

## 🚀 Quick start

You need [`uv`](https://docs.astral.sh/uv/), Git and at least one CLI that is already signed in. AgentNave does not
install or sign in to CLIs for you.

### Option 1: the tray App (macOS and Windows, recommended)

1. Download the installer from [Releases](https://github.com/TimWongUp/agentnave/releases/latest): on macOS, `AgentNave_<version>_universal.dmg`, dragged into Applications; on Windows, `AgentNave_<version>_x64-setup.exe`.
2. Open the App. It installs the local service on its own; then follow the two-step guide that opens over the office to connect your apps and choose how they collaborate. The companion Skills are installed when you connect.
3. Back in your host, try:

   ```text
   Use agentnave to have two workers each answer: what does this repository do?
   ```

The App's interface is available in English and Chinese; choose it under Settings → General.

To build and switch to a merged commit locally, use the [macOS install and rollback script](docs/installation.md#local-macos-builds).

### Option 2: manual install (Linux, or without the App)

The paired release is **`v1.22.1`**; install both the runtime and the Skill from that tag:

```bash
uv tool install --python 3.12 "git+https://github.com/TimWongUp/agentnave.git@v1.22.1"
```

v1.19.1 starts providing an update preflight. The first tray upgrade from v1.19.0 or an older build still runs the old updater, so finish in-flight work by hand first. Tray updates run the preflight automatically; manual installs, manual version skips, another data root and unmanaged processes are not covered and must be wrapped up by hand. A failure does not restore interrupted tasks or unsaved output. Reconnect MCP after upgrading. Upgrading from a version before v1.19.0 still requires the [v1.19.0 upgrade notes](docs/releases/v1.19.0.md). v1.19.1 keeps the old Bot, steward and room entries; before moving to v1.22.1, see [Upgrading from an older version](#upgrading-from-an-older-version), the [v1.22.1 release notes](docs/releases/v1.22.1.md), the [v1.21.0 release notes](docs/releases/v1.21.0.md), the [v1.20.3 release notes](docs/releases/v1.20.3.md) and the [v1.20.1 release notes](docs/releases/v1.20.1.md).

Then follow the [installation guide](docs/installation.md) to register the MCP server, install the
[agentnave-manager](skills/agentnave-manager/SKILL.md) (or [agentnave-meeting](skills/agentnave-meeting/SKILL.md) for the Meetings only preset) and [agentnave-handover](skills/agentnave-handover/SKILL.md) Skills and verify both. The guide is written for Agents, so you
can hand it straight to yours and let it check and install. **Headless Linux (no App)**: bots such as Grok Bot that run on Linux
and connect only as an MCP connector load the [agentnave-setup](skills/agentnave-setup/SKILL.md) Skill (in Chinese) to handle
first-time setup, upgrade checks, migration repair and config changes; config file details are in the [headless Linux host guide](docs/linux-headless.md) (in Chinese).

Task and meeting history lives in `~/.agentnave/` (or the directory set by `AGENTNAVE_DATA_DIR`). Each CLI's login,
configuration and native sessions stay with that CLI.

### Upgrading from an older version

v1.19.1 is the transition release: it can still work through old rooms, and it checks for unsettled work before an update from the tray. To move to v1.22.1, go in this order:

1. **On v1.19.0 or older**: don't use the in-App update to jump straight to the latest version. Finish in-flight work by hand, then download and install the transition release from the [v1.19.1 release page](https://github.com/TimWongUp/agentnave/releases/tag/v1.19.1).
2. **Wrap up in v1.19.1**: answer approvals and questions, collect results, let room turns and child tasks finish (or cancel them), drain queued messages, and close chat, coaching and sign-in terminals. If you want to create a Bot from a steward proposal card, do it now.
3. **Upgrade**: update to v1.22.1 and reconnect MCP when prompted. The first time you save a specialist or relocate the specialist root in Memory settings, the App verifies that the local service and all connected hosts report `bots_version: 3`, then upgrades `bots.json` to v3 (with a required top-level `root`, defaulting to `~/.agentnave-bots`; it cannot overlap or nest with the general memory root, defaulting to `~/.agentnave-memory`). Older v1/v2 files remain readable without auto-upgrading, cannot write new project observations or run imports until upgraded, and older versions (including v1.19.1 and v1/v2-only builds) reject v3 writes. During an upgrade or root switch, `bots-migration.json` pauses specialist writes and new starts, and original folders are kept intact; if interrupted, restarting the tray verifies and recovers or rolls back the copied items. After moving to v3, do not treat the kept original folder as the latest copy when rolling back.

Manual installs have no automatic check, so verify step 2 yourself. Skipping the transition release, installing over the App by hand or force-quitting may interrupt in-flight tasks and lose unsaved output. The upgraded version only shows those tasks as interrupted, along with the history already saved: they don't write anything back, restore old calls or dispatch again on their own. Dispatch again if you need to continue.

## 🚢 Fleet mode

Ordinary tasks remain one-way by default. Select [agentnave-fleet](skills/agentnave-fleet/SKILL.md) or ask for Fleet mode to have the supervisor assign deliverables to team leads for the current task. Only user-named specialists, remote tasks and image seats go directly through the supervisor. Each team lead decides whether to delegate within the brief and owns implementation, required independent review, rework, rechecks and acceptance. Reviewers use fresh read-only sessions. Reviewers, workers and specialists cannot delegate further. The supervisor verifies the artifacts, review records and checks.

The supervisor sets `swarm_role="sub_boss"` on a task in `start_agent` or T3's `recommend_seat`. T3 uses native delegation. Other hosts require active task orchestration. Their team leads use the current controlled channel, whose token binds group, directory and access limits. Waiting releases run and account slots. Results and questions travel up one tier at a time. Task views retain invocation and lineage fields and may expose `swarm_phase` and `swarm_pending_asks` for the tray.

## 🧭 Who decides what

AgentNave only sends the work out, looks after the processes and brings the results back intact. How to split a task,
whom to ask and whether to double-check stay with the supervisor, who already has the full context.

| AgentNave                                | The supervisor                               |
| ---------------------------------------- | -------------------------------------- |
| Starts and stops each CLI                | Plans and splits the work              |
| Sees tasks through, leaves no strays     | Picks who does it and with which model |
| Brings the results back intact           | Decides how many at once and any review |
| Keeps task and meeting records           | Decides whether to retry a failure     |
| Runs the rounds of a meeting             | Who answers, in what order, how well   |

By default AgentNave runs a dispatched CLI with full access. When Claude runs interactively or Antigravity runs over ACP, the supervisor answers the prompts
that still need one. The App can switch a CLI to automatic approval. AgentNave has no
command line for people: you just talk to the supervisor.

<details>
<summary>🔒 What happens to tasks, and security</summary>

When the host closes, AgentNave stops any worker still running. The saved records stay, and saved meetings and past conversations can continue later.

**AgentNave is not a sandbox.** It looks after processes, and what a worker can do depends on each CLI's own permission settings. When you need strict isolation, use isolation at the operating-system level.

</details>

<details>
<summary>🛠️ Development and verification</summary>

These checks are for a development checkout, not the `uv tool` installation above. See
[CONTRIBUTING.md](CONTRIBUTING.md) for the complete workflow.

```bash
uv sync --locked --all-groups
uv run ruff format --check .
uv run ruff check .
uv run pyright
uv run pytest
```

</details>

## 🤝 Contributing

Contributions are welcome through GitHub Issues and pull requests; see [CONTRIBUTING.md](CONTRIBUTING.md) for the
workflow and validation requirements. Do not report security vulnerabilities in a public Issue: follow
[SECURITY.md](SECURITY.md) to use the repository's private reporting channel.

## 🙏 Acknowledgements

- [magpie](https://github.com/yetone/magpie) (MIT): viewing sessions from the tray, reading Claude and Codex session records to tell which app a supervisor chats in, and Claude interactive TUI (`claude_tui`) compatibility hardening plus busy-mode paste prefixing and transcript queue acknowledgement for live steer.
- [T3 Code](https://github.com/pingdotgg/t3code) (MIT): Antigravity ACP (`agy_acp`) protocol driving, background wakeup tracking, concurrent `session/prompt` live steering and edge-case mitigations, Pi RPC mode (`pi_rpc`) live-steer queue acknowledgement, holding messages during compaction, and clearing the queue before stop, restarting the turn to steer CLIs without live steer, as well as bots, clean accounts, and login isolation when swapping CLI config directories.
- [Orca](https://github.com/stablyai/orca) (MIT): bot and clean-account design, plus separating mid-turn live steer from post-turn queueing and recording steers in the current turn's history.
- [DS-Bot](https://github.com/Fei-Craft/DS-Bot) (Apache-2.0): bot presets, long-lived sessions, and delegation that wakes the parent with results.
- [LobeHub Icons](https://github.com/lobehub/lobe-icons) (MIT): CLI icons.

## 📄 License

AgentNave is licensed under the [MIT License](LICENSE).
