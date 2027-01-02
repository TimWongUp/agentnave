"use strict";
// Menu bar panel (ADR-0182): who is at work, in which office and on what, without asking anything of the reader.
// A figure is the model, the laptop's lid its CLI, three dots are work going on. Waiting for an answer is work like
// any other, and ended is ended: how it ended is said on hover and in the chat, since the supervisor deals with it.
// Nodes are created once and patched in place. Links are real routes; the app opens them in the main window.
const { h, $, L, load, href, at, setText, setAttr, reconcile, poll, art: ART, hostTile, cliOf, cliName, chatName, shownName, activities, pick, MEMBER } = AN;
const { view, placed, working } = AN.panelModel;

const TALL = 640; // the window at its tallest (PANEL_SIZE in window.rs)
const PACE = 2000; // the menu bar icon's own pace
const SLOW = 6000; // updates, the service and what is wrong with a CLI change seldom
const QUOTA = 60e3;

if (new URLSearchParams(location.search).has("glass")) document.body.classList.add("glass");

const state = { data: null, before: null, status: null, health: null, quota: null, voice: null, offline: false, all: new Set(), slowAt: 0, quotaAt: 0 };

// ---- words: only the hover card and the chat say how it really ended ----
const nameOf = (d) => AN.deskParts(d).name;
const span = (ms) => {
  const min = Math.floor(Math.max(0, ms) / 60e3);
  return min < 1 ? L("刚刚", "now") : min < 60 ? L(`${min} 分钟`, `${min}m`) : min < 1440 ? L(`${Math.floor(min / 60)} 小时`, `${Math.floor(min / 60)}h`) : L(`${Math.floor(min / 1440)} 天`, `${Math.floor(min / 1440)}d`);
};
const ago = (iso, now) => (now - at(iso) < 60e3 ? span(0) : L(`${span(now - at(iso))}前`, `${span(now - at(iso))} ago`));
function wordOf(d) {
  if (working(d)) return L("在干活", "Working");
  const result = d.task?.result || d.status;
  return { succeeded: L("做完了", "Finished"), failed: L("没做完", "Did not finish"), blocked: L("没做完", "Did not finish"), interrupted: L("没做完", "Did not finish"), cancelled: L("已取消", "Cancelled"), idle: L("空闲", "Idle") }[result]
    || pick(MEMBER, result)[0];
}
const seatOf = (d, room) => activities(d).find((a) => a.kind === "meeting" && a.room === room.id)?.status;
// Between two rounds the meeting is not over: its supervisor is reading what was said.
const overWord = (room) => (room.status === "review" ? L("这一轮答完了", "Round answered") : L("会开完了", "Meeting over"));
const seatWord = (d, room, on) => (seatOf(d, room) === "running" ? L("在作答", "Answering") : ["review", "succeeded"].includes(seatOf(d, room)) ? L("已作答", "Answered") : on ? L("在会上", "In the meeting") : overWord(room));

// ---- one person at their laptop ----
const FAMILY = { gpt: "codex" };
const charOf = (d) => ART.character(d.provider, d.art_model || d.model);
const familyOf = (char) => { const family = /^@([^@]+)@/.exec(char)?.[1] || char; return FAMILY[family] || family; };
const dots = () => h("span.busy", { "aria-hidden": "true" }, h("i"), h("i"), h("i"));
const drawKey = (d) => `${charOf(d)}|${d.identity?.provider || d.provider}|${ART.version()}`;
const figure = (d, face, busy) => h("span.fig", { "data-disc": familyOf(charOf(d)), "aria-hidden": "true" }, h("span.who", {}, ART.head(charOf(d), face)), h("span.lid", {}, ART.lid(d.identity?.provider || d.provider)), busy && dots());
const deskHref = (id, d) => href(`/chat/${id}#desk:${encodeURIComponent(d.key)}`);

// A keyed set of patched nodes: `make` builds one, `draw` brings it up to date.
function keyed(make, draw) {
  const recs = new Map();
  return (parent, items, keyOf, ...tail) => {
    const kept = new Set(items.map(keyOf));
    for (const key of recs.keys()) if (!kept.has(key)) recs.delete(key);
    reconcile(parent, [...items.map((item) => {
      const key = keyOf(item);
      let rec = recs.get(key);
      if (!rec) recs.set(key, (rec = make(item)));
      draw(rec, item);
      return rec.el;
    }), ...tail]);
  };
}
// Rebuilds what is inside a node only when what it shows is something else, so its animation never starts over.
function fill(rec, slot, key, make) {
  if (rec[`${slot}Key`] === key) return;
  rec[`${slot}Key`] = key;
  rec[slot].replaceChildren(...[make()].flat().filter(Boolean));
}

