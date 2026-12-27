"use strict";
// How many are at work, and how many wait for an answer: the people the hive counts, each once.
function counts(c, ctx) {
  const states = [...ctx.desks.values()].map((d) => ChatSwarm.stateOf(d, ctx)), of = (state) => states.filter((one) => one === state).length;
  return { running: of("run"), asking: of("ask"), review: c.rooms.reduce((n, r) => n + (r.pending_review || 0), 0) };
}
// Whether a meeting is actively in session (running or awaiting supervisor review).
const liveRoom = (r) => Boolean(r && urgent(r.status));
// Whether a meeting occupies an office canvas slot: backend decides (`r.shown`);
// older payloads without `shown` fall back to `liveRoom(r)`.
const fullRoom = (r) => Boolean(r && (typeof r.shown === "boolean" ? r.shown : liveRoom(r)));
const isLiveRoom = (id, ctx) => (ctx.liveRooms ? ctx.liveRooms.has(id) : Boolean(ctx.fullRooms?.has(id) && (!ctx.rooms?.get(id) || liveRoom(ctx.rooms.get(id)))));

// Mood picks the character frame; word is the plain status shown under the desk.
function deskMood(d, ctx) {
  const acts = activities(d);
  const meeting =
    acts.find((a) => a.kind === "meeting" && isLiveRoom(a.room, ctx)) ||
    seatedIn(d, ctx);
  const privateRun = acts.some(
    (a) => a.kind === "private" && a.status === "running",
  );
  if (privateRun)
    return {
      mood: "working",
      word: meeting ? L("私聊处理中 · 另一席在开会", "In private chat · also in meeting") : L("私聊处理中", "In private chat"),
      away: null,
    };
  if (meeting) {
    const room = ctx.rooms.get(meeting.room);
    return {
      mood: "idle",
      word: L(`在会议室「${room?.title || "会议"}」`, `In meeting "${room?.title || "Meeting"}"`),
      away: `${meeting.room}|${meeting.seat}`,
    };
  }
  if (d.status === "failed")
    return { mood: "failed", word: L("上次失败", "Last failed"), away: null };
  // Cut off before the service saw how it ended (a restart): neither finished nor failed.
  if (d.status === "unknown")
    return { mood: "idle", word: L("结果未知", "Result unknown"), away: null };
  if (d.status === "pending")
    return { mood: "idle", word: L("等待中", "Pending"), away: null };
  // Idle means the latest call finished; the figure rests, the word says how it ended.
  return AN.dozing(d)
    ? {
        mood: "sleep",
        word: L("已完成 · 休息中", "Finished · Resting"),
        away: null,
      }
    : { mood: "idle", word: L("已完成", "Finished"), away: null };
}
// A seat that has answered stays at the table until its round ends, so it is never drawn twice.
function seatedIn(d, ctx) {
  if (!d.room || !isLiveRoom(d.room, ctx)) return null;
  const seat = ctx.rooms.get(d.room)?.seats.find((s) => s.desk === d.key);
  return seat ? { room: d.room, seat: seat.seat } : null;
}
// A bubble's word, with three dots after it while they are at it.
function setSay(node, say, busy = false) {
  const key = `${say}|${busy}`;
  if (node.dataset.say === key) return;
  node.dataset.say = key;
  node.replaceChildren(say, ...(busy ? [h("span.dots", {}, h("i"), h("i"), h("i"))] : []));
}
const img = (cls, file) =>
  h(`img.${cls}`, {
    src: ART.url(`office/${file}.webp`),
    alt: "",
    draggable: "false",
  });
// Swap the character figure only when the model family changes; the frames stay decoded otherwise.
// The figure sits right before `before` (the desk), so the desk covers its lower half.
function dress(rec, name, slot, before) {
  if (rec.char !== name) {
    rec.char = name;
    const fig = ART.figure(name);
    if (rec.fig) rec.fig.remove();
    rec.fig = fig;
  }
  if (rec.fig.parentNode !== slot || rec.fig.nextSibling !== before)
    slot.insertBefore(rec.fig, before);
}
const svg = (tag, attrs, ...children) => {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
  node.append(...children);
  return node;
};
// The ring around someone is their state (chat.css, by data-tone), a mark within it what they are. A member has a piece of its
// lead's fan, lit along its outer edge.
const ringFrame = () => svg("svg", { class: "frame", viewBox: "-100 -100 200 200", "aria-hidden": "true" },
  svg("circle", { class: "line", r: "99", pathLength: "360" }), svg("circle", { class: "mark", r: "95", pathLength: "144" }));
// Where the pointer is on somebody: one plain shape that stands still under all they are drawn with, out to the tips of their
// teeth. Nothing that moves, no figure and no text takes the pointer (chat.css), so it never changes while the hand rests.
const SWELL = 6; // how far the water around a ring rises
const hitArea = () => svg("svg", { class: "hit", "aria-hidden": "true" }, svg("path", { class: "whole" }), svg("path", { class: "band" }), svg("path", { class: "ends" }));
// Its own box holds all of the shape: `box` is [left, top, width, height] around the middle, which lies at `x`, `y` of the parent.
function fitArea(area, box, x, y) {
  setAttr(area, "viewBox", box.map((v) => v.toFixed(1)).join(" "));
  Object.assign(area.style, { left: `calc(${x} + ${box[0].toFixed(1)}px)`, top: `calc(${y} + ${box[1].toFixed(1)}px)`, width: `${box[2].toFixed(1)}px`, height: `${box[3].toFixed(1)}px` });
}
const circlePath = (r, x = 0, y = 0) => `M${(x + r).toFixed(1)} ${y.toFixed(1)}a${r} ${r} 0 1 1 ${-2 * r} 0a${r} ${r} 0 1 1 ${2 * r} 0Z`;
const sliceFrame = () => svg("svg", { class: "slice", "aria-hidden": "true" }, svg("path", { class: "line" }), svg("path", { class: "lit" }));
// Model & effort curved along the upper inner arc of a supervisor or layer-2 disc (static SVG, never rotates with gears).
let arcSeq = 0;
const ARC_RIM_GAP = 2.4; // screen px between glyph cap/ascender top (incl. AA) and innermost ring/gear edge across all zooms
const ARC_ASCENDER = 0.77; // rendered glyph ascender + AA height above SVG baseline as a share of fontPx
const ARC_SPEC = {
  // Innermost visible rim radius in disc coordinates (R=144 for layer-2, R=232 for boss):
  // - plain direct: Clockwork gear hole inner edge (137.0), Tide .frame .line r=99 inner edge (141.3)
  // - lead/review with .frame .mark: Clockwork r=94.2 inner edge (135.1), Tide r=95 inner edge (136.3)
  // - pro with dotted .frame .mark (stroke 1.7): Clockwork (134.4), Tide (135.6)
  // - boss inner white ring: 229.2
  lead: {
    R: 144, rim: 137.0, tideRim: 141.3,
    markRim: { lead: 135.1, review: 135.1, pro: 134.4 },
    tideMarkRim: { lead: 136.3, review: 136.3, pro: 135.6 },
    outer: 134, span: (66 * Math.PI) / 180, maxSpan: (76 * Math.PI) / 180,
  },
  boss: { R: 232, rim: 229.2, tideRim: 229.2, outer: 224, span: (62 * Math.PI) / 180, maxSpan: (72 * Math.PI) / 180 },
};
function arcRim(kind, geared = true, markKind = "") {
  const spec = ARC_SPEC[kind];
  if (markKind) {
    const map = geared ? spec.markRim : spec.tideMarkRim;
    if (map && map[markKind]) return map[markKind];
  }
  return geared ? spec.rim : spec.tideRim;
}
function arcRadius(kind, au, k = 1, geared = typeof OfficeLook?.geared === "function" ? OfficeLook.geared() : true, markKind = "") {
  const fontPx = 12 * au, safeK = Math.max(0.1, k || 1);
  const rim = arcRim(kind, geared, markKind);
  return Math.max(40, rim - Math.min(12, ARC_RIM_GAP / safeK) - ARC_ASCENDER * fontPx);
}
function arcPathD(r, span) {
  const x = (r * Math.sin(span)).toFixed(2), y = (-r * Math.cos(span)).toFixed(2);
  return `M${-x} ${y}A${r.toFixed(2)} ${r.toFixed(2)} 0 0 1 ${x} ${y}`;
}
function arcFrame(kind) {
  const { R, outer, span } = ARC_SPEC[kind], id = `arc-m-${++arcSeq}`;
  const path = svg("path", { id, d: arcPathD(outer - 16, span) });
  const tp = svg("textPath", { href: `#${id}`, startOffset: "50%", "text-anchor": "middle" });
  tp.setAttributeNS?.("http://www.w3.org/1999/xlink", "xlink:href", `#${id}`);
  const node = svg("svg", { class: "arc-meta", viewBox: `${-R} ${-R} ${2 * R} ${2 * R}`, "aria-hidden": "true" },
    svg("defs", {}, path),
    svg("text", {}, tp),
  );
  node.dataset.arcKind = kind;
  return { node, path, tp, kind, r: 0, text: "", model: "", effort: "" };
}
let arcMeasureCtx = null;
function arcMeasureFont(fontPx, weightToken = "--fw-regular") {
  const cs = typeof getComputedStyle === "function" && globalThis.document?.documentElement
    ? getComputedStyle(document.documentElement)
    : null;
  const weight = cs?.getPropertyValue(weightToken).trim() || "normal";
  const family = cs?.getPropertyValue("--sans").trim() || "sans-serif";
  return [weight, `${fontPx}px`, family].join(" ");
}
function measureArcPx(text, fontPx, weightToken = "--fw-regular") {
  if (!text) return 0;
  if (globalThis.document?.createElement) {
    if (!arcMeasureCtx) arcMeasureCtx = document.createElement("canvas").getContext?.("2d") || null;
    if (arcMeasureCtx) {
      arcMeasureCtx.font = arcMeasureFont(fontPx, weightToken);
      return arcMeasureCtx.measureText(text).width;
    }
  }
  let w = 0;
  for (const ch of text) w += ch.charCodeAt(0) > 127 ? fontPx * 0.98 : fontPx * 0.56;
  return w;
}
function fitArcMeta(model, effort, maxPx, fontPx, maxBarePx = maxPx) {
  if (!model && !effort) return "";
  if (!model) return measureArcPx(effort, fontPx) <= maxPx ? effort : "";
  const full = effort ? `${model} · ${effort}` : model;
  if (measureArcPx(full, fontPx) <= maxPx) return full;
  if (effort && / · fast$/.test(effort)) {
    const noFast = `${model} · ${effort.replace(/ · fast$/, "")}`;
    if (measureArcPx(noFast, fontPx) <= maxPx) return noFast;
  }
  // Never clip the model name on SVG textPath: show it whole if it fits the arc, otherwise hide (hover still shows it).
  return measureArcPx(model, fontPx) <= maxBarePx ? model : "";
}
function syncArc(arc, au = Orbit?.au?.() || Orbit?.tu?.() || 1.3, k = Orbit?.camera?.()?.k || 1) {
  if (!arc) return;
  const { span, maxSpan } = ARC_SPEC[arc.kind], fontPx = 12 * au;
  const geared = typeof OfficeLook?.geared === "function" ? OfficeLook.geared() : true;
  const r = arcRadius(arc.kind, au, k, geared, arc.markKind || "");
  const usable = 2 * r * (span - 0.06);
  const maxUsable = 2 * r * ((maxSpan || span) - 0.06);
  const shown = fitArcMeta(arc.model, arc.effort, usable, fontPx, maxUsable);
  const needSpan = shown && measureArcPx(shown, fontPx) > usable ? (maxSpan || span) : span;
  if (Math.abs(arc.r - r) > 0.2 || arc.span !== needSpan) {
    arc.r = r;
    arc.span = needSpan;
    setAttr(arc.path, "d", arcPathD(r, needSpan));
  }
  if (arc.text !== shown) {
    arc.text = shown;
    setText(arc.tp, shown);
  }
  setAttr(arc.node, "data-empty", shown ? null : "");
}
// Break a two-line disc label without leaving a single orphan character: prefer splitting at a space,
// otherwise balance the two lines while staying within each row's chord (line1Px, line2Px).
function balanceTwoLines(raw, line1Px, line2Px, measurePx) {
  const text = String(raw || "").trim();
  if (!text || !line1Px || measurePx(text) <= line1Px) return { text, narrow: false };
  const spaces = [];
  for (let i = 0; i < text.length; i++) if (text[i] === " ") spaces.push(i);
  let bestOverflow = null;
  if (spaces.length) {
    let best = null;
    for (const i of spaces) {
      const a = text.slice(0, i).trim(), b = text.slice(i + 1).trim();
      if (!a || !b) continue;
      const wa = measurePx(a), wb = measurePx(b);
      const orphan = [...a].length <= 1 || [...b].length <= 1;
      if (wa <= line1Px && wb <= line2Px) {
        const score = (orphan ? 1e6 : 0) + Math.abs(wa - wb);
        if (!best || score < best.score) best = { text: `${a}\n${b}`, narrow: false, score };
      } else if (wa <= line2Px && [...a].length >= 2) {
        if (!bestOverflow || wa > bestOverflow.wa) bestOverflow = { text: `${a}\n${b}`, narrow: true, wa };
      }
    }
    if (best) return { text: best.text, narrow: false };
  }
  const chars = [...text];
  if (chars.length >= 4) {
    // Character-level split: prefer CJK/word boundaries, penalize mid-Latin-word splits heavily but still prefer them over ellipsis.
    let best = null;
    for (let k = 2; k <= chars.length - 2; k++) {
      const a = chars.slice(0, k).join("").trim(), b = chars.slice(k).join("").trim();
      if ([...a].length < 2 || [...b].length < 2) continue;
      const wa = measurePx(a), wb = measurePx(b);
      if (wa <= line1Px && wb <= line2Px) {
        const midWord = /[A-Za-z0-9]/.test(chars[k - 1]) && /[A-Za-z0-9]/.test(chars[k]);
        const punctBonus = /[·/\- ]$/.test(a) ? -8 : 0;
        const score = (midWord ? 1e4 : 0) + Math.abs(wa - wb) + (wa < wb ? 0.5 : 0) + punctBonus;
        if (!best || score < best.score) best = { text: `${a}\n${b}`, narrow: false, score };
      }
    }
    if (best) return { text: best.text, narrow: false };
  }
  if (bestOverflow) return { text: bestOverflow.text, narrow: true };
  return { text, narrow: true };
}
// The disc behind a figure carries its character's colour; chat.css mixes it into either ground.
const DISC = { claude: "#ffd0bb", codex: "#ded7ff", gemini: "#c9e0ff", grok: "#ecd2fb", deepseek: "#bdd2fb", glm: "#bfeed8",
  kimi: "#dfe3ee", minimax: "#ffbfd0", qwen: "#dacdfb", hunyuan: "#bfe9fd", doubao: "#fde09a", muse: "#ffc8cd" };
const FAMILY_DISC = { gpt: "codex" };
function paintDisc(node, char) {
  const family = /^@([^@]+)@/.exec(char)?.[1] || char;
  node.style?.setProperty?.("--disc", DISC[FAMILY_DISC[family] || family] || "#d5d5da");
}
function dressLid(rec, provider) {
  const key = `${provider}|${!!window.Avatars?.custom("host", provider, "")}`;
  if (rec.lidKey === key) return;
  rec.lidKey = key;
  rec.lid.replaceChildren(ART.lid(provider));
}

// ---------------------------------------------------------------- floor head
function renderHead(c, n) {
  el.head.hidden = false;
  if (state.headKey !== c.group) {
    state.headKey = c.group;
    const back = h(
      "a.back",
      { href: href("/chat/"), "aria-label": L("返回项目列表", "Back to projects") },
      L("‹ 项目", "‹ Projects"),
    );
    back.addEventListener("click", (e) => {
      e.preventDefault();
      state.selected = null;
      go("/chat/");
    });
    state.head = {
      title: h("h1"),
      sub: h("span.fh-sub"),
      subKey: "",
      usage: typeof ChatUsage !== "undefined" ? ChatUsage.mount() : null,
      run: h("span.pill.tone-run"),
      iso: h("button.pill.act", { type: "button" }),
    };
    state.head.iso.addEventListener("click", () => openScope({ kind: "isolated" }, state.head.iso));
    el.head.replaceChildren(
      back,
      state.head.title,
      state.head.sub,
      h("span.fh-sum", {}, state.head.usage, state.head.iso, state.head.run),
    );
  }
  const t = state.head;
  setText(t.title, shownName(c));
  renderHeadSub(t, c);
  const dirs = c.isolated?.length || 0;
  t.iso.hidden = !dirs;
  setClass(t.iso, "pill act tone-idle");
  setText(t.iso, isolatedCount(dirs));
  t.run.hidden = !n.running && !n.review;
  setText(t.run, n.running ? L(`${n.running} 个在工作`, `${n.running} working`) : L("会议进行中", "In meeting"));
  if (typeof ChatUsage !== "undefined") ChatUsage.show(c.group);
  if (typeof ChatGit !== "undefined") ChatGit.decorateHead?.(t, c);
}

// ---------------------------------------------------------------- boss office
function bossSpeech(c, match) {
  const messages = c.boss_messages || c.messages;
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.speaker?.role === "manager" && m.kind === "prompt" && match(m)) return m.speaker;
  }
  return null;
}
// Only the figure waits for the new boss's first dispatch or speech; the office belongs to
// the current host immediately. The release time also distinguishes takeovers by the same
// CLI. A different old host can still speak after release, so time alone is not identity.
function seatHolder(c) {
  const marks = (c.boss_messages || c.messages).filter((m) => m.kind === "handoff").map((m) => AN.at(m.time));
  const at = marks.length && c.handoff === "changed" ? Math.max(...marks) : null;
  const later = (m) => m.speaker.provider === c.host && (at === null || AN.at(m.time) >= at);
  const earlier = (m) => !later(m);
  // Pick model and effort from the same message so a newer model never inherits an older turn's effort.
  const metaOf = (when) => {
    const s = bossSpeech(c, (m) => m.speaker.model && when(m));
    return { model: s?.model || "", effort: s?.effort || "" };
  };
  const before = c.previous_host || (c.handoff === "changed" && bossSpeech(c, earlier)?.provider) || "";
  // Handoff metadata alone is not work: only a dispatch or hosting message earns a portrait.
  const workedBefore = (m) => earlier(m) && m.speaker.provider === before;
  if (!before || !bossSpeech(c, workedBefore)) return { host: c.host, ...metaOf(later), current: true, former: null };
  const former = {
    host: before,
    ...metaOf((m) => earlier(m) && m.speaker.provider === before),
  };
  if (!bossSpeech(c, later)) return { ...former, current: false, former: null };
  return { host: c.host, ...metaOf(later), current: true, former };
}
// `live` only means a server is running work right now; an idle boss dozes off like its desks do.
function recentlyActive(c) {
  const g = state.groupsData?.find?.((x) => x.group === c.group);
  const updated = g?.updated || c.updated;
  return Boolean(updated) && Date.now() - AN.at(updated) < AN.SLEEP_AFTER;
}
const MUGS = ["mug", "mug-saucer", "mug-cream", "mug-thermos", "mug-glass", "mug-cat"];
const PLANTS = ["plant", "pot-succulent", "pot-cactus", "vase-tulip", "vase-daisy", "pot-pothos"];
const BOSS_SET = {
  claude: "claude",
  "claude-desktop": "claude",
  codex: "codex",
  "codex-desktop": "codex",
  antigravity: "agy",
  "antigravity-desktop": "agy",
  agy: "agy",
  deepseek: "deepseek",
  grok: "grok",
  codebuddy: "codebuddy",
  workbuddy: "codebuddy",
  zcode: "zcode",
  pi: "pi",
  hermes: "hermes",
};
function deskHash(s) {
  let v = 2166136261;
  for (let i = 0; i < s.length; i++) v = Math.imul(v ^ s.charCodeAt(i), 16777619);
  return v >>> 0;
}
function dressBossSet(rec, host) {
  const set = BOSS_SET[host] || "";
  if (rec.bossSet === set) return;
  rec.bossSet = set;
  rec.chair.src = ART.url(`office/${set ? `boss-chair-${set}` : "chair"}.webp`);
  rec.desk.src = ART.url(`office/${set ? `boss-desk-${set}` : "boss-desk"}.webp`);
  rec.laptop.laptop.dress(set);
}
function linearOffice() {
  return el.floor?.dataset?.layout === "linear";
}

function modelLogoKey(d) {
  return JSON.stringify([d?.provider, d?.art_model || d?.model]);
}

function modelLogo(d) {
  const model = d.art_model || d.model || "";
  const family = window.Avatars?.family(d.provider, model);
  const mark = family ? window.Avatars.create("family", family) : ART.lid(d.provider);
  return h("span.model-logo", { "aria-hidden": "true" }, mark);
}

function officeFace(d) {
  return linearOffice() ? modelLogo(d) : ART.roundHead(deskChar(d));
}

