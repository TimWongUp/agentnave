"use strict";
function counts(c) {
  let running = 0;
  for (const d of c.desks)
    running += activities(d).filter((a) => a.status === "running").length;
  const review = c.rooms.reduce((n, r) => n + (r.pending_review || 0), 0);
  return { running, review };
}
// Mood picks the character frame; word is the plain status shown under the desk.
function deskMood(d, ctx) {
  const acts = activities(d);
  const meeting =
    acts.find((a) => a.kind === "meeting" && ctx.fullRooms.has(a.room)) ||
    seatedIn(d, ctx);
  const privateRun = acts.some(
    (a) => a.kind === "private" && a.status === "running",
  );
  if (privateRun)
    return {
      mood: "working",
      say: "dots",
      word: meeting ? L("私聊处理中 · 另一席在开会", "In private chat · also in meeting") : L("私聊处理中", "In private chat"),
      away: null,
    };
  if (meeting) {
    const room = ctx.rooms.get(meeting.room);
    return {
      mood: "idle",
      say: L("去开会了", "In meeting"),
      word: L(`在会议室「${room?.title || "会议"}」`, `In meeting "${room?.title || "Meeting"}"`),
      away: `${meeting.room}|${meeting.seat}`,
    };
  }
  if (d.status === "failed")
    return { mood: "failed", say: L("上次失败", "Failed"), word: L("上次失败", "Last failed"), away: null };
  // Cut off before the service saw how it ended (a restart): neither finished nor failed.
  if (d.status === "unknown")
    return { mood: "idle", say: L("结果未知", "Result unknown"), word: L("结果未知", "Result unknown"), away: null };
  if (d.status === "pending")
    return { mood: "idle", say: "", word: L("等待中", "Pending"), away: null };
  // Idle means the latest call finished; the figure rests, the word says how it ended.
  return AN.dozing(d)
    ? {
        mood: "sleep",
        say: "zz",
        word: L("已完成 · 休息中", "Finished · Resting"),
        away: null,
      }
    : { mood: "idle", say: "", word: L("已完成", "Finished"), away: null };
}
// A seat that has answered stays at the table until its round ends, so it is never drawn twice.
function seatedIn(d, ctx) {
  if (!d.room || !ctx.fullRooms.has(d.room)) return null;
  const seat = ctx.rooms.get(d.room)?.seats.find((s) => s.desk === d.key);
  return seat ? { room: d.room, seat: seat.seat } : null;
}
function setSay(node, say) {
  const key = String(say);
  if (node.dataset.say === key) return;
  node.dataset.say = key;
  if (say === "dots")
    node.replaceChildren(h("span.dots", {}, h("i"), h("i"), h("i")));
  else if (say === "zz") node.replaceChildren(h("span.zz", {}, "z z"));
  else if (Array.isArray(say))
    node.replaceChildren(say[0], h("span.dots", {}, h("i"), h("i"), h("i")));
  else node.replaceChildren(say || "");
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
      run: h("span.pill.tone-run"),
      iso: h("button.pill.act", { type: "button" }),
    };
    state.head.iso.addEventListener("click", () => openScope({ kind: "isolated" }, state.head.iso));
    el.head.replaceChildren(
      back,
      state.head.title,
      state.head.sub,
      h("span.fh-sum", {}, state.head.iso, state.head.run),
    );
  }
  const t = state.head;
  setText(t.title, shownName(c));
  setText(t.sub, c.label);
  const dirs = c.isolated?.length || 0;
  t.iso.hidden = !dirs;
  setClass(t.iso, "pill act tone-idle");
  setText(t.iso, isolatedCount(dirs));
  t.run.hidden = !n.running && !n.review;
  setText(t.run, n.running ? L(`${n.running} 个在工作`, `${n.running} working`) : L("会议进行中", "In meeting"));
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
  const modelOf = (when) => bossSpeech(c, (m) => m.speaker.model && when(m))?.model || "";
  const before = c.previous_host || (c.handoff === "changed" && bossSpeech(c, earlier)?.provider) || "";
  // Handoff metadata alone is not work: only a dispatch or hosting message earns a portrait.
  const workedBefore = (m) => earlier(m) && m.speaker.provider === before;
  if (!before || !bossSpeech(c, workedBefore)) return { host: c.host, model: modelOf(later), former: null };
  const former = { host: before, model: modelOf((m) => earlier(m) && m.speaker.provider === before) };
  if (!bossSpeech(c, later)) return { ...former, former: null };
  return { host: c.host, model: modelOf(later), former };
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
  return linearOffice() ? modelLogo(d) : ART.head(deskChar(d));
}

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
    rec.scene = h("div.scene", {}, rec.portrait, rec.chair, rec.desk, rec.laptop);
  }
  // boss sits on the left; meetings sit beside it (or below on narrow floors)
  rec.meetsSec = h("div.side-sec", { hidden: true });
  rec.meets = h("div.boss-side", { hidden: true }, rec.meetsSec);
  // Clicking the boss may open its terminal; this always opens every message of the workspace.
  const allMessages = h("button.boss-all", { type: "button" }, L("全部消息", "All messages"));
  allMessages.addEventListener("click", (e) => {
    e?.stopPropagation?.();
    openScope({ kind: "all" }, el.boss);
  });
  const group = h("button.boss-group", { type: "button" }, L("主管大群", "Supervisor chat"));
  group.addEventListener("click", e => {
    e.stopPropagation();
    openScope({ kind: "channel", lead: null }, group);
  });
  const usage = typeof ChatUsage !== "undefined" ? ChatUsage.mount() : null;
  el.boss.replaceChildren(
    h("h2.zone-h", {}, h("span.zone-name", {}, L("主管办公室", "Supervisor’s office")), rec.state,
      h("span.boss-actions", {}, group, allMessages, AN.voice?.workspaceListen)),
    (rec.row = h(
      "div.boss-row",
      {},
      // no speech bubble: the label below already says what the boss is waiting for
      h("div.boss-mid", {}, rec.scene, h("div.label", {}, rec.cli, rec.st), usage),
      rec.meets,
    )),
  );
  el.boss.onclick = () => {
    if (typeof ChatTerminal !== "undefined" && ChatTerminal?.openBoss?.()) return void Orbit?.follow({ kind: "channel", lead: null });
    openScope({ kind: "channel", lead: null }, el.boss);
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
  if (typeof ChatTerminal !== "undefined" && ChatTerminal?.showing?.()) return { kind: "boss" };
  if (el.drawer?.classList?.contains?.("term-mode")) return { kind: "boss" };
  if (!state.drawer) return null;
  if (state.drawer.kind === "all" || state.drawer.kind === "origin") return { kind: "boss" };
  if (state.drawer.kind === "channel")
    return state.drawer.key ? { kind: "desk", key: state.drawer.key } : { kind: "boss" };
  if (state.drawer.kind === "desk") return { kind: "desk", key: state.drawer.key };
  if (state.drawer.kind === "room") return { kind: "room", id: state.drawer.id };
  return null;
}
function handoffParts(c) {
  const parts = [];
  for (const item of c.handoff_from || []) {
    if (item.status === "linked" && item.group) {
      parts.push({
        text: L(`接手自 ${item.label}「${item.title}」`, `Taken over from ${item.label} "${item.title}"`),
        group: item.group,
      });
    } else if (item.status === "cleaned") {
      parts.push({ text: L("接手自原 agent（已清理）", "Taken over from cleaned agent") });
    }
  }
  for (const item of c.handoff_to || []) {
    if (item.status === "marked") {
      parts.push({ text: L("已标为已接手", "Marked as taken over") });
    } else if (item.status === "claimed") {
      parts.push({ text: L(`已由 ${item.label} 接手`, `Taken over by ${item.label}`) });
    } else if (item.status === "linked" && item.group) {
      parts.push({
        text: L(`已由 ${item.label}「${item.title}」接手`, `Taken over by ${item.label} "${item.title}"`),
        group: item.group,
      });
    } else if (item.status === "cleaned") {
      parts.push({ text: L(`已由 ${item.label} 接手（已清理）`, `Taken over by ${item.label} (cleaned)`) });
    }
  }
  return parts;
}
function renderBossState(rec, parts, tookOver, model) {
  const linkTexts = parts.map((p) => p.text);
  const allTexts = [...linkTexts, tookOver, modelName(model)].filter(Boolean);
  const full = allTexts.join(" · ");
  if (!parts.length) {
    if (rec.stateKey) {
      rec.state.replaceChildren?.();
      rec.stateKey = "";
    }
    setText(rec.state, full);
  } else {
    const key = JSON.stringify([parts, tookOver || "", modelName(model) || ""]);
    if (rec.stateKey !== key) {
      rec.stateKey = key;
      const items = [
        ...parts,
        ...(tookOver ? [{ text: tookOver }] : []),
        ...(model ? [{ text: modelName(model) }] : []),
      ];
      const nodes = [];
      items.forEach((item, index) => {
        if (index > 0) nodes.push(" · ");
        if (item.group) {
          const link = h("a.boss-link", { href: href(`/chat/${encodeURIComponent(item.group)}`) }, item.text);
          link.addEventListener?.("click", (e) => {
            e.preventDefault();
            e.stopPropagation();
            go(`/chat/${encodeURIComponent(item.group)}`);
          });
          nodes.push(link);
        } else {
          nodes.push(item.text);
        }
      });
      rec.state.replaceChildren(...nodes);
    }
  }
  setAttr(rec.state, "title", full || null);
  return [...linkTexts, tookOver].filter(Boolean);
}
function updateBoss(rec, c, n) {
  const holder = seatHolder(c);
  const model = holder.model;
  // Before any dispatch the figure wears the CLI's default model; only a reported model is named.
  const artModel = !holder.model && !holder.former && holder.host === c.host
    ? (c.boss_art_model || model)
    : model;
  if (linearOffice()) {
    const key = JSON.stringify([holder.host, artModel]);
    if (rec.logoKey !== key) {
      rec.logoKey = key;
      rec.scene.replaceChildren(modelLogo({ provider: holder.host, model: artModel }));
    }
  } else {
    dress(rec, ART.character(holder.host, artModel), rec.scene, rec.desk);
    paintDisc(rec.scene, rec.char);
    dressBossSet(rec, c.host);
    dressLid(rec, c.app || c.host);
    hangPortrait(rec, c, holder.former);
  }
  const inTerminal = typeof ChatTerminal !== "undefined" && Boolean(ChatTerminal?.running?.(c.group));
  const hasBossAct = typeof ChatTerminal !== "undefined" && typeof ChatTerminal?.bossActivity === "function";
  const act = hasBossAct ? ChatTerminal.bossActivity(c.group) : (inTerminal ? "working" : null);
  const blocked = act === "blocked";
  const mood = blocked
    ? "review"
    : n.running || n.review || act === "working"
      ? "working"
      : recentlyActive(c)
        ? "idle"
        : "sleep";
  const statusText = blocked
    ? L("等待确认", "Needs confirmation")
    : n.running
      ? L(`等 ${n.running} 个回复`, `Waiting on ${n.running}`)
      : n.review
        ? L("会议进行中", "In meeting")
        : act === "working"
          ? L("工作中", "Working")
          : act === "unknown"
            ? L("终端运行中", "Terminal running")
            : L("空闲", "Idle");
  el.boss.dataset.mood = mood;
  setText(rec.cli, c.label);
  setText(rec.st, statusText);
  const notes = renderBossState(rec, handoffParts(c), c.took_over, model);
  const zhNote = notes.length ? `${notes.join("，")}，` : "";
  const enNote = notes.length ? `${notes.join(", ")}, ` : "";
  const hasTerm = typeof ChatTerminal !== "undefined" && Boolean(ChatTerminal?.bossOpensTerminal?.(c.group));
  setAttr(
    el.boss,
    "aria-label",
    hasTerm
      ? L(`主管办公室，${zhNote}${rec.st.textContent}，查看终端`, `Supervisor’s office, ${enNote}${rec.st.textContent}, view terminal`)
      : L(`主管办公室，${zhNote}${rec.st.textContent}，查看全部消息`, `Supervisor’s office, ${enNote}${rec.st.textContent}, view all messages`),
  );
  el.boss.classList.toggle("sel", activeSelection()?.kind === "boss");
  if (typeof ChatUsage !== "undefined") ChatUsage.show(c.group);
}

