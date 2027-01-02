"use strict";
setInterval(() => {
  if (AN.isHidden()) return;
  for (const rec of state.nodes.values()) {
    if (rec.kind === "typing" && rec.el.isConnected) tickTyping(rec);
  }
}, 1000);
function applyFolds(records) {
  // Keep geometry reads together: alternating styles and scrollHeight for each message
  // forces the browser to lay out the whole conversation again for every bubble.
  const progLimit = typeof PROGRESS_FOLD_PX === "number" ? PROGRESS_FOLD_PX : 82;
  const visible = [...records]
    .filter((rec) => rec.more && rec.bub && (rec.kind !== "notice" || rec.el.classList?.contains?.("has-progress")) && rec.el.isConnected && rec.el.offsetParent)
    .map((rec) => ({
      rec,
      open: state.expanded.has(rec.id),
      hasProgress: Boolean(rec.progress && !rec.progress.hidden),
      body: rec.kind === "notice" ? rec.detail : rec.md,
    }));
  for (const { rec, open, hasProgress, body } of visible) {
    rec.bub.classList.toggle("has-progress", hasProgress);
    rec.bub.classList.toggle("fold", !open && !hasProgress);
    rec.progress?.classList.toggle("fold", !open && hasProgress);
    body?.classList.toggle("fold", !open && hasProgress);
  }
  const measured = visible.map(({ rec, open, hasProgress, body }) => {
    if (hasProgress) {
      const progOver = rec.progress.scrollHeight > progLimit + 4;
      const bodyOver = rec.message?.truncated === true || (body ? body.scrollHeight > FOLD_PX + 6 : false);
      return { rec, open, hasProgress, body, progOver, bodyOver, overflows: progOver || bodyOver };
    }
    // A peer always has more to show than its one line.
    const overflows = rec.message?.truncated === true || rec.el.dataset.peer !== undefined || rec.el.dataset.brief !== undefined || rec.bub.scrollHeight > FOLD_PX + 6;
    return { rec, open, hasProgress, body, progOver: false, bodyOver: false, overflows };
  });
  for (const { rec, open, hasProgress, body, progOver, bodyOver, overflows } of measured) {
    rec.more.hidden = !overflows;
    rec.more.textContent = open ? L("收起", "Show less")
      : rec.bodyLoading ? L("加载中…", "Loading…")
      : rec.bodyError ? L("重试全文", "Retry full text")
      : L("展开全文", "Show more");
    rec.more.disabled = Boolean(rec.bodyLoading);
    rec.more.setAttribute("aria-expanded", open ? "true" : "false");
    rec.bub.classList.toggle("fold", !open && !hasProgress && overflows);
    rec.progress?.classList.toggle("fold", !open && hasProgress && progOver);
    body?.classList.toggle("fold", !open && hasProgress && bodyOver);
    rec.dirty = false;
  }
}
function measureAll() {
  applyFolds(state.nodes.values());
}

// ---------------------------------------------------------------- conversation column
function openScope(scope, opener, at, lit) { // `at`: the message to go to in a member's list; `lit`: see locateMember
  if (opener) state.opener = opener;
  const officeTop = el.office?.scrollTop ?? 0;
  const floorW = el.floor?.clientWidth ?? 0;
  const anchor = opener && el.office?.contains?.(opener) ? opener : null;
  const anchorTop = anchor?.getBoundingClientRect?.().top ?? null;
  const before = state.scopeKey;
  state.drawer = scope.kind === "desk" && state.ctx?.channels ? ChatSwarm.deskScope(scope.key, state.ctx) : scope;
  state.convOpen = true;
  const revealed = state.drawer.kind === "channel" && state.drawer.key ? ChatSwarm.reveal(state.drawer.key, state.ctx) : null;
  // picking a desk or room is asking to read it; a click inside the peeking column keeps it folded
  if (!state.convPeek) setCollapsed(false);
  if (state.chat) renderAll(state.chat);
  if (el.office && el.floor) {
    if (el.floor.clientWidth === floorW) {
      el.office.scrollTop = officeTop + (state.officeShift || 0);
    } else if (anchorTop != null && anchor.isConnected) {
      el.office.scrollTop += anchor.getBoundingClientRect().top - anchorTop;
    }
  }
  revealed?.scrollIntoView?.({ block: "nearest" });
  if (typeof Orbit !== "undefined") Orbit?.follow(state.drawer, opener);
  if (state.drawer.kind === "channel" && state.drawer.key) locateMember(state.drawer.key, state.scopeKey !== before, at, lit);
  if (overlay.matches) el.tl.focus({ preventScroll: true });
}
function closeConv() {
  state.convOpen = false;
  if (state.chat) renderAll(state.chat);
  const opener = state.opener;
  state.opener = null;
  if (opener?.isConnected) opener.focus({ preventScroll: true });
}
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && overlay.matches && state.convOpen) closeConv();
});
$("dr-close").addEventListener("click", closeConv);
function setCollapsed(on) {
  if (state.convCollapsed === on) return;
  state.convCollapsed = on;
  state.convPeek = false; // a docked or newly folded column is not peeking
  el.app.removeAttribute("data-conv-peek");
  store(COLLAPSED_KEY, on ? "1" : null);
}
// An unfolded column slides in via interruptible WAAPI (zero forced reflow, safe when blurred). A fold
// that is caught halfway turns around from where the panel is: the slide starts at its current place
// and shortens by what is left of the way, and a fold over a slide in progress takes it over, so
// nothing jumps back to a start.
const panelSlides = new WeakMap();
function panelPose(panel) {
  const cs = getComputedStyle(panel);
  const m = cs.transform === "none" ? null : new DOMMatrixReadOnly(cs.transform);
  return { x: m?.m41 ?? 0, opacity: Number(cs.opacity) };
}
function slideIn(panel, offset = null, open = true, atRest = false) {
  if (!panel || typeof panel.animate !== "function") return;
  const motion = globalThis.ANMotion;
  if (!motion?.visibleAndFocused?.()) return;
  const isRed = motion.reduced();
  const edge = offset ?? (panel.classList?.contains?.("conv") ? "100%" : "-100%");
  const sign = String(edge).startsWith("-") ? -1 : 1;
  const full = String(edge).endsWith("%") ? sign * panel.offsetWidth * (Math.abs(parseFloat(edge)) / 100) : parseFloat(edge);
  const was = panelSlides.get(panel);
  const pose = panelPose(panel);
  // Halfway: some of the way travelled, not yet gone and not yet at rest.
  const midway = pose.opacity > 0.02 && (pose.opacity < 0.98 || Math.abs(pose.x) > 1);
  was?.cancel?.();
  panelSlides.delete(panel);
  const toward = (x, opacity) => ({ transform: `translate3d(${x}px, 0, 0)`, opacity });
  let frames, left;
  if (open) {
    const from = midway ? pose : { x: full, opacity: isRed ? 0 : 0.85 };
    left = Math.min(1, Math.abs(from.x) / (Math.abs(full) || 1) || 1);
    frames = isRed ? [{ opacity: midway ? from.opacity : 0 }, { opacity: 1 }] : [toward(from.x, from.opacity), toward(0, 1)];
  } else {
    // Only a slide in progress needs taking over: a panel at rest folds by its stylesheet, unless it has none (atRest).
    if (!midway && !atRest) return;
    const at = midway ? pose : { x: 0, opacity: 1 };
    left = 1 - Math.min(1, Math.abs(at.x) / (Math.abs(full) || 1));
    frames = isRed ? [{ opacity: at.opacity }, { opacity: 0 }] : [toward(at.x, at.opacity), toward(full, 0)];
  }
  const base = open ? motion.ms("--dur-slide", isRed ? 110 : 280) : motion.ms("--dur-slide-out", isRed ? 90 : 220);
  const anim = panel.animate(frames, { duration: Math.max(60, base * Math.max(0.25, left)), easing: isRed ? "linear" : motion.EASE_OUT });
  panelSlides.set(panel, anim);
}
el.convToggle.addEventListener("click", () => {
  setCollapsed(!state.convCollapsed);
  slideIn(el.drawer, null, !state.convCollapsed);
  if (state.chat) renderAll(state.chat);
});

