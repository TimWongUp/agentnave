"use strict";
// App office: one workspace per boss session. Left: workspace list (running pinned). Middle: the
// selected workspace as a painted, read-only office -- the boss's office, one meeting room per saved
// group and one desk per (CLI, model, role). Right: the conversation of whatever is selected (the whole
// workspace, one desk or one room). Everything is patched in place (list items keyed by group id, desks
// by desk key, rooms by room id, message nodes by message id) so a 1.5 s poll never rebuilds the DOM,
// never flickers and never moves the scroll position of a reader who scrolled up.
// Newly arrived messages travel along reporting lines between polls.
const {
  h,
  $,
  L,
  load,
  href,
  GROUP,
  pick,
  urgent,
  avatar,
  colorClass,
  relTime,
  shortAge,
  clock,
  fullTime,
  dayLabel,
  setText,
  setHidden,
  setAttr,
  setClass,
  reconcile,
  stickyOrder,
  poll,
  plain,
  art: ART,
  hostTile,
  deskName,
  deskParts,
  modelName,
  handleOf,
  fullHandle,
  cliOf,
  accountOf,
  chatName,
  shownName,
  activities,
} = AN;

const narrow = window.matchMedia("(max-width: 760px)");
const overlay = window.matchMedia("(max-width: 920px)"); // the conversation slides over the floor
const rail = window.matchMedia("(max-width: 1100px)"); // the workspace list shrinks to a 64px rail
const reduceMotion = AN.reducedMotion;
const FOLD_PX = 320; // a bubble taller than this is folded behind "展开全文"
const PROGRESS_FOLD_PX = 82; // intermediate progress lines fold separately so the divider and result stay visible
const NEAR_BOTTOM = 64; // within this distance of the bottom the reader "follows" the chat
const MAX_FLIGHTS = 8; // more new messages than this between two polls are not animated
const COLLAPSED_KEY = "agentnave.office.convCollapsed";
const SIDE_COLLAPSED_KEY = "agentnave.office.sideCollapsed";
const FOLD_KEY = "agentnave.office.fold";
// Layout preferences survive restarts; storage may be unavailable, which only loses them.
function stored(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}
function store(key, value) {
  try {
    if (value == null) localStorage.removeItem(key); else localStorage.setItem(key, value);
  } catch { /* storage may be unavailable */ }
}
// Relative times ("just now", "3m ago") and desks that fall asleep move with the clock, not with the
// data: an unchanged poll is drawn again only once per tick.
const TICK_MS = 10e3;
const tickOf = () => Math.floor(Date.now() / TICK_MS);
const FIG = 100; // character size at meeting seats before any desk is drawn, in px (matches --fig in chat.css)
const DONE_FOR = 8e3; // a desk that just finished shows its done frame this long
const HOLD_MS = 0; // a pushed-out room folds away immediately
const FOLD_MS = 500; // fade-out duration when a room leaves the canvas
const LEAVE_MS = HOLD_MS + FOLD_MS;

// Tags stay short; the full text is in the tooltip.
const deskChar = (d) => ART.character(d.provider, d.art_model || d.model);
// How a desk that requested no model got the name it shows.
const unknownModelNote = () => L("\n调用时没有指定模型，CLI 也没有回报，无法确认实际使用的模型", "\nNo model was specified and the CLI did not report one; the model used is unknown");

const nearBottom = () =>
  el.tl.scrollHeight - el.tl.scrollTop - el.tl.clientHeight < NEAR_BOTTOM;