// Once the new boss has spoken, a different former character hangs on the wall to its left.
function hangPortrait(rec, c, former) {
  const face = former ? ART.character(former.host, former.model) : "";
  rec.portrait.hidden = !former || face === rec.char;
  setAttr(rec.portrait, "title", c.took_over || null);
  if (rec.portraitFace === face) return;
  rec.portraitFace = face;
  rec.portrait.replaceChildren(...(face ? [ART.head(face)] : []));
}

// ---------------------------------------------------------------- beside the boss
// Meetings (in session first, ended kept for reopening) beside the boss.
function sideItems(c, ctx) {
  const recent = (a, b) => AN.at(b.last_active) - AN.at(a.last_active);
  return [...c.rooms]
    .sort((a, b) => Number(fullRoom(b)) - Number(fullRoom(a)) || recent(a, b))
    .map((r) => ({
      kind: "room",
      scope: { kind: "room", id: r.id },
      heads: r.seats.map((s) => ctx.desks.get(s.desk)).filter(Boolean),
      name: r.title,
      sub: `${roundText(r)} · ${L(`${r.seats.length} 位参会`, `${r.seats.length} seats`)}`,
      tone: urgent(r.status) ? "run" : r.status === "failed" ? "bad" : "",
      time: r.last_active ? relTime(r.last_active) : "",
    }));
}
function isSideSelected(item, sel) {
  if (!sel || !item.scope) return false;
  if (item.scope.kind === "room") return sel.kind === "room" && sel.id === item.scope.id;
  if (item.scope.kind === "desk") return sel.kind === "desk" && sel.key === item.scope.key;
  return false;
}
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
  const rows = [];
  for (const item of items) {
    const selected = isSideSelected(item, sel);
    const row = h(
      `button.td-row${item.tone ? `.${item.tone}` : ""}${selected ? ".sel" : ""}`,
      { type: "button", title: `${item.name}\n${item.sub}` },
      h("span.td-heads", {}, (linearOffice() ? item.heads : item.heads.slice(0, 3)).map(officeFace)),
      h("span.td-main", {}, h("span.td-name", {}, item.name), h("span.td-sub", {}, item.sub)),
      item.time && (node.times[rows.length] = h("span.td-time", {}, item.time)),
    );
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
  node.replaceChildren(
    h("h3.td-h", {}, title, items.length ? h("b", {}, String(items.length)) : null),
    list,
  );
  list.scrollTop = top;
}
function renderSides(rec, c, ctx) {
  const meets = sideItems(c, ctx);
  const hasMeets = meets.length > 0;
  rec.meets.hidden = !hasMeets;
  rec.meetsSec.hidden = !hasMeets;
  if (hasMeets) sideList(rec.meetsSec, L("会议", "Meetings"), meets);
  else {
    rec.meetsSec.dataset.key = "";
    rec.meetsSec.replaceChildren?.();
  }
  return meets.length;
}