// The workspace column folds away the same way; the grid itself is told through data-side.
// Between 761 and 1100px the list is a 64px rail that never folds away: its button lays the full list over
// the office and back instead (the peek stays until a click outside it, Escape, or a choice in it).
const railMode = () => rail.matches && !narrow.matches;
function renderSideToggle() {
  const L = AN.L || ((zh) => zh);
  const rail = railMode();
  const shut = rail ? !state.sidePeek : state.sideCollapsed;
  const label = shut ? L("显示项目列表", "Show project list") : L("隐藏项目列表", "Hide project list");
  const side = rail || !state.sideCollapsed ? "on" : "off";
  if (el.app.dataset.side !== side) el.app.dataset.side = side;
  setAttr(el.sideToggle, "aria-expanded", shut ? "false" : "true");
  setAttr(el.sideToggle, "aria-label", label);
  setAttr(el.sideToggle, "title", label);
}
function toggleRailPeek(on) {
  setPeek("side", on);
  slideIn(el.app.querySelector(".side"), null, on);
  renderSideToggle();
}
el.sideToggle.addEventListener("click", () => {
  if (railMode()) return toggleRailPeek(!state.sidePeek);
  state.sideCollapsed = !state.sideCollapsed;
  store(SIDE_COLLAPSED_KEY, state.sideCollapsed ? "1" : null);
  state.sidePeek = false;
  el.app.removeAttribute("data-side-peek");
  slideIn(el.app.querySelector(".side"), null, !state.sideCollapsed);
  renderSideToggle();
});
renderSideToggle();
const sideColumn = el.app.querySelector(".side");
document.addEventListener(
  "pointerdown",
  (e) => {
    if (!railMode() || !state.sidePeek) return;
    if (!sideColumn.contains(e.target) && !el.sideToggle.contains(e.target)) toggleRailPeek(false);
  },
  true,
);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && railMode() && state.sidePeek) toggleRailPeek(false);
});
sideColumn.addEventListener("click", (e) => {
  if (railMode() && state.sidePeek && e.target.closest?.(".gi")) toggleRailPeek(false);
});

// A folded column slides over the office while the pointer is on its top-bar button or the window's
// edge, and goes 300ms after the pointer and the focus have both left it. The saved fold is untouched.
const PEEK_EDGE = 6;
const PEEK_DELAY = 300;
const PEEK = {
  side: { panel: el.app.querySelector(".side"), button: el.sideToggle, can: () => state.sideCollapsed && !rail.matches, atEdge: (x) => x <= PEEK_EDGE },
  conv: { panel: el.drawer, button: el.convToggle, can: () => state.convCollapsed && !overlay.matches, atEdge: (x) => x >= innerWidth - PEEK_EDGE },
};
const peekTimers = {};
function setPeek(name, on) {
  if (state[`${name}Peek`] === on) return;
  state[`${name}Peek`] = on;
  el.app.toggleAttribute(`data-${name}-peek`, on);
  if (name === "conv" && state.chat) renderAll(state.chat); // the drawer is hidden while folded
}
function showPeek(name) {
  clearTimeout(peekTimers[name]);
  if (PEEK[name].can()) setPeek(name, true);
}
function hidePeekSoon(name) {
  const { panel, button } = PEEK[name];
  clearTimeout(peekTimers[name]);
  if (name === "side" && railMode()) return; // the rail's list stays until it is dismissed
  peekTimers[name] = setTimeout(() => {
    // only keyboard focus holds it open; a click leaves focus behind that the pointer has already left
    if (panel.matches(":hover") || button.matches(":hover") || panel.querySelector(":focus-visible")) return;
    setPeek(name, false);
  }, PEEK_DELAY);
}
for (const [name, { panel, button }] of Object.entries(PEEK)) {
  button.addEventListener("pointerenter", () => showPeek(name));
  button.addEventListener("pointerleave", () => hidePeekSoon(name));
  panel.addEventListener("pointerleave", () => hidePeekSoon(name));
  panel.addEventListener("focusout", () => hidePeekSoon(name));
}
// Listening on the whole document leaves nothing at the edge to cover the office or its scrollbar.
document.addEventListener("pointermove", (e) => {
  if (e.buttons) return;
  for (const [name, { atEdge }] of Object.entries(PEEK))
    if (atEdge(e.clientX) && e.clientY >= el.app.getBoundingClientRect().top) showPeek(name);
});