function drawPerson(rec, id, d, { busy, face, word, time }) {
  fill(rec, "face", `${drawKey(d)}|${face}|${busy}`, () => figure(d, face, busy));
  setAttr(rec.el, "href", deskHref(id, d));
  setAttr(rec.el, "aria-label", [nameOf(d), cliOf(d), word].join(L("，", ", ")));
  const head = [nameOf(d), cliOf(d)].filter((part, i, all) => part && all.indexOf(part) === i).join(" · ");
  setAttr(rec.el, "data-tip", `${head}\n${[word, d.task?.title, time].filter(Boolean).join(" · ")}`);
}

// ---- the people of an office: two rows, and the rest behind the last place ----
function peopleBox(id) {
  const fold = { el: h("button.seat", { type: "button", "data-state": "more" }), face: h("span.pile"), name: h("span.name") };
  fold.el.append(fold.face, fold.name);
  fold.el.addEventListener("click", () => {
    if (!state.all.delete(id)) state.all.add(id);
    tallest = 0; // asked for, so the panel may shrink again
    draw();
  });
  const seats = keyed((d) => {
    const rec = { face: h("span.stand"), name: h("span.name") };
    rec.el = h("a.seat", {}, rec.face, rec.name);
    return rec;
  }, (rec, d) => {
    const busy = working(d), now = Date.now();
    setAttr(rec.el, "data-state", busy ? "work" : "rest");
    setText(rec.name, nameOf(d));
    drawPerson(rec, id, d, { busy, face: busy ? "working" : "sleep", word: wordOf(d), time: busy ? span(now - at(d.last_prompted)) : ago(d.last_active, now) });
  });
  const box = h("div.seats");
  return { box, draw(people) {
    const all = state.all.has(id), { shown, behind } = placed(people, all);
    if (behind) {
      setAttr(fold.el, "aria-expanded", String(all));
      setText(fold.name, all ? L("收起", "Show fewer") : L(`还有 ${behind.length} 人`, `${behind.length} more`));
      fill(fold, "face", all ? "all" : behind.slice(0, 3).map(drawKey).join(), () => (all ? icon("0 0 16 16", "M4 10l4-4 4 4", "fold")
        : behind.slice(0, 3).map((d) => h("span.mini", { "data-disc": familyOf(charOf(d)) }, ART.head(charOf(d), "working")))));
    }
    seats(box, shown, (d) => d.key, ...(behind ? [fold.el] : []));
    box.hidden = !people.length;
  } };
}

function icon(box, d, cls) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"), path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  for (const [name, value] of Object.entries({ class: `icon ${cls}`, viewBox: box, "aria-hidden": "true" })) svg.setAttribute(name, value);
  path.setAttribute("d", d);
  svg.append(path);
  return svg;
}
const BOARD = "M3.2 2.5h9.6a1.2 1.2 0 0 1 1.2 1.2v6.1a1.2 1.2 0 0 1-1.2 1.2H3.2A1.2 1.2 0 0 1 2 9.8V3.7a1.2 1.2 0 0 1 1.2-1.2zM5 6.2h6M5 8.4h3.6M5.5 11l-1.3 3M10.5 11l1.3 3";