// ---------------------------------------------------------------- desks
function createDesk(d) {
  const rec = {
    key: d.key,
    say: h("span.say"),
    lid: h("span.lid"),
    nm: h("div.nm"),
    cliText: h("span"),
    role: h("div.role"),
    effort: h("span.tag.tag-effort", { hidden: true, title: L("努力程度", "Effort level") }),
    lead: h("span.tag.tag-role", { hidden: true }),
    specialist: h("span.tag.tag-specialist", { hidden: true }),
    reviewer: h("span.tag.tag-review", { hidden: true }),
    tone: h("span.tone-word", { hidden: true }),
    access: h("span.tag.tag-access", {
      hidden: true,
      title: L("主管声明的访问等级，只是约定，不改变 CLI 的实际权限", "Access level declared by the supervisor; advisory only, does not change actual CLI permissions"),
    }),
  };
  rec.avatar = h("span.finished-face");
  rec.label = h("div.label", {}, rec.nm, h("div.cli", {}, rec.cliText), rec.role);
  rec.el = h("button.desk", { type: "button" },
    h("span.desk-tags", {}, rec.lead, rec.specialist, rec.reviewer, rec.tone, rec.effort, rec.access),
    rec.say, rec.avatar, rec.label);
  rec.d = d;
  // Always its group chat, however often it is clicked: a lead's and a member's is the team's, a direct
  // report's the supervisor's.
  rec.el.addEventListener("click", () => openScope({ kind: "desk", key: (rec.d || d).key }, rec.el));
  return rec;
}
// Mount artwork only for a full desk. The button remains focused across role changes.
function deskArt(rec, d, compact) {
  if (compact) {
    if (rec.scene?.parentNode) rec.scene.remove();
    const key = linearOffice() ? JSON.stringify([d.provider, d.model, d.art_model]) : deskChar(d);
    if (rec.faceKey !== key) {
      rec.faceKey = key;
      rec.avatar.replaceChildren(officeFace(d));
      paintDisc(rec.avatar, deskChar(d));
    }
    return;
  }
  if (!rec.scene) {
    const idx = deskHash(d.key || "");
    rec.desk = img("l-desk", "desk");
    rec.scene = h("div.scene", {}, img("l-chair", "chair"), rec.desk,
      img("l-desk", MUGS[idx % MUGS.length]),
      img("l-desk", PLANTS[Math.floor(idx / MUGS.length) % PLANTS.length]), Laptop.create(rec.lid));
  }
  if (rec.scene.parentNode !== rec.el) rec.el.insertBefore(rec.scene, rec.label);
  dress(rec, deskChar(d), rec.scene, rec.desk);
  paintDisc(rec.scene, rec.char);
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
  const caption = worker && !linear;
  rec.lead.hidden = !team || worker;
  setText(rec.lead, L("组长", "Lead"));
  rec.specialist.hidden = !d.bot;
  rec.reviewer.hidden = !worker || !d.swarm?.review || Boolean(d.bot);
  rec.specialist.classList.toggle("worker-badge", caption && !rec.specialist.hidden);
  rec.reviewer.classList.toggle("worker-badge", caption && !rec.reviewer.hidden);
  setText(rec.specialist, L(worker || linear ? "专业" : "专业员工", "Specialist"));
  setText(rec.reviewer, L("评审", "Review"));
  setAttr(rec.specialist, "title", d.bot || null);
  // On the canvas a tick before the name says done; linear spells every state out in its last column.
  const words = { run: L("进行中", "Running"), ask: L("待答复", "Waiting"), bad: L("未成功", "Failed"), off: L("已停止", "Stopped"), done: linear ? L("已完成", "Done") : "" };
  const toneWord = caption || (linear && rec.lead.hidden) ? words[tone] : "";
  rec.tone.hidden = !toneWord;
  setText(rec.tone, toneWord || "");
  rec.el.dataset.tone = tone;
  deskArt(rec, d, compact);
  rec.el.dataset.key = d.key;
  // The backend reports a finished task as idle; a desk that just stopped working cheers briefly.
  const settled = s.mood === "idle" && !s.away && !s.held;
  if (rec.mood?.mood === "working" && settled) rec.doneUntil = Date.now() + DONE_FOR;
  if (settled && rec.doneUntil > Date.now())
    s = { ...s, mood: "done", say: L("搞定", "Done") };
  rec.mood = s;
  rec.el.dataset.mood = s.mood;
  const sel = activeSelection();
  setClass(
    rec.el,
    `desk${compact ? " compact" : ""}${worker ? " worker" : ""}${worker && tone === "done" ? " finished" : ""}${s.away ? " away" : ""}${sel?.kind === "desk" && sel.key === d.key ? " sel" : ""}`,
  );
  setSay(rec.say, s.say);
  const { name: bare, effort } = deskParts(d);
  setText(rec.nm, bare);
  setText(rec.effort, effort);
  setAttr(rec.effort, "data-effort", effort || null);
  rec.effort.hidden = !effort;
  setText(rec.cliText, cliOf(d));
  setText(rec.role, d.role || "");
  setAttr(rec.role, "title", d.role || null);
  setText(
    rec.access,
    d.access === "read" ? L("只读", "Read-only") : d.access === "write" ? L("可写", "Writable") : "",
  );
  setAttr(rec.access, "data-access", d.access || null);
  rec.access.hidden = d.access !== "read" && d.access !== "write";
  // On the canvas the hover card says this, so the browser's own tooltip would only cover it.
  setAttr(
    rec.el,
    "title",
    Orbit?.on() ? null : `${s.word}${led && `\n${led}`}\n${fullHandle(d)}\n${L(`首次出现 ${fullTime(d.first_seen)} · 最近 ${fullTime(d.last_active)}`, `First seen ${fullTime(d.first_seen)} · Last active ${fullTime(d.last_active)}`)}${d.identity?.model_source === "unknown" ? UNKNOWN_MODEL_NOTE : ""}`,
  );
  setAttr(
    rec.el,
    "aria-label",
    L(`${deskName(d)}，${cliOf(d)}${d.role ? `，${d.role}` : ""}，${s.word}${led && `，${led}`}，查看对话`, `${deskName(d)}, ${cliOf(d)}${d.role ? `, ${d.role}` : ""}, ${s.word}${led && `, ${led}`}, view conversation`),
  );
}