// Drag the borders between the three columns. Each width is a share of the window, kept between
// a minimum and a maximum so the office in the middle never gets squeezed out.
const SPLITS = {
  side: { key: "agentnave.office.side", min: 0.14, max: 0.28, floor: 240, css: "--side-w" },
  conv: { key: "agentnave.office.conv", min: 0.22, floor: 300, css: "--conv-w" },
};
function maxShare(name) {
  if (name === "side") return SPLITS.side.max;
  const appW = el.app.getBoundingClientRect().width;
  if (!appW) return 0.72;
  const sideW = state.sideCollapsed ? 0 : (el.app.querySelector(".side")?.getBoundingClientRect().width || 248);
  return Math.max(SPLITS[name].min, (appW - sideW - 350) / appW);
}
function applySplit(name, share, max = share == null ? 0 : maxShare(name)) {
  const s = SPLITS[name];
  const handle = el.app.querySelector(`[data-split="${name === "side" ? "side" : "conv"}"]`);
  if (share == null) {
    el.app.style.removeProperty(s.css);
    handle.removeAttribute("aria-valuenow");
    return;
  }
  const clamped = Math.min(max, Math.max(s.min, share));
  if (name === "side") {
    el.app.style.setProperty(s.css, `max(${s.floor}px, ${(clamped * 100).toFixed(2)}%)`);
  } else {
    el.app.style.setProperty(s.css, `min(max(${s.floor}px, ${(clamped * 100).toFixed(2)}%), calc(100vw - var(--side-used, 248px) - 350px))`);
  }
  handle.setAttribute("aria-valuenow", String(Math.round(clamped * 100)));
  return clamped;
}
for (const [name, s] of Object.entries(SPLITS)) {
  const saved = Number(stored(s.key));
  if (saved) applySplit(name, saved);
}
for (const slot of ["side", "conv"]) {
  const handle = el.app.querySelector(`[data-split="${slot}"]`);
  const activeName = () => slot;
  handle.setAttribute("aria-valuemin", String(SPLITS[slot].min * 100));
  handle.setAttribute("aria-valuemax", String(slot === "side" ? SPLITS.side.max * 100 : 75));
  const current = () => {
    const col = slot === "side" ? handle.parentElement : el.drawer;
    return col.getBoundingClientRect().width / el.app.getBoundingClientRect().width;
  };
  const save = (name, share) => store(SPLITS[name].key, share == null ? null : share.toFixed(4));
  handle.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const name = activeName();
    // Measured once, written once a frame: asked for between two writes, a size has the page laid out for every report of the mouse.
    const r = el.app.getBoundingClientRect(), max = maxShare(name);
    handle.setPointerCapture(e.pointerId);
    el.app.classList.add("resizing");
    let last = null, x = 0, beat = 0;
    const draw = () => {
      beat = 0;
      last = applySplit(name, (slot === "side" ? x - r.left : r.right - x) / r.width, max);
    };
    const move = (ev) => { x = ev.clientX; beat ||= requestAnimationFrame(draw); };
    const end = () => {
      handle.removeEventListener("pointermove", move);
      if (beat) { cancelAnimationFrame(beat); draw(); }
      el.app.classList.remove("resizing");
      if (last == null) return;
      save(name, last);
      dispatchEvent(new Event("agentnave:resized"));
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("lostpointercapture", end, { once: true });
  });
  handle.addEventListener("mousedown", (e) => e.preventDefault()); // selects no text on the way
  // Double-click returns to the default width.
  handle.addEventListener("dblclick", () => {
    const name = activeName();
    applySplit(name, null);
    save(name, null);
  });
  handle.addEventListener("keydown", (e) => {
    const step = { ArrowLeft: -0.01, ArrowRight: 0.01 }[e.key];
    if (!step) return;
    e.preventDefault();
    const name = activeName();
    save(name, applySplit(name, current() + (slot === "side" ? step : -step)));
  });
}
el.drAll.addEventListener("click", () => openScope({ kind: "all" }));
el.drBack.addEventListener("click", backToLead);
// A collapsed peer opens from anywhere on its bubble, as its button says.
el.inner.addEventListener("click", (event) => {
  if (event.target.closest(".more")) return;
  event.target.closest("[data-peer] .bub.fold")?.parentElement.querySelector(".more")?.click();
});

