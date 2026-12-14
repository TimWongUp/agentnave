"use strict";
// Settings → Specialists (ADR-0144 / ADR-0153 Phases 2–3): specialist identities decoupled from
// CLI/account/model, explicit per-specialist SKILL.md references, memory center, and subordinate
// read-only archive for retired steward & old rooms. Every write goes through AN.post and any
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
  let target = GENERAL; // memory center tab: GENERAL or a specialist id
  let memory = null; // { target, view }
  const drafts = new Map(); // specialist id -> { text, sha }: unsaved PROFILE.md edits
  let recall = { query: "", matches: null };
  let recallTimer = 0;
  let jobPollTimer = 0;
  let loadSeq = 0, memorySeq = 0;
  let open = null; // open dialog: { dialog, dirty, ok }
  let view = null; // persistent DOM nodes
  let busy = false;
  let showSetupPrompt = false; // skippable prompt shown after creating a specialist with no clean env
  let setupPromptDismissed = false; // once skipped in this session, creating another specialist does not re-nag

  const botOf = (id) => data?.bots.find((bot) => bot.id === id);
  const botName = (id) => botOf(id)?.name || id;
  const isSteward = (id) => id === STEWARD;
  const isMigrationBlocked = () => Boolean(typeof data?.bots_migration === "string" && data.bots_migration);
  const importableBots = () => (data?.bots || []).filter((bot) => !isSteward(bot.id));
  const accountOf = (id) => (id ? data?.clean_accounts.find((account) => account.id === id) : null);
  const installedCleanProviders = () =>
    (S.cleanProviders || []).filter((provider) => S.detected?.[provider]?.installed);
  const openClientEnv = (provider = null) => {
    if (typeof S.openClientEnvironment === "function") S.openClientEnvironment(provider);
    else location.hash = "members";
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
      envPrompt: h("div.bot-env-prompt", { hidden: true }),
      envStatus: h("div.s-muted.bot-env-status", { hidden: true }),
      cleanEntry: button(L("客户端与环境", "Clients & environments"), () => openClientEnv(null), { hidden: true }, ".bot-clean-entry"),
      newBot: button(L("新建员工", "New specialist"), () => botForm(), {}, ".primary.bot-new"),
      bots: h("div.s-card.bot-list"),
      archiveSummary: h("summary.s-title.is-fold.bot-archive-summary"),
      archiveSteward: h("div.s-card.bot-archive-steward"),
      rooms: h("div.s-card.bot-rooms"),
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
    v.archiveGroup = h("details.s-group.bot-archive", {},
      v.archiveSummary,
      h("div.bot-archive-body", {}, v.archiveSteward, v.rooms));
    root.replaceChildren(
      h("header.s-head", {},
        h("h1.s-head-title", {}, L("专业员工", "Specialists")),
        h("div.s-head-actions", {}, v.cleanEntry, v.newBot)),
      v.alerts,
      v.envPrompt,
      v.envStatus,
      h("div.s-group", {}, v.bots),
      h("div.s-group.bot-memory", {},
        h("div.bot-group-head", {}, h("h2.s-title", {}, L("记忆与档案", "Memory"))),
        v.tabs, v.memoryError, v.general, v.body),
      v.archiveGroup,
      v.toast);
    window.addEventListener("agentnave:accounts-changed", () => { if (data) void load(); });
    return v;
  }

  async function load() {
    view ||= build();
    const seq = ++loadSeq;
    let next;
    try {
      next = await AN.load("/app/bots");
    } catch (error) {
      if (seq !== loadSeq) return;
      view.alerts.replaceChildren(h("div.s-alert.is-bad", {},
        h("div.s-alert-body", {}, L(`无法读取专业员工：${error.message}`, `Could not load specialists: ${error.message}`))));
      return;
    }
    if (seq !== loadSeq) return;
    data = next;
    if (data.clean_accounts.length > 0) {
      showSetupPrompt = false;
      setupPromptDismissed = false;
    }
    if (target !== GENERAL && !botOf(target)) target = GENERAL;
    render();
    await loadMemory();
  }

  function renderEnvStatus() {
    const clean = data.clean_accounts || [];
    if (showSetupPrompt && !clean.length) {
      view.envStatus.hidden = true;
      return;
    }
    if (!clean.length) {
      view.envStatus.textContent = L(
        "运行环境：尚未配置（可先建档，执行前再去「客户端与环境」添加并登录）",
        "Runtime environments: none configured yet (you can create specialists first and set up clients before running).",
      );
      view.envStatus.hidden = false;
      return;
    }
    const byProvider = new Map();
    const bySource = new Map();
    for (const acc of clean) {
      byProvider.set(acc.provider, (byProvider.get(acc.provider) || 0) + 1);
      const srcKey = `${acc.provider}:${acc.shares || "default"}`;
      bySource.set(srcKey, (bySource.get(srcKey) || 0) + 1);
    }
    const summary = [...byProvider.entries()]
      .map(([prov, count]) => `${AN.cliName(prov)} ×${count}`)
      .join(L("、", ", "));
    const hasAmbiguity = [...bySource.values()].some((count) => count > 1);
    const parts = [
      L(`运行环境：已登记 ${summary}（已登记不代表已登录，可复用于多位员工）`, `Runtime environments: ${summary} registered (registered does not mean signed in; reusable across specialists)`),
    ];
    if (hasAmbiguity) {
      parts.push(L("同源存在多个独立环境，派发前需明确指定", "Multiple clean environments share a source; specify one explicitly when dispatching"));
    }
    view.envStatus.replaceChildren(
      h("span", {}, parts.join(" · ")),
      button(L("管理 ›", "Manage ›"), () => openClientEnv(clean[0].provider), {}, ".bot-env-manage"),
    );
    view.envStatus.hidden = false;
  }

  function renderEnvPrompt() {
    const visible = showSetupPrompt && !(data.clean_accounts || []).length;
    view.envPrompt.hidden = !visible;
    view.cleanEntry.hidden = (data.clean_accounts || []).length > 0 || visible;
    if (!visible) {
      view.envPrompt.replaceChildren();
      return;
    }
    const clients = installedCleanProviders();
    const clientButtons = clients.length
      ? clients.map((provider, idx) => button(
        L(`去配置 ${AN.cliName(provider)}`, `Set up ${AN.cliName(provider)}`),
        () => openClientEnv(provider),
        { "data-provider": provider },
        idx === 0 ? ".primary.bot-env-go" : ".bot-env-go-client",
      ))
      : [button(L("前往客户端与环境", "Clients & environments"), () => openClientEnv(null), {}, ".primary.bot-env-go")];
    view.envPrompt.replaceChildren(
      h("div.s-alert.is-info", {},
        h("div.s-alert-body", {},
          L(
            "已保存员工。当前还没有已配置的独立运行环境（已登记不代表已登录），可直接前往相应客户端添加并登录，或先跳过稍后再配。",
            "Specialist saved. No isolated environment is configured yet (registered does not mean signed in). Configure a client now or skip for later.",
          )),
        h("div.bot-env-prompt-actions", {},
          ...clientButtons,
          button(L("跳过", "Skip"), () => {
            showSetupPrompt = false;
            setupPromptDismissed = true;
            renderEnvPrompt();
            renderEnvStatus();
          }, {}, ".ghost.bot-env-skip"))));
  }

  function render() {
    const errors = [data.bots_error, data.rooms_error].filter(Boolean)
      .map((message) => h("div.s-alert.is-bad", {}, h("div.s-alert-body", {}, message)));
    const migration = isMigrationBlocked()
      ? [h("div.s-alert.is-warn.bot-migration-alert", {}, h("div.s-alert-body", {}, data.bots_migration))]
      : [];
    const hasExistingBots = Array.isArray(data.bots) && data.bots.length > 0;
    const upgradeNote = !data.bots_error && !migration.length && hasExistingBots && Number.isInteger(data.bots_version) && data.bots_version < 3
      ? [h("div.s-alert.is-warn.bot-upgrade-note", {}, h("div.s-alert-body", {}, L(
        `当前专业员工配置仍是旧格式（v${data.bots_version}）；保存员工或前往「通用记忆」更换目录时将由托盘自动升到 v3，之后旧版应用不能再写入员工经验。`,
        `Specialist settings still use the old format (v${data.bots_version}). Saving a specialist or changing the folder under General memory upgrades to v3; older app versions can no longer write specialist experience afterwards.`,
      )))]
      : [];
    const legacyPerms = (data.legacy_clean_permissions || []).map((item) =>
      h("div.s-alert.is-warn.bot-legacy-perm", { "data-account": item.account_id },
        h("div.s-alert-body", {}, item.message)));
    view.alerts.replaceChildren(...errors, ...migration, ...upgradeNote, ...legacyPerms);
    view.newBot.disabled = Boolean(data.bots_error || migration.length);
    renderEnvPrompt();
    renderEnvStatus();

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

    // Subordinate read-only archive: retired steward + old rooms stay accessible without competing
    // with the primary specialist workflow.
    const hasArchive = Boolean(steward) || data.rooms.length > 0;
    view.archiveGroup.hidden = !hasArchive;
    if (hasArchive) {
      const archiveParts = [];
      if (steward) archiveParts.push(L("总管", "Steward"));
      if (data.rooms.length) archiveParts.push(L(`${data.rooms.length} 个旧房间`, `${data.rooms.length} old rooms`));
      view.archiveSummary.replaceChildren(
        L("历史归档（只读）", "History archive (read-only)"),
        h("span.s-title-aside", {}, archiveParts.join(" · ")));
      view.archiveSteward.replaceChildren(...(steward ? [stewardRow(steward)] : []));
      view.rooms.replaceChildren(...data.rooms.map(roomRow));
    } else {
      view.archiveSteward.replaceChildren();
      view.rooms.replaceChildren();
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

  function specialistRow(bot) {
    const account = accountOf(bot.account);
    const entries = skillEntriesOf(bot);
    const hasMissingSkills = entries.some((item) => !item.ok);
    const hasLegacy = Boolean(bot.provider || bot.model || bot.account);
    const metaParts = [skillSummaryNode(bot)];
    if (hasLegacy) {
      const legacyBits = [];
      if (bot.provider) legacyBits.push(AN.cliName(bot.provider));
      if (bot.model) legacyBits.push(bot.effort ? `${AN.modelName(bot.model)} · ${bot.effort}` : AN.modelName(bot.model));
      if (bot.account) {
        legacyBits.push(account ? account.label : null);
      }
      if (legacyBits.filter(Boolean).length) {
        metaParts.push(h("span", {}, L(`沿用旧绑定：${legacyBits.filter(Boolean).join(" · ")}`, `Legacy binding: ${legacyBits.filter(Boolean).join(" · ")}`)));
      }
      if (bot.account && !account) {
        metaParts.push(h("span.is-warn", {}, L("原环境已移除 · 档案保留", "Legacy environment removed · profile kept")));
      }
    } else {
      metaParts.push(h("span", {}, L("独立身份", "Independent")));
    }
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

  function stewardRow(bot) {
    return h("article.bot-row.bot-card.is-readonly", { "data-bot": bot.id },
      avatarOf(bot),
      h("div.bot-row-main", {},
        h("div.bot-name-row", {},
          h("b.bot-name", {}, bot.name || L("总管", "Steward")),
          badge(L("已停用 · 只读", "Retired · read-only"), "muted")),
        h("p.bot-desc", { title: bot.description }, bot.description)),
      h("div.bot-row-actions", {},
        button(L("查看记忆", "View memory"), () => showMemory(bot.id, true), {}, ".ghost.bot-open-memory")));
  }

  function visit(path) {
    const go = () => { if (!window.AgentNaveSettingsFrame?.navigate(path)) location.href = AN.href(path); };
    if (!window.AgentNaveSettingsFrame && S.confirmLeave?.(go)) return;
    go();
  }

  const freeId = (wanted, taken) => {
    const base = wanted.slice(0, 60);
    let id = base;
    for (let n = 2; taken.has(id) || RESERVED.has(id); n += 1) id = `${base}-${n}`;
    return id;
  };
  const slug = (text) => String(text).toLowerCase().replace(/[^a-z0-9_]+/g, "-").replace(/^[-_]+|[-_]+$/g, "").slice(0, 60);
  const roomPath = (id) => `/chat/?botRoom=${encodeURIComponent(id)}`;

  // ---------------------------------------------------------------- dialogs
  function closeDialog() {
    if (!open) return;
    const { dialog } = open;
    open = null;
    if (dialog.open && globalThis.ANMotion?.dialogClose) globalThis.ANMotion.dialogClose(dialog, () => dialog.remove());
    else { if (dialog.open) dialog.close(); dialog.remove(); }
  }

  function openDialog({ title, body, confirm, danger = false, submit }) {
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

  function legacySummary(bot) {
    if (!bot || !(bot.provider || bot.account || bot.model)) return null;
    const acc = accountOf(bot.account);
    const parts = [
      bot.provider ? AN.cliName(bot.provider) : null,
      bot.model ? (bot.effort ? `${AN.modelName(bot.model)} · ${bot.effort}` : AN.modelName(bot.model)) : null,
      bot.account ? (acc ? acc.label : `${bot.account} (${L("已移除", "removed")})`) : null,
    ].filter(Boolean);
    return field(
      L("旧执行来源", "Legacy source"),
      input(parts.join(" · "), { name: "legacy_source", readonly: "" }),
    );
  }

  function botForm(bot, options = {}) {
    const seed = bot || null;
    const taken = new Set(data.bots.map((item) => item.id).filter((id) => id !== bot?.id));
    const name = input(seed?.name, bot
      ? { name: "name", placeholder: L("例如：视频剪辑师", "e.g. Video Editor") }
      : { name: "name", required: "", placeholder: L("必填，例如：视频剪辑师", "Required, e.g. Video Editor") });
    const nameError = h("p.bot-name-error", { role: "alert", hidden: true });
    const id = input(seed?.id, bot ? { name: "id", readonly: "" } : { name: "id" });
    const description = input(seed?.description, { name: "description", maxlength: "200", placeholder: L("一句话说明负责什么工作", "One line describing this specialist's responsibility") });
    const homeOf = (value) => (value ? `${data.bots_root}/${value}` : "");
    const dir = input(bot?.dir || homeOf(seed?.id), { name: "dir", readonly: "" });
    const persona = h("textarea", {
      name: "persona",
      spellcheck: "false",
      placeholder: L("可选：补充工作方式、输出风格或注意事项", "Optional: working style, output format, or preferences"),
    });
    persona.value = bot?.persona_text ?? "";

    // Skills draft state: untouched edit omits `skills` on save; any add/remove/relink marks touched
    // so `[]` explicitly clears on save.
    let draftSkills = skillEntriesOf(bot);
    let skillsTouched = false;
    let pickingSkill = false;

    const skillsList = h("div.bot-skill-list");
    const addSameBtn = button(L("同库添加", "Add from library"), () => addSkillsFromLastRoot(), { hidden: true }, ".ghost.bot-skill-add-same");
    const addSkillBtn = button(L("添加技能", "Add skill"), () => addSkills(), {}, ".bot-skill-add");

    const skillKey = (item) => `${item.root}\0${item.path}`;
    const lastValidRoot = () => {
      for (let i = draftSkills.length - 1; i >= 0; i -= 1) {
        if (draftSkills[i].ok && draftSkills[i].root) return draftSkills[i].root;
      }
      return null;
    };

    function markSkillsChanged() {
      skillsTouched = true;
      if (open) open.dirty = true;
      renderSkillsEditor();
    }

    async function pickFilesInRoot(rootPath) {
      const res = await AN.post("/app/bots/skills/pick-file", { root: rootPath, multiple: true });
      const picked = Array.isArray(res?.skills) ? res.skills : [];
      const rejected = Array.isArray(res?.rejected) ? res.rejected : [];
      if (rejected.length) open?.setError(rejected.join("；"));
      if (!picked.length) return;
      const existing = new Set(draftSkills.map(skillKey));
      let added = 0;
      for (const item of picked) {
        const entry = {
          root: item.root,
          path: item.path,
          ok: Boolean(item.ok),
          status: item.status || "ok",
          resolved_path: item.resolved_path || null,
          reason: item.reason || null,
        };
        const key = skillKey(entry);
        if (!existing.has(key)) {
          existing.add(key);
          draftSkills.push(entry);
          added += 1;
        }
      }
      if (added > 0) markSkillsChanged();
    }

    async function addSkills() {
      if (pickingSkill || busy) return;
      pickingSkill = true;
      open?.setError("");
      try {
        const pickedRoot = await AN.post("/app/bots/skills/pick-root", {});
        if (!pickedRoot?.root) return;
        await pickFilesInRoot(pickedRoot.root);
      } catch (error) {
        open?.setError(error.message);
      } finally {
        pickingSkill = false;
      }
    }

    async function addSkillsFromLastRoot() {
      const rootPath = lastValidRoot();
      if (!rootPath || pickingSkill || busy) return;
      pickingSkill = true;
      open?.setError("");
      try {
        await pickFilesInRoot(rootPath);
      } catch (error) {
        open?.setError(error.message);
      } finally {
        pickingSkill = false;
      }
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

    function renderSkillsEditor() {
      addSameBtn.hidden = !lastValidRoot();
      if (!draftSkills.length) {
        skillsList.replaceChildren(h("p.s-muted.bot-skill-empty", {}, L("未关联技能", "No skills linked")));
        return;
      }
      skillsList.replaceChildren(...draftSkills.map((item, idx) =>
        h("div.bot-skill-item", { "data-skill-index": String(idx), "data-skill-status": item.status },
          h("div.bot-skill-info", {},
            h("div.bot-skill-head", {},
              h("code.bot-skill-path", {}, item.path),
              skillStatusBadge(item)),
            h("code.bot-skill-root", { title: item.root }, item.root),
            !item.ok && item.reason && h("p.bot-skill-reason", {}, item.reason)),
          h("div.bot-skill-actions", {},
            !item.ok && button(L("重联", "Relink"), () => relinkSkill(idx), {}, ".bot-skill-relink"),
            button(L("移除", "Remove"), () => removeSkill(idx), {}, ".danger.bot-skill-remove")))));
    }

    const skillsSection = h("div.bot-skills-section", {},
      h("div.bot-skills-bar", {},
        h("span.bot-skills-label", {}, L("技能", "Skills")),
        h("div.bot-skills-btns", {}, addSameBtn, addSkillBtn)),
      skillsList);

    let idTyped = Boolean(bot);
    const idError = h("p.bot-id-error", { role: "alert", hidden: true });
    const advancedAside = h("span.bot-advanced-aside");
    const syncAdvancedAside = () => {
      const bits = [];
      if (id.value) bits.push(id.value);
      if (bot && (bot.provider || bot.account || bot.model)) bits.push(L("含旧绑定", "Legacy binding"));
      advancedAside.textContent = bits.join(" · ");
    };
    const followDir = () => { if (!bot?.legacy_dir) dir.value = homeOf(id.value); };
    const followName = () => {
      if (!idTyped) id.value = name.value.trim() ? freeId(slug(name.value) || "specialist", taken) : "";
      followDir();
      syncAdvancedAside();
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
      const showIdErr = !bot && idTyped && Boolean(idErr);
      idError.textContent = showIdErr ? idErr : "";
      idError.hidden = !showIdErr;
      const missingName = !bot && !name.value.trim() && !id.value && Boolean(description.value.trim());
      nameError.textContent = missingName ? L("请先填写员工名称", "Enter a specialist name first") : "";
      nameError.hidden = !missingName;
      const valid = idValid && Boolean(description.value.trim());
      if (open) open.ok.disabled = !valid;
    };
    name.addEventListener("input", () => { followName(); ready(); });
    if (!bot) id.addEventListener("input", () => { idTyped = true; followDir(); syncAdvancedAside(); ready(); });
    description.addEventListener("input", ready);

    renderSkillsEditor();
    syncAdvancedAside();

    const advancedSection = h("details.bot-form-advanced", {},
      h("summary.bot-form-advanced-summary", {},
        L("高级信息", "Advanced"),
        advancedAside),
      h("div.bot-form-advanced-body", {},
        field(L("标识（ID）", "ID"), id),
        idError,
        legacySummary(bot),
        field(L("工作目录", "Folder"), dir)));

    openDialog({
      title: bot ? L("编辑员工", "Edit specialist") : L("新建员工", "New specialist"),
      body: [
        field(L("名称", "Name"), name),
        nameError,
        field(L("职责", "Responsibility"), description),
        skillsSection,
        h("label.bot-field.is-block", {}, h("span", {}, L("人设", "Persona")), persona),
        advancedSection,
      ],
      confirm: L("保存", "Save"),
      submit: async () => {
        const body = {
          id: bot ? bot.id : id.value,
          description: description.value.trim(),
          persona_text: persona.value,
        };
        if (bot) body.original_id = bot.id;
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
        await AN.post("/app/bots/save", body);
        const createdWithoutEnv = !bot && !(data.clean_accounts || []).length && !setupPromptDismissed;
        if (createdWithoutEnv) showSetupPrompt = true;
        await load();
      },
    });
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
        if (wantRemoveDir && res?.removed_dir === false) {
          say(L("已删除员工配置，本地目录已保留", "Specialist deleted; folder kept"));
        }
      },
    });
  }

  // ---------------------------------------------------------------- old rooms (read-only)
  const kindLabel = (kind) => (kind === "direct" ? L("单聊", "Direct") : L("群聊", "Group"));
  function roomRow(room) {
    return h("div.s-row.is-lead.bot-room-row", { "data-room": room.id },
      h("span.s-label", {},
        badge(kindLabel(room.kind)),
        h("b", {}, room.title),
        room.removed ? badge(L("房间已删除", "Room deleted")) : null,
        h("span.bot-room-members", {}, room.bots.map(botName).join(L("、", ", ")))),
      h("div.btn-group", {},
        button(L("查看历史", "View history"), () => visit(roomPath(room.id)), {}, ".bot-room-open")));
  }

  // ---------------------------------------------------------------- memory center
  function renderTabs() {
    const tab = (key, label) => button(label, () => showMemory(key),
      { role: "tab", "aria-selected": key === target ? "true" : "false", "data-target": key },
      key === target ? ".segment-btn.active" : ".segment-btn");
    const active = data.bots.filter((bot) => !isSteward(bot.id));
    const steward = botOf(STEWARD);
    view.tabs.replaceChildren(
      tab(GENERAL, L("通用记忆", "General")),
      ...active.map((bot) => tab(bot.id, bot.name || bot.id)),
      ...(steward ? [tab(steward.id, steward.name || L("总管", "Steward"))] : []));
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

  function hasValidLegacyBinding(bot) {
    return Boolean(bot && bot.provider && bot.model && bot.account && accountOf(bot.account));
  }

  function importForm() {
    const candidates = importableBots();
    if (!candidates.length || isMigrationBlocked()) return;
    const prompt = memory?.view.export_prompt || "";
    const initial = target === GENERAL || isSteward(target) ? "" : target;
    const bot = select(candidates.map((item) => [item.id, item.name || item.id]), initial, { name: "bot" });
    const seats = Array.isArray(data?.import_seats) ? data.import_seats : [];
    const seat = h("select", { name: "seat" });
    const seatField = field(L("执行工位", "Execution seat"), seat);
    const seatNote = h("p.s-muted.is-warn.bot-import-seat-note", { hidden: true });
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
    const syncSeatOptions = () => {
      const selected = botOf(bot.value);
      const legacyOk = hasValidLegacyBinding(selected);
      const seatItems = seats.map((item) => [
        item.id,
        item.model ? `${item.label || item.id} · ${AN.modelName(item.model)}` : (item.label || item.id),
      ]);
      if (legacyOk) {
        setOptions(seat, [["", L("沿用原绑定（默认）", "Use legacy binding (default)")], ...seatItems], seat.value);
        seatField.hidden = false;
        seatNote.hidden = true;
      } else if (seatItems.length) {
        setOptions(seat, seatItems, seat.value);
        seatField.hidden = false;
        seatNote.hidden = true;
      } else {
        setOptions(seat, [], "");
        seatField.hidden = true;
        seatNote.textContent = L(
          "该员工未绑定有效独立环境，且当前没有可用的本地工位；请先在工位设置中配置支持独立环境的本地工位。",
          "This specialist has no active legacy binding and no local seat is configured; configure a local seat first.",
        );
        seatNote.hidden = false;
      }
      updateReady();
    };
    const updateReady = () => {
      const selected = botOf(bot.value);
      const canRun = hasValidLegacyBinding(selected) || Boolean(seat.value);
      if (open) open.ok.disabled = !raw.value.trim() || !canRun;
    };
    bot.addEventListener("change", syncSeatOptions);
    seat.addEventListener("change", updateReady);
    raw.addEventListener("input", updateReady);
    openDialog({
      title: L("导入记忆", "Import memory"),
      body: [
        h("pre.bot-export", {}, prompt),
        h("div", {}, copy),
        raw,
        field(L("目标员工", "Specialist"), bot),
        seatField,
        seatNote,
      ],
      confirm: L("开始导入", "Import"),
      submit: async () => {
        const body = { bot: bot.value, raw_text: raw.value };
        if (seat.value) body.seat = seat.value;
        await AN.post("/app/bots/memory/import", body);
        await showMemory(bot.value);
        say(L("导入已开始", "Import started"));
      },
    });
    syncSeatOptions();
  }

  window.AgentNaveBotsSettings = {
    load,
    hasDrafts: () => drafts.size > 0 || Boolean(open?.dirty),
    discardDrafts() {
      clearTimeout(jobPollTimer);
      jobPollTimer = 0;
      drafts.clear();
      closeDialog();
      if (view && memory?.target === target) renderMemory();
    },
  };
}