// ---------------------------------------------------------------- meeting rooms
// A room in session is drawn in full; finished rooms fold into one line each.
const fullRoom = (r) => urgent(r.status);
function roundText(r) {
  const n = r.round;
  if (!n) return pick(GROUP, AN.ongoing(r.status))[0];
  const order = n.order === "serial" ? L("依次回复", "In turn") : L("同时回复", "In parallel");
  return L(`第 ${n.number} 轮 · ${urgent(r.status) ? order : pick(GROUP, r.status)[0]}`, `Round ${n.number} · ${urgent(r.status) ? order : pick(GROUP, r.status)[0]}`);
}
function createRoom(r) {
  const rec = {
    id: r.id,
    title: h("span.zone-title"),
    state: h("span.r"),
    scene: h("div.mscene"),
    full: null,
  };
  rec.el = h(
    "section.zone.room",
    { role: "button", tabindex: "0" },
    h(
      "h2.zone-h",
      {},
      h("span.zone-kind", {}, L("会议室 · ", "Meeting room · ")),
      rec.title,
      rec.state,
    ),
    rec.scene,
  );
  const open = event => {
    const seat = event?.target?.closest?.(".seat");
    openScope({ kind: "room", id: r.id, key: seat?.dataset.desk }, rec.el);
  };
  rec.el.addEventListener("click", open);
  rec.el.addEventListener("contextmenu", (e) => Actions.roomMenu(r.id, e));
  rec.el.addEventListener("keydown", (e) => {
    const tag = String(e.target?.tagName || "").toUpperCase();
    if (e.target?.isContentEditable || tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT") return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      open();
    }
  });
  return rec;
}
function seatRec(id) {
  let seat = state.seatRecs.get(id);
  if (!seat) {
    seat = {
      say: h("span.say"),
      plate: h("span.plate.tag"),
      nm: h("span.seat-nm"),
      lid: null,
    };
    // the role tag hangs on the table front, the model name sits below the table
    seat.el = h("div.seat", {}, seat.say, img("l-chair", "chair"), seat.plate, seat.nm);
    state.seatRecs.set(id, seat);
  }
  return seat;
}
function seatMood(r, seat, d) {
  const act = d
    ? activities(d).find(
        (a) => a.kind === "meeting" && a.room === r.id && a.seat === seat.seat,
      )
    : null;
  if (act?.status === "running")
    return { mood: "speaking", say: [L("作答中", "Replying")], word: L("作答中", "Replying") };
  if (act?.status === "review")
    return { mood: "idle", say: L("已作答", "Replied"), word: L("已作答", "Replied") };
  return { mood: "idle", say: "", word: d || seat.desk ? "" : L("缺席", "Absent") };
}
function updateRoom(rec, r, ctx) {
  const [, tone] = pick(GROUP, AN.ongoing(r.status));
  const sel = activeSelection();
  setClass(
    rec.el,
    `zone room${state.closing.has(r.id) ? " closing" : ""}${sel?.kind === "room" && sel.id === r.id ? " sel" : ""}`,
  );
  setText(rec.title, r.title);
  setText(rec.state, roundText(r));
  setClass(rec.state, `r ${tone}`);
  setAttr(
    rec.el,
    "aria-label",
    L(`会议室 ${r.title}，${roundText(r)}，会议记录 ${r.board ?? 0} 条，查看会议`, `Meeting room ${r.title}, ${roundText(r)}, ${r.board ?? 0} notes, view meeting`),
  );
  const nodes = [];
  for (const seat of r.seats) {
    const s = seatRec(`${r.id}|${seat.seat}`);
    const d = ctx.desks.get(seat.desk);
    const m = seatMood(r, seat, d);
    s.el.dataset.mood = m.mood;
    s.el.dataset.key = `${r.id}|${seat.seat}`;
    setAttr(s.el, "data-desk", seat.desk || null);
    // a seat always names its desk; one missing from the payload is unknown, not absent
    const absent = !d && !seat.desk;
    setClass(s.el, `seat${absent ? " empty" : ""}`);
    dress(s, d ? deskChar(d) : "default", s.el, s.plate);
    setSay(s.say, m.say);
    const name = d ? deskName(d) : seat.identity ? handleOf(seat).replace(/^@/, "") : seat.seat;
    // model name and role only; the CLI is in the tooltip
    const tag = d ? d.role || "" : absent ? L("缺席", "Absent") : "";
    setText(s.nm, name);
    setText(s.plate, tag);
    s.plate.hidden = !tag;
    setClass(s.plate, `plate tag${d ? " tag-role" : ""}`);
    setAttr(s.el, "title", d || seat.identity ? fullHandle(d || seat) : L(`席位 ${seat.seat}`, `Seat ${seat.seat}`));
    nodes.push(s.el);
  }
  reconcile(rec.scene, nodes);
}
// What one desk's scene would measure if nothing held it back: read off a desk's card (the cap set
// below narrows only the scene inside it, so it never feeds back), or, with none open, worked out
// from the grid the next desk would join (--cols follows the floor's width in CSS).
const DESK_FRAME = 18; // a desk's side padding and border around its scene
const DESK_PAD = 16; // the same padding alone, inside the card's border
const FIG_SHARE = 2 / 3; // a figure's width within its scene, as in chat.css
const DESK_W = 168; // a full desk's scene on the canvas, whose scale is the camera's; as in chat.css
function deskSceneWidth() {
  const desk = el.floor?.querySelector?.(".desk:not(.finished)") || el.desks.querySelector(".desk");
  if (el.direct) return DESK_W;
  if (desk?.clientWidth) return desk.clientWidth - DESK_PAD; // none while its team is folded
  const grid = getComputedStyle(el.desks);
  const cols = parseInt(grid.getPropertyValue("--cols"), 10) || 1;
  const gap = parseFloat(grid.columnGap) || 0;
  return (el.desks.clientWidth - gap * (cols - 1)) / cols - DESK_FRAME;
}
// The boss is always this many desks wide, so boss and staff keep one scale on every floor.
const BOSS_SCALE = 1.3;
const BOSS_ORBIT = 1.22; // on the canvas: a lead or direct report stands 82% as tall as the boss
const ROOM_SEATS = 4; // seats side by side in a meeting on the canvas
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
// Seats and workstations share one scale. Rows wrap to fit the room.
// The boss's scene is BOSS_SCALE desks; on a floor too narrow for that the desks give way instead.
function layoutRooms() {
  if (linearOffice()) return true;
  let complete = true;
  const natural = deskSceneWidth();
  const room = bossRoom(natural);
  const deskWidth = natural > 0 && room > 0 ? Math.min(natural, room / BOSS_SCALE) : natural;
  const cap = deskWidth > 0 && deskWidth < natural ? `${Math.floor(deskWidth)}px` : "";
  if ((state.deskCap ?? "") !== cap) {
    state.deskCap = cap;
    el.desks.style.setProperty("--desk-scene", cap);
  }
  const bossWidth = deskWidth > 0 ? `${Math.round(deskWidth * (Orbit?.on() ? BOSS_ORBIT : BOSS_SCALE))}px` : "";
  if (state.bossRec && state.bossRec.scene.style.width !== bossWidth)
    state.bossRec.scene.style.width = bossWidth;
  // Desks scale with the floor, so seats take the size their figures have at the desks.
  const drawn = el.desks.querySelector(".desk > .scene > .fig");
  const fig = (Orbit?.on() && Math.round(DESK_W * FIG_SHARE)) || drawn?.offsetWidth || (drawn && deskWidth > 0 ? Math.round(deskWidth * FIG_SHARE) : FIG);
  for (const rec of state.roomRecs.values()) {
    const m = rec.scene;
    if (!m.isConnected) continue;
    const avail = Orbit?.on() ? fig * ROOM_SEATS : rec.el.clientWidth - 26;
    const slots = m.children.length;
    if (avail <= 0) complete = false;
    if (avail <= 0 || !slots) continue;
    const size = Math.min(fig, avail);
    let perRow = Math.min(slots, Math.max(1, Math.floor(avail / size)));
    if (Orbit?.on()) perRow = Math.ceil(slots / Math.ceil(slots / perRow)); // rows of about the same length
    m.style.setProperty("--S", `${size}px`);
    m.style.width = `${size * perRow}px`;
    // the table texture continues across the seats of one row
    for (const seat of m.querySelectorAll(".seat"))
      seat.style.setProperty("--x", `${-seat.offsetLeft}px`);
  }
  return complete;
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
  typeof Element.prototype.animate === "function";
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
  for (const run of moving) still ? run.pause() : run.play();
});

function renderOffice(c, ctx, n, newGroup) {
  const changed = state.officeLayout !== linearOffice() && state.officeLayout != null;
  state.officeLayout = linearOffice();
  if (newGroup || changed) {
    for (const map of [
      state.deskRecs,
      state.roomRecs,
      state.seatRecs,
      state.closing,
    ])
      map.clear();
    if (newGroup) state.known.clear();
    state.bossRec = null;
    state.optimizedEl = null;
    el.desks.replaceChildren();
    el.rooms.replaceChildren();
    el.office.scrollTop = 0;
    laidOutFor = "";
    Orbit?.reset();
  }
  if (!state.bossRec) state.bossRec = createBoss();
  updateBoss(state.bossRec, c, n);

  // rooms first: desks need to know which rooms are drawn in full
  for (const id of state.roomRecs.keys())
    if (!ctx.rooms.has(id)) state.roomRecs.delete(id);
  const live = new Set();
  // only rooms in session sit on the floor; finished ones are listed beside the boss. A room
  // that has just ended stays briefly before fading out.
  const now = Date.now();
  for (const r of c.rooms) {
    const rec = state.roomRecs.get(r.id);
    if (fullRoom(r)) {
      state.closing.delete(r.id);
      reopenFold(rec);
    } else if (!state.closing.has(r.id) && rec?.el.isConnected && !newGroup && canAnimate()) {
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
  const removedRoom = !newGroup && (el.rooms.children?.length || 0) > roomNodes.length;
  if (removedRoom && globalThis.ANMotion?.flipY) {
    globalThis.ANMotion.flipY([...roomNodes, el.desksZone], () => reconcile(el.rooms, roomNodes));
  } else {
    reconcile(el.rooms, roomNodes);
  }

  ctx.teams = typeof ChatSwarm !== "undefined" ? ChatSwarm.teams(ctx) : null;
  const onFloor = d => ctx.drawn.has(ctx.teams?.get(d.key)?.lead.key || d.key);
  const floor = [...ctx.desks.values()].filter(onFloor);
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
  const meetsCount = renderSides(state.bossRec, c, ctx);
  if (el.desksZone) el.desksZone.hidden = false;
  if (el.direct) {
    const loose = floor.filter(d => !ctx.teams?.has(d.key));
    const ordinary = new Set(loose.map(d => state.deskRecs.get(d.key).el));
    deskNodes = deskNodes.filter(node => !ordinary.has(node));
    const solo = loose.filter(d => !d.room || !ctx.rooms.has(d.room));
    el.direct.hidden = !solo.length;
    reconcile(el.direct.querySelector(".pod-grid"), solo.map(d => state.deskRecs.get(d.key).el));
    el.floor.classList.toggle("has-teams", floor.some(d => ctx.teams?.has(d.key)));
  }
  if (!deskNodes.length && !c.desks.length)
    deskNodes.push(h("div.zone-empty", {}, L("主管派活后，工位出现在这里", "Desks appear here once the supervisor dispatches work")));
  if (c.optimized?.count) {
    const rest = [...ctx.desks.values()].filter(d => !onFloor(d));
    const count = c.optimized.count + c.desks.length - floor.length;
    if (count) deskNodes.push(optimizedNode({ count, desks: rest }, ctx));
  }
  reconcile(el.desks, deskNodes);
  if (focused && focused !== document.body && document.activeElement === document.body && (el.desks.contains(focused) || el.direct?.contains(focused))) focused.focus({ preventScroll: true });
  setText(el.deskCount, c.desks.length ? ` · ${c.desks.length}` : "");
  layoutIfChanged(JSON.stringify([c.desks.length, meetsCount, !state.bossRec.meets.hidden, rooms.map((r) => [r.id, r.seats.length])]));
  if (el.wires) drawWires();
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
  const key = JSON.stringify([document.documentElement.lang, state.optimizedOpen, opt.count, ART.version(),
    listed.map(d => [d.key, handleOf(d), d.status, d.last_active, d.swarm, d.bot, d.access, d.role, d.provider, d.art_model || d.model])]);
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
    state.optimizedOpen = !state.optimizedOpen;
    if (state.chat) renderAll(state.chat);
  });
  const rows = [];
  if (state.optimizedOpen) {
    rows.push(...ChatSwarm.foldedGroups(listed, ctx));
    if (opt.count > listed.length)
      rows.push(h("div.td-more", {}, L(`另有 ${opt.count - listed.length} 个更早的工位未列出`, `${opt.count - listed.length} earlier desks omitted`)));
  }
  node = h(
    "div.optimized",
    { "aria-label": L(`已优化的工位，${opt.count} 人`, `Optimized desks, ${opt.count}`) },
    toggle,
    rows.length ? h("div.optimized-rows", {}, rows) : null,
  );
  node.dataset.key = key;
  state.optimizedEl = node;
  return node;
}