// ---- a meeting: one strip however many come. What it is about, then who is in it, close together ----
function meetingStrip(id) {
  const rec = { board: h("span.board"), topic: h("b"), who: h("span"), faces: h("span.faces") };
  rec.into = h("a.into", {}, rec.board, h("span.what", {}, rec.topic, rec.who));
  rec.el = h("div.strip", {}, rec.into, rec.faces);
  let now = null;
  const faces = keyed(() => { const face = h("a.face"); return { el: face, face }; }, (one, d) => {
    drawPerson(one, id, d, { busy: false, face: now.on ? "working" : "sleep", word: seatWord(d, now.room, now.on), time: "" });
  });
  rec.draw = (meeting) => {
    now = meeting;
    const { room, seats, on } = meeting, names = seats.map(nameOf), n = seats.length, title = room.title || L("会议", "Meeting");
    const speaking = on && seats.some((d) => seatOf(d, room) === "running");
    setAttr(rec.el, "data-on", on ? "" : null);
    fill(rec, "board", String(speaking), () => [icon("0 0 16 16", BOARD, "board-mark"), speaking && dots()]);
    setText(rec.topic, title);
    const people = n > 3 ? L(`${names[0]} 等 ${n} 人`, `${names[0]} and ${n - 1} more`) : names.join(" · ");
    setText(rec.who, people);
    setAttr(rec.into, "href", href(`/chat/${id}#conv:${encodeURIComponent(room.id)}`));
    const round = room.round?.number ? L(`第 ${room.round.number} 轮`, `Round ${room.round.number}`) : "";
    setAttr(rec.into, "data-tip", `${title}\n${[round, L(`${n} 人`, `${n} people`), !on && overWord(room)].filter(Boolean).join(" · ")}`);
    setAttr(rec.into, "aria-label", [L(`会议：${title}`, `Meeting: ${title}`), people, on ? "" : overWord(room)].filter(Boolean).join(L("，", ", ")));
    // More than six stand closer, so the strip stays one line and its title keeps its room.
    rec.faces.style?.setProperty?.("--lap", `${n > 6 ? Math.round((203 - 38) / (n - 1) - 38) : -5}px`);
    faces(rec.faces, seats, (d) => d.key);
  };
  return rec;
}

// ---- one office: what it is about on the left, who is there on the right ----
const hostKey = (m) => `${m.app || m.host}|${m.label}`;
const logo = (m) => h("span.logo", { "aria-hidden": "true" }, hostTile(m.app || m.host, m.label));
function makeOffice(office) {
  const rec = { logo: h("span.logo-slot"), name: h("b"), time: h("time"), first: h("span.line"), second: h("span.line"), people: peopleBox(office.id), strips: h("div.strips") };
  rec.about = h("a.about", {}, h("span.title", {}, rec.logo, rec.name), rec.first, rec.time, rec.second);
  rec.rooms = keyed(() => meetingStrip(office.id), (strip, meeting) => strip.draw(meeting));
  rec.el = h("section.office", {}, rec.about, rec.people.box, rec.strips);
  return rec;
}
function drawOffice(rec, office) {
  const { id, m, people, meetings, lines, busy, since } = office, name = shownName(m), now = Date.now();
  const n = people.filter(working).length + meetings.filter((one) => one.on).reduce((sum, one) => sum + one.seats.length, 0);
  fill(rec, "logo", hostKey(m), () => logo(m));
  setText(rec.name, name);
  const time = busy && since ? span(now - since) : ago(m.updated, now);
  setText(rec.time, time);
  setText(rec.first, lines.first);
  setText(rec.second, lines.more ? L(`等 ${lines.more + 1} 件`, `and ${lines.more} more`) : lines.second);
  const label = AN.groupLabel ? AN.groupLabel(m) : m.label;
  setAttr(rec.about, "href", href(`/chat/${id}`));
  setAttr(rec.about, "data-tip", `${name}\n${[label, m.project !== name && m.project, time].filter(Boolean).join(" · ")}`);
  setAttr(rec.about, "aria-label", [name, label, n ? L(`${n} 人在干活`, `${n} at work`) : L("空闲", "Idle")].join(L("，", ", ")));
  setAttr(rec.el, "aria-label", name);
  setAttr(rec.el, "data-head", people.length ? null : "");
  rec.people.draw(people);
  rec.rooms(rec.strips, meetings, (one) => one.room.id);
}
const offices = keyed(makeOffice, drawOffice);

const quiets = keyed(() => {
  const rec = { logo: h("span.logo-slot"), name: h("b"), time: h("time") };
  rec.el = h("a.quiet", {}, rec.logo, rec.name, rec.time);
  return rec;
}, (rec, m) => {
  const name = shownName(m), now = Date.now();
  fill(rec, "logo", hostKey(m), () => logo(m));
  setText(rec.name, name);
  setText(rec.time, span(now - at(m.updated)));
  const label = AN.groupLabel ? AN.groupLabel(m) : m.label;
  setAttr(rec.el, "href", href(`/chat/${m.group}`));
  setAttr(rec.el, "data-tip", `${name}\n${[label, m.project !== name && m.project, ago(m.updated, now)].filter(Boolean).join(" · ")}`);
  setAttr(rec.el, "aria-label", [name, label, ago(m.updated, now)].join(L("，", ", ")));
});