// Messages of the open scope. A desk's conversation is its own messages (private and meeting) plus
// the boss prompts that were addressed to it.
function inScope(m, ctx) {
  const d = state.drawer;
  if (d.kind === "all") return true;
  if (d.kind === "room") return m.conversation === d.id;
  return inDesk(m, d.key, ctx);
}
function inDesk(m, key, ctx) {
  if (m.desk === key) return true;
  if (Array.isArray(m.to) && m.to.some((t) => t?.key === key)) return true;
  return (m.recipients || []).some(
    (r) => r.seat && ctx.seatDesk.get(`${m.conversation}|${r.seat}`) === key,
  );
}
function roomIcon() {
  return h("img.dr-ico-img", { src: "/art/office/meeting-icon.webp", alt: "", draggable: false });
}
function scopeHead(c, ctx, shown) {
  const d = state.drawer;
  if (d.kind === "channel") return channelHead(ctx, d, shown);
  const real = shown.filter((m) => m.kind !== "typing").length;
  if (d.kind === "desk") {
    const desk = ctx.desks.get(d.key);
    if (desk)
      return {
        key: `desk|${d.key}|${ctx.logo ? modelLogoKey(desk) : deskChar(desk)}|${!!ctx.logo}`,
        ico: () => ctx.logo?.(desk) || ART.head(deskChar(desk)),
        title: deskName(desk),
        sub: `${cliOf(desk)}${desk.role ? ` · ${desk.role}` : ""} · ${AN.plural ? AN.plural(real, "{count} 条消息", "{count} message", "{count} messages") : L(`${real} 条消息`, real === 1 ? "1 message" : `${real} messages`)}`,
      };
  }
  if (d.kind === "room") {
    const room = ctx.rooms.get(d.id);
    if (room) {
      const first = ctx.desks.get(room.seats[0]?.desk) || {};
      return {
        key: `room|${d.id}|${ctx.logo ? modelLogoKey(first) : ""}`,
        ico: () => ctx.logo?.(first) || roomIcon(),
        title: room.title,
        sub: AN.plural
          ? AN.plural(room.seats.length, `会议室 · {count} 位 · ${roundText(room)}`, `Meeting room · {count} seat · ${roundText(room)}`, `Meeting room · {count} seats · ${roundText(room)}`)
          : L(`会议室 · ${room.seats.length} 位 · ${roundText(room)}`, room.seats.length === 1 ? `Meeting room · 1 seat · ${roundText(room)}` : `Meeting room · ${room.seats.length} seats · ${roundText(room)}`),
      };
    }
  }
  const bossLabel = AN.groupLabel ? AN.groupLabel(c) : c.label;
  return {
    key: `all|${c.host}|${bossLabel}`,
    ico: () => hostTile(c.app || c.host, bossLabel),
    title: L("主管", "Supervisor"),
    sub: AN.plural
      ? AN.plural(real, `${bossLabel} · 全部消息 {count} 条`, `${bossLabel} · {count} message`, `${bossLabel} · {count} messages`)
      : L(`${bossLabel} · 全部消息 ${real} 条`, real === 1 ? `${bossLabel} · 1 message` : `${bossLabel} · ${real} messages`),
  };
}
// Like threads in an office chat: each reply sits under the task or agenda item it answers, so
// a meeting's answers never land under an unrelated task. Parents keep their time order; a reply
// whose parent is not listed stays in time order on its own.
function threaded(list) {
  const listed = new Set(list.map((m) => m.id));
  const replies = new Map();
  const top = [];
  for (const m of list) {
    if (m.reply_to && listed.has(m.reply_to)) {
      if (!replies.has(m.reply_to)) replies.set(m.reply_to, []);
      replies.get(m.reply_to).push(m);
    } else top.push(m);
  }
  return top.flatMap((m) => [m, ...instructionsFirst(replies.get(m.id) || [])]);
}
// A private instruction sits right above the answer it asked for; one whose seat has not answered
// yet ends the thread.
function instructionsFirst(replies) {
  const waiting = new Map();
  for (const m of replies)
    if (m.kind === "instruction") {
      const seat = m.recipients?.[0]?.focus;
      waiting.set(seat, [...(waiting.get(seat) || []), m]);
    }
  const ordered = replies
    .filter((m) => m.kind !== "instruction")
    .flatMap((m) => {
      if (m.kind === "approval") return [m];
      const asked = waiting.get(m.focus) || [];
      waiting.delete(m.focus);
      return [...asked, m];
    });
  return [...ordered, ...[...waiting.values()].flat()];
}
function applyConvHead(head, L) {
  if (el.drIco.dataset.key !== head.key) {
    el.drIco.dataset.key = head.key;
    el.drIco.replaceChildren(head.ico());
  }
  const fullTitle = head.fullTitle || head.title;
  const fullSub = head.fullSub || head.sub;
  setText(el.drTitle, head.title);
  setAttr(el.drTitle, "title", fullTitle);
  setText(el.drSub, head.sub);
  setAttr(el.drSub, "title", fullSub);
  el.drAll.hidden = state.drawer.kind === "all";
  setHidden(el.drBack, !head.back);
  setAttr(el.drBack, "aria-label", head.back || null);
  setAttr(el.drBack, "title", head.back || null);
  setAttr(el.drawer, "aria-label", L(`${fullTitle} 的对话`, `${fullTitle} conversation`));
}
function renderConv(c, ctx) {
  const L = AN.L || ((zh) => zh);
  // Beside the floor a folded drawer stays in the page, out to the right, so it can slide; only the overlay hides it.
  const visible = overlay.matches ? state.convOpen : !state.convCollapsed || state.convPeek;
  const wasHidden = Boolean(el.drawer.hidden);
  const wasFolded = Boolean(el.drawer.classList?.contains?.("folded"));
  const wasVisible = Boolean(state.convVisible);
  state.convVisible = visible;
  const leaving = overlay.matches && !visible && !wasHidden && !state.drawerLeaving && globalThis.ANMotion?.visibleAndFocused?.();
  if (leaving) {
    // The sliding conversation leaves the way it came, then goes out of the page; opened again on the way, it turns round.
    state.drawerLeaving = true;
    slideIn(el.drawer, "40px", false, true);
    const run = panelSlides.get(el.drawer);
    const gone = () => {
      state.drawerLeaving = false;
      el.drawer.style.pointerEvents = "";
      if (overlay.matches && !state.convVisible) el.drawer.hidden = true;
    };
    if (run) {
      el.drawer.style.pointerEvents = "none"; // the page behind takes clicks while it leaves
      run.onfinish = gone;
    } else gone();
  } else if (!(overlay.matches && !visible && state.drawerLeaving)) {
    el.drawer.hidden = overlay.matches && !visible;
  }
  if (overlay.matches && visible && (wasHidden || state.drawerLeaving)) {
    state.drawerLeaving = false;
    el.drawer.style.pointerEvents = "";
    slideIn(el.drawer, "40px");
  }
  const folded = !overlay.matches && state.convCollapsed;
  el.drawer.classList.toggle("folded", folded);
  // The fold button is in the top bar; the overlay has its own close button.
  el.convToggle.hidden = overlay.matches;
  const shut = state.convCollapsed;
  const hint = shut ? L("显示对话栏", "Show conversation") : L("隐藏对话栏", "Hide conversation");
  setAttr(el.convToggle, "aria-expanded", shut ? "false" : "true");
  setAttr(el.convToggle, "aria-label", hint);
  setAttr(el.convToggle, "title", hint);
  if (!visible) {
    globalThis.ChatTimeline?.clear();
    if (typeof ChatUsage !== "undefined") ChatUsage.hideDesk?.(el.drUsage);
    AN.voice?.controls(false, null, ctx);
    // a drawer that is only folded keeps its conversation, scroll position and unread count included
    if (overlay.matches) state.scopeKey = "";
    return;
  }
  // a selection that no longer exists falls back to the whole workspace
  const d = state.drawer;
  if (
    (d.kind === "desk" && !ctx.desks.has(d.key)) ||
    (d.kind === "channel" && d.key && !ctx.desks.has(d.key) && !ChatSwarm.channelMessages(ctx, d).length && !(d.lead && teamPlan(ctx, d.lead).said.has(d.key))) ||
    (d.kind === "room" && !ctx.rooms.has(d.id)) ||
    (d.kind === "isolated" && !c.isolated?.length && !(typeof ChatIsolatedCleanup !== "undefined" && ChatIsolatedCleanup.doneCount(c.group)))
  )
    state.drawer = { kind: "all" };
  el.drawer.classList.toggle("tp-room", state.drawer.kind === "room");
  el.drawer.classList.toggle("tp-chat", !["all", "isolated"].includes(state.drawer.kind));
  const desk = state.drawer.kind === "desk" ? state.drawer.key : null;
  // A group's listening queue follows the same channel even after the reader navigates away.
  if (state.drawer.kind === "channel") {
    const scope = state.drawer;
    const shown = chat => ChatSwarm.channelMessages(contextOf(chat), scope);
    const channel = voiceChannel(ctx, scope);
    AN.voice?.controls(true, null, { ...ctx, channel }, channel.id, shown);
  } else AN.voice?.controls(state.drawer.kind !== "isolated", state.drawer.kind === "room" ? { group: c.group, id: state.drawer.id } : null, ctx,
    desk, desk ? chat => deskStream(chat.messages, contextOf(chat), desk).shown : null,
    desk ? chat => { const next = contextOf(chat); return chat.messages.filter(m => inDesk(m, desk, next)); } : null);
  if (!["channel", "desk"].includes(state.drawer.kind)) {
    globalThis.ChatTimeline?.clear();
    if (typeof ChatUsage !== "undefined") ChatUsage.hideDesk?.(el.drUsage);
  }
  if (state.drawer.kind !== "channel") state.left = null;
  if (state.drawer.kind === "all") return renderDirectory(c, ctx);
  if (state.drawer.kind === "isolated") return renderIsolatedDrawer(c, ctx);
  const scopeKey = scopeKeyOf(c.group, state.drawer);
  const changed = state.scopeKey !== scopeKey;
  if (changed) globalThis.ChatTimeline?.clear();
  const back = changed && swapLists(c, ctx), reset = changed && !back;
  state.scopeKey = scopeKey;
  const becameVisible = back || (wasHidden && !el.drawer.hidden) || (wasFolded && !folded) || !wasVisible;
  const stream = state.drawer.kind === "desk" ? deskStream(c.messages, ctx, state.drawer.key) : null;
  state.peers = stream?.peers || new Set();
  const shown = state.drawer.kind === "channel" ? ChatSwarm.channelMessages(ctx, state.drawer)
    : threaded(stream ? stream.shown : c.messages.filter((m) => inScope(m, ctx)));
  applyConvHead(scopeHead(c, ctx, shown), L);
  updateDeskUsage(c, ctx);
  renderConversationMessages(shown, ctx, reset, becameVisible);
}
function deskUsageNode() {
  if (el.drUsage) return el.drUsage;
  const head = el.drHead || el.drawer?.querySelector?.(".conv-head");
  if (!head) return null;
  el.drUsage = h("div.dr-usage", { hidden: true });
  head.append(el.drUsage);
  return el.drUsage;
}
function updateDeskUsage(c, ctx) {
  if (typeof ChatUsage === "undefined") return;
  const node = deskUsageNode();
  if (!node) return;
  const d = state.drawer;
  if (d.kind !== "channel" && d.kind !== "desk") {
    ChatUsage.hideDesk?.(node);
    return;
  }
  const deskKey = d.key || d.lead;
  if (!deskKey) {
    ChatUsage.hideDesk?.(node);
    return;
  }
  const desk = ctx.desks.get(deskKey);
  const members = [...ctx.desks.values()].filter((w) => w.swarm?.lead === deskKey);
  const running =
    desk?.status === "running" || members.some((w) => w.status === "running");
  const rev = JSON.stringify([
    desk?.status || "",
    desk?.last_active || "",
    desk?.private?.tasks || 0,
    members.map((w) => [w.key, w.status || "", w.last_active || "", w.private?.tasks || 0]),
  ]);
  ChatUsage.showDesk?.(node, c.group, deskKey, rev, running, () => {
    for (const rec of state.nodes.values()) {
      if (rec.usage && rec.message) applyMessageUsage(rec, rec.message, c.group, deskKey);
    }
  });
}
// Like a messenger: a line in the middle only where a day begins or the talk had stopped for a while; each bubble has its time.
const QUIET_MS = 30 * 60e3, CONT_MS = 5 * 60e3; // the second: how soon after another a bubble goes without a head of its own
function renderConversationMessages(shown, ctx, reset, remeasure = false) {
  const L = AN.L || ((zh) => zh);
  // Geometry is the truth: a reader who is at the bottom follows new content, anyone else is left alone.
  const follow = reset || (nearBottom() && !state.nodes.has(state.flashId));
  const held = follow ? null : holdPlace();
  const d = state.drawer, own = d.kind === "channel" && ChatSwarm.isLead(ctx, d), lead = own ? d.key || d.lead : d.kind === "channel" && d.lead;
  const plan = lead ? teamPlan(ctx, ctx.aliases?.get(lead) || lead) : null;
  const entries = own ? plan.entries : (plan?.said.get(ctx.aliases?.get(d.key) || d.key) || shown).map((m) => ({ m }));
  const keep = new Set();
  let fresh = 0;
  const node = (id, make) => {
    let rec = state.nodes.get(id);
    if (!rec) state.nodes.set(id, (rec = make()));
    keep.add(id);
    return rec;
  };
  state.stand = own ? plan.stand : new Map();
  state.asking = []; // the rows in which someone waits for an answer
  const recs = [], drawn = new Set();
  let day = null, round = null, before = null, prevSpeaker = "", prevKind = "", asked = null, spoke = 0;
  const separator = (id, text) => {
    prevSpeaker = "";
    const rec = node(id, () => ({ el: h("div.sep", {}, ""), sep: true }));
    setText(rec.el, text);
    recs.push(rec);
  };
  for (const { m, topic } of entries) {
    if (topic) {
      const id = `crew:${topic.id}`, rec = node(id, createCrew);
      updateCrew(rec, topic, ctx);
      setAttr(rec.el, "data-id", id);
      setClass(rec.el, `crew${state.litId === id ? " flash" : ""}`);
      if (rec.asks) state.asking.push(rec);
      recs.push(rec);
      prevSpeaker = "";
      prevKind = "crew";
      continue;
    }
    const at = AN.at(m.time), date = new Date(at).toDateString();
    // a thread stays together: only messages that start one open a new day
    const inThread = m.reply_to && drawn.has(m.reply_to);
    if (date !== day && !inThread) {
      day = date;
      round = null;
      before = null;
      separator(`day:${m.id}`, dayLabel(m.time));
    }
    if (d.kind === "room" && m.round > 0 && m.round !== round) {
      round = m.round;
      separator(`round:${m.conversation}:${m.round}`, L(`第 ${m.round} 轮`, `Round ${m.round}`));
    }
    if (m.kind !== "typing") {
      const rightAfterTyping = prevKind === "typing" && isAsking(m);
      if (before !== null && Math.abs(at - before) >= QUIET_MS && !rightAfterTyping) separator(`time:${m.id}`, clock(m.time));
      before = at;
    }
    if (state.nodes.has(m.id) && state.nodes.get(m.id).kind !== m.kind) state.nodes.delete(m.id);
    const rec = node(m.id, () => createMessage(m));
    drawn.add(m.id);
    updateMessage(rec, m, ctx, m.id);
    // An answer right under what it answers has no need to quote it.
    const origin = state.stand.has(m.reply_to) ? null : m.reply_to;
    if (rec.quote && (!origin || origin === asked)) rec.quote.hidden = true;
    if (m.kind === "prompt" && !m.guidance) asked = m.id;
    if (rec.whom) setText(rec.whom, answerTo(m, ctx));
    if (rec.aside) {
      const aside = plan?.asides.get(m.id) || "";
      setText(rec.aside, aside);
      setHidden(rec.aside, !aside);
    }
    const spKey = messageSpeakerKey(m, ctx);
    const hasMeta = Boolean(rec.verb?.textContent || rec.verb2?.textContent || rec.lock?.textContent);
    setAttr(rec.el, "data-cont", spKey && spKey === prevSpeaker && !hasMeta && Math.abs(at - spoke) < CONT_MS ? "" : null);
    spoke = at;
    prevSpeaker = spKey;
    prevKind = m.kind;
    recs.push(rec);
    if (!state.seenIds.has(m.id)) {
      state.seenIds.add(m.id);
      if (state.ready && !reset && m.kind !== "typing") fresh++;
    }
  }
  if (!entries.length)
    recs.push(node("empty", () => ({
      el: h("div.dr-empty", {}, L("这里还没有消息。", "No messages yet.")),
      sep: true,
    })));
  for (const id of state.nodes.keys())
    if (!keep.has(id)) state.nodes.delete(id);
  reconcile(
    el.inner,
    recs.map((rec) => rec.el),
  );
  globalThis.ChatTimeline?.refresh();
  applyFolds(remeasure ? state.nodes.values() : [...state.nodes.values()].filter((rec) => rec.dirty));

  if (follow) {
    el.tl.scrollTop = el.tl.scrollHeight;
    state.unseen = 0;
  } else {
    held?.();
    state.unseen += fresh;
  }
  updateJump();
}
// Keeps what the reader looks at where it is while something above it grows or closes.
function holdPlace() {
  const view = el.tl.getBoundingClientRect?.().top;
  if (view === undefined) return null;
  // The first on screen may be what closes: then the next that is still there tells how far things moved.
  const seen = [];
  for (const node of el.inner.querySelectorAll(".sep, [data-id]")) {
    const box = node.getBoundingClientRect();
    if (box.height && box.bottom > view) seen.push([node, box.top]);
    if (seen.length === 8) break;
  }
  return () => {
    const [node, top] = seen.find(([one]) => one.isConnected !== false && one.getBoundingClientRect().height) || [];
    const by = node ? node.getBoundingClientRect().top - top : 0, aim = nodeOf(state.flashId)?.el;
    if (Math.abs(by) < 1) return;
    // Any write of scrollTop ends a smooth scroll that is on its way: then go all the way at once.
    if (aim) aim.scrollIntoView({ block: "center" });
    else el.tl.scrollTop += by;
  };
}