const el = {
  app: $("app"),
  list: $("list"),
  head: $("head"),
  office: $("office"),
  floor: $("floor"),
  boss: $("boss"),
  direct: $("direct"),
  desks: $("desks"),
  desksZone: $("desks")?.closest(".desks-zone"),
  rooms: $("rooms"),
  hive: $("hive"),
  wires: $("wires"),
  corner: $("corner"),
  deskCount: $("desks-count"),
  directCount: $("direct-count"),
  ticker: $("ticker"),
  tick: $("tick"),
  drawer: $("drawer"),
  convToggle: $("conv-toggle"),
  sideToggle: $("side-toggle"),
  drIco: $("dr-ico"),
  drTitle: $("dr-title"),
  drSub: $("dr-sub"),
  drHead: $("drawer")?.querySelector?.(".conv-head") || null,
  drUsage: null,
  drAll: $("dr-all"),
  drBack: $("dr-back"),
  tl: $("timeline"),
  inner: $("tl-inner"),
  blank: $("blank"),
  jump: $("jump"),
  banner: $("banner"),
};
const state = {
  selected: null, // agent id shown in the middle
  auto: false, // selected by default (no agent in the URL), not by the user
  groupsData: [],
  projects: [], // manually added projects
  sidebar: { project_aliases: {}, pinned_projects: [], pinned_groups: [], project_order: [] },
  order: [],
  items: new Map(),
  sections: {},
  heads: new Map(), // project header buttons by key
  folded: new Map(), // the same keys: whether the reader folded the project
  // A long list shows only its head until the reader asks for more; the amount is not stored.
  moreGroups: 0, // extra projects the reader asked for
  moreItems: new Map(), // "project:key" -> extra entries that section shows
  moreNodes: new Map(), // the "show more" buttons by id, reused across renders
  liveMore: new Set(), // the "show more" buttons this render put in the list
  chat: null,
  ctx: null, // last payload and its lookup tables
  loaded: null, // workspace id whose nodes are currently on screen
  hashKey: null,
  focused: false,
  headKey: "",
  // office
  bossRec: null,
  deskRecs: new Map(),
  roomRecs: new Map(),
  seatRecs: new Map(),
  away: new Map(), // desk key -> the seat its figure has gone to
  closing: new Map(), // room id -> when the ended room leaves the floor
  known: new Set(),
  tickId: null,
  // Channel lead is null in the supervisor chat. key selects a member within it.
  drawer: { kind: "all" },
  convOpen: false, // only matters while the conversation is an overlay
  convCollapsed: stored(COLLAPSED_KEY) === "1", // the reader folded the conversation column away
  sideCollapsed: stored(SIDE_COLLAPSED_KEY) === "1", // the reader folded the workspace column away
  sidePeek: false, // a folded column laid over the office while the pointer is on it
  convPeek: false,
  opener: null,
  scopeKey: "",
  nodes: new Map(),
  expanded: new Set(),
  messageBodies: new Map(),
  seenIds: new Set(),
  unseen: 0,
  flashId: null, // the message the list was taken to
  litId: null, // and the one that blinks
  locate: null,
  locating: false,
  flashTimer: 0,
  ready: false,
  resumeQuiet: false,
  refreshing: false,
  again: false,
};

