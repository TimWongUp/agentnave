"use strict";
{
  // Settings -> 编排与工位: the seat table (seats.json, ADR-0155) and the decision model
  // (decision-model.json). The table says who picks a seat (the main assistant or the decision
  // model), whether a tier's candidates are drawn at random, and holds the role groups, custom cards
  // and image cards. Both come from GET /app/seats; each saves by itself through its own section of
  // autosave.js. A card or source not complete yet stays on the page and out of the file.

  const S = AN.settings ||= {};
  const { $, DIFFICULTIES, el, sameJson } = S;
  const L = (zh, en) => (AN.L ? AN.L(zh, en) : zh);

  const CUSTOM = "custom";
  const IMAGE = "image";
  const PICKERS = ["boss", "decision"];
  const LEVELS = DIFFICULTIES.map(([level]) => level);
  const MAX_SEATS = 255;
  const ROLE_MAX = 40;
  const DESCRIPTION_MAX = 200;

  let loadError = null; // Why the first GET /app/seats failed; shown instead of 正在读取.
  let saved = null; // GET /app/seats: { document, error, model, model_error, key_set, keys, key_previews, key_error, providers }.
  let loadSeq = 0; // Stale GET /app/seats replies arriving after a newer load or save are dropped.
  let draft = null; // The table as edited (see fromTable), or null.
  let sourceDraft = null; // { provider, model, base_url } when the decision model differs from saved; else null.
  const providerDrafts = new Map(); // provider -> { provider, model, base_url } kept while browsing other platforms in this draft.
  const catalogs = new Map(); // `${provider}|${base_url}` -> { state: "loading" | "ready" | "error", models, error }
  let keyDraft = "";
  let keyBusy = false;
  let confirmDeleteKey = false;
  let manualModel = false; // The model id is typed: chosen in the list's last entry, or typed since.
  let keyMessage = null; // { text, error }
  let modelConfirmed = false; // The user confirmed the model an older file could not name (model_needed).
  let cardCount = 0;
  const expanded = new Set(); // Expanded custom and image cards and the decision model row, kept in memory.
  const DECISION = "decision";

  const roleCatalog = () => S.roleCatalog?.() || [];
  const catalogEntry = (kind) => roleCatalog().find((entry) => entry.group === kind);
  const defaultGroups = () => roleCatalog().filter((entry) => entry.legacy_enabled).map((entry) => entry.group);
  const groupId = (entry, level) => `${entry.seat_prefix}-${level}`;
  // A seat's pick as the selects edit it: CLI, account, model, effort, fast, weight (left out at 1, as the
  // file leaves it out, and kept while the random switch hides it) and fallbacks.
  const bare = ({ provider, account, acp_profile, model, effort, fast, weight, fallbacks }) => ({ provider, ...(account ? { account } : {}), ...(provider === "acp" && acp_profile ? { acp_profile } : {}), model, ...(effort ? { effort } : {}), ...(fast ? { fast } : {}), ...(weight && weight !== 1 ? { weight } : {}), ...(fallbacks?.length ? { fallbacks: fallbacks.map((pick) => S.withWeight(pick, pick.weight)) } : {}) });
  const picked = (pick) => Boolean(pick?.provider && pick?.model);

  // The page's form of the table: { picker, random_candidates, enabled_roles, groups: { group: {
  // level: pick } }, images: [{ cid, id, role, description, pick }], cards: [{ cid, role, description,
  // seats: { level: { id, ...pick } } }] }, one custom card per specialty and one image card
  // per seat. Labels keep what a group seat was saved with, so a table read and written back is the
  // same file.
  let labels = new Map(); // id -> { role, description }
  function fromTable(doc) {
    const table = {
      picker: doc?.picker === "decision" ? "decision" : "boss",
      random_candidates: doc?.random_candidates === true,
      enabled_roles: Array.isArray(doc?.enabled_roles) ? [...doc.enabled_roles] : defaultGroups(),
      groups: {}, images: [], cards: [],
    };
    for (const seat of doc?.seats || []) {
      if (seat.kind === IMAGE) {
        table.images.push({ cid: `i${++cardCount}`, id: seat.id, role: seat.role, description: seat.description, pick: bare(seat) });
      } else if (seat.kind === CUSTOM) {
        let card = table.cards.find((one) => one.role === seat.role);
        if (!card) table.cards.push(card = { cid: `c${++cardCount}`, role: seat.role, description: seat.description, seats: {} });
        card.seats[seat.difficulty] = { id: seat.id, ...bare(seat) };
      } else (table.groups[seat.kind] ||= {})[seat.difficulty] = bare(seat);
    }
    return table;
  }
  function toTable(table) {
    const label = (id, role, description) => labels.get(id) || { role, description };
    const groupSeats = roleCatalog().flatMap((entry) => LEVELS.filter((level) => picked(table.groups[entry.group]?.[level])).map((level) => {
      const id = groupId(entry, level);
      return { id, kind: entry.group, ...label(id, entry.name_zh, entry.scope_zh), access: entry.access, difficulty: level, ...bare(table.groups[entry.group][level]) };
    }));
    const own = table.cards.flatMap((card) => LEVELS.filter((level) => card.seats[level]).map((level) => {
      const role = card.role.trim();
      return { id: card.seats[level].id, kind: CUSTOM, role, description: card.description.trim() || role, difficulty: level, ...bare(card.seats[level]) };
    }));
    const image = table.images.filter((card) => picked(card.pick)).map((card) => {
      const role = card.role.trim();
      return { id: card.id, kind: IMAGE, role, description: card.description.trim() || role, access: "write", ...bare(card.pick) };
    });
    const order = roleCatalog().map((entry) => entry.group);
    return {
      version: 1, picker: table.picker, random_candidates: table.random_candidates,
      enabled_roles: order.filter((group) => table.enabled_roles.includes(group)),
      seats: [...groupSeats, ...own, ...image],
    };
  }
  // The file in the order and shape the page writes, to compare with the draft.
  const canon = (doc) => ({ ...doc, seats: [...doc.seats].sort((a, b) => (a.id < b.id ? -1 : 1)) });

  // The saved table is made into the page's form once per load, so a card keeps its handle; after a
  // save it is the form that was saved.
  let base = { of: null, catalog: false, table: null };
  function setBase(form) {
    labels = new Map((saved?.document?.seats || []).filter((seat) => catalogEntry(seat.kind)).map((seat) => [seat.id, { role: seat.role, description: seat.description }]));
    base = { of: saved?.document, catalog: roleCatalog().length > 0, table: form };
  }
  function savedForm() {
    // The fixed role catalog is read anew with the page; only its first arrival changes the form.
    if (base.of !== saved?.document || base.catalog !== roleCatalog().length > 0) setBase(fromTable(saved?.document));
    return base.table;
  }
  const table = () => draft || savedForm();
  const locked = () => !saved || Boolean(saved.error) || !saved.document || !roleCatalog().length;

  // What a custom card (three tiers) or an image card (one pick) still lacks, by cid.
  function problems(list) {
    const found = new Map();
    const named = new Set();
    for (const card of list) {
      const role = card.role.trim();
      const text = !role ? L("还没有名称", "No name yet")
        : named.has(role) ? L("名称与另一张卡片重复", "Another card has the same name")
        : card.seats && !Object.keys(card.seats).length ? L("至少要设置一档", "At least one level has to be set")
        : !card.seats && !picked(card.pick) ? L("还没有选模型", "No model yet") : null;
      if (text) found.set(card.cid, text);
      named.add(role);
    }
    return found;
  }
  // The table as it can be saved now: a card not complete yet stays as the file has it, or out.
  function savable(current) {
    const complete = (list, before) => {
      const lacking = problems(list);
      return list.map((card) => (lacking.has(card.cid) ? before.find((one) => one.cid === card.cid) : card)).filter(Boolean);
    };
    return { ...current, cards: complete(current.cards, savedForm().cards), images: complete(current.images, savedForm().images) };
  }
  // What stays of the draft after a save that failed: the cards it never sent.
  function unsentDraft() {
    const form = savedForm();
    const cards = S.unsentCards(draft.cards, form.cards, problems(draft.cards), "cid");
    const images = S.unsentCards(draft.images, form.images, problems(draft.images), "cid");
    return cards || images ? { ...form, cards: cards || form.cards, images: images || form.images } : null;
  }
  const tableDue = () => Boolean(draft) && !locked() && !sameJson(canon(toTable(savable(draft))), canon(toTable(savedForm())));
  const tableUnsaved = () => tableDue() || (Boolean(draft) && !locked() && problems(draft.cards).size + problems(draft.images).size > 0);
  const picker = () => (saved && !saved.error ? table().picker : "boss");
  const randomCandidates = () => table().random_candidates;

  // The decision sources the service offers, as the tray described them; Gemini alone while it did not.
  const GEMINI = { id: "gemini", name_zh: "Google Gemini", name_en: "Google Gemini", key: "required", fixed_model: false, default_model: "gemini-decision-2", models: [{ id: "gemini-decision-2", name: "gemini-decision-2" }, { id: "gemini-decision-1", name: "gemini-decision-1" }], catalog: false, custom_url: false };
  const sources = () => (saved?.providers?.length ? saved.providers : [GEMINI]);
  const sourceMeta = (id) => sources().find((one) => one.id === id) || sources()[0];
  const offered = (id) => sources().some((one) => one.id === id);
  const sourceName = (meta) => L(meta.name_zh, meta.name_en);
  // A file may name a source the service no longer offers: it shows as none chosen (ADR-0149).
  const NO_SOURCE = { provider: "", model: "", base_url: "" };
  const savedSource = () => {
    const document = saved?.model;
    if (document?.decision_provider && !offered(document.decision_provider)) return NO_SOURCE;
    const meta = sourceMeta(document?.decision_provider || "gemini");
    return { provider: meta.id, model: meta.fixed_model ? meta.default_model : document?.decision_model || meta.default_model || "", base_url: document?.decision_base_url || "" };
  };
  const source = () => sourceDraft || savedSource();
  const keySet = (id) => (saved?.keys ? saved.keys[id] === true : id === "gemini" && Boolean(saved?.key_set));
  const sourceChanged = () => Boolean(sourceDraft) && !sameJson(sourceDraft, savedSource());

  const fileModel = () => {
    const { provider, model, base_url } = source();
    const meta = sourceMeta(provider);
    const address = base_url.trim().replace(/\/+$/, "");
    return {
      version: 1,
      ...(provider === "gemini" ? {} : { decision_provider: provider }),
      decision_model: meta.fixed_model ? meta.default_model : model.trim(),
      ...(meta.custom_url && address ? { decision_base_url: address } : {}),
    };
  };
  // The older file still names a decision model the service will not swap for the default: the user
  // confirms what the page shows, even unchanged.
  const modelNeeded = () => Boolean(saved?.model_needed);
  const modelDirty = () => Boolean(saved && !saved.model_error) && (sourceChanged() || modelConfirmed);
  // What the source picked still lacks: until it can run, the one saved before stays in use.
  const modelLacks = () => {
    if (!modelDirty()) return null;
    const { provider } = source();
    const missing = sourceProblem();
    if (missing || provider === savedSource().provider || sourceMeta(provider).key === "optional" || keySet(provider)) return missing;
    return L(`还没有保存 ${sourceName(sourceMeta(provider))} 的密钥`, `No ${sourceName(sourceMeta(provider))} API key saved yet`);
  };

  // Ids of the user's own seats and added image cards are random and never those of a group,
  // `image-generator` or auto.
  const takenIds = () => new Set([...table().cards.flatMap((card) => Object.values(card.seats).map((seat) => seat.id)), ...table().images.map((card) => card.id)]);
  function freshId(taken) {
    let id;
    do id = `s-${Math.random().toString(16).slice(2, 8).padEnd(6, "0")}`;
    while (taken.has(id));
    return id;
  }

  // The table is drawn with the rest of the orchestration page.
  const render = () => S.renderOrchestration?.();

  // Typing (`rerender` off) saves once the field is left; everything else saves at once.
  function edit(next, rerender = true) {
    draft = next;
    if (!rerender) return S.updateControls();
    render();
    S.advancedEdited();
  }
  const editTable = (patch, rerender = true) => edit({ ...table(), ...patch }, rerender);
  function setPicker(value) {
    if (!PICKERS.includes(value)) return;
    showDecision(value === "decision");
    editTable({ picker: value });
  }
  const setRandomCandidates = (on) => editTable({ random_candidates: Boolean(on) });

  // The groups in the shape the orchestration page's role rows edit, and the image cards' picks
  // while there are any: { enabled_roles, [group]: { level: pick }, image_generation: [pick] }.
  function view() {
    const current = table();
    const images = current.images.filter((card) => picked(card.pick)).map((card) => card.pick);
    return { enabled_roles: current.enabled_roles, ...current.groups, ...(images.length ? { image_generation: images } : {}) };
  }
  function setView(next) {
    const groups = Object.fromEntries(roleCatalog().map((entry) => [entry.group, Object.fromEntries(LEVELS
      .filter((level) => picked(next[entry.group]?.[level])).map((level) => [level, bare(next[entry.group][level])]))])
      .filter(([, seats]) => Object.keys(seats).length));
    editTable({ enabled_roles: next.enabled_roles ?? table().enabled_roles, groups });
  }

  const editCard = (cid, patch, rerender = true) => editTable({ cards: table().cards.map((card) => (card.cid === cid ? { ...card, ...patch } : card)) }, rerender);
  const removeCard = (cid) => {
    expanded.delete(cid);
    editTable({ cards: table().cards.filter((card) => card.cid !== cid) });
  };
  function setSeat(cid, level, next) {
    const card = table().cards.find((one) => one.cid === cid);
    const seats = { ...card.seats };
    if (!picked(next)) delete seats[level];
    else seats[level] = { id: seats[level]?.id || freshId(takenIds()), ...bare(next) };
    editCard(cid, { seats });
  }
  const editImage = (cid, patch, rerender = true) => editTable({ images: table().images.map((card) => (card.cid === cid ? { ...card, ...patch } : card)) }, rerender);
  // An image row is expanded by its key, as S.imageSeatRow names it.
  const imageKey = (cid) => `seats/${cid}`;
  const removeImage = (cid) => {
    expanded.delete(imageKey(cid));
    editTable({ images: table().images.filter((card) => card.cid !== cid) });
  };
  function addImage() {
    if (locked()) return;
    const card = { cid: `i${++cardCount}`, id: freshId(takenIds()), role: "", description: "", pick: null };
    expanded.add(imageKey(card.cid));
    editTable({ images: [...table().images, card] });
  }
  function addCard(preset) {
    if (locked()) return;
    const card = { cid: `c${++cardCount}`, role: "", description: "", seats: {}, ...preset };
    expanded.add(card.cid);
    editTable({ cards: [...table().cards, card] });
  }

  // Every seat the table offers, with the name the page gives it: the groups turned on, the user's
  // own cards and the image cards. A group turned off keeps its models out of use.
  function offeredSeats() {
    if (locked()) return [];
    const current = table();
    const groups = roleCatalog().filter((entry) => current.enabled_roles.includes(entry.group)).flatMap((entry) => DIFFICULTIES
      .filter(([level]) => picked(current.groups[entry.group]?.[level]))
      .map(([level, name]) => ({ name: `${S.roleName(entry)} · ${name}`, seat: current.groups[entry.group][level] })));
    const own = current.cards.flatMap((card) => DIFFICULTIES.filter(([level]) => card.seats[level])
      .map(([level, name]) => ({ name: `${card.role.trim() || L("自定义工位", "Custom seat")} · ${name}`, seat: card.seats[level] })));
    const images = current.images.filter((card) => picked(card.pick)).map((card) => ({ name: card.role.trim() || L("生图", "Image generation"), seat: card.pick }));
    return [...groups, ...own, ...images];
  }

  // What keeps an address from being saved, or null: HTTPS, or HTTP on this machine, no account,
  // query or fragment (not even an empty one), no zero or empty port, at most 512 characters.
  function addressProblem(address) {
    const text = address.trim();
    if (/[\x00-\x1f\x7f]/.test(text)) return L("API 地址无效", "The API address is not valid");
    let url;
    try { url = new URL(text); } catch { return L("API 地址无效", "The API address is not valid"); }
    const normalized = url.href.replace(/\/+$/, "");
    if (text.length > 512 || normalized.length > 512) return L("API 地址过长", "The API address is too long");
    if (url.username || url.password || /[?#]/.test(text) || /^[a-z][a-z0-9+.-]*:\/*[^/]*@/i.test(text)) return L("API 地址不能包含账号、查询参数或片段", "The API address cannot hold an account, query or fragment");
    const authority = text.match(/^[a-z][a-z0-9+.-]*:\/\/([^/?#]*)/i)?.[1];
    if (!authority || authority.includes("\\") || url.port === "0" || authority.endsWith(":")) return L("API 地址无效", "The API address is not valid");
    const host = url.hostname.replace(/^\[|\]$/g, "").toLowerCase();
    const loopback = host === "localhost" || /^127(\.\d{1,3}){3}$/.test(host) || host === "::1";
    if (url.protocol !== "https:" && !(url.protocol === "http:" && loopback)) return L("API 只允许 HTTPS，或本机上的 HTTP", "The API takes HTTPS, or HTTP on this machine");
    return null;
  }

  // What keeps a decision source from being saved, or null.
  function sourceProblem(one = source()) {
    const { provider, model, base_url } = one;
    if (!offered(provider)) return L("请选择决策平台", "Choose a decision platform");
    const meta = sourceMeta(provider);
    if (meta.custom_url && (meta.url_required || base_url.trim())) {
      if (!base_url.trim()) return L("请填写 API 地址", "Enter the API address");
      const found = addressProblem(base_url);
      if (found) return found;
    }
    if (!meta.fixed_model && !model.trim()) return L("请填写决策模型", "Enter a decision model");
    if (!meta.fixed_model && !/^[\x21-\x7e]{1,200}$/.test(model.trim())) return L("决策模型只能是 1 到 200 个可见 ASCII 字符", "The decision model must be 1 to 200 visible ASCII characters");
    return null;
  }
  const modelConfigured = () => {
    if (!saved || saved.model_error || modelNeeded()) return false;
    const current = savedSource();
    if (!offered(current.provider)) return false;
    const meta = sourceMeta(current.provider);
    return meta.key === "optional" ? !sourceProblem(current) : keySet(current.provider);
  };

  const viewingDecision = () => expanded.has(DECISION) && !$("pane-orchestration")?.hidden && document.documentElement?.dataset?.windowHidden !== "true";
  function showDecision(open) {
    if (open) expanded.add(DECISION);
    else expanded.delete(DECISION);
    loadVisibleCatalog();
  }
  function openDecision() {
    showDecision(true);
    renderDecision();
  }

  async function load() {
    const seq = ++loadSeq;
    try {
      const loaded = await S.readSettled(async () => {
        const response = await fetch("/app/seats", { cache: "no-store" });
        if (!response.ok) throw new Error(L(`读取失败（${response.status}）`, `Load failed (${response.status})`));
        return response.json();
      });
      if (seq !== loadSeq) return;
      loadError = null;
      const keepTable = tableUnsaved();
      const keepModel = modelDirty();
      // The cards on the page belong to the table they were read from, which only this page writes.
      if (keepTable || (saved && sameJson(saved.document, loaded.document))) loaded.document = saved.document;
      // A file error while an unsaved draft stands keeps the last good baseline.
      if (!((loaded.error || loaded.model_error) && (keepTable || keepModel))) saved = loaded;
      if (!keepTable) draft = null;
      if (!keepModel) {
        sourceDraft = null;
        manualModel = false;
        loadVisibleCatalog();
      }
    } catch (error) {
      if (seq !== loadSeq) return;
      loadError = L(`无法读取工位设置：${error.message}`, `Failed to load seat settings: ${error.message}`);
      S.showNotice(loadError, true);
    }
    render();
    S.updateControls();
  }

  // Seats whose CLI and model are new here are listed in 应用 first, as the other seats are.
  async function saveTable() {
    const form = savable(draft);
    const doc = toTable(form);
    const before = new Map((saved.document.seats || []).map((seat) => [seat.id, seat]));
    const wasOffered = new Set(offeredFileSeats(toTable(savedForm())).map((seat) => seat.id));
    for (const seat of offeredFileSeats(doc)) {
      const old = before.get(seat.id);
      if (!old || !wasOffered.has(seat.id) || old.provider !== seat.provider || old.model !== seat.model || !sameJson(old.fallbacks || [], seat.fallbacks || [])) await S.listSeatModel(seat);
    }
    const data = await S.postJson("/app/seats", { seats: doc });
    loadSeq++;
    saved = { ...saved, document: doc };
    setBase(form);
    if (!tableUnsaved()) draft = null;
    return data;
  }

  async function saveModel() {
    const taken = sourceDraft;
    const model = fileModel();
    const data = await S.postJson("/app/seats", { model });
    loadSeq++;
    saved = { ...saved, model, model_needed: false };
    modelConfirmed = false;
    if (sourceDraft === taken) dropSourceDraft();
    renderState();
    return data;
  }

  // The seats of a file the service may start: groups turned on, the user's own and the image cards.
  const offeredFileSeats = (doc) => doc.seats.filter((seat) => seat.kind === CUSTOM || seat.kind === IMAGE || doc.enabled_roles.includes(seat.kind));

  function dropSourceDraft() {
    // A key typed for one platform or address must not go to the one shown instead.
    if (sourceDraft && catalogKey(sourceDraft) !== catalogKey(savedSource())) keyDraft = "";
    sourceDraft = null;
    providerDrafts.clear();
    manualModel = false;
    modelConfirmed = false;
  }
  function discard() {
    expanded.clear();
    draft = null;
    dropSourceDraft();
    keyDraft = "";
    confirmDeleteKey = false;
    keyMessage = null;
  }
  // The rows that tell whether the decision model can run, drawn again once no press is under way.
  function renderState() {
    if (!S.deferIfPressed("seats-front", renderState)) renderFront();
  }

  // The platform's own model list: read when it is chosen or refreshed, and kept until the page closes.
  const catalogKey = ({ provider, base_url }) => `${provider}|${base_url.trim()}`;
  const catalogOf = (one) => catalogs.get(catalogKey(one));
  const sameSource = (one) => catalogKey(one) === catalogKey(source());

  async function startCatalog(one, refresh) {
    const meta = sourceMeta(one.provider);
    const key = catalogKey(one);
    const before = catalogs.get(key);
    if (!meta.catalog || before?.state === "loading" || (before && !refresh)) return;
    catalogs.set(key, { state: "loading", models: before?.models || [], error: null });
    const address = one.base_url.trim();
    const query = `provider=${encodeURIComponent(one.provider)}${address ? `&base_url=${encodeURIComponent(address)}` : ""}${refresh ? "&refresh=1" : ""}`;
    try {
      const response = await fetch(`/app/decision-models?${query}`, { cache: "no-store" });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || data.error) throw new Error(data.error || L(`读取失败（${response.status}）`, `Load failed (${response.status})`));
      catalogs.set(key, { state: "ready", models: data.models || [], error: null });
    } catch (error) {
      catalogs.set(key, { state: "error", models: before?.models || [], error: error.message });
    }
    if (sameSource(one)) renderDecision();
  }

  // Platforms whose list comes with choosing them: the open ones, and TypeSafe once its key is saved.
  const listsOnChoice = (provider) => provider === "openrouter" || (provider === "typesafe" && keySet(provider));
  const loadVisibleCatalog = () => {
    const current = savedSource();
    if (saved && !saved.model_error && !sourceChanged() && viewingDecision() && listsOnChoice(current.provider)) startCatalog(current, false);
  };

  function chooseSource(next) {
    const meta = sourceMeta(next.provider);
    sourceDraft = next; // Kept even when it is what is saved: a save under way may be about to change that.
    keyDraft = "";
    confirmDeleteKey = false;
    keyMessage = null;
    manualModel = false;
    const savedBase = next.provider === savedSource().provider ? savedSource().base_url : "";
    const addressUnedited = !meta.custom_url || next.base_url.trim() === savedBase;
    if (viewingDecision() && listsOnChoice(meta.id) && addressUnedited) startCatalog(next, false);
    renderDecision();
    S.advancedEdited();
  }
  const chooseProvider = (id) => {
    const current = source();
    if (sourceDraft) providerDrafts.set(current.provider, { ...current });
    else providerDrafts.delete(current.provider);
    const meta = sourceMeta(id);
    const recalled = providerDrafts.get(id);
    if (recalled) return chooseSource({ ...recalled });
    chooseSource(id === savedSource().provider ? savedSource() : { provider: id, model: meta.default_model || "", base_url: "" });
  };
  const chooseModel = (model, rerender = true) => {
    sourceDraft = { ...source(), model };
    if (!rerender) return S.updateControls();
    renderDecision();
    S.advancedEdited();
  };

  async function storeKey(key) {
    const target = { ...source() };
    const provider = target.provider;
    keyBusy = true;
    confirmDeleteKey = false;
    keyMessage = null;
    renderDecision();
    try {
      const data = await S.postJson("/app/decision-key", { provider, key });
      saved.keys = data.keys || { ...(saved.keys || { gemini: Boolean(saved.key_set) }), [provider]: data.key_set };
      saved.key_previews = data.key_previews || {};
      saved.key_set = data.key_set;
      if (source().provider === provider) {
        keyDraft = "";
        keyMessage = { text: key ? L("密钥已保存", "Key saved") : L("密钥已删除", "Key deleted"), error: false };
        if (key && provider === "typesafe" && viewingDecision()) startCatalog(target, true);
      }
    } catch (error) {
      if (source().provider === provider) keyMessage = { text: error.message, error: true };
    }
    keyBusy = false;
    renderFront();
    S.advancedEdited(); // A source that waited for its key can be saved now.
  }

  // Where the dispatch goes, said for the platform in use: the tip of the platform's row.
  function sentTip(meta) {
    const kept = L("决策模型不接触 CLI，也不改任务内容；任务跑完后，主管照常自己去收结果。", "The decision model never touches a CLI or changes the task; when the work is done, the supervisor collects the result as usual.");
    const what = L("派发任务时，派发内容（过长时只取开头和结尾）、本次权限和候选方向的名称与职责会", "When a task is dispatched, its prompt (only the beginning and end when long), the requested access, and each role's name and responsibilities are ");
    const where = {
      gemini: [
        L("发给 Google 的决策模型；Gemini 免费层的输入可能被用于改进产品；可用地区以 Google 公布的为准。", "sent to Google's decision model. On the Gemini free tier, inputs may be used to improve Google's products. Availability by region follows what Google publishes."),
      ],
      openai: [L("发给 OpenAI 的决策模型。", "sent to OpenAI's decision model.")],
      typesafe: [L("发给 TypeSafe AI 的决策模型。", "sent to TypeSafe AI's decision model.")],
      openrouter: [L("发给 OpenRouter，由它转给你选的决策模型的服务方。", "sent to OpenRouter, which passes them on to the provider of the decision model you chose.")],
      perplexity: [L("发往 Perplexity 的决策模型。", "sent to Perplexity's decision model.")],
      custom: [L("发给上面填的自定义地址对应的服务。", "sent to the service at the custom address above.")],
    }[meta.id];
    return `${what}${where[0]}${kept}`;
  }

  function sourceRow() {
    const chosen = offered(source().provider) ? sourceMeta(source().provider) : null;
    const select = el("select", {
      id: "decision-source", "aria-label": L("决策平台", "Decision platform"), dataset: { focusKey: "decision/provider" },
      onChange: (e) => chooseProvider(e.target.value),
    }, [
      !chosen && el("option", { value: "", disabled: true, selected: true }, L("选择平台", "Choose a platform")),
      ...sources().map((one) => el("option", { value: one.id, selected: one.id === chosen?.id }, sourceName(one))),
    ]);
    return el("div", { className: "s-row is-sub" },
      el("label", { className: "s-label", htmlFor: "decision-source" }, L("决策平台", "Decision platform"), chosen && AN.settings.settingTip(sentTip(chosen))),
      el("div", { className: "s-field" }, select));
  }

  function addressRow() {
    const input = el("input", {
      type: "text", id: "decision-address", maxlength: "512", spellcheck: "false", autocorrect: "off", autocapitalize: "off", autocomplete: "off",
      value: source().base_url, "aria-label": L("API 地址", "API address"), dataset: { focusKey: "decision/address" },
      placeholder: "https://api.example.com/v1",
      onInput: (e) => {
        sourceDraft = { ...source(), base_url: e.target.value };
        S.updateControls();
      },
      onChange: () => S.advancedEdited(),
    });
    return el("div", { className: "s-row is-sub" },
      el("label", { className: "s-label", htmlFor: "decision-address" }, L("API 地址", "API address")),
      el("div", { className: "s-field" }, input));
  }

  // The shared name; an ID it cannot read goes by the platform's own name for it.
  const listedName = ({ id, name }) => (AN.modelChoice ? AN.modelChoice(id, AN.listedModel(id, name)) : name || id);
  function modelOption(model, typing) {
    return el("option", { value: model.id, title: model.id, selected: !typing && model.id === source().model }, listedName(model));
  }

  const MANUAL = "__manual__";

  // A platform with one model shows it. The others offer a choice from the built-in picks and the
  // platform's own list, with a refresh for that list; the model's id is typed only after the list's
  // last entry asks for it or when the model is not in the list, and is the whole row while there is
  // no list.
  function modelRow(meta) {
    const current = source();
    if (meta.fixed_model) {
      return el("div", { className: "s-row is-sub" },
        el("span", { className: "s-label" }, L("决策模型", "Decision model")),
        el("span", { className: "s-value", title: meta.default_model }, listedName({ id: meta.default_model })));
    }
    const listed = catalogOf(current);
    const recommended = meta.models || [];
    const others = (listed?.models || []).filter((model) => !recommended.some((one) => one.id === model.id));
    const known = [...recommended, ...others].some((model) => model.id === current.model);
    const hasList = recommended.length + others.length > 0;
    const typing = hasList && (manualModel || (current.model.trim() !== "" && !known));
    const choose = hasList ? el("select", {
      id: "decision-model", "aria-label": L("决策模型", "Decision model"), dataset: { focusKey: "decision/model" },
      onChange: (e) => {
        manualModel = e.target.value === MANUAL;
        if (manualModel) {
          renderDecision();
          document.getElementById("decision-model-id")?.focus?.();
        } else if (e.target.value) chooseModel(e.target.value);
        else renderDecision();
      },
    },
    el("option", { value: "", disabled: true, selected: !known && !typing }, L("选择模型", "Choose a model")),
    recommended.length ? el("optgroup", { label: L("推荐", "Recommended") }, recommended.map((model) => modelOption(model, typing))) : null,
    others.length ? el("optgroup", { label: L("可用模型", "Available") }, others.map((model) => modelOption(model, typing))) : null,
    el("option", { value: MANUAL, selected: typing }, L("手动输入模型 ID…", "Enter model ID manually…"))) : null;
    const refresh = el("button", {
      type: "button", dataset: { focusKey: "decision/model-refresh" },
      disabled: listed?.state === "loading",
      onClick: () => {
        // What is typed since this row was drawn counts; a custom endpoint is nowhere to ask until its address is typed.
        const now = source();
        if (meta.url_required && !now.base_url.trim()) catalogs.set(catalogKey(now), { state: "error", models: [], error: L("请填写 API 地址", "Enter the API address") });
        else startCatalog(now, true);
        renderDecision();
      },
    }, L("刷新", "Refresh"));
    const typed = hasList && !typing ? null : el("input", {
      type: "text", id: "decision-model-id", maxlength: "200", spellcheck: "false", autocorrect: "off", autocapitalize: "off", autocomplete: "off",
      value: current.model, "aria-label": L("模型 ID", "Model ID"), placeholder: L("模型 ID", "Model ID"), dataset: { focusKey: "decision/model-id" },
      onInput: (e) => {
        if (hasList) manualModel = true;
        chooseModel(e.target.value, false);
      },
      onChange: () => S.advancedEdited(),
    });
    return el("div", { className: "s-row is-sub" },
      el("label", { className: "s-label", htmlFor: hasList ? "decision-model" : "decision-model-id" }, L("决策模型", "Decision model")),
      el("div", { className: "s-stack" },
        el("div", { className: "s-field" }, hasList ? choose : typed, refresh),
        hasList && typed && el("div", { className: "s-field" }, typed),
        listed?.state === "loading" && el("p", { className: "s-muted", role: "status" }, L("正在读取模型列表…", "Loading models…")),
        listed?.state === "error" && el("p", { className: "s-muted is-bad", role: "status" }, listed.error)));
  }

  function keyRow(meta) {
    const name = sourceName(meta);
    const label = L(`${name} 密钥${meta.key === "optional" ? "（可选）" : ""}`, `${name} API key${meta.key === "optional" ? " (optional)" : ""}`);
    const set = keySet(meta.id);
    const preview = set ? saved.key_previews?.[meta.id] || "" : "";
    const save = el("button", { type: "button", disabled: keyBusy || !keyDraft.trim(), onClick: () => storeKey(keyDraft) }, L("保存", "Save"));
    const input = el("input", {
      type: "password", autocomplete: "off", spellcheck: "false", autocorrect: "off", autocapitalize: "off", maxlength: "4096", "aria-label": label, disabled: keyBusy,
      dataset: { focusKey: "decision/key" }, id: "decision-key",
      placeholder: set ? (preview ? L(`${preview} · 粘贴新密钥可替换`, `${preview} · Paste a new key to replace`) : L("已保存，粘贴新密钥可替换", "Saved; paste a new key to replace")) : L("粘贴密钥", "Paste API key"),
      title: preview || null,
      onInput: (e) => { keyDraft = e.target.value; save.disabled = keyBusy || !keyDraft.trim(); },
      onKeydown: (e) => {
        if (e.key !== "Enter" || keyBusy || !keyDraft.trim()) return;
        e.preventDefault();
        void storeKey(keyDraft);
      },
    });
    input.value = keyDraft;
    const confirming = confirmDeleteKey && set;
    const remove = el("button", { type: "button", className: "danger key-delete", disabled: keyBusy || !set || confirming, onClick: () => { confirmDeleteKey = true; renderDecision(); } }, L("删除", "Delete"));
    let confirmBox = null;
    if (confirming) {
      const keep = el("button", { type: "button", disabled: keyBusy, onClick: () => { confirmDeleteKey = false; renderDecision(); } }, L("保留", "Keep"));
      const confirmBtn = el("button", { type: "button", className: "danger", disabled: keyBusy, onClick: () => { confirmDeleteKey = false; void storeKey(""); } }, L("确认删除", "Delete"));
      confirmBox = el("div", { className: "disable-confirm", role: "group", "aria-label": L(`确认删除 ${name} 密钥`, `Confirm deleting ${name} API key`) },
        el("p", {}, L(`删除后将移除已保存的 ${name} 密钥，无法撤销。`, `Deleting removes the saved ${name} API key and cannot be undone.`)),
        el("div", { className: "btn-group" }, keep, confirmBtn));
      keep.focus?.({ preventScroll: true });
    }
    return el("div", { className: "s-row is-sub" },
      el("label", { className: "s-label", htmlFor: "decision-key" }, label),
      el("div", { className: "s-stack" },
        el("div", { className: "s-field" }, input, save, remove),
        confirmBox,
        saved.key_error && el("p", { className: "s-muted is-bad" }, saved.key_error),
        keyMessage && el("p", { className: `s-muted${keyMessage.error ? " is-bad" : ""}`, role: "status" }, keyMessage.text)));
  }

  // The platform, its address and model, and its key.
  function sourceRows() {
    if (!offered(source().provider)) return [sourceRow()];
    const meta = sourceMeta(source().provider);
    return [sourceRow(), meta.custom_url && addressRow(), modelRow(meta), keyRow(meta)];
  }

  // The decision model's row, below who picks the seats: scoring and memory use it too, so it shows
  // whoever picks.
  function renderDecision() {
    const box = $("decision-settings");
    if (!box) return;
    const focusKey = document.activeElement?.dataset?.focusKey;
    if (!saved || saved.model_error) return box.replaceChildren();
    const current = source();
    const chosen = offered(current.provider) ? sourceMeta(current.provider) : null;
    const model = chosen && (chosen.fixed_model ? chosen.default_model : current.model.trim());
    const refused = S.refusedSave("model");
    box.replaceChildren(S.seatRowItem({
      cid: DECISION, focusPrefix: DECISION, name: L("决策模型", "Decision model"),
      summary: [
        ...(chosen && (modelConfigured() || modelDirty() || picker() === "decision") ? [sourceName(chosen), model && listedName({ id: model })] : [L("未配置", "Not set up")]),
        picker() !== "decision" && L("批量打分也用它", "batch scoring uses it too"),
      ].filter(Boolean).join(" · "),
      status: picker() === "decision" && !modelConfigured() ? { tone: "bad", text: L("未配置", "Not set up") } : null,
      invalid: Boolean(modelLacks()), isInvalid: () => Boolean(modelLacks()), problem: modelLacks,
      renderBody: () => [...sourceRows(), refused && el("p", { className: "seat-row-problem", role: "status" }, refused)],
    }, expanded, () => { loadVisibleCatalog(); renderDecision(); }));
    if (focusKey) box.querySelector?.(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
  }

  function pickerRow() {
    const label = L("谁来挑工位", "Who picks seats");
    const choices = [["boss", L("主管", "Supervisor")], ["decision", L("决策模型", "Decision model")]];
    const control = el("div", { className: "segment-control", role: "radiogroup", "aria-label": label, id: "seats-picker" },
      ...choices.map(([value, text]) => el("button", {
        type: "button", className: `segment-btn${picker() === value ? " active" : ""}`, role: "radio", dataset: { focusKey: `seats/picker/${value}`, picker: value },
        "aria-checked": String(picker() === value), onClick: () => setPicker(value),
      }, text)));
    return el("div", { className: "s-row" }, el("span", { className: "s-label" }, label), control);
  }

  function randomRow() {
    return el("div", { className: "s-row" },
      el("label", { className: "s-label", htmlFor: "seats-random" }, L("同档随机", "Random within a tier"),
        S.settingTip(L("同一档有几个候选时，每次派活按权重独立随机抽一个，可能连续抽中同一个；权重在各候选旁调整。T3 Code 里也一样。", "When a tier has several candidates, each dispatch draws one at random by weight on its own, so the same one may come up again; set the weights beside the candidates. In T3 Code too."))),
      el("input", {
        type: "checkbox", id: "seats-random", className: "switch-input", dataset: { focusKey: "seats/random" },
        checked: randomCandidates(), onChange: (e) => setRandomCandidates(e.target.checked),
      }));
  }

  // Who picks and the decision model at the top of the page, the random switch under 高级.
  function renderFront() {
    const box = $("seats-front");
    if (!box) return;
    const focusKey = document.activeElement?.dataset?.focusKey;
    box.replaceChildren(...(!saved ? [S.readingRow(loadError)] : locked() ? [] : [pickerRow()]));
    $("orchestration-random").replaceChildren(...(locked() ? [] : [randomRow()]));
    for (const place of [box, $("orchestration-random")]) {
      if (focusKey) place.querySelector?.(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
    }
    renderDecision();
  }

  // What needs the user above the page's folds: a file that cannot be read, a table the server
  // refused and an older file's model to confirm.
  function alerts(alert) {
    const fix = (error) => L(`${error}。请修复数据目录里的这个文件（删除会恢复默认、丢失原有设置）后重新打开设置。`, `${error}. Fix this file in the data folder (deleting it resets to defaults and removes saved settings), then reopen Settings.`);
    const needed = modelNeeded() && !modelDirty() && !sourceProblem()
      && alert(L("请确认决策模型", "Confirm the decision model"), L("旧配置里的决策模型已不能使用，确认后改用下面显示的这个。", "The decision model in the older config can no longer be used; confirm to use the one shown below."));
    if (needed) {
      needed.appendChild(el("button", { type: "button", dataset: { focusKey: "decision/confirm" }, onClick: () => { modelConfirmed = true; S.advancedEdited(); } }, L("确认", "Confirm")));
    }
    return [
      saved?.error && alert(L("工位表（seats.json）有错误，暂时不能保存", "The seat table (seats.json) has errors and cannot be saved"), fix(saved.error)),
      saved?.model_error && alert(L("决策模型配置（decision-model.json）有错误，暂时不能保存", "The decision model config (decision-model.json) has errors and cannot be saved"), fix(saved.model_error)),
      saved?.key_error && alert(L("决策模型的密钥文件（decision-keys.json）有错误", "The decision model’s key file (decision-keys.json) has errors"), saved.key_error),
      S.refusedSave("seats") && alert(L("工位没有保存", "The seats were not saved"), S.refusedSave("seats")),
      needed,
    ];
  }

  // One row of a custom card: the level's name and its CLI, model and effort.
  function levelRow(card, level, label, title) {
    const key = `seats/${card.cid}/${level}`;
    const seat = card.seats[level] || null;
    const set = (next) => setSeat(card.cid, level, next);
    const row = S.seatSelects(key, `${title} · ${label}`, seat, set, L("未设置", "Not set"));
    return S.seatBlock(el("div", { className: "s-row is-sub" }, el("span", { className: "s-label" }, label), el("div", { className: "s-seat" }, ...row)), key, `${title} · ${label}`, seat, set, "task", randomCandidates());
  }

  const modelDisplay = (seat) => (seat?.model ? S.modelText(seat.provider, seat.model) : "");
  const seatPicks = (seat) => (seat?.provider ? [seat, ...(seat.fallbacks || []).filter((pick) => Boolean(pick?.provider))] : []);
  function cardStatus(card) {
    if (!S.seatPickIssue || !S.summarizeCardHealth) return null;
    return S.summarizeCardHealth(DIFFICULTIES.map(([level, label]) => {
      const list = seatPicks(card.seats[level]);
      return { label, total: list.length, broken: list.filter((pick) => S.seatPickIssue(pick, "task")).length };
    }));
  }

  // A custom card's name, one-line duty.
  function customHeadRows(card, key, helpers) {
    return S.customSeatHeadRows({
      key, role: card.role, description: card.description,
      roleMax: ROLE_MAX, descriptionMax: DESCRIPTION_MAX,
      onRoleInput: (value) => {
        editCard(card.cid, { role: value }, false);
        helpers.setName(value.trim() || L("自定义工位", "Custom seat"), !value.trim());
      },
      onDescriptionInput: (value) => editCard(card.cid, { description: value }, false),
    });
  }

  function cardDescriptor(card, index, lacking) {
    const key = `seats/${card.cid}`;
    const named = card.role.trim();
    const title = named || L(`自定义卡片 ${index + 1}`, `Custom card ${index + 1}`);
    const summary = S.summarizeTiers(DIFFICULTIES.map(([level, label]) => [label, modelDisplay(card.seats[level])]));
    return {
      cid: card.cid, focusPrefix: key,
      name: named || L("自定义工位", "Custom seat"), nameUnset: !named, ariaTitle: title,
      tip: card.description.trim() || null,
      summary: summary.text, summaryUnset: summary.unset, status: cardStatus(card),
      invalid: lacking.has(card.cid), isInvalid: () => problems(table().cards).has(card.cid),
      problem: () => problems(table().cards).get(card.cid),
      onRemove: () => removeCard(card.cid),
      renderBody: (helpers) => [...customHeadRows(card, key, helpers), ...DIFFICULTIES.map(([level, label]) => levelRow(card, level, label, title))],
    };
  }

  // The image cards with a "+" to add one. modelRow(key, name, pick, set) draws a card's model row.
  function imageSection(modelRow) {
    if (locked()) return null;
    const list = table().images;
    const lacking = problems(list);
    const rows = list.map((card) => {
      const key = imageKey(card.cid);
      const name = card.role.trim() || L("生图", "Image generation");
      return S.imageSeatRow({
        key, seat: card, summary: modelDisplay(card.pick), roleMax: ROLE_MAX, descriptionMax: DESCRIPTION_MAX,
        edit: (patch) => editImage(card.cid, patch, false),
        modelRow: () => modelRow(key, name, card.pick, (next) => editImage(card.cid, { pick: picked(next) ? bare(next) : null })),
        remove: () => removeImage(card.cid),
        invalid: lacking.has(card.cid), isInvalid: () => problems(table().images).has(card.cid),
        problem: () => problems(table().images).get(card.cid),
      }, expanded, render);
    });
    return S.renderImageSeatSection({
      rows, addId: "seats-add-image", addFocusKey: "seats/add-image",
      disabled: toTable(table()).seats.length >= MAX_SEATS, onAdd: addImage,
    });
  }

  function customSection() {
    if (locked()) return null;
    const list = table().cards;
    const lacking = problems(list);
    return S.renderCustomSeatSection({
      items: list.map((card, index) => cardDescriptor(card, index, lacking)),
      expanded,
      onToggle: () => render(),
      addId: "seats-add-custom",
      addFocusKey: "seats/add-custom",
      disabled: toTable(table()).seats.length >= MAX_SEATS,
      onAdd: addCard,
    });
  }

  const hasKeyDraft = () => Boolean(keyDraft.trim());
  const discardKeyDraft = () => {
    keyDraft = "";
    confirmDeleteKey = false;
    renderDecision();
  };

  window.addEventListener?.("focus", loadVisibleCatalog);
  S.addSaveSection({
    name: "model", label: L("决策模型", "Decision model"), save: saveModel, typed: true,
    due: () => modelDirty() && !modelLacks(), draft: () => [sourceDraft, modelConfirmed, keyDraft], revert: dropSourceDraft,
  });
  S.addSaveSection({
    name: "seats", label: L("工位", "Seats"), save: saveTable, typed: true,
    due: tableDue, draft: () => [draft], revert: () => { draft = unsentDraft(); },
  });

  window.AgentNaveSeats = {
    load, discard, changed: () => tableUnsaved() || modelDirty(), locked, alerts, openDecision,
    picker, randomCandidates, view, setView, setPicker, setRandomCandidates,
    offeredSeats, renderFront, customSection, imageSection, addCard, addImage, document: () => toTable(table()), modelDocument: fileModel,
    modelConfigured, hasKeyDraft, discardKeyDraft,
    read: () => Boolean(saved), readError: () => loadError, tableError: () => saved?.error || null,
  };
}
