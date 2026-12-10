"use strict";
// Settings → Bot (ADR-0144): the bots, their rooms and the memory center. Every write goes through
// AN.post and a refusal is shown with the server's own words (a preview build answers 403).
{
  const { h, L } = AN;
  const S = AN.settings ||= {};
  const GENERAL = "_general";
  const STEWARD = "steward";
  const OFFER_DRAFT_KEY = "agentnave:bot-offer-draft";
  const ID = /^[a-z0-9][a-z0-9_-]{0,63}$/;
  const RESERVED = new Set(["all", "everyone", STEWARD]);
  const EFFORTS = { claude: ["low", "medium", "high", "xhigh", "max"], codex: ["minimal", "low", "medium", "high", "xhigh"], antigravity: [] };
  const PROVIDERS = Object.keys(EFFORTS);
  const IMPORT_MAX = 100000; // characters, the service's own limit

  let data = null; // GET /app/bots
  let stewardDraft = { provider: "", account: "", model: "", effort: "" };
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

  const botOf = (id) => data?.bots.find((bot) => bot.id === id);
  const botName = (id) => botOf(id)?.name || id;
  const accountOf = (id) => data?.clean_accounts.find((account) => account.id === id);
  const personaFile = (provider) => (provider === "claude" ? "CLAUDE.md" : "AGENTS.md");
  const modelsOf = (provider) => (data?.models_by_provider?.[provider] || []).map((model) => (typeof model === "string" ? { id: model } : model));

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
  // The bot's portrait is its model family's character; without one, its first letter on a colour of its own.
  function avatarOf(bot) {
    const box = h("span.bot-avatar", { "aria-hidden": "true" });
    if (AN.art?.head && AN.art?.character) box.append(AN.art.head(AN.art.character(bot.provider, bot.model)));
    else {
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
      stewardToggle: h("input.switch-input", { type: "checkbox", "aria-label": L("总管", "Steward") }),
      cleanEntry: button(L("添加干净账号", "Add clean account"), () => { location.hash = "members"; }, { hidden: true }, ".bot-clean-entry"),
      newBot: button(L("新建 Bot", "New bot"), () => botForm(), {}, ".primary.bot-new"),
      setup: h("div.s-group.bot-setup"),
      bots: h("div.bot-cards"),
      newRoom: button(L("新建房间", "New room"), () => roomForm(), {}, ".bot-room-new"),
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
    v.stewardToggle.addEventListener("change", () => {
      const enabled = v.stewardToggle.checked;
      void write(async () => {
        try {
          await AN.post("/app/bots/steward/toggle", { enabled });
          await load();
        } catch (error) {
          v.stewardToggle.checked = !enabled;
          throw error;
        }
      });
    });
    v.stewardSwitch = h("label.bot-steward-switch", {}, h("span", {}, L("总管", "Steward")), v.stewardToggle);
    v.profile.addEventListener("input", () => {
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
      h("header.s-head", {}, h("h1.s-head-title", {}, "Bot"), AN.roleTag("bot"), h("div.s-head-actions", {}, v.cleanEntry, v.stewardSwitch, v.newBot), h("p.s-head-note", {}, AN.ROLES.bot.note)),
      v.alerts,
      v.setup,
      h("div.s-group", {}, v.bots),
      h("div.s-group", {}, h("div.bot-group-head", {}, h("h2.s-title", {}, L("房间", "Rooms")), v.newRoom), v.rooms),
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
    const stewardEnabled = data.steward_enabled !== false;
    if (target !== GENERAL && (!botOf(target) || (!stewardEnabled && target === STEWARD))) target = GENERAL;
    render();
    consumeOfferDraft();
    await loadMemory();
  }

  function consumeOfferDraft() {
    try {
      const raw = sessionStorage.getItem(OFFER_DRAFT_KEY);
      if (!raw) return;
      sessionStorage.removeItem(OFFER_DRAFT_KEY);
      const draft = JSON.parse(raw);
      if (draft && typeof draft === "object") botForm(null, draft);
    } catch { /* ignore invalid draft */ }
  }

  function visibleBots() {
    const stewardEnabled = data.steward_enabled !== false;
    return data.bots.filter((bot) => stewardEnabled || bot.id !== STEWARD);
  }

  function visibleRooms() {
    const stewardEnabled = data.steward_enabled !== false;
    return data.rooms.filter((room) => stewardEnabled || !room.bots.includes(STEWARD));
  }

  function render() {
    const stewardEnabled = data.steward_enabled !== false;
    view.stewardToggle.checked = stewardEnabled;
    view.alerts.replaceChildren(...[data.bots_error, data.rooms_error].filter(Boolean)
      .map((message) => h("div.s-alert.is-bad", {}, h("div.s-alert-body", {}, message))));
    view.cleanEntry.hidden = data.clean_accounts.length > 0;
    view.newBot.disabled = !data.clean_accounts.length;
    const shownBots = visibleBots();
    view.newRoom.disabled = !shownBots.length;
    const steward = botOf(STEWARD);
    const others = data.bots.filter((bot) => bot.id !== STEWARD);
    view.setup.replaceChildren(...(stewardEnabled && !steward ? [stewardSetupCard()] : []));
    view.bots.replaceChildren(...[...(stewardEnabled && steward ? [botCard(steward)] : []), ...others.map(botCard)]);
    view.rooms.replaceChildren(...visibleRooms().map(roomRow));
    renderTabs();
  }

  function stewardSetupCard() {
    const provider = select(
      PROVIDERS.map((value) => [value, AN.cliName(value)]),
      stewardDraft.provider || data.clean_accounts[0]?.provider || PROVIDERS[0],
      { name: "steward_provider", "aria-label": "CLI" },
    );
    const account = h("select", { name: "steward_account", "aria-label": L("干净账号", "Clean account") });
    const model = h("select", { name: "steward_model", "aria-label": L("模型", "Model") });
    const effort = h("select", { name: "steward_effort", "aria-label": L("推理档", "Effort") });
    const effortField = field(L("推理档", "Effort"), effort);
    const addAccount = button(
      L("添加并登录干净账号", "Add & sign in clean account"),
      () => {
        if (typeof S.openAddDialog === "function") S.openAddDialog(provider.value);
        else location.hash = "members";
      },
      {},
      ".bot-steward-add-account",
    );
    const submit = button(L("完成设置", "Finish setup"), () => write(async () => {
      const body = {
        id: STEWARD,
        name: L("总管", "Steward"),
        description: L("引导建 Bot、按全员名单转交任务并解答用法", "Guides bot creation, delegates to all bots, and answers questions"),
        provider: provider.value,
        account: account.value,
        model: model.value,
        setup_steward: true,
        team: [],
      };
      if (effort.value && !effortField.hidden) body.effort = effort.value;
      await AN.post("/app/bots/save", body);
      stewardDraft = { provider: "", account: "", model: "", effort: "" };
      await load();
    }), {}, ".primary.bot-steward-submit");

    const sync = () => {
      const kind = provider.value;
      stewardDraft.provider = kind;
      const accounts = data.clean_accounts.filter((item) => item.provider === kind);
      setOptions(account, accounts.length ? accounts.map((item) => [item.id, item.label]) : [["", L("暂无干净账号", "No clean account")]], stewardDraft.account);
      account.disabled = !accounts.length;
      stewardDraft.account = account.value;
      const models = modelsOf(kind);
      setOptions(model, models.length ? models.map((item) => [item.id, AN.modelName(item.id)]) : [["", L("暂无可用模型", "No models")]], stewardDraft.model);
      model.disabled = !models.length;
      stewardDraft.model = model.value;
      const own = models.find((item) => item.id === model.value)?.efforts;
      const levels = [...new Set((own || EFFORTS[kind] || []).filter(Boolean))];
      setOptions(effort, [["", L("默认", "Default")], ...levels.map((level) => [level, level])], stewardDraft.effort);
      effortField.hidden = !levels.length;
      stewardDraft.effort = effort.value;
      submit.disabled = !accounts.length || !account.value || !model.value;
    };
    provider.addEventListener("change", () => { stewardDraft.account = ""; stewardDraft.model = ""; stewardDraft.effort = ""; sync(); });
    account.addEventListener("change", () => { stewardDraft.account = account.value; submit.disabled = !account.value || !model.value; });
    model.addEventListener("change", () => { stewardDraft.model = model.value; stewardDraft.effort = ""; sync(); });
    effort.addEventListener("change", () => { stewardDraft.effort = effort.value; });
    sync();

    return h("article.s-card.bot-card.bot-steward-setup", { "data-bot": STEWARD },
      h("div.bot-card-head", {},
        h("b.bot-name", {}, L("总管", "Steward")),
        badge(L("待设置", "Needs setup"), "accent")),
      h("div.bot-steward-grid", {},
        field("CLI", provider),
        field(L("干净账号", "Clean account"), h("div.bot-steward-account-row", {}, account, addAccount)),
        field(L("模型", "Model"), model),
        effortField),
      h("div.bot-actions", {}, submit));
  }

  // ---------------------------------------------------------------- bots
  function botCard(bot) {
    const isSteward = bot.id === STEWARD;
    const account = accountOf(bot.account);
    const line = String(bot.persona_text || "").split("\n").map((text) => text.replace(/^\s*#+\s*/, "").trim()).find(Boolean);
    const otherCount = data.bots.filter((item) => item.id !== STEWARD).length;
    const meta = [AN.cliName(bot.provider), bot.effort ? `${AN.modelName(bot.model)} · ${bot.effort}` : AN.modelName(bot.model)];
    const tail = [
      account ? h("span", {}, account.label) : h("span.is-bad", {}, L("账号缺失", "Account missing")),
      isSteward
        ? h("span", {}, L(`全员 ${otherCount}`, `All ${otherCount}`))
        : (bot.team?.length > 0 && h("span", {}, L(`团队 ${bot.team.length}`, `Team ${bot.team.length}`))),
      bot.dir_exists === false && h("span.is-warn", {}, L("目录缺失", "Folder missing")),
      bot.memory === false && h("span", {}, L("通用记忆已关", "General memory off")),
    ].filter(Boolean);
    const metaLine = h("p.bot-meta", {}, ...[...meta.map((text) => h("span", {}, text)), ...tail].flatMap((node, index) => (index ? [" · ", node] : [node])));
    return h("article.s-card.bot-card", { "data-bot": bot.id },
      h("div.bot-card-head", {},
        avatarOf(bot),
        h("div.bot-card-id", {},
          h("div.bot-name-row", {},
            h("b.bot-name", {}, bot.name || (isSteward ? L("总管", "Steward") : bot.id)),
            isSteward && badge(L("内置", "Built-in"), "run")),
          h("p.bot-persona", { title: bot.description }, line || bot.description),
          metaLine)),
      h("div.bot-corner", {},
        iconButton("edit", L("编辑", "Edit"), () => botForm(bot), ".bot-edit"),
        !isSteward && iconButton("trash", L("删除", "Delete"), () => deleteBot(bot), ".danger.bot-delete")),
      h("div.bot-actions", {},
        button(L("对话", "Chat"), () => chat(bot.id), {}, ".bot-chat"),
        button(L("调教终端", "Terminal"), () => terminal(bot), {}, ".ghost.bot-terminal"),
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

  // The bot's direct room, made on first use.
  function chat(botId) {
    return write(async () => {
      let room = data.rooms.find((item) => item.kind === "direct" && item.bots[0] === botId);
      if (!room) {
        const id = freeId(`dm-${botId}`, new Set(data.rooms.map((item) => item.id)));
        ({ room } = await AN.post("/app/bots/rooms/save", { id, kind: "direct", title: botName(botId).slice(0, 120), bots: [botId] }));
        data.rooms.push(room);
        view.rooms.replaceChildren(...visibleRooms().map(roomRow));
      }
      visit(roomPath(room.id));
    });
  }

  function terminal(bot) {
    return write(async () => {
      const { session } = await AN.post("/app/bots/terminal", { bot_id: bot.id, cols: 100, rows: 30, light: document.documentElement.dataset.theme === "light" });
      visit(`/chat/term-${session.id}`);
    });
  }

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

  function botForm(bot, offerDraft = null) {
    const isSteward = bot?.id === STEWARD;
    const seed = bot || offerDraft || null;
    const taken = new Set(data.bots.map((item) => item.id).filter((id) => id !== bot?.id));
    const name = input(seed?.name, { name: "name" });
    const id = input(seed?.id, { name: "id", disabled: isSteward });
    const description = input(seed?.description, { name: "description", maxlength: "200" });
    const provider = select(PROVIDERS.map((value) => [value, AN.cliName(value)]), seed?.provider || data.clean_accounts[0]?.provider, { name: "provider" });
    const account = h("select", { name: "account" });
    const model = input(seed?.model, { name: "model", list: "bot-models" });
    const models = h("datalist", { id: "bot-models" });
    const effort = h("select", { name: "effort" });
    const effortField = field(L("推理档", "Effort"), effort);
    // Every bot lives in <memory root>/bots/<id> (ADR-0151); the folder only shows where.
    const homeOf = (value) => (value ? `${data.memory_root}/bots/${value}` : "");
    const dir = input(bot?.dir || homeOf(seed?.id), { name: "dir", readonly: "" });
    const memorySwitch = h("input", { type: "checkbox", name: "memory" });
    memorySwitch.checked = seed?.memory !== false;
    const persona = h("textarea", { name: "persona", spellcheck: "false" });
    persona.value = bot?.persona_text ?? offerDraft?.persona ?? "";
    const file = h("code");
    const team = isSteward ? null : teamEditor(bot, () => id.value);
    // Typed once, an ID stays as typed; until then it follows the name, and the folder the ID.
    let idTyped = Boolean(bot || offerDraft?.id);
    const followDir = () => { dir.value = homeOf(id.value); };
    const followName = () => {
      if (!idTyped) id.value = name.value.trim() ? freeId(slug(name.value) || "bot", taken) : "";
      followDir();
    };
    const followProvider = () => {
      const kind = provider.value;
      setOptions(account, data.clean_accounts.filter((item) => item.provider === kind).map((item) => [item.id, item.label]), seed?.account);
      models.replaceChildren(...modelsOf(kind).map((item) => h("option", { value: item.id })));
      file.textContent = bot?.provider === kind && bot.persona_filename ? bot.persona_filename : personaFile(kind);
      followModel();
    };
    const followModel = () => {
      const own = modelsOf(provider.value).find((item) => item.id === model.value)?.efforts;
      const levels = [...new Set([...(own || EFFORTS[provider.value]), bot?.provider === provider.value && bot.effort].filter(Boolean))];
      setOptions(effort, [["", L("默认", "Default")], ...levels.map((level) => [level, level])], effort.value || bot?.effort || "");
      effortField.hidden = !levels.length;
    };
    const ready = () => {
      const idValid = isSteward ? id.value === STEWARD : (ID.test(id.value) && !RESERVED.has(id.value) && !taken.has(id.value));
      const valid = idValid && description.value.trim() && account.value && model.value.trim();
      if (open) open.ok.disabled = !valid;
    };
    name.addEventListener("input", () => { followName(); ready(); });
    id.addEventListener("input", () => { idTyped = true; followDir(); team?.refresh(); ready(); });
    description.addEventListener("input", ready);
    provider.addEventListener("change", () => { model.value = ""; effort.value = ""; followProvider(); ready(); });
    account.addEventListener("change", ready);
    model.addEventListener("input", () => { followModel(); ready(); });
    followProvider();
    openDialog({
      title: bot ? L("编辑 Bot", "Edit bot") : L("新建 Bot", "New bot"),
      body: [
        field(L("名称", "Name"), name),
        field("ID", id),
        field(L("简介", "Description"), description),
        field("CLI", provider),
        field(L("干净账号", "Clean account"), account),
        field(L("模型", "Model"), model),
        models,
        effortField,
        field(L("工作目录", "Folder"), dir),
        h("label.bot-check", {}, memorySwitch, h("span", {}, L("通用记忆", "General memory"))),
        team?.node || null,
        h("label.bot-field.is-block", {}, h("span", {}, L("人设", "Persona"), " ", file), persona),
      ].filter(Boolean),
      confirm: L("保存", "Save"),
      submit: async () => {
        const body = {
          id: id.value, description: description.value.trim(), provider: provider.value, account: account.value,
          model: model.value.trim(), persona_text: persona.value, team: team ? team.value() : [], memory: memorySwitch.checked,
        };
        if (bot) body.original_id = bot.id;
        if (offerDraft?.offer_id) body.offer_id = offerDraft.offer_id;
        if (name.value.trim()) body.name = name.value.trim();
        if (effort.value && !effortField.hidden) body.effort = effort.value;
        // Settings this form does not edit go back as they were.
        for (const key of ["profile_limit_bytes", "log_window_bytes", "references"]) if (bot?.[key] != null) body[key] = bot[key];
        await AN.post("/app/bots/save", body);
        await load();
      },
    });
    ready();
  }

  // Whom the bot may dispatch to (ADR-0144 §8): other bots and AgentNave's own seats, never itself.
  function teamEditor(bot, currentId) {
    const members = (bot?.team || []).map((member) => ({ ...member }));
    const seats = data.available_seats || [];
    const key = (member) => `${member.kind}:${member.id}`;
    const name = (member) => (member.kind === "bot" ? botName(member.id) : seats.find((seat) => seat.id === member.id)?.label || member.id);
    const list = h("div.bot-team");
    const target = h("select.bot-team-target", { name: "team_target", "aria-label": L("成员", "Member") });
    const note = input("", { name: "team_note", maxlength: "200", placeholder: L("一句话简介", "One-line note"), "aria-label": L("一句话简介", "One-line note") });
    const dirty = () => { if (open) open.dirty = true; };
    const add = button(L("添加", "Add"), () => {
      const [kind, ...rest] = target.value.split(":");
      if (!target.value || !rest.length) return;
      const text = note.value.trim();
      members.push({ kind, id: rest.join(":"), ...(text ? { description: text } : {}) });
      note.value = "";
      dirty();
      refresh();
    }, {}, ".bot-team-add");
    function row(member) {
      const text = input(member.description, { maxlength: "200", placeholder: L("一句话简介", "One-line note"), "aria-label": L("一句话简介", "One-line note") });
      text.className = "bot-team-note";
      text.addEventListener("input", () => { member.description = text.value; });
      return h("div.bot-team-row", { "data-member": key(member) },
        badge(member.kind === "bot" ? "Bot" : L("工位", "Seat")),
        h("span.bot-team-name", { title: member.id }, name(member)),
        text,
        button("×", () => {
          members.splice(members.indexOf(member), 1);
          dirty();
          refresh();
        }, { "aria-label": L("移除", "Remove") }, ".bot-team-remove"));
    }
    function refresh() {
      list.replaceChildren(...members.map(row));
      const own = new Set([bot?.id, currentId(), STEWARD].filter(Boolean));
      const taken = new Set(members.map(key));
      const bots = data.bots.filter((item) => item.id !== STEWARD && !own.has(item.id) && !taken.has(`bot:${item.id}`));
      const free = seats.filter((seat) => !taken.has(`seat:${seat.id}`));
      const kept = target.value;
      target.replaceChildren(
        ...(bots.length ? [h("optgroup", { label: "Bot" }, ...bots.map((item) => h("option", { value: `bot:${item.id}` }, item.name || item.id)))] : []),
        ...(free.length ? [h("optgroup", { label: L("AgentNave 工位", "AgentNave seats") }, ...free.map((seat) => h("option", { value: `seat:${seat.id}` }, seat.label || seat.id)))] : []));
      const values = [...bots.map((item) => `bot:${item.id}`), ...free.map((seat) => `seat:${seat.id}`)];
      target.value = values.includes(kept) ? kept : values[0] || "";
      target.disabled = add.disabled = !values.length;
    }
    refresh();
    return {
      node: h("div.bot-field.is-block", {}, h("span", {}, L("团队名单", "Team")), list, h("div.bot-team-pick", {}, target, note, add)),
      refresh,
      value: () => members.map(({ kind, id, description }) => (description?.trim() ? { kind, id, description: description.trim() } : { kind, id })),
    };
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
  function roomRow(room) {
    return h("div.s-row.is-lead.bot-room-row", { "data-room": room.id },
      h("span.s-label", {}, badge(kindLabel(room.kind)), h("b", {}, room.title), h("span.bot-room-members", {}, room.bots.map(botName).join(L("、", ", ")))),
      h("div.btn-group", {},
        button(L("打开", "Open"), () => visit(roomPath(room.id)), {}, ".bot-room-open"),
        iconButton("edit", L("编辑", "Edit"), () => roomForm(room), ".bot-room-edit"),
        iconButton("trash", L("删除", "Delete"), () => deleteRoom(room), ".danger.bot-room-delete")));
  }

  function roomForm(room) {
    const kind = select([["direct", kindLabel("direct")], ["group", kindLabel("group")]], room?.kind || "direct", { name: "kind" });
    const title = input(room?.title, { name: "title", maxlength: "120" });
    const members = new Set(room?.bots || []);
    const list = h("div.bot-members", { role: "group" });
    const lead = h("select", { name: "lead_bot" });
    const leadField = field(L("默认响应", "Default responder"), lead);
    const cwd = input(room?.cwd, { name: "cwd" });
    const access = select([["read", L("只读", "Read only")], ["write", L("读写", "Read and write")]], room?.access || "read", { name: "access" });
    const eligibleBots = () => (kind.value === "group" ? visibleBots().filter((bot) => bot.id !== STEWARD) : visibleBots());
    const chosen = () => eligibleBots().map((bot) => bot.id).filter((id) => members.has(id));
    const ready = () => {
      const count = chosen().length;
      if (open) open.ok.disabled = !title.value.trim() || (kind.value === "direct" ? count !== 1 : count < 1 || count > 16);
    };
    const followMembers = () => {
      leadField.hidden = kind.value === "direct";
      setOptions(lead, [["", L("无", "None")], ...chosen().map((id) => [id, botName(id)])], lead.value || room?.lead_bot || "");
      ready();
    };
    const renderMembers = () => {
      const direct = kind.value === "direct";
      const candidates = eligibleBots();
      const allowed = new Set(candidates.map((bot) => bot.id));
      for (const id of [...members]) if (!allowed.has(id)) members.delete(id);
      if (direct && members.size > 1) {
        const first = chosen()[0];
        members.clear();
        members.add(first);
      }
      list.replaceChildren(...candidates.map((bot) => {
        const box = h("input", { type: direct ? "radio" : "checkbox", name: "bot-room-member", value: bot.id });
        box.checked = members.has(bot.id);
        box.addEventListener("change", () => {
          if (direct) members.clear();
          if (box.checked) members.add(bot.id);
          else members.delete(bot.id);
          followMembers();
        });
        return h("label.bot-check", {}, box, h("span", {}, bot.name || bot.id));
      }));
      followMembers();
    };
    kind.addEventListener("change", renderMembers);
    title.addEventListener("input", ready);
    renderMembers();
    openDialog({
      title: room ? L("编辑房间", "Edit room") : L("新建房间", "New room"),
      body: [
        field(L("类型", "Type"), kind),
        field(L("标题", "Title"), title),
        h("div.bot-field", {}, h("span", {}, L("成员", "Members")), list),
        leadField,
        field(L("工作目录", "Folder"), cwd),
        field(L("权限", "Access"), access),
      ],
      confirm: L("保存", "Save"),
      submit: async () => {
        const body = {
          id: room?.id || freeId(slug(title.value) || "room", new Set(data.rooms.map((item) => item.id))),
          kind: kind.value, title: title.value.trim(), bots: chosen(), access: access.value,
        };
        if (room) body.original_id = room.id;
        if (kind.value === "group" && lead.value) body.lead_bot = lead.value;
        if (cwd.value.trim()) body.cwd = cwd.value.trim();
        await AN.post("/app/bots/rooms/save", body);
        await load();
      },
    });
    ready();
  }

  function deleteRoom(room) {
    openDialog({
      title: L(`删除房间「${room.title}」？`, `Delete room “${room.title}”?`),
      body: [],
      confirm: L("删除", "Delete"),
      danger: true,
      submit: async () => {
        await AN.post("/app/bots/rooms/delete", { id: room.id });
        await load();
      },
    });
  }

  // ---------------------------------------------------------------- memory center
  function renderTabs() {
    const tab = (key, label) => button(label, () => showMemory(key),
      { role: "tab", "aria-selected": key === target ? "true" : "false", "data-target": key }, key === target ? ".segment-btn.active" : ".segment-btn");
    view.tabs.replaceChildren(
      tab(GENERAL, L("通用记忆", "General")),
      ...visibleBots().map((bot) => tab(bot.id, bot.name || bot.id)));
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
    const text = drafts.get(target)?.text ?? current.profile ?? "";
    if (view.profile.value !== text) view.profile.value = text;
    renderUsage();
    view.importer.disabled = !visibleBots().length;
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
    view.save.disabled = !draft || bytes > limit;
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
    if (!draft) return;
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
    const prompt = memory?.view.export_prompt || "";
    const bot = select(visibleBots().map((item) => [item.id, item.name || item.id]), target === GENERAL ? "" : target, { name: "bot" });
    const raw = h("textarea", { name: "raw_text", maxlength: String(IMPORT_MAX), spellcheck: "false", "aria-label": L("粘贴导出的记忆", "Paste exported memory"), placeholder: L("粘贴导出的记忆", "Paste exported memory") });
    const copy = button(L("一键复制提示词", "Copy prompt"), async () => {
      try {
        await navigator.clipboard.writeText(prompt);
        copy.textContent = L("已复制", "Copied");
      } catch {
        copy.textContent = L("复制失败", "Copy failed");
      }
    }, {}, ".bot-copy-prompt");
    raw.addEventListener("input", () => { if (open) open.ok.disabled = !raw.value.trim(); });
    openDialog({
      title: L("导入记忆", "Import memory"),
      body: [
        h("pre.bot-export", {}, prompt),
        h("div", {}, copy),
        raw,
        field("Bot", bot),
      ],
      confirm: L("开始导入", "Import"),
      submit: async () => {
        await AN.post("/app/bots/memory/import", { bot: bot.value, raw_text: raw.value });
        await showMemory(bot.value);
        say(L("导入已开始", "Import started"));
      },
    }).ok.disabled = true;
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