// ---------------------------------------------------------------- routing
function stripLegacyBotRoomUrl(params, key) {
  params.delete(key);
  const search = params.toString();
  history.replaceState({}, "", `${location.pathname}${search ? `?${search}` : ""}`);
}
function groupFromLocation() {
  const params = new URLSearchParams(location.search);
  if (params.has("botRoom")) {
    stripLegacyBotRoomUrl(params, "botRoom");
    return null;
  }
  if (params.has("group")) {
    const group = params.get("group");
    if (group?.startsWith("botroom-")) {
      stripLegacyBotRoomUrl(params, "group");
      return null;
    }
    return group;
  }
  const m = /^\/chat\/([^/]+)/.exec(location.pathname);
  try {
    const group = m ? decodeURIComponent(m[1]) : null;
    if (group?.startsWith("botroom-")) {
      history.replaceState({}, "", href("/chat/"));
      return null;
    }
    return group;
  } catch {
    return null;
  }
}
const keyFromHash = () => {
  try {
    return location.hash.length > 1
      ? decodeURIComponent(location.hash.slice(1))
      : null;
  } catch {
    return null;
  }
};
function go(path, replace) {
  if (path.startsWith("/settings/") && AN.navigate) return AN.navigate(path);
  AN.officeSettings?.close();
  history[replace ? "replaceState" : "pushState"]({}, "", href(path));
  sync();
  refresh();
}
function sync() {
  const fromUrl = groupFromLocation();
  state.hashKey = fromUrl ? keyFromHash() : null;
  state.focused = false;
  if (fromUrl) {
    state.selected = fromUrl;
    state.auto = false;
  } else if (narrow.matches) {
    state.selected = null;
    state.auto = false;
  } else state.auto = true; // wide window without a workspace: first one is picked in refresh()
  el.app.dataset.view =
    fromUrl || (!narrow.matches && state.selected) ? "chat" : "list";
}
window.addEventListener("popstate", () => {
  sync();
  refresh();
});
window.addEventListener("hashchange", () => {
  sync();
  refresh();
});
for (const query of [narrow, overlay, rail])
  query.addEventListener("change", () => {
    // a breakpoint changes which columns can peek: start from the settled state
    state.sidePeek = state.convPeek = false;
    el.app.removeAttribute("data-side-peek");
    el.app.removeAttribute("data-conv-peek");
    if (typeof renderSideToggle === "function") renderSideToggle(); // the 761–1100px rail never folds away
    sync();
    renderList();
    if (state.chat) renderAll(state.chat);
  });

