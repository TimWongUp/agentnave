"use strict";
// Settings → Specialists (ADR-0144 / ADR-0153 / ADR-0159): specialist identities, the seat each one
// keeps for itself, explicit per-specialist SKILL.md references, memory center, and subordinate
// read-only archive for legacy assets. Every write goes through AN.post and any
// refusal (including 403 in preview builds) is shown with the server's own words.
{
  const { h, L } = AN;
  const S = AN.settings ||= {};
  const GENERAL = "_general";
  const STEWARD = "steward";
  const ID = /^[a-z0-9][a-z0-9_-]{0,63}$/;
  const RESERVED = new Set(["all", "everyone", STEWARD]);
  const IMPORT_MAX = 100000; // characters, the service's own limit

  let data = null; // GET /app/bots
  let library = null; // GET /app/bots/library
  let activeLibraryTab = "specialists";
  let target = GENERAL; // memory center tab: GENERAL or a specialist id
  let memory = null; // { target, view }
  const drafts = new Map(); // specialist id -> { text, sha }: unsaved PROFILE.md edits
  let recall = { query: "", matches: null };
  let recallTimer = 0;
  let jobPollTimer = 0;
  let loadSeq = 0, memorySeq = 0;
  let open = null; // open dialog: { dialog, dirty, ok }
  let pausedForm = null;
  let view = null; // persistent DOM nodes
  let busy = false;

  // General memory shows here only while its extension is on (ADR-0181).
  const generalOn = () => AN.extensions?.()?.memory_dream !== false;
  const botOf = (id) => data?.bots.find((bot) => bot.id === id);
  const isSteward = (id) => id === STEWARD;
  const isMigrationBlocked = () => Boolean(typeof data?.bots_migration === "string" && data.bots_migration);
  const importableBots = () => (data?.bots || []).filter((bot) => !isSteward(bot.id));
  // A specialist's own seat, in the shape ordinary seats use; null until a CLI and model are set.
  const seatOf = (bot) => (bot?.provider && bot?.model ? {
    provider: bot.provider,
    ...(bot.account ? { account: bot.account } : {}),
    ...(bot.provider === "acp" && bot.acp_profile ? { acp_profile: bot.acp_profile } : {}),
    model: bot.model,
    ...(bot.effort ? { effort: bot.effort } : {}),
    ...(bot.fast ? { fast: true } : {}),
    ...(bot.fallbacks?.length ? { fallbacks: bot.fallbacks } : {}),
  } : null);
  const accountOf = (id) => [...(S.accounts || []), ...(S.clean || []), ...(data?.clean_accounts || [])].find((account) => account.id === id);
  const pickText = (pick) => [
    AN.cliName(pick.provider),
    pick.account && (accountOf(pick.account)?.label || pick.account),
    S.modelText?.(pick.provider, pick.model) ?? AN.modelName(pick.model),
    pick.effort,
    pick.fast && "Fast",
  ].filter(Boolean).join(" · ");
  const openClientEnv = () => {
    if (typeof S.openClientEnvironment === "function") S.openClientEnvironment(null);
    else location.hash = "apps";
  };

  const button = (label, run, attrs = {}, cls = "") => {
    const node = h(`button${cls}`, { type: "button", ...attrs }, label);
    node.addEventListener("click", run);
    return node;
  };
  const badge = (text, tone = "muted") => h(`span.badge.badge-${tone}`, {}, text);
  const iconButton = (icon, label, run, cls = "") =>
    button("", run, { "aria-label": label, title: label, "data-icon": icon }, `.icon-btn${cls}`);
  const initialOf = (text) => [...String(text || "?").trim()][0]?.toUpperCase() || "?";
  const tint = (key) => `var(--m${[...String(key)].reduce((sum, ch) => sum + ch.charCodeAt(0), 0) % 8})`;

  function avatarOf(bot) {
    const box = h("span.bot-avatar", { "aria-hidden": "true" });
    if (bot.provider && bot.model && AN.art?.head && AN.art?.character) {
      box.append(AN.art.head(AN.art.character(bot.provider, bot.model)));
    } else {
      box.classList.add("is-letter");
      box.style.setProperty("--tint", tint(bot.id));
      box.textContent = initialOf(bot.name || bot.id);
    }
    return box;
  }

  function say(text, bad = false) {
    if (!view) return;
    view.toast.textContent = text;
    view.toast.className = bad ? "bot-toast bad" : "bot-toast";
    view.toast.hidden = !text;
    clearTimeout(say.timer);
    if (text && !bad) say.timer = setTimeout(() => { view.toast.hidden = true; }, 4000);
  }

  async function write(run) {
    if (busy) return false;
    busy = true;
    say("");
    try {
      await run();
      return true;
    } catch (error) {
      say(error.message, true);
      return false;
    } finally {
      busy = false;
    }
  }

  // Normalize skill entries paired with their runtime status from GET /app/bots.
  function skillEntriesOf(bot) {
    const raw = Array.isArray(bot?.skills) ? bot.skills : [];
    const statuses = Array.isArray(bot?.skill_statuses) ? bot.skill_statuses : [];
    return raw.map((item, idx) => {
      const st = statuses[idx];
      if (st && st.root === item.root && st.path === item.path) {
        return {
          root: item.root,
          path: item.path,
          ok: Boolean(st.ok),
          status: st.status || (st.ok ? "ok" : "invalid"),
          resolved_path: st.resolved_path || null,
          reason: st.reason || null,
        };
      }
      return { root: item.root, path: item.path, ok: true, status: "ok", resolved_path: null, reason: null };
    });
  }

  function skillShortName(relPath) {
    const clean = String(relPath || "").replace(/\/SKILL\.md$/, "");
    return clean || "SKILL.md";
  }

  function skillStatusBadge(item) {
    if (item.ok) return h("span.bot-skill-badge.is-ok", {}, L("可用", "Ready"));
    const map = {
      missing_root: [L("库目录缺失", "Library missing"), "is-warn"],
      missing_file: [L("文件缺失", "File missing"), "is-warn"],
      escaped: [L("链接越界", "Link escaped"), "is-bad"],
      unreadable: [L("不可读", "Unreadable"), "is-bad"],
      invalid: [L("无效", "Invalid"), "is-bad"],
    };
    const [label, cls] = map[item.status] || [L("缺失", "Missing"), "is-warn"];
    return h(`span.bot-skill-badge.${cls}`, {}, label);
  }

  // ---------------------------------------------------------------- the page
  function build() {
    const root = document.getElementById("bots-settings");
    const v = {
      alerts: h("div"),
      proposals: h("div.bot-proposals", { hidden: true }),
      envNote: h("div.s-muted.bot-env-note", {},
        h("span", {}, L(
          "每位员工只用自己的固定工位，与普通工位互不相通。默认账号会带上你的全局规则和记忆；要隔离，选独立运行环境。",
          "Each specialist runs only on its own seat, apart from ordinary seats. The default account brings your global rules and memory; to keep them apart, choose an isolated environment.",
        )),
        button(L("应用 ›", "Apps ›"), openClientEnv, {}, ".bot-env-manage")),
      resume: button(L("返回员工表单", "Back to specialist"), () => pausedForm?.resume(), { hidden: true }, ".bot-resume"),
      newBot: button(L("新建员工", "New specialist"), () => botForm(), {}, ".primary.bot-new"),
      bots: h("div.s-card.bot-list"),
      methods: h("div.bot-methods", { id: "bot-methods" }), // memory-dream.js, while it organizes specialists alone
      archiveSummary: h("summary.s-title.is-fold.bot-archive-summary"),
      archiveList: h("div.s-card.bot-archive-list"),
      libraryTabs: h("div.bot-library-tabs.segment-control", { role: "tablist" }),
      libraryPanel: h("div.bot-library-panel", { hidden: true }),
      tabs: h("div.bot-tabs.segment-control", { role: "tablist" }),
      memoryError: h("p.s-muted.is-bad", { role: "alert", hidden: true }),
      jobs: h("div.s-card.bot-jobs"),
      usage: h("span.bot-usage"),
      meter: h("i"),
      profile: h("textarea.bot-profile", { "aria-label": "PROFILE.md", spellcheck: "false" }),
      save: button(L("保存档案", "Save profile"), () => saveProfile(), {}, ".primary.bot-save-profile"),
      recall: h("input.bot-recall", { type: "text", placeholder: L("回忆检索", "Recall"), "aria-label": L("回忆检索", "Recall"), spellcheck: "false", autocomplete: "off" }),
      importer: button(L("导入记忆", "Import memory"), () => importForm(), {}, ".bot-import"),
      facts: h("div.bot-facts"),
      generalRoot: h("code"),
      l0: h("div.bot-l0"),
      toast: h("div.bot-toast", { role: "status", "aria-live": "polite", hidden: true }),
    };
    v.profile.addEventListener("input", () => {
      if (isSteward(target) || isMigrationBlocked()) return;
      const current = memory?.view;
      if (!current || memory.target !== target) return;
      const sha = drafts.get(target)?.sha ?? current.profile_sha;
      if (v.profile.value === current.profile) drafts.delete(target);
      else drafts.set(target, { text: v.profile.value, sha });
      renderUsage();
    });
    v.recall.addEventListener("input", () => {
      recall = { query: v.recall.value.trim(), matches: null };
      clearTimeout(recallTimer);
      if (!recall.query) return renderFacts();
      recallTimer = setTimeout(search, 200);
    });
    v.general = h("div.s-card.bot-general", {}, h("div.bot-card-bar", {}, v.generalRoot), v.l0);
    v.body = h("div.bot-memory-body", {},
      v.jobs,
      h("div.s-card.bot-profile-card", {},
        h("div.bot-card-bar", {}, h("b", {}, L("长期档案", "Profile"), " ", h("code", {}, "PROFILE.md")), h("div.bot-tools", {}, v.importer)),
        h("div.bot-meter", {}, v.meter),
        v.profile,
        h("div.bot-card-bar.bot-profile-foot", {}, v.usage, v.save)),
      h("div.s-card.bot-log-card", {},
        h("div.bot-card-bar", {}, v.recall),
        v.facts));
    v.general.hidden = v.body.hidden = true;
    v.botsGroup = h("div.s-group", {}, v.bots);
    v.memoryGroup = h("div.s-group.bot-memory", {},
      h("div.bot-group-head", {}, h("h2.s-title", {}, L("记忆与档案", "Memory"))),
      v.tabs, v.memoryError, v.general, v.body);
    v.archiveGroup = h("details.s-group.bot-archive", {},
      v.archiveSummary,
      h("div.bot-archive-body", {}, v.archiveList));
    root.replaceChildren(
      h("header.s-head", {},
        h("h1.s-head-title", {}, L("专业员工", "Specialists")),
        h("div.s-head-actions", {}, v.resume, v.newBot)),
      v.libraryTabs,
      v.alerts,
      v.proposals,
      v.envNote,
      v.botsGroup,
      v.methods,
      v.libraryPanel,
      v.memoryGroup,
      v.archiveGroup,
      v.toast);
    window.addEventListener("agentnave:accounts-changed", () => { if (data) void load(); });
    window.addEventListener("agentnave:extensions", () => {
      if (!data) return;
      const shown = target;
      render();
      if (target !== shown) void loadMemory();
    });
    return v;
  }

  async function load() {
    view ||= build();
    const seq = ++loadSeq;
    // Templates are optional. A slow or failed orchestration refresh must not block specialists.
    if (!S.orchestration) void S.loadOrchestration().catch(() => {});
    let next;
    try {
      next = await AN.load("/app/bots");
      try { library = await AN.load("/app/bots/library"); } catch { library = null; }
    } catch (error) {
      if (seq !== loadSeq) return;
      view.alerts.replaceChildren(h("div.s-alert.is-bad", {},
        h("div.s-alert-body", {}, L(`无法读取专业员工：${error.message}`, `Could not load specialists: ${error.message}`))));
      return;
    }
    if (seq !== loadSeq) return;
    data = next;
    render();
    await loadMemory();
  }

  const libraryHooks = () => ({
    openDialog,
    say,
    write,
    reload: load,
    rerender: render,
    isMigrationBlocked,
    pickText,
    botName: (id) => botOf(id)?.name || id,
    applyMembers: (doc) => {
      if (!doc) return;
      if (typeof S.applyServerMembers === "function") S.applyServerMembers(doc);
      else S.savedSnapshot = JSON.stringify(doc);
    },
  });

  function renderLibraryTabs() {
    const proposalsCount = library?.proposals?.length ?? data?.pending_proposals_count ?? 0;
    const labels = [
      ["specialists", L("员工", "Specialists")],
      ["skills", L("技能库", "Skills")],
      ["mcps", L("MCP 库", "MCPs")],
    ];
    view.libraryTabs.replaceChildren(...labels.map(([id, label]) => {
      const count = id === "specialists" && proposalsCount
        ? L(` · ${proposalsCount} 条待确认`, ` · ${proposalsCount} pending`) : "";
      return button(
        `${label}${count}`,
        () => {
          if (id === "specialists" && pausedForm) return pausedForm.resume();
          activeLibraryTab = id;
          render();
        },
        { role: "tab", "aria-selected": String(activeLibraryTab === id), "data-library-tab": id },
        activeLibraryTab === id ? ".segment-btn.active" : ".segment-btn",
      );
    }));
  }

  function renderLibrary() {
    renderLibraryTabs();
    const lib = AN.botsLibrary;
    if (lib) {
      lib.renderProposals(view.proposals, library, libraryHooks());
    } else {
      view.proposals.hidden = true;
    }
    const isLibrary = activeLibraryTab !== "specialists";
    view.envNote.hidden = isLibrary;
    view.botsGroup.hidden = isLibrary;
    view.methods.hidden = isLibrary;
    view.memoryGroup.hidden = isLibrary || !memoryTargets().length;
    view.resume.hidden = !pausedForm;
    view.newBot.hidden = isLibrary;
    view.libraryPanel.hidden = !isLibrary;
    if (!isLibrary) {
      view.libraryPanel.replaceChildren();
      return;
    }
    if (lib) {
      if (activeLibraryTab === "skills") {
        lib.renderSkillsTab(view.libraryPanel, library, data?.bots || [], libraryHooks());
      } else {
        lib.renderMcpsTab(view.libraryPanel, library, data?.bots || [], libraryHooks());
      }
    }
  }

  const memoryTargets = () => [...(generalOn() ? [GENERAL] : []), ...importableBots().map((bot) => bot.id), ...(botOf(STEWARD) ? [STEWARD] : [])];

  function render() {
    const targets = memoryTargets();
    if (!targets.includes(target)) target = targets[0] || GENERAL;
    renderLibrary();
    const errors = [data.bots_error].filter(Boolean)
      .map((message) => h("div.s-alert.is-bad", {}, h("div.s-alert-body", {}, message)));
    const migration = isMigrationBlocked()
      ? [h("div.s-alert.is-warn.bot-migration-alert", {}, h("div.s-alert-body", {}, data.bots_migration))]
      : [];
    view.alerts.replaceChildren(...errors, ...migration);
    view.newBot.disabled = Boolean(data.bots_error || migration.length);

    const steward = botOf(STEWARD);
    const others = data.bots.filter((bot) => bot.id !== STEWARD);
    if (others.length) {
      view.bots.replaceChildren(...others.map(specialistRow));
    } else {
      view.bots.replaceChildren(
        h("div.bot-empty", {},
          h("span.s-muted", {}, L(
            "还没有专业员工。点右上角「新建员工」即可建档，无需先配客户端或模型。",
            "No specialists yet. Click “New specialist” above to create one—no client or model setup required.",
          ))));
    }

    // Subordinate read-only archive: legacy profile/memory stays readable without showing old
    // steward cards or promotional copy.
    const hasArchive = Boolean(steward) && activeLibraryTab === "specialists";
    view.archiveGroup.hidden = !hasArchive;
    if (hasArchive) {
      view.archiveSummary.replaceChildren(L("历史归档（只读）", "History archive (read-only)"));
      view.archiveList.replaceChildren(archiveRow(steward));
    } else {
      view.archiveList.replaceChildren();
    }
    renderTabs();
  }

  // ---------------------------------------------------------------- specialist rows
  function skillSummaryNode(bot) {
    const entries = skillEntriesOf(bot);
    if (!entries.length) {
      return h("span.bot-skill-summary.is-empty", {}, L("未关联技能", "No skills"));
    }
    const missing = entries.filter((item) => !item.ok);
    if (missing.length) {
      const tip = missing.map((item) => `${item.path}: ${item.reason || L("缺失", "missing")}`).join("\n");
      return h("span.bot-skill-summary.is-warn", { title: tip },
        L(`技能：${missing.length}/${entries.length} 项缺失`, `Skills: ${missing.length}/${entries.length} missing`));
    }
    const names = entries.slice(0, 3).map((item) => skillShortName(item.path));
    const tail = entries.length > 3 ? ` +${entries.length - 3}` : "";
    return h("span.bot-skill-summary.is-ok", { title: entries.map((item) => `${item.root}/${item.path}`).join("\n") },
      L(`${entries.length} 项技能`, `${entries.length} skills`), " · ", `${names.join(", ")}${tail}`);
  }

  function mcpSummaryNode(bot) {
    const ids = library?.library?.bot_mcps?.[bot.id] || data?.bot_mcps?.[bot.id] || [];
    if (!ids.length) return null;
    const mcpMap = new Map((library?.library?.mcps || []).map((m) => [m.id, m.name || m.id]));
    const names = ids.slice(0, 3).map((id) => mcpMap.get(id) || id);
    const tail = ids.length > 3 ? ` +${ids.length - 3}` : "";
    return h("span.bot-skill-summary.is-ok", { title: ids.join("\n") },
      L(`${ids.length} 个 MCP`, `${ids.length} MCP${ids.length > 1 ? "s" : ""}`), " · ", `${names.join(", ")}${tail}`);
  }

  function specialistRow(bot) {
    const entries = skillEntriesOf(bot);
    const hasMissingSkills = entries.some((item) => !item.ok);
    const seat = seatOf(bot);
    const extra = seat?.fallbacks?.length || 0;
    const metaParts = [
      seat
        ? h("span.bot-seat-summary", { title: [seat, ...(seat.fallbacks || [])].map(pickText).join("\n") },
          pickText(seat) + (extra ? L(` · ${extra} 个备选`, ` · ${extra} fallback${extra > 1 ? "s" : ""}`) : ""))
        : h("span.is-warn.bot-seat-summary", {}, L("未设固定工位，暂时不能派活", "No seat set; cannot run yet")),
      seat?.account && !accountOf(seat.account) && h("span.is-warn", {}, L("账号已移除", "Account removed")),
      skillSummaryNode(bot),
      mcpSummaryNode(bot),
    ].filter(Boolean);
    if (bot.dir_exists === false) {
      metaParts.push(h("span.is-warn", {}, L("目录缺失", "Folder missing")));
    }

    const migrationBlocked = isMigrationBlocked();
    const editBtn = iconButton("edit", L("编辑", "Edit"), () => botForm(bot), ".bot-edit");
    const deleteBtn = iconButton("trash", L("删除", "Delete"), () => deleteBot(bot), ".danger.bot-delete");
    editBtn.disabled = migrationBlocked;
    deleteBtn.disabled = migrationBlocked;

    return h("article.bot-row.bot-card", { "data-bot": bot.id },
      avatarOf(bot),
      h("div.bot-row-main", {},
        h("div.bot-name-row", {},
          h("b.bot-name", {}, bot.name || bot.id)),
        h("p.bot-desc", { title: bot.description }, bot.description),
        h("p.bot-meta", {}, ...metaParts.flatMap((node, idx) => (idx ? [h("span.bot-sep", { "aria-hidden": "true" }, "·"), node] : [node])))),
      h("div.bot-row-actions", {},
        hasMissingSkills && button(L("重联技能", "Relink skills"), () => botForm(bot, { focusSkills: true }), { disabled: migrationBlocked }, ".bot-relink-open"),
        button(L("记忆", "Memory"), () => showMemory(bot.id, true), {}, ".ghost.bot-open-memory"),
        editBtn,
        deleteBtn));
  }

  const archiveLabel = (bot) => {
    const custom = String(bot?.name || "").trim();
    if (custom && custom !== "总管" && custom.toLowerCase() !== "steward") return custom;
    return L("历史档案", "Legacy archive");
  };

  function archiveRow(bot) {
    return h("div.s-row.is-lead.bot-archive-row", { "data-archive-bot": bot.id },
      h("span.s-label", {},
        h("b", {}, archiveLabel(bot)),
        badge(L("只读", "Read-only"), "muted")),
      h("div.btn-group", {},
        button(L("查看记忆", "View memory"), () => showMemory(bot.id, true), {}, ".ghost.bot-open-memory")));
  }

  const freeId = (wanted, taken) => {
    const base = wanted.slice(0, 60);
    let id = base;
    for (let n = 2; taken.has(id) || RESERVED.has(id) || /^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/.test(id); n += 1) id = `${base}-${n}`;
    return id;
  };
  const slug = (text) => String(text).toLowerCase().replace(/[^a-z0-9_]+/g, "-").replace(/^[-_]+|[-_]+$/g, "").slice(0, 60);

  // ---------------------------------------------------------------- dialogs
  function closeDialog() {
    if (!open) return;
    const { dialog } = open;
    open = null;
    if (dialog.open && globalThis.ANMotion?.dialogClose) globalThis.ANMotion.dialogClose(dialog, () => dialog.remove());
    else { if (dialog.open) dialog.close(); dialog.remove(); }
  }

  function openDialog({ title, body, confirm, note, danger = false, submit }) {
    closeDialog();
    const error = h("p.upd-p.upd-error", { role: "alert", hidden: true });
    const cancel = button(L("取消", "Cancel"), closeDialog);
    const ok = button(confirm, async () => {
      if (busy || ok.disabled) return;
      busy = true;
      ok.disabled = true;
      error.hidden = true;
      try {
        await submit();
        closeDialog();
      } catch (failure) {
        error.textContent = failure.message;
        error.hidden = false;
        ok.disabled = false;
      } finally {
        busy = false;
      }
    }, {}, danger ? ".danger.bot-dialog-ok" : ".primary.bot-dialog-ok");
    const dialog = h("dialog.upd.bot-dialog", { "aria-label": title },
      h("h2.upd-title", {}, title),
      h("div.bot-form", {}, body),
      error,
      note,
      h("div.upd-row", {}, cancel, ok));
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); if (!busy) closeDialog(); });
    document.body.append(dialog);
    open = {
      dialog,
      dirty: false,
      ok,
      setError(msg) {
        error.textContent = msg || "";
        error.hidden = !msg;
      },
    };
    dialog.addEventListener("input", () => { if (open) open.dirty = true; });
    dialog.addEventListener("change", () => { if (open) open.dirty = true; });
    dialog.showModal?.();
    globalThis.ANMotion?.dialogEnter?.(dialog);
    if (danger) cancel.focus?.();
    return open;
  }

  const field = (label, control) => h("label.bot-field", {}, h("span", {}, label), control);
  const input = (value, attrs = {}) => {
    const node = h("input", { type: "text", spellcheck: "false", autocomplete: "off", autocorrect: "off", autocapitalize: "off", ...attrs });
    node.value = value ?? "";
    return node;
  };
  const select = (options, value, attrs = {}) => {
    const node = h("select", attrs);
    setOptions(node, options, value);
    return node;
  };
  function setOptions(node, options, value) {
    node.replaceChildren(...options.map(([id, label]) => h("option", { value: id }, label)));
    node.value = options.some(([id]) => id === value) ? value : options[0]?.[0] ?? "";
  }

  // The shared catalog currently supplies only Chinese scopes.
  const englishScope = (preset) => preset.scope_en || ({
    worker_frontend: "Build and refine web and app interfaces from requirements, screenshots or designs.",
    worker_writing: "Write, edit and translate articles, copy and reports.",
    explorer_web: "Research facts, documentation and news online and cite sources.",
    explorer_social: "Research discussions and feedback on X, Reddit and other social platforms and cite sources.",
    worker_documents: "Create and format Word, Excel, PowerPoint and PDF files.",
  })[preset.group] || "Test workflows on a real device and report issues with steps to reproduce.";

  function botForm(bot, options = {}) {
    const seed = bot || null;
    const taken = new Set(data.bots.map((item) => item.id));
    const name = input(seed?.name, bot
      ? { name: "name", placeholder: L("例如：视频剪辑师", "e.g. Video Editor") }
      : { name: "name", required: "", placeholder: L("必填，例如：视频剪辑师", "Required, e.g. Video Editor") });
    const nameError = h("p.bot-name-error", { role: "alert", hidden: true });
    const id = input(seed?.id, bot ? { name: "id", readonly: "" }
      : { name: "id", placeholder: L("英文，如 video-maker，保存后不能改", "e.g. video-maker; permanent once saved") });
    const description = h("textarea.bot-duty", {
      name: "description", rows: "2", maxlength: "200",
      placeholder: L("一句话说明负责什么工作", "Describe this specialist’s responsibility"),
    });
    description.value = seed?.description || "";
    const homeOf = (value) => (value ? `${data.bots_root}/${value}` : "");
    const dir = input(bot?.dir || homeOf(seed?.id), { name: "dir", readonly: "" });
    const persona = h("textarea", {
      name: "persona",
      spellcheck: "false",
      placeholder: L("可选：补充工作方式、输出风格或注意事项", "Optional: working style, output format, or preferences"),
    });
    persona.value = bot?.persona_text ?? "";

    // Skills & MCPs draft state: untouched edit omits `skills` and skips bot-mcps POST; any
    // toggle/relink/remove marks touched so empty arrays explicitly clear on save.
    let draftSkills = skillEntriesOf(bot);
    let skillsTouched = false;
    let pickingSkill = false;
    const initialMcpIds = [...(library?.library?.bot_mcps?.[bot?.id] || data?.bot_mcps?.[bot?.id] || [])];
    let draftMcps = [...initialMcpIds];
    let mcpsTouched = false;

    const skillsList = h("div.bot-skill-list");
    const mcpsList = h("div.bot-skill-list");
    const zcodeWarn = h("p.bot-skill-reason.bot-zcode-warn", { hidden: true },
      L("ZCode 会覆盖自带 MCP，仅使用这里勾选的库 MCP。", "ZCode replaces its own MCPs and only loads the checked library MCPs."));

    const matchKey = (item) => AN.botsLibrary
      ? AN.botsLibrary.skillMatchKey(item)
      : `${String(item.root || "").replace(/[\\/]+$/, "").toLowerCase()}\0${item.path}`;

    function markSkillsChanged() {
      skillsTouched = true;
      if (open) open.dirty = true;
      renderSkillsEditor();
    }

    function markMcpsChanged() {
      mcpsTouched = true;
      if (open) open.dirty = true;
      renderMcpsEditor();
    }

    async function relinkSkill(index) {
      const item = draftSkills[index];
      if (!item || pickingSkill || busy) return;
      pickingSkill = true;
      open?.setError("");
      try {
        const mode = item.status === "missing_root" ? "root" : "file";
        const body = mode === "root" ? { mode, path: item.path } : { mode, root: item.root };
        const res = await AN.post("/app/bots/skills/relink", body);
        if (res?.cancelled || !res?.skill) return;
        const next = res.skill;
        if (!next.ok) {
          open?.setError(next.reason || L("所选位置未找到有效的 SKILL.md", "No valid SKILL.md found at the selected location"));
          return;
        }
        const duplicate = draftSkills.some((other, i) => i !== index && other.root === next.root && other.path === next.path);
        if (duplicate) {
          open?.setError(L("该技能已在列表中", "This skill is already in the list"));
          return;
        }
        draftSkills[index] = {
          root: next.root,
          path: next.path,
          ok: true,
          status: "ok",
          resolved_path: next.resolved_path || null,
          reason: null,
        };
        markSkillsChanged();
      } catch (error) {
        open?.setError(error.message);
      } finally {
        pickingSkill = false;
      }
    }

    function removeSkill(index) {
      draftSkills.splice(index, 1);
      open?.setError("");
      markSkillsChanged();
    }

    function toggleLibrarySkill(libSkill, checked) {
      const key = matchKey(libSkill);
      const idx = draftSkills.findIndex((item) => matchKey(item) === key);
      if (checked && idx === -1) {
        draftSkills.push({ root: libSkill.root, path: libSkill.path, ok: true, status: "ok", resolved_path: null, reason: null });
        markSkillsChanged();
      } else if (!checked && idx !== -1) {
        draftSkills.splice(idx, 1);
        markSkillsChanged();
      }
    }

    function toggleLibraryMcp(mcpId, checked) {
      const idx = draftMcps.indexOf(mcpId);
      if (checked && idx === -1) {
        draftMcps.push(mcpId);
        markMcpsChanged();
      } else if (!checked && idx !== -1) {
        draftMcps.splice(idx, 1);
        markMcpsChanged();
      }
    }

    function renderSkillsEditor() {
      const libSkills = library?.library?.skills || [];
      const libKeys = new Set(libSkills.map(matchKey));
      const statuses = new Map((library?.skill_statuses || []).map((item) => [item.id, item]));
      const nodes = [];
      for (const libSkill of libSkills) {
        const key = matchKey(libSkill);
        const checked = draftSkills.some((item) => matchKey(item) === key);
        const cb = h("input", { type: "checkbox", "data-pick-skill": libSkill.id });
        cb.checked = checked;
        cb.addEventListener("change", () => toggleLibrarySkill(libSkill, cb.checked));
        const status = statuses.get(libSkill.id);
        nodes.push(h("label.bot-lib-check-row", {},
          cb,
          h("span.bot-lib-check-main", AN.botsLibrary.skillPath(libSkill),
            h("b", {}, libSkill.name),
            libSkill.description && h("span.s-muted", {}, libSkill.description),
            status && !status.ok && h("span.bot-skill-reason", {}, status.reason || L("缺失", "Missing")))));
      }
      // Keep any legacy/unlisted or missing skill refs visible so users can relink or remove them.
      draftSkills.forEach((item, idx) => {
        if (libKeys.has(matchKey(item)) && item.ok) return;
        nodes.push(h("div.bot-skill-item", { "data-skill-index": String(idx), "data-skill-status": item.status },
          h("div.bot-skill-info", { tabindex: "0", ...AN.botsLibrary.skillPath(item) },
            h("div.bot-skill-head", {},
              h("b", {}, skillShortName(item.path).split(/[\\/]/).pop()),
              skillStatusBadge(item)),
            !item.ok && item.reason && h("p.bot-skill-reason", {}, item.reason)),
          h("div.bot-skill-actions", {},
            !item.ok && button(L("重联", "Relink"), () => relinkSkill(idx), {}, ".bot-skill-relink"),
            button(L("移除", "Remove"), () => removeSkill(idx), {}, ".danger.bot-skill-remove"))));
      });
      if (!nodes.length) {
        skillsList.replaceChildren(h("p.s-muted.bot-skill-empty", {},
          L("技能库暂无条目，可先在「技能库」标签导入。", "No skills in library yet. Import them in the Skills tab.")));
        return;
      }
      skillsList.replaceChildren(...nodes);
    }

    function renderMcpsEditor() {
      const libMcps = library?.library?.mcps || [];
      const nativeMcpNames = library?.native_mcp_names || [];
      const configuredKeys = library?.configured_secret_keys || {};
      const seatUsesZcode = seat?.provider === "zcode" || (seat?.fallbacks || []).some((f) => f.provider === "zcode");
      zcodeWarn.hidden = !(seatUsesZcode && draftMcps.length > 0);
      if (!libMcps.length) {
        mcpsList.replaceChildren(h("p.s-muted.bot-skill-empty", {},
          L("MCP 库暂无条目，可先在「MCP 库」标签导入。", "No MCPs in library yet. Import them in the MCPs tab.")));
        return;
      }
      mcpsList.replaceChildren(...libMcps.map((mcp) => {
        const cb = h("input", { type: "checkbox", "data-pick-mcp": mcp.id });
        cb.checked = draftMcps.includes(mcp.id);
        cb.addEventListener("change", () => toggleLibraryMcp(mcp.id, cb.checked));
        const nativeDup = AN.botsLibrary?.isNativeMcp?.(mcp, nativeMcpNames);
        const haveKeys = new Set(configuredKeys[mcp.id] || []);
        const missingSecret = (mcp.secret_env_keys || []).some((k) => !haveKeys.has(k));
        return h("label.bot-lib-check-row", {},
          cb,
          h("span.bot-lib-check-main", {},
            h("b", {}, mcp.name),
            nativeDup && h("span.badge.badge-muted", {}, L("默认账号已自带", "In default CLI")),
            missingSecret && h("span.bot-skill-badge.is-warn", {}, L("待填密钥", "Secret needed"))));
      }));
    }

    function manageLibrary(tab) {
      if (busy || pickingSkill) return;
      const form = open;
      open = null;
      form.dialog.close();
      form.dialog.remove();
      pausedForm = {
        form,
        resume() {
          pausedForm = null;
          activeLibraryTab = "specialists";
          render();
          open = form;
          document.body.append(form.dialog);
          renderSkillsEditor();
          refreshSeat();
          taken.clear();
          for (const item of data.bots) taken.add(item.id);
          followName();
          ready();
          form.dialog.showModal();
        },
      };
      activeLibraryTab = tab;
      render();
    }
    const goSkillsLib = button(L("管理技能库 ›", "Manage skills ›"), () => manageLibrary("skills"), {}, ".ghost.bot-open-skills-lib");
    const goMcpsLib = button(L("管理 MCP 库 ›", "Manage MCPs ›"), () => manageLibrary("mcps"), {}, ".ghost.bot-open-mcps-lib");

    const skillsSection = h("div.bot-skills-section", {},
      h("div.bot-skills-bar", {},
        h("span.bot-skills-label", {}, L("技能", "Skills")),
        h("div.bot-skills-btns", {}, goSkillsLib)),
      skillsList);

    const mcpsSection = h("div.bot-skills-section.bot-mcps-section", {},
      h("div.bot-skills-bar", {},
        h("span.bot-skills-label", {}, L("MCP 工具", "MCP tools")),
        h("div.bot-skills-btns", {}, goMcpsLib)),
      mcpsList,
      zcodeWarn);

    // New employees save a snapshot. Omit untouched existing seats, even for removed accounts.
    let seat = bot ? seatOf(bot) : S.freshBotPick();
    let seatTouched = false;
    const seatBox = h("div.bot-seat");
    const extras = h("div.bot-seat");
    const controls = h("div.s-seat");
    const summary = button("", () => {
      controls.hidden = !controls.hidden;
      summary.setAttribute("aria-expanded", String(!controls.hidden));
    }, { "aria-expanded": "false" }, ".ghost.bot-seat-choice");
    controls.hidden = !bot;
    function refreshSeat() {
      if (!bot && !seatTouched) seat = S.freshBotPick();
      renderSeat();
      renderMcpsEditor();
      ready();
    }
    function renderSeat() {
      const focusKey = document.activeElement?.dataset?.focusKey;
      const label = L("固定工位", "Seat");
      const set = (next) => {
        seat = next;
        seatTouched = true;
        if (open) open.dirty = true;
        renderSeat();
        renderMcpsEditor();
        ready();
      };
      if (!bot && !seat) {
        seatBox.replaceChildren(h("div.bot-seat-empty", {},
          L("暂无可用工位，请先安装并启用客户端。", "No seat available. Install and enable a client first."),
          button(L("前往应用 ›", "Go to Apps ›"), () => { closeDialog(); location.hash = "apps"; }, {}, ".ghost")));
        extras.hidden = true;
        return;
      }
      extras.hidden = false;
      const selects = S.seatSelects("bot-seat", label, seat, set, bot ? L("选择客户端", "Choose a client") : null);
      const row = h("div.s-row", {}, bot ? h("span.s-label", {}, label) : summary, controls);
      if (bot) {
        controls.replaceChildren(...selects.filter(Boolean));
        seatBox.replaceChildren(S.seatBlock(row, "bot-seat", label, seat, set));
      } else {
        const fast = selects[selects.length - 1];
        const mainControls = selects.slice(0, -1).filter(Boolean);
        const account = S.accountLabel(seat.account) || S.defaultLabels?.[seat.provider] || L("默认账号", "Default account");
        const text = pickText({ ...seat, account: null, fast: false });
        summary.replaceChildren(h("span", { title: text }, text), h("span", {}, account), L("修改", "Change"));
        controls.replaceChildren(...mainControls);
        seatBox.replaceChildren(row);
        extras.replaceChildren(S.seatBlock(h("div.s-row", {}, h("div.s-seat", {}, fast)), "bot-seat", label, seat, set));
      }
      if (focusKey) (seatBox.querySelector(`[data-focus-key="${focusKey}"]`) || extras.querySelector(`[data-focus-key="${focusKey}"]`))?.focus?.();
    }

    let idTyped = Boolean(bot);
    const idError = h("p.bot-id-error", { role: "alert", hidden: true });
    const followDir = () => { if (!bot?.legacy_dir) dir.value = homeOf(id.value); };
    const followName = () => {
      const base = slug(name.value) || (name.value.trim() ? "specialist" : "");
      if (!idTyped) id.value = base ? freeId(base, taken) : "";
      followDir();
    };
    const idValidationMessage = () => {
      if (bot) return "";
      const val = id.value;
      if (!val) return "";
      if (RESERVED.has(val)) return L("该标识为系统保留名称，请换一个", "This ID is reserved; choose another");
      if (taken.has(val)) return L("该标识已被其他员工使用", "This ID is already used by another specialist");
      if (!ID.test(val)) return L("标识仅支持小写字母、数字、- 和 _，且需以字母或数字开头", "Use lowercase letters, digits, - or _, starting with a letter or digit");
      return "";
    };
    const ready = () => {
      const idErr = idValidationMessage();
      const idValid = Boolean(bot) || (Boolean(id.value) && !idErr);
      idError.textContent = idErr;
      idError.hidden = !idErr;
      const missingName = !bot && !name.value.trim() && Boolean(description.value.trim());
      nameError.textContent = missingName ? L("请先填写员工名称", "Enter a specialist name first") : "";
      nameError.hidden = !missingName;
      const valid = idValid && description.value.trim() && (bot || (seat && name.value.trim()));
      if (open) open.ok.disabled = !valid;
    };
    name.addEventListener("input", () => { followName(); ready(); });
    if (!bot) id.addEventListener("input", () => {
      idTyped = Boolean(id.value);
      followDir();
      ready();
    });
    if (!bot) id.addEventListener("blur", () => { followName(); ready(); });
    description.addEventListener("input", ready);

    const templates = h("div.bot-templates");
    if (!bot) {
      const edited = new Set();
      for (const field of [name, description]) field.addEventListener("input", () => edited.add(field));
      const buttons = [null, ...S.seatPresets()].map((preset, index) => {
        const title = preset ? S.roleName(preset) : L("空白", "Blank");
        return button(title, () => {
          if (!edited.has(name)) name.value = preset ? title : "";
          if (!edited.has(description)) {
            const scope = preset?.group === "worker_writing" ? "写、改、翻译给人看的文章、文案和报告。" : preset?.scope_zh;
            description.value = preset ? L(scope, englishScope(preset)) : "";
          }
          buttons.forEach((item, i) => item.setAttribute("aria-pressed", String(i === index)));
          open.dirty = true;
          followName();
          ready();
        }, { "aria-pressed": String(!preset) });
      });
      templates.append(...buttons);
    }

    renderSkillsEditor();
    renderMcpsEditor();
    renderSeat();

    const optional = [
      skillsSection, mcpsSection,
      h("label.bot-field.is-block", {}, h("span", {}, L("人设", "Persona")), persona),
    ];
    const advancedSection = h("details.bot-form-advanced", {},
      h("summary.bot-form-advanced-summary", {},
        bot ? L("高级信息", "Advanced") : L("更多", "More"),
        h("span.bot-advanced-aside", {}, bot ? bot.id : "⌄")),
      h("div.bot-form-advanced-body", {},
        !bot && extras,
        !bot && optional,
        field(bot ? L("标识（ID）", "ID") : L("标识（保存后不可改）", "ID (permanent once saved)"), id),
        idError,
        field(L("工作目录", "Folder"), dir)));

    openDialog({
      title: bot ? L("编辑员工", "Edit specialist") : L("新建员工", "New specialist"),
      body: [
        !bot && templates,
        field(L("名称", "Name"), name),
        nameError,
        field(L("职责", "Responsibility"), description),
        seatBox,
        bot && optional,
        advancedSection,
      ],
      confirm: L("保存", "Save"),
      // Saving a v1/v2 file upgrades it; a fresh install (no specialists yet) has nothing older to lose.
      note: data.bots.length > 0 && data.bots_version < 3 && h("p.s-muted.bot-upgrade-note", {}, L(
        "保存后，旧版应用不能再写入员工经验。",
        "After saving, older app versions can no longer write specialist experience.",
      )),
      submit: async () => {
        const botId = bot ? bot.id : id.value;
        const body = {
          id: botId,
          description: description.value.trim(),
          persona_text: persona.value,
        };
        if (bot) body.original_id = bot.id;
        else if (!idTyped) body.auto_id = true;
        if (name.value.trim()) body.name = name.value.trim();
        // Omit `skills` when untouched so the server preserves existing skills; send `[]` only when
        // explicitly cleared.
        if (skillsTouched) {
          body.skills = draftSkills.map(({ root, path }) => ({ root, path }));
        }
        // Preserve hidden legacy fields without mixing with `skills`.
        for (const key of ["profile_limit_bytes", "log_window_bytes", "references"]) {
          if (bot?.[key] != null) body[key] = bot[key];
        }
        if (!bot || seatTouched) {
          if (seat) await S.listSeatModel(seat);
          for (const key of ["provider", "account", "acp_profile", "model", "effort", "fast"]) body[key] = seat?.[key] ?? null;
          body.fallbacks = seat?.fallbacks ?? [];
        }
        const res = await AN.post("/app/bots/save", body);
        let mcpError = null;
        if (mcpsTouched) {
          try {
            await AN.post("/app/bots/library/bot-mcps", { bot_id: res.bot?.id ?? botId, mcp_ids: draftMcps });
          } catch (err) {
            mcpError = err;
          }
        }
        await load();
        if (mcpError) {
          say(
            L(`员工已保存，但 MCP 绑定失败：${mcpError.message}`, `Specialist saved, but MCP binding failed: ${mcpError.message}`),
            true,
          );
        } else if (Array.isArray(res?.failures) && res.failures.length > 0) {
          say(
            res.failures[0]?.error || L("已保存，但部分宿主规则同步失败", "Saved, but some host rule updates failed"),
            true,
          );
        }
      },
    });
    if (!bot) open.refreshSeat = () => {
      if (!seat && !seatTouched) refreshSeat();
    };
    ready();
    if (options.focusSkills) {
      skillsSection.scrollIntoView?.({ block: "nearest" });
      skillsSection.querySelector(".bot-skill-relink, .bot-skill-add")?.focus?.();
    }
  }

  function deleteBot(bot) {
    const removeDir = h("input", { type: "checkbox", name: "remove_dir" });
    openDialog({
      title: L(`删除「${bot.name || bot.id}」？`, `Delete “${bot.name || bot.id}”?`),
      body: [
        h("label.bot-check", {}, removeDir, h("span", {}, L("同时删除本地目录", "Also delete its folder"))),
        h("code.bot-path", {}, bot.dir),
      ],
      confirm: L("删除", "Delete"),
      danger: true,
      submit: async () => {
        const wantRemoveDir = Boolean(removeDir.checked);
        const res = await AN.post("/app/bots/delete", { id: bot.id, remove_dir: wantRemoveDir });
        drafts.delete(bot.id);
        await load();
        if (Array.isArray(res?.failures) && res.failures.length > 0) {
          say(
            res.failures[0]?.error || L("已删除，但部分宿主规则同步失败", "Deleted, but some host rule updates failed"),
            true,
          );
        } else if (wantRemoveDir && res?.removed_dir === false) {
          say(L("已删除员工配置，本地目录已保留", "Specialist deleted; folder kept"));
        }
      },
    });
  }

  // ---------------------------------------------------------------- memory center
  function renderTabs() {
    const tab = (key, label) => button(label, () => showMemory(key),
      { role: "tab", "aria-selected": key === target ? "true" : "false", "data-target": key },
      key === target ? ".segment-btn.active" : ".segment-btn");
    const active = data.bots.filter((bot) => !isSteward(bot.id));
    const steward = botOf(STEWARD);
    view.tabs.replaceChildren(
      ...(generalOn() ? [tab(GENERAL, L("通用记忆", "General"))] : []),
      ...active.map((bot) => tab(bot.id, bot.name || bot.id)),
      ...(steward ? [tab(steward.id, archiveLabel(steward))] : []));
  }

  function showMemory(key, scroll = false) {
    if (key !== target) {
      target = key;
      recall = { query: "", matches: null };
      view.recall.value = "";
    }
    renderTabs();
    if (scroll) view.tabs.scrollIntoView?.({ block: "start" });
    return loadMemory();
  }

  async function loadMemory() {
    const key = target, seq = ++memorySeq;
    if (!memoryTargets().length) return;
    if (memory?.target !== key) view.body.hidden = view.general.hidden = true;
    let next;
    try {
      next = await AN.load(key === GENERAL ? "/app/memory/l0" : `/app/bots/memory?bot=${encodeURIComponent(key)}`);
    } catch (error) {
      if (seq !== memorySeq) return;
      memory = null;
      view.body.hidden = view.general.hidden = true;
      view.memoryError.textContent = error.message;
      view.memoryError.hidden = false;
      return;
    }
    if (seq !== memorySeq) return;
    memory = { target: key, view: next };
    view.memoryError.hidden = true;
    renderMemory();
  }

  function renderMemory() {
    const current = memory.view;
    view.general.hidden = target !== GENERAL;
    view.body.hidden = target === GENERAL;
    if (target === GENERAL) {
      view.generalRoot.textContent = current.root || "";
      view.l0.replaceChildren(current.text ? h("pre", {}, current.text) : h("p.s-muted", {}, L("暂无通用记忆", "No general memory yet")));
      return;
    }
    renderJobs();
    const readOnly = isSteward(target) || isMigrationBlocked();
    const text = drafts.get(target)?.text ?? current.profile ?? "";
    if (view.profile.value !== text) view.profile.value = text;
    view.profile.readOnly = readOnly;
    AN.setAttr(view.profile, "readonly", readOnly ? "" : null);
    view.save.hidden = isSteward(target);
    renderUsage();
    view.importer.disabled = !importableBots().length || isMigrationBlocked();
    renderFacts();
  }

  const size = (bytes) => (bytes < 1024 ? `${bytes} B` : `${(bytes / 1024).toFixed(1).replace(/\.0$/, "")} KB`);
  function renderUsage() {
    const current = memory.view;
    const draft = drafts.get(target);
    const bytes = draft ? new TextEncoder().encode(draft.text).length : current.profile_bytes ?? new TextEncoder().encode(current.profile || "").length;
    const limit = current.profile_limit_bytes;
    view.usage.textContent = `${size(bytes)} / ${size(limit)}`;
    view.usage.classList.toggle("over", bytes > limit);
    view.meter.style.cssText = `width:${Math.min(100, limit ? (bytes / limit) * 100 : 0)}%`;
    view.meter.classList.toggle("over", bytes > limit);
    view.save.disabled = isSteward(target) || isMigrationBlocked() || !draft || bytes > limit;
  }

  function renderJobs() {
    clearTimeout(jobPollTimer);
    jobPollTimer = 0;
    const job = memory?.view.import_job || null;
    const rows = [];
    if (job?.status === "running") {
      rows.push(h("div.bot-job-row", {}, h("span.s-muted", {}, L("正在导入记忆…", "Importing memory…"))));
    } else if (job?.status === "failed") {
      rows.push(h("div.bot-job-row", {},
        h("span.is-bad", { role: "alert" }, job.error || L("导入记忆失败", "Memory import failed")),
        button(L("关闭", "Dismiss"), () => write(async () => {
          await AN.post("/app/bots/memory/dismiss-import", { bot: job.bot });
          await loadMemory();
        }), {}, ".bot-import-dismiss")));
    }
    view.jobs.replaceChildren(...rows);
    if (job?.status === "running") {
      const key = target;
      jobPollTimer = setTimeout(() => {
        if (target === key && view) void loadMemory();
      }, 2000);
    }
  }

  function saveProfile() {
    const key = target, draft = drafts.get(key);
    if (!draft || isSteward(key) || isMigrationBlocked()) return;
    return write(async () => {
      await AN.post("/app/bots/memory/save-profile", { bot: key, profile: draft.text, expected_profile_sha: draft.sha });
      drafts.delete(key);
      await load();
      say(L("档案已保存", "Profile saved"));
    });
  }

  const factRow = (fact) => h("div.bot-fact", { "data-fact": fact.fact_id }, h("time", {}, fact.date), h("span", {}, fact.text));

  function renderFacts() {
    if (!memory || memory.target !== target || target === GENERAL) return;
    if (recall.query) {
      view.facts.replaceChildren(...(recall.matches
        ? recall.matches.length ? recall.matches.map(factRow) : [h("p.s-muted", {}, L("无匹配项", "No matches"))]
        : []));
      return;
    }
    const facts = [...(memory.view.facts || [])].sort((a, b) => b.date.localeCompare(a.date));
    view.facts.replaceChildren(...facts.map(factRow));
  }

  async function search() {
    const bot = target, query = recall.query;
    if (bot === GENERAL || !query) return;
    let matches;
    try {
      ({ matches } = await AN.load(`/app/bots/memory/recall?bot=${encodeURIComponent(bot)}&query=${encodeURIComponent(query)}&limit=20`));
    } catch (error) {
      say(error.message, true);
      return;
    }
    if (bot !== target || query !== recall.query) return;
    recall.matches = matches;
    renderFacts();
  }

  function importForm() {
    const candidates = importableBots();
    if (!candidates.length || isMigrationBlocked()) return;
    const prompt = memory?.view.export_prompt || "";
    const initial = target === GENERAL || isSteward(target) ? "" : target;
    const bot = select(candidates.map((item) => [item.id, item.name || item.id]), initial, { name: "bot" });
    const seatNote = h("p.s-muted.is-warn.bot-import-seat-note", { hidden: true },
      L("该员工还没有固定工位，请先编辑员工并设好。", "This specialist has no seat yet; edit it and set one first."));
    const raw = h("textarea", {
      name: "raw_text",
      maxlength: String(IMPORT_MAX),
      spellcheck: "false",
      "aria-label": L("粘贴导出的记忆", "Paste exported memory"),
      placeholder: L("粘贴导出的记忆", "Paste exported memory"),
    });
    const copy = button(L("一键复制提示词", "Copy prompt"), async () => {
      try {
        await navigator.clipboard.writeText(prompt);
        copy.textContent = L("已复制", "Copied");
      } catch {
        copy.textContent = L("复制失败", "Copy failed");
      }
    }, {}, ".bot-copy-prompt");
    const updateReady = () => {
      const hasSeat = Boolean(seatOf(botOf(bot.value)));
      seatNote.hidden = hasSeat;
      if (open) open.ok.disabled = !raw.value.trim() || !hasSeat;
    };
    bot.addEventListener("change", updateReady);
    raw.addEventListener("input", updateReady);
    openDialog({
      title: L("导入记忆", "Import memory"),
      body: [
        h("pre.bot-export", {}, prompt),
        h("div", {}, copy),
        raw,
        field(L("目标员工", "Specialist"), bot),
        seatNote,
      ],
      confirm: L("开始导入", "Import"),
      submit: async () => {
        await AN.post("/app/bots/memory/import", { bot: bot.value, raw_text: raw.value });
        await showMemory(bot.value);
        say(L("导入已开始", "Import started"));
      },
    });
    updateReady();
  }

  window.AgentNaveBotsSettings = {
    load,
    refreshSeat: () => open?.refreshSeat?.(),
    hasDrafts: () => drafts.size > 0 || Boolean(open?.dirty || pausedForm?.form.dirty),
    discardDrafts() {
      clearTimeout(jobPollTimer);
      jobPollTimer = 0;
      drafts.clear();
      pausedForm = null;
      closeDialog();
      if (view && memory?.target === target) renderMemory();
    },
  };
}
