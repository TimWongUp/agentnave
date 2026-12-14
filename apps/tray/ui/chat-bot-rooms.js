"use strict";
// Old Bot rooms in the office (ADR-0144), read-only since ADR-0153: chats live in the host now. The
// sidebar still lists every saved room, a steward's or one whose members were since deleted, and an
// open room shows its saved messages drawn as any meeting's. Nothing here sends, answers or creates.
const ChatBotRooms = (() => {
  const { h, L } = AN;
  const PREFIX = "botroom-";
  const HOST = "bot-room";
  const INFO_MS = 10e3; // how often the bots and rooms themselves are read again
  const PASS = /^[\s`]*\[PASS\][\s`]*$/i;
  const r = {
    info: null, // GET /app/bots
    infoAt: 0,
    open: null, // the room in the drawer
    drawn: "", // room and conversation whose messages are on screen
    groups: [], // every workspace of the last list, bot rooms' own included
    workspace: new Map(), // conversation id -> the workspace that holds it
    segment: new Map(), // room id -> the earlier conversation picked to read; the newest otherwise
    items: new Map(), // room id -> sidebar row
    head: null,
    dom: null,
  };

  const roomIdOf = (group) => (typeof group === "string" && group.startsWith(PREFIX) ? group.slice(PREFIX.length) : null);
  const path = (id) => `/chat/?botRoom=${encodeURIComponent(id)}`;
  const roomOf = (id) => r.info?.rooms.find((room) => room.id === id);
  const botOf = (id) => r.info?.bots.find((bot) => bot.id === id);
  // A member deleted since keeps the id it had in the room.
  const botName = (id) => botOf(id)?.name || id;
  // A room keeps every conversation it had, newest first: a reset began a new one.
  const segmentsOf = (room) => room.conversations || (room.conversation_id ? [room.conversation_id] : []);
  const conversationOf = (room) => {
    const picked = r.segment.get(room.id);
    return segmentsOf(room).includes(picked) ? picked : segmentsOf(room)[0] || null;
  };
  // A room an old version deleted is still read under its id.
  const titleOf = (room) => (room.removed ? `${room.title} · ${L("房间已删除", "Room deleted")}` : room.title);
  const kindLabel = (kind) => (kind === "direct" ? L("单聊", "Direct") : L("群聊", "Group"));
  const icon = (kind) => h("span.bot-ico", { "data-kind": kind, "aria-hidden": "true" });
  const READ_ONLY = L("旧房间只能查看历史。要继续这件事，请回到宿主聊天窗口交代。",
    "Old rooms are history only. To carry on, ask in your host's chat window.");

  // ---------------------------------------------------------------- data
  async function update() {
    const wanted = roomIdOf(state.selected);
    if (Date.now() - r.infoAt > INFO_MS || (wanted != null && !roomOf(wanted))) {
      r.infoAt = Date.now();
      try { r.info = await AN.load("/app/bots"); } catch { /* keep what is shown */ }
    }
  }
  // The rooms' own workspaces are listed here as rooms, not again among the agents.
  function agents(groups) {
    r.groups = groups;
    return groups.filter((group) => group.host !== HOST);
  }

  // ---------------------------------------------------------------- sidebar
  const listKey = () => (r.info?.rooms || []).map((room) => [room.id, room.title, room.kind, room.bots, room.removed]);

  function item(room) {
    let rec = r.items.get(room.id);
    if (!rec) {
      rec = { ico: h("span.gi-host"), label: h("b.gi-label"), count: h("span.bot-members-n") };
      rec.el = h("a.gi.bot-room-item", {}, rec.ico, h("span.gi-body", {}, h("span.gi-top", {}, rec.label, rec.count)));
      rec.el.addEventListener("click", (event) => {
        if (event.button) return;
        event.preventDefault();
        go(path(room.id));
      });
      r.items.set(room.id, rec);
    }
    const on = roomIdOf(state.selected) === room.id;
    AN.setClass(rec.el, `gi bot-room-item${on ? " on" : ""}`);
    AN.setAttr(rec.el, "aria-current", on ? "true" : null);
    AN.setAttr(rec.el, "href", AN.href(path(room.id)));
    AN.setAttr(rec.el, "title", `${titleOf(room)} · ${kindLabel(room.kind)} · ${L("只读", "Read-only")}`);
    if (rec.kind !== room.kind) {
      rec.kind = room.kind;
      rec.ico.replaceChildren(icon(room.kind));
    }
    AN.setText(rec.label, titleOf(room));
    rec.count.hidden = room.kind === "direct";
    AN.setText(rec.count, String(room.bots.length));
    return rec.el;
  }

  function nodes(query = "") {
    const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const rooms = (r.info?.rooms || []).filter((room) => {
      const text = [room.title, ...room.bots, ...room.bots.map(botName)].join(" ").toLowerCase();
      return terms.every((term) => text.includes(term));
    });
    if (!rooms.length) return [];
    // The row is inside the section title, so the title still hides with the others in the icon rail.
    if (!r.head) r.head = h("div.gl-sec", {}, h("div.bot-rooms-head", {}, h("span", {}, L("旧 Bot 房间（只读）", "Old bot rooms (read-only)"))));
    return [r.head, ...rooms.map(item)];
  }

  // ---------------------------------------------------------------- the drawer
  function dom() {
    if (r.dom) return r.dom;
    const d = {
      bar: document.getElementById("bot-room-bar"),
      dock: document.getElementById("bot-approval-dock"),
      composer: document.getElementById("bot-composer"),
    };
    d.composer.replaceChildren(h("p.bot-readonly", { role: "note" }, READ_ONLY));
    document.getElementById("dr-close")?.addEventListener("click", () => { if (r.open != null) go("/chat/"); });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !event.defaultPrevented && r.open != null && overlay.matches) go("/chat/");
    });
    return (r.dom = d);
  }

  function clearMessages() {
    state.scopeKey = "";
    state.nodes.clear();
    state.seenIds.clear();
    state.expanded.clear();
    state.messageBodies = new Map();
    state.unseen = 0;
    el.inner.replaceChildren();
    el.jump.hidden = true;
  }

  function enter(id) {
    dom();
    r.open = id;
    r.drawn = "";
    el.app.dataset.botRoom = "1";
    el.app.dataset.view = "chat";
    el.drawer.hidden = false;
    el.drawer.classList.add("bot-mode");
    el.drawer.classList.remove("folded", "tp-room");
    for (const node of [el.office, el.head, el.blank, el.ticker, el.convToggle, el.drAll]) node.hidden = true;
    state.chat = null;
    state.ctx = null;
    state.loaded = null;
    state.chatKey = null;
    state.headKey = "";
    state.drawer = { kind: "botroom", id };
    state.convOpen = true;
    clearMessages();
    // A room has no terminal: whatever column was showing one gives way to the messages.
    if (typeof ChatTerminal !== "undefined") ChatTerminal.column(PREFIX + id, HOST);
    AN.voice?.controls(false);
  }

  function leave() {
    if (r.open == null) return;
    r.open = null;
    delete el.app.dataset.botRoom;
    el.drawer.classList.remove("bot-mode");
    const d = dom();
    d.bar.hidden = d.dock.hidden = d.composer.hidden = true;
    d.dock.replaceChildren();
    delete el.drIco.dataset.key;
    state.drawer = { kind: "all" };
    state.convOpen = false;
    clearMessages();
  }

  async function show(id) {
    if (r.open !== id) enter(id);
    const room = roomOf(id);
    const d = dom();
    d.dock.hidden = true;
    if (!room) {
      d.bar.hidden = d.composer.hidden = true;
      AN.setText(el.drTitle, r.info ? L("找不到这个房间", "Room not found") : L("正在读取…", "Loading…"));
      AN.setText(el.drSub, "");
      return;
    }
    paint(room);
    await timeline(room);
  }

  function paint(room = roomOf(r.open)) {
    if (!room) return;
    const follow = nearBottom();
    const key = `bot|${room.kind}`;
    if (el.drIco.dataset.key !== key) {
      el.drIco.dataset.key = key;
      el.drIco.replaceChildren(icon(room.kind));
    }
    AN.setText(el.drTitle, titleOf(room));
    AN.setText(el.drSub, room.kind === "direct" ? `${kindLabel(room.kind)} · ${botName(room.bots[0])}`
      : `${kindLabel(room.kind)} · ${L(`${room.bots.length} 个成员`, `${room.bots.length} members`)}`);
    AN.setAttr(el.drSub, "title", room.cwd || null);
    AN.setAttr(el.drawer, "aria-label", L(`${room.title} 的对话`, `${room.title} conversation`));
    members(room);
    const d = dom();
    d.composer.hidden = false;
    el.drawer.style.setProperty?.("--bot-foot", `${d.composer.offsetHeight || 0}px`);
    if (follow) el.tl.scrollTop = el.tl.scrollHeight;
  }

  // ---------------------------------------------------------------- members
  function members(room) {
    const d = dom();
    d.bar.hidden = false;
    const key = JSON.stringify([room.id, room.bots.map((id) => [botName(id), botOf(id)?.provider, botOf(id)?.model]), segmentsOf(room), AN.art.version()]);
    if (d.bar.dataset.key === key) return;
    d.bar.dataset.key = key;
    d.bar.replaceChildren(...room.bots.map((id) => {
      const bot = botOf(id);
      const gone = !bot;
      const label = gone ? `${botName(id)} · ${L("已删除", "Deleted")}` : botName(id);
      return h("span.bot-member", { "data-bot": id, "data-gone": gone ? "1" : null, title: `@${id}`, "aria-label": label },
        AN.art.head(AN.art.character(bot?.provider, bot?.model)),
        h("span.bot-member-name", {}, botName(id)),
        gone ? h("span.bot-stage-word", {}, L("已删除", "Deleted")) : null);
    }), ...[segments(room)].filter(Boolean));
  }

  // Earlier conversations, before a reset, stay readable: oldest first, the newest picked by default.
  function segments(room) {
    const all = segmentsOf(room);
    if (all.length < 2) return null;
    const n = all.length;
    const pick = h("select.bot-segment", { "aria-label": L("对话段", "Conversation segment") },
      ...all.map((id, i) => h("option", { value: id }, i ? L(`第 ${n - i} 段`, `Segment ${n - i}`) : L(`第 ${n} 段（最新）`, `Segment ${n} (latest)`))).reverse());
    pick.value = conversationOf(room);
    pick.addEventListener("change", () => {
      r.segment.set(room.id, pick.value);
      const open = roomOf(r.open);
      if (open?.id === room.id) timeline(open);
    });
    return pick;
  }

  // ---------------------------------------------------------------- messages
  // A conversation is read through the workspace that owns it; the answer is remembered.
  async function workspaceOf(conversation) {
    if (r.workspace.has(conversation)) return r.workspace.get(conversation);
    const own = r.groups.filter((group) => group.host === HOST);
    const named = own.find((group) => group.title_id === conversation);
    if (named) {
      r.workspace.set(conversation, named.group);
      return named.group;
    }
    for (const group of own) {
      const chat = await AN.load(`/app/chats/${encodeURIComponent(group.group)}`);
      for (const item of chat.conversations || []) r.workspace.set(item.id, group.group);
      if (r.workspace.has(conversation)) break;
    }
    return r.workspace.get(conversation);
  }

  // Real speech only: skipped seats and the approval records the cards already cover stay out. The
  // user's own words read as theirs, and each member signs with its bot's name.
  function spoken(chat, conversation) {
    const seats = chat.rooms.find((room) => room.id === conversation)?.seats || [];
    const names = new Map(seats.map((seat) => [seat.desk, botName(seat.bot || seat.seat)]));
    return chat.messages
      .filter((m) => m.conversation === conversation && !["approval", "instruction"].includes(m.kind)
        && !m.skipped && !(m.kind === "reply" && PASS.test(m.text || "")))
      .map((m) => (m.speaker?.role === "manager" ? { ...m, speaker: { role: "user" } }
        : names.has(m.desk) ? { ...m, bot_name: names.get(m.desk) } : m));
  }

  async function timeline(room) {
    const conversation = conversationOf(room);
    const still = () => r.open === room.id && conversationOf(roomOf(r.open) || room) === conversation;
    let ctx = { c: { host: HOST, messages: [] }, desks: new Map(), rooms: new Map(), seatDesk: new Map(), sources: new Set() };
    let shown = [];
    if (conversation) {
      try {
        const workspace = await workspaceOf(conversation);
        if (!still() || !workspace) return;
        const chat = await AN.load(`/app/chats/${encodeURIComponent(workspace)}/focus/${encodeURIComponent(conversation)}`);
        if (!still()) return;
        ctx = contextOf(chat);
        shown = threaded(spoken(chat, conversation));
      } catch {
        return; // keep what is shown; the next poll tries again
      }
    }
    if (!still()) return;
    const key = `${room.id}|${conversation || ""}`;
    const reset = r.drawn !== key;
    if (reset) {
      clearMessages();
      r.drawn = key;
    }
    state.peers = new Set();
    renderConversationMessages(shown, ctx, reset);
  }

  // ---------------------------------------------------------------- propose-bot cards
  // A steward's proposal stays readable as it was; it no longer creates a Bot (ADR-0153).
  function offerStatus(offer) {
    const createdBotId = (r.info?.created_offers || {})[offer.offer_id];
    if (!createdBotId) return "closed";
    return (r.info?.bots || []).some((bot) => bot.id === createdBotId) ? "created" : "deleted";
  }

  function renderOfferCard(rec, m) {
    const offer = m.bot_offer;
    if (!offer) return false;
    const status = offerStatus(offer);
    const key = JSON.stringify([offer.offer_id, status]);
    if (rec.offerKey === key) return true;
    rec.offerKey = key;
    const statusLabels = {
      closed: [L("提议（已停用）", "Proposal (retired)"), "muted"],
      created: [L("已创建", "Created"), "run"],
      deleted: [L("已创建后删除", "Created then deleted"), "warning"],
    };
    const [statusText, tone] = statusLabels[status];
    const meta = [
      offer.provider && AN.cliName(offer.provider),
      offer.model && AN.modelName(offer.model),
      offer.account && (r.info?.clean_accounts || []).find((a) => a.id === offer.account)?.label,
    ].filter(Boolean);
    rec.md.replaceChildren(
      h("div.bot-offer-card", { "data-offer": offer.offer_id, "data-status": status },
        h("div.bot-offer-head", {},
          h("b.bot-offer-name", {}, offer.name || offer.id),
          h("code.bot-offer-id", {}, offer.id),
          h(`span.badge.badge-${tone}`, {}, statusText)),
        h("p.bot-offer-desc", {}, offer.description || ""),
        meta.length ? h("div.bot-offer-meta", {}, ...meta.map((t) => h("span.badge.badge-muted", {}, t))) : null,
        offer.persona
          ? h("details.bot-offer-persona", {},
              h("summary", {}, L("人设草稿", "Persona draft")),
              h("pre", {}, offer.persona))
          : null),
    );
    rec.dirty = true;
    rec.bub?.classList?.remove?.("fold");
    return true;
  }

  return { PREFIX, roomIdOf, refresh: update, agents, listKey, nodes, show, leave, renderOfferCard };
})();
