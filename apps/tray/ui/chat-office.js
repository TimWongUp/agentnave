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
// The ring around someone is their state (chat.css, by data-tone), a mark within it what they are.
const ringFrame = () => svg("svg", { class: "frame", viewBox: "-100 -100 200 200", "aria-hidden": "true" },
  svg("circle", { class: "line", r: "99", pathLength: "360" }), svg("circle", { class: "mark", r: "95", pathLength: "144" }));
// Where the pointer is on somebody: one plain shape that stands still under all they are drawn with, out to the tips of their
// teeth. Nothing that moves, no figure and no text takes the pointer (chat.css), so it never changes while the hand rests.
const hitArea = () => svg("svg", { class: "hit", "aria-hidden": "true" }, svg("path", { class: "whole" }), svg("path", { class: "band" }), svg("path", { class: "ends" }));
// Its own box holds all of the shape: `box` is [left, top, width, height] around the middle, which lies at `x`, `y` of the parent.
function fitArea(area, box, x, y) {
  setAttr(area, "viewBox", box.map((v) => v.toFixed(1)).join(" "));
  Object.assign(area.style, { left: `calc(${x} + ${box[0].toFixed(1)}px)`, top: `calc(${y} + ${box[1].toFixed(1)}px)`, width: `${box[2].toFixed(1)}px`, height: `${box[3].toFixed(1)}px` });
}
const circlePath = (r, x = 0, y = 0) => `M${(x + r).toFixed(1)} ${y.toFixed(1)}a${r} ${r} 0 1 1 ${-2 * r} 0a${r} ${r} 0 1 1 ${2 * r} 0Z`;