// ---- when the list is longer than the panel: every open office by its mark, those in view ringed ----
const still = () => AN.reducedMotion.matches;
const stops = keyed(() => {
  const rec = { logo: h("button.stop", { type: "button" }) };
  rec.el = rec.logo;
  rec.el.addEventListener("click", () => rec.row && $("list").scrollTo({ top: rec.row.offsetTop, behavior: still() ? "auto" : "smooth" }));
  return rec;
}, (rec, { m, row }) => {
  rec.row = row;
  fill(rec, "logo", hostKey(m), () => logo(m));
  setAttr(rec.el, "aria-label", shownName(m));
  setAttr(rec.el, "data-tip", shownName(m));
});
function look() {
  const list = $("list"), top = list.scrollTop, end = top + list.clientHeight, marks = $("index").children;
  [...$("offices").children].forEach((row, i) => setAttr(marks[i], "data-in", row.offsetTop + row.offsetHeight > top + 40 && row.offsetTop < end - 40 ? "" : null));
  setAttr(list, "data-more", end < list.scrollHeight - 4 ? "" : null);
}
$("list").addEventListener("scroll", () => { hideTip(); look(); }, { passive: true });
addEventListener("resize", look); // the window follows fit() a moment later

// The window is as tall as what it shows. While it stays open it only grows, so nothing under the pointer moves away.
let tallest = 0, told = 0;
function fit() {
  const rows = [...$("offices").children], rest = $("quotas").offsetHeight + document.querySelector(".bar").offsetHeight, index = $("index");
  const all = $("content").offsetHeight;
  index.hidden = all + rest <= TALL;
  const room = TALL - rest - index.offsetHeight;
  // A sliver of the next office says nothing: the list then ends with the last whole one.
  const last = Math.max(0, ...rows.map((row) => row.offsetTop + row.offsetHeight).filter((end) => end <= room));
  const list = index.hidden ? all : last && room - last < 30 ? last : room;
  tallest = Math.max(tallest, list + rest + index.offsetHeight);
  if (tallest !== told) {
    told = tallest;
    fetch("/app/window/panel", { method: "POST", headers: { "X-AgentNave-Action": "1", "Content-Type": "application/json" }, body: JSON.stringify({ height: tallest }) }).catch(() => {});
  }
  look();
}

// ---- nothing to show yet ----
function none(kind) {
  const box = $("none");
  box.hidden = !kind;
  if (!kind || box.dataset.kind === kind) return;
  box.dataset.kind = kind;
  const piece = (name) => h(`img.${name}`, { src: ART.url(`office/${name}.webp`), alt: "", draggable: "false" });
  const again = kind === "error" && h("button.retry", { type: "button" }, L("重试", "Retry"));
  if (again) again.addEventListener("click", () => run());
  box.replaceChildren(...(kind === "error" ? [h("p", {}, L("没读到办公室", "Could not read the offices")), again]
    : [h("span.room", {}, piece("chair"), piece("desk"), piece("plant")), h("b", {}, L("还没有人上班", "Nobody at work yet")),
      h("p", {}, L("在 Claude、Codex 或 Antigravity 的对话里派出第一件活，办公室就会出现在这里。", "Hand out a first task in a Claude, Codex or Antigravity chat and its office shows up here."))]));
}