// Linear has the state in a column of its own at the end of every row: its sign, and a word only where someone has to know more
// than that they are at work or done.
const stateCell = () => h("span.row-state", {}, h("span"), h("i"));
function setState(cell, tone, word) {
  setText(cell.children[0], word || "");
  OfficeLook.sign(cell.children[1], tone, true);
}
const icon = (...paths) => svg("svg", { class: "ico", viewBox: "0 0 20 20", "aria-hidden": "true" }, ...paths.map((d) => svg("path", { d })));
const talkIcon = () => icon("M2.8 8.6c0-2.5 2.4-4.5 5.3-4.5s5.3 2 5.3 4.5-2.4 4.5-5.3 4.5c-.7 0-1.3-.1-1.9-.3l-2.5 1.3.4-2.5a4.2 4.2 0 0 1-1.3-3Z", "M15.5 8.3c1.1.8 1.7 1.9 1.7 3.2a3.9 3.9 0 0 1-1.2 2.7l.4 2.2-2.2-1.1c-1.6.4-3.2.1-4.4-.8");

function createBoss() {
  const rec = {
    lid: h("span.lid"),
    scene: null,
    portrait: h("span.boss-portrait", { hidden: true }),
    cli: h("div.cli"),
    st: h("div.st"),
    state: h("span.r"),
  };
  if (linearOffice()) {
    rec.scene = h("span.boss-logo");
  } else {
    rec.chair = img("l-chair", "chair");
    rec.desk = img("l-desk", "boss-desk");
    rec.laptop = Laptop.create(rec.lid);
    rec.front = h("div.front", {}, rec.desk, rec.laptop);
    rec.scene = h("div.scene", {}, rec.portrait, rec.chair, rec.front);
  }
  OfficeLook.strip(el.boss);
  rec.arc = linearOffice() ? null : arcFrame("boss");
  const ring = linearOffice() ? [] : [h("i.boss-ring"), rec.arc.node];
  // linear lists the meetings under the supervisor; the canvas has them in its corner
  rec.meetsSec = h("div.side-sec", { hidden: true });
  rec.meets = h("div.boss-side", { hidden: true }, rec.meetsSec);
  el.boss.replaceChildren(
    h("h2.zone-h", {}, h("span.zone-name", {}, linearOffice() ? L("主管", "Supervisor") : L("主管办公室", "Supervisor’s office")), rec.state),
    (rec.row = h(
      "div.boss-row",
      {},
      h("div.boss-mid", {}, ...ring, rec.scene, h("div.label", {}, rec.cli, rec.st)),
      rec.meets,
    )),
  );
  // The supervisor stands for everything that goes on here.
  el.boss.onclick = () => openScope({ kind: "all" }, el.boss);
  return rec;
}
function drawerVisible() {
  if (!el.drawer) return true;
  if (el.drawer.hidden) return false;
  if (el.drawer.classList?.contains?.("folded") && !state.convPeek) return false;
  return true;
}
function activeSelection() {
  if (!drawerVisible()) return null;
  if (!state.drawer) return null;
  if (state.drawer.kind === "all") return { kind: "boss" };
  if (state.drawer.kind === "channel" || state.drawer.kind === "desk") return { kind: "desk", key: state.drawer.key || state.drawer.lead };
  if (state.drawer.kind === "room") return { kind: "room", id: state.drawer.id };
  return null;
}
function handoffParts(c) {
  const parts = [];
  for (const item of c.handoff_from || []) {
    const at = AN.at(item.claimed_at);
    if (item.status === "linked" && item.group) {
      const prefix = L(`接手自 ${item.label}「`, `Taken over from ${item.label} "`), suffix = L("」", '"');
      parts.push({ prefix, title: item.title, suffix, text: `${prefix}${item.title}${suffix}`, group: item.group, at });
    } else if (item.status === "cleaned") {
      parts.push({ text: L("接手自原 agent（已清理）", "Taken over from cleaned agent"), at });
    }
  }
  for (const item of c.handoff_to || []) {
    const at = AN.at(item.claimed_at);
    if (item.status === "marked") {
      parts.push({ text: L("已标为已接手", "Marked as taken over"), at });
    } else if (item.status === "claimed") {
      parts.push({ text: L(`已由 ${item.label} 接手`, `Taken over by ${item.label}`), at });
    } else if (item.status === "linked" && item.group) {
      const prefix = L(`已由 ${item.label}「`, `Taken over by ${item.label} "`), suffix = L("」接手", '"');
      parts.push({ prefix, title: item.title, suffix, text: `${prefix}${item.title}${suffix}`, group: item.group, at });
    } else if (item.status === "cleaned") {
      parts.push({ text: L(`已由 ${item.label} 接手（已清理）`, `Taken over by ${item.label} (cleaned)`), at });
    }
  }
  return parts;
}
function handoffNotes(c) {
  return [...handoffParts(c), ...(c.took_over ? [{ text: c.took_over, at: 0 }] : [])];
}
let handoffMeasureCtx = null;
function measureHandoffPx(text, node) {
  if (!globalThis.document?.createElement || typeof getComputedStyle !== "function") return 0;
  if (!handoffMeasureCtx) handoffMeasureCtx = document.createElement("canvas").getContext?.("2d") || null;
  if (!handoffMeasureCtx) return 0;
  const cs = getComputedStyle(node);
  handoffMeasureCtx.font = cs.font || `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
  return handoffMeasureCtx.measureText(text).width;
}
function fitHandoffTitle(titleEl) {
  const full = titleEl?.dataset?.fullTitle;
  if (!full) return;
  setText(titleEl, full);
  const avail = titleEl.clientWidth;
  if (!avail || titleEl.scrollWidth <= avail + 0.5) return;
  const chars = [...full];
  let lo = 0, hi = chars.length;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (measureHandoffPx(`${chars.slice(0, mid).join("")}…`, titleEl) <= avail - 0.5) lo = mid;
    else hi = mid - 1;
  }
  setText(titleEl, lo > 0 ? `${chars.slice(0, lo).join("")}…` : "…");
}
// The office header carries the app name and the latest handoff record (by claimed_at when present); earlier ones stay in its tooltip.
function renderHeadSub(t, c) {
  const notes = handoffNotes(c);
  const latest = notes.length
    ? notes.reduce((best, cur) => (cur.at > 0 && cur.at >= (best.at || 0)) || (!best.at && !cur.at) ? cur : best, notes[0])
    : null;
  const tip = notes.length ? notes.map((p) => p.text).join("\n") : null;
  const key = JSON.stringify([c.label || "", latest, tip || ""]);
  const fitKey = () => `${el.head?.clientWidth || 0}|${el.head?.querySelector?.(".fh-sum")?.offsetWidth || 0}`;
  if (t.subKey === key) {
    const nextKey = fitKey();
    if (t.hoTitle && el.head?.clientWidth && t.hoFitKey !== nextKey) {
      t.hoFitKey = nextKey;
      fitHandoffTitle(t.hoTitle);
    }
    return;
  }
  t.subKey = key;
  t.hoTitle = null;
  t.hoFitKey = "";
  const nodes = [h("span.fh-app", {}, c.label || "")];
  if (latest) {
    let content;
    if (latest.title != null) {
      t.hoTitle = h("span.fh-ho-title", { "data-full-title": latest.title }, latest.title);
      content = [h("span.fh-ho-fix", {}, latest.prefix), t.hoTitle, h("span.fh-ho-fix", {}, latest.suffix)];
    } else {
      content = [h("span.fh-ho-title", {}, latest.text)];
    }
    const ho = latest.group
      ? h("a.fh-ho", { href: href(`/chat/${encodeURIComponent(latest.group)}`), title: tip }, ...content)
      : h("span.fh-ho", { title: tip }, ...content);
    if (latest.group) {
      ho.addEventListener?.("click", (e) => {
        e.preventDefault();
        go(`/chat/${encodeURIComponent(latest.group)}`);
      });
    }
    nodes.push(h("span.fh-sep", {}, " · "), ho);
  }
  t.sub.replaceChildren(...nodes);
  setAttr(t.sub, "title", tip);
  if (t.hoTitle && el.head) {
    if (!t.hoResize && typeof ResizeObserver === "function") {
      t.hoResize = new ResizeObserver(() => {
        if (!t.hoTitle) return;
        const nextKey = fitKey();
        if (t.hoFitKey === nextKey) return;
        t.hoFitKey = nextKey;
        fitHandoffTitle(t.hoTitle);
      });
      t.hoResize.observe(el.head);
      const sumEl = el.head.querySelector?.(".fh-sum");
      if (sumEl) t.hoResize.observe(sumEl);
    }
    t.hoFitKey = fitKey();
    if (el.head.clientWidth) fitHandoffTitle(t.hoTitle);
    else if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => t.hoTitle && fitHandoffTitle(t.hoTitle));
  }
}
// Only the supervisor's model and effort live under their name; without a recorded model, leave it empty.
function renderBossState(rec, model, effort = "") {
  const shownModel = model || "";
  const shownEffort = shownModel ? effort || "" : "";
  const full = [shownModel, shownEffort].filter(Boolean).join(" · ");
  if (!shownEffort) {
    if (rec.stateKey) {
      rec.state.replaceChildren?.();
      rec.stateKey = "";
    }
    setText(rec.state, shownModel);
  } else {
    const key = JSON.stringify([shownModel, shownEffort]);
    if (rec.stateKey !== key) {
      rec.stateKey = key;
      rec.state.replaceChildren(shownModel, h("span.eff", {}, h("i", {}, " · "), h("span", {}, shownEffort)));
    }
  }
  setAttr(rec.state, "title", full || null);
}
function updateBoss(rec, c, n) {
  const holder = seatHolder(c);
  const model = holder.model;
  // Before any dispatch the figure wears the CLI's default model; only a reported model is named.
  const artModel = !holder.model && !holder.former && holder.host === c.host
    ? (c.boss_art_model || model)
    : model;
  if (linearOffice()) {
    // the app they sit in, as in the list of conversations: nobody below has a mark like it
    const key = c.app || c.host;
    if (rec.logoKey !== key) {
      rec.logoKey = key;
      rec.scene.replaceChildren(hostTile(key, c.label));
    }
  } else {
    dress(rec, ART.character(holder.host, artModel), rec.scene, rec.front);
    paintDisc(el.boss, rec.char);
    dressBossSet(rec, c.host);
    dressLid(rec, c.app || c.host);
    hangPortrait(rec, c, holder.former);
  }
  const mood = n.running || n.review || n.asking
    ? "working"
    : recentlyActive(c)
      ? "idle"
      : "sleep";
  const statusText = n.running
    ? L(`等 ${n.running} 个回复`, `Waiting on ${n.running}`)
    : n.review
      ? L("会议进行中", "In meeting")
      : n.asking
        ? L(`${n.asking} 个待答复`, `${n.asking} to answer`)
        : L("空闲", "Idle");
  setAttr(el.boss, "data-mood", mood);
  setText(rec.cli, c.label);
  setText(rec.st, statusText);
  if (!linearOffice()) OfficeLook.wear(el.boss, { kind: "boss", tone: mood === "working" ? "run" : "rest" });
  const effort = holder.effort || (holder.current && holder.host === c.host ? c.boss_effort : "") || "";
  const named = model ? deskParts({ identity: { provider: holder.host, model, model_short: model }, effort }) : { name: "", effort: "" };
  renderBossState(rec, named.name, named.effort);
  if (rec.arc) {
    rec.arc.model = named.name || "";
    rec.arc.effort = named.name ? named.effort || "" : "";
    syncArc(rec.arc);
  }
  const notes = handoffNotes(c).map((p) => p.text);
  const meta = [named.name, named.effort].filter(Boolean).join(" · ");
  const zhParts = [L("主管办公室", "Supervisor’s office"), meta, ...notes, rec.st.textContent, L("查看全部消息", "view all messages")].filter(Boolean);
  setAttr(el.boss, "aria-label", zhParts.join(L("，", ", ")));
  el.boss.classList.toggle("sel", activeSelection()?.kind === "boss");
}

// Once the new boss has spoken, a different former character hangs on the wall to its left.
function hangPortrait(rec, c, former) {
  const face = former ? ART.character(former.host, former.model) : "";
  setHidden(rec.portrait, !former || face === rec.char);
  setAttr(rec.portrait, "title", c.took_over || null);
  if (rec.portraitFace === face) return;
  rec.portraitFace = face;
  rec.portrait.replaceChildren(...(face ? [ART.head(face)] : []));
}

// ---------------------------------------------------------------- beside the boss
// Meetings (in session first, ended kept for reopening) beside the boss.
const answered = (r) => Boolean(r.pending_review) && urgent(r.status) && r.status !== "running";
const roomTone = (r) => (answered(r) ? "ask" : urgent(r.status) ? "run" : r.status === "failed" ? "bad" : "done");
function sideItems(c, ctx) {
  const recent = (a, b) => AN.at(b.last_active) - AN.at(a.last_active);
  return [...c.rooms]
    .sort((a, b) => Number(liveRoom(b)) - Number(liveRoom(a)) || Number(fullRoom(b)) - Number(fullRoom(a)) || recent(a, b))
    .map((r) => {
      const here = r.seats.map((s) => ctx.desks.get(s.desk)).filter(Boolean), tone = roomTone(r);
      const seats = liveRoom(r) ? here.map((d) => ChatSwarm.seatTone(r, d)) : null;
      const ended = !liveRoom(r) && r.status !== "failed";
      const waitingNext = r.status === "waiting" || r.round?.status === "waiting";
      const rounds = (n) => L(`${n} 轮`, `${n} ${n === 1 ? "round" : "rounds"}`);
      const brief = r.round
        ? waitingNext
          ? L(`第 ${r.round.number} 轮 · 等待下一轮`, `Round ${r.round.number} · Waiting for next round`)
          : ended
            ? L(`已结束 · ${rounds(r.round.number)}`, `Ended · ${rounds(r.round.number)}`)
            : L(`第 ${r.round.number} 轮`, `Round ${r.round.number}`)
        : waitingNext
          ? L("等待下一轮", "Waiting for next round")
          : ended
            ? L("等待开始", "Waiting to start")
            : "";
      return {
        kind: "room",
        scope: { kind: "room", id: r.id },
        heads: here,
        name: r.title,
        sub: `${roundText(r)} · ${L(`${r.seats.length} 位参会`, `${r.seats.length} seats`)}`,
        tone,
        // linear says no more than this in the row, and the rest on hover
        brief,
        word: { ask: L("待审核", "To review"), bad: L("未成功", "Failed") }[tone] || "",
        who: seats ? here.map((d, i) => `${d.role || deskName(d)} ${SEAT[seats[i]]().word}`).join(L("、", ", ")) : "",
        seats,
        time: r.last_active ? relTime(r.last_active) : "",
      };
    });
}
function isSideSelected(item, sel) {
  if (!sel || !item.scope) return false;
  if (item.scope.kind === "room") return sel.kind === "room" && sel.id === item.scope.id;
  if (item.scope.kind === "desk") return sel.kind === "desk" && sel.key === item.scope.key;
  return false;
}
const faces = ({ heads, seats }, most) => h("span.td-heads", {}, heads.slice(0, most).map((d, i) => h("span.td-head", { "data-tone": seats?.[i] }, officeFace(d))), heads.length > most && h("small", {}, `+${heads.length - most}`));
function sideList(node, title, items) {
  const sel = activeSelection();
  // A relative time is patched in place; it never rebuilds the list.
  const key = JSON.stringify([
    title,
    items.map((item) => ({
      id: item.id || item.scope?.id || item.scope?.key || item.name,
      name: item.name,
      sub: item.sub,
      tone: item.tone,
      seats: item.seats,
      sel: isSideSelected(item, sel),
      heads: item.heads.map(d => linearOffice() ? [d.provider, d.art_model, d.model] : deskChar(d)),
      time: Boolean(item.time),
    })),
    ART.version(),
  ]);
  if (node.dataset.key === key) {
    items.forEach((item, i) => node.times?.[i] && setText(node.times[i], item.time));
    return;
  }
  node.dataset.key = key;
  node.times = [];
  const rows = [], linear = linearOffice();
  for (const item of items) {
    const selected = isSideSelected(item, sel);
    const row = h(
      `button.td-row${selected ? ".sel" : ""}`,
      { type: "button", title: [item.name, item.sub, linear && item.who].filter(Boolean).join("\n"), "aria-label": linear ? [item.name, item.sub, item.word, item.who, item.time].filter(Boolean).join(L("，", ", ")) : null, "data-tone": item.tone },
      linear ? faces(item, item.heads.length > 3 ? 2 : 3) : OfficeLook.sign(h("i"), item.tone), // in linear a row of several people begins with them
      h("span.td-main", {}, h("span.td-name", {}, item.name), h("span.td-sub", {}, linear ? item.brief : item.sub)),
      !linear && faces(item, 5),
      linear ? stateCell() : item.time && (node.times[rows.length] = h("span.td-time", {}, item.time)),
    );
    if (linear) setState(row.querySelector(".row-state"), item.tone, item.word);
    row.addEventListener("click", (e) => {
      e.stopPropagation();
      if (item.scope) openScope(item.scope, row);
    });
    if (item.kind === "room" && item.scope?.id) {
      row.addEventListener("contextmenu", (e) => Actions.roomMenu(item.scope.id, e));
    }
    rows.push(row);
  }
  const list = h("div.side-rows", {}, rows);
  const top = node.querySelector(".side-rows")?.scrollTop || 0;
  node.replaceChildren(...[title && h("h3.td-h", {}, title, items.length ? h("b", {}, String(items.length)) : null), list].filter(Boolean));
  list.scrollTop = top;
}
// The canvas keeps every meeting, over or not, behind a button in its corner: no line ever runs through them there.
function meetingsNode(c, ctx) {
  const open = Boolean(state.meetsOpen), live = c.rooms.filter(liveRoom).length, shown = c.rooms.filter(fullRoom).length, sel = activeSelection();
  const rec = (state.meetsRec ||= { list: h("div.optimized-rows.side-sec"), key: "" });
  if (open) sideList(rec.list, "", sideItems(c, ctx));
  const key = JSON.stringify([document.documentElement.lang, open, c.rooms.length, live, shown]);
  rec.el?.classList.toggle("sel", sel?.kind === "room");
  if (rec.key === key) return rec.el;
  rec.key = key;
  const toggle = h("button.optimized-h", { type: "button", "aria-expanded": String(open) }, L("会议", "Meetings"), h("b", {}, String(c.rooms.length)), h("span.r", {}, open ? L("收起", "Collapse") : L("展开", "Expand")));
  toggle.addEventListener("click", (e) => { e.stopPropagation(); showCorner(open ? null : "meets"); });
  return (rec.el = h("div.optimized.meets", { "aria-label": L(`会议，${c.rooms.length} 场`, `Meetings, ${c.rooms.length}`) }, toggle, open ? rec.list : null));
}
function restTarget(key) {
  if (!key) return null;
  if (typeof key === "string" && key.startsWith("room:")) {
    const id = key.slice(5), rec = state.roomRecs.get(id);
    if (!rec?.el?.isConnected || !rec.crowdFolded?.length || rec.more.hidden) return null;
    return {
      roomId: id,
      name: rec.title.textContent || L("会议", "Meeting"),
      button: rec.more,
      items: rec.crowdFolded.map(({ seat, d, info, name, tone }) => ({
        scope: { kind: "room", id, key: seat.desk || undefined },
        heads: d ? [d] : [],
        name: d?.role || name,
        tone,
        sub: [d?.role && name, info.word].filter(Boolean).join(" · "),
        time: "",
      })),
    };
  }
  const rest = ChatSwarm.others(key);
  if (!rest) return null;
  return {
    name: rest.name,
    button: rest.button,
    items: rest.list.map((d) => ({
      scope: { kind: "desk", key: d.key },
      heads: [d],
      name: d.role || deskName(d),
      tone: ChatSwarm.ownTone ? ChatSwarm.ownTone(d) : ChatSwarm.tone(d),
      sub: [d.role && deskName(d), state.deskRecs.get(d.key)?.mood?.word].filter(Boolean).join(" · "),
      time: d.last_active ? relTime(d.last_active) : "",
    })),
  };
}
// The members of a team or meeting that have no place on the canvas, in the same rows, beside the number that counts them there.
function restNode(ctx) {
  const rest = restTarget(state.restOf);
  if (!rest) return (state.restOf = null);
  const rec = (state.restRec ||= { list: h("div.optimized-rows.side-sec") });
  sideList(rec.list, rest.name, rest.items);
  rec.el ||= h("div.optimized.rest", {}, rec.list);
  setAttr(rec.el, "aria-label", L(`${rest.name}的其余成员，${rest.items.length} 人`, `More members of ${rest.name}, ${rest.items.length}`));
  return rec.el;
}
function renderSides(rec, c, ctx) {
  const meets = sideItems(c, ctx);
  const hasMeets = meets.length > 0 && !Orbit?.on();
  setHidden(rec.meets, !hasMeets);
  setHidden(rec.meetsSec, !hasMeets);
  if (hasMeets) sideList(rec.meetsSec, L("会议", "Meetings"), meets);
  else if (rec.meetsSec.dataset.key) {
    rec.meetsSec.dataset.key = "";
    rec.meetsSec.replaceChildren?.();
  }
}

// ---------------------------------------------------------------- desks
function createDesk(d) {
  const rec = {
    key: d.key,
    say: h("span.say", { "aria-hidden": "true" }),
    lid: h("span.lid"),
    nm: h("div.nm"),
    cliText: h("span"),
    role: h("div.role"),
    model: h("span"),
    word: h("span"),
    effort: h("span.eff"), // how hard they try, in their CLI's own word
    lead: h("span.tag.tag-role", { hidden: true }),
    specialist: h("span.tag.tag-specialist", { hidden: true }),
    reviewer: h("span.tag.tag-review", { hidden: true }),
    state: stateCell(),
    access: h("span.tag.tag-access", {
      hidden: true,
      title: L("主管声明的访问等级，只是约定，不改变 CLI 的实际权限", "Access level declared by the supervisor; advisory only, does not change actual CLI permissions"),
    }),
  };
  rec.avatar = h("span.finished-face");
  rec.effort.append(h("i", {}, " · "), rec.word);
  rec.nm.append(rec.model, rec.effort);
  // In linear "Lead" stands right behind the name.
  const linear = linearOffice();
  rec.label = h("div.label", {}, rec.nm, h("div.cli", {}, rec.cliText), linear ? h("span.who", {}, rec.role, rec.lead) : rec.role);
  rec.el = h("button.desk", { type: "button" },
    h("span.desk-tags", {}, !linear && rec.lead, rec.specialist, rec.reviewer, rec.access),
    rec.say, rec.avatar, rec.label, rec.state);
  rec.d = d;
  // Always its own conversation, however often it is clicked.
  rec.el.addEventListener("click", () => openScope({ kind: "desk", key: (rec.d || d).key }, rec.el));
  return rec;
}
// Mount artwork only for a full desk. The button remains focused across role changes.
function deskArt(rec, d, compact, inFan) {
  inFan &&= compact;
  if (inFan !== Boolean(rec.slice)) {
    rec.slice?.remove();
    OfficeLook.strip(rec.el);
    rec.slice = inFan ? sliceFrame() : null;
    if (inFan) rec.el.prepend(rec.slice);
  }
  if (compact) {
    if (rec.scene?.parentNode) { rec.scene.remove(); rec.hit.remove(); rec.frame.remove(); rec.arc?.node?.remove(); }
    const key = linearOffice() ? JSON.stringify([d.provider, d.model, d.art_model]) : deskChar(d);
    if (rec.faceKey !== key) {
      rec.faceKey = key;
      rec.avatar.replaceChildren(officeFace(d), ...(linearOffice() ? [] : [ringFrame()]));
      paintDisc(rec.avatar, deskChar(d));
    }
    return;
  }
  if (!rec.scene) {
    const idx = deskHash(d.key || "");
    rec.front = h("div.front", {}, img("l-desk", "desk"),
      img("l-desk", MUGS[idx % MUGS.length]),
      img("l-desk", PLANTS[Math.floor(idx / MUGS.length) % PLANTS.length]), Laptop.create(rec.lid));
    rec.scene = h("div.scene", {}, img("l-chair", "chair"), rec.front);
  }
  if (rec.scene.parentNode !== rec.el) {
    rec.el.insertBefore(rec.scene, rec.label);
    rec.el.prepend((rec.hit ||= hitArea()), (rec.frame ||= ringFrame()), (rec.arc ||= arcFrame("lead")).node);
    OfficeLook.strip(rec.el);
  }
  dress(rec, deskChar(d), rec.scene, rec.front);
  paintDisc(rec.el, rec.char);
  dressLid(rec, d.provider);
}

function updateDesk(rec, d, ctx, folded = false) {
  rec.d = d;
  let s = deskMood(d, ctx);
  const team = ctx.teams?.get(d.key);
  if (team) s = ChatSwarm.mood(s, d, team);
  const led = team && team.lead.key !== d.key ? L(`由 ${handleOf(team.lead)} 派出`, `Dispatched by ${handleOf(team.lead)}`) : "";
  const linear = linearOffice();
  const worker = Boolean(led);
  const compact = worker || folded || linear || Boolean(d.room);
  const tone = typeof ChatSwarm !== "undefined" ? ChatSwarm.tone(d) : "";
  const own = typeof ChatSwarm !== "undefined" && ChatSwarm.ownTone ? ChatSwarm.ownTone(d) : tone;
  const caption = worker && !linear;
  setHidden(rec.lead, !team || worker);
  setText(rec.lead, L("组长", "Lead"));
  setHidden(rec.specialist, !d.bot);
  setHidden(rec.reviewer, !worker || !d.swarm?.review || Boolean(d.bot));
  rec.specialist.classList.toggle("worker-badge", caption && !rec.specialist.hidden);
  rec.reviewer.classList.toggle("worker-badge", caption && !rec.reviewer.hidden);
  setText(rec.specialist, L(worker || linear || Orbit?.on() ? "专业" : "专业员工", "Specialist"));
  setText(rec.reviewer, L("评审", "Review"));
  setAttr(rec.specialist, "title", d.bot || null);
  setHidden(rec.state, !linear);
  if (linear) setState(rec.state, own, { ask: L("待答复", "Waiting"), bad: L("未成功", "Failed"), off: L("已停止", "Stopped") }[own]);
  setAttr(rec.el, "data-tone", tone);
  const deskKind = !rec.lead.hidden ? "lead" : d.bot ? "pro" : !rec.reviewer.hidden ? "review" : null;
  setAttr(rec.el, "data-kind", deskKind);
  deskArt(rec, d, compact, worker && !folded && !linear);
  setAttr(rec.el, "data-key", d.key);
  // The backend reports a finished task as idle; a desk that just stopped working cheers briefly.
  const settled = s.mood === "idle" && !s.away && !s.held;
  if (rec.mood?.mood === "working" && settled) rec.doneUntil = Date.now() + DONE_FOR;
  if (settled && rec.doneUntil > Date.now())
    s = { ...s, mood: "done" };
  rec.mood = s;
  setAttr(rec.el, "data-mood", s.mood);
  const sel = activeSelection();
  setClass(
    rec.el,
    `desk${compact ? " compact" : ""}${worker ? " worker" : ""}${s.away ? " away" : ""}${sel?.kind === "desk" && sel.key === d.key ? " sel" : ""}`,
  );
  // Only what needs someone stands over a figure, as a small mark, and where they are when they have left their desk, or that
  // they sleep at it; the ring says the rest.
  setSay(rec.say, { ask: "?", bad: "!" }[tone] || (compact ? "" : s.away ? L("去开会了", "In meeting") : s.mood === "sleep" ? "z z" : ""));
  const { name: bare, effort } = deskParts(d);
  setText(rec.model, bare);
  setText(rec.word, effort);
  setHidden(rec.effort, !effort);
  if (rec.arc && !compact) {
    rec.arc.model = d.role ? bare : "";
    rec.arc.effort = effort || "";
    rec.arc.markKind = deskKind || "";
    syncArc(rec.arc);
  }
  OfficeLook.wear(rec.el, { kind: linear || (compact && !rec.slice) ? null : rec.slice ? "arc" : "ring", tone });
  setText(rec.cliText, cliOf(d));
  const isLead = !rec.lead.hidden;
  const shownRole = d.role && isLead && AN.stripRolePrefix ? AN.stripRolePrefix(d.role, ["组长", "Lead"]) : d.role || "";
  setText(rec.role, shownRole);
  setAttr(rec.role, "title", d.role || null);
  setAttr(rec.el, "data-named", d.role ? "" : null);
  setText(
    rec.access,
    d.access === "read" ? L("只读", "Read-only") : d.access === "write" ? L("可写", "Writable") : "",
  );
  setAttr(rec.access, "data-access", d.access || null);
  setHidden(rec.access, d.access !== "read" && d.access !== "write");
  // All else there is to know of them is on the hover card; linear reads it out as well.
  rec.led = led;
  const tags = linear ? [rec.lead, rec.specialist, rec.reviewer, rec.access] : caption ? [rec.specialist, rec.reviewer] : [];
  setAttr(
    rec.el,
    "aria-label",
    [deskName(d), cliOf(d), accountOf(d), d.role, ...tags.filter((n) => !n.hidden).map((n) => n.textContent), s.word, led, L("查看对话", "view conversation")].filter(Boolean).join(L("，", ", ")),
  );
}

// ---------------------------------------------------------------- meeting rooms
function roundText(r) {
  const n = r.round;
  const rounds = (count) => L(`${count} 轮`, `${count} ${count === 1 ? "round" : "rounds"}`);
  if (r.status === "running") {
    if (!n) return pick(GROUP, "running")[0];
    const order = n.order === "serial" ? L("依次回复", "In turn") : L("同时回复", "In parallel");
    return L(`第 ${n.number} 轮 · ${order}`, `Round ${n.number} · ${order}`);
  }
  if (r.status === "review") {
    return n ? L(`第 ${n.number} 轮 · 待审核`, `Round ${n.number} · Review`) : L("待审核", "Review");
  }
  if (r.status === "waiting" || n?.status === "waiting") {
    return n ? L(`第 ${n.number} 轮 · 等待下一轮`, `Round ${n.number} · Waiting for next round`) : L("等待下一轮", "Waiting for next round");
  }
  if (r.status === "failed") {
    return n ? L(`未成功 · ${rounds(n.number)}`, `Failed · ${rounds(n.number)}`) : L("未成功", "Failed");
  }
  if (!n) return L("等待开始", "Waiting to start");
  return L(`已结束 · ${rounds(n.number)}`, `Ended · ${rounds(n.number)}`);
}
// A meeting is a room of its own: everyone's figure sits at one table, what they say over their head, their name and their
// part below it. How the table is built and the room is walled is the theme's (chat.css, office-look.css).
function createRoom(r) {
  const moreText = h("span");
  const rec = {
    id: r.id,
    title: h("span.zone-title"),
    state: h("span.r"),
    count: h("b.room-n"), // answers that wait for the supervisor
    table: h("i.table", { "aria-hidden": "true" }),
    bench: svg("svg", { class: "bench", "aria-hidden": "true" }, ...["top", "front", "edge"].map((part) => svg("path", { class: part }))),
    moreText,
    more: h("button.seat-more", { type: "button", hidden: true }, moreText),
    scene: h("div.mscene"),
    crowdSlots: [],
    crowdAll: null,
    crowdFolded: null,
  };
  rec.el = h("section.zone.room", { role: "button", tabindex: "0" },
    hitArea(), rec.table, h("h2.zone-h", {}, rec.title, h("span.room-at", {}, rec.state, rec.count)), rec.scene);
  const open = (event) => {
    if (event?.target?.closest?.(".seat-more")) {
      event.stopPropagation();
      const restKey = `room:${r.id}`;
      showCorner(state.restOf === restKey ? null : "rest", true, restKey);
      return;
    }
    const seat = event?.target?.closest?.(".seat");
    openScope({ kind: "room", id: r.id, key: seat?.dataset.desk }, seat || rec.el);
  };
  rec.el.addEventListener("click", open);
  rec.el.addEventListener("contextmenu", (e) => Actions.roomMenu(r.id, e));
  rec.el.addEventListener("keydown", (e) => {
    const tag = String(e.target?.tagName || "").toUpperCase();
    if (e.target?.isContentEditable || tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT") return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      open(e);
    }
  });
  return rec;
}
function seatRec(id) {
  let seat = state.seatRecs.get(id);
  if (!seat) {
    seat = {
      say: h("span.say", { "aria-hidden": "true" }),
      plate: h("span.plate.tag"),
      nm: h("span.seat-nm"),
    };
    seat.el = h("div.seat", {}, seat.say, img("l-chair", "chair"), h("span.card", {}, seat.nm, seat.plate));
    state.seatRecs.set(id, seat);
  }
  return seat;
}
// What each does in the round: the figure's own mood, the word over their head, and whether they are still at it.
const SEAT = {
  run: () => ({ mood: "speaking", word: L("作答中", "Replying"), busy: true }),
  done: () => ({ mood: "idle", word: L("已作答", "Replied") }),
  ask: () => ({ mood: "idle", word: L("待审核", "Pending review") }),
  bad: () => ({ mood: "failed", word: L("未成功", "Failed") }),
  wait: () => ({ mood: "idle", word: L("等待发言", "Waiting to speak"), quiet: true }),
  none: () => ({ mood: "idle", word: L("缺席", "Absent"), quiet: true }),
};
function swapFade(scene, meta, arrivingEl) {
  if (!meta || !arrivingEl) return;
  if (meta.pos.left) arrivingEl.style.left = meta.pos.left;
  if (meta.pos.top) arrivingEl.style.top = meta.pos.top;
  for (const [v, val] of meta.pos.vars) if (val) arrivingEl.style.setProperty(v, val);
  if (!meta.ghost || typeof arrivingEl.animate !== "function") return;
  // In flex-laid rooms (Tide), seats have no inline left/top: pin the absolute ghost to the exact leaving slot box
  // so it never joins the flex row or shifts neighboring seats / "+N".
  if (!meta.ghost.style.left && Number.isFinite(meta.pos.offLeft)) meta.ghost.style.left = `${meta.pos.offLeft}px`;
  if (!meta.ghost.style.top && Number.isFinite(meta.pos.offTop)) meta.ghost.style.top = `${meta.pos.offTop}px`;
  scene.append(meta.ghost);
  const out = moves(meta.ghost.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 260, easing: "ease-out", fill: "forwards" }));
  const drop = () => meta.ghost.remove();
  out.finished.then(drop, drop);
  moves(arrivingEl.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 260, easing: "ease-out" }));
}
function updateRoom(rec, r, ctx) {
  const sel = activeSelection(), tone = roomTone(r), over = state.closing.has(r.id);
  const CROWD_AT = (typeof OfficeGears !== "undefined" && OfficeGears.CROWD_AT) || 5;
  const CROWD_SEATS = (typeof OfficeGears !== "undefined" && OfficeGears.CROWD_SEATS) || 3;
  const crowded = r.seats.length >= CROWD_AT;
  setClass(
    rec.el,
    `zone room${over ? " closing" : ""}${sel?.kind === "room" && sel.id === r.id ? " sel" : ""}`,
  );
  setAttr(rec.el, "data-crowd", crowded ? "" : null);
  setText(rec.title, r.title);
  setAttr(rec.title, "title", r.title);
  // Latest room reply timestamps (if present in messages) let idle 5+ meetings show the most recently replied attendees.
  const repliedAt = new Map();
  for (const m of ctx.c?.messages || []) {
    if (m.thread?.kind !== "room" || m.conversation !== r.id || m.kind === "typing") continue;
    const at = AN.at(m.time);
    if (!at) continue;
    if (m.desk) repliedAt.set(m.desk, Math.max(repliedAt.get(m.desk) || 0, at));
    if (m.seat) repliedAt.set(m.seat, Math.max(repliedAt.get(m.seat) || 0, at));
  }
  let answered = 0;
  const seatMeta = r.seats.map((seat) => {
    const d = ctx.desks.get(seat.desk);
    // a seat always names its desk; one missing from the payload is unknown, not absent
    const absent = !d && !seat.desk;
    const act = d && activities(d).find((a) => a.kind === "meeting" && a.room === r.id);
    const own = absent ? "none" : ChatSwarm.seatTone(r, d);
    const asking = crowded && !absent && (Boolean(d?.swarm?.asking) || act?.status === "waiting");
    const seatTone = asking ? "ask" : own;
    if (!asking && own === "done") answered += 1;
    const info = asking
      ? { mood: "idle", word: L("等待答复", "Waiting for reply") }
      : (SEAT[own] || SEAT.done)();
    const name = d ? deskParts(d).name : seat.identity ? handleOf(seat).replace(/^@/, "") : seat.seat;
    const lastAt = Math.max(repliedAt.get(seat.desk) || 0, repliedAt.get(seat.seat) || 0);
    return { seat, d, absent, own, ask: asking, run: !absent && own === "run", done: !absent && own === "done", tone: seatTone, info, name, lastAt };
  });
  const roundNum = r.round?.number || 1;
  const stateLabel = crowded && r.status === "running"
    ? L(`第 ${roundNum} 轮 · 已作答 ${answered}/${r.seats.length}`, `Round ${roundNum} · ${answered}/${r.seats.length} replied`)
    : roundText(r);
  const quietRoom = !liveRoom(r);
  setText(rec.state, stateLabel);
  setText(rec.count, tone === "ask" ? String(r.pending_review) : tone === "bad" ? "!" : "");
  setAttr(rec.el, "data-tone", tone);
  OfficeLook.wear(rec.el, { kind: "room", tone });
  const nodes = [rec.bench], said = [];
  let visible = seatMeta;
  const swaps = [];
  if (crowded) {
    const prevSlots = rec.crowdSlots || [];
    const pick = typeof OfficeGears !== "undefined" && OfficeGears.crowdPick
      ? OfficeGears.crowdPick(seatMeta.map((m) => ({ key: m.seat.seat, ask: m.ask, run: m.run, done: m.done, lastAt: m.lastAt })), prevSlots, CROWD_SEATS)
      : { slots: seatMeta.slice(0, CROWD_SEATS).map((m) => m.seat.seat), hidden: Math.max(0, seatMeta.length - CROWD_SEATS) };
    const byKey = new Map(seatMeta.map((m) => [m.seat.seat, m]));
    visible = pick.slots.map((k) => byKey.get(k)).filter(Boolean);
    if (prevSlots.length === pick.slots.length) {
      pick.slots.forEach((nextKey, i) => {
        if (prevSlots[i] && prevSlots[i] !== nextKey) swaps.push([prevSlots[i], nextKey]);
      });
    }
    rec.crowdSlots = pick.slots;
    rec.crowdAll = seatMeta;
    const shownSet = new Set(pick.slots);
    rec.crowdFolded = seatMeta.filter((m) => !shownSet.has(m.seat.seat));
  } else {
    rec.crowdSlots = [];
    rec.crowdAll = null;
    rec.crowdFolded = null;
    if (state.restOf === `room:${r.id}`) state.restOf = null;
  }
  const leavingMeta = new Map();
  for (const [oldKey] of swaps) {
    const oldEl = state.seatRecs.get(`${r.id}|${oldKey}`)?.el;
    if (!oldEl) continue;
    const pos = {
      left: oldEl.style.left,
      top: oldEl.style.top,
      offLeft: oldEl.offsetLeft,
      offTop: oldEl.offsetTop,
      vars: ["--cx", "--cy", "--tilt", "--near", "--x"].map((v) => [v, oldEl.style.getPropertyValue(v)]),
    };
    let ghost = null;
    if (canAnimate() && oldEl.isConnected && typeof oldEl.cloneNode === "function") {
      ghost = oldEl.cloneNode(true);
      ghost.classList.add("seat-ghost");
      ghost.setAttribute("aria-hidden", "true");
      ghost.removeAttribute("data-desk");
    }
    leavingMeta.set(oldKey, { pos, ghost });
  }
  for (const { seat, d, absent, tone: sTone, info, name } of visible) {
    const s = seatRec(`${r.id}|${seat.seat}`);
    const { mood, word, busy, quiet } = info;
    s.word = word;
    setAttr(s.el, "data-tone", sTone);
    setAttr(s.el, "data-mood", mood);
    setAttr(s.el, "data-key", `${r.id}|${seat.seat}`);
    setAttr(s.el, "data-desk", seat.desk || null);
    setClass(s.el, `seat${absent ? " empty" : ""}`);
    setAttr(s.el, "tabindex", null);
    setAttr(s.el, "role", null);
    setAttr(s.el, "title", null);
    setAttr(s.el, "aria-label", null);
    dress(s, d ? deskChar(d) : "default", s.el, s.plate.parentNode);
    setSay(s.say, quiet || over || quietRoom ? "" : word, !quietRoom && busy);
    // the model's name and their part only; the card on hover has the rest
    setText(s.nm, name);
    setText(s.plate, absent ? word : d?.role || "");
    said.push([d?.role, name, word].filter(Boolean).join(L(" ", " ")));
    nodes.push(s.el);
  }
  if (crowded && rec.crowdFolded?.length > 0) {
    const folded = rec.crowdFolded;
    const allLines = seatMeta.map(({ d, name, info }) => [d?.role || name, info.word].filter(Boolean).join(" · "));
    const alerts = folded.filter((m) => m.ask || m.own === "bad").map(({ d, name, info }) => [d?.role || name, info.word].filter(Boolean).join(" · "));
    const tip = alerts.length
      ? `${L("待处理", "Needs attention")}：${alerts.join("；")}\n${allLines.join("\n")}`
      : allLines.join("\n");
    setText(rec.moreText, `+${folded.length}`);
    setAttr(rec.more, "data-room", r.id);
    setAttr(rec.more, "aria-expanded", String(state.restOf === `room:${r.id}`));
    setAttr(rec.more, "title", tip);
    setAttr(
      rec.more,
      "aria-label",
      L(`其余 ${folded.length} 位参会者，全部 ${seatMeta.length} 人：${allLines.join("；")}`, `${folded.length} more attendees, all ${seatMeta.length}: ${allLines.join("; ")}`),
    );
    setHidden(rec.more, false);
    if (typeof OfficeGears !== "undefined") OfficeGears.moreGear?.(rec.more, typeof OfficeLook?.geared === "function" ? OfficeLook.geared() : false);
    nodes.push(rec.more);
    for (const { d, name, info } of folded) said.push([d?.role, name, info.word].filter(Boolean).join(" "));
  } else {
    setHidden(rec.more, true);
    if (typeof OfficeGears !== "undefined") OfficeGears.moreGear?.(rec.more, false);
  }
  setAttr(
    rec.el,
    "aria-label",
    L(`会议室 ${r.title}，${stateLabel}，${tone === "ask" ? `${r.pending_review} 份回答等待审核，` : ""}${said.join("；")}，会议记录 ${r.board ?? 0} 条，查看会议`,
      `Meeting room ${r.title}, ${stateLabel}, ${tone === "ask" ? `${r.pending_review} answers to review, ` : ""}${said.join("; ")}, ${r.board ?? 0} notes, view meeting`),
  );
  reconcile(rec.scene, nodes);
  for (const [oldKey, newKey] of swaps) {
    const meta = leavingMeta.get(oldKey), arrivingEl = state.seatRecs.get(`${r.id}|${newKey}`)?.el;
    swapFade(rec.scene, meta, arrivingEl);
  }
}
// Participants appear directly at their seats in the room (enterRoom handles room + seat fade-in).
// Only a participant's own desk fades out when going to a meeting and fades back in when it ends.
const ROOM_FADE_MS = 260;
const ROOM_FADE_EASE = "ease-out";
const SEAT_STAGGER_MS = 60;
function attend(animate) {
  const lively = animate && canAnimate();
  for (const [key, rec] of state.deskRecs) {
    const to = rec.mood?.away || null, from = state.away.get(key) ?? null;
    if (to === from) continue;
    if (to) state.away.set(key, to);
    else state.away.delete(key);
    const fig = rec.fig?.isConnected && rec.fig;
    if (!lively || !fig) continue;
    moves(fig.animate([{ opacity: to ? 1 : 0 }, { opacity: to ? 0 : 1 }], { duration: ROOM_FADE_MS, easing: ROOM_FADE_EASE }));
  }
  for (const key of state.away.keys()) if (!state.deskRecs.has(key)) state.away.delete(key);
}
// What one desk's scene would measure if nothing held it back: read off a desk's card (the cap set
// below narrows only the scene inside it, so it never feeds back), or, with none open, worked out
// from the grid the next desk would join (--cols follows the floor's width in CSS).
const DESK_FRAME = 18; // a desk's side padding and border around its scene
const DESK_PAD = 16; // the same padding alone, inside the card's border
const DESK_W = 248; // about a full desk's scene on the canvas, whose scale is the camera's
const DESK_FOOT = 0.708; // where the legs of a desk end in its scene, as a share of its width; the rest under them is empty
const DESK_BOARD = 0.523; // bottom of the wooden tabletop inside .scene (measured from rendered pixels)
function deskSceneWidth() {
  const desk = el.floor?.querySelector?.(".desk:not(.worker)") || el.desks.querySelector(".desk");
  if (el.direct) return DESK_W;
  if (desk?.clientWidth) return desk.clientWidth - DESK_PAD; // none while its team is folded
  const grid = getComputedStyle(el.desks);
  const cols = parseInt(grid.getPropertyValue("--cols"), 10) || 1;
  const gap = parseFloat(grid.columnGap) || 0;
  return (el.desks.clientWidth - gap * (cols - 1)) / cols - DESK_FRAME;
}
// The boss is always this many desks wide, so boss and staff keep one scale on every floor.
const BOSS_SCALE = 1.3;
const MEETINGS_MIN = 225; // the meetings panel's narrowest width beside the boss, as in chat.css
// How wide the boss's scene may grow: its whole row, less the meetings panel when that sits beside
// it. When the boss would have to shrink to keep the panel beside it, the panel moves below instead.
function bossRoom(natural) {
  const row = state.bossRec?.row;
  if (!row?.isConnected) return 0;
  const width = row.clientWidth;
  const gap = parseFloat(getComputedStyle(row).columnGap) || 0;
  const meets = !state.bossRec.meets.hidden;
  const fits = width - gap - MEETINGS_MIN >= natural * BOSS_SCALE;
  row.classList.toggle("stack", meets && !fits);
  const beside = meets && fits && getComputedStyle(row).gridTemplateColumns.trim().split(/\s+/).length > 1;
  return width - (beside ? gap + MEETINGS_MIN : 0);
}
// The boss's scene is BOSS_SCALE desks; on a floor too narrow for that the desks give way instead.
function layoutRooms() {
  if (linearOffice()) return true;
  const natural = deskSceneWidth();
  const room = bossRoom(natural);
  const deskWidth = natural > 0 && room > 0 ? Math.min(natural, room / BOSS_SCALE) : natural;
  const cap = deskWidth > 0 && deskWidth < natural ? `${Math.floor(deskWidth)}px` : "";
  if ((state.deskCap ?? "") !== cap) {
    state.deskCap = cap;
    el.desks.style.setProperty("--desk-scene", cap);
  }
  const bossWidth = deskWidth > 0 && !Orbit?.on() ? `${Math.round(deskWidth * BOSS_SCALE)}px` : ""; // on the canvas the ring sets it
  if (state.bossRec && state.bossRec.scene.style.width !== bossWidth)
    state.bossRec.scene.style.width = bossWidth;
  return true;
}
// Layout reads sizes, so it runs when the number of desks or seats changes (the floor's own width
// is watched below), not on every poll.
let laidOutFor = "";
function layoutIfChanged(key) {
  if (key === laidOutFor) return;
  laidOutFor = layoutRooms() ? key : "";
}
// A desk holds its done frame for a while without any new data, and needs one more pass once it ends.
const timeDriven = () => [...state.deskRecs.values()].some((rec) => rec.doneUntil > (state.drawnAt || 0));
// Scene sizes depend on the floor's width. Their height changes must not feed back into
// this observer, and writes belong outside resize delivery to avoid a ResizeObserver loop.
let observedFloorWidth = null;
new ResizeObserver(([entry]) => {
  const width = entry.contentRect.width;
  if (width <= 0 || width === observedFloorWidth) return;
  observedFloorWidth = width;
  requestAnimationFrame(layoutRooms);
}).observe(el.floor);

// ---------------------------------------------------------------- the office, patched in place
const blurred = () => document.documentElement.classList.contains("blurred");
const canAnimate = () =>
  !linearOffice() && !reduceMotion.matches &&
  !AN.isHidden() &&
  !blurred() &&
  typeof globalThis.Element?.prototype?.animate === "function";
// A flight already under way stands still with the window's pause and goes on from there.
const moving = new Set();
function moves(run) {
  moving.add(run);
  const done = () => moving.delete(run);
  run.finished.then(done, done);
  return run;
}
window.addEventListener("agentnave:pause", () => {
  const still = blurred();
  if (still && typeof state !== "undefined") state.resumeQuiet = true;
  for (const run of moving) still ? run.pause?.() : run.play?.();
});
if (typeof AN !== "undefined" && typeof AN.onVisibility === "function") {
  AN.onVisibility(() => {
    if (AN.isHidden?.() && typeof state !== "undefined") state.resumeQuiet = true;
  });
} else if (typeof document !== "undefined") {
  document.addEventListener?.("visibilitychange", () => {
    if (typeof AN !== "undefined" && AN.isHidden?.() && typeof state !== "undefined") state.resumeQuiet = true;
  });
}
window.addEventListener("agentnave:office-shown", () => {
  if (typeof state !== "undefined") state.resumeQuiet = true;
});

function renderOffice(c, ctx, n, newGroup) {
  state.officeShift = 0; // how far linear scrolled to keep a row in its place
  const changed = state.officeLayout !== linearOffice() && state.officeLayout != null;
  state.officeLayout = linearOffice();
  if (newGroup || changed) {
    for (const map of [
      state.deskRecs,
      state.roomRecs,
      state.seatRecs,
      state.away,
      state.closing,
    ])
      map.clear();
    if (newGroup) state.known.clear();
    state.bossRec = null;
    state.optimizedEl = state.meetsRec = null;
    state.meetsOpen = false;
    state.restOf = null;
    el.desks.replaceChildren();
    el.rooms.replaceChildren();
    el.office.scrollTop = 0;
    laidOutFor = "";
    Orbit?.reset();
  }
  if (!state.bossRec) state.bossRec = createBoss();
  updateBoss(state.bossRec, c, n);

  const hiddenNow = AN.isHidden() || blurred() || Boolean(el.app?.inert);
  if (hiddenNow) state.resumeQuiet = true;
  const quiet = Boolean(state.resumeQuiet);
  // rooms first: desks need to know which rooms are drawn in full
  for (const id of state.roomRecs.keys())
    if (!ctx.rooms.has(id)) state.roomRecs.delete(id);
  const live = new Set();
  // Rooms selected by the backend's slot limit sit on the floor (including ended ones);
  // a room displaced out of the limit fades out before removal.
  const now = Date.now();
  for (const r of c.rooms) {
    const rec = state.roomRecs.get(r.id);
    if (fullRoom(r)) {
      state.closing.delete(r.id);
      reopenFold(rec);
    } else if (!state.closing.has(r.id) && rec?.el.isConnected && !newGroup && !quiet && canAnimate()) {
      state.closing.set(r.id, now + LEAVE_MS);
      rec.fold = foldRoom(rec.el);
      setTimeout(() => state.chat && renderAll(state.chat), LEAVE_MS + 50);
    }
  }
  for (const [id, until] of state.closing)
    if (until <= now || !ctx.rooms.has(id)) state.closing.delete(id);
  const rooms = linearOffice() ? [] : c.rooms.filter((r) => fullRoom(r) || state.closing.has(r.id));
  const roomNodes = rooms.map((r) => {
    let rec = state.roomRecs.get(r.id);
    if (!rec) state.roomRecs.set(r.id, (rec = createRoom(r)));
    updateRoom(rec, r, ctx);
    for (const s of r.seats) live.add(`${r.id}|${s.seat}`);
    return rec.el;
  });
  for (const id of state.seatRecs.keys())
    if (!live.has(id)) state.seatRecs.delete(id);
  const still = Boolean(Orbit?.on()); // the canvas places everyone itself
  const removedRoom = !newGroup && (el.rooms.children?.length || 0) > roomNodes.length;
  if (removedRoom && globalThis.ANMotion?.flipY) {
    globalThis.ANMotion.flipY([...roomNodes, el.desksZone], () => reconcile(el.rooms, roomNodes, still));
  } else {
    reconcile(el.rooms, roomNodes, still);
  }

  ctx.teams = typeof ChatSwarm !== "undefined" ? ChatSwarm.teams(ctx) : null;
  const onFloor = d => ctx.drawn.has(ctx.teams?.get(d.key)?.lead.key || d.key);
  const floor = (ctx.floor = [...ctx.desks.values()].filter(onFloor)); // the hive shows the same people
  for (const key of state.deskRecs.keys())
    if (!ctx.desks.has(key) || !onFloor(ctx.desks.get(key))) state.deskRecs.delete(key);
  let deskNodes = floor.map((d) => {
    let rec = state.deskRecs.get(d.key);
    if (!rec) state.deskRecs.set(d.key, (rec = createDesk(d)));
    updateDesk(rec, d, ctx);
    return rec.el;
  });
  // A desk that joins or leaves a team is moved in the page, which would drop its focus.
  const focused = globalThis.document?.activeElement;
  if (ctx.teams?.size) {
    const sel = activeSelection();
    deskNodes = ChatSwarm.arrange({ desks: floor }, ctx, sel?.kind === "desk" ? sel.key : null);
  }
  renderSides(state.bossRec, c, ctx);
  if (el.desksZone) setHidden(el.desksZone, false);
  if (el.direct) {
    const loose = floor.filter(d => !ctx.teams?.has(d.key));
    const ordinary = new Set(loose.map(d => state.deskRecs.get(d.key).el));
    deskNodes = deskNodes.filter(node => !ordinary.has(node));
    const solo = loose.filter(d => !d.room || !ctx.rooms.has(d.room));
    setHidden(el.direct, !solo.length);
    if (el.directCount) setText(el.directCount, String(solo.length));
    reconcile(el.direct.querySelector(".pod-grid"), solo.map(d => state.deskRecs.get(d.key).el), still);
    el.floor.classList.toggle("has-teams", floor.some(d => ctx.teams?.has(d.key)));
  }
  if (!deskNodes.length && !c.desks.length)
    deskNodes.push((state.emptyEl ||= h("div.zone-empty")));
  if (state.emptyEl) setText(state.emptyEl, L("主管派活后，工位出现在这里", "Desks appear here once the supervisor dispatches work"));
  // In orbit they wait behind a button in the corner, off the canvas; linear lists them under its tree.
  const corner = [];
  if (c.optimized?.count) {
    const rest = [...ctx.desks.values()].filter(d => !onFloor(d));
    const count = c.optimized.count + c.desks.length - floor.length;
    if (count) (el.corner && Orbit?.on() ? corner : deskNodes).push(optimizedNode({ count, desks: rest }, ctx));
  }
  if (c.rooms.length && Orbit?.on()) corner.push(meetingsNode(c, ctx));
  const rest = Orbit?.on() && restNode(ctx);
  if (rest) corner.push(rest);
  if (el.corner) reconcile(el.corner, corner);
  reconcile(el.desks, deskNodes, still);
  if (focused && focused !== document.body && document.activeElement === document.body && (el.desks.contains(focused) || el.direct?.contains(focused))) focused.focus({ preventScroll: true });
  setText(el.deskCount, String(floor.filter(d => ctx.teams?.get(d.key)?.lead === d).length));
  layoutIfChanged(JSON.stringify([
    c.desks.length,
    c.rooms.length,
    !state.bossRec.meets.hidden,
    rooms.map((r) => [r.id, state.roomRecs.get(r.id)?.crowdSlots || r.seats.length]),
  ]));
  if (el.wires) drawWires(quiet);
  attend(state.ready && !newGroup && !changed && !quiet);
  if (!hiddenNow) state.resumeQuiet = false;
}

// Curves and times come from the shared motion tokens (theme.css), with the same values as fallback.
const motionEaseOut = () => globalThis.ANMotion?.EASE_OUT ?? "cubic-bezier(0.23, 1, 0.32, 1)";
// An ended room fades out on the compositor before removal.
function foldRoom(node) {
  void node.offsetHeight;
  return node.animate(
    [
      { transform: "translate3d(0, 0, 0) scale(1)", opacity: 1 },
      { transform: "translate3d(0, -10px, 0) scale(0.97)", opacity: 0 },
    ],
    { duration: FOLD_MS, delay: HOLD_MS, easing: motionEaseOut(), fill: "forwards" },
  );
}

// A room that is fading out and is needed again comes back from the point it had reached, not from a flash of full opacity.
function reopenFold(rec) {
  const fold = rec?.fold;
  if (!fold) return;
  rec.fold = null;
  const node = rec.el;
  if (fold.playState !== "running" || (fold.currentTime ?? 0) <= HOLD_MS || !node.isConnected) return fold.cancel();
  const now = getComputedStyle(node);
  const from = { transform: now.transform, opacity: now.opacity };
  fold.cancel();
  node.animate([from, { transform: "translate3d(0, 0, 0) scale(1)", opacity: 1 }], { duration: Math.round(FOLD_MS / 2), easing: motionEaseOut() });
}

// Only create the folded roster on demand. Keep the same view until a member changes.
function optimizedNode(opt, ctx) {
  const listed = opt.desks || [];
  // Closed it shows a number only; the canvas has no times in its list.
  const key = JSON.stringify([document.documentElement.lang, state.optimizedOpen, opt.count, ART.version(),
    state.optimizedOpen && listed.map(d => [d.key, handleOf(d), d.account, d.status, Orbit?.on() ? 0 : d.last_active, d.swarm, d.bot, d.access, d.role, d.provider, d.art_model || d.model])]);
  let node = state.optimizedEl;
  if (node && node.dataset.key === key) {
    const sel = activeSelection();
    for (const row of node.querySelectorAll(".desk"))
      row.classList.toggle("sel", sel?.kind === "desk" && row.dataset.key === sel.key);
    return node;
  }
  const toggle = h(
    "button.optimized-h",
    { type: "button", "aria-expanded": String(Boolean(state.optimizedOpen)) },
    L("已优化", "Optimized"),
    h("b", {}, L(`${opt.count} 人`, `${opt.count}`)),
    h("span.r", {}, state.optimizedOpen ? L("收起", "Collapse") : L("展开", "Expand")),
  );
  toggle.addEventListener("click", (e) => {
    e.stopPropagation();
    showCorner(state.optimizedOpen ? null : "optimized");
  });
  const rows = [];
  if (state.optimizedOpen) {
    rows.push(...ChatSwarm.foldedGroups(listed, ctx));
    if (opt.count > listed.length)
      rows.push(h("div.td-more", {}, L(`另有 ${opt.count - listed.length} 个更早的工位未列出`, `${opt.count - listed.length} earlier desks omitted`)));
  }
  const scrolled = node?.querySelector(".optimized-rows")?.scrollTop;
  node = h(
    "div.optimized",
    { "aria-label": L(`已优化的工位，${opt.count} 人`, `Optimized desks, ${opt.count}`) },
    toggle,
    rows.length ? h("div.optimized-rows", {}, rows) : null,
  );
  node.dataset.key = key;
  state.optimizedEl = node;
  if (scrolled) requestAnimationFrame(() => { const list = node.querySelector(".optimized-rows"); if (list) list.scrollTop = scrolled; });
  return node;
}
// One list at a time is open over the canvas: "optimized", "meets", the "rest" of a team (`lead`) or none. The buttons are
// made anew with their lists, so the focus is handed on.
function showCorner(which, focus = true, lead = null) {
  const node = which || (state.restOf ? "rest" : state.meetsOpen ? "meets" : "optimized"), button = restTarget(lead || state.restOf)?.button;
  state.restOf = which === "rest" ? lead : null;
  state.optimizedOpen = which === "optimized";
  state.meetsOpen = which === "meets";
  if (state.chat) renderAll(state.chat);
  if (focus && node === "rest") (which ? el.corner.querySelector(".rest .td-row") : button)?.focus({ preventScroll: true });
  else if (focus) (node === "meets" ? state.meetsRec?.el : state.optimizedEl)?.querySelector(".optimized-h").focus({ preventScroll: true });
}

// One geometry for the dotted reporting lines and for the envelopes on them.
// Routes turn in the gutters between cards and terminate at their borders.
function wirePath(a, b, base) {
  const rect = r => ({
    x: r.left - base.left, y: r.top - base.top,
    right: r.left - base.left + r.width, bottom: r.top - base.top + r.height,
    mid: r.left - base.left + r.width / 2,
  });
  const p = rect(a), q = rect(b);
  if (q.y < p.bottom && q.bottom > p.y) {
    const y = (Math.max(p.y, q.y) + Math.min(p.bottom, q.bottom)) / 2;
    return `M${q.mid < p.mid ? p.x : p.right} ${y} H${q.mid < p.mid ? q.right : q.x}`;
  }
  if (Math.abs(q.mid - p.mid) < 2 && q.y - p.bottom < 48)
    return `M${p.mid} ${p.bottom} V${q.y}`;
  const side = q.mid > p.mid + 2;
  const rail = side ? p.right + 15 : p.x - 15;
  const y = (q.y + q.bottom) / 2;
  if (q.x < rail && rail < q.right)
    return `M${p.mid} ${p.bottom} v14 H${rail} V${q.y - 16} H${q.mid} V${q.y}`;
  return `M${p.mid} ${p.bottom} v14 H${rail} V${y} H${q.mid < rail ? q.right : q.x}`;
}
const routes = new Map();
function drawWires(quiet = false) {
  if (Orbit?.on()) return Orbit.place(quiet);
  routes.clear();
}

function fly(kind, from, to, delay) {
  if (!from?.isConnected || !to?.isConnected) return;
  const backwards = routes.get(from)?.from === to;
  const route = routes.get(backwards ? from : to);
  const path = route?.d || wirePath(from.getBoundingClientRect(), to.getBoundingClientRect(), el.fx.getBoundingClientRect());
  const token = h(`span.token.token-${kind}`, {}, h("i"));
  token.style.offsetPath = `path("${path}")`;
  el.fx.append(token);
  const run = moves(token.animate([
    { offsetDistance: "0%", opacity: 0 },
    { opacity: 1, offset: .1 },
    { opacity: 1, offset: .9 },
    { offsetDistance: "100%", opacity: 0 },
  ], { duration: 1050, delay, direction: backwards ? "reverse" : "normal", fill: "backwards" }));
  run.onfinish = run.oncancel = () => token.remove();
}
// New messages since the previous poll tell what moved. Typing bubbles are in-place updates, not events.
function ingest(c, ctx, newGroup) {
  const fresh = [];
  for (const m of c.messages) {
    if (state.known.has(m.id)) continue;
    state.known.add(m.id);
    if (m.kind !== "typing") fresh.push(m);
  }
  if (newGroup || !state.ready || !fresh.length) return;
  const spoken = fresh.map((m) => plain(eventText(m, ctx).fullText || eventText(m, ctx).text));
  if (spoken.length) $("announce").textContent = spoken.join("；");
  if (fresh.length > MAX_FLIGHTS || !canAnimate()) return;
  const carry = OfficeLook.geared() ? Orbit.carry : fly;
  fresh.forEach((m, i) => {
    if (isReport(m)) return; // each member's own result has come back already
    let dest;
    if (m.thread?.kind === "room") dest = state.roomRecs.get(m.conversation)?.el;
    else {
      const desk = state.deskRecs.get(m.desk)?.el;
      const pod = desk?.closest(".pod");
      dest = pod && !ctx.channels.owner.get(m.id) ? pod : desk;
    }
    const route = routes.get(dest);
    if (!route) return;
    const outgoing = isSender(m);
    const kind = m.kind === "approval" ? "ask" : m.status === "failed" ? "failed"
      : m.kind === "steer" || m.kind === "forward" ? "forward" : outgoing ? "dispatch" : "return";
    carry(kind, outgoing ? route.from : dest, outgoing ? dest : route.from, i * 160);
  });
}

// ---------------------------------------------------------------- orbit: the floor plan
// Orbit is an open floor: #office is the stage and #floor the world under its camera. The supervisor's ring has its
// middle at 0,0; everyone who answers to them stands around like the hours on a clock, the latest at twelve
// (ChatSwarm.clock and ring), each in a ring of their own, and a lead's members fan out behind it (ChatSwarm.fan) or, in a theme with gears, stand
// around it as wheels in its mesh (OfficeGears.team).
const RING = { boss: 232, halo: 22, case: 44, lead: 144, face: 74, inset: 7 }; // px in the world: radii, the halo around the supervisor's or the case of their clock, a member's face and how far it stands in from the middle of its piece
const GAP = {
  blocks: 26, boss: 58, wheels: { blocks: 19, boss: 44 },
  tight: { blocks: 26, boss: 58, wheels: { blocks: 19, boss: 36 } },
  rest: 34, line: 10,
}; // wheels: their teeth have air between them already; line: the same air at either end of every line
const FIT = 1.35; // the overview never shows the floor larger than this
const HAIR = 0.028; // the open strip over a figure in its scene, as a share of the scene's width; horns and sparks reach that high
// What stands in a ring of radius R at text size u, from the top: some air, the figure at its desk
// and `lines` of text that end at `end` of its height, where the ring is still wide enough for them. The scene is as large
// as they leave room for, up to `most` of the ring's width; what is left over is shared above and below it. The text begins
// `off` of that width below the desk.
// Largest scene whose desk bounding box (half-width 0.47*s, bottom at least + (DESK_FOOT - HAIR)*s) stays inside radius rSafe.
function deskFit(R, least, rSafe) {
  const a = 0.47 * 0.47 + (DESK_FOOT - HAIR) * (DESK_FOOT - HAIR);
  const dy = least - R, b = 2 * (DESK_FOOT - HAIR) * dy, c = dy * dy - rSafe * rSafe;
  const disc = b * b - 4 * a * c;
  return disc > 0 ? (-b + Math.sqrt(disc)) / (2 * a) : 0;
}
function inRing(R, u, { lines, linesMaxU = 99, most, end, off = 0.012, arc = false, arcTop = 10, arcGap = 3, arcSlope = 15, arcMaxU = 3.35, minLine2 = 0, rim = 0, rimPad1 = 0, rimPad = 0, fitNames = false, liftMax = 0, bias = 0.35, rows, free }) {
  const wide = 2 * R, rSafe = R - 5.2;
  const arcU = Math.min(u, arcMaxU);
  const least = arc ? Math.max(0.082 * wide, arcTop + arcSlope * arcU + arcGap) : 0.082 * wide;
  const room = end * wide - least - lines * Math.min(u, linesMaxU);
  const fitCircle = deskFit(R, least, rSafe);
  const baseScene = Math.min(most * wide, room / (DESK_FOOT - HAIR), fitCircle || Infinity);
  const legHalf = 0.47 * baseScene;
  const maxDeskBot = R + Math.sqrt(Math.max(0, rSafe * rSafe - legHalf * legHalf));
  const maxTopHair = maxDeskBot - (DESK_FOOT - HAIR) * baseScene;
  const baseTopHair = Math.min(least + bias * Math.max(0, room - (DESK_FOOT - HAIR) * baseScene), Math.max(least, maxTopHair));
  let scene = baseScene;
  let top = baseTopHair - HAIR * scene;
  let rowh = rows ? rows[0] : 14.2;
  // Shrink the safe inner radius by rimPad*u so rendered line corners keep >= 2px screen clearance (incl. AA) to the tightest inner rim.
  const safeR1 = Math.min(free || Infinity, rim && (rimPad1 || rimPad) ? rim - (rimPad1 || rimPad) * u : Infinity);
  const safeR2 = Math.min(free || Infinity, rim && rimPad ? rim - rimPad * u : Infinity);
  const boundR1 = Number.isFinite(safeR1) ? safeR1 : 0;
  const boundR2 = Number.isFinite(safeR2) ? safeR2 : 0;
  let name = top + DESK_FOOT * scene + off * wide;
  let name2 = name;
  if (fitNames && rows && boundR1 && boundR2) {
    // Continuous concession order for <= 8 CJK-width names (5+3 split) across all u:
    // (a) overlap shoes/desk legs down to DESK_BOARD (including whole-word 2nd line like "修复 / Provider" when room allows),
    // (b) tighten line-height continuously to at most 1.05x (13.65),
    // (c) lift figure+desk slightly toward liftFloor keeping arc-to-hair >= 3px, (d) shrink figure+desk continuously up to 12%.
    const need1 = 5 * 13 * 1.001 * u + 0.8;
    const need2 = Math.max(minLine2 * u, 3 * 13 * 1.001 * u + 0.8);
    const maxY1 = Math.sqrt(Math.max(0, boundR1 * boundR1 - (need1 / 2) ** 2));
    const maxY2 = Math.sqrt(Math.max(0, boundR2 * boundR2 - (need2 / 2) ** 2));
    const reqFor = (lh) => Math.min(R + maxY1 - (lh - 2) * u, R + maxY2 - (2 * lh - 2) * u);
    const boardOf = (t, s) => t + DESK_BOARD * s;
    const minLH = 13.65; // 1.05 * 13px floor
    // Bound Step c upward lift by arc-to-horn clearance: keep lift <= 1.21 when figure is near full size (u<=3.35) so
    // lead GPT horns stay >= 3.1px clear of the top arc, then smoothly open toward liftMax as Step d shrinks the figure (u=3.35..3.50).
    const liftCap = liftMax * Math.min(1, 0.55 + 0.45 * Math.max(0, (u - 3.35) / 0.15));
    const liftFloor = least - liftCap;
    const wideY2 = Math.sqrt(Math.max(0, boundR2 * boundR2 - (62 * u / 2) ** 2));
    const reqWide = R + wideY2 - (2 * rowh - 2) * u;
    let reqName2 = reqFor(rowh);
    if (reqName2 >= boardOf(top, scene)) {
      // Pure Step a: when room above DESK_BOARD permits, also open line 2 to 62*u for whole-word mixed CN/EN names.
      reqName2 = Math.max(boardOf(top, scene), Math.min(reqName2, reqWide));
    } else {
      const reqMin = reqFor(minLH);
      if (reqMin >= boardOf(top, scene)) {
        let lo = minLH, hi = rowh;
        for (let i = 0; i < 14; i++) {
          const mid = (lo + hi) / 2;
          if (reqFor(mid) >= boardOf(top, scene)) lo = mid;
          else hi = mid;
        }
        rowh = lo;
        reqName2 = reqFor(rowh);
      } else {
        rowh = minLH;
        reqName2 = reqMin;
        const minTop = liftFloor - HAIR * scene;
        if (reqName2 >= boardOf(minTop, scene)) {
          top = reqName2 - DESK_BOARD * scene;
        } else {
          const needScene = (reqName2 - liftFloor) / (DESK_BOARD - HAIR);
          scene = Math.max(0.88 * baseScene, Math.min(baseScene, needScene));
          top = liftFloor - HAIR * scene;
        }
      }
    }
    const boardBot = boardOf(top, scene);
    const nameNat = top + DESK_FOOT * scene + off * wide;
    const maxY1s = Math.sqrt(Math.max(0, boundR2 * boundR2 - ((4 * 13 * 1.001 * u + 1.0) / 2) ** 2));
    name = Math.max(boardBot, Math.min(nameNat, R + maxY1s - (rowh - 2) * u));
    name2 = Math.max(boardBot, Math.min(name, reqName2));
  } else if (minLine2 && rows && boundR2) {
    const spanU = rows.reduce((a, b) => a + b) - 2;
    const needHalf = (minLine2 * u) / 2;
    const maxY2 = Math.sqrt(Math.max(0, boundR2 * boundR2 - needHalf * needHalf));
    name = name2 = Math.min(name, R + maxY2 - spanU * u);
  }
  const foot = DESK_FOOT * scene;
  const effRows = fitNames && rows ? [rowh, rowh] : rows;
  const chords = effRows && boundR2
    ? Object.fromEntries(effRows.map((_, i) => {
        const y = name2 - R + (effRows.slice(0, i + 1).reduce((a, b) => a + b) - 2) * u;
        const r = i === 0 && boundR1 ? boundR1 : boundR2;
        return [`line${i + 1}`, 2 * Math.sqrt(Math.max(0, r * r - y * y))];
      }))
    : {};
  const line1s = effRows && boundR2
    ? 2 * Math.sqrt(Math.max(0, boundR2 * boundR2 - (name - R + (effRows[0] - 2) * u) ** 2))
    : 0;
  return {
    scene, top, foot, name, name2, line1s, rowh, ...chords,
    say: Math.max(0.018 * wide, top + HAIR * scene - 20 * u),
  };
}
const TEXTS = {
  lead: { lines: 24.0, most: 0.92, end: 0.946, off: -0.042, rows: [14.2, 14.2], free: 129.8, rim: 135.6, rimPad1: 1.92, rimPad: 2.08, minLine2: 45, fitNames: true, arc: true, arcTop: 5.5, arcGap: 6.2, arcSlope: 17.8, bias: 0.25 },
  boss: { lines: 34.5, most: 0.94, end: 0.955, off: -0.008, rows: [20, 16], free: 221, arc: true, arcTop: 14, arcGap: 12.0, arcSlope: 15.0, bias: 0.22 },
};
const COMPACT_TEXTS = {
  lead: { lines: 19.3, linesMaxU: 2.85, most: 0.92, end: 0.945, off: -0.036, rows: [14.2, 14.2], rim: 135.6, rimPad1: 1.92, rimPad: 2.08, fitNames: true, liftMax: 2.2, arc: true, arcTop: 7.5, arcGap: 9.2, arcSlope: 16.0, arcMaxU: 3.15, bias: 0.22 },
  boss: { lines: 27.5, most: 0.94, end: 0.946, off: -0.036, rows: [18, 13], free: 221, minLine2: 71, arc: true, arcTop: 12, arcGap: 8.5, arcSlope: 14.0, arcMaxU: 3.35, bias: 0.22 },
};
// Inside a wheel, or the dial, model+effort live on the upper inner arc (including in compact mode, where each disc
// independently drops fast/effort/model if its own arc is too short); below the desk stands only the name (and boss status).
const PLATES = {
  lead: { lines: 24.0, most: 0.92, end: 0.946, off: -0.052, rows: [14.2, 14.2], free: 127.0, rim: 134.4, rimPad1: 1.88, rimPad: 2.02, minLine2: 45, fitNames: true, arc: true, arcTop: 5.2, arcGap: 5.5, arcSlope: 17.8, bias: 0.25 },
  boss: { lines: 34.5, most: 0.94, end: 0.955, off: -0.014, rows: [20, 16], free: 221, arc: true, arcTop: 14, arcGap: 12.0, arcSlope: 15.0, bias: 0.22 },
};
const COMPACT_PLATES = {
  lead: { lines: 19.3, linesMaxU: 2.85, most: 0.92, end: 0.945, off: -0.042, rows: [14.2, 14.2], rim: 134.4, rimPad1: 1.88, rimPad: 2.02, fitNames: true, liftMax: 2.2, arc: true, arcTop: 7.5, arcGap: 8.5, arcSlope: 16.0, arcMaxU: 3.15, bias: 0.22 },
  boss: { lines: 27.5, most: 0.94, end: 0.946, off: -0.040, rows: [18, 13], free: 221, minLine2: 71, arc: true, arcTop: 12, arcGap: 8.5, arcSlope: 14.0, arcMaxU: 3.35, bias: 0.22 },
};
function inPlate(R, u, plate) {
  return inRing(R, u, plate);
}

// ---- springs. What moves on the canvas moves like a weight on a damped spring: the camera, whose whole way is known
// when it sets off, and the blocks, which push and pull one another and are worked out frame by frame.
const CAMERA = { pull: 160, drag: 21.7, time: 0.68 };
const HANG = { pull: 170, drag: 18, push: 85, tie: 20, line: 60, near: 34, mass: 5 }; // tie: to the neighbours; line: to the supervisor, who weighs `mass`
// A spring let go `a` from its rest with speed `v`: where it is after t seconds, and how fast.
function swing(a, v, t, { pull, drag }) {
  const z = drag / 2, w = Math.sqrt(pull - z * z), b = (v + z * a) / w, e = Math.exp(-z * t), c = Math.cos(w * t), s = Math.sin(w * t);
  return [e * (a * c + b * s), e * ((b * w - z * a) * c - (a * w + z * b) * s)];
}
// One step of dt seconds for blocks hanging side by side at their places { x, y, reach }, each off by { dx, dy } with a
// speed { vx, vy }. Neighbours draw each other along a little, and so does the line between each and the supervisor, the
// one with a `mass`; two that come too near push each other away. One that is `held` goes where the hand puts it. At
// their places nothing pulls, so there they rest. Says whether any still moves.
function sway(bodies, dt) {
  const ring = bodies.filter((b) => !b.mass), core = bodies.filter((b) => b.mass), all = [...ring, ...core], n = ring.length;
  let busy = false;
  const force = all.map((a) => [-HANG.pull * a.dx - HANG.drag * a.vx, -HANG.pull * a.dy - HANG.drag * a.vy]);
  for (let i = 0; i < all.length; i++) for (let j = i + 1; j < all.length; j++) {
    const a = all[i], b = all[j], x = a.x - b.x, y = a.y - b.y, X = x + a.dx - b.dx, Y = y + a.dy - b.dy, now = Math.hypot(X, Y) || 1;
    const tie = j >= n ? HANG.line : j - i === 1 || (i === 0 && j === n - 1) ? HANG.tie : 0;
    const push = (HANG.push * Math.max(0, Math.min(Math.hypot(x, y), a.reach + b.reach + HANG.near) - now)) / now;
    const fx = tie * (b.dx - a.dx) + push * X, fy = tie * (b.dy - a.dy) + push * Y, ma = a.mass || 1, mb = b.mass || 1;
    force[i][0] += fx / ma; force[i][1] += fy / ma;
    force[j][0] -= fx / mb; force[j][1] -= fy / mb;
  }
  all.forEach((a, i) => {
    if (a.held) return;
    const [fx, fy] = force[i];
    a.vx += fx * dt; a.vy += fy * dt;
    a.dx += a.vx * dt; a.dy += a.vy * dt;
    if (Math.hypot(a.vx, a.vy) > 2 || Math.hypot(fx, fy) > 20) busy = true;
  });
  return busy;
}

// ---------------------------------------------------------------- orbit: the camera
const Orbit = (() => {
  const stage = el.office, world = el.floor;
  if (!el.wires || !stage?.addEventListener) return null;
  const ZOOM = { min: 0.45, max: 2.4, focus: 1.6 };
  const PAD = { x: 22, top: 12, bottom: 54 }; // the overview leaves the camera buttons' strip free
  const FOCUS_PAD = 36;
  const EDGE = 120; // this much of the floor always stays in view
  const DRAG = 5;
  // The further out the overview's camera has to be, the larger the text is set in the world (--u), so that it reads
  // on the stage. While zooming in, --tu smoothly clamps the screen font size in lockstep with the camera scale so
  // zoomed-in names never overshoot 20px or jump mid-flight.
  const TEXT = [1, 1.1, 1.2, 1.3, 1.45, 1.6, 1.75, 1.9, 2.05, 2.2, 2.35], U_COMPACT_MAX = 3.5, READ = 1.01, MAX_READ = 1.30;
  const clamp = (value, low, high) => Math.min(Math.max(value, low), high);
  let cam = { x: 0, y: 0, k: 1 };
  let shown = ""; // the transform as written: read back, a browser spells it its own way
  let view = null; // null: the whole floor; { scope }: a team, a desk or a meeting; { free }: where the reader left it
  let detail = null; // the scope whose block shows its members by name; everywhere else they are faces only
  let text = 0, textUnit = 0, lastScaleK = 0, lastScaleTu = 0, lastArcTu = 0, lastArcK = 0;
  const sayUnit = (safeK, tu) => {
    const raw = Math.max(0.55, 1 / safeK);
    return OfficeLook.geared() ? raw : Math.min(raw, tu);
  };
  const arcUnit = (safeK) => Math.min(4.2, Math.max(0.55, 1.01 / safeK));
  function syncTextScale(k = cam.k, force = false) {
    const base = text || TEXT[0], safeK = Math.max(0.1, k || 1);
    const tu = Math.min(base, MAX_READ / safeK);
    const su = sayUnit(safeK, tu);
    const au = arcUnit(safeK);
    textUnit = tu;
    if (!force && Math.abs(safeK - lastScaleK) < 0.002 && Math.abs(tu - lastScaleTu) < 0.002) return;
    lastScaleK = safeK;
    lastScaleTu = tu;
    world.style.setProperty("--k", safeK.toFixed(4));
    world.style.setProperty("--tu", `${tu.toFixed(3)}px`);
    world.style.setProperty("--su", `${su.toFixed(3)}px`);
    world.style.setProperty("--au", `${au.toFixed(3)}px`);
    world.toggleAttribute("data-hide-arc", safeK * au * 12 < 11.5);
    if (force || Math.abs(au - lastArcTu) > 0.03 || Math.abs(safeK - lastArcK) > 0.01) {
      lastArcTu = au;
      lastArcK = safeK;
      if (state.bossRec?.arc) syncArc(state.bossRec.arc, au, safeK);
      for (const rec of state.deskRecs.values()) if (rec.arc && rec.arc.node.isConnected) syncArc(rec.arc, au, safeK);
    }
    // 1-4 seat bubbles hold exact 12px on screen in Clockwork (--su = 1/k): drop trailing dots early enough to keep
    // >= 4px screen gap even with +8% wider Windows CJK fonts, and hide cleanly if bare 12px labels would come too close.
    const geared = OfficeLook.geared();
    const pitch = OfficeGears.TABLE.seat * 0.94;
    const tightSay = geared && su * 64 > pitch;
    const hideSay = geared && su * 45 > pitch;
    for (const room of el.rooms.children) {
      setAttr(room, "data-tight-say", tightSay && !hideSay ? "" : null);
      setAttr(room, "data-hide-say", hideSay ? "" : null);
    }
  }
  let solved = {}; // the last arrangement worked out, and what for
  let flight = null; // the camera's move under way: { run, from, speed, to }
  let gliding = 0, owed = false; // the timer of that move, and whether a layout waits for its end
  let oval = null; // the shape of the ring the blocks stand on, kept unless another shows them a good deal larger
  let bounds = null;
  let drawn = false;
  let order = []; // the blocks as they stood last, from twelve on
  const placed = new Map(); // node -> its place
  const on = () => world.dataset.layout === "orbit";
  const visible = () => on() && stage.clientWidth > 0 && stage.clientHeight > 0;

  // A place in the world, from the layout alone: what the camera or a spring does never shows in it.
  const box = (node) => {
    const r = { x: 0, y: 0, w: node.offsetWidth, h: node.offsetHeight };
    for (let n = node; n && n !== world; n = n.offsetParent) {
      r.x += n.offsetLeft + (n === node ? 0 : n.clientLeft);
      r.y += n.offsetTop + (n === node ? 0 : n.clientTop);
    }
    return r;
  };
  // The conversation is a column of its own on a wide window; on a narrow one, or peeking, it lies over the stage.
  const covered = () => {
    if (!el.drawer || el.drawer.hidden || !(overlay.matches || state.convPeek)) return 0;
    const width = el.drawer.offsetWidth;
    return stage.clientWidth - width >= 280 ? width : 0;
  };
  function fit(b = bounds) {
    const w = stage.clientWidth, h = stage.clientHeight - PAD.top - PAD.bottom;
    const k = Math.min((w - 2 * PAD.x) / b.w, h / b.h, FIT);
    // The supervisor stands in the middle, as far as uneven sides leave room for it.
    return { k, x: clamp(w / 2, PAD.x - b.x * k, w - PAD.x - (b.x + b.w) * k), y: PAD.top + h / 2 - (b.y + b.h / 2) * k };
  }
  function aim(r) {
    const w = stage.clientWidth - covered(), h = stage.clientHeight;
    const most = clamp(2.2 / (text || TEXT[0]), 1.05, 1.35); // cap focus zoom so names stay calm and legible
    const k = clamp(Math.min((w - 2 * FOCUS_PAD) / r.w, (h - 2 * FOCUS_PAD) / r.h), ZOOM.min, most);
    return { k, x: w / 2 - (r.x + r.w / 2) * k, y: h / 2 - (r.y + r.h / 2) * k };
  }
  const hold = ({ x, y, k }) => ({
    k,
    x: clamp(x, EDGE - (bounds.x + bounds.w) * k, stage.clientWidth - EDGE - bounds.x * k),
    y: clamp(y, EDGE - (bounds.y + bounds.h) * k, stage.clientHeight - EDGE - bounds.y * k),
  });
  // What a conversation looks like on the floor: a member stands for its whole team. Nothing, for someone who
  // has finished and left the canvas.
  function targetOf(scope) {
    if (scope.kind === "room") return state.roomRecs.get(scope.id)?.el || el.boss;
    const key = scope.key || scope.lead;
    if (!key) return el.boss;
    const own = state.deskRecs.get(key)?.el, node = own?.isConnected ? own : state.deskRecs.get(state.ctx?.desks.get(key)?.swarm?.lead || scope.lead)?.el || own;
    return node?.closest(".pod") || node || null;
  }
  const written = ({ x, y, k }) => `translate3d(${x.toFixed(2)}px, ${y.toFixed(2)}px, 0) scale(${k.toFixed(4)})`;
  // Where the camera is this very moment, and how fast. Its way is known, so nothing is read back from the page.
  function pose(t = Math.min((flight?.run.currentTime ?? 0) / 1000, CAMERA.time)) {
    if (!flight) return { at: cam, speed: { x: 0, y: 0, k: 0 } };
    const at = {}, speed = {}, left = 1 - (t / CAMERA.time) ** 8; // the last hair's breadth is gone by the end
    for (const key of ["x", "y", "k"]) {
      const [off, by] = swing(flight.from[key] - flight.to[key], flight.speed[key], t, CAMERA);
      at[key] = flight.to[key] + off * left;
      speed[key] = by * left;
    }
    return { at, speed };
  }
  function land() {
    clearTimeout(gliding);
    gliding = 0;
    flight?.run.cancel();
    flight = null;
  }
  const flightFrame = (p) => {
    const safeK = Math.max(0.1, p.k || 1), tu = Math.min(text || TEXT[0], MAX_READ / safeK), su = sayUnit(safeK, tu), au = arcUnit(safeK);
    return { transform: written(p), "--k": safeK.toFixed(4), "--tu": `${tu.toFixed(3)}px`, "--su": `${su.toFixed(3)}px`, "--au": `${au.toFixed(3)}px` };
  };
  // WAAPI plays transform, @property --k, and --tu together on every keyframe (zero rAF frames and no mid-flight
  // font jumps or >20px spikes; custom-property interpolation runs on the main thread).
  function apply(next, raw = false) {
    const transform = written(next);
    if (shown === transform) return;
    const { at: from, speed } = pose();
    land();
    cam = next;
    syncTextScale(next.k);
    world.style.transform = shown = transform;
    world.toggleAttribute("data-near", next.k > 1.05); // the marks on the rings are drawn smaller up close
    world.toggleAttribute("data-far", next.k * text < 0.6); // links too small to be told apart are left out
    hidePeek();
    anchor();
    if (raw || !drawn || !canAnimate()) {
      if (drawn && el.rooms.children.length) fitSeatCards();
      return;
    }
    flight = { from, speed, to: next, run: { currentTime: 0 } };
    const count = Math.round(CAMERA.time * 60), frames = Array.from({ length: count + 1 }, (_, i) => flightFrame(pose((i / count) * CAMERA.time).at));
    flight.run = world.animate(frames, { duration: CAMERA.time * 1000, easing: "linear" });
    gliding = setTimeout(() => {
      land();
      syncTextScale(cam.k, true);
      if (owed) place();
      else {
        for (const node of placed.keys()) if (node !== el.boss && !isRoom(node)) twoLines(node);
        fitSeatCards();
      }
    }, CAMERA.time * 1000 + 40);
  }
  // The list of a team's others lies beside the number it was opened from, wherever the camera takes that.
  function anchor() {
    const list = state.restOf && el.corner.querySelector(".rest"), from = list && restTarget(state.restOf)?.button;
    if (!from?.isConnected) return;
    const seen = (node, r = box(node)) => ({ x: r.x * cam.k + cam.x, y: r.y * cam.k + cam.y, w: r.w * cam.k, h: r.h * cam.k });
    const r = seen(from), w = stage.clientWidth - covered(), h = stage.clientHeight, wide = list.offsetWidth, high = list.offsetHeight;
    const owner = from.closest(".pod")?.querySelector(".desk:not(.worker)") || from.closest(".room");
    const lead = seen(owner || from), middle = [r.x + r.w / 2 - wide / 2, r.y + r.h / 2 - high / 2];
    // Beside the number, on whichever side it hides least of the lead, whose name is what tells whose list it is.
    const over = ({ x, y }) => Math.max(0, Math.min(x + wide, lead.x + lead.w) - Math.max(x, lead.x)) * Math.max(0, Math.min(y + high, lead.y + lead.h) - Math.max(y, lead.y));
    const [at] = [[middle[0], r.y + r.h + 8], [r.x + r.w + 8, middle[1]], [r.x - 8 - wide, middle[1]], [middle[0], r.y - 8 - high]]
      .map(([x, y]) => ({ x: clamp(x, 10, w - wide - 10), y: clamp(y, 10, h - high - 10) })).sort((a, b) => over(a) - over(b));
    Object.assign(list.style, { left: `${Math.round(at.x - el.corner.offsetLeft)}px`, top: `${Math.round(at.y - el.corner.offsetTop)}px` });
  }
  // A poll only re-aims: at the whole floor, at the same target, or exactly where the reader left the camera.
  function settle(raw) {
    if (view?.scope) {
      const node = targetOf(view.scope);
      if (node?.isConnected && node.offsetWidth) return apply(aim(box(node)), raw);
      view = { free: cam };
    }
    apply(view ? hold(view.free) : fit(), raw);
  }
  function mark() {
    const near = detail && targetOf(detail);
    for (const node of world.querySelectorAll("[data-detail]")) if (node !== near) setAttr(node, "data-detail", null);
    if (near) setAttr(near, "data-detail", "");
  }
  // Going to a block or back moves the camera and shows or hides names. Nothing is laid out for it: what the
  // blocks may gain from another arrangement waits until the camera has arrived.
  function look(scope) {
    view = scope && { scope };
    detail = scope;
    if (!visible() || !bounds) return;
    mark();
    settle();
    place();
  }
  const wide = () => look(null);
  function follow(scope) {
    if (!on() || !scope || scope.kind === "isolated" || !targetOf(scope)) return;
    look(scope.kind === "all" ? null : scope);
  }
  // A gesture takes over from wherever a running move has got to.
  function grab() {
    if (!flight) return;
    cam = pose().at;
    land();
    world.style.transform = shown = written(cam);
  }
  function moveTo(next, raw) {
    view = { free: hold(next) };
    apply(view.free, raw);
  }
  function zoom(factor, px = (stage.clientWidth - covered()) / 2, py = stage.clientHeight / 2, raw = false) {
    if (!visible() || !bounds) return;
    const k = clamp(cam.k * factor, Math.min(ZOOM.min, fit().k), ZOOM.max);
    moveTo({ k, x: px - ((px - cam.x) / cam.k) * k, y: py - ((py - cam.y) / cam.k) * k }, raw);
  }

  // ---- placing the blocks
  const sizes = new ResizeObserver(() => requestAnimationFrame(() => place()));
  const crowd = (node) => [...node.querySelectorAll(".worker")];
  const countOf = (node) => { const more = node.querySelector(".pod-more"); return more && !more.hidden ? more : null; }; // the number of a team's others, if it has any
  const isRoom = (node) => node.classList.contains("room");
  const seatsOf = (node) => [...node.querySelectorAll(".seat:not(.seat-ghost)")];
  const halo = () => (OfficeLook.geared() ? RING.case : RING.halo);
  // A meeting's room, where the way to it from the supervisor is `way`. With gears it is as wide as its table, and its line ends
  // at the pinion: under the middle for a room above, else at the near end, and the lower it stands the more it hangs from
  // there, so the line never crosses those who sit in it. Without, it has straight walls.
  function roomUnit(node, way) {
    const crowded = node.hasAttribute("data-crowd");
    const n = seatsOf(node).length;
    if (!OfficeLook.geared()) {
      seatRows(node);
      const w = (node.offsetWidth || (crowded ? 520 : 320)) / 2, h = (node.offsetHeight || 220) / 2, r = Math.min(ROOM.corner, w, h);
      return { still: true, parts: [[0, 0, w - r, h - r, r]], walls: [w, h], edge: 0 };
    }
    const side = way.y < -0.25 ? "under" : way.x >= 0 ? "left" : "right";
    const plan = crowded && OfficeGears.crowdTable ? OfficeGears.crowdTable(n, side) : OfficeGears.meeting(n, side);
    const span = [0, 1].map((at) => (Math.min(...plan.parts.map((p) => p[at] - p[at + 2] - p[4])) + Math.max(...plan.parts.map((p) => p[at] + p[at + 2] + p[4]))) / 2);
    const by = clamp((way.y - 0.5) / 0.4, 0, 1), from = span.map((v, i) => v + (plan.pin[i] - v) * by), off = (parts) => parts.map(([x, y, ...size]) => [x - from[0], y - from[1], ...size]);
    return { still: true, plan, parts: off(plan.parts), shy: off(plan.shy), hook: plan.pin.map((v, i) => v - from[i]), curve: from.map((v) => -v), edge: OfficeGears.wheel(plan.z).tip };
  }
  // Everyone's place at the present size of the text. Nothing moves yet.
  function survey({ blocks, rest }) {
    const geared = OfficeLook.geared(), ways = ChatSwarm.hours(blocks.length), units = blocks.map((node, i) => {
      if (isRoom(node)) return roomUnit(node, ways[i]);
      const n = crowd(node).length, more = Boolean(countOf(node));
      return geared ? OfficeGears.team(n, more) : { ...ChatSwarm.fan(n, RING.lead, more), edge: RING.lead };
    });
    // The supervisor: the ring with its halo, and what lies under it.
    const w = el.boss.offsetWidth, h = el.boss.offsetHeight, under = Math.max(0, h - 2 * RING.boss), out = RING.boss + halo();
    const core = [[0, 0, 0, 0, out], ...(under ? [[0, RING.boss + under / 2, w / 2, under / 2, 0]] : [])];
    const room = { w: stage.clientWidth - 2 * PAD.x, h: stage.clientHeight - PAD.top - PAD.bottom };
    // Polls ask again and again; only another question is worth solving.
    const gaps = blocks.length >= 7 ? GAP.tight : GAP;
    const { blocks: gap, boss: clear } = geared ? gaps.wheels : gaps;
    const key = JSON.stringify([geared, gap, clear, units.map(({ plan, walls, cells, more }) => plan?.key || walls || [cells.length, Boolean(more)]), core, room, oval, Boolean(view)]);
    if (solved.key !== key) solved = { key, plan: ChatSwarm.ring(units, core, room, { gap, clear, oval, loyal: view ? Infinity : 1.08 }) };
    const { plan } = solved;
    const spots = new Map([[el.boss, { x: Math.round(-w / 2), y: -RING.boss, w, h, fx: 0, fy: 0 }]]);
    blocks.forEach((node, i) => {
      const [fx, fy] = plan.spots[i].map(Math.round), side = (at, pick, sign) => pick(...plan.parts[i].map((p) => p[at] + sign * (p[at + 2] + p[4])));
      const alone = !isRoom(node) && !node.classList.contains("pod"); // a desk is as large as its ring, whatever teeth stand around that
      const [l, t, r, b] = alone ? [-1, -1, 1, 1].map((v) => v * RING.lead) : [Math.floor(side(0, Math.min, -1)), Math.floor(side(1, Math.min, -1)), Math.ceil(side(0, Math.max, 1)), Math.ceil(side(1, Math.max, 1))];
      spots.set(node, { x: fx + l, y: fy + t, w: r - l, h: b - t, fx, fy, turn: Math.atan2(plan.spots[i][1], plan.spots[i][0]), cells: units[i].cells, more: units[i].more, half: units[i].half, reach: units[i].edge, Z: units[i].Z, plan: units[i].plan, curve: units[i].curve, hook: units[i].hook });
    });
    let { x, y, w: across, h: high } = plan.bounds;
    if (rest) {
      const half = rest.offsetWidth / 2, tall = rest.offsetHeight, top = Math.round(y + high + GAP.rest);
      spots.set(rest, { x: Math.round(-half), y: top, w: 2 * half, h: tall, fx: 0, fy: top });
      across = Math.max(x + across, half) - Math.min(x, -half);
      x = Math.min(x, -half);
      high = top + tall - y;
    }
    const bounds = { x, y, w: across, h: high };
    // One straight line to each, from the supervisor's ring to the lead's, the desk's or the meeting's, short of both by the same air.
    const lines = blocks.map((node) => {
      const spot = spots.get(node), [ex, ey] = endOf(spot), far = Math.hypot(ex, ey) || 1, d = [ex / far, ey / far];
      if (isRoom(node) && !spot.plan) spot.reach = Math.min(spot.w / 2 / Math.max(1e-6, Math.abs(d[0])), spot.h / 2 / Math.max(1e-6, Math.abs(d[1])));
      const edge = spot.reach;
      return { to: node, start: d.map((v) => v * ROOT), edge: d.map((v) => v * (far - edge - GAP.line)), reach: edge };
    });
    return { spots, lines, bounds, oval: plan.oval, reads: fit(bounds).k * text };
  }
  // Where the line to a block ends, but for the air before it.
  const endOf = ({ fx, fy, hook = [0, 0] }) => [fx + hook[0], fy + hook[1]];
  // ---- a meeting's room. Its seats stand in rows of about the same length, or behind the curved table.
  const ROOM = { figure: 128, seat: 112, row: 4, corner: 22 }; // px: a figure's width at the curved table and at a straight one, where so many sit side by side
  const roomed = new WeakMap(); // a room -> how it was furnished last
  function seatRows(node) {
    const scene = node.querySelector(".mscene"), seats = seatsOf(node);
    const moreBtn = node.querySelector(".seat-more");
    const crowded = node.hasAttribute("data-crowd");
    const seatW = Math.round(Math.max(ROOM.seat, 70 * (text || TEXT[0])));
    if (crowded) {
      const span = (typeof OfficeGears !== "undefined" && OfficeGears.CROWD_SEATS) || 3;
      const pad = Math.round(Math.max(84, 46 * (text || TEXT[0])));
      const key = `crowd-tide|${seats.map((s) => s.dataset.key).join(",")}|${seatW}|${pad}`;
      if (roomed.get(node) === key) return;
      roomed.set(node, key);
      node.style.width = node.style.height = "";
      scene.style.height = "";
      scene.style.setProperty("--S", `${seatW}px`);
      scene.style.width = `${span * seatW + pad}px`;
      seats.forEach((seat, i) => {
        seat.style.left = seat.style.top = "";
        seat.style.removeProperty("--near");
        seat.style.setProperty("--x", `${-i * seatW}px`);
      });
      if (moreBtn) {
        moreBtn.style.left = moreBtn.style.top = "";
        OfficeGears.moreGear?.(moreBtn, false);
      }
      return;
    }
    const n = seats.length, row = Math.ceil(n / Math.max(1, Math.ceil(n / ROOM.row)));
    const key = `rows|${n}|${seatW}`;
    if (roomed.get(node) === key) return;
    roomed.set(node, key);
    node.style.width = node.style.height = "";
    scene.style.height = "";
    scene.style.setProperty("--S", `${seatW}px`);
    scene.style.width = n ? `${row * seatW}px` : "";
    // the wood goes on from one seat of a row to the next
    seats.forEach((seat, i) => { seat.style.left = seat.style.top = ""; seat.style.removeProperty("--near"); seat.style.setProperty("--x", `${-(i % row) * seatW}px`); });
  }
  function furnish(node, { x, y, w, h, fx, fy, curve, plan }) {
    const at = [fx - x + curve[0], fy - y + curve[1]], seats = seatsOf(node);
    const moreBtn = node.querySelector(".seat-more:not([hidden])");
    const key = JSON.stringify([plan.key, w, h, at, seats.map((seat) => seat.dataset.key), moreBtn ? moreBtn.textContent : ""]);
    if (roomed.get(node) === key) return;
    roomed.set(node, key);
    const { TABLE } = OfficeGears, { R, end, title } = plan, on = (r, a) => `${(r * Math.sin(a)).toFixed(1)} ${(r * Math.cos(a)).toFixed(1)}`;
    Object.assign(node.style, { width: `${w}px`, height: `${h}px` });
    const scene = node.querySelector(".mscene");
    scene.style.width = scene.style.height = "";
    for (const [name, v] of [["lx", at[0]], ["ly", at[1]], ["title-w", title.w], ["title-y", at[1] + title.y]]) node.style.setProperty(`--${name}`, `${v.toFixed(1)}px`);
    setAttr(node, "data-lines", String(title.lines));
    const area = node.querySelector(".hit");
    fitArea(area, [-at[0] - 20, -at[1] - 20, w + 40, h + 40], "var(--lx)", "var(--ly)");
    setAttr(area.children[0], "d", OfficeGears.zone(plan));
    // the table: its top, seen a little from above, and the front the names are on
    const band = (from, to) => `M${on(from, -end)}A${from} ${from} 0 0 0 ${on(from, end)}L${on(to, end)}A${to} ${to} 0 0 1 ${on(to, -end)}Z`, lip = R + 16;
    for (const [name, d] of [["top", band(R, lip)], ["front", band(lip, R + TABLE.deep)], ["edge", `M${on(lip, -end)}A${lip} ${lip} 0 0 0 ${on(lip, end)}`]]) setAttr(node.querySelector(`.bench .${name}`), "d", d);
    seats.forEach((seat, i) => {
      const { a, x: sx, y: sy } = plan.seats[i] || plan.seats[plan.seats.length - 1], card = R + (16 + TABLE.deep) / 2;
      Object.assign(seat.style, { left: `${(at[0] + sx - ROOM.figure / 2).toFixed(1)}px`, top: `${(at[1] + sy - TABLE.head).toFixed(1)}px` });
      for (const [name, v] of [["cx", `${(card * Math.sin(a) - sx + ROOM.figure / 2).toFixed(1)}px`], ["cy", `${(card * Math.cos(a) - sy + TABLE.head).toFixed(1)}px`], ["tilt", `${-a.toFixed(4)}rad`], ["near", String(20 - Math.round(2 * Math.abs(i - (seats.length - 1) / 2)))]]) seat.style.setProperty(`--${name}`, v);
    });
    if (moreBtn && plan.more) {
      Object.assign(moreBtn.style, { left: `${(at[0] + plan.more.x).toFixed(1)}px`, top: `${(at[1] + plan.more.y).toFixed(1)}px` });
      OfficeGears.moreGear?.(moreBtn, true);
    }
  }
  // Draws a team's fan, once for each shape it takes: every member's piece of a band, the line of their state along its
  // outer edge, and their face in its middle. They read from left to right, or from the top down.
  const dressed = new WeakMap();
  // Fixed primary badge position at 3 o'clock (0.06 rad) with a single fallback at 9 o'clock (PI - 0.06 rad)
  // when 3 o'clock is blocked by workers, "+N", or the wire to the supervisor.
  const angDist = (a, b) => Math.abs(Math.atan2(Math.sin(a - b), Math.cos(a - b)));
  function pickSideMark(wireAngle, workerAngles = []) {
    const primary = 0.06, fallback = Math.PI - 0.06;
    const clear = (a) => angDist(a, wireAngle) > 0.35 && workerAngles.every((w) => angDist(a, w) > 0.44);
    if (clear(primary)) return primary;
    if (clear(fallback)) return fallback;
    const clearance = (a) => Math.min(angDist(a, wireAngle), ...workerAngles.map((w) => angDist(a, w)));
    return clearance(primary) >= clearance(fallback) ? primary : fallback;
  }
  // A lead's or a direct report's own round, and with it a band that all the members and their number stand on: what is
  // between two of them, or between them and the lead, is the team's as well, so the pointer never falls through a gap.
  function reachOf(node, { Z, cells = [], more }, angles = []) {
    const area = node.querySelector(".desk:not(.worker) > .hit") || node.querySelector(".hit"), G = OfficeGears;
    if (!area) return;
    const [whole, band, ends] = area.children, own = Z ? Math.ceil(G.wheel(Z).tip + 1) : RING.lead + SWELL, square = (r) => fitArea(area, [-r, -r, 2 * r, 2 * r], "50%", "50%");
    setAttr(whole, "d", circlePath(own));
    if (!angles.length) { square(own + 1); setAttr(band, "d", null); return setAttr(ends, "d", null); }
    const small = G.wheel(G.TEETH.member).tip, [mid, wide] = Z ? [cells.length ? G.apart(Z) + G.OUT / 2 : more[1], 2 * small + G.OUT + 2] : cells.length ? [(cells[0][2] + cells[0][3]) / 2, cells[0][3] - cells[0][2] + 8] : [more[1] - RING.inset, 46];
    // Its ends are round; where everyone has a piece of a round they go no further than the last piece does.
    const off = Z || !cells.length ? 0 : Math.max(0, cells[0][1] - wide / 2 / mid), from = Math.min(...angles) - off, to = Math.max(...angles) + off;
    const at = (a) => `${(mid * Math.cos(a)).toFixed(1)} ${(mid * Math.sin(a)).toFixed(1)}`;
    square(mid + wide / 2 + 2);
    setAttr(band, "stroke-width", wide.toFixed(1));
    setAttr(band, "d", to - from < 0.01 ? `M${at(from)}l.01 0` : `M${at(from)}A${mid} ${mid} 0 ${to - from > Math.PI ? 1 : 0} 1 ${at(to)}`);
    // And the corner between either end of the band and the round, up to the line that touches both.
    const lean = Math.acos((own - wide / 2) / mid), on = (r, a, [x, y] = [0, 0]) => `${(x + r * Math.cos(a)).toFixed(1)} ${(y + r * Math.sin(a)).toFixed(1)}`;
    setAttr(ends, "d", [[from, -1], [to, 1]].map(([a, way]) => { const cap = [mid * Math.cos(a), mid * Math.sin(a)]; return `M0 0L${on(own, a + way * lean)}L${on(wide / 2, a + way * lean, cap)}L${on(0, 0, cap)}Z`; }).join(""));
  }
  function dress(node, spot) {
    const people = crowd(node), key = JSON.stringify([spot.Z, spot.w, spot.h, spot.fx - spot.x, spot.fy - spot.y, spot.turn, Boolean(spot.more), people.map((desk) => desk.dataset.key)]);
    if (dressed.get(node) === key) return;
    dressed.set(node, key);
    const lead = [spot.fx - spot.x, spot.fy - spot.y], flip = (Math.abs(Math.cos(spot.turn)) > Math.SQRT1_2 ? Math.cos(spot.turn) < 0 : Math.sin(spot.turn) > 0) ? -1 : 1;
    Object.assign(node.style, { width: `${spot.w}px`, height: `${spot.h}px` });
    node.style.setProperty("--lx", `${lead[0]}px`);
    node.style.setProperty("--ly", `${lead[1]}px`);
    const workerAngles = [...spot.cells.map((c) => spot.turn + flip * (Array.isArray(c) ? c[0] : c)), ...(spot.more ? [spot.turn + flip * spot.more[0]] : [])];
    const mark = pickSideMark(spot.turn + Math.PI, workerAngles);
    reachOf(node, spot, workerAngles);
    node.style.setProperty("--mx", `${(50 + 50 * Math.cos(mark)).toFixed(1)}%`);
    node.style.setProperty("--my", `${(50 + 50 * Math.sin(mark)).toFixed(1)}%`);
    node.style.setProperty("--crack", `${((mark * 180) / Math.PI + 45).toFixed(1)}deg`);
    if (spot.more) {
      const moreBtn = countOf(node);
      const turn = spot.turn + flip * spot.more[0], r = spot.Z ? spot.more[1] : spot.more[1] - RING.inset;
      Object.assign(moreBtn.style, { left: `${(lead[0] + r * Math.cos(turn)).toFixed(1)}px`, top: `${(lead[1] + r * Math.sin(turn)).toFixed(1)}px` });
      OfficeGears.moreGear?.(moreBtn, Boolean(spot.Z));
      const labelLen = (moreBtn.querySelector?.("span")?.textContent || moreBtn.textContent || "").trim().length;
      setAttr(moreBtn, "data-plain", spot.Z && labelLen * 9 * (text || TEXT[0]) > 64 ? "" : null);
    }
    if (spot.Z) return engage(node, spot, people, lead, flip);
    people.forEach((desk, i) => {
      const [middle, half, near, far] = spot.cells[i], turn = spot.turn + flip * middle, mid = (near + far) / 2 - RING.inset, x = mid * Math.cos(turn), y = mid * Math.sin(turn);
      const at = (r, a) => `${(r * Math.cos(turn + a) - x).toFixed(1)} ${(r * Math.sin(turn + a) - y).toFixed(1)}`;
      const big = half > Math.PI / 2 ? 1 : 0, n = half - 4.5 / near, f = half - 4.5 / far, e = half - 10 / far; // the slit is as wide outside as inside; 3px of the edge are the outline's
      Object.assign(desk.style, { left: `${(lead[0] + x - RING.face / 2).toFixed(1)}px`, top: `${(lead[1] + y - RING.face / 2).toFixed(1)}px` });
      setAttr(desk.querySelector(".slice .line"), "d", `M${at(near + 3, -n)}A${near + 3} ${near + 3} 0 ${big} 1 ${at(near + 3, n)}L${at(far - 3, f)}A${far - 3} ${far - 3} 0 ${big} 0 ${at(far - 3, -f)}Z`);
      const edge = (r) => `M${at(r, -e)}A${r} ${r} 0 ${e > Math.PI / 2 ? 1 : 0} 1 ${at(r, e)}`;
      setAttr(desk.querySelector(".slice .lit"), "d", edge(far - 2.5));
      OfficeLook.wear(desk, { arc: { key: `${key.length}|${i}|${turn.toFixed(3)}|${e.toFixed(3)}`, cx: -x, cy: -y, r: far - 2.5, turn, span: e } });
    });
  }
  // The same with gears: where each small wheel meets the large one.
  function engage(node, { turn, cells, Z }, people, lead, flip) {
    node.mesh = people.map((desk, i) => {
      const th = turn + flip * cells[i], far = OfficeGears.apart(Z), half = OfficeGears.FACE / 2;
      Object.assign(desk.style, { left: `${(lead[0] + far * Math.cos(th) - half).toFixed(1)}px`, top: `${(lead[1] + far * Math.sin(th) - half).toFixed(1)}px` });
      return { host: desk, th };
    });
  }
  // The large wheel of a block: around a lead or a direct report.
  const hub = (node) => (node.classList.contains("pod") ? node.querySelector(".desk:not(.worker)") : node);
  // Turns everyone's wheel as their state has it: a small one runs in the mesh while its member is at work, and the large one
  // while anyone in the block is. A meeting's table is rocked while it goes on. Without gears there are none.
  function turnGears(spots, enteringRooms, quiet = false) {
    OfficeGears.prune(OfficeLook.geared() ? world : null);
    if (!OfficeLook.geared()) return;
    const calm = !drawn || quiet || !canAnimate();
    for (const [node, spot] of spots) {
      if (spot.plan) OfficeGears.bench(node.querySelector(".table"), spot.plan, { on: node.dataset.tone === "run", calm, enter: Boolean(enteringRooms?.has(node)) });
      if (!spot.Z) continue;
      const host = hub(node);
      const small = (spot.cells.length ? node.mesh : []).map(({ host, th }) => ({ host, th, on: host.dataset.tone === "run" }));
      OfficeGears.set(host, { Z: spot.Z, on: host.dataset.tone === "run" || small.some(({ on }) => on), turn: spot.turn, small, calm });
    }
  }
  function enterRoom(node) {
    if (typeof node.animate !== "function") return;
    moves(node.animate([{ opacity: 0 }, { opacity: 1 }], { duration: ROOM_FADE_MS, easing: ROOM_FADE_EASE, fill: "backwards" }));
    seatsOf(node).filter((s) => !s.classList.contains("empty")).forEach((seat, i) => {
      const delay = Math.min(i * SEAT_STAGGER_MS, 240);
      const fig = seat.querySelector(".fig") || state.seatRecs.get(seat.dataset.key)?.fig;
      const chair = seat.querySelector(".l-chair");
      for (const part of [chair, fig])
        if (part && typeof part.animate === "function")
          moves(part.animate([{ opacity: 0 }, { opacity: 1 }], { duration: ROOM_FADE_MS, delay, easing: ROOM_FADE_EASE, fill: "backwards" }));
    });
    if (!OfficeLook.geared() && node.lookTrim && typeof node.lookTrim.animate === "function")
      moves(node.lookTrim.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 220, delay: 120, easing: ROOM_FADE_EASE, fill: "backwards" }));
  }
  let inWheels = null, compactText = false; // which of the two ways the text was last placed
  const write = (node, vars) => { for (const [name, value] of Object.entries(vars)) node.style.setProperty(`--${name}`, name === "rowh" ? String(Number(value.toFixed(3))) : `${Number(value.toFixed(2))}px`); };
  function arrange(blocks) {
    write(world, { face: OfficeLook.geared() ? OfficeGears.FACE : RING.face });
    const geared = OfficeLook.geared();
    if (geared !== inWheels) for (const name of Object.keys(inPlate(1, 1, PLATES.lead))) for (const node of [world, el.boss]) node.style.setProperty(`--${name}`, "");
    const at = (size, compact = false) => {
      if (size !== text || geared !== inWheels || compact !== compactText) {
        text = size;
        inWheels = geared;
        compactText = compact;
        world.toggleAttribute("data-compact-text", compact);
        const plates = compact ? COMPACT_PLATES : PLATES, texts = compact ? COMPACT_TEXTS : TEXTS;
        const inside = (who) => (geared ? inPlate(RING[who], size, plates[who]) : inRing(RING[who], size, texts[who]));
        write(world, { u: size, R: RING.lead, ...inside("lead") });
        write(el.boss, { R: RING.boss, ...inside("boss") });
      }
      return survey(blocks);
    };
    let found = at(text || TEXT[0], compactText);
    if (drawn && view) return found;
    if (drawn && !compactText && found.reads >= READ * 0.96 && (found.reads <= READ * 1.3 || text === TEXT[0])) return found;
    if (drawn && compactText && (found.reads >= READ * 0.96 || text === U_COMPACT_MAX) && found.reads <= READ * 1.3 && (fit(found.bounds).k || 1) * TEXT.at(-1) < READ) return found;
    for (const size of TEXT) if ((found = at(size, false)).reads >= READ) return found;
    // Crowded floor: hide model & effort lines (hover card still shows them) so names and status stay legible.
    const k = fit(found.bounds).k || 1;
    const need = clamp(Math.ceil((READ / k) * 20) / 20, TEXT.at(-1), U_COMPACT_MAX);
    return at(need, true);
  }
  function place(quiet = false) {
    if (!visible() || !state.bossRec) return;
    mark();
    const nodeOf = (id) => { const desk = state.deskRecs.get(id)?.el; return id.startsWith("room:") ? state.roomRecs.get(id.slice(5))?.el : desk?.closest(".pod") || desk; };
    const there = new Set([...el.desks.querySelectorAll(".pod"), ...(el.direct.hidden ? [] : el.direct.querySelector(".pod-grid").children), ...[...el.rooms.children].filter((node) => !node.classList.contains("closing"))]);
    // A meeting that is over keeps its place until its room has faded, though the clock no longer counts it.
    const over = [...el.rooms.children].filter((node) => node.classList.contains("closing")), blocks = [...new Set([...ChatSwarm.clock(state.ctx).map(nodeOf).filter((node) => there.has(node)), ...there])];
    for (const node of over) blocks.splice(order.includes(node) ? order.indexOf(node) : blocks.length, 0, node);
    order = blocks;
    const rest = el.desks.querySelector(".zone-empty");
    const all = [el.boss, ...blocks, ...(rest ? [rest] : [])];
    // While the camera is on its way only someone who has no place yet is worth laying out for;
    // still re-balance two-line disc labels because updateDesk/ChatSwarm just refreshed their text.
    owed = Boolean(gliding) && all.length === placed.size && all.every((node) => placed.has(node));
    if (owed) {
      for (const node of blocks) if (!isRoom(node)) twoLines(node);
      return settle(quiet);
    }
    const { spots, lines, ...found } = arrange({ blocks, rest });
    // Under a camera the reader has put somewhere, what is in the middle of the view stays there.
    if (drawn && view?.free) {
      const { x, y, k } = cam, off = (r) => Math.hypot(r.fx * k + x - stage.clientWidth / 2, r.fy * k + y - stage.clientHeight / 2);
      const [node, was] = [...placed].filter(([one]) => spots.has(one)).sort((a, b) => off(a[1]) - off(b[1]))[0], now = spots.get(node);
      if (was.fx !== now.fx || was.fy !== now.fy) view = { free: { k, x: x + (was.fx - now.fx) * k, y: y + (was.fy - now.fy) * k } };
    }
    ({ bounds, oval } = found);
    const before = new Map(bodies), lively = drawn && !quiet && canAnimate(), enteringRooms = new Set();
    bodies.clear();
    for (const [node, spot] of spots) {
      if (spot.cells) dress(node, spot);
      else if (spot.plan) furnish(node, spot);
      else if (node !== el.boss && !isRoom(node) && typeof spot.turn === "number") {
        const mark = pickSideMark(spot.turn + Math.PI);
        reachOf(node, spot);
        node.style.setProperty("--mx", `${(50 + 50 * Math.cos(mark)).toFixed(1)}%`);
        node.style.setProperty("--my", `${(50 + 50 * Math.sin(mark)).toFixed(1)}%`);
      }
      if (isRoom(node) && !spot.plan) setAttr(node.querySelector(".hit").children[0], "d", null); // a box is its own shape; the table's is gone with it
      if (isRoom(node)) OfficeLook.wear(node, { arc: { key: `${spot.w}|${spot.h}`, w: spot.w, h: spot.h, r: ROOM.corner } });
      const was = placed.get(node);
      if (!was) sizes.observe(node);
      if (lively && isRoom(node) && !was && !node.classList.contains("closing")) enteringRooms.add(node);
      if (was?.x !== spot.x || was.y !== spot.y || !node.style.left) Object.assign(node.style, { left: `${spot.x}px`, top: `${spot.y}px` });
      if (node === rest) continue;
      // Whoever gets another place starts from the old one; a new desk comes out from behind the supervisor,
      // while a new meeting fades in directly in place without displacing neighbors.
      const body = before.get(node) || { dx: 0, dy: 0, vx: 0, vy: 0 }, [mx, my] = was ? [was.fx - spot.fx, was.fy - spot.fy] : isRoom(node) ? [0, 0] : [-0.45 * spot.fx, -0.45 * spot.fy];
      if (lively) { body.dx += mx; body.dy += my; }
      if (lively && was && pull?.node === node) { pull.dx += mx; pull.dy += my; }
      bodies.set(node, Object.assign(body, { node, x: spot.fx, y: spot.fy, hook: spot.hook, reach: spot.reach }, node === el.boss && { mass: HANG.mass, reach: RING.boss + halo() }));
    }
    for (const node of placed.keys()) if (!spots.has(node)) sizes.unobserve(node);
    placed.clear();
    for (const entry of spots) placed.set(...entry);
    turnGears(spots, enteringRooms, quiet);
    wire(lines, enteringRooms, quiet);
    for (const node of enteringRooms) enterRoom(node);
    for (const body of bodies.values()) hang(body);
    if ([...bodies.values()].some((body) => body.dx || body.dy || body.vx || body.vy)) wake();
    settle(!drawn || quiet);
    if (!flight) syncTextScale(cam.k, true);
    for (const node of blocks) if (!isRoom(node)) twoLines(node);
    if (!flight) fitSeatCards();
    anchor();
    drawn = true;
  }
  // In 1-4 seat meetings, if a 2-line model name + role plate overflows the bench face, omit the role plate
  // on that seat (hover tooltip still shows the role) so text never spills onto the gear teeth or room edge.
  function fitSeatCards() {
    const geared = OfficeLook.geared();
    const maxH = geared ? OfficeGears.TABLE.deep - 20 : 42 * (textUnit || text || TEXT[0]);
    for (const room of el.rooms.children) {
      for (const seat of seatsOf(room)) {
        setAttr(seat, "data-hide-plate", null);
        const plate = seat.querySelector(".plate");
        const card = seat.querySelector(".card");
        if (!plate || !plate.textContent || !card) continue;
        if (card.offsetHeight > maxH) setAttr(seat, "data-hide-plate", "");
      }
    }
  }
  // Only narrow a two-line name to the lower chord (--line2) when line 2 itself would reach past that chord;
  // always clear data-wrap before measuring so widening the window restores single-line layout cleanly.
  const measured = new WeakMap();
  function twoLines(node) {
    const nm = node.querySelector(".desk:not(.worker) .nm") || node.querySelector(".nm");
    if (!nm) return;
    const [model, effort] = nm.children, key = OfficeLook.geared() ? "" : `${nm.textContent}|${text}`;
    if (measured.get(node) !== key) {
      measured.set(node, key);
      setAttr(node, "data-tall", key && !effort.hidden && model.scrollWidth + effort.lastChild.offsetWidth + 8 * text > 1.26 * RING.lead ? "" : null);
    }
    setAttr(node, "data-wrap", null);
    const roleEl = node.querySelector(".role");
    // For nameless desks, balance only the model child span so .nm keeps its [model, effort] children intact.
    const labelEl = node.classList.contains("pod")
      ? node.querySelector(".pod-name")
      : (roleEl?.textContent ? roleEl : model);
    if (!labelEl || !text) return;
    if (labelEl.textContent !== labelEl.dataset.balancedText) labelEl.dataset.fullName = labelEl.textContent;
    const raw = labelEl.dataset.fullName || "";
    const line1 = parseFloat(world.style.getPropertyValue("--line1")) || 0;
    const line1s = parseFloat(world.style.getPropertyValue("--line1s")) || line1;
    const line2 = parseFloat(world.style.getPropertyValue("--line2")) || 0;
    const fontPx = 13 * (textUnit || text);
    const measureLabel = (s) => measureArcPx(s, fontPx, "--fw-medium") * 1.001;
    let overLine2 = false;
    let isTwo = false;
    let balanced = null;
    if (line1 > 0 && line2 > 0 && raw) {
      const fitsSingle = measureLabel(raw) <= line1s - 0.5;
      balanced = fitsSingle ? { text: raw, narrow: false } : balanceTwoLines(raw, Math.min(line1 - 0.5, measureLabel(raw) - 1), line2 - 0.5, measureLabel);
      if (labelEl.textContent !== balanced.text) setText(labelEl, balanced.text);
      labelEl.dataset.balancedText = balanced.text;
      overLine2 = balanced.narrow;
      isTwo = balanced.text.includes("\n");
    }
    if (line2 > 0 && typeof document !== "undefined" && typeof document.createRange === "function" && (labelEl.firstChild || labelEl.textContent)) {
      const readRows = () => {
        const range = document.createRange();
        range.selectNodeContents(labelEl);
        const rects = [...range.getClientRects()].filter((r) => r.width > 0.5 && r.height > 0.5);
        const out = [];
        for (const r of rects) {
          const cur = out.find((row) => Math.abs(row.top - r.top) < Math.max(4, r.height * 0.45));
          if (cur) { cur.left = Math.min(cur.left, r.left); cur.right = Math.max(cur.right, r.right); }
          else out.push({ top: r.top, left: r.left, right: r.right });
        }
        return out;
      };
      const k = Math.max(0.1, cam.k || 1);
      let rows = readRows();
      // If the platform font (e.g. wider Windows CJK) wrapped an unsplit string into 2 lines, force a balanced non-orphan split.
      if (rows.length >= 2 && balanced && !balanced.text.includes("\n") && raw) {
        const forced = balanceTwoLines(raw, Math.min(line1 - 2, measureLabel(raw) - 1), line2 - 2, measureLabel);
        if (forced.text !== labelEl.textContent) {
          setText(labelEl, forced.text);
          labelEl.dataset.balancedText = forced.text;
          overLine2 = forced.narrow;
          rows = readRows();
        }
      }
      if (rows.length >= 2) isTwo = true;
      if (!overLine2 && rows.length >= 2) {
        const line2W = (rows[1].right - rows[1].left) / k;
        overLine2 = line2W > line2 + 1;
      }
    }
    setAttr(node, "data-two-lines", isTwo ? "" : null);
    setAttr(node, "data-wrap", overLine2 ? "" : null);
  }
  // A line has two things to say, and each keeps its own place on it: somebody there is at work, and somebody there asks.
  const toneOf = (node) => {
    const more = countOf(node)?.dataset.tone;
    const tones = isRoom(node) ? [node.dataset.tone] : (node.classList.contains("pod") ? [...node.querySelectorAll(".desk")] : [node]).map((desk) => desk.dataset.tone).concat(more || []);
    return ["run", "ask", "bad"].filter((tone) => tones.includes(tone) && (tone !== "bad" || tones[0] === "bad")).join(" ") || "rest";
  };
  // The line to each block, made once and patched after that. It lies on the way between the two middles and ends short of
  // either ring by GAP.line; wherever the two are drawn to, it only turns and stretches.
  const ROOT = RING.boss + GAP.line;
  const strands = new Map();
  function wire(lines, enteringRooms, quiet = false) {
    routes.clear();
    const calm = !drawn || quiet || !canAnimate();
    const ends = new Set(lines.map(({ to }) => to));
    for (const [to, { node }] of strands) if (!ends.has(to)) { OfficeGears.slack(node); node.remove(); strands.delete(to); }
    for (const { to, start, edge, reach } of lines) {
      const at = (p) => p.map((v) => Math.round(v * 10) / 10).join(" ");
      routes.set(to, { from: el.boss, d: `M${at(start)} L${at(edge)}` });
      if (to.classList.contains("pod")) {
        // From where the line comes in, round the lead's ring to the member: what goes there never crosses a figure.
        const { fx, fy, turn } = placed.get(to), lead = to.querySelector(".desk:not(.worker)"), r = RING.lead + 6;
        for (const desk of crowd(to)) {
          const { x, y, w, h } = box(desk), on = (a) => at([fx + r * Math.cos(a), fy + r * Math.sin(a)]), way = Math.atan2(y + h / 2 - fy, x + w / 2 - fx);
          routes.set(desk, { from: lead, d: `M${on(turn + Math.PI)} A${r} ${r} 0 0 ${Math.sin(way - turn) < 0 ? 1 : 0} ${on(way)}` });
        }
      }
      if (!strands.has(to)) {
        strands.set(to, { node: h("i.strand") });
        el.wires.append(strands.get(to).node);
      }
      const strand = Object.assign(strands.get(to), { reach }), end = endOf(placed.get(to)), long = Math.max(1, Math.round(Math.hypot(...end) - reach - GAP.line - ROOT));
      setClass(strand.node, `strand ${toneOf(to)}`);
      // It goes with the room it leads to (foldRoom).
      const over = to.classList.contains("closing");
      if (!over) { strand.fold?.cancel(); strand.fold = null; }
      else if (canAnimate()) strand.fold ||= strand.node.animate({ opacity: [1, 0] }, { duration: FOLD_MS, delay: HOLD_MS, easing: motionEaseOut(), fill: "forwards" });
      const entering = Boolean(enteringRooms?.has(to));
      const gear = isRoom(to) ? to.querySelector(".table").bench : hub(to).gear;
      if (gear) {
        // A chain, from behind the supervisor's plate to behind the wheel it drives: it runs while that turns.
        const whole = Math.round(Math.hypot(...end));
        if (strand.long !== whole) strand.node.style.width = `${(strand.long = whole)}px`;
        OfficeGears.belt(strand.node, { long: whole, from: RING.boss + halo(), to: OfficeGears.wheel(gear.z || gear.plan.z).root, u: text, on: gear.on, calm, enter: entering });
        if (entering && typeof strand.node.animate === "function")
          moves(strand.node.animate([{ opacity: 0 }, { opacity: 1 }], { duration: ROOM_FADE_MS, easing: ROOM_FADE_EASE, fill: "backwards" }));
        continue;
      }
      if (strand.node.belt) OfficeGears.slack(strand.node);
      if (strand.long !== long) strand.node.style.width = `${(strand.long = long)}px`;
      OfficeLook.flow(strand.node, { from: RING.halo - GAP.line, to: long + GAP.line, u: text });
      if (entering && typeof strand.node.animate === "function")
        moves(strand.node.animate([{ opacity: 0 }, { opacity: 1 }], { duration: ROOM_FADE_MS, easing: ROOM_FADE_EASE, fill: "backwards" }));
    }
  }

  // What the supervisor and a block say goes along the chain between them. A lead and its members have none, and nothing shows it.
  function carry(kind, from, to, delay) {
    const back = strands.has(from), strand = strands.get(back ? from : to);
    if (strand) OfficeGears.send(strand.node, kind, back, delay);
  }

  // ---- the blocks hang at their places on springs, the supervisor in the middle as well, only heavier. A block is off its
  // place by a transform of its own and nothing else, so no frame lays anything out or paints anything.
  const bodies = new Map(); // node -> its place, how far off it and how fast, in the clock's order
  let pull = null; // the block in the reader's hand: { node, dx, dy, x, y }, where it was taken and the way of the hand
  let beat = 0, last = 0;
  const move = (node, transform) => { if (node.style.transform !== transform) node.style.transform = transform; };
  function hang({ node, x, y, dx, dy, hook = [0, 0] }) {
    move(node, `translate3d(${dx.toFixed(2)}px, ${dy.toFixed(2)}px, 0px)`);
    const strand = strands.get(node);
    if (!strand) return;
    // Always along the way from the supervisor's middle to the block's, wherever the two have got to: so its ends keep to both rings.
    const { long, reach } = strand, boss = bodies.get(el.boss), X = x + hook[0] + dx - boss.dx, Y = y + hook[1] + dy - boss.dy, whole = Math.hypot(X, Y) || 1;
    if (strand.node.belt) {
      // A chain neither stretches nor shrinks: it hangs on the wheel, and what is over or short of it is behind the supervisor's plate.
      const from = clamp(whole - long, -RING.boss, RING.boss), tight = (whole - from) / long;
      return move(strand.node, `translate3d(${(boss.dx + (X / whole) * from).toFixed(2)}px, ${(boss.dy + (Y / whole) * from).toFixed(2)}px, 0px) rotate(${Math.atan2(Y, X).toFixed(4)}rad)${Math.abs(tight - 1) > 1e-4 ? ` scaleX(${tight.toFixed(4)})` : ""}`);
    }
    move(strand.node, `translate3d(${(boss.dx + (X / whole) * ROOT).toFixed(2)}px, ${(boss.dy + (Y / whole) * ROOT).toFixed(2)}px, 0px) rotate(${Math.atan2(Y, X).toFixed(4)}rad) scaleX(${(Math.max(0, whole - reach - GAP.line - ROOT) / long).toFixed(4)})`);
  }
  const wake = () => { beat ||= requestAnimationFrame(tick); };
  function tick(time) {
    const all = [...bodies.values()], dt = last ? clamp((time - last) / 1000, 0.001, 0.05) : 1 / 60, held = pull && bodies.get(pull.node), free = canAnimate();
    beat = 0;
    let busy = false, moving = false;
    if (held) {
      // The hand leads the block freely at first, then against more and more of a pull.
      const x = pull.dx + pull.x, y = pull.dy + pull.y, far = Math.hypot(x, y), by = far > 90 ? (90 + 150 * (1 - Math.exp((90 - far) / 150))) / far : 1;
      [held.vx, held.vy] = [(x * by - held.dx) / dt, (y * by - held.dy) / dt].map((v) => clamp(v, -1600, 1600));
      Object.assign(held, { held: true, dx: x * by, dy: y * by });
    }
    if (held && Math.hypot(held.vx, held.vy) > 2) moving = true; // once more, so a hand that stops lets go at no speed
    if (free) for (let i = 0, steps = Math.ceil(dt * 240); i < steps; i++) busy = sway(all, dt / steps);
    if (!busy) for (const body of all) if (!body.held && (!free || !held)) Object.assign(body, { dx: 0, dy: 0, vx: 0, vy: 0 });
    for (const body of all) hang(body);
    last = busy || moving ? time : 0; // at rest nothing asks for another frame
    if (last) wake();
  }
  // Another workspace, or linear, which lays the same nodes out as a page: nothing of the canvas may stay on them.
  function reset() {
    land();
    if (beat) cancelAnimationFrame(beat);
    beat = last = 0;
    pull?.node.classList.remove("held");
    pull = null;
    for (const node of placed.keys()) {
      sizes.unobserve(node);
      if (node.classList.contains("pod")) {
        dressed.delete(node);
        for (const desk of node.querySelectorAll(".desk")) desk.style.left = desk.style.top = "";
      }
      for (const name of ["left", "top", "width", "height", "transform"]) node.style[name] = "";
    }
    OfficeGears.prune();
    world.style.setProperty("--k", "");
    world.style.setProperty("--tu", "");
    world.style.setProperty("--su", "");
    world.style.setProperty("--au", "");
    order = [];
    placed.clear();
    bodies.clear();
    for (const { node } of strands.values()) OfficeGears.slack(node);
    strands.clear();
    el.wires.replaceChildren();
    world.style.transform = shown = "";
    hidePeek();
    for (const node of world.querySelectorAll("[data-detail]")) setAttr(node, "data-detail", null);
    for (const node of [world, el.boss]) for (const name of ["u", "R", "face", "say-w", ...Object.keys(inPlate(1, 1, PLATES.lead))]) node.style.setProperty(`--${name}`, "");
    world.removeAttribute("data-compact-text");
    oval = bounds = view = detail = null;
    text = textUnit = lastScaleK = lastScaleTu = lastArcTu = lastArcK = 0;
    compactText = false;
    owed = drawn = false;
  }

  // ---- the hand. On a block it draws that block out of its place; anywhere else it moves the whole floor.
  let pan = null, swallow = false;
  stage.addEventListener("pointerdown", (e) => {
    swallow = false;
    if (!visible() || !bounds || e.button || e.target.closest(".cam, .corner")) return;
    // The supervisor is taken by the ring; the buttons and the meetings under it are floor.
    const boss = el.boss.contains(e.target) && !e.target.closest("button") ? el.boss : null;
    const node = boss || e.target.closest(".pod, .room") || e.target.closest(".desk");
    pan = { id: e.pointerId, x: e.clientX, y: e.clientY, moved: false, node: bodies.has(node) ? node : null };
  });
  window.addEventListener("pointermove", (e) => {
    if (!pan || e.pointerId !== pan.id) return;
    const dx = e.clientX - pan.x, dy = e.clientY - pan.y;
    if (!pan.moved) {
      if (Math.hypot(dx, dy) <= DRAG) return;
      grab();
      Object.assign(pan, { moved: true, from: cam });
      const body = bodies.get(pan.node);
      if (body) { pull = { node: pan.node, dx: body.dx, dy: body.dy, x: 0, y: 0 }; pan.node.classList.add("held"); }
      hidePeek();
      stage.classList.add("panning");
      // Keeps the drag going over the conversation's frames and outside the window.
      stage.setPointerCapture?.(pan.id);
    }
    if (!pull) return moveTo({ k: pan.from.k, x: pan.from.x + dx, y: pan.from.y + dy }, true);
    Object.assign(pull, { x: dx / cam.k, y: dy / cam.k });
    wake();
  });
  const drop = (e) => {
    if (!pan || e.pointerId !== pan.id) return;
    swallow = pan.moved;
    if (pull) {
      const body = bodies.get(pull.node);
      if (body) body.held = false;
      pull.node.classList.remove("held");
      pull = null;
      wake();
    }
    pan = null;
    stage.classList.remove("panning");
    if (swallow) setTimeout(() => { swallow = false; }, 80); // no click follows a drag that ended elsewhere
  };
  window.addEventListener("pointerup", drop);
  window.addEventListener("pointercancel", drop);
  window.addEventListener("click", (e) => {
    if (!swallow) return;
    swallow = false;
    e.preventDefault();
    e.stopPropagation();
  }, true);
  stage.addEventListener("dragstart", (e) => on() && e.preventDefault());
  stage.addEventListener("wheel", (e) => {
    if (!visible() || !bounds || e.target.closest(".corner")) return; // a list in the corner scrolls by itself
    const pinch = e.ctrlKey || e.metaKey;
    e.preventDefault();
    grab();
    const r = stage.getBoundingClientRect(), unit = e.deltaMode === 1 ? 16 : 1;
    if (pinch) zoom(Math.exp(-clamp(e.deltaY * unit, -60, 60) * 0.01), e.clientX - r.left, e.clientY - r.top, true);
    else moveTo({ k: cam.k, x: cam.x - e.deltaX * unit, y: cam.y - e.deltaY * unit }, true);
  }, { passive: false });
  // WebKit reports a trackpad pinch as gesture events instead of a wheel with Ctrl held.
  let pinched = 1;
  stage.addEventListener("gesturestart", (e) => { if (visible()) { e.preventDefault(); grab(); pinched = 1; } });
  stage.addEventListener("gesturechange", (e) => {
    if (!visible() || !bounds) return;
    e.preventDefault();
    const r = stage.getBoundingClientRect();
    zoom(e.scale / pinched, e.clientX - r.left, e.clientY - r.top, true);
    pinched = e.scale;
  });
  stage.addEventListener("click", (e) => {
    if (view && on() && !e.target.closest(".desk, .pod, .zone, button, a, .cam, .corner")) wide();
  });
  // Tabbing to a desk outside the view brings it in; the browser's own scrolling would tear the world off the camera.
  stage.addEventListener("scroll", () => { if (on()) stage.scrollTop = stage.scrollLeft = 0; });
  stage.addEventListener("focusin", (e) => {
    if (!visible() || !bounds || !e.target.matches(":focus-visible") || e.target.closest(".cam, .corner")) return;
    const r = box(e.target), w = stage.clientWidth - covered(), h = stage.clientHeight;
    const x = r.x * cam.k + cam.x, y = r.y * cam.k + cam.y;
    const dx = clamp(0, 24 - x, w - 24 - x - r.w * cam.k), dy = clamp(0, 24 - y, h - 24 - y - r.h * cam.k);
    if (dx || dy) moveTo({ k: cam.k, x: cam.x + dx, y: cam.y + dy }, false);
  });
  // Whatever lies over the office has Escape first.
  const OVER = ["dialog[open]", ...[".ctx", ".side-popover", ".voice-menu", ".office-settings", ".office-usage", ".office-score"].map((cls) => `${cls}:not([hidden])`)].join(", ");
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented || !visible()) return;
    if (e.target.closest?.("input, textarea, select, [contenteditable], dialog, [role=menu]")) return;
    if (document.querySelector(OVER)) return;
    if (state.optimizedOpen || state.meetsOpen || state.restOf) {
      e.preventDefault();
      showCorner(null);
    } else if (view) wide();
  });
  // Before the click does what it does, which may draw the page anew.
  document.addEventListener("click", (e) => { if (on() && (state.optimizedOpen || state.meetsOpen || state.restOf) && !e.target.closest?.(".corner, .pod-more, .seat-more")) showCorner(null, false); }, true);
  const buttons = { out: () => zoom(1 / 1.25), fit: wide, in: () => zoom(1.25) };
  for (const button of $("cam")?.querySelectorAll("button") || []) button.addEventListener("click", buttons[button.dataset.cam]);

  // ---- a look without opening: rest the pointer on someone
  const peek = $("peek");
  let peekTimer = 0, peekKey = null;
  const KIND = { lead: () => L("组长", "Lead"), pro: () => L("专业员工", "Specialist"), review: () => L("评审", "Review") }; // what the form of a ring means
  function hidePeek() {
    clearTimeout(peekTimer);
    peekKey = null;
    if (peek) peek.hidden = true;
  }
  function drawPeek(node) {
    if (!node.isConnected || node.closest("[hidden]") || pan?.moved) return;
    if (node.matches(".seat-more")) {
      const rec = state.roomRecs.get(node.dataset.room);
      if (!rec?.crowdAll?.length) return;
      const folded = rec.crowdFolded || [];
      const alerts = folded.filter((m) => m.ask || m.own === "bad").map(({ d, name, info }) => [d?.role || name, info.word].filter(Boolean).join(" · "));
      const lines = rec.crowdAll.map(({ d, name, info }) => [d?.role || name, info.word].filter(Boolean).join(" · "));
      peek.replaceChildren(...[
        h("b", {}, `${rec.title.textContent || L("会议", "Meeting")} · ${L(`全部 ${rec.crowdAll.length} 人`, `All ${rec.crowdAll.length}`)}`),
        alerts.length && h("small", {}, `${L("收起中待处理", "Folded attention")}：${alerts.join("；")}`),
        ...lines.map((line) => h("small", {}, line)),
      ].filter(Boolean));
      peek.hidden = false;
      const r = node.getBoundingClientRect(), s = stage.getBoundingClientRect(), half = peek.offsetWidth / 2, high = peek.offsetHeight;
      const above = r.top - s.top - 10 - high >= 8;
      peek.style.left = `${clamp(r.left + r.width / 2 - s.left, half + 10, s.width - half - 10)}px`;
      peek.style.top = `${stage.scrollTop + (above ? r.top - s.top - 10 - high : Math.min(r.bottom - s.top + 10, s.height - high - 10))}px`;
      return;
    }
    const d = state.ctx?.desks.get(node.dataset.desk || node.dataset.key);
    if (!d) return;
    const word = node.dataset.desk ? state.seatRecs.get(node.dataset.key)?.word : state.deskRecs.get(d.key)?.mood?.word;
    const last = state.ctx.c.messages.findLast((m) => m.desk === d.key && m.kind !== "typing" && m.text);
    const linear = linearOffice(), rec = state.deskRecs.get(d.key), access = linear && { read: L("只读", "Read-only"), write: L("可写", "Writable") }[d.access];
    peek.replaceChildren(...[
      h("b", {}, d.role || deskName(d)),
      h("small", {}, [d.role && deskName(d), accountOf(d), cliOf(d), KIND[node.dataset.kind]?.(), access, word].filter(Boolean).join(" · ")),
      linear && h("small", {}, [rec?.led, L(`首次出现 ${fullTime(d.first_seen)}`, `First seen ${fullTime(d.first_seen)}`), L(`最近 ${fullTime(d.last_active)}`, `Last active ${fullTime(d.last_active)}`)].filter(Boolean).join(" · ")),
      linear && d.identity?.model_source === "unknown" && h("small", {}, UNKNOWN_MODEL_NOTE.trim()),
      last && h("p", {}, (isReport(last) ? gistOf(last, state.ctx) : plain(last.text)).slice(0, 160)),
    ].filter(Boolean));
    peek.hidden = false;
    const r = node.getBoundingClientRect(), s = stage.getBoundingClientRect(), half = peek.offsetWidth / 2, high = peek.offsetHeight;
    const above = r.top - s.top - 10 - high >= 8;
    peek.style.left = `${clamp(r.left + r.width / 2 - s.left, half + 10, s.width - half - 10)}px`;
    peek.style.top = `${stage.scrollTop + (above ? r.top - s.top - 10 - high : Math.min(r.bottom - s.top + 10, s.height - high - 10))}px`;
  }
  if (peek) {
    stage.addEventListener("pointerover", (e) => {
      const node = e.pointerType !== "touch" ? e.target.closest(".desk, .seat[data-desk], .seat-more") : null;
      const nextKey = node ? (node.matches(".seat-more") ? `more:${node.dataset.room}` : node.dataset.key) : null;
      if (nextKey === peekKey) return;
      hidePeek();
      if (!node || e.buttons) return;
      peekKey = nextKey;
      // A face without a name under it, or a meeting "+N" button, says at once who is inside.
      peekTimer = setTimeout(() => drawPeek(node), node.matches(".seat-more") || (node.matches(".worker") && !node.closest("[data-detail]")) ? 120 : 420);
    });
    stage.addEventListener("pointerleave", hidePeek);
    for (const type of ["pointerdown", "scroll", "focusout"]) stage.addEventListener(type, hidePeek);
    // Keyboard focus reveals meeting "+N" roster in either view, and desks in linear view.
    stage.addEventListener("focusin", (e) => {
      if (e.target.matches(".seat-more:focus-visible") || (linearOffice() && e.target.matches(".desk:focus-visible"))) {
        hidePeek();
        drawPeek(e.target);
      }
    });
  }

  // The stage takes another size: at once if it is a step, as when a column folds. While a border is dragged, the window's
  // or the conversation's, it is another size with every frame, and the picture as it stands only slides along; a closer or
  // farther camera, or another arrangement, waits until the size rests.
  let size = null, sizing = 0;
  const held = () => el.app?.classList.contains("resizing");
  const rest = () => {
    sizing = 0;
    if (visible() && state.bossRec && drawn && !held()) place();
  };
  new ResizeObserver(() => {
    const was = size, step = !sizing && !held();
    size = [stage.clientWidth, stage.clientHeight];
    clearTimeout(sizing);
    if (step || !was?.[0]) rest();
    else if (drawn && !view?.free) {
      grab();
      cam = { k: cam.k, x: cam.x + (size[0] - was[0]) / 2, y: cam.y + (size[1] - was[1]) / 2 };
      world.style.transform = shown = written(cam);
    }
    sizing = setTimeout(rest, 140);
  }).observe(stage);
  window.addEventListener("agentnave:resized", rest);
  document.fonts?.ready?.then(() => {
    if (!drawn || !visible()) return;
    for (const node of order) if (!isRoom(node)) twoLines(node);
    fitSeatCards();
  });
  return { on, place, reset, carry, follow, wide, zoom, au: () => arcUnit(Math.max(0.1, cam.k || 1)), tu: () => textUnit || text || TEXT[0], camera: () => ({ ...cam, view: !view ? "all" : view.scope ? "focus" : "free" }) };
})();

if (el.wires) {
  const layoutKey = "agentnave.office.layout";
  const choices = $("floor-layout").querySelectorAll("button");
  const choose = layout => {
    el.floor.dataset.layout = layout;
    el.office?.classList?.toggle("stage", layout === "orbit");
    for (const button of choices) setAttr(button, "aria-pressed", String(button.dataset.layout === layout));
  };
  choose(stored(layoutKey) === "linear" ? "linear" : "orbit");
  for (const button of choices) button.onclick = () => {
    if (button.dataset.layout === el.floor.dataset.layout) return;
    choose(button.dataset.layout);
    if (linearOffice()) for (const run of moving) run.cancel();
    if (state.chat) renderAll(state.chat);
    store(layoutKey, button.dataset.layout);
    el.office.scrollTop = 0;
    layoutRooms();
    drawWires();
  };
}
