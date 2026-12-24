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
    h("h2.zone-h", {}, L("主管办公室", "Supervisor’s office"), rec.state, group, allMessages, AN.voice?.workspaceListen),
    (rec.row = h(
      "div.boss-row",
      {},
      // no speech bubble: the label below already says what the boss is waiting for
      h("div.boss-mid", {}, rec.scene, h("div.label", {}, rec.cli, rec.st), usage),
      rec.meets,
    )),
  );
  el.boss.onclick = () => {
    if (typeof ChatTerminal !== "undefined" && ChatTerminal?.openBoss?.()) return;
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
    access: h("span.tag.tag-access", {
      hidden: true,
      title: L("主管声明的访问等级，只是约定，不改变 CLI 的实际权限", "Access level declared by the supervisor; advisory only, does not change actual CLI permissions"),
    }),
  };
  rec.avatar = h("span.finished-face");
  rec.label = h("div.label", {}, rec.nm, h("div.cli", {}, rec.cliText), rec.role);
  rec.el = h("button.desk", { type: "button" },
    h("span.desk-tags", {}, rec.lead, rec.specialist, rec.reviewer, rec.effort, rec.access),
    rec.say, rec.avatar, rec.label);
  rec.d = d;
  rec.el.addEventListener("click", () => {
    const current = rec.d || d;
    // The first click locates the member in its group. A second click opens just this desk.
    const individual = state.drawer?.kind === "channel" && state.drawer.key === current.key && drawerVisible();
    openScope({ kind: "desk", key: current.key }, rec.el, { individual });
  });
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
  const corner = worker && !linear;
  rec.lead.hidden = !team || worker;
  setText(rec.lead, L("组长", "Lead"));
  rec.specialist.hidden = !d.bot;
  rec.reviewer.hidden = !worker || !d.swarm?.review || Boolean(d.bot);
  rec.specialist.classList.toggle("worker-badge", corner && !rec.specialist.hidden);
  rec.reviewer.classList.toggle("worker-badge", corner && !rec.reviewer.hidden);
  setText(rec.specialist, corner ? L("专", "Pro") : L(linear ? "专业" : "专业员工", "Specialist"));
  setText(rec.reviewer, corner ? L("审", "Rev") : L("评审", "Review"));
  setAttr(rec.specialist, "title", d.bot || null);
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
  rec.access.hidden = !d.access;
  setAttr(
    rec.el,
    "title",
    `${s.word}${led && `\n${led}`}\n${fullHandle(d)}\n${L(`首次出现 ${fullTime(d.first_seen)} · 最近 ${fullTime(d.last_active)}`, `First seen ${fullTime(d.first_seen)} · Last active ${fullTime(d.last_active)}`)}${d.identity?.model_source === "unknown" ? UNKNOWN_MODEL_NOTE : ""}`,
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
function deskSceneWidth() {
  const desk = el.floor?.querySelector?.(".desk:not(.finished)") || el.desks.querySelector(".desk");
  if (el.direct) return 112;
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
  const bossWidth = deskWidth > 0 ? `${Math.round(deskWidth * BOSS_SCALE)}px` : "";
  if (state.bossRec && state.bossRec.scene.style.width !== bossWidth)
    state.bossRec.scene.style.width = bossWidth;
  // Desks scale with the floor, so seats take the size their figures have at the desks.
  const drawn = el.desks.querySelector(".desk > .scene > .fig");
  const fig = drawn?.offsetWidth || (drawn && deskWidth > 0 ? Math.round(deskWidth * FIG_SHARE) : FIG);
  for (const rec of state.roomRecs.values()) {
    const m = rec.scene;
    if (!m.isConnected) continue;
    const avail = rec.el.clientWidth - 26;
    const slots = m.children.length;
    if (avail <= 0) complete = false;
    if (avail <= 0 || !slots) continue;
    const size = Math.min(fig, avail);
    const perRow = Math.min(slots, Math.max(1, Math.floor(avail / size)));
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
function wirePath(a, b, base, internal = false) {
  const rect = r => ({
    x: r.left - base.left, y: r.top - base.top,
    right: r.left - base.left + r.width, bottom: r.top - base.top + r.height,
    mid: r.left - base.left + r.width / 2,
  });
  const p = rect(a), q = rect(b);
  if (internal) {
    const turn = q.y - 10;
    if (turn <= p.bottom + 24)
      return `M${p.mid} ${p.bottom} V${turn} H${q.mid} V${q.y}`;
    const edge = p.x - 6;
    return `M${p.mid} ${p.bottom} v10 H${edge} V${turn} H${q.mid} V${q.y}`;
  }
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
  routes.clear();
  if (linearOffice()) {
    if (el.wires.dataset.key) {
      el.wires.replaceChildren();
      el.wires.dataset.key = "";
    }
    return;
  }
  const base = el.fx.getBoundingClientRect();
  if (!base.width) return;
  const paths = [];
  const link = (from, to, color, internal = false) => {
    const a = from.getBoundingClientRect(), b = to.getBoundingClientRect();
    if (!a.width || !b.width) return;
    const d = wirePath(a, b, base, internal);
    routes.set(to, { from, d, color });
    if (!to.classList.contains("worker")) paths.push([d, color, internal]);
  };
  for (const pod of el.desks.querySelectorAll(".pod")) {
    const color = pod.style.getPropertyValue("--team");
    link(el.boss, pod, color);
    const [lead, ...workers] = pod.querySelectorAll(".desk");
    if (lead && !pod.classList.contains("shut"))
      for (const desk of workers) link(lead, desk, color, true);
  }
  if (!el.direct.hidden) link(el.boss, el.direct, "var(--task)");
  for (const room of el.rooms.children) link(el.boss, room, "var(--show)");
  const key = JSON.stringify(paths);
  if (key === el.wires.dataset.key) return;
  el.wires.dataset.key = key;
  el.wires.replaceChildren(...paths.flatMap(([d, color, internal]) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", "path");
    node.setAttribute("d", d);
    node.style.stroke = color;
    if (internal) return [node];
    const port = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    const end = node.getPointAtLength(node.getTotalLength());
    port.setAttribute("cx", end.x);
    port.setAttribute("cy", end.y);
    port.setAttribute("r", "4");
    port.style.fill = "var(--bg)";
    port.style.stroke = color;
    port.style.strokeDasharray = "none";
    return [node, port];
  }));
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
      dest = pod && ctx.channels.owner.get(m.id) && !pod.classList.contains("shut") ? desk : pod || el.direct;
    }
    const route = routes.get(dest);
    if (!route) return;
    const outgoing = isSender(m);
    const kind = m.kind === "approval" ? "ask" : m.status === "failed" ? "failed"
      : m.kind === "steer" || m.kind === "forward" ? "forward" : outgoing ? "dispatch" : "return";
    fly(kind, outgoing ? route.from : dest, outgoing ? dest : route.from, i * 160);
  });
}

if (el.wires) {
  const layoutKey = "agentnave.office.layout";
  const choices = $("floor-layout").querySelectorAll("button");
  const choose = layout => {
    el.floor.dataset.layout = layout;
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
  new ResizeObserver(() => requestAnimationFrame(drawWires)).observe(el.floor);
}