// In-place appearance effects only. Characters never cross the floor.
const TELEPORT_GAP_MS = 900;
function teleport(start, end, name) {
  if (start.dataset.char === name) ART.warp(start, "out");
  if (end.dataset.char !== name) return;
  end.style.visibility = "hidden";
  clearTimeout(teleportArrivals.get(end));
  teleportArrivals.set(end, setTimeout(() => {
    teleportArrivals.delete(end);
    end.style.visibility = "";
    if (end.isConnected && canAnimate()) ART.warp(end, "in");
  }, TELEPORT_GAP_MS));
}
const teleportArrivals = new WeakMap(); // the pending arrival of a figure; a newer teleport replaces it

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
function drawWires() {
  if (Orbit?.on()) return Orbit.place();
  routes.clear();
  if (el.wires.dataset.key) {
    el.wires.replaceChildren();
    el.wires.dataset.key = "";
  }
}

function fly(kind, from, to, delay) {
  if (!from?.isConnected || !to?.isConnected) return;
  const backwards = routes.get(from)?.from === to;
  const route = routes.get(backwards ? from : to);
  const path = route?.d || wirePath(from.getBoundingClientRect(), to.getBoundingClientRect(), el.fx.getBoundingClientRect());
  const token = h(`span.token.token-${kind}`);
  if (kind === "dispatch" && route?.color) token.style.setProperty("--mail", route.color);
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
  const spoken = fresh.map((m) => plain(eventText(m, ctx).text));
  if (spoken.length) $("announce").textContent = spoken.join("；");
  if (fresh.length > MAX_FLIGHTS || !canAnimate()) return;
  fresh.forEach((m, i) => {
    let dest;
    if (m.thread?.kind === "room") dest = state.roomRecs.get(m.conversation)?.el;
    else {
      const desk = state.deskRecs.get(m.desk)?.el;
      const pod = desk?.closest(".pod");
      dest = pod && !(ctx.channels.owner.get(m.id) && !pod.classList.contains("shut")) ? pod : desk;
    }
    const route = routes.get(dest);
    if (!route) return;
    const outgoing = isSender(m);
    const kind = m.kind === "approval" ? "ask" : m.status === "failed" ? "failed"
      : m.kind === "steer" || m.kind === "forward" ? "forward" : outgoing ? "dispatch" : "return";
    fly(kind, outgoing ? route.from : dest, outgoing ? dest : route.from, i * 160);
  });
}