// ---- the bottom bar: what the app itself could not do, and a way to try again; a way to end what is being read out ----
// Pasting a command is the fallback: offered once a retry ended in the same error again.
const serviceRetry = { count: 0, error: null, again: false };
function retryService() {
  const error = state.status?.service?.error ?? null;
  if (error !== serviceRetry.error) serviceRetry.again = false;
  serviceRetry.count++;
  serviceRetry.error = error;
}
// `fresh` says the status was read after the last Retry, so its failure is that retry's outcome.
function followServiceRetry(service, fresh) {
  if (service?.state === "failed") {
    if (fresh && serviceRetry.count && service.error === serviceRetry.error) serviceRetry.again = true;
  } else if (!["upgrading", "installing"].includes(service?.state)) {
    Object.assign(serviceRetry, { error: null, again: false });
  }
}
function link(text, to, go) {
  const el = h("a.retry", { href: to }, text);
  el.addEventListener("click", () => { go?.(el); state.slowAt = 0; });
  return el;
}
const stopVoice = () => fetch("/app/voice/player/command", { method: "POST", headers: { "X-AgentNave-Action": "1", "Content-Type": "application/json" }, body: JSON.stringify({ kind: "stop_all" }) }).catch(() => {});
let systemKey = "";
function drawSystem() {
  const { update, service } = state.status || {}, { voice, offline } = state;
  const stop = voice?.jobs?.length ? L("停止播放", "Stop playing") : voice?.follow ? L("停止收听", "Stop listening") : "";
  // An update that stopped at its service step failed for the reason the service gives.
  const kind = service?.state === "failed" ? "service" : update?.state === "failed" ? "update"
    : serviceRetry.count && ["upgrading", "installing"].includes(service?.state) ? "upgrading" : offline ? "offline" : "";
  const command = kind === "service" && serviceRetry.again && service.error === serviceRetry.error;
  const key = JSON.stringify([root.lang, stop, kind, command, service?.error, update?.error]);
  if (key === systemKey) return;
  systemKey = key;
  const out = [];
  if (stop) {
    const button = h("button.retry", { type: "button" }, stop);
    button.addEventListener("click", stopVoice);
    out.push(button);
  }
  const say = (text, tip) => out.push(h("span.say", tip ? { "data-tip": `${text}\n${tip}` } : {}, text));
  if (kind === "service") {
    say(L("服务升级没成功", "Service not upgraded"), service.error);
    if (command) out.push(link(L("复制命令", "Copy command"), "/app/copy-service-command", (el) => { setText(el, L("已复制", "Copied")); setTimeout(() => setText(el, L("复制命令", "Copy command")), 2000); }));
    out.push(link(L("重试", "Retry"), "/app/upgrade-service", retryService));
  } else if (kind === "update") {
    say(L("更新没成功", "Update failed"), update.error);
    out.push(link(L("重试", "Retry"), "/app/update"));
  } else if (kind === "upgrading") say(L("正在升级服务", "Upgrading the service"));
  else if (kind === "offline") say(L("没读到最新情况", "Not up to date"));
  $("system").replaceChildren(...out);
  // Three buttons and a sentence need the width: the way in is then its mark, still named for a screen reader.
  setAttr($("open-word"), "class", stop && command ? "sr-only" : null);
}
addEventListener("agentnave:voice-player", ({ detail }) => { state.voice = detail; drawSystem(); });
load("/app/voice/player").then((voice) => { state.voice ??= voice; drawSystem(); }, () => {});

// ---- hover card: details stay out of the layout until asked for ----
let tipTimer = 0, tipFor = null;
function hideTip() {
  clearTimeout(tipTimer);
  tipFor = null;
  $("tip").hidden = true;
}
function showTip(el) {
  if (!el.isConnected || tipFor !== el) return;
  const card = $("tip"), [head, ...sub] = el.getAttribute("data-tip").split("\n");
  card.replaceChildren(h("b", {}, head), ...sub.filter(Boolean).map((text) => h("span", {}, text)));
  card.hidden = false;
  const box = el.getBoundingClientRect(), wide = document.body.clientWidth, top = box.top - card.offsetHeight - 4;
  card.style.left = `${Math.max(8, Math.min(wide - card.offsetWidth - 8, box.left + box.width / 2 - card.offsetWidth / 2))}px`;
  card.style.top = `${top < 4 ? box.bottom + 4 : top}px`;
}
function tipOver(target, wait) {
  const el = target?.closest?.("[data-tip]");
  if (el === tipFor) return;
  hideTip();
  if (!el) return;
  tipFor = el;
  tipTimer = setTimeout(showTip, wait, el);
}
// WebKit is not told that the pointer left a window that hides under it: opened again, whatever was under the
// pointer still matches :hover and is reported as pointed at. So neither the cards nor the hover styles
// (data-pointer in panel.css) believe it until the pointer is somewhere else than it was.
const root = document.documentElement;
let spot = null;
const pointing = () => "pointer" in root.dataset;
document.addEventListener("pointermove", ({ target, clientX: x, clientY: y }) => {
  if (!pointing() && spot && (x !== spot.x || y !== spot.y)) {
    root.dataset.pointer = "";
    tipOver(target, 250);
  }
  spot = { x, y };
}, { passive: true });
document.addEventListener("pointerover", (event) => { if (pointing()) tipOver(event.target, 250); });
root.addEventListener("pointerleave", hideTip);
document.addEventListener("focusin", (event) => { if (event.target.matches?.(":focus-visible")) tipOver(event.target, 0); });
document.addEventListener("focusout", hideTip);
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  event.preventDefault(); // else the system beeps at a key nobody took
  fetch("/app/window/close", { method: "POST", headers: { "X-AgentNave-Action": "1" } }).catch(() => {});
});

