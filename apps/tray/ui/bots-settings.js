"use strict";
// Settings → Bot (ADR-0144 / ADR-0153 Phase 2): specialist identities decoupled from CLI/account/model,
// their read-only old rooms and memory center. Chats live in the host: no steward, proposals, team
// rosters, rooms or tuning terminals are made here, while every old Bot, room and the steward's
// assets stay readable. Every write goes through AN.post and a refusal is shown with the server's
// own words (a preview build answers 403).
{
  const { h, L } = AN;
  const S = AN.settings ||= {};
  const GENERAL = "_general";
  const STEWARD = "steward";
  const ID = /^[a-z0-9][a-z0-9_-]{0,63}$/;
  const RESERVED = new Set(["all", "everyone", STEWARD]);
  const PERSONA_FILE = "PERSONA.md";
  const IMPORT_MAX = 100000; // characters, the service's own limit

  let data = null; // GET /app/bots
  let target = GENERAL; // the memory center's page: GENERAL or a bot id
  let memory = null; // { target, view }
  const drafts = new Map(); // bot id -> { text, sha }: unsaved PROFILE.md edits
  let recall = { query: "", matches: null };
  let recallTimer = 0;
  let jobPollTimer = 0;
  let loadSeq = 0, memorySeq = 0;
  let open = null; // the open dialog: { dialog, dirty }
  let view = null; // the page's persistent nodes
  let busy = false;
  let showSetupPrompt = false; // skippable prompt shown after creating a specialist with no clean env

  const botOf = (id) => data?.bots.find((bot) => bot.id === id);
  const botName = (id) => botOf(id)?.name || id;
  const isSteward = (id) => id === STEWARD;
  const importableBots = () => (data?.bots || []).filter((bot) => !isSteward(bot.id));
  const accountOf = (id) => (id ? data?.clean_accounts.find((account) => account.id === id) : null);

  const button = (label, run, attrs = {}, cls = "") => {
    const node = h(`button${cls}`, { type: "button", ...attrs }, label);
    node.addEventListener("click", run);
    return node;
  };
  const badge = (text, tone = "muted") => h(`span.badge.badge-${tone}`, {}, text);
  // A small icon-only button (its glyph is drawn by CSS from data-icon): its label is the aria-label and the tooltip.
  const iconButton = (icon, label, run, cls = "") => button("", run, { "aria-label": label, title: label, "data-icon": icon }, `.icon-btn${cls}`);
  const initialOf = (text) => [...String(text || "?").trim()][0]?.toUpperCase() || "?";
  const tint = (key) => `var(--m${[...String(key)].reduce((sum, ch) => sum + ch.charCodeAt(0), 0) % 8})`;
  // Legacy bound bots keep their model family's portrait; independent specialists use a tinted initial.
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

  // One write at a time: a second click on any button while one is under way does nothing.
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

  // ---------------------------------------------------------------- the page
  function build() {
    const root = document.getElementById("bots-settings");
    const v = {
      alerts: h("div"),
      envPrompt: h("div.bot-env-prompt", { hidden: true }),
      envStatus: h("div.s-muted.bot-env-status", { hidden: true }),
      cleanEntry: button(L("添加独立环境", "Add clean environment"), () => { location.hash = "members"; }, { hidden: true }, ".bot-clean-entry"),
      newBot: button(L("新建 Bot", "New bot"), () => botForm(), {}, ".primary.bot-new"),
      bots: h("div.bot-cards"),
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
      if (isSteward(target)) return;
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
    root.replaceChildren(
      h("header.s-head", {}, h("h1.s-head-title", {}, "Bot"), AN.roleTag("bot"), h("div.s-head-actions", {}, v.cleanEntry, v.newBot), h("p.s-head-note", {}, AN.ROLES.bot.note)),
      v.alerts,
      v.envPrompt,
      v.envStatus,
      h("div.s-group", {}, v.bots),
      v.roomsGroup = h("div.s-group", {}, h("div.bot-group-head", {}, h("h2.s-title", {}, L("旧房间（只读）", "Old rooms (read-only)"))),
        h("p.s-muted.bot-rooms-note", {}, L("对话已回到宿主聊天窗口；旧房间只能查看历史，不能再发言或派活。", "Chats now happen in your host's chat window; old rooms keep their history but can no longer speak or dispatch.")),
        v.rooms),
      h("div.s-group.bot-memory", {}, h("div.bot-group-head", {}, h("h2.s-title", {}, L("记忆中心", "Memory"))), v.tabs, v.memoryError, v.general, v.body),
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
      view.alerts.replaceChildren(h("div.s-alert.is-bad", {}, h("div.s-alert-body", {}, L(`无法读取 Bot：${error.message}`, `Could not load bots: ${error.message}`))));
      return;
    }
    if (seq !== loadSeq) return;
    data = next;
    if (data.clean_accounts.length > 0) showSetupPrompt = false;
    if (target !== GENERAL && !botOf(target)) target = GENERAL;
    render();
    await loadMemory();
  }

  function renderEnvStatus() {
    const clean = data.clean_accounts || [];
    if (!clean.length) {
      view.envStatus.textContent = L(
        "独立环境：尚未配置（可先创建员工，执行前再去客户端设置添加并登录）",
        "Clean environments: none configured yet (you can create specialists first and configure clients before running).",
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
      L(`独立环境：已登记 ${summary}（已登记不代表已登录）`, `Clean environments: ${summary} registered (registered does not mean signed in)`),
    ];
    if (hasAmbiguity) {
      parts.push(L("同源存在多个独立环境，派发前需明确指定", "Multiple clean environments share a source; specify one explicitly when dispatching"));
    }
    view.envStatus.textContent = parts.join(" · ");
    view.envStatus.hidden = false;
  }

  function renderEnvPrompt() {
    const visible = showSetupPrompt && !(data.clean_accounts || []).length;
    view.envPrompt.hidden = !visible;
    if (!visible) {
      view.envPrompt.replaceChildren();
      return;
    }
    view.envPrompt.replaceChildren(
      h("div.s-alert.is-info", {},
        h("div.s-alert-body", {},
          L(
            "已保存员工。当前还没有已配置的独立运行环境（已登记不代表已登录），可前往客户端设置添加并登录，或先跳过稍后再配。",
            "Specialist saved. No clean runtime environment is configured yet (registered does not mean signed in). Configure one in client settings or skip for now.",
          )),
        h("div.bot-env-prompt-actions", {},
          button(L("前往配置", "Configure clients"), () => { location.hash = "members"; }, {}, ".primary.bot-env-go"),
          button(L("跳过", "Skip"), () => { showSetupPrompt = false; renderEnvPrompt(); }, {}, ".ghost.bot-env-skip"))));
  }

  function render() {
    const errors = [data.bots_error, data.rooms_error].filter(Boolean)
      .map((message) => h("div.s-alert.is-bad", {}, h("div.s-alert-body", {}, message)));
    const legacyPerms = (data.legacy_clean_permissions || []).map((item) =>
      h("div.s-alert.is-warn.bot-legacy-perm", { "data-account": item.account_id },
        h("div.s-alert-body", {}, item.message)));
    view.alerts.replaceChildren(...errors, ...legacyPerms);
    view.cleanEntry.hidden = data.clean_accounts.length > 0;
    view.newBot.disabled = Boolean(data.bots_error);
    renderEnvPrompt();
    renderEnvStatus();
    // The steward, from before ADR-0153, is shown first for its history and assets.
    const steward = botOf(STEWARD);
    const others = data.bots.filter((bot) => bot.id !== STEWARD);
    view.bots.replaceChildren(...[...(steward ? [botCard(steward)] : []), ...others.map(botCard)]);
    // Every old room stays listed, a steward's or one whose members are gone included.
    view.rooms.replaceChildren(...data.rooms.map(roomRow));
    view.roomsGroup.hidden = !data.rooms.length;
    renderTabs();
  }

  // ---------------------------------------------------------------- bots
  function botCard(bot) {
    const steward = bot.id === STEWARD;
    const account = accountOf(bot.account);
    const line = String(bot.persona_text || "").split("\n").map((text) => text.replace(/^\s*#+\s*/, "").trim()).find(Boolean);
    const hasLegacy = Boolean(bot.provider || bot.model || bot.account);
    const parts = [];
    if (hasLegacy) {
      if (bot.provider) parts.push(h("span", {}, AN.cliName(bot.provider)));
      if (bot.model) {
        parts.push(h("span", {}, bot.effort ? `${AN.modelName(bot.model)} · ${bot.effort}` : AN.modelName(bot.model)));
      }
      if (bot.account) {
        parts.push(account
          ? h("span", {}, account.label)
          : h("span.is-warn", {}, L("原环境已移除 · 档案保留", "Legacy environment removed · profile kept")));
      }
    } else {
      parts.push(h("span", {}, L("独立身份 · 执行时选工位", "Independent identity · pick seat at run time")));
    }
    if (bot.dir_exists === false) {
      parts.push(h("span.is-warn", {}, L("目录缺失", "Folder missing")));
    }
    const metaLine = h("p.bot-meta", {}, ...parts.flatMap((node, index) => (index ? [" · ", node] : [node])));
    return h("article.s-card.bot-card", { "data-bot": bot.id },
      h("div.bot-card-head", {},
        avatarOf(bot),
        h("div.bot-card-id", {},
          h("div.bot-name-row", {},
            h("b.bot-name", {}, bot.name || (steward ? L("总管", "Steward") : bot.id)),
            steward && badge(L("已停用 · 只读", "Retired · read-only"), "muted")),
          h("p.bot-persona", { title: bot.description }, line || bot.description),
          metaLine)),
      !steward && h("div.bot-corner", {},
        iconButton("edit", L("编辑", "Edit"), () => botForm(bot), ".bot-edit"),
        iconButton("trash", L("删除", "Delete"), () => deleteBot(bot), ".danger.bot-delete")),
      h("div.bot-actions", {},
        button(L("记忆", "Memory"), () => showMemory(bot.id, true), {}, ".ghost.bot-open-memory")));
  }

  function visit(path) {
    const go = () => { if (!window.AgentNaveSettingsFrame?.navigate(path)) location.href = AN.href(path); };
    // The embedded page stays alive behind the office, so only a real page load can lose edits.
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
    if (dialog.open) dialog.close();
    dialog.remove();
  }

  // A dialog with a title, a body and its buttons; `submit` throwing keeps it open with the reason.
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
    open = { dialog, dirty: false, ok };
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

  function botForm(bot) {
    const seed = bot || null;
    const taken = new Set(data.bots.map((item) => item.id).filter((id) => id !== bot?.id));
    const name = input(seed?.name, { name: "name" });
    // Identity ID is immutable once created (ADR-0153 Phase 2); display name stays editable.
    const id = input(seed?.id, bot ? { name: "id", readonly: "" } : { name: "id" });
    const description = input(seed?.description, { name: "description", maxlength: "200" });
    const homeOf = (value) => (value ? `${data.bots_root}/${value}` : "");
    const dir = input(bot?.dir || homeOf(seed?.id), { name: "dir", readonly: "" });
    const persona = h("textarea", { name: "persona", spellcheck: "false" });
    persona.value = bot?.persona_text ?? "";
    const file = h("code", {}, PERSONA_FILE);
    // Typed once, an ID stays as typed; until then it follows the name, and the folder the ID.
    let idTyped = Boolean(bot);
    const followDir = () => { if (!bot?.legacy_dir) dir.value = homeOf(id.value); };
    const followName = () => {
      if (!idTyped) id.value = name.value.trim() ? freeId(slug(name.value) || "bot", taken) : "";
      followDir();
    };
    const ready = () => {
      const idValid = Boolean(bot) || (ID.test(id.value) && !RESERVED.has(id.value) && !taken.has(id.value));
      const valid = idValid && Boolean(description.value.trim());
      if (open) open.ok.disabled = !valid;
    };
    name.addEventListener("input", () => { followName(); ready(); });
    if (!bot) id.addEventListener("input", () => { idTyped = true; followDir(); ready(); });
    description.addEventListener("input", ready);
    openDialog({
      title: bot ? L("编辑 Bot", "Edit bot") : L("新建 Bot", "New bot"),
      body: [
        field(L("名称", "Name"), name),
        field("ID", id),
        field(L("简介", "Description"), description),
        legacySummary(bot),
        field(L("工作目录", "Folder"), dir),
        h("label.bot-field.is-block", {}, h("span", {}, L("人设", "Persona"), " ", file), persona),
      ].filter(Boolean),
      confirm: L("保存", "Save"),
      submit: async () => {
        const body = {
          id: bot ? bot.id : id.value,
          description: description.value.trim(),
          persona_text: persona.value,
        };
        if (bot) body.original_id = bot.id;
        if (name.value.trim()) body.name = name.value.trim();
        // Settings this form does not edit go back as they were; legacy provider/account/model/effort
        // are omitted so the server preserves them on edit without re-validating removed accounts.
        for (const key of ["profile_limit_bytes", "log_window_bytes", "references"]) if (bot?.[key] != null) body[key] = bot[key];
        await AN.post("/app/bots/save", body);
        const createdWithoutEnv = !bot && !(data.clean_accounts || []).length;
        if (createdWithoutEnv) showSetupPrompt = true;
        await load();
      },
    });
    ready();
  }

  function deleteBot(bot) {
    const removeDir = h("input", { type: "checkbox", name: "remove_dir" });
    openDialog({
      title: L(`删除「${bot.name || bot.id}」？`, `Delete “${bot.name || bot.id}”?`),
      body: [h("label.bot-check", {}, removeDir, h("span", {}, L("同时删除本地目录", "Also delete its folder"))), h("code.bot-path", {}, bot.dir)],
      confirm: L("删除", "Delete"),
      danger: true,
      submit: async () => {
        const wantRemoveDir = Boolean(removeDir.checked);
        const res = await AN.post("/app/bots/delete", { id: bot.id, remove_dir: wantRemoveDir });
        drafts.delete(bot.id);
        await load();
        if (wantRemoveDir && res?.removed_dir === false) {
          say(L("已删除 Bot 配置，本地目录已保留", "Bot deleted; folder kept"));
        }
      },
    });
  }

  // ---------------------------------------------------------------- rooms
  const kindLabel = (kind) => (kind === "direct" ? L("单聊", "Direct") : L("群聊", "Group"));
  // A member deleted since keeps the id it had in the room.
  function roomRow(room) {
    return h("div.s-row.is-lead.bot-room-row", { "data-room": room.id },
      h("span.s-label", {}, badge(kindLabel(room.kind)), h("b", {}, room.title), room.removed ? badge(L("房间已删除", "Room deleted")) : null, h("span.bot-room-members", {}, room.bots.map(botName).join(L("、", ", ")))),
      h("div.btn-group", {},
        button(L("查看历史", "View history"), () => visit(roomPath(room.id)), {}, ".bot-room-open")));
  }

  // ---------------------------------------------------------------- memory center
  function renderTabs() {
    const tab = (key, label) => button(label, () => showMemory(key),
      { role: "tab", "aria-selected": key === target ? "true" : "false", "data-target": key }, key === target ? ".segment-btn.active" : ".segment-btn");
    view.tabs.replaceChildren(
      tab(GENERAL, L("通用记忆", "General")),
      ...data.bots.map((bot) => tab(bot.id, bot.name || bot.id)));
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
    const readOnly = isSteward(target);
    const text = drafts.get(target)?.text ?? current.profile ?? "";
    if (view.profile.value !== text) view.profile.value = text;
    view.profile.readOnly = readOnly;
    AN.setAttr(view.profile, "readonly", readOnly ? "" : null);
    view.save.hidden = readOnly;
    renderUsage();
    view.importer.disabled = !importableBots().length;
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
    view.save.disabled = isSteward(target) || !draft || bytes > limit;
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
    if (!draft || isSteward(key)) return;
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
    if (!candidates.length) return;
    const prompt = memory?.view.export_prompt || "";
    const initial = target === GENERAL || isSteward(target) ? "" : target;
    const bot = select(candidates.map((item) => [item.id, item.name || item.id]), initial, { name: "bot" });
    const seats = Array.isArray(data?.import_seats) ? data.import_seats : [];
    const seat = h("select", { name: "seat" });
    const seatField = field(L("执行工位", "Execution seat"), seat);
    const seatNote = h("p.s-muted.is-warn.bot-import-seat-note", { hidden: true });
    const raw = h("textarea", { name: "raw_text", maxlength: String(IMPORT_MAX), spellcheck: "false", "aria-label": L("粘贴导出的记忆", "Paste exported memory"), placeholder: L("粘贴导出的记忆", "Paste exported memory") });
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
        field("Bot", bot),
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