// ---------------------------------------------------------------- orbit: the floor plan
// Orbit is an open floor: #office is the stage and #floor the world under its camera. The supervisor stands
// in the middle with the teams around, each with its lead turned to the supervisor and its members on the
// far side. World coordinates start at the top centre of the supervisor, so a team that joins or leaves
// never moves what is in view.
const GAP = { x: 26, y: 24, row: 44, side: 46, tight: 66, lane: 10, rest: 34 };
const SIDES = ["L", "R", "T", "D"];
const total = (list, key, gap) => list.reduce((sum, item) => sum + item[key] + gap, -gap);
const FIT = 1.35; // the overview never shows the floor larger than this
const spanX = (list) => {
  let x = -total(list, "w", GAP.x) / 2;
  return list.map((item) => { const at = x; x += item.w + GAP.x; return at; });
};
// Places every block and routes one line to each, to its edge nearest the supervisor. `sides` says where a
// block stands (left, right, top, down), `front` the side the direct reports stand on. A team is
// `across` beside the supervisor and `upright` above or below, each with a size of its own. `loose` keeps
// the sides clear of the supervisor's whole width instead of coming in to the figure.
function planFloor({ boss, cells, solos }, sides, front, loose = false) {
  const at = new Map(), lines = [], half = boss.w / 2;
  const put = (item, x, y, side) => at.set(item.id, { x: Math.round(x), y: Math.round(y), w: item.w, h: item.h, side });
  const on = (side) => cells.filter((cell) => sides.get(cell.id) === side)
    .map((cell) => ({ id: cell.id, ...((side === "L" || side === "R" ? cell.across : cell.upright) || cell) }));
  put(boss, -half, 0);
  const beside = []; // how near the middle each side comes, and how far up and down
  const eye = (item) => Math.round(item.eye ?? item.h / 2), pairs = ["L", "R"].map((side) => [...on(side), ...(front === side ? solos : [])]);
  // One block on a side may come in to the figure itself, if it ends above the supervisor's buttons.
  const tight = !loose && pairs.every((list) => list.length < 2 && list.every((item) => boss.eye + item.h - eye(item) <= (boss.waist ?? 0)));
  const flank = tight ? boss.eyeHalf + GAP.tight - GAP.side : half;
  for (const side of ["L", "R"]) {
    const list = pairs[side === "L" ? 0 : 1], n = list.length, s = side === "L" ? -1 : 1;
    if (!n) continue;
    const middle = (n - 1) / 2, edge = flank + GAP.side + (n - 1) * GAP.lane;
    // The one in the middle faces the supervisor eye to eye, on a straight line.
    let y = Math.round(boss.eye - (n % 2 ? total([...list.slice(0, middle), { h: eye(list[middle]) }], "h", GAP.y) : total(list, "h", GAP.y) / 2));
    const top = y;
    // Lines leave in the order they arrive, and the outermost block takes the lane nearest the supervisor, so none cross.
    list.forEach((item, i) => {
      put(item, s < 0 ? -edge - item.w : edge, y, side);
      const leave = Math.round(boss.eye) + (i - middle) * GAP.lane, arrive = y + eye(item);
      const x = s * (flank + GAP.side / 2 + (arrive < leave ? i : n - 1 - i) * GAP.lane);
      lines.push({ to: item.id, pts: [[s * boss.eyeHalf, leave], [x, leave], [x, arrive], [s * edge, arrive]] });
      y += item.h + GAP.y;
    });
    beside.push({ x: n > 1 ? flank + GAP.side / 2 : edge, top, bottom: y - GAP.y });
  }
  for (const side of ["T", "D"]) {
    const up = side === "T", teams = on(side), desks = front === side ? solos : [], left = Math.floor(desks.length / 2);
    // Direct reports flank a team that stands on their side, which keeps the middle. By themselves they may take rows.
    const per = teams.length || desks.length < 5 ? Infinity : Math.ceil(desks.length / Math.ceil(desks.length / 4));
    const rows = [];
    for (let i = 0; i < desks.length && per < Infinity; i += per) rows.push(desks.slice(i, i + per));
    if (!rows.length && teams.length + desks.length) rows.push([...desks.slice(0, left), ...teams, ...desks.slice(left)]);
    if (!rows.length) continue;
    const lean = teams.length ? (total([...desks.slice(left), { w: 0 }], "w", GAP.x) - total([...desks.slice(0, left), { w: 0 }], "w", GAP.x)) / 2 : 0;
    // As near as the supervisor allows, or past whoever stands beside them where the row is too wide for that.
    const reach = total(rows[0], "w", GAP.x) / 2 + lean + GAP.y, s = up ? -1 : 1, start = up ? -8 : boss.h + 8;
    let near = beside.reduce((y, b) => (reach <= b.x ? y : up ? Math.min(y, b.top) : Math.max(y, b.bottom)), up ? 0 : boss.h) + s * GAP.row;
    const first = near - s * GAP.row / 2;
    let rail = 0; // later rows are reached through the gap nearest the middle of the first one
    rows.forEach((row, r) => {
      const xs = spanX(row).map((x) => x + lean), bus = near - s * GAP.row / 2;
      if (!r) rail = xs.slice(1).map((x) => x - GAP.x / 2).sort((a, b) => Math.abs(a) - Math.abs(b))[0] ?? 0;
      row.forEach((item, i) => {
        put(item, xs[i], up ? near - item.h : near, side);
        const cx = Math.round(xs[i]) + item.w / 2, end = up ? near : near + (item.gate || 0);
        lines.push({ to: item.id, pts: [[0, start], [0, first], ...(r ? [[rail, first], [rail, bus]] : []), [cx, bus], [cx, end]] });
      });
      near += s * (Math.max(...row.map((item) => item.h)) + GAP.row);
    });
  }
  const all = [...at.values()];
  const x = Math.min(...all.map((r) => r.x)), top = Math.min(...all.map((r) => r.y));
  const bounds = { x, y: top, w: Math.max(...all.map((r) => r.x + r.w)) - x, h: Math.max(...all.map((r) => r.y + r.h)) - top };
  return { at, lines, bounds };
}
// Every way to spread the teams over the four sides, in their standing order: left, right, above, below.
function* spreads(cells) {
  const n = cells.length;
  for (let t = 0; t <= Math.min(n, 4); t++)
    for (let d = 0; d <= Math.min(n - t, 4); d++)
      for (let l = 0; l <= n - t - d; l++) {
        const count = { L: l, R: n - t - d - l, T: t, D: d }, sides = new Map();
        for (let i = 0; i < n;) for (const side of SIDES) if (count[side] > 0) { count[side]--; sides.set(cells[i++].id, side); }
        yield sides;
      }
}
// What an arrangement gives up for not being an even circle: teams crowded on a side, a side without its
// opposite, and direct reports on a side that is taken. Up to four teams always stand left and right, then
// above, then below; with more the shape of the window has a say.
function uneven(sides, solos, front) {
  const count = { L: 0, R: 0, T: 0, D: 0 };
  for (const side of sides.values()) count[side]++;
  const taken = count[front];
  if (front === "R") count.R++;
  const { L: l, R: r, T: t, D: d } = count, n = l + r + t + d, low = Math.floor(n / 4);
  const crowd = l * l + r * r + t * t + d * d - (4 * low * low + (n % 4) * (2 * low + 1)); // over an even spread
  return (n > 4 ? 0.04 : 0.25) * crowd + 0.35 * Math.abs(l - r) + (n > 1 && !l && !r ? 0.4 : 0) + 0.02 * d + 0.03 * Math.max(0, d - t)
    + (solos.length ? (taken ? (count[front === "T" ? "D" : "T"] ? 0.1 : 0.3) : 0) + (front === "D" ? 0.01 : 0) : 0);
}
// The arrangement that shows the whole floor largest among the even ones.
function choosePlan(blocks, room, kept, settled) {
  const { cells, solos, rest } = blocks;
  const draw = (sides, front, loose) => {
    const plan = planFloor(blocks, sides, front, loose), b = plan.bounds;
    const size = Math.min(room.w / Math.max(b.w, rest?.w || 0), room.h / (b.h + (rest ? rest.h + GAP.rest : 0)), FIT);
    return { ...plan, sides, front, loose, crew, value: size * (1 - Math.min(0.9, uneven(sides, solos, front))) };
  };
  const crew = [...cells, ...solos].map((item) => item.id);
  // One or two of them balance a single team from the other side.
  const fronts = !solos.length ? ["T"] : cells.length === 1 && solos.length < 3 ? ["T", "D", "R"] : ["T", "D"];
  let old = null;
  if (kept) {
    // What already stands keeps its side. A newcomer takes the best one left, or, while the reader is looking
    // at something, the one that moves the others least.
    const shift = (a, b) => [...a].reduce((sum, [id, r]) => sum + Math.abs(r.x - b.get(id).x) + Math.abs(r.y - b.get(id).y), 0);
    const sides = new Map(cells.filter((cell) => kept.sides.has(cell.id)).map((cell) => [cell.id, kept.sides.get(cell.id)]));
    for (const cell of cells.filter((item) => !sides.has(item.id))) {
      const standing = cells.filter((item) => sides.has(item.id));
      const before = planFloor({ ...blocks, cells: standing }, sides, kept.front, kept.loose).at;
      const best = SIDES.map((side) => {
        const next = new Map(sides).set(cell.id, side), plan = planFloor({ ...blocks, cells: [...standing, cell] }, next, kept.front, kept.loose);
        return { side, off: uneven(next, solos, kept.front), moved: settled ? shift(before, plan.at) : 0 };
      }).sort((a, b) => a.moved - b.moved || a.off - b.off)[0];
      sides.set(cell.id, best.side);
    }
    old = draw(sides, kept.front, kept.loose);
    if (settled) return old;
  }
  let best = null;
  for (const sides of spreads(cells)) for (const front of fronts) for (const loose of [false, true]) {
    const plan = draw(sides, front, loose);
    if (!best || plan.value > best.value) best = plan;
  }
  // The same people stay where they are when the window changes, unless that costs them a good deal of size.
  const same = kept?.crew?.length === crew.length && crew.every((id) => kept.crew.includes(id));
  return old && old.value >= best.value * (same ? 0.75 : 0.96) ? old : best;
}
// Rounded corners for an orthogonal route.
function wireD(points) {
  const pts = points.filter((p, i) => !i || Math.hypot(p[0] - points[i - 1][0], p[1] - points[i - 1][1]) > 0.5);
  let d = `M${pts[0][0]} ${pts[0][1]}`;
  for (let i = 1; i < pts.length - 1; i++) {
    const [px, py] = pts[i - 1], [x, y] = pts[i], [nx, ny] = pts[i + 1];
    const a = Math.hypot(x - px, y - py), b = Math.hypot(nx - x, ny - y), r = Math.min(12, a / 2, b / 2);
    d += ` L${x - ((x - px) / a) * r} ${y - ((y - py) / a) * r} Q${x} ${y} ${x + ((nx - x) / b) * r} ${y + ((ny - y) / b) * r}`;
  }
  const end = pts.at(-1);
  return `${d} L${end[0]} ${end[1]}`;
}