// ---------------------------------------------------------------- workspace list
function sidebarData() {
  return state.sidebar || { project_aliases: {}, pinned_projects: [], pinned_groups: [], project_order: [] };
}
function isGroupPinned(id) {
  return Boolean(sidebarData().pinned_groups?.includes(id));
}
function projectTitleOf(g) {
  if (!g?.project_key || g.project_key === ChatGroups.other) return "";
  const alias = sidebarData().project_aliases?.[g.project_key]?.trim();
  if (alias) return alias;
  return g.project_label || state.projects?.find((p) => p.key === g.project_key)?.label || "";
}
function createItem(g) {
  const rec = {
    id: g.group,
    tile: h("span.gi-tile"),
    presence: h("i.presence"),
    label: h("b.gi-label"),
    pin: h("span.gi-pin", { "aria-hidden": "true", hidden: true }),
    meta: h("span.gi-meta"),
    time: h("time"),
    iso: h("span.pill.tone-idle.act", { role: "button", tabindex: "0" }),
    tileKey: null,
  };
  rec.el = h(
    "a.gi",
    {},
    h("span.gi-host", {}, rec.tile, rec.presence),
    h(
      "span.gi-body",
      {},
      // an agent shows its title; a handoff and isolated directories still waiting to be released
      // are the only things it adds
      (rec.top = h("span.gi-top", {}, rec.label, rec.pin, rec.time)),
      rec.meta,
      (rec.bottom = h("span.gi-bottom", {}, rec.iso)),
    ),
  );
  rec.el.addEventListener("click", (e) => {
    if (e.button) return;
    e.preventDefault();
    if (!Actions.pick(rec.id, e)) go(`/chat/${rec.id}`);
  });
  const openIsolated = (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (state.loaded === rec.id) return openScope({ kind: "isolated" }, rec.iso);
    state.wantIsolated = rec.id;
    go(`/chat/${rec.id}`);
  };
  rec.iso.addEventListener("click", openIsolated);
  rec.iso.addEventListener("keydown", (e) => {
    if (AN.isEditableTarget?.(e.target)) return;
    if (e.key === "Enter" || e.key === " ") openIsolated(e);
  });
  rec.el.addEventListener("contextmenu", (e) => Actions.workspaceMenu(rec.id, e));
  return rec;
}
// Sidebar highlight strictly tracks the office currently shown in the center canvas (ADR-0130).
function isItemOn(g) {
  return g.group === state.selected;
}
function syncListSelection() {
  if (typeof state === "undefined" || !state.items) return;
  for (const rec of state.items.values()) {
    if (!rec.g) continue;
    const on = isItemOn(rec.g);
    rec.el.classList?.toggle?.("on", on);
    setAttr(rec.el, "aria-current", on ? "true" : null);
  }
}
function updateItem(rec, g, flat = false) {
  rec.g = g;
  // A failure asks nothing of the user, so the list does not call it out.
  const shown = g.status === "failed" ? "idle" : AN.ongoing(g.status);
  const [word, tone] = pick(GROUP, shown);
  const on = isItemOn(g);
  const pinned = isGroupPinned(g.group);
  const name = shownName(g);
  setClass(
    rec.el,
    `gi ${colorClass(g.color)} tone-${tone}${on ? " on" : ""}${urgent(g.status) ? " hot" : ""}${pinned ? " pinned" : ""}${Actions.picked.has(g.group) ? " picked" : ""}`,
  );
  setAttr(rec.el, "href", href(`/chat/${g.group}`));
  setAttr(rec.el, "aria-current", on ? "true" : null);
  // When it last ran; work still going on says so by its dot and section instead.
  const age = ChatGroups.isRunning(g) ? "" : shortAge(g.updated);
  const ran = age ? L(`最后运行 ${fullTime(g.updated)}`, `Last ran ${fullTime(g.updated)}`) : "";
  rec.time.hidden = !age;
  setText(rec.time, age);
  setAttr(rec.time, "title", ran || null);
  const label = AN.groupLabel ? AN.groupLabel(g) : g.label;
  setAttr(
    rec.el,
    "aria-label",
    L(`${name}，${handoffWord(g)}主管在 ${label}，${word}${ran && `，${ran}`}`, `${name}, ${handoffWord(g)}supervisor in ${label}, ${word}${ran && `, ${ran}`}`),
  );
  const place = itemPlace(g);
  setAttr(rec.el, "title", `${name} · ${place}`);
  const tileKey = `${g.host}|${g.label}|${!!window.Avatars?.custom("host", g.host, "")}`;
  if (rec.tileKey !== tileKey) {
    rec.tileKey = tileKey;
    rec.tile.replaceChildren(hostTile(g.app || g.host, g.label));
  }
  // the dot appears only while something runs
  rec.presence.hidden = !g.live;
  setClass(rec.presence, g.live ? "presence on" : "presence");
  setAttr(rec.presence, "title", g.live ? L("有任务在运行", "Tasks running") : null);
  setText(rec.label, chatName(g));
  rec.pin.hidden = !pinned;
  setAttr(rec.pin, "title", pinned ? L("已置顶", "Pinned") : null);
  // Outside its project's own section, .gi-meta also names the project when not "other".
  const handoff = g.handoff === "pending" || g.handoff === "changed";
  setClass(rec.meta, "gi-meta");
  if (flat) {
    const project = projectTitleOf(g);
    const parts = [];
    if (g.status === "review") parts.push(GROUP.review[0]);
    if (g.handoff === "changed") parts.push(L("主管已更换", "Supervisor changed"));
    if (handoff) parts.push(AN.groupLabel ? AN.groupLabel(g) : g.label);
    if (project) parts.push(project);
    const metaText = parts.filter(Boolean).join(" · ");
    rec.meta.hidden = !metaText;
    setText(rec.meta, metaText);
  } else {
    const metaText = handoff ? `${handoffWord(g)}${place}` : "";
    rec.meta.hidden = !metaText;
    setText(rec.meta, metaText);
  }
  const cleaned = typeof ChatIsolatedCleanup !== "undefined" ? ChatIsolatedCleanup.doneCount(g.group) : 0;
  rec.bottom.hidden = rec.iso.hidden = !g.isolated_count && !cleaned;
  setText(rec.iso, g.isolated_count ? isolatedCount(g.isolated_count) : L(`已清理 ${cleaned} 个隔离目录`, `${cleaned} isolated dirs cleaned`));
  if (typeof ChatGit !== "undefined") ChatGit.decorateItem?.(rec, g);
}
// The boss, then the project when the item is pinned under awaiting handoff.
function itemPlace(g) {
  const project = g.handoff === "pending" ? projectTitleOf(g) : "";
  const label = AN.groupLabel ? AN.groupLabel(g) : g.label;
  return [label, project !== chatName(g) && project].filter(Boolean).join(" · ");
}
// Isolated directories nobody works in any more still wait for boss to release them.
function isolatedCount(n) {
  return L(`${n} 个隔离目录`, `${n} isolated dirs`);
}
// An agent taken over by another boss (ADR-0033).
function handoffWord(g) {
  return g.handoff === "changed" ? L("主管已更换 · ", "Supervisor changed · ") : "";
}
function sidebarPrefs() {
  return typeof ChatSidebar !== "undefined" ? ChatSidebar.prefs() : (ChatGroups.defaultPrefs || { view: "project" });
}
function sidebarQuery() {
  return typeof ChatSidebar !== "undefined" ? ChatSidebar.query() : "";
}
function renderList() {
  const groups = state.groupsData;
  const listed = new Set(groups.map((g) => g.group));
  for (const id of state.items.keys()) if (!listed.has(id)) state.items.delete(id);
  state.liveMore.clear();
  const prefs = sidebarPrefs();
  const query = sidebarQuery();
  const nodes = sectionNodes(groups, { prefs, query });
  for (const id of state.moreNodes.keys()) if (!state.liveMore.has(id)) state.moreNodes.delete(id);
  // No "no agents yet" before the first load lands, or it flashes and then the list replaces it.
  if (!nodes.length && state.groupsLoaded) {
    const filtered = Boolean(query.trim()) || prefs.filter === "active" || (prefs.hideEmpty && (groups.length || state.projects.length));
    nodes.push(h("div.gl-empty", {}, filtered ? L("无匹配项", "No matches") : L("还没有工作区", "No workspaces yet")));
  }
  reconcile(el.list, nodes);
  if (typeof ChatSidebar !== "undefined") {
    ChatSidebar.syncUI?.();
    ChatSidebar.syncActiveHighlight?.();
  }
}
// The cap may never hide a pending handoff, work going on, a pinned agent, or the agent already open.
function mustShow(g) {
  return (
    g.handoff === "pending" ||
    ChatGroups.isRunning(g) ||
    g.group === state.selected ||
    isGroupPinned(g.group)
  );
}
function itemNode(g, folded, flat = false) {
  let rec = state.items.get(g.group);
  if (!rec) state.items.set(g.group, (rec = createItem(g)));
  updateItem(rec, g, flat);
  setAttr(rec.el, "data-folded", folded ? "true" : null);
  return rec.el;
}
function isFolded(id) {
  if (!state.folded.has(id)) state.folded.set(id, stored(`${FOLD_KEY}.${id}`) === "1");
  return state.folded.get(id);
}
function toggleFold(id) {
  const folded = !isFolded(id);
  state.folded.set(id, folded);
  store(`${FOLD_KEY}.${id}`, folded ? "1" : null);
  renderList();
}
function setAllFolded(folded) {
  const sections = ChatGroups.arrange(state.groupsData, {
    projects: state.projects,
    L,
    sidebar: sidebarData(),
    prefs: sidebarPrefs(),
    query: sidebarQuery(),
  });
  for (const s of sections) {
    if (folded && s.pinned) continue; // folding the projects leaves what is going on in view
    const id = `project:${s.key}`;
    state.folded.set(id, folded);
    store(`${FOLD_KEY}.${id}`, folded ? "1" : null);
  }
  if (!folded) {
    for (const id of state.folded.keys()) {
      state.folded.set(id, false);
      store(`${FOLD_KEY}.${id}`, null);
    }
  }
  renderList();
}
function headNode(section, folded = false) {
  const id = `project:${section.key}`;
  let rec = state.heads.get(id);
  if (!rec) {
    rec = {
      name: h("span.gl-grp-name"),
      hint: h("span.gl-grp-hint"),
      pin: h("span.gl-grp-pin", { "aria-hidden": "true", hidden: true }),
      dot: h("i.gl-grp-dot", { "aria-hidden": "true", hidden: true }),
      count: h("span.gl-grp-n"),
    };
    rec.el = h(
      "button.gl-grp",
      { type: "button" },
      h("span.gl-grp-caret", { "aria-hidden": "true" }),
      rec.name,
      rec.hint,
      rec.pin,
      rec.dot,
      rec.count,
    );
    rec.el.addEventListener("click", () => toggleFold(id));
    rec.el.addEventListener("contextmenu", (e) => {
      if (e.target.closest?.(".gl-grp-add")) return;
      if (rec.section && !rec.section.pinned) Actions.projectMenu(rec.section, e);
    });
    state.heads.set(id, rec);
  }
  setAttr(rec.el, "aria-expanded", folded ? "false" : "true");
  setAttr(rec.el, "data-kind", section.pinned ? section.key.slice(1) : section.other ? "other" : null);
  // Folding hides the open agent too, so its header marks where it is.
  rec.el.classList?.toggle?.("holds-on", folded && section.items.some(isItemOn));
  setAttr(rec.el, "title", section.path || section.title);
  setText(rec.name, section.title);
  setText(rec.hint, section.hint);
  rec.pin.hidden = !section.pinnedProject;
  rec.el.classList?.toggle?.("pinned", Boolean(section.pinnedProject));
  const tone = folded && ChatGroups.foldedTone ? ChatGroups.foldedTone(section.items) : "";
  rec.dot.hidden = !tone;
  setAttr(rec.dot, "data-tone", tone || null);
  const dotTitle = tone === "review"
    ? L("待审核/待接手", "Awaiting review or handoff")
    : tone === "bad"
      ? L("有失败", "Has failed tasks")
      : tone === "run"
        ? L("运行中", "Running")
        : null;
  setAttr(rec.dot, "title", dotTitle);
  setText(rec.count, String(section.items.length));
  rec.section = section;
  if (typeof ChatSidebar !== "undefined") ChatSidebar.attachDrag?.(rec);
  return rec.el;
}
// A "show more" button, made once and reused: reconcile matches nodes, so it keeps its place and
// the click handler reads whatever this render decided it opens.
function moreNode(id, text, act, folded, less = false) {
  let rec = state.moreNodes.get(id);
  if (!rec) {
    rec = { el: h(`button.gl-more${less ? ".gl-less" : ""}`, { type: "button" }) };
    rec.el.addEventListener("click", () => rec.act?.());
    state.moreNodes.set(id, rec);
  }
  rec.act = act;
  setText(rec.el, text);
  setAttr(rec.el, "data-folded", folded ? "true" : null);
  state.liveMore.add(id);
  return rec.el;
}
// The list itself: what awaits a handoff, what is running, then the projects or the flat rest.
// Folded entries stay in the list (the narrow rail has no headers to open them) but are not shown.
// A long list keeps only its first groups and first entries until the reader asks for more, and
// what was asked for can be put away again.
function sectionNodes(groups, { prefs, query }) {
  const nodes = [];
  const order = [];
  const live = new Set();
  const { caps } = ChatGroups;
  const searching = Boolean(query && query.trim());
  const flat = prefs.view === "flat";
  const arrange = flat ? ChatGroups.arrangeFlat : ChatGroups.arrange;
  const sections = arrange(groups, { projects: state.projects, L, sidebar: sidebarData(), prefs, query });
  const isRecent = (s) => s.key === ChatGroups.recent;
  const baseOf = (s) => (isRecent(s) ? caps.recent : caps.items);
  const { sections: kept, hiddenGroups } = ChatGroups.capSections(sections, {
    groupLimit: searching ? Infinity : caps.groups + state.moreGroups,
    itemLimit: (s) => (searching ? Infinity : baseOf(s) + (state.moreItems.get(`project:${s.key}`) || 0)),
    must: mustShow,
  });
  for (const section of kept) {
    const id = `project:${section.key}`;
    const more = `items:${id}`;
    // A flat list with nothing above it needs no header, and then has nothing to unfold it with.
    const headed = !(isRecent(section) && kept.length === 1);
    const folded = headed && !searching && isFolded(id);
    if (headed) {
      live.add(id);
      nodes.push(headNode(section, folded));
    }
    for (const g of section.shown) {
      nodes.push(itemNode(g, folded, flat || section.key === ChatGroups.running));
      if (!folded) order.push(g.group);
    }
    if (section.hidden) {
      const step = Math.min(isRecent(section) ? caps.recent : caps.itemStep, section.hidden);
      nodes.push(
        moreNode(more, L(`再显示 ${step} 条`, `Show ${step} more`), () => {
          state.moreItems.set(id, (state.moreItems.get(id) || 0) + step);
          renderList();
        }, folded),
      );
    }
    if (!searching && state.moreItems.get(id) && section.shown.length > ChatGroups.capped(section.items, baseOf(section), mustShow).length)
      nodes.push(
        moreNode(`less:${id}`, L("收起", "Show less"), () => {
          state.moreItems.delete(id);
          renderList();
          state.heads.get(id)?.el.scrollIntoView?.({ block: "nearest" });
        }, folded, true),
      );
  }
  if (hiddenGroups) {
    const step = Math.min(caps.groupStep, hiddenGroups);
    nodes.push(
      moreNode("groups:project", L(`再显示 ${step} 个项目`, `Show ${step} more projects`), () => {
        state.moreGroups += caps.groupStep;
        renderList();
      }),
    );
  }
  if (!searching && !flat && state.moreGroups && sections.filter((s) => !s.pinned).length > caps.groups)
    nodes.push(
      moreNode("less:groups", hiddenGroups ? L("收起", "Show less") : L("收起项目", "Show fewer projects"), () => {
        state.moreGroups = 0;
        renderList();
        el.list.lastElementChild?.scrollIntoView?.({ block: "nearest" });
      }, false, true),
    );
  for (const id of state.heads.keys()) if (!live.has(id)) state.heads.delete(id);
  state.order = order;
  return nodes;
}
const flashing = new WeakMap(); // a head -> what ends its flash
function revealProject(key) {
  if (!key) return;
  const id = `project:${key}`;
  let dirty = false;
  if (isFolded(id)) {
    state.folded.set(id, false);
    store(`${FOLD_KEY}.${id}`, null);
    dirty = true;
  }
  const sections = ChatGroups.arrange(state.groupsData, { projects: state.projects, L, sidebar: sidebarData(), prefs: sidebarPrefs() });
  const regularIndex = sections.filter((s) => !s.pinned).findIndex((s) => s.key === key);
  if (regularIndex >= 0 && regularIndex >= ChatGroups.caps.groups + state.moreGroups) {
    const needed = regularIndex + 1 - ChatGroups.caps.groups;
    state.moreGroups += Math.ceil(needed / ChatGroups.caps.groupStep) * ChatGroups.caps.groupStep;
    dirty = true;
  }
  if (dirty || !state.heads.has(id)) renderList();
  const head = state.heads.get(id)?.el;
  if (!head) return;
  head.scrollIntoView?.({ block: "nearest" });
  head.focus?.({ preventScroll: true });
  head.classList?.remove("flash");
  void head.offsetWidth;
  head.classList?.add("flash");
  clearTimeout(flashing.get(head));
  flashing.set(head, setTimeout(() => head.classList?.remove("flash"), 1700));
}

// ---------------------------------------------------------------- what everyone is doing