// The last row out of sight in which someone waits for an answer, and which way it is.
function askAway() {
  const view = state.asking?.length && el.tl.getBoundingClientRect();
  if (!view?.height) return null;
  const way = ({ bottom, top }) => (bottom <= view.top ? "↑" : top >= view.bottom ? "↓" : "");
  // Another list may be on screen by now, and these rows not.
  return state.asking.filter((row) => row.el.isConnected).map((row) => ({ row, way: way(row.faces.getBoundingClientRect()) })).findLast((one) => one.way);
}
function updateJump() {
  const away = askAway(), show = Boolean(away) || (state.unseen > 0 && !nearBottom());
  setHidden(el.jump, !show); // called with every frame of a scroll
  setAttr(el.jump, "data-tone", away ? "ask" : null);
  if (!show) return;
  setText(el.jump, away ? L(`${away.row.asks} 位待答复 ${away.way}`, `${away.row.asks} waiting for an answer ${away.way}`) : L(`${state.unseen} 条新消息 ↓`, `${state.unseen} new messages ↓`));
}
el.tl.addEventListener(
  "scroll",
  () => {
    if (nearBottom()) state.unseen = 0;
    updateJump();
  },
  { passive: true },
);
el.jump.addEventListener("click", () => {
  const away = askAway();
  if (away) return flash(away.row.el);
  el.tl.scrollTo({ top: el.tl.scrollHeight, behavior: globalThis.ANMotion?.scrollBehavior?.() || "smooth" });
});
el.tl.addEventListener("wheel", () => { state.flashId = null; }, { passive: true }); // the reader takes over
window.addEventListener("resize", () => measureAll());
if (document.fonts?.ready) document.fonts.ready.then(measureAll);