// Model & effort curved along the upper inner arc of a supervisor or layer-2 disc (static SVG, never rotates with gears).
let arcSeq = 0;
const ARC_RIM_GAP = 2.4; // between glyph cap/ascender top (incl. AA) and innermost ring/gear edge, in units of the text
const ARC_ASCENDER = 0.77; // rendered glyph ascender + AA height above SVG baseline as a share of fontPx
const ARC_FOOT = 0.08; // and how far under it the glyphs reach there
const ARC_SPEC = {
  // Innermost visible rim radius in disc coordinates (R=144 for layer-2, R=232 for boss):
  // - plain direct: the inner edge of the rim around it (137.0)
  // - lead/review with .frame .mark: r=94.2 inner edge (135.1)
  // - pro with dotted .frame .mark (stroke 1.7): 134.4
  // - boss inner white ring: 229.2
  lead: {
    R: 144, rim: 137.0,
    markRim: { lead: 135.1, review: 135.1, pro: 134.4 },
    outer: 134, maxSpan: (83 * Math.PI) / 180, less: (4.6 * Math.PI) / 180,
  },
  boss: { R: 232, rim: 229.2, outer: 224, maxSpan: (69 * Math.PI) / 180, less: 0 },
};
// How far to either side of noon the words may go (0173-office-themes.md has what was measured). In a wheel they end before the
// mark at three or nine o'clock, which grows with the text: from the largest of an ordinary floor on by `less` for each unit. On
// the dial they end before what stands on the desks of the hosts.
const arcReach = (kind, u) => ARC_SPEC[kind].maxSpan - ARC_SPEC[kind].less * Math.max(0, u - 2.35);
const ARC_SPARE = 0.06; // the line goes on a little past them: a letter whose middle is off its end is not drawn
function arcRim(kind, markKind = "") {
  const spec = ARC_SPEC[kind];
  return spec.markRim?.[markKind] || spec.rim;
}
const arcRadius = (kind, u, markKind = "") => arcRim(kind, markKind) - (ARC_RIM_GAP + ARC_ASCENDER * 12) * u;
function arcPathD(r, span, centerAbove = 0) {
  const x = (r * Math.sin(span)).toFixed(2), y = ((centerAbove ? r : -r) * Math.cos(span) - centerAbove).toFixed(2);
  return `M${-x} ${y}A${r.toFixed(2)} ${r.toFixed(2)} 0 0 ${centerAbove ? 0 : 1} ${x} ${y}`;
}
function linkArc(path, tp) {
  const id = `arc-m-${++arcSeq}`;
  path.setAttribute("id", id);
  tp.setAttribute("href", `#${id}`);
  tp.setAttributeNS?.("http://www.w3.org/1999/xlink", "xlink:href", `#${id}`);
}
function arcLine(attrs = {}) {
  const path = svg("path", {});
  const tp = svg("textPath", { ...attrs, startOffset: "50%", "text-anchor": "middle" });
  linkArc(path, tp);
  return { path, tp, nodes: [svg("defs", {}, path), svg("text", {}, tp)] };
}
function arcFrame(kind) {
  const { R, outer, maxSpan } = ARC_SPEC[kind], { path, tp, nodes } = arcLine();
  path.setAttribute("d", arcPathD(outer - 16, maxSpan));
  const node = svg("svg", { class: "arc-meta", viewBox: `${-R} ${-R} ${2 * R} ${2 * R}`, "aria-hidden": "true" }, ...nodes);
  node.dataset.arcKind = kind;
  return { node, path, tp, kind, model: "", effort: "" };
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
const seatWidth = (s, font) => measureArcPx(s, font) + s.length * 0.01 * font; // on a rim and at a table letters stand .01em further apart (chat.css)
// What the rim says: the model and, right after it, the effort. Where that is too long fast goes first, then the end of the model
// as far as it has to, and never the effort. Part of a version would be another's, so a number is there in one piece or not at all.
// It ends at a word, unless that leaves one word alone or less than half of what there is room for: "Claude…" is any of them.
function fitArcMeta(model, effort, maxPx, fontPx) {
  const level = effort.replace(/(?:^| · )fast$/, ""), fits = (text) => seatWidth(text, fontPx) <= maxPx;
  const whole = [effort, level].map((tail) => [model, tail].filter(Boolean).join(" · ")).find(fits);
  if (whole != null) return whole;
  const all = letters(model), tail = level && ` · ${level}`;
  for (let n = all.length - 1; n > 0; n--) {
    const part = all.slice(0, n).join(""), kept = (/[\d.]/.test(all[n]) ? part.replace(/\d[\d.]*$/, "") : part).replace(/[\s.-]+$/, "");
    if (!kept || !fits(`${kept}…${tail}`)) continue;
    const words = /[\s_/-]/.test(model[kept.length]) ? kept : kept.replace(/[\s_/-]+[^\s_/-]*$/, "");
    return `${/[\s_/-]/.test(words) && words.length * 2 >= kept.length ? words : kept}…${tail}`;
  }
  return fits(level) ? level : "";
}
// At a table a model too long for its place is cut short at a word, if it can be.
function cutArcModel(model, maxPx, fontPx, breaks) {
  const fits = (part) => seatWidth(`${part}…`, fontPx) <= maxPx;
  for (const { index } of [...model.matchAll(breaks)].reverse()) {
    const part = model.slice(0, index).trimEnd();
    if (part && fits(part)) return `${part}…`;
  }
  const cut = letters(model);
  while (cut.length > 1 && !fits(cut.join("").trimEnd())) cut.pop();
  return cut.length > 1 ? `${cut.join("").trimEnd()}…` : "";
}
// The upper line is the shorter arc. Keep the hyphen with the preceding word and
// balance by measured width. If no pair fits, leave the longest whole prefix above.
const SEAT_FONT = 11; // .stage .seat .card text in chat.css
function seatLines(model, font, middle, upper, lower) {
  const width = (s) => seatWidth(s, font);
  if (width(model) <= middle) return [model];
  let best, gap = Infinity, prefix;
  for (const { index } of model.matchAll(/[ -]/g)) {
    const first = model.slice(0, index + 1).trimEnd(), rest = model.slice(index + 1).trimStart();
    if (!first || !rest) continue;
    const a = width(first);
    if (a > upper) break;
    prefix = [first, rest];
    // At equal visual balance keep the version with its family (GPT-6.3- / Astra).
    const b = width(rest), difference = Math.round(Math.abs(a - b) * 12 / font);
    if (b <= lower && difference <= gap) {
      best = prefix;
      gap = difference;
    }
  }
  if (best) return best;
  // A single unbreakable word can only be elided on its own line.
  const [first, rest] = prefix || ["", model];
  const last = cutArcModel(rest, first ? lower : middle, font, /[ -]/g);
  return first ? [first, last] : [last];
}
// Each wheel for itself, however long what another says.
function syncArc(arcs, u) {
  for (const arc of arcs) {
    const r = arcRadius(arc.kind, u, arc.markKind), reach = arcReach(arc.kind, u), shown = fitArcMeta(arc.model, arc.effort, 2 * r * reach, 12 * u);
    setAttr(arc.path, "d", arcPathD(r, reach + ARC_SPARE));
    setText(arc.tp, shown);
    setAttr(arc.node, "data-empty", shown ? null : "");
  }
}
// Where a name may go on in a second line, best first: after a dot, then at a space, then between two words, and only if
// nothing else will do within one; never so that a single character stands alone. Of those alike, the evenest.
let wordsOf, lettersOf;
// What is read as one character stays in one piece: an emoji of several, a letter and its accent.
function letters(text) {
  lettersOf ??= typeof Intl === "object" && Intl.Segmenter ? new Intl.Segmenter("zh", { granularity: "grapheme" }) : null;
  return lettersOf ? Array.from(lettersOf.segment(text), ({ segment }) => segment) : [...text];
}
// Where a word begins. Characters on their own are taken for a word by twos, and the last of an odd number goes with what is
// before it: 组员, 办公室.
function wordStarts(text) {
  wordsOf ??= typeof Intl === "object" && Intl.Segmenter ? new Intl.Segmenter("zh", { granularity: "word" }) : null;
  const starts = new Set();
  let first = null;
  for (const { segment, index } of wordsOf?.segment(text) || []) {
    const single = /^\p{Script=Han}$/u.test(segment);
    if (single && first != null) { first = null; continue; }
    if (!single && first != null) starts.delete(first);
    starts.add(index);
    first = single ? index : null;
  }
  if (first != null) starts.delete(first);
  return starts;
}
// A number is read as one: "#768" is never broken, and is parted from the "PR" before it only if nothing better will do.
const inNumber = (before, next) => /[#＃]\d*$/.test(before) && /^\d/.test(next);
function nameBreaks(text, measure) {
  const starts = wordStarts(text), all = [];
  let i = 0;
  for (const char of letters(text).slice(0, -1)) {
    i += char.length;
    const a = text.slice(0, i).trim(), b = text.slice(i).trim(), next = text[i];
    if (!a || !b || char === " " || /[·、，,.)）\]】/\-]/.test(next) || inNumber(text.slice(0, i), next)) continue;
    const latin = /[A-Za-z0-9]/.test(char) && /[A-Za-z0-9]/.test(next);
    const rank = char === "·" ? 0 : /\b(?:PR|MR|issue)$/i.test(a) && /^[#＃]\d/.test(b) ? 3 : next === " " ? 1 : latin ? 4 : !starts.size || starts.has(i) || /[/\-]/.test(char) ? 2 : 3;
    const wa = measure(a), wb = measure(b);
    all.push({ lines: [a, b], widths: [wa, wb], rank: rank + (Math.min(letters(a).length, letters(b).length) < 2 ? 5 : 0), off: Math.abs(wa - wb) + (wa < wb ? 0.5 : 0) });
  }
  return all.sort((a, b) => a.rank - b.rank || a.off - b.off);
}
// The disc behind a figure carries its character's colour; chat.css mixes it into either ground.
const DISC = { claude: "#ffd0bb", codex: "#ded7ff", gemini: "#c9e0ff", grok: "#ecd2fb", deepseek: "#bdd2fb", glm: "#bfeed8",
  kimi: "#dfe3ee", minimax: "#ffbfd0", qwen: "#dacdfb", hunyuan: "#bfe9fd", doubao: "#fde09a", muse: "#ffc8cd" };
const FAMILY_DISC = { gpt: "codex" };
function paintDisc(node, char) {
  const family = /^@([^@]+)@/.exec(char)?.[1] || char;
  node.style?.setProperty?.("--disc", DISC[FAMILY_DISC[family] || family] || "var(--line-strong)");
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
// The supervisor's furniture: the theme's own where it has any, and else that of the host they work in. One without a desk of its own has
// the theme's (office-look.js). The laptop is the host's in either.
function dressBossSet(rec, host) {
  const set = BOSS_SET[host] || "", own = OfficeLook.desk(rec.plain, true, rec.ownChair), suite = own ? "own" : set;
  if (rec.bossSuite !== suite) {
    if (!own) rec.chair.src = ART.url(`office/${set ? `boss-chair-${set}` : "chair"}.webp`);
    if (!own && set) rec.desk.src = ART.url(`office/boss-desk-${set}.webp`);
    if ((suite === "own") !== (rec.bossSuite === "own")) {
      const [chair, other] = own ? [rec.ownChair, rec.chair] : [rec.chair, rec.ownChair];
      rec.scene.insertBefore(chair, other);
      other.remove();
    }
    rec.front?.replaceChildren(own || !set ? rec.plain : rec.desk, rec.laptop);
    rec.bossSuite = suite;
  }
  if (rec.bossSet === set) return;
  rec.bossSet = set;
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

// Drawn by the theme, in the box of the pictures (OfficeLook.desk).
const drawnDesk = () => svg("svg", { class: "l-desk", viewBox: "0 0 399 200", "aria-hidden": "true" });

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
    rec.desk = h("img.l-desk", { alt: "", draggable: "false" });
    rec.plain = drawnDesk();
    rec.ownChair = svg("svg", { class: "l-chair", viewBox: "0 0 266 266", "aria-hidden": "true" });
    rec.laptop = Laptop.create(rec.lid);
    rec.arc = arcFrame("boss");
    rec.front = h("div.front");
    rec.scene = h("div.scene", {}, rec.portrait, rec.chair, rec.front);
  }
  OfficeLook.strip(el.boss);
  const ring = linearOffice() ? [] : [h("i.boss-ring"), rec.arc.node];
  // linear lists the meetings under the supervisor; the canvas has them in its corner
  rec.meetsSec = h("div.side-sec", { hidden: true });
  rec.meets = h("div.boss-side", { hidden: true }, rec.meetsSec);
  rec.zoneName = h("span.zone-name", {}, linearOffice() ? L("主管", "Supervisor") : L("主管办公室", "Supervisor’s office"));
  el.boss.replaceChildren(
    h("h2.zone-h", {}, rec.zoneName, rec.state),
    (rec.row = h(
      "div.boss-row",
      {},
      h("div.boss-mid", {}, ...ring, rec.scene, h("div.label", {}, rec.cli, rec.st)),
      rec.meets,
    )),
  );
  // The supervisor stands for everything that goes on here.
  el.boss.onclick = () => openScope({ kind: "all" }, el.boss);
  // On the canvas they can be gone to like anyone else there; linear shows them as a part of the page.
  const canvas = !linearOffice();
  setAttr(el.boss, "tabindex", canvas ? "0" : null);
  setAttr(el.boss, "role", canvas ? "button" : null);
  el.boss.onkeydown = (e) => {
    if (!canvas || e.target !== el.boss || !["Enter", " "].includes(e.key)) return;
    e.preventDefault();
    if (!e.repeat) el.boss.click();
  };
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
    const itemLabel = typeof AN !== "undefined" && AN.groupLabel ? AN.groupLabel(item) : item.label;
    if (item.status === "linked" && item.group) {
      const prefix = L(`接手自 ${itemLabel}「`, `Taken over from ${itemLabel} "`), suffix = L("」", '"');
      parts.push({ prefix, title: item.title, suffix, text: `${prefix}${item.title}${suffix}`, group: item.group, at });
    } else if (item.status === "cleaned") {
      parts.push({ text: L("接手自原工作区（已清理）", "Taken over from cleaned workspace"), at });
    }
  }
  for (const item of c.handoff_to || []) {
    const at = AN.at(item.claimed_at);
    const itemLabel = typeof AN !== "undefined" && AN.groupLabel ? AN.groupLabel(item) : item.label;
    if (item.status === "marked") {
      parts.push({ text: L("已标为已接手", "Marked as taken over"), at });
    } else if (item.status === "claimed") {
      parts.push({ text: L(`已由 ${itemLabel} 接手`, `Taken over by ${itemLabel}`), at });
    } else if (item.status === "linked" && item.group) {
      const prefix = L(`已由 ${itemLabel}「`, `Taken over by ${itemLabel} "`), suffix = L("」接手", '"');
      parts.push({ prefix, title: item.title, suffix, text: `${prefix}${item.title}${suffix}`, group: item.group, at });
    } else if (item.status === "cleaned") {
      parts.push({ text: L(`已由 ${itemLabel} 接手（已清理）`, `Taken over by ${itemLabel} (cleaned)`), at });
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
  const nodes = [h("span.fh-app", {}, (typeof AN !== "undefined" && AN.groupLabel ? AN.groupLabel(c) : c.label) || "")];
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
  if (rec.zoneName) setText(rec.zoneName, linearOffice() ? L("主管", "Supervisor") : L("主管办公室", "Supervisor’s office"));
  setAttr(el.boss, "data-mood", mood);
  setText(rec.cli, typeof AN !== "undefined" && AN.groupLabel ? AN.groupLabel(c) : c.label);
  setText(rec.st, statusText);
  if (!linearOffice()) OfficeLook.wear(el.boss);
  const effort = holder.effort || (holder.current && holder.host === c.host ? c.boss_effort : "") || "";
  const named = model ? deskParts({ identity: { provider: holder.host, model, model_short: model }, effort }) : { name: "", effort: "" };
  renderBossState(rec, named.name, named.effort);
  if (rec.arc) {
    rec.arc.model = named.name || "";
    rec.arc.effort = named.name ? named.effort || "" : "";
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
        sub: `${roundText(r)} · ${(AN.plural ? AN.plural(r.seats.length, "{count} 位参会", "{count} seat", "{count} seats") : L(`${r.seats.length} 位参会`, r.seats.length === 1 ? "1 seat" : `${r.seats.length} seats`))}`,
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
// What stands under a figure in a wheel: the name of the work, never the model, which has the rim. Without a name it is the
// opening of the first brief, less its list or heading marks and the clause that tells them who they are; without that, a number.
const BRIEF_MARKS = /^(?:(?:#{1,6}|>|[-*+]|\d+[.)])\s+)+/;
const BRIEF_ROLE = /^(?:你是(?!否)|You are (?:an?|the) ).*?(?:[，。；：！]|[,.;:!](?=\s|$))\s*/i;
function deskTitle(d) {
  if (d.role) return d.role;
  const line = plain(d.brief).replace(BRIEF_MARKS, "").trim();
  return line.replace(BRIEF_ROLE, "") || line || `${L("未命名", "Untitled")}${d.identity?.numbered ? ` #${d.identity.ordinal}` : ""}`;
}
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
function deskArt(rec, d, compact) {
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
    rec.arc = arcFrame("lead");
    rec.front = h("div.front", {}, (rec.desk = drawnDesk()),
      img("l-desk", MUGS[idx % MUGS.length]),
      img("l-desk", PLANTS[Math.floor(idx / MUGS.length) % PLANTS.length]), Laptop.create(rec.lid));
    rec.scene = h("div.scene", {}, img("l-chair", "chair"), rec.front);
  }
  if (rec.scene.parentNode !== rec.el) {
    rec.el.insertBefore(rec.scene, rec.label);
    rec.el.prepend((rec.hit ||= hitArea()), (rec.frame ||= ringFrame()), rec.arc.node);
  }
  OfficeLook.desk(rec.desk);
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
  deskArt(rec, d, compact);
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
  const { name: bare, effort } = deskParts(d), title = compact ? d.role : deskTitle(d);
  setText(rec.model, bare);
  setText(rec.word, effort);
  setHidden(rec.effort, !effort);
  if (rec.arc && !compact) {
    rec.arc.model = d.identity ? deskParts({ ...d, identity: { ...d.identity, numbered: false } }).name : bare; // the number is on the hover card
    rec.arc.effort = effort || "";
    rec.arc.markKind = deskKind || "";
  }
  setText(rec.cliText, cliOf(d));
  const isLead = !rec.lead.hidden;
  const shownRole = d.role && isLead && AN.stripRolePrefix ? AN.stripRolePrefix(d.role, ["组长", "Lead"]) : title || "";
  setText(rec.role, shownRole);
  setAttr(rec.role, "title", title || null);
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
    [deskName(d), cliOf(d), accountOf(d), title, ...tags.filter((n) => !n.hidden).map((n) => n.textContent), s.word, led, L("查看对话", "view conversation")].filter(Boolean).join(L("，", ", ")),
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
// part on it. The table rolls on a small wheel under it (OfficeGears.bench); what both are made of is the theme's.
function createRoom(r) {
  const moreText = h("span.n");
  const rec = {
    id: r.id,
    title: h("span.zone-title"),
    state: h("span.r"),
    count: h("b.room-n"), // answers that wait for the supervisor
    table: h("i.table", { "aria-hidden": "true" }),
    bench: svg("svg", { class: "bench", "aria-hidden": "true" }),
    moreText,
    more: h("button.room-more", { type: "button", hidden: true }, moreText), // how many are not at the table, on the small wheel: that turns under it, the number never does
    scene: h("div.mscene"),
    slots: [], // who sits where
    crowdAll: null,
    crowdFolded: null,
  };
  rec.el = h("section.zone.room", { role: "button", tabindex: "0" },
    hitArea(), rec.more, rec.table, h("h2.zone-h", {}, rec.title, h("span.room-at", {}, rec.state, rec.count)), rec.scene);
  const open = (event) => {
    if (event?.target?.closest?.(".room-more")) {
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
    const nm = arcLine({ class: "seat-nm" }), next = arcLine({ class: "seat-next" }), plate = arcLine({ class: "plate" });
    const card = svg("svg", { class: "card", "aria-hidden": "true" }, ...nm.nodes, ...next.nodes, ...plate.nodes);
    seat = { say: h("span.say", { "aria-hidden": "true" }), card, nm, next, plate };
    seat.el = h("div.seat", {}, seat.say, img("l-chair", "chair"), card);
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
// Whoever sits at a meeting comes or goes part by part: as a whole they would leave the layers of the scene, where the table
// is over the figure and the name over the table.
function fadeSeat(seat, on) {
  let last = null;
  for (const part of seat.children) {
    if (part.classList.contains("fig") && seat.classList.contains("empty")) continue;
    last = moves(part.animate([{ opacity: on ? 0 : 1 }, { opacity: on ? 1 : 0 }], { duration: ROOM_FADE_MS, easing: ROOM_FADE_EASE, fill: on ? "none" : "forwards" }));
  }
  return last;
}
// Someone takes another's place, or one goes: the one fades out where they were and the other in.
function swapFade(scene, { pos, ghost }, arrivingEl) {
  if (arrivingEl) {
    if (pos.left) arrivingEl.style.left = pos.left;
    if (pos.top) arrivingEl.style.top = pos.top;
    for (const [v, val] of pos.vars) if (val) arrivingEl.style.setProperty(v, val);
  }
  if (!ghost || typeof scene.animate !== "function") return;
  scene.append(ghost);
  const drop = () => { ghost.remove(); OfficeGears.level(scene.bench?.host); }; // level to the last, and then nothing turns it any more
  fadeSeat(ghost, false).finished.then(drop, drop);
  if (arrivingEl) fadeSeat(arrivingEl, true);
}
function updateRoom(rec, r, ctx) {
  const sel = activeSelection(), tone = roomTone(r), over = state.closing.has(r.id);
  const crowded = r.seats.length >= OfficeGears.CROWD_AT;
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
    return { seat, d, absent, own, ask: asking, run: !absent && own === "run", done: !absent && own === "done", tone: seatTone, info, name, role: absent ? info.word : d?.role || "", lastAt };
  });
  rec.el.cards = seatMeta; // what the table has to have room for, whoever is seen at it
  const roundNum = r.round?.number || 1;
  const stateLabel = crowded && r.status === "running"
    ? L(`第 ${roundNum} 轮 · 已作答 ${answered}/${r.seats.length}`, `Round ${roundNum} · ${answered}/${r.seats.length} replied`)
    : roundText(r);
  const quietRoom = !liveRoom(r);
  setText(rec.state, stateLabel);
  setText(rec.count, tone === "ask" ? String(r.pending_review) : tone === "bad" ? "!" : "");
  setAttr(rec.el, "data-tone", tone);
  setAttr(rec.el, "data-busy", r.status === "running" && seatMeta.some(({ run }) => run) ? "" : null); // someone is at their answer: only then does the table rock
  const nodes = [rec.bench], said = [], before = rec.slots;
  const { slots } = OfficeGears.crowdPick(seatMeta.map((m) => ({ key: m.seat.seat, ask: m.ask, run: m.run, done: m.done, lastAt: m.lastAt })), before);
  const byKey = new Map(seatMeta.map((m) => [m.seat.seat, m])), visible = slots.map((key) => byKey.get(key)), here = new Set(slots);
  rec.slots = slots;
  rec.crowdAll = crowded ? seatMeta : null;
  rec.crowdFolded = crowded ? seatMeta.filter((m) => !here.has(m.seat.seat)) : null;
  if (!crowded && state.restOf === `room:${r.id}`) state.restOf = null;
  // Whoever goes fades out where they are; who comes in their stead has the same place at once.
  const seatEl = (key) => state.seatRecs.get(`${r.id}|${key}`)?.el;
  const leaving = before.map((key, i) => (here.has(key) ? null : { el: seatEl(key), next: before.length === slots.length || !before.includes(slots[i]) ? slots[i] : null })).filter((one) => one?.el);
  for (const one of leaving) {
    const { el } = one;
    one.pos = { left: el.style.left, top: el.style.top, vars: ["--tilt", "--say-x", "--sy", "--near"].map((v) => [v, el.style.getPropertyValue(v)]) };
    one.ghost = null;
    if (canAnimate() && el.isConnected && typeof el.cloneNode === "function") {
      one.ghost = el.cloneNode(true);
      // A seat may come back before its fading copy is gone.
      const paths = one.ghost.querySelectorAll(".card path");
      one.ghost.querySelectorAll(".card textPath").forEach((tp, i) => linkArc(paths[i], tp));
      one.ghost.classList.add("seat-ghost");
      one.ghost.setAttribute("aria-hidden", "true");
      one.ghost.removeAttribute("data-desk");
    }
    el.style.left = ""; // no place any more
  }
  for (const { seat, d, absent, tone: sTone, info, name, role } of visible) {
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
    dress(s, d ? deskChar(d) : "default", s.el, s.card);
    setSay(s.say, quiet || over || quietRoom ? "" : word, !quietRoom && busy);
    // the model's name and their part only; the card on hover has the rest
    s.model = name;
    s.role = role;
    said.push([d?.role, name, word].filter(Boolean).join(L(" ", " ")));
    nodes.push(s.el);
  }
  if (crowded && rec.crowdFolded?.length > 0) {
    const folded = rec.crowdFolded;
    const allLines = seatMeta.map(({ d, name, info }) => [d?.role || name, info.word].filter(Boolean).join(" · "));
    const alerts = folded.filter((m) => m.ask || m.own === "bad").map(({ d, name, info }) => [d?.role || name, info.word].filter(Boolean).join(" · "));
    const tip = [
      r.status !== "running" && L(`共 ${seatMeta.length} 人`, `${seatMeta.length} in all`), // while it runs the title says so
      alerts.length && `${L("待处理", "Needs attention")}：${alerts.join("；")}`,
      ...allLines,
    ].filter(Boolean).join("\n");
    setText(rec.moreText, `+${folded.length}`);
    setAttr(rec.more, "data-long", folded.length > 9 ? "" : null);
    setAttr(rec.more, "data-room", r.id);
    setAttr(rec.more, "aria-expanded", String(state.restOf === `room:${r.id}`));
    setAttr(rec.more, "title", tip);
    setAttr(
      rec.more,
      "aria-label",
      L(`其余 ${folded.length} 位参会者，全部 ${seatMeta.length} 人：${allLines.join("；")}`, `${folded.length} more attendees, all ${seatMeta.length}: ${allLines.join("; ")}`),
    );
    setHidden(rec.more, false);
    for (const { d, name, info } of folded) said.push([d?.role, name, info.word].filter(Boolean).join(" "));
  } else {
    setHidden(rec.more, true);
    setAttr(rec.more, "aria-expanded", "false"); // the wheel under it is drawn by this (office-look.css)
  }
  setAttr(
    rec.el,
    "aria-label",
    L(`会议室 ${r.title}，${stateLabel}，${tone === "ask" ? `${r.pending_review} 份回答等待审核，` : ""}${said.join("；")}，会议记录 ${r.board ?? 0} 条，查看会议`,
      `Meeting room ${r.title}, ${stateLabel}, ${tone === "ask" ? `${r.pending_review} answers to review, ` : ""}${said.join("; ")}, ${r.board ?? 0} notes, view meeting`),
  );
  reconcile(rec.scene, nodes);
  for (const one of leaving) swapFade(rec.scene, one, one.next && seatEl(one.next));
  OfficeGears.level(rec.table);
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
const DESK_LEGS = 0.42; // how far to its sides they begin
const SOLE = 0.668; // and where shoes and the wheels of a chair do, whoever sits there (measured from rendered pixels)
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
    rooms.map((r) => [r.id, state.roomRecs.get(r.id)?.slots, r.seats.length]),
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

// Who is at the other end of each one's line: the supervisor, or a member's lead.
const routes = new Map();
function drawWires(quiet = false) {
  if (Orbit?.on()) return Orbit.place(quiet);
  routes.clear();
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
  fresh.forEach((m, i) => {
    if (isReport(m)) return; // each member's own result has come back already
    let dest;
    if (m.thread?.kind === "room") dest = state.roomRecs.get(m.conversation)?.el;
    else {
      const desk = state.deskRecs.get(m.desk)?.el;
      const pod = desk?.closest(".pod");
      dest = pod && !ctx.channels.owner.get(m.id) ? pod : desk;
    }
    const other = routes.get(dest);
    if (!other) return;
    const outgoing = isSender(m);
    const kind = m.kind === "approval" ? "ask" : m.status === "failed" ? "failed"
      : m.kind === "steer" || m.kind === "forward" ? "forward" : outgoing ? "dispatch" : "return";
    Orbit.carry(kind, outgoing ? other : dest, outgoing ? dest : other, i * 160);
  });
}

// ---------------------------------------------------------------- orbit: the floor plan
// Orbit is an open floor: #office is the stage and #floor the world under its camera. The supervisor's ring has its
// middle at 0,0; meetings sit above it, with the remaining places shared by desks and leads
// (ChatSwarm.positions and ring), each in a ring of their own, and a lead's members stand around it as wheels in its mesh
// (OfficeGears.team). The theme has no part in any of this.
const RING = { boss: 232, case: 44, lead: 144 }; // px in the world: radii, and the case of the supervisor's dial around theirs
const GAP = {
  blocks: 19, boss: 44, tight: { blocks: 19, boss: 36 }, // between two wheels, or one and the supervisor's dial; `tight`: with many
  rest: 34, // and over the line that says nobody is there
};
const FIT = 1.35; // the overview never shows the floor larger than this
const SLIM = [3.19, 3.5]; // the sizes of text between which a figure gets slimmer
const FIGURE = 2 / 3; // how wide a figure is in its scene (chat.css, .scene > .fig); one at a meeting is as large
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
function inPlate(R, u, { lines, linesMaxU = 99, most, end, off = 0.012, arc = false, arcTop = 10, arcGap = 3, arcSlope = 15, arcMaxU = 3.35, minLine2 = 0, slim = 0, bias = 0.35, rows, free }) {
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
  // On the fullest floors, where the text is largest, the figure gives a little of its size as well.
  const scene = baseScene * (1 - slim * Math.min(1, Math.max(0, (u - SLIM[0]) / (SLIM[1] - SLIM[0]))));
  const top = baseTopHair - HAIR * scene, foot = DESK_FOOT * scene;
  let name = top + foot + off * wide;
  if (minLine2) {
    const spanU = rows.reduce((a, b) => a + b) - 2, half = (minLine2 * u) / 2;
    name = Math.min(name, R + Math.sqrt(Math.max(0, free * free - half * half)) - spanU * u);
  }
  const chords = rows ? Object.fromEntries(rows.map((_, i) => {
    const y = name - R + (rows.slice(0, i + 1).reduce((a, b) => a + b) - 2) * u;
    return [`line${i + 1}`, 2 * Math.sqrt(Math.max(0, free * free - y * y))];
  })) : {};
  return { scene, top, foot, name, ...chords, say: Math.max(0.018 * wide, top + HAIR * scene - 20 * u) };
}
// As much of a name as goes into `most`, and three dots.
function cutShort(part, most, measure) {
  const cut = letters(part);
  while (cut.length > 1 && measure(`${cut.join("")}…`) > most) cut.pop();
  const kept = cut.join(""), whole = inNumber(kept, part.slice(kept.length)) ? kept.replace(/[#＃]\d*$/, "") : kept; // part of a number would be another's
  return `${(whole.trim() ? whole : kept).trimEnd()}…`;
}
// A member's name is one line under the chin (chat.css, .worker .label), `low` below the middle of their round: what goes in there
// within `r`, whose teeth begin right outside, and otherwise its beginning. The whole of it is in the card and the panel.
const UNDER_CHIN = { r: 43, low: 30.5 };
function underChin(text, measure) {
  const most = 2 * Math.sqrt(UNDER_CHIN.r ** 2 - UNDER_CHIN.low ** 2);
  return measure(text) <= most ? text : cutShort(text, most, measure);
}
// The name in a wheel has what is left between the soles and the rim to itself, and stands a little above the middle of it,
// where the round is wider. In units of the text: one line under the other, where the ink of a line begins and ends in it, and
// the air it keeps to the soles; `pad` is what its corners keep to the innermost line of the wheel, and `air` what a figure does that is lifted.
const NAME = { row: 14.2, from: 1.2, to: 13.1, corner: 12.2, clear: 2, pad: 2.02, share: 0.42, give: 3, air: 2.3 };
// The same with its lines `by` (0 to 1) of the way nearer to each other and to the soles, before a name is cut short. What they
// keep to the rim stays; and closer than this the outline of one line would lie on the other.
const closer = (by) => ({ ...NAME, row: NAME.row - by, from: NAME.from - by / 2, to: NAME.to - by / 2, corner: NAME.corner - by / 2, clear: NAME.clear - by });
// How far up a figure can go until what is highest on it, a spark over the head or horns and ears to its sides, is `r` from the
// middle of the wheel.
const headroom = (r, { scene, top }) => Math.min(...[[0.08, HAIR], [0.17, 0.056]].map(([x, y]) => top + y * scene - RING.lead + Math.sqrt(Math.max(0, r ** 2 - (x * scene) ** 2))));
// The same under the model along the upper rim, for text of size u. Three units stay between the two, and two where everyone is so
// small that a horn or an ear moves by less. Below 0 the model lies on their heads.
const underModel = (at, kind, u) => headroom(arcRadius("lead", u, kind) - (ARC_FOOT * 12 + Math.min(3, Math.max(2, 10 / u - 1.1))) * u, at);
// How far to a side a name between the legs of the desk may reach: under a model right up to them.
const betweenLegs = (scene, u, near) => (near ? 0.425 * scene - 0.5 * u : DESK_LEGS * scene - 2 * u);
// Whether there is room for the model over a head and a name of LEAST characters under the soles. That is asked of all wheels
// at once and not of each name: so everyone's model is shown, or, in the very smallest window or on the very fullest floor, nobody's.
const LEAST = 4.01;
function modelsFit(u, at, kinds) {
  const { from, corner, clear, pad } = NAME, half = (LEAST * 13 * u) / 2;
  return half <= betweenLegs(at.scene, u, true) && kinds.every((kind) => {
    const spare = underModel(at, kind, u), low = at.top + SOLE * at.scene - RING.lead - spare + (clear - from + corner) * u;
    return spare >= 0 && Math.hypot(half, low) <= arcRim("lead", kind) - pad * u;
  });
}
// How `raw` stands under a figure whose hair, scene and soles are where inPlate has them: { lines, top, lift, row }. In one line if
// there is room for it, else in two. On a full floor, where the text is large for the wheel, the figure goes up by `lift` to make
// room, as far as `spare` lets it: until it is under the model. Without `spare` no model is shown, and it has the room of that as
// well; with one, its lines move closer together where that is not enough. What fits in no way is cut short, and a hover says it all.
function underSoles(raw, u, plate, kind, measure, spare) {
  const text = String(raw || "").trim(), whole = { lines: [text], widths: [measure(text)], rank: 0 }, ways = [whole, ...nameBreaks(text, measure)];
  const steps = spare != null ? [0, 0.25, 0.5, 0.75, 1] : [0]; // how close they may come: under a model only, and no closer than it takes
  // A good break first, however close; then any. Under a model it is rather cut short than broken off for a single character.
  for (const rank of [2, spare != null ? 4 : 9]) for (const by of steps) {
    const found = standing(closer(by), u, plate, kind, spare).fit(ways.filter((one) => one.rank <= rank));
    if (found) return found;
  }
  return standing(closer(steps.at(-1)), u, plate, kind, spare).cut(text, ways, measure);
}
// That for one spacing of the lines: `fit` is how the first of `ways` stands there that does, `cut` how `text` does cut short.
function standing({ row, from, to, corner, clear, pad, share, give, air }, u, { scene, top }, kind, spare) {
  const R = RING.lead, rim = arcRim("lead", kind);
  const inner = rim - pad * u, legs = betweenLegs(scene, u, spare != null);
  const feet = (widths) => top + (widths[0] / 2 > legs ? DESK_FOOT : SOLE) * scene - R; // a wide one ends under the legs
  const lack = ({ widths }) => feet(widths) + (clear - from) * u - low(widths); // how far up the figure has to go for it
  const most = spare != null ? Math.max(0, spare) : Math.max(0, headroom(rim - air * u, { scene, top }));
  const under = (i, w) => Math.sqrt(Math.max(0, inner * inner - (w * w) / 4)) - (i * row + corner) * u;
  const low = (widths) => Math.min(...widths.map((w, i) => (w < 2 * inner ? under(i, w) : -Infinity)));
  const stand = ({ lines, widths }, lift) => {
    const soles = feet(widths) - lift, free = rim - soles - ((lines.length - 1) * row + to - from) * u;
    return { lines, lift, row, top: R + Math.min(Math.max(soles + share * free - from * u, soles + (clear - from) * u), low(widths)) };
  };
  // The first that fits as they sit; if none does, the one they have to make least room for, or a little more for a better break.
  const fit = (ways) => {
    const way = ways.find((one) => lack(one) <= 0);
    if (way) return stand(way, 0);
    const near = ways.filter((one) => lack(one) <= most).sort((a, b) => lack(a) + 2 * a.rank * u - lack(b) - 2 * b.rank * u)[0];
    return near && stand(near, Math.min(most, lack(near) + give * u));
  };
  const wide = (i, w) => 2 * Math.sqrt(Math.max(0, inner * inner - Math.max(0, feet([w]) - most + (clear - from + i * row + corner) * u) ** 2));
  const room = Math.min(wide(0, 0), Math.max(2 * legs, wide(0, Infinity))); // between the legs of the desk, or under them
  const cut = (text, ways, measure) => {
    const first = ways.filter(({ lines, rank, widths }) => lines[1] && rank < 3 && widths[0] <= room).sort((a, b) => b.widths[0] - a.widths[0])[0]?.lines[0];
    const fill = (part, most) => cutShort(part, most, measure);
    const rest = first && fill(text.slice(first.length).trim(), wide(1, measure(first)));
    const lines = first && letters(rest).length > 2 && measure(rest) <= wide(1, measure(first)) ? [first, rest] : [fill(text, room)];
    return stand({ lines, widths: lines.map(measure) }, most);
  };
  return { fit, cut };
}
// Inside a wheel or dial, model and effort share the upper inner arc. Only the name (and boss status) sit below the desk.
const PLATES = {
  lead: { lines: 24.0, most: 0.92, end: 0.946, arc: true, arcTop: 5.2, arcGap: 5.5, arcSlope: 17.8, bias: 0.25 },
  boss: { lines: 34.5, most: 0.94, end: 0.955, off: -0.014, rows: [20, 16], free: 221, arc: true, arcTop: 14, arcGap: 12.0, arcSlope: 15.0, bias: 0.22 },
};
const COMPACT_PLATES = {
  lead: { lines: 19.3, linesMaxU: 2.85, most: 0.92, end: 0.945, slim: 0.104, arc: true, arcTop: 7.5, arcGap: 8.5, arcSlope: 16.0, arcMaxU: 3.15, bias: 0.22 },
  boss: { lines: 27.5, most: 0.94, end: 0.946, off: -0.040, rows: [18, 13], free: 221, minLine2: 71, arc: true, arcTop: 12, arcGap: 8.5, arcSlope: 14.0, arcMaxU: 3.35, bias: 0.22 },
};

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

// The members of a team in fan are the leaves of one: each is so far open, and where it stands follows from how wide all of them
// are. So every gap is the same at any moment, whoever opens pushes the others along, and whoever closes draws them in. All of it
// hangs on springs, which go on from where they are and as fast as they are whenever someone else comes or goes.
const LEAF = { pull: 150, drag: 13, after: 0.045, all: { pull: 110, drag: 15.5 } }; // after: seconds between two that open together; all: a whole team that turns to another side, which hardly swings
const poised = (x) => ({ x, v: 0, to: x });
function spring(s, dt, by = LEAF) {
  if (s.x === s.to && !s.v) return false;
  const [off, v] = swing(s.x - s.to, s.v, dt, by), near = Math.abs(off) < 0.0012 && Math.abs(v) < 0.02;
  Object.assign(s, near ? { x: s.to, v: 0 } : { x: s.to + off, v });
  return !near;
}
// `at` the middle of the members, `half` of a place, `tail` half of the one their number has; `flip` the way they are read.
// Where everyone is, `ahead` seconds from now if nothing pulled. The first and the last of its way a leaf is narrower than its
// spring has it, and what that leaves, or how far the spring swings past nothing, is shared by all: so nobody stops with a jerk
// as the one beside them has closed.
const slim = (x, by = 0.4) => (x >= by ? x : x <= 0 ? 0 : (x * x * (2 * by - x)) / (by * by));
function leaves({ at, half, tail, flip, list }, ahead = 0) {
  const now = (s) => s.x + s.v * ahead, place = now(half), cells = list.filter((one) => !one.count);
  const all = cells.reduce((sum, one) => sum + now(one.open), 0), seen = cells.reduce((sum, one) => sum + slim(now(one.open)), 0), share = seen > 1e-4 ? Math.max(0, all / seen) : 1;
  let edge = now(at) - flip * seen * share * place;
  return list.map((one) => {
    const open = slim(now(one.open)), own = open * (one.count ? now(tail) : share * place), a = edge + flip * own + now(one.off);
    edge += 2 * flip * own;
    return { one, a, half: own, open };
  });
}
function unfold(fan, dt) {
  let busy = spring(fan.at, dt, LEAF.all);
  for (const s of [fan.half, fan.tail]) busy = spring(s, dt) || busy;
  for (const one of fan.list) {
    const late = Math.min(one.wait, dt);
    one.wait -= late;
    busy = spring(one.off, dt, LEAF.all) || busy;
    busy = (one.wait > 0 || spring(one.open, dt - late)) || busy;
  }
  return busy;
}

// ---------------------------------------------------------------- orbit: the camera
const Orbit = (() => {
  const stage = el.office, world = el.floor;
  if (!el.wires || !stage?.addEventListener) return null;
  const ZOOM = { min: 0.45, max: 2.4 };
  const PAD = { x: 22, top: 12, bottom: 54 }; // the overview leaves the camera buttons' strip free
  const FOCUS_PAD = 36;
  const CORE = { kind: "boss" }, CORE_PAD = 14; // the supervisor as what the camera is at, and the air around their dial
  const EDGE = 120; // this much of the floor always stays in view
  const DRAG = 5;
  // The canvas is one picture: the camera shows all of it larger or smaller, text included, and lays nothing out. The further out
  // the overview has to be, the larger the text is set in the world (--u), so that it reads on the stage. That is settled when the
  // floor is arranged, for who is there and how large the window is, and never by the camera.
  const TEXT = [1, 1.1, 1.2, 1.3, 1.45, 1.6, 1.75, 1.9, 2.05, 2.2, 2.35], U_COMPACT_MAX = 3.5, READ = 1.01;
  const clamp = (value, low, high) => Math.min(Math.max(value, low), high);
  let cam = { x: 0, y: 0, k: 1 };
  let shown = ""; // the transform as written: read back, a browser spells it its own way
  let view = null; // null: the whole floor; { scope }: a team, a desk or a meeting; { free }: where the reader left it
  let detail = null; // the scope whose block shows its members by name; everywhere else they are faces only
  let text = 0; // --u, once the floor has been arranged
  let solved = {}; // the last arrangement worked out, and what for
  let flight = null; // the camera's move under way: { run, from, speed, to }
  let gliding = 0, owed = false; // the timer of that move, and whether a layout waits for its end
  let oval = null; // the shape of the ring the blocks stand on, kept unless another shows them a good deal larger
  let bounds = null;
  let drawn = false;
  let order = []; // desks clockwise, then meeting tables from left to right
  const placed = new Map(); // node -> its place
  const feet = h("i.strand-feet", { "aria-hidden": "true" }); // what the lines are clamped to the supervisor's dial with: over all of the lines, and under everyone
  world.insertBefore(feet, el.wires.nextSibling);
  const layers = new WeakMap(); // node -> { dense }: how much larger than in the world it is painted (sharpen)
  const on = () => world.dataset.layout === "orbit";
  const visible = () => on() && stage.clientWidth > 0 && stage.clientHeight > 0;

  // A place in the world, from the layout alone: what the camera or a spring does never shows in it.
  const box = (node) => {
    const r = { x: 0, y: 0, w: node.offsetWidth, h: node.offsetHeight };
    for (let n = node; n && n !== world; n = n.offsetParent) {
      r.x += n.offsetLeft + (n === node ? 0 : n.clientLeft);
      r.y += n.offsetTop + (n === node ? 0 : n.clientTop);
    }
    if (node.matches(".pod-more")) { r.x -= r.w / 2; r.y -= r.h / 2; } // it is put about its place by its own transform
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
    const most = clamp(2.2 / (text || TEXT[0]), 1.05, 1.35); // the larger the text of this floor, the less near
    const k = clamp(Math.min((w - 2 * FOCUS_PAD) / r.w, (h - 2 * FOCUS_PAD) / r.h), ZOOM.min, most);
    return { k, x: w / 2 - (r.x + r.w / 2) * k, y: h / 2 - (r.y + r.h / 2) * k };
  }
  // The supervisor's dial fills the stage, however large the text of this floor is: what there is to see in it is small. A narrow stage
  // shows less than all of it, but always nearer than the overview does.
  function aimCore() {
    const w = stage.clientWidth - covered(), h = stage.clientHeight, out = RING.boss + RING.case + CORE_PAD;
    const k = clamp(Math.max(Math.min(w, h) / (2 * out), 1.5 * fit().k), ZOOM.min, ZOOM.max);
    return { k, x: w / 2, y: h / 2 };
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
  // Every block is a layer, and a browser paints a layer as large as it is in the world: up close that would be a small picture drawn
  // large. So what is in sight of a camera nearer than 1 is laid out as much larger (zoom) and shown as much smaller again, in the
  // same place, and only that: painted this large, the whole floor would take several times the memory. It is done where nothing is
  // seen of it, before the camera sets out and once it rests.
  let resting = 0;
  function sharpen({ x, y, k } = cam, growing = false) {
    clearTimeout(resting);
    const w = stage.clientWidth, h = stage.clientHeight, near = (r) => r.x * k + x < w && (r.x + r.w) * k + x > 0 && r.y * k + y < h && (r.y + r.h) * k + y > 0;
    const paint = (node, r, own) => {
      const now = own.dense || 1, want = Number((k > 1 && near(r) ? k : 1).toFixed(4)), dense = growing ? Math.max(now, want) : want;
      const back = (v) => `${((v * (1 - dense)) / dense).toFixed(3)}px`, put = dense === 1 || node === own.node ? "" : `${back(r.x + r.w / 2)} ${back(r.y)}`;
      if (dense === now && put === (own.put || "")) return;
      Object.assign(own, { dense, put });
      Object.assign(node.style, dense === 1 ? { zoom: "", scale: "", translate: "" } : { zoom: String(dense), scale: String(1 / dense), translate: put });
    };
    for (const [node, r] of placed) {
      paint(node, r, (layers.get(node) || layers.set(node, {}).get(node)));
      const strand = strands.get(node), [X, Y] = strand ? endOf(r) : [];
      if (!strand) continue;
      const along = { x: Math.min(0, X), y: Math.min(0, Y), w: Math.abs(X), h: Math.abs(Y) }; // it turns about the middle of the world, and needs no place
      paint(strand.node, along, strand);
      paint(strand.foot.node, along, strand.foot);
    }
  }
  // The camera rests: what it kept waiting is laid out now, unless the floor is in the reader's hand.
  const rested = () => { if (owed && !pan?.moved) place(); if (!flight) sharpen(); };
  const soon = () => { clearTimeout(resting); resting = setTimeout(rested, 140); };
  function land() {
    clearTimeout(gliding);
    gliding = 0;
    flight?.run.cancel();
    flight = null;
  }
  // The compositor plays it: nothing but the transform changes, so all of the picture grows by the same in every frame.
  function apply(next, raw = false) {
    const transform = written(next);
    if (shown === transform) return;
    const { at: from, speed } = pose();
    land();
    cam = next;
    const still = raw || !drawn || !canAnimate();
    world.style.transform = shown = transform;
    hidePeek();
    anchor();
    if (still) return soon();
    sharpen(next, true);
    flight = { from, speed, to: next, run: { currentTime: 0 } };
    const count = Math.round(CAMERA.time * 60);
    const frames = Array.from({ length: count + 1 }, (_, i) => ({ transform: written(pose((i / count) * CAMERA.time).at) }));
    flight.run = world.animate(frames, { duration: CAMERA.time * 1000, easing: "linear" });
    gliding = setTimeout(() => {
      land();
      rested();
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
      if (node?.isConnected && node.offsetWidth) return apply(view.scope === CORE ? aimCore() : aim(box(node)), raw);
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
  // `opener`: what was clicked. All messages are the whole floor, unless it was the supervisor who was asked for them.
  function follow(scope, opener) {
    if (!on() || !scope || scope.kind === "isolated" || !targetOf(scope)) return;
    look(scope.kind === "all" ? (opener === el.boss ? CORE : null) : scope);
  }
  function halt() {
    if (!flight) return false;
    cam = pose().at;
    land();
    world.style.transform = shown = written(cam);
    return true;
  }
  // A gesture takes over from wherever a running move has got to, and no poll takes the camera on from there.
  function grab() {
    if (!halt()) return;
    view = { free: cam };
    soon();
  }
  function moveTo(next, raw) {
    view = { free: hold(next) };
    apply(view.free, raw);
  }
  function zoom(factor, px = (stage.clientWidth - covered()) / 2, py = stage.clientHeight / 2, raw = false) {
    if (!visible() || !bounds) return;
    const k = clamp(cam.k * factor, Math.min(ZOOM.min, fit().k), ZOOM.max);
    if (k === cam.k) return; // at the end of its range nothing moves, and the view is still the one it was
    moveTo({ k, x: px - ((px - cam.x) / cam.k) * k, y: py - ((py - cam.y) / cam.k) * k }, raw);
  }

  // ---- placing the blocks
  const sizes = new ResizeObserver(() => requestAnimationFrame(() => place()));
  const crowd = (node) => [...node.querySelectorAll(".worker")].filter((desk) => desk.parentNode !== node); // who has left stands beside them (keep)
  const countOf = (node) => { const more = node.querySelector(".pod-more"); return more && !more.hidden ? more : null; }; // the number of a team's others, if it has any
  const isRoom = (node) => node.classList.contains("room");
  const seatsOf = (node) => [...node.querySelectorAll(".seat:not(.seat-ghost)")];
  // A meeting is as wide as its table wherever that swings. The small wheel is right under the middle of it, whatever the way to
  // it from the supervisor, and the line reaches it from below or the side.
  function roomUnit(node) {
    const size = plate.scene * FIGURE, lines = linesOf(node, size), [plan, { parts: all }] = [seatsOf(node).length, OfficeGears.CROWD_SEATS].map((n) => OfficeGears.meeting(n, size, text, lines)), up = (Math.min(...all.map(([, y, , h, r]) => y - h - r)) + Math.max(...all.map(([, y, , h, r]) => y + h + r))) / 2; // the same for each, or the table would move as people come
    const from = (parts) => parts.map(([x, y, ...size]) => [x, y - up, ...size]);
    return { plan, parts: from(plan.parts), own: from(plan.own || plan.parts), hook: [0, plan.pin[1] - up], spare: plan.spare, curve: [0, -up], edge: OfficeGears.wheel(plan.z).tip };
  }
  // Where a name stands on the front of a table, in how many lines: `middle` is the radius of the only one, or between them, and
  // `available` how wide a line may be at another. Letters reach under their line, so they are a little over the middle.
  function frontOf({ R, cut }) {
    const { text: u, seat, lip, deep } = cut, font = SEAT_FONT * u, span = seat / (2 * R), middle = R + (lip + deep) / 2 + 0.3 * font;
    const available = (r) => 2 * r * span - 2.5 * u, line = font + u;
    return { font, line, span, middle, available, linesOf: (name) => seatLines(name, font, available(middle), available(middle - line / 2), available(middle + line / 2)) };
  }
  // How many lines a meeting's table has to have room for: what the name and the part of anyone in it take, seen at it or not. It is
  // never fewer than it had at this size, so the table does not change to and fro as people come and go.
  function linesOf(node, size) {
    const front = frontOf(OfficeGears.meeting(1, size, text, 1)), was = roomed.get(node)?.plan.cut;
    return Math.max(was?.size === size && was.text === text ? was.lines : 1, ...node.cards.map(({ name, role }) => front.linesOf(name).length + (role && !compactText ? 1 : 0)));
  }
  // Everyone's place at the present size of the text. Nothing moves yet.
  function survey({ blocks, rest }) {
    // An empty place reserves just a wheel. It has no person, chain or keyboard stop.
    const units = blocks.map((node) => !node ? OfficeGears.team(0) : isRoom(node) ? roomUnit(node) : OfficeGears.team(crowd(node).length, Boolean(countOf(node))));
    // The supervisor: the ring with its halo, and what lies under it.
    const w = el.boss.offsetWidth, h = el.boss.offsetHeight, under = Math.max(0, h - 2 * RING.boss), out = RING.boss + RING.case;
    const core = [[0, 0, 0, 0, out], ...(under ? [[0, RING.boss + under / 2, w / 2, under / 2, 0]] : [])];
    const room = { w: stage.clientWidth - 2 * PAD.x, h: stage.clientHeight - PAD.top - PAD.bottom };
    // Polls ask again and again; only another question is worth solving.
    const { blocks: gap, boss: clear } = blocks.length >= 7 ? GAP.tight : GAP;
    const key = JSON.stringify([gap, clear, units.map(({ plan, cells, more }) => plan?.key || [cells.length, Boolean(more)]), core, room, oval, Boolean(view)]);
    if (solved.key !== key) solved = { key, plan: ChatSwarm.ring(units, core, room, { gap, clear, oval, loyal: view ? Infinity : 1.08 }) };
    const { plan } = solved;
    const spots = new Map([[el.boss, { x: Math.round(-w / 2), y: -RING.boss, w, h, fx: 0, fy: 0 }]]);
    blocks.forEach((node, i) => {
      if (!node) return;
      const [fx, fy] = plan.spots[i].map(Math.round), side = (at, pick, sign) => pick(...(units[i].own || plan.parts[i]).map((p) => p[at] + sign * (p[at + 2] + p[4])));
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
    return { spots, bounds, oval: plan.oval, reads: fit(bounds).k * text };
  }
  // Where the line to a block ends, but for the air before it.
  const endOf = ({ fx, fy, hook = [0, 0] }) => [fx + hook[0], fy + hook[1]];
  // ---- a meeting's room. Its seats stand behind the curved table, each upright on it.
  const roomed = new WeakMap(); // a room -> how it was furnished last: { key, at, plan, angles }
  function furnish(node, { x, y, w, h, fx, fy, curve, plan }, lively = false) {
    const at = [fx - x + curve[0], fy - y + curve[1]], seats = seatsOf(node), { cut } = plan;
    const key = JSON.stringify([OfficeLook.theme(), plan.key, w, h, at, seats.map((seat) => seat.dataset.key)]);
    const last = roomed.get(node), angles = new Map(), late = lively && last?.plan.cut.size === cut.size && last.plan.cut.text === cut.text ? last : null; // another size is there at once, as everyone else's is
    if (last?.key === key) return;
    roomed.set(node, { key, at, plan, angles });
    const { TABLE } = OfficeGears, { R, end, title } = plan, bench = node.querySelector(".bench:not(.bench-ghost)");
    Object.assign(node.style, { width: `${w}px`, height: `${h}px` });
    for (const [name, v] of [["lx", at[0]], ["ly", at[1]], ["title-w", title.w], ["title-y", at[1] + title.y], ["pin-y", at[1] + plan.pin[1]], ["pin-r", OfficeGears.pinned(plan.z)], ["seat", cut.seat], ["deep", cut.deep]]) node.style.setProperty(`--${name}`, `${v.toFixed(1)}px`);
    node.style.setProperty("--su", `${cut.aloud}px`); // what is said is no larger than the room over their heads
    setAttr(node, "data-tight-say", 0.94 * plan.say < 64 * cut.aloud ? "" : null); // two neighbours' would touch, but for the dots
    const area = node.querySelector(".hit");
    fitArea(area, [-at[0] - 20, -at[1] - 20, w + 40, h + 40], "var(--lx)", "var(--ly)");
    setAttr(area.children[0], "d", OfficeGears.zone(plan));
    // It gets longer or shorter, and deeper but never less deep.
    const deeper = late && cut.deep > late.plan.cut.deep;
    if (deeper || (late && late.plan.end !== end)) extend(bench, deeper || end > late.plan.end);
    OfficeLook.table(bench, plan);
    const spots = seats.map((seat, i) => [seat, plan.seats[i] || plan.seats.at(-1), 20 - Math.round(2 * Math.abs(i - (seats.length - 1) / 2))]);
    let slid = 0; // how far they all go along the curve, as the table gets longer or shorter
    const came = [];
    for (const [seat, { a, x: sx, y: sy }, near] of spots) {
      const left = at[0] + sx - cut.size / 2, top = at[1] + sy - cut.head, fresh = !seat.style.left;
      Object.assign(seat.style, { left: `${left.toFixed(1)}px`, top: `${top.toFixed(1)}px` });
      // Which way is up at this place: figure and card lean that way, and what is said stands over the head, itself level.
      for (const [name, v] of [["tilt", `${-a.toFixed(4)}rad`], ["say-x", (-TABLE.lean * Math.sin(a)).toFixed(4)], ["sy", (-Math.cos(a)).toFixed(4)], ["near", String(near)]]) seat.style.setProperty(`--${name}`, v);
      angles.set(seat, a);
      if (late?.angles.has(seat)) { const by = a - late.angles.get(seat); if (Math.abs(by) > 1e-4) { slid = by; slide(seat, R, a, a - by, a); } }
      else if (late) came.push([seat, fresh]);
    }
    if (!late) return;
    // Who comes or goes does so along with the others.
    for (const [seat, fresh] of came) { const a = angles.get(seat); if (fresh) fadeSeat(seat, true); if (slid) slide(seat, R, a, a - slid, a); }
    for (const ghost of node.querySelectorAll(".seat-ghost")) {
      Object.assign(ghost.style, { left: `${(parseFloat(ghost.style.left) + at[0] - last.at[0]).toFixed(1)}px`, top: `${(parseFloat(ghost.style.top) + at[1] - last.at[1]).toFixed(1)}px` });
      if (slid) { const a = -parseFloat(ghost.style.getPropertyValue("--tilt")); slide(ghost, R, a, a, a + slid); }
    }
    const rise = late.plan.title.y - title.y;
    if (Math.abs(rise) > 0.5) moves(node.querySelector(".zone-h").animate([{ transform: `translateY(${rise.toFixed(1)}px)` }, { transform: "none" }], { duration: ROOM_FADE_MS, easing: ROOM_FADE_EASE }));
  }
  // Someone whose place is at `own` goes along the curve from one angle to another, each part leaning as it does there.
  function slide(seat, R, own, from, to) {
    const timing = { duration: ROOM_FADE_MS, easing: ROOM_FADE_EASE, fill: to === own ? "none" : "forwards" };
    const by = (a) => [R * (Math.sin(a) - Math.sin(own)), R * (Math.cos(a) - Math.cos(own))].map((v) => `${v.toFixed(1)}px`);
    for (const part of seat.children) {
      const at = (a) => { const [x, y] = by(a); return part.matches(".say") ? { translate: `calc(-50% + ${x} - ${(OfficeGears.TABLE.lean * Math.sin(a)).toFixed(4)} * var(--out)) calc(-50% + ${y} - ${Math.cos(a).toFixed(4)} * var(--out))` } : { translate: `${x} ${y}`, rotate: `${(-a).toFixed(4)}rad` }; };
      moves(part.animate([at(from), at(to)], timing));
    }
  }
  const fadeIn = (node) => moves(node.animate([{ opacity: 0 }, { opacity: 1 }], { duration: ROOM_FADE_MS, easing: ROOM_FADE_EASE }));
  // The table as it was, under the longer one that comes or over the shorter one that is left.
  function extend(bench, grows) {
    const old = bench.cloneNode(true), drop = () => old.remove();
    old.classList.add("bench-ghost");
    bench.parentNode.insertBefore(old, grows ? bench : bench.nextSibling);
    const run = grows ? fadeIn(bench) : moves(old.animate([{ opacity: 1 }, { opacity: 0 }], { duration: ROOM_FADE_MS, easing: ROOM_FADE_EASE, fill: "forwards" }));
    run.finished.then(drop, drop);
  }
  // Puts a team's members around their lead, once for each shape it takes. They read from left to right, or from the top down.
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
  function reachOf(node, { Z, cells, more }, angles) {
    const area = node.querySelector(".desk:not(.worker) > .hit") || node.querySelector(".hit"), G = OfficeGears;
    if (!area) return;
    const [whole, band, ends] = area.children, own = Math.ceil(G.wheel(Z).tip + 1), square = (r) => fitArea(area, [-r, -r, 2 * r, 2 * r], "50%", "50%");
    setAttr(whole, "d", circlePath(own));
    if (!angles.length) { square(own + 1); setAttr(band, "d", null); return setAttr(ends, "d", null); }
    const small = G.wheel(G.TEETH.member).tip, mid = cells.length ? G.apart(Z) + G.OUT / 2 : more[1], wide = 2 * small + G.OUT + 2, from = Math.min(...angles), to = Math.max(...angles);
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
    const workerAngles = [...spot.cells.map((c) => spot.turn + flip * c), ...(spot.more ? [spot.turn + flip * spot.more[0]] : [])];
    const mark = pickSideMark(spot.turn + Math.PI, workerAngles);
    reachOf(node, spot, workerAngles);
    node.style.setProperty("--mx", `${(50 + 50 * Math.cos(mark)).toFixed(1)}%`);
    node.style.setProperty("--my", `${(50 + 50 * Math.sin(mark)).toFixed(1)}%`);
    if (spot.more) {
      const moreBtn = countOf(node);
      const turn = spot.turn + flip * spot.more[0], r = spot.more[1];
      Object.assign(moreBtn.style, { left: `${(lead[0] + r * Math.cos(turn)).toFixed(1)}px`, top: `${(lead[1] + r * Math.sin(turn)).toFixed(1)}px` });
      OfficeGears.moreGear(moreBtn);
      const labelLen = (moreBtn.querySelector?.("span")?.textContent || moreBtn.textContent || "").trim().length;
      setAttr(moreBtn, "data-plain", labelLen * 9 * (text || TEXT[0]) > 64 ? "" : null);
    }
    engage(node, spot, people, lead, flip);
  }
  // Where each small wheel meets the large one.
  function engage(node, { turn, cells, Z }, people, lead, flip) {
    node.mesh = people.map((desk, i) => {
      const th = turn + flip * cells[i];
      stand(desk, lead, th, Z);
      return { host: desk, th };
    });
  }
  function stand(desk, lead, th, Z = OfficeGears.TEETH.lead) {
    const far = OfficeGears.apart(Z), half = OfficeGears.FACE / 2;
    Object.assign(desk.style, { left: `${(lead[0] + far * Math.cos(th) - half).toFixed(1)}px`, top: `${(lead[1] + far * Math.sin(th) - half).toFixed(1)}px` });
  }
  // ---- a team as a fan (`leaves`). Whoever has left is kept beside the team until they have closed.
  const fans = new Map(); // a team's node -> its fan
  const isFan = () => document.documentElement.dataset.officeTheme === "fan";
  const turnBy = (a) => Math.atan2(Math.sin(a), Math.cos(a));
  const gone = (node, on) => { setAttr(node, "data-gone", on ? "" : null); node.inert = on; };
  // Whether all who stand in a team are leaves of it already.
  const mustered = (node) => { const list = fans.get(node)?.list.filter((one) => one.open.to && !one.count) || [], people = crowd(node); return list.length === people.length && people.every((desk) => list.some(({ host }) => host === desk)); };
  function shed(node, one) {
    const { host } = one;
    if (!host) return;
    OfficeGears.unleaf(host);
    if (host.hasAttribute("data-gone")) { gone(host, false); if (!one.count && host.parentNode === node) { OfficeGears.bare(host); host.remove(); } }
    one.host = null;
  }
  function furl(node) {
    for (const one of fans.get(node)?.list || []) shed(node, one);
    fans.delete(node);
  }
  // Whoever was just taken out of a team comes back beside it, before their wheel is taken off them.
  function keep(spots) {
    for (const [node, { list }] of fans) if (spots.has(node)) for (const { host, count } of list) if (host && !count && !host.isConnected) { gone(host, true); node.append(host); }
  }
  function spread(node, spot, lively, stood) {
    if (!isFan()) return furl(node);
    const lead = [spot.fx - spot.x, spot.fy - spot.y], people = node.mesh || [], more = spot.more && countOf(node), ths = people.map(({ th }) => th);
    const flip = (Math.abs(Math.cos(spot.turn)) > Math.SQRT1_2 ? Math.cos(spot.turn) < 0 : Math.sin(spot.turn) > 0) ? -1 : 1;
    const half = OfficeGears.fanHalf(ths.length > 1 && Math.abs(turnBy(ths[1] - ths[0])) / 2), tail = more && ths.length ? spot.more[0] - spot.cells.at(-1) - half : half;
    const was = fans.get(node), opens = lively && (was || !stood), fan = was || { list: [] }, fresh = !was || !lively;
    const before = was && new Map([0, 0.001].flatMap((ahead, i) => leaves(was, ahead).map(({ one, a }) => [i ? one.off : one, a])));
    const old = fan.list, known = new Map(old.filter(({ host }) => host).map((one) => [one.host, one]));
    let late = 0;
    const enter = (host, th, count, r) => {
      const one = known.get(host) || { host, count, off: poised(0), open: poised(opens ? 0 : 1), wait: opens ? LEAF.after * late++ : 0 };
      one.open.to = 1;
      if (host.hasAttribute("data-gone")) gone(host, false);
      return Object.assign(one, { th, r });
    };
    const list = people.map(({ host, th }) => enter(host, th, false));
    // Whoever comes back to another place than they are leaving opens there, and does not cross the others to get to it.
    let last = -1;
    for (const one of list) {
      const i = old.indexOf(one), closing = one.closing && one.open.x < 0.5;
      if (i >= 0 && i < last && closing) { Object.assign(one, { open: { x: 0, v: 0, to: 1 }, off: poised(0) }); before.delete(one); }
      last = Math.max(last, i);
      one.closing = false;
    }
    if (more) list.push(enter(more, spot.turn + flip * spot.more[0], true, spot.more[1]));
    // Whoever has left closes where they stood: after the same neighbour as before.
    old.forEach((one, i) => {
      if (list.includes(one)) return;
      if (!lively || !one.open.x) return shed(node, one);
      one.open.to = one.wait = 0;
      one.closing = true;
      if (one.count) gone(one.host, true);
      else if (one.host && one.host.parentNode !== node) { OfficeGears.unleaf(one.host); gone(one.host, false); one.host = null; } // they stand somewhere else by now
      list.splice(i ? list.indexOf(old.slice(0, i).findLast((prev) => list.includes(prev))) + 1 : 0, 0, one);
    });
    Object.assign(fan, { lead, flip, list });
    for (const [name, to] of [["at", spot.turn], ["half", half], ["tail", tail]]) fan[name] = fresh ? poised(to) : Object.assign(fan[name], { to });
    fan.at.x = spot.turn + turnBy(fan.at.x - spot.turn);
    if (fresh) for (const one of list) Object.assign(one, { off: poised(0) }, !opens && { open: poised(1), wait: 0 });
    else {
      // Nobody is anywhere else than a moment ago, nor any faster, even where the row now runs the other way.
      const now = leaves(fan), soon = leaves(fan, 0.001);
      now.forEach(({ one, a }, i) => {
        if (!before.has(one)) return;
        const off = turnBy(before.get(one) - a), v = turnBy(before.get(one.off) - soon[i].a - off) / 0.001;
        if (Math.abs(off) > 1e-5 || Math.abs(v) > 1e-3) { one.off.x += off; one.off.v += v; }
      });
    }
    fans.set(node, fan);
    for (const { one, a } of leaves(fan)) if (!one.count && one.host?.hasAttribute("data-gone")) { one.th = a; stand(one.host, lead, a); }
    fan.still = [fan.at, fan.half, fan.tail, ...list.flatMap((one) => [one.open, one.off])].every((s) => s.x === s.to && !s.v);
    if (fresh || list.length !== old.length) fan.young = 3;
    show(node, fan);
  }
  function show(node, fan) {
    for (const { one, a, half, open } of leaves(fan)) {
      const { host, th, r } = one;
      if (!host) continue;
      const on = Math.abs(a - th) < 1e-9 || Math.abs(turnBy(a - th)) < 1e-6 ? th : a;
      if (!one.count) OfficeGears.leaf(host, { th, a: on, half, open });
      else {
        host.style.translate = on === th ? "" : `${(r * (Math.cos(a) - Math.cos(th))).toFixed(2)}px ${(r * (Math.sin(a) - Math.sin(th))).toFixed(2)}px`;
        host.style.scale = open === 1 ? "" : open.toFixed(4);
      }
    }
  }
  // All fans `dt` seconds on, or at once where they belong. Says whether any still moves.
  function fanning(dt, free) {
    let busy = false;
    for (const [node, fan] of fans) {
      if (fan.still) continue;
      // A frame that took long, as the one that makes somebody does, is not made up for: that would be a leap.
      const moves = unfold(fan, free ? Math.min(dt, fan.young-- > 0 ? 1 / 60 : 1 / 30) : 60);
      for (const one of fan.list) if (!one.open.to && !one.open.x) shed(node, one);
      fan.list = fan.list.filter((one) => one.open.to || one.open.x);
      show(node, fan);
      fan.still = !moves;
      busy ||= moves;
    }
    return busy;
  }
  // The large wheel of a block: around a lead or a direct report.
  const hub = (node) => (node.classList.contains("pod") ? node.querySelector(".desk:not(.worker)") : node);
  // Turns everyone's wheel as their state has it: a small one runs in the mesh while its member is at work, and the large one
  // while anyone in the block is. A meeting's table rocks while someone there is at their answer.
  function turnGears(spots, quiet = false) {
    OfficeGears.prune(world);
    const calm = !drawn || quiet || !canAnimate();
    for (const [node, spot] of spots) {
      if (spot.plan) OfficeGears.bench(node.querySelector(".table"), spot.plan, { scene: node.querySelector(".mscene"), on: node.hasAttribute("data-busy"), calm });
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
  }
  let compactText = false; // which of the two ways the text was last placed
  const write = (node, vars) => { for (const [name, value] of Object.entries(vars)) node.style.setProperty(`--${name}`, `${Number(value.toFixed(2))}px`); };
  function arrange(blocks) {
    write(world, { face: OfficeGears.FACE });
    const at = (size, compact = false) => {
      if (size !== text || compact !== compactText) {
        text = size;
        compactText = compact;
        world.toggleAttribute("data-compact-text", compact);
        const plates = compact ? COMPACT_PLATES : PLATES, inside = (who) => inPlate(RING[who], size, plates[who]);
        write(world, { u: size, R: RING.lead, ...(plate = inside("lead")) });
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
    // A meeting is as large as its text needs, so what that takes is asked once more.
    for (let i = 0; i < 3; i++) {
      const need = clamp(Math.ceil((READ / (fit(found.bounds).k || 1)) * 20) / 20, i ? text : TEXT.at(-1), U_COMPACT_MAX);
      if (i && need === text) break;
      found = at(need, true);
    }
    return found;
  }
  // A block that has no place of its own any more keeps nothing of it: a desk by itself that becomes a lead stands on in its team.
  function vacate(node) {
    sizes.unobserve(node);
    roomed.delete(node); // its width and height go as well
    dressed.delete(node);
    furl(node);
    if (node.classList.contains("pod")) for (const desk of node.querySelectorAll(".desk")) desk.style.left = desk.style.top = "";
    for (const name of ["left", "top", "width", "height", "transform", "zoom", "scale", "translate"]) node.style[name] = "";
    layers.delete(node);
    for (const name of ["--name", "--lift", "--row", "--lx", "--ly", "--mx", "--my"]) node.style.setProperty(name, "");
    setAttr(node, "data-lifted", null);
  }
  function place(quiet = false) {
    if (!visible() || !state.bossRec) return;
    mark();
    const nodeOf = (id) => { const desk = state.deskRecs.get(id)?.el; return id.startsWith("room:") ? state.roomRecs.get(id.slice(5))?.el : desk?.closest(".pod") || desk; };
    const { desks, rooms } = ChatSwarm.positions(state.ctx);
    const tables = rooms.map(nodeOf);
    // A fading room keeps its place until it actually leaves the DOM.
    order.filter(isRoom).forEach((node, i) => {
      if (node.parentNode === el.rooms && node.classList.contains("closing")) tables.splice(i, 0, node);
    });
    const slots = [...desks.map((id) => id && nodeOf(id)), ...tables];
    const blocks = slots.filter(Boolean);
    order = blocks;
    const rest = el.desks.querySelector(".zone-empty");
    const all = [el.boss, ...blocks, ...(rest ? [rest] : [])];
    // While the camera is on its way only someone who has no place yet is worth laying out for;
    // but its name is put as it stands there again, for updateDesk and ChatSwarm have just written it anew.
    owed = Boolean(gliding) && all.length === placed.size && all.every((node) => placed.has(node)) && !(isFan() && blocks.some((node) => node.classList.contains("pod") && !mustered(node)));
    if (owed) {
      standNames(blocks);
      return settle(quiet);
    }
    const { spots, ...found } = arrange({ blocks: slots, rest });
    // Under a camera the reader has put somewhere, what is in the middle of the view stays there.
    if (drawn && view?.free) {
      const { x, y, k } = cam, off = (r) => Math.hypot(r.fx * k + x - stage.clientWidth / 2, r.fy * k + y - stage.clientHeight / 2);
      const [node, was] = [...placed].filter(([one]) => spots.has(one)).sort((a, b) => off(a[1]) - off(b[1]))[0], now = spots.get(node);
      const dx = (was.fx - now.fx) * k, dy = (was.fy - now.fy) * k;
      if (dx || dy) view = { free: { k, x: x + dx, y: y + dy } };
      if (pan?.from) pan.from = { ...pan.from, x: pan.from.x + dx, y: pan.from.y + dy }; // and in the hand that moves the floor
    }
    ({ bounds, oval } = found);
    const before = new Map(bodies), lively = drawn && !quiet && canAnimate(), enteringRooms = new Set();
    bodies.clear();
    for (const node of placed.keys()) if (!spots.has(node)) vacate(node); // first: one of them may be given a place in a team below
    for (const [node, spot] of spots) {
      if (spot.cells) dress(node, spot);
      else if (spot.plan) furnish(node, spot, lively);
      else if (node !== el.boss && !isRoom(node) && typeof spot.turn === "number") {
        const mark = pickSideMark(spot.turn + Math.PI);
        reachOf(node, spot);
        node.style.setProperty("--mx", `${(50 + 50 * Math.cos(mark)).toFixed(1)}%`);
        node.style.setProperty("--my", `${(50 + 50 * Math.sin(mark)).toFixed(1)}%`);
      }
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
      bodies.set(node, Object.assign(body, { node, x: spot.fx, y: spot.fy, hook: spot.hook, reach: spot.reach }, node === el.boss && { mass: HANG.mass, reach: RING.boss + RING.case }));
    }
    placed.clear();
    for (const entry of spots) placed.set(...entry);
    world.toggleAttribute("data-many", blocks.length > 5);
    if (lively && isFan()) keep(spots);
    turnGears(spots, quiet);
    for (const [node, spot] of spots) if (node.classList.contains("pod")) spread(node, spot, lively, before.has(node));
    wire(blocks, enteringRooms, quiet);
    for (const node of enteringRooms) enterRoom(node);
    for (const body of bodies.values()) hang(body);
    if ([...fans.values()].some((fan) => !fan.still) || [...bodies.values()].some((body) => body.dx || body.dy || body.vx || body.vy)) wake();
    settle(!drawn || quiet);
    standNames(blocks);
    fitSeatCards();
    anchor();
    sharpen(cam, true); // whoever has another place is painted there at once
    if (!flight) soon();
    drawn = true;
  }
  // Each name is centred on its own sector. Its role takes a spare line, never
  // changing the cut of the table or the wrapping of the name.
  function fitSeatCards(anew = false) {
    for (const room of el.rooms.children) {
      const plan = roomed.get(room)?.plan;
      if (!plan) continue;
      const { R, cut: { lip, deep } } = plan, { font, line, span, middle, available, linesOf } = frontOf(plan);
      const compact = world.hasAttribute("data-compact-text");
      for (const el of seatsOf(room)) {
        const seat = state.seatRecs.get(el.dataset.key);
        const fits = JSON.stringify([plan.key, compact, seat.model, seat.role]);
        if (!anew && seat.fits === fits) continue;
        seat.fits = fits;
        const names = linesOf(seat.model);
        const withRole = middle - names.length * line / 2;
        const hide = deep - lip - 4 < (names.length + 1) * line ||
          names.some((s, i) => seatWidth(s, font) > available(withRole + i * line));
        const baseline = seat.role && !compact && !hide ? withRole : middle - (names.length - 1) * line / 2;
        setAttr(el, "data-hide-plate", hide ? "" : null);
        const writeLine = (arc, r, value) => {
          setAttr(arc.path, "d", arcPathD(r, span, R));
          setText(arc.tp, value);
        };
        writeLine(seat.nm, baseline, names[0]);
        writeLine(seat.next, baseline + line, names[1] || "");
        const r = baseline + names.length * line;
        writeLine(seat.plate, r, seatWidth(seat.role, font) <= available(r) ? seat.role : cutArcModel(seat.role, available(r), font, / /g));
      }
    }
  }
  // The name in a wheel: in how many lines, where it stands, and whether the figure makes room for it (underSoles).
  let plate = null; // the figure's place in a wheel, as inPlate has it
  // How wide a part of a name is, in ems: measured once, since every poll asks for all of them again.
  const ems = new Map();
  function nameEms(part) {
    if (!ems.has(part)) {
      if (ems.size > 4000) ems.clear();
      ems.set(part, measureArcPx(part, 26, "--fw-medium") / 26);
    }
    return ems.get(part);
  }
  const leadOf = (node) => (node.classList.contains("pod") ? node.querySelector(".desk:not(.worker)") : node);
  function standNames(nodes = placed.keys()) {
    if (!text || !plate) return;
    const wheels = [...nodes].filter((node) => node !== el.boss && !isRoom(node));
    const models = modelsFit(text, plate, [...new Set(wheels.map((node) => leadOf(node)?.dataset.kind || ""))]);
    world.toggleAttribute("data-hide-models", !models);
    syncArc([state.bossRec, ...wheels.map((node) => state.deskRecs.get(leadOf(node)?.dataset.key))].map((rec) => rec?.arc).filter(Boolean), text);
    for (const node of wheels) {
      standName(node, models);
      for (const desk of node === leadOf(node) ? [] : crowd(node)) {
        const label = desk.querySelector(".role"), name = underChin(fullName(label), (s) => nameEms(s) * 12 * 1.001);
        setText(label, (label.dataset.shown = name));
      }
    }
  }
  // A label has its name broken into lines, or cut short, until it is written anew.
  function fullName(label) {
    if (label.textContent !== label.dataset.shown) label.dataset.fullName = label.textContent;
    return label.dataset.fullName;
  }
  function standName(node, model) {
    const desk = leadOf(node), label = node === desk ? desk?.querySelector(".role") : node.querySelector(".pod-name");
    if (!desk || !label?.textContent) return;
    const u = text, kind = desk.dataset.kind || "", full = fullName(label);
    const stood = (name) => underSoles(name, u, plate, kind, (s) => nameEms(s) * 13 * u * 1.001, model ? underModel(plate, kind, u) : undefined);
    // The number of someone without a name is there in one piece or not at all: part of it would be another's.
    const [, bare, number] = /^(未命名|Untitled) (#\d+)$/.exec(full) || [], whole = stood(full), cut = bare && !whole.lines.at(-1).endsWith(number);
    const { lines, top, lift, row } = cut ? stood(bare) : whole;
    label.dataset.shown = lines.join("\n") + (cut ? "\u200b" : ""); // not the same as "未命名" itself, should they lose their number later
    setText(label, label.dataset.shown);
    for (const [name, value] of [["--name", `${top.toFixed(2)}px`], ["--lift", `${lift.toFixed(2)}px`], ["--row", row.toFixed(2)]]) if (node.style.getPropertyValue(name) !== value) node.style.setProperty(name, value);
    setAttr(node, "data-lifted", lift ? "" : null);
  }
  // A line has two things to say, and each keeps its own place on it: somebody there is at work, and somebody there asks.
  const toneOf = (node) => {
    const more = countOf(node)?.dataset.tone;
    const tones = isRoom(node) ? [node.dataset.tone] : (node.classList.contains("pod") ? [...node.querySelectorAll(".desk")] : [node]).map((desk) => desk.dataset.tone).concat(more || []);
    return ["run", "ask", "bad"].filter((tone) => tones.includes(tone) && (tone !== "bad" || tones[0] === "bad")).join(" ") || "rest";
  };
  // The line to each block, made once and patched after that. It lies on the way between the two middles; wherever the two are
  // drawn to, it only turns.
  const strands = new Map();
  function wire(blocks, enteringRooms, quiet = false) {
    routes.clear();
    const calm = !drawn || quiet || !canAnimate();
    const ends = new Set(blocks);
    for (const [to, { node }] of strands) if (!ends.has(to)) { OfficeGears.slack(node); node.remove(); strands.get(to).foot.node.remove(); strands.delete(to); }
    for (const to of blocks) {
      routes.set(to, el.boss);
      if (to.classList.contains("pod")) for (const desk of crowd(to)) routes.set(desk, to.querySelector(".desk:not(.worker)"));
      if (!strands.has(to)) {
        strands.set(to, { node: h("i.strand"), foot: { node: h("i.strand-foot") } });
        el.wires.append(strands.get(to).node);
        feet.append(strands.get(to).foot.node);
      }
      const strand = strands.get(to), gear = isRoom(to) ? to.querySelector(".table").bench : hub(to).gear;
      setClass(strand.node, `strand ${toneOf(to)}`);
      // It goes with the room it leads to (foldRoom).
      const over = to.classList.contains("closing");
      const parts = () => [strand.node, strand.foot.node].filter((part, i) => !i || part.firstChild); // only clockwork's line has a foot
      if (!over) { for (const run of strand.fold || []) run.cancel(); strand.fold = null; }
      else if (canAnimate()) strand.fold ||= parts().map((part) => part.animate({ opacity: [1, 0] }, { duration: FOLD_MS, delay: HOLD_MS, easing: motionEaseOut(), fill: "forwards" }));
      const entering = Boolean(enteringRooms?.has(to));
      // From behind the supervisor's dial to behind the wheel it drives: it runs while that turns.
      const end = endOf(placed.get(to)), whole = Math.round(Math.hypot(...end));
      strand.aim = Number(Math.atan2(end[1], end[0]).toFixed(4)); // which way it points at rest
      if (strand.long !== whole) strand.node.style.width = `${(strand.long = whole)}px`;
      OfficeGears.belt(strand.node, { long: whole, from: RING.boss + RING.case, to: OfficeGears.wheel(gear.z || gear.plan.z).root, u: text, on: gear.on, bench: isRoom(to) ? gear : null, calm, enter: entering, dock: strand.foot.node, aim: strand.aim, tail: tailOf(to, strand) });
      if (entering && typeof strand.node.animate === "function")
        for (const part of parts()) moves(part.animate([{ opacity: 0 }, { opacity: 1 }], { duration: ROOM_FADE_MS, easing: ROOM_FADE_EASE, fill: "backwards" }));
    }
  }
  // How far the near end of a line has to be let out while someone comes from where a hand never draws them (OfficeGears.reach).
  function tailOf(to, { long }) {
    const body = bodies.get(to), boss = bodies.get(el.boss), [x, y] = endOf(placed.get(to)), { REACH } = OfficeGears;
    const off = Math.hypot(x + body.dx - boss.dx, y + body.dy - boss.dy) - long, over = Math.abs(off) - REACH;
    return over > 0 ? -Math.sign(off) * Math.min(over + 8, REACH) : 0;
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
    // Always along the way from the supervisor's middle to the block's, wherever the two have got to. It neither stretches nor
    // shrinks: it hangs on the wheel, and what is over or short of it is behind the supervisor's dial.
    const { long, foot } = strand, { wet, tail = 0 } = strand.node.belt || {}, boss = bodies.get(el.boss), X = x + hook[0] + dx - boss.dx, Y = y + hook[1] + dy - boss.dy, whole = Math.hypot(X, Y) || 1, aim = Math.atan2(Y, X), turn = `rotate(${aim.toFixed(4)}rad)`;
    const off = whole - long, from = wet ? clamp(off, -RING.boss, RING.boss) : off, tight = (whole - from) / long;
    move(strand.node, `translate3d(${(boss.dx + (X / whole) * from).toFixed(2)}px, ${(boss.dy + (Y / whole) * from).toFixed(2)}px, 0px) ${turn}${Math.abs(tight - 1) > 1e-4 ? ` scaleX(${tight.toFixed(4)})` : ""}`);
    if (wet) return;
    const keep = !isRoom(node) && hub(node)?.gear?.el.keep, by = aim - strand.aim; // on the wheel, where the chain goes in
    if (keep) move(keep, Math.abs(by) > 1e-3 ? `rotate(${by.toFixed(4)}rad)` : "");
    // The foot goes round the supervisor's dial and never leaves it. Who is so near that the line is all under them and the dial needs
    // none: it would fly round as they pass the middle. Nor does anyone so far off that its end would show.
    move(foot.node, `translate3d(${boss.dx.toFixed(2)}px, ${boss.dy.toFixed(2)}px, 0px) ${turn}`);
    const seen = (clamp((whole - 130) / 70, 0, 1) * clamp(1 - (Math.abs(off + tail) - OfficeGears.REACH - 16) / 24, 0, 1)).toFixed(2), opacity = seen === "1.00" ? "" : seen;
    for (const { style } of [strand.node, foot.node]) if (style.opacity !== opacity) style.opacity = opacity;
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
    if (fanning(dt, free)) moving = true;
    last = busy || moving ? time : 0; // at rest nothing asks for another frame
    if (!last && !held) for (const { node } of strands.values()) OfficeGears.reach(node);
    if (last) wake();
  }
  // Another workspace, or linear, which lays the same nodes out as a page: nothing of the canvas may stay on them.
  function reset() {
    land();
    clearTimeout(resting);
    if (beat) cancelAnimationFrame(beat);
    beat = last = 0;
    pull?.node.classList.remove("held");
    pull = null;
    for (const node of placed.keys()) vacate(node);
    OfficeGears.prune();
    for (const name of ["data-hide-models", "data-many"]) world.removeAttribute(name);
    order = [];
    placed.clear();
    bodies.clear();
    for (const { node } of strands.values()) OfficeGears.slack(node);
    strands.clear();
    el.wires.replaceChildren();
    feet.replaceChildren();
    world.style.transform = shown = "";
    hidePeek();
    for (const node of world.querySelectorAll("[data-detail]")) setAttr(node, "data-detail", null);
    for (const node of [world, el.boss]) for (const name of ["u", "R", "face", "say-w", ...Object.keys(inPlate(1, 1, PLATES.lead))]) node.style.setProperty(`--${name}`, "");
    world.removeAttribute("data-compact-text");
    oval = bounds = view = detail = null;
    text = 0;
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
    if (swallow) soon();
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
    if (e.target === el.boss && view?.scope === CORE) return; // they fill the stage already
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
  document.addEventListener("click", (e) => { if (on() && (state.optimizedOpen || state.meetsOpen || state.restOf) && !e.target.closest?.(".corner, .pod-more, .room-more")) showCorner(null, false); }, true);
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
  function standPeek(node) {
    peek.hidden = false;
    const r = node.getBoundingClientRect(), s = stage.getBoundingClientRect(), half = peek.offsetWidth / 2, high = peek.offsetHeight;
    const above = r.top - s.top - 10 - high >= 8;
    peek.style.left = `${clamp(r.left + r.width / 2 - s.left, half + 10, s.width - half - 10)}px`;
    peek.style.top = `${stage.scrollTop + (above ? r.top - s.top - 10 - high : Math.min(r.bottom - s.top + 10, s.height - high - 10))}px`;
  }
  // Whoever it is: their name, what there is to know of them in a line, and the last that was said.
  function tellPeek(node, name, facts, last, ...more) {
    peek.replaceChildren(...[
      h("b", {}, name),
      h("small", {}, facts.filter(Boolean).join(" · ")),
      ...more,
      last && h("p", {}, (isReport(last) ? gistOf(last, state.ctx) : plain(last.text)).slice(0, 160)),
    ].filter(Boolean));
    standPeek(node);
  }
  function drawPeek(node) {
    if (!node.isConnected || node.closest("[hidden]") || pan?.moved) return;
    if (flight) return void (peekTimer = setTimeout(() => drawPeek(node), CAMERA.time * 1000 + 60 - (flight.run.currentTime || 0))); // beside where they will be
    if (node.matches(".room-more")) {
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
      standPeek(node);
      return;
    }
    if (node.matches(".boss-ring")) {
      const { c } = state.ctx, { cli, st, arc } = state.bossRec, holder = seatHolder(c);
      // Their own words: not their predecessor's, nor what members hand in.
      const last = holder.current && c.messages.findLast((m) => isBoss(m) && m.speaker.provider === holder.host && m.kind !== "typing" && m.text && !isReport(m));
      // Their CLI is their name. No record says which account they are on.
      return tellPeek(node, cli.textContent, [arc.model, arc.effort, L("主管", "Supervisor"), st.textContent], last);
    }
    const d = state.ctx?.desks.get(node.dataset.desk || node.dataset.key);
    if (!d) return;
    const word = node.dataset.desk ? state.seatRecs.get(node.dataset.key)?.word : state.deskRecs.get(d.key)?.mood?.word;
    const last = state.ctx.c.messages.findLast((m) => m.desk === d.key && m.kind !== "typing" && m.text);
    const linear = linearOffice(), rec = state.deskRecs.get(d.key), access = linear && { read: L("只读", "Read-only"), write: L("可写", "Writable") }[d.access];
    const title = node.matches(".desk:not(.compact)") ? deskTitle(d) : d.role;
    tellPeek(node, title || deskName(d), [title && deskName(d), accountOf(d), cliOf(d), KIND[node.dataset.kind]?.(), access, word], last,
      linear && h("small", {}, [rec?.led, L(`首次出现 ${fullTime(d.first_seen)}`, `First seen ${fullTime(d.first_seen)}`), L(`最近 ${fullTime(d.last_active)}`, `Last active ${fullTime(d.last_active)}`)].filter(Boolean).join(" · ")),
      linear && d.identity?.model_source === "unknown" && h("small", {}, (typeof unknownModelNote === "function" ? unknownModelNote() : UNKNOWN_MODEL_NOTE).trim()));
  }
  if (peek) {
    stage.addEventListener("pointerover", (e) => {
      const node = e.pointerType !== "touch" ? e.target.closest(".desk, .seat[data-desk], .room-more, .boss-ring") : null;
      const nextKey = node ? (node.matches(".room-more") ? `more:${node.dataset.room}` : node.matches(".boss-ring") ? "boss" : node.dataset.key) : null;
      if (nextKey === peekKey) return;
      hidePeek();
      if (!node || e.buttons) return;
      peekKey = nextKey;
      // A face without a name under it, or a meeting "+N" button, says at once who is inside.
      peekTimer = setTimeout(() => drawPeek(node), node.matches(".room-more") || (node.matches(".worker") && !node.closest("[data-detail]")) ? 120 : 420);
    });
    stage.addEventListener("pointerleave", hidePeek);
    for (const type of ["pointerdown", "scroll", "focusout"]) stage.addEventListener(type, hidePeek);
    // Keyboard focus reveals meeting "+N" roster in either view, and desks in linear view.
    stage.addEventListener("focusin", (e) => {
      if (e.target.matches(".room-more:focus-visible") || (linearOffice() && e.target.matches(".desk:focus-visible"))) {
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
      halt();
      cam = { k: cam.k, x: cam.x + (size[0] - was[0]) / 2, y: cam.y + (size[1] - was[1]) / 2 };
      world.style.transform = shown = written(cam);
    }
    if (drawn) anchor(); // the corner its list hangs on has moved, whatever the camera does
    sizing = setTimeout(rest, 140);
  }).observe(stage);
  window.addEventListener("agentnave:resized", rest);
  document.fonts?.ready?.then(() => {
    if (!drawn || !visible()) return;
    standNames(order);
    fitSeatCards(true);
  });
  return { on, place, reset, carry, follow, wide, zoom, unit: () => text, camera: () => ({ ...cam, view: !view ? "all" : view.scope ? "focus" : "free" }) };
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
