"use strict";
// Structured backend code -> native bilingual UI copy renderer (P1).
// Strictly scoped to backend codes/enums/IDs (never general page chrome or button labels).
{
  const AN = (window.AN ||= {});
  const L = (zh, en) => AN.L(zh, en);
  const plural = (count, zh, enOne, enOther) => AN.plural(count, zh, enOne, enOther);

  const str = (v) => (v == null ? "" : String(v).trim());
  const num = (v, fallback = 0) => {
    const n = Number(v);
    return Number.isFinite(n) ? n : fallback;
  };
  const INTERNAL_SOURCES = new Set(["tray", "data-root", "tray-preflight", "tray-private-service", "tray-dream"]);
  const withSource = (source, text) => {
    const s = str(source);
    if (!s || INTERNAL_SOURCES.has(s)) return text;
    return L(`${s}：${text}`, `${s}: ${text}`);
  };

  // ---- Voice platforms ----------------------------------------------------------------
  const VOICE_PLATFORMS = {
    chatgpt: () => L("ChatGPT 订阅", "ChatGPT subscription"),
    openai: () => "OpenAI",
    google: () => "Google Gemini",
    deepseek: () => "DeepSeek",
    moonshot: () => "Kimi",
    zhipu: () => L("智谱 GLM", "Zhipu GLM"),
    qwen: () => L("通义千问", "Qwen"),
    minimax: () => "MiniMax",
    volcengine: () => L("火山方舟（豆包）", "Volcengine Ark (Doubao)"),
    openrouter: () => "OpenRouter",
    siliconflow: () => L("硅基流动", "SiliconFlow"),
    magpie: () => "Magpie",
    custom: () => L("自定义 OpenAI 兼容", "Custom OpenAI-compatible"),
  };

  function voicePlatformName(id, fallback = "") {
    const key = str(id);
    const fn = VOICE_PLATFORMS[key];
    return fn ? fn() : (str(fallback) || key);
  }

  // ---- Skill catalog metadata ---------------------------------------------------------
  const SKILL_META = {
    "agn-review": () => ({
      title: L("独立评审", "Independent review"),
      description: L(
        "安排独立评审者只读复核代码改动、产出评审记录，并在修复后复核确认。",
        "Dispatches independent read-only reviewers to inspect code changes, write review logs, and verify fixes.",
      ),
    }),
    "agn-manager": () => ({
      title: L("主管协作", "Supervisor collaboration"),
      description: L(
        "指导主管按工位派发任务、组织多人会议、等待与收取结果。",
        "Guides the supervisor to dispatch tasks by seat, run group meetings, and wait for or collect results.",
      ),
    }),
    "agn-meeting": () => ({
      title: L("会议协作", "Meeting collaboration"),
      description: L(
        "仅启用多人会议编排模式时使用的精简协作指引。",
        "Streamlined collaboration guide for the meetings-only orchestration preset.",
      ),
    }),
    "agn-swarm": () => ({
      title: L("蜂群模式", "Swarm mode"),
      description: L(
        "将大任务拆给多位组长并行实现、独立评审并汇总交付。",
        "Splits large tasks across team leads for parallel implementation, independent review, and delivery.",
      ),
    }),
    "agn-handoff": () => ({
      title: L("工作区交接", "Workspace handoff"),
      description: L(
        "在不同主管或客户端之间交接当前工作区与上下文。",
        "Hands off the current workspace and context between supervisors or clients.",
      ),
    }),
    "agn-score": () => ({
      title: L("批量打分", "Batch scoring"),
      description: L(
        "使用决策模型对候选输出或方案进行结构化对比与打分。",
        "Uses the decision model to compare and score candidate outputs or options.",
      ),
    }),
    "agn-dream": () => ({
      title: L("记忆整理", "Memory organization"),
      description: L(
        "增量整理近期会话，产出通用记忆或专业员工方法的只读更新建议。",
        "Incrementally organizes recent sessions into read-only proposals for general memory or specialist methods.",
      ),
    }),
    "agn-setup": () => ({
      title: L("快速配置", "Quick setup"),
      description: L(
        "在无桌面 App 环境下协助初始化客户端、默认模型与工位配置。",
        "Helps initialize clients, default models, and seats without the desktop App.",
      ),
    }),
  };

  function skillMeta(skill) {
    const key = str(skill?.name);
    const fn = SKILL_META[key];
    if (fn) return fn();
    return {
      title: str(skill?.title) || key,
      description: str(skill?.description),
    };
  }

  // ---- Host display names & reopen instructions ---------------------------------------
  const HOST_REOPEN = {
    "host.reopen.t3_antigravity.app": () =>
      L("在 T3 Code 新建线程或重启 T3 Code", "Start a new thread in T3 Code or restart T3 Code"),
    "host.reopen.claude.daemon": () =>
      L("停止 Claude 后台服务，释放预热会话的旧连接；这会结束后台会话", "Stop the Claude background service to release old warm connections; this ends background sessions"),
    "host.reopen.claude.desktop": () =>
      L("完全退出 Claude 桌面端后重开，或结束并重开其中的 Code 会话", "Quit and reopen Claude Desktop completely, or restart its Code session"),
    "host.reopen.claude.cli": () =>
      L("退出当前 Claude Code 会话后重开，可用 claude --continue 接回", "Exit and reopen the current Claude Code session (use claude --continue to resume)"),
    "host.reopen.codex.daemon": () =>
      L("重启 Codex 后台服务；正在运行的后台或远程任务会中断", "Restart the Codex background service; running background or remote tasks will be interrupted"),
    "host.reopen.codex.app": () =>
      L("完全退出 Codex 或 ChatGPT 桌面端后重开", "Quit and reopen Codex or ChatGPT Desktop completely"),
    "host.reopen.codex.ide": () =>
      L("在编辑器命令面板运行 Developer: Reload Window，或完全退出并重开编辑器", "Run Developer: Reload Window from the editor command palette, or quit and reopen the editor"),
    "host.reopen.codex.cli": () =>
      L("退出当前 Codex 会话后重开，可用 codex resume 接回", "Exit and reopen the current Codex session (use codex resume to resume)"),
    "host.reopen.hermes.gateway": () =>
      L("重启 Hermes 网关；消息平台上的对话会短暂中断并重新连接", "Restart the Hermes gateway; messaging platform chats will briefly drop and reconnect"),
    "host.reopen.hermes.app": () =>
      L("完全退出 Hermes 桌面端后重开", "Quit and reopen Hermes Desktop completely"),
    "host.reopen.hermes.cli": () =>
      L("退出当前 Hermes 会话后重开", "Exit and reopen the current Hermes session"),
    "host.reopen.workbuddy.app": () =>
      L("完全退出 WorkBuddy 后重开", "Quit and reopen WorkBuddy completely"),
    "host.reopen.workbuddy.cli": () =>
      L("完全退出 WorkBuddy 后重开", "Quit and reopen WorkBuddy completely"),
    "host.reopen.antigravity.app": () =>
      L("完全退出 Antigravity 后重开", "Quit and reopen Antigravity completely"),
    "host.reopen.antigravity.cli": () =>
      L("退出当前 agy 会话后重开", "Exit and reopen the current agy session"),
    "host.reopen.pi.cli": () =>
      L("在 Pi 会话里输入 /reload，或重开 Pi", "Run /reload in the Pi session, or reopen Pi"),
    "host.reopen.codebuddy.cli": () =>
      L("退出当前 CodeBuddy Code 会话后重开", "Exit and reopen the current CodeBuddy Code session"),
    "host.reopen.grok.cli": () =>
      L("退出当前 Grok CLI 会话后重开", "Exit and reopen the current Grok CLI session"),
    "host.reopen.deepseek.app": () =>
      L("完全退出 DeepSeek Harness 桌面端后重开", "Quit and reopen DeepSeek Harness Desktop completely"),
    "host.reopen.deepseek.cli": () =>
      L("退出当前 dsh 会话后重开", "Exit and reopen the current dsh session"),
    "host.reopen.zcode.app": () =>
      L("完全退出 ZCode 桌面端后重开", "Quit and reopen ZCode Desktop completely"),
    "host.reopen.zcode.cli": () =>
      L("在 ZCode 新建会话或退出后重开", "Start a new session in ZCode, or quit and reopen it"),
    "host.reopen.opencode.cli": () =>
      L("退出当前 OpenCode 会话后重开", "Exit and reopen the current OpenCode session"),
  };

  function hostLabel(host) {
    if (!host) return "";
    if (typeof host === "string") return host;
    const display = host.display;
    if (display && typeof display === "object") {
      const base = str(display.base);
      const detail = str(display.detail);
      if (display.kind === "desktop" && base) return L(`${base} 桌面`, `${base} Desktop`);
      if (display.kind === "folder" && base && detail) return L(`${base}（${detail}）`, `${base} (${detail})`);
      if (display.kind === "account" && base && detail) return L(`${base}（${detail}）`, `${base} (${detail})`);
      if (display.kind === "t3" && base) {
        return detail
          ? L(`${base}（T3 Code · ${detail}）`, `${base} (T3 Code · ${detail})`)
          : L(`${base}（T3 Code）`, `${base} (T3 Code)`);
      }
      if (base) return base;
    }
    const id = str(host.id || host.mark);
    if (id === "workbuddy") return L("WorkBuddy 桌面", "WorkBuddy Desktop");
    if (id === "claude-desktop") return L("Claude 桌面", "Claude Desktop");
    if (id === "codex-desktop") return L("Codex 桌面", "Codex Desktop");
    if (id === "antigravity-desktop") return L("Antigravity 桌面", "Antigravity Desktop");
    return str(host.label);
  }

  function hostReopen(host, kind) {
    if (!host || !kind) return "";
    const code = host.reopen_codes?.[kind];
    if (code && HOST_REOPEN[code]) return HOST_REOPEN[code]();
    const id = str(host.id);
    if (id.startsWith("antigravity@t3-") && kind === "app") {
      return HOST_REOPEN["host.reopen.t3_antigravity.app"]();
    }
    const boss = str(host.boss || id.split("@")[0]);
    const derived = HOST_REOPEN[`host.reopen.${boss}.${kind}`];
    if (derived) return derived();
    return str(host.reopen?.[kind]);
  }

  function hostInstallMethod(entry) {
    if (!entry) return "";
    if (entry.kind === "install_script") return L("安装脚本", "Install script");
    return str(entry.label);
  }

  // ---- Structured code registry -------------------------------------------------------
  const CODES = {
    // HTTP / general
    "http.method_not_allowed": () => L("此操作只接受 POST", "This action requires POST"),
    "http.missing_action_header": () => L("缺少操作请求头", "Missing action request header"),
    "http.invalid_json": () => L("请求必须为 JSON", "Request body must be JSON"),

    // Host labels & reopen
    "host.workbuddy_desktop": () => L("WorkBuddy 桌面", "WorkBuddy Desktop"),
    "host.claude_desktop": () => L("Claude 桌面", "Claude Desktop"),
    "host.codex_desktop": () => L("Codex 桌面", "Codex Desktop"),
    "host.antigravity_desktop": () => L("Antigravity 桌面", "Antigravity Desktop"),
    ...HOST_REOPEN,

    // Stage projection
    "stage.unknown_supervisor": () => L("未知主管", "Unknown supervisor"),
    "stage.manager_forward": () => L("主管转发", "Forwarded by supervisor"),
    "stage.system": () => L("系统", "System"),
    "stage.absent": () => L("本轮缺席", "Absent this round"),
    "stage.review_pending": () =>
      L("待审核：请在主管对话中决定", "Pending review: decide in the supervisor chat"),
    "stage.error.owner_exited": () =>
      L("负责这次任务的进程已退出，已产出的内容仍保留", "The process running this task exited; existing output was kept"),
    "stage.error.server_restarted": () =>
      L("AgentNave 服务已重启，无法续接，已产出的内容仍保留", "AgentNave service restarted and cannot resume; existing output was kept"),
    "stage.status.failed": () => L("失败", "Failed"),
    "stage.status.blocked": () => L("受阻", "Blocked"),
    "stage.status.cancelled": () => L("已取消", "Cancelled"),
    "stage.status.interrupted": () => L("已中断", "Interrupted"),
    "stage.status.pending": () => L("等待中", "Pending"),

    // Voice errors
    "voice.extension_off": () =>
      L("语音播报扩展未开启，请先在「设置 → 扩展」开启", "Voice playback extension is off. Enable it in Settings → Extensions first."),
    "voice.unconfigured": () =>
      L("语音服务尚未配置，请先到「设置 → 语音播报」完成设置", "Voice service is not configured yet. Configure it in Settings → Voice first."),
    "voice.api_key_missing": () =>
      L("请先保存所选引擎的 API 密钥", "Save the API key for the selected voice engine first."),
    "voice.auth_failed": () =>
      L("语音服务密钥无效或无权限，请到「设置 → 语音播报」核对并重新保存 API 密钥", "Voice API key is invalid or unauthorized. Check and re-save it in Settings → Voice."),
    "voice.insufficient_balance": () =>
      L("语音服务余额不足或账单异常，请检查账户余额后再试", "Insufficient voice service balance or billing issue. Check your account balance and try again."),
    "voice.rate_limited": () =>
      L("语音服务请求过快或额度已用完，请稍后再试", "Voice service rate limit or quota reached. Try again later."),
    "voice.service_unavailable": (p) => {
      const status = str(p.status);
      return status
        ? L(`语音服务暂时不可用（${status}），请稍后重试`, `Voice service temporarily unavailable (${status}). Please try again later.`)
        : L("语音服务暂时不可用，请稍后重试", "Voice service temporarily unavailable. Try again later.");
    },
    "voice.network_error": () =>
      L("语音请求失败，请检查网络或代理", "Voice request failed. Check your network or proxy."),
    "voice.invalid_response": () =>
      L("语音服务返回了无效响应", "Voice service returned an invalid response."),
    "voice.request_failed": (p) => {
      const status = str(p.status);
      return status
        ? L(`语音服务请求失败（${status}），请检查语音设置后重试`, `Voice service request failed (${status}). Check your voice settings and try again.`)
        : L("语音服务请求失败，请检查语音设置后重试", "Voice service request failed. Check your voice settings and try again.");
    },
    "voice.unknown_engine": () => L("未知语音引擎", "Unknown voice engine."),
    "voice.no_voices": () => L("语音服务没有返回可用音色", "Voice service returned no available voices."),
    "voice.summary_key_missing": (p) => {
      const platform = voicePlatformName(p.platform);
      return platform
        ? L(`请先保存 ${platform} 的 API 密钥`, `Save the API key for ${platform} first.`)
        : L("请先保存摘要平台的 API 密钥", "Save the API key for the summary platform first.");
    },
    "voice.summary_model_missing": () =>
      L("请先选择摘要模型", "Select a summary model first."),
    "voice.chatgpt_not_signed_in": () =>
      L("请先登录 ChatGPT 账号", "Sign in to your ChatGPT account first."),
    "voice.summary_failed": (p) => {
      const detail = str(p.detail);
      return detail
        ? L(`摘要失败：${detail}`, `Summary failed: ${detail}`)
        : L("摘要失败，请检查语音摘要设置后重试", "Summary failed. Check your summary settings and try again.");
    },

    // Usage quota errors
    "quota.no_subscription": () => L("这个账号没有订阅额度", "This account has no subscription quota"),
    "quota.start_failed": () => L("无法开始查询", "Could not start quota check"),
    "quota.query_failed": () => L("查询出错", "Quota check failed"),
    "quota.no_data": () => L("CLI 没有给出额度", "CLI returned no quota data"),
    "quota.cli_spawn_failed": () => L("无法启动 CLI", "Could not start CLI"),
    "quota.cli_write_failed": () => L("无法向 CLI 写入请求", "Could not send request to CLI"),
    "quota.timeout": () => L("查询超时", "Quota check timed out"),
    "quota.antigravity_parse_failed": () =>
      L("CLI 没有给出额度（需要 agy 1.5.22 或更新版本）", "CLI returned no quota data (requires agy 1.5.22 or later)"),
    "quota.grok_not_logged_in": () => L("没有登录 Grok", "Not signed in to Grok"),
    "quota.grok_auth_unreadable": () => L("Grok 登录文件无法读取", "Could not read Grok sign-in file"),
    "quota.grok_expired": () =>
      L("Grok 登录已过期，打开一次 grok 就会续期", "Grok sign-in expired; open grok once to renew it"),
    "quota.grok_invalid": () =>
      L("Grok 登录已失效，打开一次 grok 重新登录", "Grok sign-in is invalid; open grok once to sign in again"),
    "quota.grok_network_failed": () => L("无法创建网络连接", "Could not create network connection"),
    "quota.grok_connect_failed": () => L("无法连接 Grok", "Could not connect to Grok"),
    "quota.grok_http_error": (p) => {
      const status = str(p.status);
      return L(`Grok 查询失败（HTTP ${status}）`, `Grok quota check failed (HTTP ${status})`);
    },
    "quota.grok_no_data": () => L("Grok 没有给出额度", "Grok returned no quota data"),

    // Dream status / reason / action codes
    "dream.status.no_changes": () => L("无改动", "no changes"),
    "dream.status.completed": () => L("已完成", "completed"),
    "dream.status.conflict": () => L("有冲突", "conflict"),
    "dream.status.failed": () => L("整理失败", "failed"),
    "dream.status.skipped": () => L("已跳过", "skipped"),
    "dream.status.recovered": () => L("已恢复写入", "recovered commit"),
    "dream.reason.no_new_sources": () => L("没有新增需要整理的内容", "No new sources to organize"),
    "dream.reason.no_new_observations": () => L("没有待整理的新观察，已跳过", "No new observations to organize; skipped"),
    "dream.reason.in_flight": () => L("已有记忆整理正在进行，请稍后再试", "Memory organization is already running; try again later"),
    "dream.reason.deferred_conflict": () => L("整理期间文件被其他操作修改，已保留待下次补写", "Files changed concurrently during organization; deferred to next run"),
    "dream.reason.batch_failed": () => L("记忆整理执行失败", "Memory organization failed"),
    "dream.reason.cancelled": () => L("整理被中断，未完成的会话不推进水位", "Organization was interrupted; unfinished sessions were not advanced"),
    "dream.reason.runtime_error": () => L("执行异常，未完成的会话不推进水位", "Execution error; unfinished sessions were not advanced"),
    "dream.reason.lock_timeout": () => L("目录锁超时，未修改", "Directory lock timed out; no changes made"),
    "dream.reason.assets_blocked": () => L("专业员工目录正被占用，请稍后再试", "Specialist directory is busy; try again later"),
    "dream.reason.timeout": () => L("整理超时", "Organization timed out"),
    "dream.reason.not_run": () => L("因前置异常未执行", "Not run due to an earlier issue"),
    "dream.adopt.completed": (p) => {
      const page = str(p.page);
      return page ? L(`已采纳提议并写入 ${page}`, `Adopted proposal into ${page}`) : L("已采纳", "Adopted");
    },
    "dream.adopt.in_flight": () => L("通用记忆正在整理，请稍后再试", "General memory is being organized; try again later"),
    "dream.adopt.already_adopted": () => L("该提议已经采纳过了", "This proposal was already adopted"),
    "dream.adopt.already_dismissed": () => L("该提议已忽略", "This proposal was already dismissed"),
    "dream.adopt.other_root": () => L("该提议属于其他记忆目录，无法在当前记忆目录采纳", "This proposal belongs to another memory directory and cannot be adopted here"),
    "dream.adopt.case_ambiguous": (p) => {
      const page = str(p.page);
      return L(`常驻页 ${page} 存在大小写歧义，未采纳`, `Always-loaded page ${page} has a case conflict and was not applied`);
    },
    "dream.adopt.page_missing": (p) => {
      const page = str(p.page);
      return L(`常驻页 ${page} 不存在或无法读取`, `Always-loaded page ${page} is missing or unreadable`);
    },
    "dream.adopt.duplicate": (p) => {
      const page = str(p.page);
      return L(`${page} 已有相同内容，无需重复采纳`, `${page} already contains this entry`);
    },
    "dream.adopt.target_mismatch": (p) => {
      const page = str(p.page);
      return L(`${page} 的目标行已变化或不唯一，无法安全采纳`, `Target line in ${page} changed or is no longer unique; cannot adopt safely`);
    },
    "dream.adopt.frontmatter": (p) => {
      const page = str(p.page);
      return L(`不能修改 ${page} 的 frontmatter`, `Cannot modify frontmatter in ${page}`);
    },
    "dream.adopt.stated_protected": (p) => {
      const page = str(p.page);
      return L(`${page} 目标行受 [stated] 保护，缺少用户原话依据`, `Target line in ${page} is protected by [stated] without direct user evidence`);
    },
    "dream.adopt.page_too_large": (p) => {
      const page = str(p.page);
      return L(`写入后 ${page} 将超过单页 1 MiB 上限，未采纳`, `Writing would exceed the 1 MiB limit for ${page}; not adopted`);
    },
    "dream.adopt.concurrent_edit": (p) => {
      const page = str(p.page);
      return L(`${page} 在采纳期间被修改，未写入`, `${page} changed while adopting; not written`);
    },
    "dream.dismiss.completed": () => L("已忽略该条提议", "Proposal dismissed"),
    "dream.dismiss.in_flight": () => L("通用记忆正在整理，请稍后再试", "General memory is being organized; try again later"),
    "dream.dismiss.already_adopted": () => L("该提议已经采纳过了", "This proposal was already adopted"),
    "dream.dismiss.already_dismissed": () => L("该提议已经忽略过了", "This proposal was already dismissed"),
    "dream.undo.completed": (p) => {
      const page = str(p.page);
      return page ? L(`已删除 ${page} 中的该条记忆`, `Deleted memory from ${page}`) : L("已撤销本次整理", "Run undone");
    },
    "dream.undo.in_flight": () => L("该次撤销操作正在进行中，请稍后再试", "Undo is already in progress; try again later"),
    "dream.undo.already_undone": () => L("该条记忆已经删除过了", "This memory was already deleted"),
    "dream.undo.nothing_to_undo": () => L("本次整理没有可撤销的改动", "No changes in this run can be undone"),
    "dream.undo.lesson_unsupported": () =>
      L("仓库经验不支持在此撤销，请在该仓库中手动编辑 docs/lessons.md", "Project lessons cannot be undone here; edit docs/lessons.md in the repository manually"),
    "dream.undo.page_missing": (p) => {
      const page = str(p.page);
      return L(`${page} 不存在或无法读取，无法删除`, `${page} is missing or unreadable; cannot delete`);
    },
    "dream.undo.page_too_large": (p) => {
      const page = str(p.page);
      return L(`还原后 ${page} 将超过单页 1 MiB 上限，已停止删除`, `Restoring would exceed the 1 MiB limit for ${page}; undo stopped`);
    },
    "dream.undo.concurrent_edit": (p) => {
      const page = str(p.page);
      return L(`${page} 在撤销期间已被修改`, `${page} was modified during undo`);
    },
    "dream.undo.not_adopted": () => L("该提议尚未采纳，无法删除", "This proposal has not been adopted yet"),
  };

  // ---- Update blockers ----------------------------------------------------------------
  const BLOCKER_RENDERERS = {
    pending_prompt: (count, source) => ({
      summary: withSource(
        source,
        plural(count, `${count} 条待处理的权限或提问审批`, "1 pending permission or prompt approval", `${count} pending permission or prompt approvals`),
      ),
      action: L("请先答复待处理的审批或提问，或取消对应任务", "Answer pending approvals or prompts, or cancel the tasks"),
    }),
    pending_ask: (count, source) => ({
      summary: withSource(
        source,
        plural(count, `${count} 个任务正在等待回复员工提问`, "1 task waiting for a reply to a worker question", `${count} tasks waiting for replies to worker questions`),
      ),
      action: L("请先答复员工提问，或取消对应任务", "Reply to the worker questions or cancel the tasks"),
    }),
    queued_turn: (_count, source) => ({
      summary: withSource(source, L("存在排队等待执行的后续消息", "Queued follow-up messages are waiting to run")),
      action: L("请等待排队消息处理完成，或取消排队", "Wait for queued messages to finish, or cancel them"),
    }),
    running_invocation: (count, source) => ({
      summary: withSource(
        source,
        plural(count, `${count} 个后台任务仍在运行中`, "1 background task is still running", `${count} background tasks are still running`),
      ),
      action: L("请等待运行中的任务结束，或显式取消", "Wait for running tasks to finish, or cancel them"),
    }),
    unread_result: (count, source) => ({
      summary: withSource(
        source,
        plural(count, `${count} 条已完成结果尚未收取`, "1 completed result has not been collected", `${count} completed results have not been collected`),
      ),
      action: L("请先收取已完成任务的结果（wait）", "Collect completed task results (wait) first"),
    }),
    pending_review: (count, source) => ({
      summary: withSource(
        source,
        plural(count, `${count} 个会议有待评审回答`, "1 meeting has answers pending review", `${count} meetings have answers pending review`),
      ),
      action: L("请先决定公开或私存待评审回答", "Decide whether to publish or keep pending answers private"),
    }),
    score_task: (_count, source) => ({
      summary: withSource(source, L("存在运行中的打分任务或待清理的远端媒体文件", "A scoring task is running or remote media files are pending cleanup")),
      action: L("请等待打分任务结束或取消后再试", "Wait for scoring tasks to finish or cancel them, then retry"),
    }),
    dream_run: (_count, source) => ({
      summary: withSource(source, L("存在运行中的记忆整理（做梦）任务", "A memory organization (dream) run is in progress")),
      action: L("请等待当前记忆整理完成后再试", "Wait for the current memory organization run to finish, then retry"),
    }),
    other_busy: (_count, source) => ({
      summary: withSource(source, L("服务仍有未落盘回写、会话锁或等待任务未结束", "The service still has pending writes, session locks, or waiting tasks")),
      action: L("请等待当前操作结束或收取结果后再试", "Wait for current operations to finish or collect results, then retry"),
    }),
    invalid_data_root: () => ({
      summary: L("数据目录或其 connections 目录为符号链接，已拒绝越界读取", "The data root or its connections directory is a symlink and was rejected"),
      action: L("请将 AGENTNAVE_DATA_DIR 指向真实目录（非符号链接）后再重试更新", "Point AGENTNAVE_DATA_DIR to a real directory (not a symlink) and retry"),
    }),
    unverified_host: (_count, source) => {
      const host = str(source) || L("未知宿主", "Unknown host");
      return {
        summary: L(`检测到未升级或状态不明的宿主连接（${host}）`, `Detected an unverified or outdated host connection (${host})`),
        action: L(`请先在 ${host} 中确认没有进行中的任务或未收结果，然后重连或关闭该宿主，再重试更新`, `Confirm there are no running tasks or unread results in ${host}, then reconnect or close it and retry`),
      };
    },
    unsupported_bots_format: (_count, source) => {
      const host = str(source) || L("未知宿主", "Unknown host");
      return {
        summary: L(`宿主 ${host} 当前连接的是不支持新版专业员工配置的旧版服务`, `Host ${host} is connected to an older service that does not support the new specialist config format`),
        action: L(`请先升级本机服务并在 ${host} 重新连接（或关闭该宿主连接）后再试`, `Upgrade the local service and reconnect ${host} (or close it), then retry`),
      };
    },
    host_busy: (_count, source) => {
      const host = str(source) || L("未知宿主", "Unknown host");
      return {
        summary: L(`宿主 ${host} 仍有未结工作或状态未确认`, `Host ${host} still has unsettled work or an unverified state`),
        action: L(`请先在 ${host} 完成答复、收取或取消后再重试更新`, `Finish answering, collecting, or cancelling work in ${host}, then retry`),
      };
    },
    preflight_error: (_count, _source, item) => {
      const raw = str(item?.summary);
      return {
        summary: raw && !document.documentElement.lang.startsWith("en")
          ? raw
          : L("更新前状态核验异常", "Update preflight check failed"),
        action: L("请确认所有任务、房间与终端已收尾后重试更新", "Make sure all tasks, meetings, and terminals are wrapped up, then retry"),
      };
    },
    bots_migration: (_count, _source, item) => {
      const raw = str(item?.summary);
      return {
        summary: raw && !document.documentElement.lang.startsWith("en")
          ? raw
          : L("专业员工目录迁移尚未核验完成", "Specialist directory migration has not been verified yet"),
        action: L("请重启托盘完成核验后再更新", "Restart the tray to finish verification before updating"),
      };
    },
    terminal_running: (count) => ({
      summary: plural(count, `有 ${count} 个嵌入式终端仍在运行`, "1 embedded terminal is still running", `${count} embedded terminals are still running`),
      action: L("请先关闭运行中的终端后再重试更新", "Close running terminals and retry the update"),
    }),
    bot_running: (count) => ({
      summary: plural(count, `有 ${count} 个专业员工任务仍在运行`, "1 specialist task is still running", `${count} specialist tasks are still running`),
      action: L("请等待专业员工任务结束后再重试更新", "Wait for specialist tasks to finish and retry the update"),
    }),
    login_terminal: () => ({
      summary: L("账号登录终端仍在运行", "An account sign-in terminal is still running"),
      action: L("请先完成登录或关闭登录终端后再重试更新", "Finish signing in or close the sign-in terminal, then retry"),
    }),
    memory_dream: () => ({
      summary: L("记忆页的做梦正在运行", "Memory organization (dream) is currently running"),
      action: L("请等待做梦结束后再重试", "Wait for memory organization to finish, then retry"),
    }),
    bot_import: () => ({
      summary: L("专业员工正在导入记忆", "A specialist is importing memory"),
      action: L("请等待记忆导入完成，或取消导入任务", "Wait for the memory import to finish, or cancel it"),
    }),
    tray_service_unverified: (_count, _source, item) => {
      const rawSummary = str(item?.summary);
      const rawAction = str(item?.action);
      const isZh = !document.documentElement.lang.startsWith("en");
      return {
        summary: isZh && rawSummary
          ? rawSummary
          : L("托盘本地私有服务通道状态尚未确认", "The tray private service channel state could not be verified"),
        action: isZh && rawAction
          ? rawAction
          : L("请先确认本机 AgentNave 服务已安装且无未结任务后再重试", "Make sure the local AgentNave service is installed and has no unsettled tasks, then retry"),
      };
    },
    tray_service_probing: () => ({
      summary: L("正在探测本机 AgentNave 服务的协议能力", "Probing local AgentNave service capabilities"),
      action: L("请等待当前探测完成后再重试", "Wait for the current probe to finish, then retry"),
    }),
    tray_service_busy: (count) => ({
      summary: count > 1
        ? plural(count, `托盘私有服务通道仍有 ${count} 个在途请求正在处理`, "1 in-flight request is still running on the tray private service channel", `${count} in-flight requests are still running on the tray private service channel`)
        : L("托盘私有服务通道仍有未结任务或请求", "The tray private service channel still has unsettled tasks or requests"),
      action: L("请等待当前操作完成后再重试", "Wait for current operations to finish, then retry"),
    }),
    tray_service_unsupported_bots_format: () => ({
      summary: L("托盘私有服务通道不支持新版专业员工配置格式", "The tray private service channel does not support the new specialist config format"),
      action: L("请先升级并重启本机服务后再试", "Upgrade and restart the local service, then retry"),
    }),
  };

  function updateBlocker(item) {
    if (!item || typeof item !== "object") return { summary: "", action: "" };
    const kind = str(item.kind);
    const renderer = BLOCKER_RENDERERS[kind];
    if (renderer) {
      const count = Math.max(1, num(item.count, 1));
      const rendered = renderer(count, item.source, item);
      return {
        summary: rendered.summary || str(item.summary),
        action: rendered.action || str(item.action),
      };
    }
    return {
      summary: str(item.summary),
      action: str(item.action),
    };
  }

  // ---- Voice config error check -------------------------------------------------------
  const VOICE_CONFIG_CODES = new Set([
    "voice.extension_off",
    "voice.unconfigured",
    "voice.api_key_missing",
    "voice.auth_failed",
    "voice.summary_key_missing",
    "voice.summary_model_missing",
    "voice.chatgpt_not_signed_in",
  ]);

  function isVoiceConfigError(code, fallbackMessage = "") {
    if (code) return VOICE_CONFIG_CODES.has(str(code));
    return /\b(api.?key|401|403|unauthorized|authentication|unconfigured)\b/i.test(str(fallbackMessage));
  }

  // ---- Stage helpers ------------------------------------------------------------------
  function stageBossLabel(host, app, fallback = "") {
    if (app === "claude-desktop") return L("Claude 桌面", "Claude Desktop");
    if (app === "codex-desktop") return L("Codex 桌面", "Codex Desktop");
    if (app === "antigravity-desktop") return L("Antigravity 桌面", "Antigravity Desktop");
    if (host === null || (!host && !str(fallback))) return CODES["stage.unknown_supervisor"]();
    return str(fallback) || CODES["stage.unknown_supervisor"]();
  }

  function stageSpeakerLabel(speaker) {
    if (!speaker || typeof speaker !== "object") return "";
    if (speaker.label_code && CODES[speaker.label_code]) return CODES[speaker.label_code]();
    return str(speaker.label);
  }

  function stageLine(item) {
    if (!item || typeof item !== "object") return "";
    const code = str(item.line_code || item.summary_code || item.text_code);
    if (code && CODES[code]) {
      const base = CODES[code](item.line_params || item.params || {});
      const detail = str(item.line_detail);
      return detail ? L(`${base}：${detail}`, `${base}: ${detail}`) : base;
    }
    return str(item.line ?? item.text ?? "");
  }

  // ---- Dream structured item summary --------------------------------------------------
  function dreamItemDetail(item) {
    if (!item || typeof item !== "object") return null;
    const stats = item.stats;
    if (stats && typeof stats === "object") {
      if (item.bot == null) {
        const added = num(stats.added, 0);
        const removed = num(stats.removed, 0);
        const splits = num(stats.splits, 0);
        const parts = [];
        if (added > 0) parts.push(L(`新增 ${added} 条`, `${added} added`));
        if (removed > 0) parts.push(L(`删除 ${removed} 条`, `${removed} removed`));
        if (splits > 0) parts.push(L(`拆页 ${splits} 次`, `${splits} split`));
        if (parts.length) return parts.join(L("、", ", "));
        if (item.status_code === "no_changes" || item.changed === false) {
          return CODES["dream.status.no_changes"]();
        }
      } else {
        const promoted = num(stats.promoted, 0);
        const replaced = num(stats.replaced, 0);
        const retracted = num(stats.retracted, 0);
        const parts = [];
        if (promoted > 0) parts.push(L(`新增方法 ${promoted} 条`, `${promoted} promoted`));
        if (replaced > 0) parts.push(L(`替换方法 ${replaced} 条`, `${replaced} replaced`));
        if (retracted > 0) parts.push(L(`撤销方法 ${retracted} 条`, `${retracted} retracted`));
        if (parts.length) return parts.join(L("，", ", "));
      }
    }
    const reasonCode = str(item.reason_code);
    // Preserve specific failure/conflict summary text when only a generic code is set.
    if (reasonCode && reasonCode !== "batch_failed" && CODES[`dream.reason.${reasonCode}`]) {
      return CODES[`dream.reason.${reasonCode}`](item.params || {});
    }
    const statusCode = str(item.status_code);
    if (
      statusCode
      && !["failed", "conflict"].includes(statusCode)
      && CODES[`dream.status.${statusCode}`]
    ) {
      return CODES[`dream.status.${statusCode}`](item.params || {});
    }
    return null;
  }

  // ---- Quota error renderer -----------------------------------------------------------
  function quotaError(account) {
    if (!account || typeof account !== "object") return "";
    const code = str(account.error_code);
    if (code && CODES[code]) return CODES[code](account.error_params || {});
    return str(account.error);
  }

  // ---- Generic render / errorMessage --------------------------------------------------
  function render(code, params = {}, fallback = "") {
    const key = str(code);
    const fn = CODES[key];
    if (fn) return fn(params || {});
    return str(fallback);
  }

  function errorMessage(data, fallback = "") {
    if (data && typeof data === "object") {
      if (data.code) {
        const rendered = render(data.code, data.params, "");
        if (rendered) return rendered;
      }
      if (data.error) return str(data.error);
    }
    return str(fallback);
  }

  AN.i18nCodes = {
    CODES,
    BLOCKER_KINDS: Object.keys(BLOCKER_RENDERERS),
    VOICE_PLATFORM_IDS: Object.keys(VOICE_PLATFORMS),
    SKILL_NAMES: Object.keys(SKILL_META),
    VOICE_CONFIG_CODES: [...VOICE_CONFIG_CODES],
    render,
    errorMessage,
    updateBlocker,
    dreamItemDetail,
    hostLabel,
    hostReopen,
    hostInstallMethod,
    stageBossLabel,
    stageSpeakerLabel,
    stageLine,
    voicePlatformName,
    isVoiceConfigError,
    skillMeta,
    quotaError,
  };
}