// ---------------------------------------------------------------- orbit: the camera
const Orbit = (() => {
  const stage = el.office, world = el.floor;
  if (!el.wires || !stage?.addEventListener) return null;
  const ZOOM = { min: 0.45, max: 2.4, focus: 1.45 };
  const PAD = { x: 22, top: 12, bottom: 54 }; // the overview leaves the camera buttons' strip free
  const FOCUS_PAD = 36;
  const EDGE = 120; // this much of the floor always stays in view
  const DRAG = 5;
  // The further out the overview's camera has to be, the larger the text is set in the world, so that it reads
  // on the stage. The size is picked with the arrangement, at rest in the overview, and never by the camera:
  // zooming only moves and scales the finished picture.
  const TEXT = [1.2, 1.4, 1.6, 1.8, 2], READ = 1.15;
  const clamp = (value, low, high) => Math.min(Math.max(value, low), high);
  let cam = { x: 0, y: 0, k: 1 };
  let shown = ""; // the transform as written: read back, a browser spells it its own way
  let view = null; // null: the whole floor; { scope }: a team, a desk or a meeting; { free }: where the reader left it
  let detail = null; // the scope whose block shows its members by name; everywhere else they are faces only
  let text = 0; // --u: the text's size in the world
  let gliding = 0, owed = false; // the timer of a camera move under way, and whether a layout waits for its end
  let kept = null; // which side each block stands on
  let bounds = null;
  let drawn = false;
  const placed = new Map(); // node -> its place, to glide from
  const on = () => world.dataset.layout === "orbit";
  const visible = () => on() && stage.clientWidth > 0 && stage.clientHeight > 0;
  const motion = () => {
    const css = getComputedStyle(world);
    return { duration: parseFloat(css.getPropertyValue("--dur-camera")) || 0, easing: css.getPropertyValue("--ease-camera").trim() || "ease" };
  };

  // A place in the world, from the layout alone: what the camera does never shows in it.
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
    const most = clamp(2.2 / text, 1.2, ZOOM.focus); // text set large needs less of it
    const k = clamp(Math.min((w - 2 * FOCUS_PAD) / r.w, (h - 2 * FOCUS_PAD) / r.h), ZOOM.min, most);
    return { k, x: w / 2 - (r.x + r.w / 2) * k, y: h / 2 - (r.y + r.h / 2) * k };
  }
  const hold = ({ x, y, k }) => ({
    k,
    x: clamp(x, EDGE - (bounds.x + bounds.w) * k, stage.clientWidth - EDGE - bounds.x * k),
    y: clamp(y, EDGE - (bounds.y + bounds.h) * k, stage.clientHeight - EDGE - bounds.y * k),
  });
  // What a conversation looks like on the floor: a member stands for its whole team.
  function targetOf(scope) {
    if (scope.kind === "room") return state.roomRecs.get(scope.id)?.el || el.boss;
    const key = scope.key || scope.lead;
    if (!key) return el.boss;
    const node = state.deskRecs.get(key)?.el || state.deskRecs.get(scope.lead)?.el
      || [...el.desks.querySelectorAll(".optimized .desk")].find((desk) => desk.dataset.key === key);
    return node?.closest(".pod, .folded-team") || node || el.desks.querySelector(".optimized");
  }
  function apply(next, raw = false) {
    cam = next;
    world.classList.toggle("raw", raw);
    const transform = `translate3d(${cam.x.toFixed(2)}px, ${cam.y.toFixed(2)}px, 0) scale(${cam.k.toFixed(4)})`;
    if (shown === transform) return;
    world.style.transform = shown = transform;
    hidePeek();
    clearTimeout(gliding);
    gliding = raw || !drawn || !canAnimate() ? 0 : setTimeout(() => {
      gliding = 0;
      if (owed) place();
    }, motion().duration + 40);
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
  // Going to a block or back moves the camera and fades names in or out. Nothing is laid out for it: what the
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
    if (!on() || !scope || scope.kind === "isolated") return;
    look(scope.kind === "all" || scope.kind === "origin" ? null : scope);
  }
  // A gesture takes over from wherever a running move has got to.
  function grab() {
    const now = getComputedStyle(world).transform;
    if (!now || now === "none") return;
    const m = new DOMMatrixReadOnly(now);
    cam = { x: m.e, y: m.f, k: m.a };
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
  // The middle of the figure in a block, which a line to it meets and which stays put when the block changes.
  const figureOf = (node) => {
    const scene = node.querySelector(".scene");
    if (!scene?.offsetWidth) return { x: node.offsetWidth / 2, y: node.offsetHeight / 2 };
    const r = box(scene), b = box(node);
    return { x: r.x - b.x + r.w / 2, y: r.y - b.y + r.h * 0.42 };
  };
  const sizes = new ResizeObserver(() => requestAnimationFrame(() => place()));
  const block = (node) => ({ id: node, w: node.offsetWidth, h: node.offsetHeight });
  // A team's size beside the supervisor and its size above or below. Both are measured once and again only
  // when the team itself has changed.
  const shapes = new WeakMap();
  function team(node) {
    const side = node.dataset.side, what = [node.className.includes("shut"), node.style.getPropertyValue("--n"), text].join();
    const known = shapes.get(node), now = known && (side === "L" || side === "R" ? known.across : known.upright);
    if (side && known?.what === what && now.w === node.offsetWidth && now.h === node.offsetHeight) return known;
    const turned = (to) => {
      setAttr(node, "data-side", to);
      return { ...block(node), eye: figureOf(node).y };
    };
    const shape = { id: node, what, across: turned("L"), upright: turned("T") };
    if (side) setAttr(node, "data-side", side);
    shapes.set(node, shape);
    return shape;
  }
  // Everyone's place at the present size of the text. Nothing moves yet.
  function survey({ pods, rooms, solos, rest }) {
    const cells = [...pods.map(team), ...rooms.map(block)], scene = state.bossRec.scene, actions = el.boss.querySelector(".boss-actions");
    // Blocks keep the order they arrived in, whatever the payload sorts first.
    if (kept) cells.sort((a, b) => (kept.order.get(a.id) ?? Infinity) - (kept.order.get(b.id) ?? Infinity) || 0);
    const boss = { ...block(el.boss), eye: figureOf(el.boss).y, eyeHalf: scene.offsetWidth / 2 + 6, waist: actions && box(actions).y - box(el.boss).y - 6 };
    const plan = choosePlan({ boss, cells, rest: rest && block(rest),
      solos: solos.map((node) => ({ ...block(node), eye: figureOf(node).y, gate: node.querySelector(".say:empty") ? 20 * text + 6 : 0 })) },
    { w: stage.clientWidth - 2 * PAD.x, h: stage.clientHeight - PAD.top - PAD.bottom }, kept, Boolean(view));
    const spots = new Map(plan.at);
    let b = plan.bounds;
    if (rest) {
      rest.style.setProperty("--rest-w", `${Math.round(Math.max(b.w, 720))}px`);
      const w = rest.offsetWidth, h = rest.offsetHeight, y = b.y + b.h + GAP.rest, x = Math.round(-w / 2), left = Math.min(b.x, x);
      spots.set(rest, { x, y, w, h });
      b = { x: left, y: b.y, w: Math.max(b.x + b.w, x + w) - left, h: y + h - b.y };
    }
    return { spots, lines: plan.lines, bounds: b, reads: fit(b).k * text,
      kept: { sides: plan.sides, front: plan.front, loose: plan.loose, crew: view ? kept?.crew : plan.crew, order: new Map(cells.map((cell, i) => [cell.id, i])) } };
  }
  function arrange(blocks) {
    const at = (size) => {
      if (size !== text) world.style.setProperty("--u", `${(text = size)}px`);
      return survey(blocks);
    };
    let found = at(text || TEXT[0]);
    if (drawn && (view || ((found.reads >= READ * 0.9 || text === TEXT.at(-1)) && (found.reads <= READ * 1.3 || text === TEXT[0])))) return found;
    for (const size of TEXT) if ((found = at(size)).reads >= READ) break;
    return found;
  }
  function place() {
    if (!visible() || !state.bossRec) return;
    mark();
    const pods = [...el.desks.querySelectorAll(".pod")], rooms = [...el.rooms.children];
    const solos = el.direct.hidden ? [] : [...el.direct.querySelector(".pod-grid").children];
    const rest = el.desks.querySelector(".optimized") || el.desks.querySelector(".zone-empty");
    const all = [el.boss, ...pods, ...rooms, ...solos, ...(rest ? [rest] : [])];
    // While the camera is on its way only someone who has no place yet is worth laying out for.
    owed = Boolean(gliding) && all.length === placed.size && all.every((node) => placed.has(node));
    if (owed) return settle();
    const { spots, lines, ...found } = arrange({ pods, rooms, solos, rest });
    ({ bounds, kept } = found);
    let moved = false;
    for (const node of pods) setAttr(node, "data-side", spots.get(node).side);
    for (const [node, spot] of spots) {
      const was = placed.get(node), figure = figureOf(node);
      Object.assign(spot, { fx: spot.x + figure.x, fy: spot.y + figure.y });
      if (!was) sizes.observe(node);
      if (was?.x === spot.x && was.y === spot.y && was.fx === spot.fx && was.fy === spot.fy && node.style.left) continue;
      node.style.left = `${spot.x}px`;
      node.style.top = `${spot.y}px`;
      if (!was || !drawn || !canAnimate()) continue;
      moved = true;
      node.animate([{ translate: `${was.fx - spot.fx}px ${was.fy - spot.fy}px` }, { translate: "0px 0px" }], motion());
    }
    for (const node of placed.keys()) if (!spots.has(node)) sizes.unobserve(node);
    placed.clear();
    for (const entry of spots) placed.set(...entry);
    wire(lines, moved);
    settle(!drawn);
    drawn = true;
  }
  const toneOf = (node) => {
    if (node.classList.contains("room")) return "run";
    const tones = (node.classList.contains("pod") ? [...node.querySelectorAll(".desk")] : [node]).map((desk) => desk.dataset.tone);
    return tones.includes("ask") ? "ask" : tones.includes("run") ? "run" : "rest";
  };
  function wire(lines, moved) {
    routes.clear();
    const paths = lines.map(({ to, pts }) => {
      const color = to.style.getPropertyValue("--team") || (to.classList.contains("room") ? "var(--show)" : "var(--office-wire)");
      const d = wireD(pts);
      routes.set(to, { from: el.boss, d, color });
      if (to.classList.contains("pod") && !to.classList.contains("shut")) {
        const middle = (node) => { const r = box(node), f = figureOf(node); return `${r.x + f.x} ${r.y + f.y}`; };
        const [lead, ...workers] = to.querySelectorAll(".desk");
        for (const desk of workers) routes.set(desk, { from: lead, d: `M${middle(lead)} L${middle(desk)}`, color });
      }
      return { d, color, tone: toneOf(to), port: pts.at(-1) };
    });
    const key = JSON.stringify(paths);
    if (key === el.wires.dataset.key) return;
    el.wires.dataset.key = key;
    const svg = (tag, attrs) => {
      const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
      return node;
    };
    // Where lines share a stretch, work lies over rest and a question over both.
    const rank = { rest: 0, run: 1, ask: 2 };
    paths.sort((a, b) => rank[a.tone] - rank[b.tone]);
    el.wires.replaceChildren(...paths.flatMap(({ d, color, tone, port }) => {
      const nodes = [svg("path", { d, class: tone }), svg("circle", { cx: port[0], cy: port[1], r: 4.5, class: tone })];
      for (const node of nodes) node.style.setProperty("--wire", color);
      return nodes;
    }));
    if (moved) el.wires.animate([{ opacity: 0 }, { opacity: 0, offset: 0.6 }, { opacity: 1 }], { duration: motion().duration });
  }
  // Another workspace, or linear, which lays the same nodes out as a page: nothing of the canvas may stay on them.
  function reset() {
    for (const node of placed.keys()) {
      sizes.unobserve(node);
      node.style.left = node.style.top = "";
      setAttr(node, "data-side", null);
    }
    placed.clear();
    world.style.transform = shown = "";
    world.classList.remove("raw");
    hidePeek();
    for (const node of world.querySelectorAll("[data-detail]")) setAttr(node, "data-detail", null);
    world.style.setProperty("--u", "");
    clearTimeout(gliding);
    kept = bounds = view = detail = null;
    text = gliding = 0;
    owed = drawn = false;
  }

  // ---- the hand
  let pan = null, swallow = false, rawTimer = 0;
  const still = () => { clearTimeout(rawTimer); rawTimer = setTimeout(() => { if (!pan?.moved) world.classList.remove("raw"); }, 120); };
  const scrolls = (target) => {
    const list = target.closest?.(".side-sec");
    return list && list.scrollHeight > list.clientHeight;
  };
  stage.addEventListener("pointerdown", (e) => {
    swallow = false;
    if (!visible() || !bounds || e.button || e.target.closest(".cam")) return;
    pan = { id: e.pointerId, x: e.clientX, y: e.clientY, moved: false };
  });
  window.addEventListener("pointermove", (e) => {
    if (!pan || e.pointerId !== pan.id) return;
    const dx = e.clientX - pan.x, dy = e.clientY - pan.y;
    if (!pan.moved) {
      if (Math.hypot(dx, dy) <= DRAG) return;
      grab();
      Object.assign(pan, { moved: true, from: cam });
      stage.classList.add("panning");
      // Keeps the drag going over the conversation's frames and outside the window.
      stage.setPointerCapture?.(pan.id);
    }
    moveTo({ k: pan.from.k, x: pan.from.x + dx, y: pan.from.y + dy }, true);
  });
  const drop = (e) => {
    if (!pan || e.pointerId !== pan.id) return;
    swallow = pan.moved;
    pan = null;
    stage.classList.remove("panning");
    if (!swallow) return;
    world.classList.remove("raw");
    setTimeout(() => { swallow = false; }, 80); // no click follows a drag that ended elsewhere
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
    if (!visible() || !bounds) return;
    const pinch = e.ctrlKey || e.metaKey;
    if (!pinch && scrolls(e.target)) return;
    e.preventDefault();
    if (!world.classList.contains("raw")) grab();
    const r = stage.getBoundingClientRect(), unit = e.deltaMode === 1 ? 16 : 1;
    if (pinch) zoom(Math.exp(-clamp(e.deltaY * unit, -60, 60) * 0.01), e.clientX - r.left, e.clientY - r.top, true);
    else moveTo({ k: cam.k, x: cam.x - e.deltaX * unit, y: cam.y - e.deltaY * unit }, true);
    still();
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
    still();
  });
  stage.addEventListener("click", (e) => {
    if (view && on() && !e.target.closest(".desk, .pod, .zone, .optimized, button, a, .cam")) wide();
  });
  // Tabbing to a desk outside the view brings it in; the browser's own scrolling would tear the world off the camera.
  stage.addEventListener("scroll", () => { if (on()) stage.scrollTop = stage.scrollLeft = 0; });
  stage.addEventListener("focusin", (e) => {
    if (!visible() || !bounds || !e.target.matches(":focus-visible") || e.target.closest(".cam")) return;
    const r = box(e.target), w = stage.clientWidth - covered(), h = stage.clientHeight;
    const x = r.x * cam.k + cam.x, y = r.y * cam.k + cam.y;
    const dx = clamp(0, 24 - x, w - 24 - x - r.w * cam.k), dy = clamp(0, 24 - y, h - 24 - y - r.h * cam.k);
    if (dx || dy) moveTo({ k: cam.k, x: cam.x + dx, y: cam.y + dy }, false);
  });
  // Whatever lies over the office has Escape first.
  const OVER = ["dialog[open]", ...[".ctx", ".side-popover", ".voice-menu", ".office-settings", ".office-usage", ".office-score"].map((cls) => `${cls}:not([hidden])`)].join(", ");
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented || !view || !visible()) return;
    if (e.target.closest?.("input, textarea, select, [contenteditable], dialog, [role=menu]")) return;
    if (document.querySelector(OVER)) return;
    wide();
  });
  const buttons = { out: () => zoom(1 / 1.25), fit: wide, in: () => zoom(1.25) };
  for (const button of $("cam")?.querySelectorAll("button") || []) button.addEventListener("click", buttons[button.dataset.cam]);

  // ---- a look without opening: rest the pointer on someone
  const peek = $("peek");
  let peekTimer = 0, peekKey = null;
  function hidePeek() {
    clearTimeout(peekTimer);
    peekKey = null;
    if (peek) peek.hidden = true;
  }
  function drawPeek(node) {
    const d = state.ctx?.desks.get(node.dataset.key);
    if (!d || !node.isConnected || pan?.moved) return;
    const last = state.ctx.c.messages.findLast((m) => m.desk === d.key && m.kind !== "typing" && m.text);
    peek.replaceChildren(...[
      h("b", {}, d.role || deskName(d)),
      h("small", {}, [d.role && deskName(d), cliOf(d), state.deskRecs.get(d.key)?.mood?.word].filter(Boolean).join(" · ")),
      last && h("p", {}, plain(last.text).slice(0, 160)),
    ].filter(Boolean));
    peek.hidden = false;
    const r = node.getBoundingClientRect(), s = stage.getBoundingClientRect(), half = peek.offsetWidth / 2, high = peek.offsetHeight;
    const above = r.top - s.top - 10 - high >= 8;
    peek.style.left = `${clamp(r.left + r.width / 2 - s.left, half + 10, s.width - half - 10)}px`;
    peek.style.top = `${above ? r.top - s.top - 10 - high : Math.min(r.bottom - s.top + 10, s.height - high - 10)}px`;
  }
  if (peek) {
    stage.addEventListener("pointerover", (e) => {
      const node = on() && e.pointerType !== "touch" ? e.target.closest(".desk") : null;
      if ((node?.dataset.key ?? null) === peekKey) return;
      hidePeek();
      if (!node || e.buttons) return;
      peekKey = node.dataset.key;
      // A face without a name under it says at once whose it is.
      peekTimer = setTimeout(() => drawPeek(node), node.matches(".worker") && !node.closest("[data-detail]") ? 120 : 420);
    });
    stage.addEventListener("pointerleave", hidePeek);
    stage.addEventListener("pointerdown", hidePeek);
  }

  new ResizeObserver(() => { if (visible() && state.bossRec && drawn) place(); }).observe(stage);
  return { on, place, reset, follow, wide, zoom, camera: () => ({ ...cam, view: !view ? "all" : view.scope ? "focus" : "free" }) };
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