// Takes the reader to it, and holds the list there while what is around it still changes. `lit`: it also blinks once, for whoever
// asked for this very message. The poll rewrites class names, so that is kept in state; and a clock ends it, not its animation,
// which stands still in a window that is not seen.
function flash(target, jump = false, lit = true) {
  target.scrollIntoView({ block: "center", behavior: jump || reduceMotion.matches ? "auto" : "smooth" });
  state.flashId = target.dataset.id;
  unlight();
  if (lit) {
    state.litId = target.dataset.id;
    void target.offsetWidth;
    target.classList.add("flash");
  }
  clearTimeout(state.flashTimer);
  state.flashTimer = setTimeout(() => {
    state.flashId = null;
    unlight();
  }, 1700);
}
function unlight() {
  state.litId = null;
  for (const node of el.inner.querySelectorAll(".flash")) node.classList.remove("flash");
}
// Open a dispatched task where it is read and point at its prompt.
function jumpToTask(id) {
  const message = state.chat?.messages.find((m) => m.id === id);
  if (!message) return;
  const scope = tpScopeOf(message, state.ctx);
  // Listed here already: the reader stays in the conversation they are in.
  if (!nodeOf(id) && JSON.stringify(scope) !== JSON.stringify(state.drawer)) showMessageScope(scope);
  const target = nodeOf(id)?.el;
  if (target) flash(target);
}
// Scroll to the message playing, once its workspace and conversation are on screen.
function playingMessage() {
  const job = state.locate;
  return job && job.group === state.chat?.group && state.chat.messages.find((m) => m.id === job.id);
}
function locatePlaying() {
  if (!playingMessage()) return false;
  state.focused = true; // this message, not the end of the conversation the address names
  if (state.locating) return true;
  state.locating = true;
  // Two frames on: scrolling in the frame that drops the settings overlay leaves the list unpainted.
  requestAnimationFrame(() => requestAnimationFrame(() => {
    state.locating = false;
    const message = playingMessage();
    state.locate = null;
    if (!message) return;
    openScope(nodeOf(message.id) ? state.drawer : tpScopeOf(message, state.ctx));
    const target = nodeOf(message.id)?.el;
    if (!target) return;
    // At once: the poll that follows the window coming up would take a smooth scroll back to the end.
    flash(target, true);
  }));
  return true;
}
addEventListener("agentnave:voice-locate", ({ detail }) => {
  state.locate = detail;
  if (locatePlaying()) return;
  // Not loaded: another workspace, or too far back for the latest messages.
  const key = detail.conversation ? `conv:${detail.conversation}` : detail.album?.link;
  go(`/chat/${encodeURIComponent(detail.group)}${key ? `#${encodeURIComponent(key)}` : ""}`);
});
// Scroll to the latest stretch of one conversation (links to it use #conv:<id>).
function focusConversation(id) {
  const target = [...el.inner.querySelectorAll("[data-conv]")]
    .filter((n) => n.dataset.conv === id)
    .pop();
  if (target) flash(target);
}

// ---------------------------------------------------------------- ticker
function renderTicker(c, ctx) {
  let last = null, best = -Infinity;
  for (const m of c.messages) {
    if (m.kind === "typing") continue;
    const at = AN.at(m.time);
    const ts = Number.isFinite(at) ? at : -Infinity;
    if (!last || ts >= best) {
      best = ts;
      last = m;
    }
  }
  el.ticker.hidden = !last;
  if (!last || state.tickId === last.id) return;
  state.tickId = last.id;
  const { text, fullText } = eventText(last, ctx);
  el.tick.replaceChildren(h("time", {}, clock(last.time)), text);
  globalThis.ANMotion?.reveal?.(el.tick, { dy: 4 });
  setAttr(el.tick, "title", `${fullTime(last.time)} ${fullText || text}`);
}

// ---------------------------------------------------------------- body states
function showBlank(kind) {
  state.blank = kind || null;
  const none = !kind;
  el.blank.hidden = none;
  el.office.hidden = !none;
  if (none) return;
  globalThis.ChatTimeline?.clear();
  if (typeof ChatUsage !== "undefined") ChatUsage.hideDesk?.(el.drUsage);
  if (el.hive) el.hive.replaceChildren();
  el.head.hidden = true;
  el.drawer.hidden = true;
  el.convToggle.hidden = true;
  el.ticker.hidden = true;
  state.headKey = "";
  state.loaded = null;
  state.drawer = { kind: "all" };
  const text = {
    nogroups: [
      L("还没有工作区", "No workspaces yet"),
      L("让主管（Claude Code、Codex CLI 等宿主里的 Agent）派出任务或开始会议，对应的办公室会自动出现在这里。", "Dispatch a task or start a meeting from the supervisor (your agent in Claude Code, Codex CLI, or another host) and its office will appear here automatically."),
    ],
    pick: [
      L("选一个工作区开始查看", "Select a workspace"),
      L("左侧按项目列出每个主管会话的工作区，进行中的排在最前面。", "Workspaces for each supervisor session are listed by project on the left, with active ones first."),
    ],
    missing: [L("找不到这个工作区", "Workspace not found"), L("它可能已被删除。", "It may have been deleted.")],
    loading: [L("正在读取办公室…", "Loading office…"), ""],
    error: [L("无法读取办公室", "Failed to load office"), L("正在自动重试…", "Retrying automatically…")],
  }[kind];
  const retry =
    kind === "error"
      ? h("button.blank-link", { type: "button" }, L("立即重试", "Retry now"))
      : null;
  if (retry) retry.addEventListener("click", () => void refresh());
  $("blank-note").replaceChildren(
    ...[
      h("strong", {}, text[0]),
      h("p", {}, text[1]),
      kind === "missing" &&
        h("a.blank-link", { href: href("/chat/") }, L("回到项目列表", "Back to projects")),
      retry,
    ].filter(Boolean),
  );
  el.jump.hidden = true;
}

// ---------------------------------------------------------------- refresh
function contextOf(c) {
  const seatDesk = new Map();
  for (const r of c.rooms)
    for (const s of r.seats) seatDesk.set(`${r.id}|${s.seat}`, s.desk);
  const ctx = {
    c,
    seatDesk,
    logo: el.floor?.dataset?.layout === "linear" ? modelLogo : null,
    // Drawn desks plus the listed "optimized" ones, so their messages and links still resolve.
    desks: new Map([...c.desks, ...(c.optimized?.desks || [])].map((d) => [d.key, d])),
    drawn: new Set(c.desks.map((d) => d.key)),
    // a thread desk's earlier task keys, from before it had a native session
    aliases: new Map(
      [...c.desks, ...(c.optimized?.desks || [])].flatMap((d) => (d.aliases || []).map((a) => [a, d.key])),
    ),
    rooms: new Map(c.rooms.map((r) => [r.id, r])),
    ...delegationContext(c),
    fullRooms: new Set(c.rooms.filter(fullRoom).map((r) => r.id)),
    liveRooms: new Set(c.rooms.filter(typeof liveRoom === "function" ? liveRoom : fullRoom).map((r) => r.id)),
    sources: new Set(
      c.messages
        .filter((m) => m.message_id)
        .map((m) => m.message_id),
    ),
  };
  if (typeof ChatSwarm !== "undefined") ctx.channels = ChatSwarm.channels(ctx);
  return ctx;
}
// Bot dispatch trees (ADR-0144 §8): nodes by invocation, children by parent, and which of their
// messages the window still lists.
function delegationContext(c) {
  const nodes = c.delegations || [];
  const delegationChildren = new Map();
  for (const node of nodes) {
    const parent = node.parent_invocation_id;
    if (parent) delegationChildren.set(parent, [...(delegationChildren.get(parent) || []), node]);
  }
  return {
    delegations: new Map(nodes.map((node) => [node.invocation_id, node])),
    delegationChildren,
    ids: new Set(nodes.length ? c.messages.map((m) => m.id) : []),
  };
}
// A task desk that gained its native session comes back under its thread key: keep it open where it was.
function followAlias(c, ctx) {
  const d = state.drawer;
  if (d.kind !== "channel" && d.kind !== "desk") return;
  const key = ctx.aliases.get(d.key) || d.key;
  const lead = ctx.aliases.get(d.lead) || d.lead;
  if (d.kind === "channel" && lead && !ctx.channels.leadKeys.has(lead)) {
    state.drawer = { kind: "all" };
    return;
  }
  if (key === d.key && lead === d.lead) return;
  const moved = d.kind === "channel" ? { ...d, lead, key } : { ...d, key };
  if (state.scopeKey === scopeKeyOf(c.group, d)) state.scopeKey = scopeKeyOf(c.group, moved);
  state.drawer = moved;
}
function renderAll(c, newGroup = false) {
  const ctx = (state.ctx = contextOf(c));
  followAlias(c, ctx);
  const n = counts(c, ctx);
  renderHead(c, n);
  renderConv(c, ctx);
  if (typeof syncListSelection === "function") syncListSelection();
  renderSideToggle();
  renderTicker(c, ctx);
  renderOffice(c, ctx, n, newGroup);
  if (el.hive) ChatSwarm.drawHive(ctx);
  if (state.locate) locatePlaying();
}
// #desk:<key> opens a desk's conversation, #conv:<id> a room's transcript (or everything, for a task).
function applyHash(ctx) {
  const key = state.hashKey;
  // Loaded and not there: returning here later must not jump to it.
  if (!key && !state.locating && state.locate?.group === state.chat?.group) state.locate = null;
  if (!key || state.focused) return;
  state.focused = true;
  state.locate = null; // its conversation is loaded and it is not there
  if (key.startsWith("desk:")) {
    // A link made while a task had no native session yet names its earlier task key.
    const desk = ctx.aliases.get(key.slice(5)) ?? key.slice(5);
    if (ctx.desks.has(desk)) {
      openScope({ kind: "desk", key: desk });
    }
  } else if (key.startsWith("conv:")) {
    const id = key.slice(5);
    const last = state.chat?.messages.findLast((m) => m.conversation === id);
    openScope(ctx.rooms.has(id) ? { kind: "room", id } : tpScopeOf(last, ctx));
    setTimeout(() => focusConversation(id), 0);
  }
}

async function loadOffice(selected, focus) {
  return await load(
    `/app/chats/${encodeURIComponent(selected)}${focus ? `/focus/${encodeURIComponent(focus)}` : ""}`,
  );
}

async function refresh() {
  void AN.providerHealth?.refresh(document.getElementById("provider-health-alert"));
  if (state.refreshing) {
    state.again = true;
    return;
  }
  state.refreshing = true;
  try {
    let chats;
    try {
      chats = await load("/app/chats");
    } catch {
      setText(el.banner, state.loaded
        ? L("读取中断，正在重试…（下方为上次内容）", "Connection interrupted, retrying… (showing last loaded content)")
        : L("读取中断，正在重试…", "Connection interrupted, retrying…"));
      el.banner.hidden = false;
      state.chatKey = null;
      if (!state.loaded && !state.groupsData.length) showBlank("error");
      return;
    }
    el.banner.hidden = true;
    const allGroups = chats.groups || [];
    const botRoomGroups = new Set(allGroups.filter((g) => g.host === "bot-room").map((g) => g.group));
    const groups = allGroups.filter((g) => g.host !== "bot-room");
    state.projects = chats.projects || [];
    state.sidebar = typeof ChatGroups !== "undefined" && ChatGroups.normalizeSidebar
      ? ChatGroups.normalizeSidebar(chats.sidebar)
      : (chats.sidebar || null);
    state.groupsData = groups;
    state.groupsLoaded = true;
    if (state.selected && botRoomGroups.has(state.selected)) {
      state.selected = null;
      state.hashKey = null;
      state.auto = !narrow.matches;
      history.replaceState({}, "", href("/chat/"));
      if (narrow.matches) el.app.dataset.view = "list";
    }
    if (
      state.auto &&
      !narrow.matches &&
      !state.groupsData.some((g) => g.group === state.selected)
    )
      state.selected = state.groupsData[0]?.group ?? null;
    if (!narrow.matches && state.selected) el.app.dataset.view = "chat";
    const listKey = JSON.stringify([state.groupsData, state.projects, state.sidebar, state.selected, tickOf(), document.documentElement.lang]);
    if (listKey !== state.listKey) {
      state.listKey = listKey;
      renderList();
    }
    if (typeof ChatGit !== "undefined") {
      ChatGit.observe?.(state.groupsData, state.selected);
    }
    if (!state.selected) {
      showBlank(groups.length ? "pick" : "nogroups");
      return;
    }
    const selected = state.selected;
    const hashKey = state.hashKey;
    const focus = hashKey?.startsWith("conv:") ? hashKey.slice(5) : null;
    if (!state.loaded) showBlank("loading");
    let chat;
    try {
      chat = await loadOffice(selected, focus);
      if (selected !== state.selected || hashKey !== state.hashKey) {
        state.again = true;
        return;
      }
      if (chat.host === "bot-room") {
        state.selected = narrow.matches ? null : (state.groupsData[0]?.group ?? null);
        state.hashKey = null;
        state.auto = !narrow.matches;
        state.loaded = null;
        state.chat = null;
        state.chatKey = null;
        el.app.dataset.view = !narrow.matches && state.selected ? "chat" : "list";
        history.replaceState({}, "", href("/chat/"));
        if (state.selected) state.again = true;
        else showBlank(groups.length ? "pick" : "nogroups");
        return;
      }
    } catch (e) {
      if (selected !== state.selected || hashKey !== state.hashKey) {
        state.again = true;
        return;
      }
      state.chatKey = null;
      if (e.status === 404) showBlank("missing");
      else {
        setText(el.banner, state.loaded
        ? L("读取中断，正在重试…（下方为上次内容）", "Connection interrupted, retrying… (showing last loaded content)")
        : L("读取中断，正在重试…", "Connection interrupted, retrying…"));
        el.banner.hidden = false;
        if (!state.loaded) showBlank("error");
      }
      return;
    }
    const newGroup = state.loaded !== chat.group;
    state.loaded = chat.group;
    // The same payload within the same tick draws the same office; only things that move with
    // the clock or wait for this load need a fresh pass.
    const chatKey = JSON.stringify([selected, hashKey, chat, tickOf(), ART.version(), document.documentElement.lang]);
    const unchanged = state.ready && !newGroup && chatKey === state.chatKey && !state.locate
      && !(state.hashKey && !state.focused) && !timeDriven();
    // The voice player keeps following the workspace and reloads its own settings sparingly.
    if (unchanged) {
      if (!AN.isHidden?.() && !document.documentElement?.classList?.contains?.("blurred") && !el.app?.inert)
        state.resumeQuiet = false;
      globalThis.ChatTimeline?.refresh();
      AN.voice?.ingest(chat, { whole: !focus });
      return;
    }
    if (newGroup) {
      state.drawer = { kind: "all" };
      state.convOpen = false;
      state.opener = null;
      state.scopeKey = "";
      state.tickId = null;
      if (state.wantIsolated === chat.group) {
        state.drawer = { kind: "isolated" };
        state.convOpen = true;
        setCollapsed(false);
      }
    }
    state.wantIsolated = null;
    state.chat = chat;
    showBlank(null);
    // Office polls also refresh voice settings.
    AN.voice?.ingest(chat, { whole: !focus });
    renderAll(chat, newGroup);
    ingest(chat, state.ctx, newGroup);
    applyHash(state.ctx);
    state.chatKey = chatKey;
    state.drawnAt = Date.now();
    state.ready = true;
  } finally {
    state.refreshing = false;
    if (state.again) {
      state.again = false;
      queueMicrotask(refresh);
    }
  }
}

for (const link of document.querySelectorAll("a[href]"))
  setAttr(link, "href", href(link.getAttribute("href")));
// A model-name choice changes names in every list and message; redraw them now instead of at the next change.
addEventListener("agentnave:model-names", () => {
  state.listKey = null;
  state.chatKey = null;
  refresh();
});
addEventListener("agentnave:language", () => {
  state.listKey = null;
  state.chatKey = null;
  state.headKey = "";
  renderSideToggle();
  if (state.groupsLoaded) renderList();
  if (state.blank) showBlank(state.blank);
  else if (state.chat) renderAll(state.chat, false);
  void AN.providerHealth?.refresh(document.getElementById("provider-health-alert"));
});
addEventListener("agentnave:voice", () => {
  if (state.chat) renderConv(state.chat, state.ctx);
});
sync();
// A border being dragged or an overlay page (Settings/Usage/Scoring) covering the office
// pauses background office polls; returning to the office refreshes right away.
poll(async () => { if (!el.app.classList.contains("resizing") && !el.app.inert) await refresh(); });
addEventListener("agentnave:resized", () => refresh());
addEventListener("agentnave:office-shown", () => refresh());
