"use strict";
{
  // Settings -> 编排与工位 -> T3 Code (ADR-0121): the main assistants T3 orchestration is on for, the
  // T3 dispatch switch (following the active orchestration preset) and T3 task seats laid out in the
  // same three sections as AgentNave seats (通用 -> 自定义 -> 生图). Who picks a seat and random
  // picks within a tier follow the seat table's switches (ADR-0155); a random_candidates the file was
  // saved with is kept as it is. The T3 review roles sit under 评审规则. t3-seats.json saves by itself
  // through autosave.js, a card not complete yet staying out of it; the review roles go with the
  // other half of review-slots.json (advanced.js). Never writes T3 Code's own files.

  const S = AN.settings ||= {};
  const { $, el, sameJson } = S;
  const L = AN.L || ((zh) => zh);

  const CUSTOM = "custom";
  const IMAGE = "image";
  const DIFFICULTIES = [["easy", L("简单", "Easy")], ["medium", L("中等", "Medium")], ["hard", L("困难", "Hard")]];
  const ACCESS = [["read", L("只读", "Read-only")], ["write", L("可写", "Writable")]];
  const accessName = (access) => ACCESS.find(([value]) => value === access)[1];
  const MAX_SEATS = 255;
  const MAX_CANDIDATES = 4;
  const ROLE_MAX = 40;
  const DESCRIPTION_MAX = 200;
  // The CLIs T3 orchestration can be on for: supported by both and recognised inside T3 Code
  // (mirrors T3_BOSSES in rules.rs). A saved grok from before is dropped on load.
  const T3_BOSSES = ["claude", "codex", "antigravity", "codebuddy", "pi"];

  let loadSeq = 0; // A GET answer that started before a save ended is dropped.
  let saved = null; // { document | null, error | null, t3: { detected, instances } }
  let baseline = null; // Normalized editor state of saved.document; blank while nothing was ever saved.
  let draft = null; // Edited task seats state, or null.
  let reviewDraft = null; // Edited T3 review slots (saved in review-slots.json), or null.
  let cardCount = 0;
  let rowCount = 0;
  const expanded = new Set(); // Expanded custom card IDs and fixed groups, kept in memory.

  const catalogEntry = (kind) => S.roleCatalog().find((entry) => entry.group === kind);
  const reviewSlots = () => S.reviewSlots?.() || S.reviewSlotsMeta || [];
  const levelsOf = () => DIFFICULTIES.map(([difficulty]) => difficulty);
  const pairKey = (instance, model) => `${instance}\u0000${model}`;
  // An instance's entry for a saved model: its slug, or the other name of one model the list
  // carries as `aliases` (a Codex model is `codex/X` behind a gateway and `X` without one).
  const modelOf = (inst, slug) => (inst?.models || []).find((m) => m.slug === slug)
    || (inst?.models || []).find((m) => m.aliases?.includes(slug)) || null;
  // A candidate's pair as the instance lists it, so a saved alias counts as taken.
  const listedPair = (instance, model) => pairKey(instance, modelOf(instances().find((x) => x.instance === instance), model)?.slug ?? model);
  // A candidate's weight is kept as it is while the random switch hides it; 1 is left out.
  const cloneCandidate = (c) => S.withWeight({
    instance: c.instance,
    model: c.model,
    options: (c.options || []).map(({ id, value }) => ({ id, value })),
  }, c.weight);
  const cloneSeat = (seat) => ({
    id: seat.id,
    candidates: (seat.candidates || []).map(cloneCandidate),
  });
  const cloneCard = (card) => ({
    ...card,
    seats: Object.fromEntries(Object.entries(card.seats).map(([lvl, seat]) => [lvl, cloneSeat(seat)])),
  });
  const cloneImageRow = (row) => ({
    ...row,
    candidates: (row.candidates || []).map(cloneCandidate),
  });
  const cloneState = (state) => ({
    enabled: state.enabled,
    random_candidates: state.random_candidates,
    bosses: state.bosses ? [...state.bosses] : null,
    cards: state.cards.map(cloneCard),
    images: state.images.map(cloneImageRow),
  });
  const cloneReviewMap = (map) => Object.fromEntries(
    Object.entries(map || {})
      .filter(([, list]) => Array.isArray(list) && list.length)
      .map(([slot, list]) => [slot, list.map(cloneCandidate)]),
  );

  function freshId(taken) {
    let id;
    do id = `t3-${Math.random().toString(16).slice(2, 8).padEnd(6, "0")}`;
    while (taken.has(id));
    taken.add(id);
    return id;
  }

  function fromDocument(doc) {
    const cards = [];
    const images = [];
    for (const seat of doc?.seats || []) {
      if (seat.kind === IMAGE) {
        images.push({
          rid: `t3r${++rowCount}`,
          role: seat.role,
          description: seat.description,
          id: seat.id,
          candidates: (seat.candidates || []).map(cloneCandidate),
        });
        continue;
      }
      const fixed = seat.kind !== CUSTOM;
      let card = cards.find((one) => one.kind === seat.kind && (fixed || one.role === seat.role));
      if (!card) {
        card = {
          cid: `t3c${++cardCount}`,
          kind: seat.kind,
          role: seat.role,
          description: seat.description || "",
          seats: {},
        };
        cards.push(card);
      }
      card.seats[seat.difficulty] = {
        id: seat.id,
        candidates: (seat.candidates || []).map(cloneCandidate),
      };
    }
    return {
      enabled: doc?.enabled === true,
      random_candidates: doc?.random_candidates === true,
      // null: follows the orchestration page until the user picks.
      bosses: Array.isArray(doc?.bosses) ? doc.bosses.filter((id) => T3_BOSSES.includes(id)) : null,
      cards,
      images,
    };
  }

  function toSeats(state) {
    if (!state) return [];
    const catalogOrder = S.roleCatalog().map((entry) => entry.group);
    const groupRank = (kind) => {
      const idx = catalogOrder.indexOf(kind);
      return idx >= 0 ? idx : catalogOrder.length;
    };
    const orderedCards = [
      ...(state.cards || []).filter((card) => card.kind !== CUSTOM).sort((a, b) => groupRank(a.kind) - groupRank(b.kind)),
      ...(state.cards || []).filter((card) => card.kind === CUSTOM),
    ];
    const cardSeats = orderedCards.flatMap((card) => levelsOf()
      .filter((level) => Object.hasOwn(card.seats, level))
      .map((level) => {
        const seat = card.seats[level];
        const role = card.role.trim();
        const group = catalogEntry(card.kind);
        const description = card.kind === CUSTOM
          ? (card.description || "").trim() || role
          : (group?.scope_zh || card.description || role);
        return {
          id: seat.id,
          kind: card.kind,
          role,
          description,
          ...(group ? { access: group.access } : {}),
          difficulty: level,
          candidates: (seat.candidates || []).map(cloneCandidate),
        };
      }));
    const imageSeats = (state.images || []).map((row) => {
      const role = row.role.trim();
      return {
        id: row.id,
        kind: IMAGE,
        role,
        description: row.description.trim() || role,
        access: "write",
        candidates: (row.candidates || []).map(cloneCandidate),
      };
    });
    return [...cardSeats, ...imageSeats];
  }

  function toDocument(state) {
    // Keep any existing legacy `review` section in t3-seats.json untouched (never write new slot ids here).
    const legacyReview = saved?.document?.review && typeof saved.document.review === "object"
      ? cloneReviewMap(saved.document.review)
      : {};
    if (!state) return { version: 1, enabled: false, random_candidates: false, seats: [], review: legacyReview };
    return {
      version: 1,
      enabled: Boolean(state.enabled),
      random_candidates: Boolean(state.random_candidates),
      ...(state.bosses ? { bosses: [...state.bosses] } : {}),
      seats: toSeats(state),
      review: legacyReview,
    };
  }

  const canonCandidate = (c) => S.withWeight({
    instance: c.instance,
    model: c.model,
    options: (c.options || []).map(({ id, value }) => ({ id, value })),
  }, c.weight);
  const canonReview = (map) => Object.fromEntries(
    Object.entries(map || {})
      .filter(([, list]) => Array.isArray(list) && list.length)
      .sort(([a], [b]) => (a < b ? -1 : 1))
      .map(([slot, list]) => [slot, list.map(canonCandidate)]),
  );
  function canon(doc) {
    const seats = [...(doc?.seats || [])]
      .sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
      .map((s) => ({
        id: s.id, kind: s.kind, role: (s.role || "").trim(), description: (s.description || "").trim(),
        access: s.kind === CUSTOM ? undefined : s.access, ...(s.difficulty ? { difficulty: s.difficulty } : {}),
        candidates: (s.candidates || []).map(canonCandidate),
      }));
    const bosses = Array.isArray(doc?.bosses) ? [...doc.bosses].sort() : null;
    return { version: 1, enabled: doc?.enabled === true, random_candidates: doc?.random_candidates === true, bosses, seats };
  }

  const canonCard = (card) => ({
    kind: card.kind,
    role: (card.role || "").trim(),
    description: card.kind === CUSTOM
      ? (card.description || "").trim() || (card.role || "").trim()
      : (catalogEntry(card.kind)?.scope_zh || card.description || (card.role || "").trim()),
    seats: Object.fromEntries(
      levelsOf()
        .filter((level) => Object.hasOwn(card.seats, level))
        .map((level) => [level, {
          id: card.seats[level].id,
          candidates: (card.seats[level].candidates || []).map(canonCandidate),
        }]),
    ),
  });
  const canonImageRow = (row) => ({
    id: row.id,
    role: (row.role || "").trim(),
    description: row.description.trim(),
    candidates: (row.candidates || []).map(canonCandidate),
  });
  const canonState = (state) => ({
    doc: canon(toDocument(state)),
    groups: (state?.cards || []).filter((c) => c.kind !== CUSTOM).map(canonCard).sort((a, b) => (a.kind < b.kind ? -1 : 1)),
    customs: (state?.cards || []).filter((c) => c.kind === CUSTOM).map(canonCard),
    images: (state?.images || []).map(canonImageRow),
  });

  const shownState = () => draft || baseline;
  const instances = () => saved?.t3?.instances || [];
  const visible = () => Boolean(saved && (saved.t3?.detected || saved.document || saved.error));
  const locked = () => !saved || Boolean(saved.error);
  const enabled = () => Boolean(visible() && !locked() && shownState()?.enabled && hasCandidates());
  const fileDocument = () => toDocument(shownState());

  // One chip per supported CLI that is connected, as the orchestration page lists its bosses.
  function bossChoices() {
    const choices = new Map();
    for (const boss of S.orchestration?.bosses || []) {
      boss.ids.forEach((id, index) => {
        if (T3_BOSSES.includes(id) && !choices.has(id)) choices.set(id, { id, label: boss.labels[index] });
      });
    }
    return [...choices.values()];
  }
  // Until the user picks, the supported CLIs whose rows are not off on the orchestration page.
  function followedBosses() {
    const shown = S.orchestrationShown?.();
    const groups = S.orchestration?.bosses || [];
    return bossChoices().map(({ id }) => id)
      .filter((id) => groups.some((boss) => boss.ids.includes(id) && S.bossMode(shown, boss) !== "off"));
  }
  const selectedBosses = (state) => state?.bosses ?? followedBosses();
  const bosses = () => (visible() && !locked() && shownState() ? selectedBosses(shownState()) : []);
  const reviewShown = () => cloneReviewMap(reviewDraft || S.t3ReviewSeats || {});
  const seatsChanged = () => Boolean(saved && !saved.error && draft && baseline)
    && !sameJson(canonState(draft), canonState(baseline));
  const reviewChanged = () => !S.reviewError && Boolean(reviewDraft)
    && !sameJson(canonReview(reviewDraft), canonReview(S.t3ReviewSeats || {}));
  const changed = () => seatsChanged() || reviewChanged();
  // Both halves as they can be saved now.
  const seatsDue = () => seatsChanged() && !problem() && !sameJson(canon(toDocument(savable(draft))), canon(toDocument(baseline)));
  const reviewComplete = () => cloneReviewMap(Object.fromEntries(Object.entries(reviewShown()).map(([slot, list]) => [slot, list.filter((one) => !isBlank(one))])));
  const reviewDue = () => reviewChanged() && !sameJson(canonReview(reviewComplete()), canonReview(S.t3ReviewSeats || {}));
  function settleReview() {
    if (!reviewChanged()) reviewDraft = null;
  }

  function hasCandidates(doc = fileDocument()) {
    return (doc.seats || []).some((seat) => (seat.candidates || []).length > 0)
      || Object.values(reviewShown()).some((list) => Array.isArray(list) && list.length > 0);
  }

  function savedReferencedInstances() {
    const refs = new Set();
    const doc = saved?.document;
    for (const seat of doc?.seats || []) for (const c of seat.candidates || []) refs.add(c.instance);
    for (const list of Object.values(S.t3ReviewSeats || {})) for (const c of list || []) refs.add(c.instance);
    return refs;
  }

  function takenIds(state = shownState()) {
    if (!state) return new Set();
    return new Set([
      ...state.cards.flatMap((card) => Object.values(card.seats).map((seat) => seat.id)),
      ...state.images.map((row) => row.id),
    ]);
  }

  // ---- Draft mutations ----

  function mutate(updater, rerender = true) {
    if (locked() || !baseline) return;
    const next = cloneState(shownState());
    updater(next);
    draft = next; // Kept even when it is what is saved: a save under way may be about to change that.
    if (!rerender) return S.updateControls(); // Typing saves once the field is left.
    render();
    S.advancedEdited();
  }

  const blankImageRow = (taken, fields = {}) => ({
    rid: `t3r${++rowCount}`, role: "", description: "", id: freshId(taken), candidates: [], ...fields,
  });
  function newCard(kind) {
    const group = catalogEntry(kind);
    return {
      cid: `t3c${++cardCount}`,
      kind,
      role: group?.name_zh || "",
      description: group?.scope_zh || "",
      seats: {},
    };
  }

  function addCard(kind = CUSTOM, preset) {
    if (locked()) return;
    if (kind === IMAGE) {
      addImageRow();
      return;
    }
    if (kind !== CUSTOM && !catalogEntry(kind)) return;
    if (kind !== CUSTOM && shownState().cards.some((card) => card.kind === kind)) return;
    const card = { ...newCard(kind), ...preset };
    if (kind === CUSTOM) expanded.add(card.cid);
    mutate((state) => { state.cards.push(card); });
  }

  function removeCard(cid) {
    expanded.delete(cid);
    mutate((state) => { state.cards = state.cards.filter((card) => card.cid !== cid); });
  }

  // A group turned off keeps its card here until the page reloads, so turning it back on brings
  // its candidates back, as a group on the AgentNave side keeps its models.
  const parked = new Map();
  function setGroupEnabled(kind, on) {
    if (on) {
      const card = parked.get(kind);
      parked.delete(kind);
      if (card && !shownState().cards.some((one) => one.kind === kind)) mutate((state) => { state.cards.push(card); });
      else addCard(kind);
      return;
    }
    const card = shownState().cards.find((one) => one.kind === kind);
    if (card) parked.set(kind, structuredClone(card));
    mutate((state) => { state.cards = state.cards.filter((one) => one.kind !== kind); });
  }

  function editCard(cid, patch, rerender = true) {
    mutate((state) => {
      const card = state.cards.find((one) => one.cid === cid);
      if (card) Object.assign(card, patch);
    }, rerender);
  }

  function setTierCandidates(cid, level, nextList) {
    mutate((state) => {
      const card = state.cards.find((one) => one.cid === cid);
      if (!card) return;
      if (!nextList.length) {
        delete card.seats[level];
      } else {
        const existing = card.seats[level];
        const id = existing?.id || freshId(takenIds(state));
        card.seats[level] = {
          id,
          candidates: nextList.map(cloneCandidate),
        };
      }
    });
  }

  function setReviewCandidates(slotId, nextList) {
    if (S.reviewError) {
      S.showNotice(L(`${S.reviewError}；请先修复或删除这个文件`, `${S.reviewError}; fix or delete this file first`), true);
      return renderReview();
    }
    const next = cloneReviewMap(reviewShown());
    if (!nextList.length) delete next[slotId];
    else next[slotId] = nextList.map(cloneCandidate);
    reviewDraft = next;
    render();
    S.advancedEdited();
  }

  function editImageRow(rid, patch, rerender = true) {
    mutate((state) => {
      const row = state.images.find((one) => one.rid === rid);
      if (row) Object.assign(row, patch);
    }, rerender);
  }

  function setRowCandidates(rid, nextList) {
    editImageRow(rid, { candidates: nextList.map(cloneCandidate) });
  }

  function addImageRow() {
    mutate((state) => {
      const row = blankImageRow(takenIds(state));
      expanded.add(`t3/image/${row.rid}`);
      state.images.push(row);
    });
  }

  function removeImageRow(rid) {
    mutate((state) => {
      state.images = state.images.filter((row) => row.rid !== rid);
    });
  }

  // ---- Validation ----

  // An added fallback waits for the user's own pick; until then it stays out of the file.
  const blankCandidate = () => ({ instance: "", model: "", options: [] });
  const isBlank = (candidate) => !candidate.instance;

  // The image section is drawn in t3-seats-image.js, which this file feeds from its state.
  const imageSection = window.AgentNaveT3SeatsImage({
    L, el, imageSeatRow: S.imageSeatRow, renderImageSeatSection: S.renderImageSeatSection, expanded, render, candidateBlock, primaryModelName, descriptionMax: DESCRIPTION_MAX, roleMax: ROLE_MAX, maxSeats: MAX_SEATS, lacks: (rid) => problems().get(rid),
    count: () => toSeats(shownState()).length,
    editRow: editImageRow, setCandidates: setRowCandidates, addRow: addImageRow, removeRow: removeImageRow,
  });

  // What a card or image row still lacks, by its handle. An image row may wait for its model.
  function problems(state = shownState()) {
    const found = new Map();
    const check = (list, id, tiers) => {
      const named = new Set();
      for (const one of list) {
        const role = one.role.trim();
        const text = !role ? L("还没有名称", "No name yet")
          : named.has(role) ? L("名称与另一张卡片重复", "Another card has the same name")
          : tiers && !Object.keys(one.seats).length ? L("至少要设置一档", "At least one level has to be set") : null;
        if (text) found.set(one[id], text);
        named.add(role);
      }
    };
    check((state?.cards || []).filter((card) => card.kind !== CUSTOM), "cid", true);
    check((state?.cards || []).filter((card) => card.kind === CUSTOM), "cid", true);
    check(state?.images || [], "rid", false);
    return found;
  }
  // The table as it can be saved now: a card not complete yet stays as the file has it, or out, and
  // a fallback without a model is left out.
  function savable(state) {
    const lacking = problems(state);
    const complete = (list, before, id) => list.map((one) => (lacking.has(one[id]) ? before.find((old) => old[id] === one[id]) : one)).filter(Boolean);
    const next = cloneState({ ...state, cards: complete(state.cards, baseline.cards, "cid"), images: complete(state.images, baseline.images, "rid") });
    for (const seat of [...next.cards.flatMap((card) => Object.values(card.seats)), ...next.images]) seat.candidates = seat.candidates.filter((one) => !isBlank(one));
    return next;
  }

  // What stays of the draft after a save that failed: the cards it never sent.
  function unsentDraft() {
    const lacking = problems(draft);
    const cards = S.unsentCards(draft.cards, baseline.cards, lacking, "cid");
    const images = S.unsentCards(draft.images, baseline.images, lacking, "rid");
    return cards || images ? cloneState({ ...baseline, cards: cards || baseline.cards, images: images || baseline.images }) : null;
  }

  // What keeps the whole table from being saved, or null.
  const problem = () => (draft?.enabled && baseline && !hasCandidates(toDocument(savable(draft)))
    ? L("开启 T3 编排前，至少要为一个任务工位或评审角色选定候选模型", "Pick at least one candidate model for a task seat or review role before turning on T3 orchestration") : null);

  // ---- Network I/O ----

  async function load() {
    const seq = loadSeq;
    try {
      const loaded = await S.readSettled(async () => {
        const response = await fetch("/app/t3-seats", { cache: "no-store" });
        if (!response.ok) throw new Error(L(`读取失败（${response.status}）`, `Load failed (${response.status})`));
        return response.json();
      });
      if (seq !== loadSeq) return;
      const keep = seatsChanged();
      // The cards on the page belong to the table they were read from, which only this page writes.
      const same = Boolean(saved && baseline) && (keep || sameJson(saved.document, loaded.document));
      if (same) loaded.document = saved.document;
      if (!(loaded.error && keep)) saved = loaded;
      if (loaded.error) S.showNotice(L(`${loaded.error}；请先修复或删除这个文件`, `${loaded.error}; fix or delete this file first`), true);
      if (!keep) draft = null;
      if (!keep && !(same && saved.document)) {
        if (saved.document) baseline = fromDocument(saved.document);
        else baseline = !saved.error && saved.t3?.detected ? fromDocument(null) : null;
      }
    } catch (error) {
      S.showNotice(L(`无法读取 T3 Code 设置：${error.message}`, `Failed to load T3 Code settings: ${error.message}`), true);
    }
    render();
    S.updateControls();
  }

  async function save() {
    const form = savable(draft);
    const doc = toDocument(form);
    const data = await S.postJson("/app/t3-seats", doc);
    loadSeq++;
    saved = { ...saved, document: doc };
    baseline = form;
    if (!seatsChanged()) draft = null;
    return data;
  }

  function discard() {
    expanded.clear();
    parked.clear();
    draft = null;
    reviewDraft = null;
    render();
  }

  // ---- Dropdown & row rendering ----

  const unlistedText = (text) => L(`${text}（T3 未列出）`, `${text} (Not listed in T3)`);

  function visibleModelsOf(inst, currentSlug) {
    const current = modelOf(inst, currentSlug);
    return (inst?.models || []).filter((m) => (!m.legacy && !m.hidden) || m === current);
  }

  function freeModelsOf(inst, taken) {
    const visible = (inst?.models || []).filter((m) => !m.legacy && !m.hidden);
    const free = visible.filter((m) => !taken.has(pairKey(inst.instance, m.slug)));
    return free.length ? free : (inst?.models || []).filter((m) => !taken.has(pairKey(inst.instance, m.slug)));
  }

  function preferredModel(inst, taken) {
    const free = freeModelsOf(inst, taken);
    if (!free.length) return null;
    return free.find((m) => m.default && !m.legacy && !m.hidden)
      || free.find((m) => !m.legacy && !m.hidden)
      || free[0];
  }

  function makeSelect(key, label, value, options, onPick, disabled = false) {
    return el("select", {
      dataset: { focusKey: key }, "aria-label": label, disabled,
      onChange: (e) => onPick(e.target.value),
    }, options.map(([v, text, off]) => el("option", { value: v, selected: v === value, disabled: Boolean(off) }, text)));
  }

  function candidateControls(key, rowName, picked, taken, onChange, unsetLabel) {
    const candidate = picked && !isBlank(picked) ? picked : null;
    const all = instances();
    const savedRefs = savedReferencedInstances();
    const curInstId = candidate?.instance || "";
    const curInst = curInstId ? all.find((x) => x.instance === curInstId) : null;
    const listedInstances = all.filter((inst) => !inst.stale || savedRefs.has(inst.instance) || inst.instance === curInstId);

    const nameCounts = new Map();
    for (const inst of listedInstances) nameCounts.set(inst.name, (nameCounts.get(inst.name) || 0) + 1);
    const instOptions = [];
    if (unsetLabel !== null || !candidate) instOptions.push(["", unsetLabel ?? L("选择账号", "Choose an account"), false]);
    for (const inst of listedInstances) {
      const isCurrent = inst.instance === curInstId;
      const baseName = (nameCounts.get(inst.name) || 0) > 1 ? `${inst.name} · ${inst.instance}` : inst.name;
      const suffix = inst.stale ? L("（T3 未列出）", " (Not listed in T3)")
        : !inst.available ? L("（不可用）", " (unavailable)") : "";
      const unusable = inst.stale || !inst.available || !freeModelsOf(inst, taken).length;
      instOptions.push([inst.instance, `${baseName}${suffix}`, unusable && !isCurrent]);
    }
    if (curInstId && !curInst) instOptions.push([curInstId, unlistedText(curInstId), false]);

    const onPickInstance = (nextId) => {
      if (!nextId) return onChange(null);
      const inst = all.find((x) => x.instance === nextId);
      const model = inst ? preferredModel(inst, taken) : null;
      if (!model) return;
      onChange(S.withWeight({ instance: nextId, model: model.slug, options: [] }, candidate?.weight));
    };

    const curModelMeta = modelOf(curInst, candidate?.model || "");
    // A saved alias shows as the listed model it names; the file keeps it until the user picks.
    const curModelSlug = curModelMeta?.slug || candidate?.model || "";
    const modelOptions = [];
    if (!candidate) {
      modelOptions.push(["", "—", false]);
    } else if (!curInst) {
      modelOptions.push([curModelSlug, unlistedText(slugChoice(curModelSlug)), false]);
    } else {
      if (!curModelMeta) modelOptions.push([curModelSlug, unlistedText(slugChoice(curModelSlug)), false]);
      for (const m of visibleModelsOf(curInst, curModelSlug)) {
        const disabled = taken.has(pairKey(curInst.instance, m.slug)) && m.slug !== curModelSlug;
        modelOptions.push([m.slug, slugChoice(m.slug, m.name), disabled]);
      }
    }

    const onPickModel = (nextSlug) => {
      if (!candidate || !nextSlug) return;
      const nextMeta = curInst?.models?.find((m) => m.slug === nextSlug);
      const prevOpt = candidate.options?.[0];
      const keepOpt = prevOpt && nextMeta?.reasoning?.id === prevOpt.id
        && nextMeta.reasoning.options?.some((opt) => opt.value === prevOpt.value);
      onChange(S.withWeight({ instance: candidate.instance, model: nextSlug, options: keepOpt ? [{ ...prevOpt }] : [] }, candidate.weight));
    };

    const controls = [
      makeSelect(`${key}/instance`, L(`${rowName}的 T3 账号`, `T3 account for ${rowName}`), curInstId, instOptions, onPickInstance),
      makeSelect(`${key}/model`, L(`${rowName}的模型`, `Model for ${rowName}`), curModelSlug, modelOptions, onPickModel, !candidate),
    ];

    const reasoning = curModelMeta?.reasoning || null;
    const currentOpt = candidate?.options?.[0] || null;
    if (candidate && (reasoning?.options?.length || currentOpt)) {
      const currentVal = currentOpt?.value || "";
      const listedOpts = reasoning?.options || [];
      const idMatches = !currentOpt?.id || !reasoning?.id || currentOpt.id === reasoning.id;
      const valueListed = Boolean(currentVal) && listedOpts.some((opt) => opt.value === currentVal);
      const optListed = idMatches && valueListed;
      const unlistedVal = currentVal && !optListed
        ? (valueListed ? `${currentOpt.id}:${currentVal}` : currentVal)
        : null;
      const reasoningOptions = [["", L("默认", "Default"), false]];
      for (const opt of listedOpts) reasoningOptions.push([opt.value, opt.label || opt.value, false]);
      if (unlistedVal !== null) {
        reasoningOptions.push([unlistedVal, unlistedText(currentVal), false]);
      }
      const selectedVal = unlistedVal !== null ? unlistedVal : currentVal;
      const onPickReasoning = (nextVal) => {
        if (unlistedVal !== null && nextVal === unlistedVal) return;
        if (!nextVal) return onChange({ ...candidate, options: [] });
        const optId = reasoning?.id || currentOpt?.id;
        onChange({ ...candidate, options: optId ? [{ id: optId, value: nextVal }] : [] });
      };
      controls.push(makeSelect(
        `${key}/reasoning`,
        L(`${rowName}的推理档`, `Reasoning for ${rowName}`),
        selectedVal,
        reasoningOptions,
        onPickReasoning,
      ));
    }
    return controls;
  }

  // Task seats draw their candidates by weight while the seat table's random switch is on.
  const randomTiers = () => Boolean(window.AgentNaveSeats?.randomCandidates?.());

  // `weighted`: a task seat's tier drawn at random, which calls its rows candidates and, with two
  // or more, shows each one's weight and chance of being drawn.
  function candidateBlock(key, labelNode, rowName, list, onSetList, unsetLabel, sub = true, weighted = false) {
    const takenBy = (skip) => new Set(list.filter((_, i) => i !== skip).map((c) => listedPair(c.instance, c.model)));
    const main = list[0] || null;
    const setMain = (next) => {
      if (!next) onSetList([]);
      else onSetList([next, ...list.slice(1)]);
    };
    // A candidate still without a model is not drawn, so it neither shows a weight nor counts.
    const weights = list.map((one) => (isBlank(one) ? 0 : S.weightOf(one)));
    const drawn = weighted && weights.filter(Boolean).length > 1;
    const weightOf = (index, name) => drawn && weights[index]
      ? S.weightControl(`${key}/c${index}`, name, weights, index,
        (weight) => onSetList(list.map((one, i) => (i === index ? S.withWeight(one, weight) : one))))
      : null;
    const mainControls = candidateControls(`${key}/c0`, rowName, main, takenBy(0), setMain, unsetLabel);
    if (main && list.length < MAX_CANDIDATES) {
      mainControls.push(el("button", {
        type: "button", className: "t3-seat-action", disabled: list.some(isBlank),
        dataset: { focusKey: `${key}/add` },
        onClick: () => onSetList([...list, blankCandidate()]),
      }, weighted ? L("添加候选", "Add candidate") : L("添加备选", "Add fallback")));
    }
    const primaryRow = el("div", { className: `s-row${sub ? " is-sub" : ""}` },
      labelNode,
      el("div", { className: "s-seat" }, ...mainControls, weightOf(0, rowName)));
    if (list.length <= 1) return primaryRow;
    const fallbackRows = list.slice(1).map((cand, offset) => {
      const index = offset + 1;
      const fbLabel = weighted ? L(`候选 ${index + 1}`, `Candidate ${index + 1}`) : L(`备选 ${index}`, `Fallback ${index}`);
      const setFb = (next) => next && onSetList(list.map((one, i) => (i === index ? next : one)));
      const remove = el("button", {
        type: "button", className: "t3-seat-action",
        dataset: { focusKey: `${key}/c${index}/remove` },
        "aria-label": L(`移除${rowName}的${fbLabel}`, `Remove ${fbLabel} of ${rowName}`),
        onClick: () => onSetList(list.filter((_, i) => i !== index)),
      }, L("移除", "Remove"));
      return el("div", { className: "s-row is-sub", dataset: { fallback: "true" } },
        el("span", { className: "s-label" }, fbLabel),
        el("div", { className: "s-seat" },
          ...candidateControls(`${key}/c${index}`, `${rowName} · ${fbLabel}`, cand, takenBy(index), setFb, null),
          remove,
          weightOf(index, `${rowName} · ${fbLabel}`)));
    });
    const waiting = list.some(isBlank) && el("p", { className: "seat-row-problem", role: "status" }, weighted
      ? L("选好账号和模型后，这个候选会自动保存", "The candidate saves by itself once its account and model are picked")
      : L("选好账号和模型后，这个备选会自动保存", "The fallback saves by itself once its account and model are picked"));
    return el("div", { className: "s-wrap" }, primaryRow, ...fallbackRows, waiting);
  }

  // Named as on every other page; a slug that says nothing goes by the name T3 lists.
  const slugText = (slug, name) => (AN.listedModel ? AN.listedModel(slug, name) : name || slug);
  const slugChoice = (slug, name) => (AN.modelChoice ? AN.modelChoice(slug, slugText(slug, name)) : name || slug);

  function primaryModelName(seat) {
    const first = seat?.candidates?.[0];
    if (!first) return "";
    const inst = instances().find((x) => x.instance === first.instance);
    const meta = modelOf(inst, first.model);
    return slugText(meta?.slug || first.model, meta?.name);
  }

  function cardSummary(card) {
    return S.summarizeTiers(DIFFICULTIES.map(([level, label]) => [label, primaryModelName(card.seats[level])]));
  }

  function candidateHasIssue(cand) {
    if (!cand || isBlank(cand)) return false;
    const inst = instances().find((x) => x.instance === cand.instance);
    if (!inst || inst.stale || !inst.available) return true;
    const meta = modelOf(inst, cand.model);
    if (!meta) return true;
    const opt = cand.options?.[0];
    if (opt?.value) {
      const reasoning = meta.reasoning || null;
      if (opt.id && reasoning?.id && opt.id !== reasoning.id) return true;
      if (!(reasoning?.options || []).some((o) => o.value === opt.value)) return true;
    }
    return false;
  }

  function cardStatus(card) {
    const groups = [];
    for (const [level, label] of DIFFICULTIES) {
      const list = (card.seats[level]?.candidates || []).filter((c) => !isBlank(c));
      if (!list.length) continue;
      groups.push({
        label,
        total: list.length,
        broken: list.filter(candidateHasIssue).length,
      });
    }
    return S.summarizeCardHealth?.(groups) || null;
  }

  function groupRoleDescriptor(entry, state) {
    const { group } = entry;
    const name = S.roleName(entry);
    const active = state.cards.find((one) => one.kind === group);
    const card = active || parked.get(group);
    const key = `t3/${group}`;
    const summary = S.summarizeTiers(DIFFICULTIES.map(([level, label]) =>
      [label, primaryModelName(card?.seats[level])]), true);
    return {
      cid: key, focusPrefix: key, name, access: accessName(entry.access),
      summary: summary.text,
      status: active ? cardStatus(active) : null,
      enabled: Boolean(active),
      invalid: Boolean(active && !Object.keys(active.seats).length),
      problem: () => (active ? problems().get(active.cid) : null),
      onEnable: (checked) => setGroupEnabled(group, checked),
      renderBody: () => DIFFICULTIES.map(([level, label]) => candidateBlock(
        `${key}/${level}`,
        el("span", { className: "s-label" }, label),
        `${name} · ${label}`,
        card.seats[level]?.candidates || [],
        (nextList) => setTierCandidates(card.cid, level, nextList),
        L("未设置", "Not set"),
        true,
        randomTiers(),
      )),
    };
  }

  function customHeadRows(card, key, helpers) {
    return S.customSeatHeadRows({
      key, role: card.role, description: card.description || "",
      roleMax: ROLE_MAX, descriptionMax: DESCRIPTION_MAX,
      onRoleInput: (value) => {
        editCard(card.cid, { role: value }, false);
        helpers.setName(value.trim() || L("自定义工位", "Custom seat"), !value.trim());
      },
      onDescriptionInput: (value) => editCard(card.cid, { description: value }, false),
    });
  }

  function customCardDescriptor(card, index, lacking) {
    const key = `t3/${card.cid}`;
    const named = card.role.trim();
    const title = named || L(`自定义卡片 ${index + 1}`, `Custom card ${index + 1}`);
    const summary = cardSummary(card);
    return {
      cid: card.cid,
      focusPrefix: key,
      name: named || L("自定义工位", "Custom seat"),
      nameUnset: !named,
      ariaTitle: title,
      tip: (card.description || "").trim() || null,
      summary: summary.text,
      summaryUnset: summary.unset,
      status: cardStatus(card),
      invalid: lacking.has(card.cid),
      isInvalid: () => problems().has(card.cid),
      problem: () => problems().get(card.cid),
      onRemove: () => removeCard(card.cid),
      renderBody: (helpers) => [
        ...customHeadRows(card, key, helpers),
        ...DIFFICULTIES.map(([level, label]) => candidateBlock(
          `${key}/${level}`,
          el("span", { className: "s-label" }, label),
          `${title} · ${label}`,
          card.seats[level]?.candidates || [],
          (nextList) => setTierCandidates(card.cid, level, nextList),
          L("未设置", "Not set"),
          true,
          randomTiers(),
        )),
      ],
    };
  }

  function customSection(state) {
    const customCards = state.cards.filter((card) => card.kind === CUSTOM);
    const lacking = problems(state);
    return S.renderCustomSeatSection({
      items: customCards.map((card, index) => customCardDescriptor(card, index, lacking)),
      expanded,
      onToggle: () => render(),
      addId: "t3-add-custom",
      addFocusKey: "t3/add-custom",
      disabled: toSeats(state).length >= MAX_SEATS,
      onAdd: (preset) => addCard(CUSTOM, preset),
    });
  }

  function errorAlert() {
    return el("div", { className: "s-alert is-bad" },
      el("div", { className: "s-alert-body" },
        el("strong", {}, L("T3 Code 工位配置（t3-seats.json）有错误，暂时不能保存", "T3 Code seats config (t3-seats.json) has errors and cannot be saved")),
        el("p", {}, L(`${saved.error}。请修复数据目录里的 t3-seats.json（删除会恢复默认、丢失原有设置）后重新打开设置。`, `${saved.error}. Fix t3-seats.json in the data folder (deleting it resets to defaults and removes saved settings), then reopen Settings.`))));
  }

  // The review slots sit under 评审规则, toggled by the shared AgentNave / T3 Code segment control.
  function renderReview() {
    const box = $("t3-review-seats");
    if (!box) return;
    if (!visible()) {
      box.hidden = true;
      box.replaceChildren();
      S.syncScopeViews?.();
      return;
    }
    const focusKey = document.activeElement?.dataset?.focusKey;
    if (S.reviewError) {
      box.replaceChildren(
        el("h2", { className: "s-title" }, L("评审工位", "Review seats")),
        el("div", { className: "s-alert is-bad" },
          el("div", { className: "s-alert-body" },
            el("strong", {}, L("评审工位配置（review-slots.json）有错误，暂时不能保存", "Review seats config (review-slots.json) has errors and cannot be saved")),
            el("p", {}, L(`${S.reviewError}。请修复数据目录里的 review-slots.json（删除会恢复默认、丢失原有设置）后重新打开设置。`, `${S.reviewError}. Fix review-slots.json in the data folder (deleting it resets to defaults and removes saved settings), then reopen Settings.`)))),
      );
      S.syncScopeViews?.();
      return;
    }
    if (saved.error) {
      box.replaceChildren(
        el("h2", { className: "s-title" }, L("评审工位", "Review seats")),
        errorAlert(),
      );
      S.syncScopeViews?.();
      return;
    }
    const shown = reviewShown();
    const rows = reviewSlots().map((slot) => {
      const name = L(slot.name_zh, slot.name_en);
      return candidateBlock(
        `t3/review/${slot.id}`,
        el("span", { className: "s-label" }, name, S.settingTip(L(slot.hint_zh, slot.hint_en))),
        L(`T3 ${name}评审`, `T3 ${name} review`),
        shown[slot.id] || [],
        (nextList) => setReviewCandidates(slot.id, nextList),
        L(slot.unset_zh, slot.unset_en),
        false,
      );
    });
    box.replaceChildren(
      el("h2", { className: "s-title" }, L("评审工位", "Review seats")),
      el("div", { className: "s-card" }, ...rows),
    );
    S.syncScopeViews?.();
    if (focusKey) box.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
  }

  function render() {
    renderReview();
    const box = $("t3-seats-section");
    if (!box) return;
    if (!visible()) {
      box.hidden = true;
      box.replaceChildren();
      S.renderRules?.();
      S.syncScopeViews?.();
      return;
    }
    const focusKey = document.activeElement?.dataset?.focusKey;
    if (saved.error) {
      box.replaceChildren(el("div", { className: "s-group t3-seats" }, errorAlert()));
      S.renderRules?.();
      S.syncScopeViews?.();
      return;
    }
    const state = shownState();
    if (!state) {
      box.replaceChildren();
      S.renderRules?.();
      S.syncScopeViews?.();
      return;
    }
    const canEnable = state.enabled || hasCandidates(toDocument(state));
    const chosen = selectedBosses(state);
    const toggleBoss = (id, on) => mutate((next) => {
      const list = new Set(selectedBosses(next));
      if (on) list.add(id); else list.delete(id);
      const picked = T3_BOSSES.filter((one) => list.has(one));
      // Back to what the orchestration page gives follows it again, rather than saving a list.
      const followed = followedBosses();
      next.bosses = sameJson(picked, T3_BOSSES.filter((one) => followed.includes(one))) ? null : picked;
    });
    const bossChips = bossChoices().map(({ id, label }) => {
      const on = chosen.includes(id);
      return el("button", {
        type: "button", className: "skill-chip", dataset: { focusKey: `t3/boss/${id}` },
        "aria-pressed": String(on), onClick: () => toggleBoss(id, !on),
      }, AN.hostTile ? AN.hostTile(id, label) : null, label);
    });
    const bossGroup = !bossChips.length ? null : el("div", { className: "s-group" },
      el("h2", { className: "s-title" }, L("应用到", "Apply to")),
      el("div", { className: "s-card" }, el("div", { className: "s-row is-stack" }, el("div", { className: "skill-chips" }, ...bossChips))));
    const switchesCard = el("div", { className: "s-group t3-seats" },
      el("div", { className: "s-card" },
        el("div", { className: "s-row" },
          el("label", { className: "s-label", htmlFor: "t3-enabled" }, L("在 T3 Code 里由 T3 派发", "Dispatch via T3 in T3 Code"),
            S.settingTip(L("关掉后，以及「应用到」里没选的主助手，在 T3 Code 里按 AgentNave 一侧的档位派发。",
              "When off, and for main assistants not selected under Apply to, dispatch in T3 Code goes through AgentNave by the AgentNave side's mode."))),
          el("input", {
            type: "checkbox", id: "t3-enabled", className: "switch-input",
            dataset: { focusKey: "t3/enabled" }, checked: state.enabled, disabled: !canEnable,
            onChange: (e) => mutate((next) => { next.enabled = e.target.checked; }),
          }))));
    const roleSections = S.roleCatalog().length
      ? S.renderRoleSections((entry) => groupRoleDescriptor(entry, state), expanded, render)
      : [];
    const customGroup = customSection(state);
    const imageGroup = imageSection.section(state.images);
    box.replaceChildren(...[bossGroup, switchesCard, ...roleSections, customGroup, imageGroup].filter(Boolean));
    S.renderRules?.();
    S.syncScopeViews?.();
    if (focusKey) box.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
  }

  S.addSaveSection({
    name: "t3", label: L("T3 Code 工位", "T3 Code seats"), save, typed: true,
    due: seatsDue, draft: () => [draft], revert: () => { draft = unsentDraft(); },
  });

  window.AgentNaveT3Seats = {
    load, render, renderReview, changed, seatsChanged, reviewChanged, problem, discard, addCard, setGroupEnabled,
    document: fileDocument, hasCandidates, visible, enabled, bosses, reviewShown,
    reviewComplete, reviewDue, reviewDraft: () => reviewDraft, revertReview: () => { reviewDraft = null; }, settleReview,
  };
}