// ---- drawing ----
// Only that someone stopped is spoken, once, to a screen reader.
const seen = new Map();
function announce(managers) {
  const said = [];
  for (const m of managers) for (const d of m.desks || []) {
    const id = `${m.group}|${d.key}`, busy = working(d);
    if (seen.get(id) && !busy) said.push(L(`${chatName(m)}：${nameOf(d)} 结束了`, `${chatName(m)}: ${nameOf(d)} is done`));
    seen.set(id, busy);
  }
  if (said.length) $("announce").textContent = said.join(L("；", "; "));
}
function draw() {
  // An answer that comes once the panel is hidden belongs to an opening that is over: drawn, its height and order
  // would be the next one's.
  if (AN.isHidden()) return;
  if (state.data) {
    const next = (state.before = view(state.data, state.before));
    none(next.offices.length ? "" : "empty");
    offices($("offices"), next.offices, (office) => office.id);
    quiets($("quiets"), next.quiet, (m) => m.group);
    $("quiets").hidden = !next.quiet.length;
    const rows = [...$("offices").children];
    stops($("index"), next.offices.map((office, i) => ({ id: office.id, m: office.m, row: rows[i] })), (stop) => stop.id);
  } else none(state.offline ? "error" : "");
  AN.panelQuota.draw(state.quota, state.health);
  drawSystem();
  if (tipFor && !tipFor.isConnected) hideTip();
  fit();
}

// ---- one timer for everything the panel reads; hidden, it reads nothing ----
async function refresh() {
  const now = Date.now(), retries = serviceRetry.count;
  const slow = now - state.slowAt >= SLOW || ["upgrading", "installing"].includes(state.status?.service?.state);
  const quota = now - state.quotaAt >= (state.quota?.accounts?.some((a) => a.running) ? PACE : QUOTA);
  if (slow) state.slowAt = now;
  if (quota) state.quotaAt = now;
  const read = async (due, path, take) => { if (due) try { take(await load(path)); } catch { /* the last answer stays */ } };
  await Promise.all([
    load("/app/stage").then((data) => { announce(data.managers || []); Object.assign(state, { data, offline: false }); }, () => { state.offline = true; }),
    read(slow, "/app/status", (status) => { state.status = status; followServiceRetry(status.service, retries === serviceRetry.count); }),
    read(slow, "/app/provider-health", (health) => { state.health = health; }),
    read(quota, "/app/usage/quota", (answer) => { state.quota = answer; }),
  ]);
  draw();
  if (!AN.isHidden()) reveal();
}

// Each opening starts afresh: the latest work first, every crowd folded, the window as tall as that takes. The inner
// shell is armed while hidden and glides in with the first answer, without a flash of what was there before; an
// answer that is long in coming does not keep the panel empty.
const PATIENCE = 250;
let wasHidden = AN.isHidden(), waiting = 0;
function reveal() {
  clearTimeout(waiting);
  delete root.dataset.panelArm;
}
addEventListener("agentnave:visibility", () => {
  const hidden = AN.isHidden();
  if (hidden === wasHidden) return;
  wasHidden = hidden;
  clearTimeout(waiting);
  if (hidden) {
    root.dataset.panelArm = "true";
    delete root.dataset.pointer;
    document.activeElement?.blur?.(); // or what was last clicked gets the focus, and its card, back
    Object.assign(state, { before: null, slowAt: 0 });
    state.all.clear();
    tallest = 0;
    hideTip();
    $("list").scrollTop = 0;
  } else waiting = setTimeout(reveal, PATIENCE);
});
// A model-name choice changes the names shown; draw them again now.
addEventListener("agentnave:model-names", draw);
addEventListener("agentnave:preferences", ({ detail }) => {
  if (!detail) return;
  if (typeof detail.language === "string") root.dataset.lang = detail.language;
  const next = detail.resolved_language === "en" || detail.resolved_language === "zh-CN"
    ? detail.resolved_language
    : detail.language === "en" ? "en"
      : detail.language === "zh" ? "zh-CN"
        : null;
  if (next) AN.setLanguage?.(next);
});
addEventListener("agentnave:language", () => {
  delete $("none").dataset.kind;
  hideTip();
  setAttr(document.querySelector(".gear"), "data-tip", L("设置", "Settings"));
  draw();
});

setAttr(document.querySelector(".gear"), "data-tip", L("设置", "Settings"));
for (const el of document.querySelectorAll("a[href]")) setAttr(el, "href", href(el.getAttribute("href")));
const run = poll(refresh, PACE);
