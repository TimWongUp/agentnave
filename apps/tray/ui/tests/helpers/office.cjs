const { createPage } = require("./dom.cjs");

// The office drawn by the real common.js, chat-swarm.js, chat-office.js and chat-linear.js from an /app/chats/:id
// payload; only figures, the conversation column and layout are stood in for.
// `store` is what the page keeps between visits; `later` takes what it puts off in place of the clock.
function office(routes = {}, { store = {}, later } = {}) {
  const page = createPage(routes);
  const { context, document } = page;
  const proto = Object.getPrototypeOf(document.body);
  // A browser drops the focus of a node that is taken out of the page, even to put it back at once.
  const moves = [];
  const { remove } = proto;
  Object.assign(proto, {
    focus() { document.activeElement = this; },
    contains(node) { for (; node; node = node.parentNode) if (node === this) return true; return false; },
    remove() {
      if (this.parentNode) moves.push(this);
      if (this.contains(document.activeElement)) document.activeElement = document.body;
      remove.call(this);
    },
    getBoundingClientRect: () => ({ width: 0, height: 0 }),
    scrollIntoView(options) { this.shown = options; },
  });
  Object.defineProperty(proto, "isConnected", { get() { return document.documentElement.contains(this); } });
  Object.defineProperty(proto, "nextSibling", { get() { const all = this.parentNode?.children || []; return all[all.indexOf(this) + 1] || null; } });
  document.activeElement = document.body;
  const zone = (tag, cls) => page.add(tag, { class: cls });
  const el = { boss: zone("section", "boss"), desks: zone("div", "desks"), rooms: zone("div", "rooms"), floor: zone("div", "floor"),
    office: zone("div", "office"), head: zone("header", "head") };
  const state = { groupsData: [], drawer: { kind: "all" }, ready: true, bossRec: null, deskRecs: new Map(), roomRecs: new Map(), seatRecs: new Map(), away: new Map(), closing: new Map(), known: new Set() };
  page.add("div", { id: "roster" }, el.floor);
  const figure = () => document.createElement("span");
  Object.assign(context, context.AN, {
    el, state, FIG: 100, DONE_FOR: 8000, unknownModelNote: () => "没有指定模型", stored: (key) => store[key] ?? null, store: (key, value) => { if (value == null) delete store[key]; else store[key] = value; }, deskChar: () => "c", reduceMotion: { matches: true },
    ART: { ...context.AN.art, character: () => "c", figure, head: figure, roundHead: figure, lid: figure, url: (p) => p, version: () => 1 },
    Laptop: { create: () => Object.assign(document.createElement("i"), { laptop: { dress() {} } }) },
    ResizeObserver: class { observe() {} disconnect() {} },
    getComputedStyle: () => ({ getPropertyValue: () => "2", columnGap: "10px", gridTemplateColumns: "1fr" }),
  });
  let shown;
  const draw = (chat = shown, newGroup = false) => {
    shown = state.chat = chat;
    const listed = [...chat.desks, ...(chat.optimized?.desks || [])];
    const ctx = { c: chat, desks: new Map(listed.map((d) => [d.key, d])), drawn: new Set(chat.desks.map((d) => d.key)),
      rooms: new Map(chat.rooms.map((r) => [r.id, r])), aliases: new Map(listed.flatMap((d) => (d.aliases || []).map((old) => [old, d.key]))), fullRooms: new Set(chat.rooms.filter((r) => r.status === "running").map((r) => r.id)) };
    moves.length = 0;
    state.ctx = ctx;
    context.renderOffice(chat, ctx, { running: 0, review: 0 }, newGroup);
  };
  context.renderAll = draw;
  context.openScope = (scope, opener) => { state.drawer = scope; state.opener = opener; draw(); };
  context.setTimeout = later || ((fn, ms) => { const id = setTimeout(fn, ms); id.unref?.(); return id; }); // the clock on the wall would keep the test going
  page.load("office-gears.js");
  page.load("office-look.js");
  page.load("chat-swarm.js");
  page.load("chat-office.js");
  page.load("chat-linear.js");
  const desk = (key) => state.deskRecs.get(key)?.el;
  return { page, el, state, document, draw, desk, moves, pods: () => el.desks.querySelectorAll(".pod"),
    top: () => el.desks.children.map((n) => (n.classList.contains("pod") ? "pod" : [...state.deskRecs].find(([, r]) => r.el === n)?.[0])) };
}

const at = new Date().toISOString();
const desk = (key, status = "idle", swarm = null, extra = {}) => ({
  key, kind: "task", provider: "codex", model: "m", role: `职责 ${key}`, status, swarm, aliases: [], room: null,
  identity: { handle: `@${key}`, handle_short: `@${key}`, cli: "Codex" },
  activities: status === "running" ? [{ kind: "private", status }] : [], first_seen: at, last_active: at, ...extra,
});
const lead = (status = "idle", swarm = {}, extra) => desk("lead", status, { lead: null, status: "succeeded", asking: 0, ...swarm }, extra);
const worker = (key, status, swarm = {}) =>
  desk(key, status, { lead: "lead", status: status === "idle" ? "succeeded" : status, asking: 0, ...swarm });
const chat = (desks, extra = {}) => ({ group: "ws", host: "pi", label: "Pi", desks, rooms: [], messages: [], optimized: { count: 0, desks: [] }, ...extra });

module.exports = { office, at, desk, lead, worker, chat };
