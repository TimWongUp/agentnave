// The conversation column's reading: one card per meeting or private task, then a chat stream.
// In a desk's stream the other seats of its rounds stay one line each.
const tp = { key: "", cards: new Map() };
// The first line that says something: answers often open with a bare heading such as "结论".
function tpFirst(text) {
  const lines = plain(text).split("\n").map((l) => l.trim().replace(/^([-*+]|\d+[.)])\s+/, "")).filter(Boolean);
  return lines.find((l) => l.length > 6) || lines[0] || "";
}
// The first sentence that says something. A full stop after a number in a list (1.) or a short form (e.g.) ends none, nor do
// several in a row, nor one that a small letter follows.
const TP_SHORT = /(?:^|[^\w.])(?:\d{1,2}|[A-Za-z]|(?:[A-Za-z]\.)+[A-Za-z]|vs|cf|fig|no|approx|Mr|Ms|Mrs|Dr)$/i;
function tpSentence(text) {
  const line = tpFirst(text);
  for (const { 0: mark, index } of line.matchAll(/。+|[！？]|\.+(?=\s|$)|[!?](?=\s|$)/g)) {
    const end = index + mark.length;
    if (index < 6 || (end < line.length && mark.length > 1)) continue;
    if (mark === "." && (TP_SHORT.test(line.slice(0, index)) || /^\s+[a-z]/.test(line.slice(end)))) continue;
    return line.slice(0, end);
  }
  return line;
}
const tpRoundKey = (m) => `${m.conversation}|${m.round}`;
// What a desk's stream lists: its own messages, plus the other seats' answers in its rounds.
function deskStream(list, ctx, key) {
  const own = new Set(list.filter((m) => inDesk(m, key, ctx)).map((m) => m.id));
  const rounds = new Set(
    list.filter((m) => own.has(m.id) && m.thread?.kind === "room" && m.round > 0).map(tpRoundKey),
  );
  const peers = new Set(
    list
      .filter((m) => !own.has(m.id) && !isBoss(m) && m.thread?.kind === "room" && rounds.has(tpRoundKey(m)))
      .map((m) => m.id),
  );
  return { peers, shown: list.filter((m) => own.has(m.id) || peers.has(m.id)) };
}
// Where a message or conversation is read: a room's stream, or the desk that did the task.
function tpScopeOf(m, ctx) {
  if (!m) return { kind: "all" };
  if (m.thread?.kind === "room" && ctx.rooms.has(m.conversation)) return { kind: "room", id: m.conversation };
  if (m.desk && ctx.channels?.owner.has(m.id))
    return { kind: "channel", lead: ctx.channels.owner.get(m.id) || (ctx.channels.leadKeys.has(m.desk) ? m.desk : null), key: m.desk };
  return ctx.desks.has(m.desk) ? { kind: "desk", key: m.desk } : { kind: "all" };
}

// Everyone has a list of their own: whom it is about tells one from another.
const scopeKeyOf = (group, d) => group + JSON.stringify(d.kind === "channel" ? { kind: d.kind, lead: d.lead || null, key: d.key || d.lead || null } : d);
// Takes the reader to what a member waits for, else to the message asked for or their latest words; a lead's list just opens at its end.
// `lit`: whether that message blinks. Not from a face in the lead's own list, where a list is opened and nobody asked for a message.
function locateMember(key, jump = false, at = null, lit = true) {
  // In the chat's order: a member's typing bubble is an old node with their newest words.
  const messages = state.chat.messages.filter(m => m.desk === key && state.nodes.has(m.id)).map(m => state.nodes.get(m.id));
  const target = [...state.nodes.values()].find(rec => rec.message?.desk === key && isAsking(rec.message)) || (key === state.drawer.lead ? null : state.nodes.get(at) || messages.at(-1));
  if (target) flash(target.el, jump, lit);
}
function channelName(ctx, lead) {
  const desk = ctx.desks.get(lead);
  return desk?.role || (desk && deskName(desk)) || lead;
}
function channelTitle(ctx, d) {
  const key = d.key || d.lead, title = d.name && !ctx.desks.has(key) ? d.name : channelName(ctx, key); // `name`: of a member only a report tells of
  return ChatSwarm.isLead(ctx, d) && AN.stripRolePrefix ? AN.stripRolePrefix(title, ["组长", "Lead"]) : title;
}
// The same list for the ear. Its host is whoever hands out the work in it.
function voiceChannel(ctx, d) {
  const key = d.key || d.lead, team = ChatSwarm.isLead(ctx, d), under = team ? null : d.lead;
  const names = k => [k, ...(ctx.desks.get(k)?.aliases || [])];
  const ids = team ? names(key).map(k => "channel:" + k)
    : names(under || "@boss").flatMap(l => names(key).map(k => `channel:${l}/${k}`));
  return { id: ids[0], title: channelTitle(ctx, d), lead: under, aliases: ids.slice(1) };
}
function channelHead(ctx, d) {
  const key = d.key || d.lead, who = ctx.desks.get(key);
  const icon = who || (ctx.logo && { provider: ctx.c.host, model: ctx.c.boss_art_model || seatHolder(ctx.c).model });
  const isLead = ChatSwarm.isLead(ctx, d);
  const fullName = channelName(ctx, key);
  const leadFull = d.lead ? channelName(ctx, d.lead) : "";
  const leadShort = leadFull && AN.stripRolePrefix ? AN.stripRolePrefix(leadFull, ["组长", "Lead"]) : leadFull;
  const team = [...ctx.desks.values()].filter(m => m.swarm?.lead === key).length;
  const about = isLead ? team ? AN.plural(team, "与主管 · {count} 位组员", "With the supervisor · {count} member", "With the supervisor · {count} members") : L("与主管 · 还没派组员", "With the supervisor · no members yet")
    : d.lead ? L(`与组长「${leadShort}」`, `With their lead, ${leadShort}`) : L("与主管", "With the supervisor");
  const fullAbout = !isLead && d.lead ? L(`与组长「${leadFull}」`, `With their lead, ${leadFull}`) : about;
  const title = channelTitle(ctx, d);
  const fullTitle = who ? fullName : title;
  const sub = [who && deskName(who), accountOf(who), about].filter(Boolean).join(" · ");
  const fullSub = [who && deskName(who), accountOf(who), fullAbout].filter(Boolean).join(" · ");
  return {
    key: `channel|${!!ctx.logo}|${key}|${ctx.logo ? modelLogoKey(icon) : who ? deskChar(who) : ctx.c.host}`,
    ico: () => ctx.logo?.(icon)
      || (who ? ART.head(deskChar(who)) : hostTile(ctx.c.app || ctx.c.host, ctx.c.label)),
    title, fullTitle, sub, fullSub, back: !isLead && d.lead ? L(`回到${leadFull}`, `Back to ${leadFull}`) : "",
  };
}

// ---------------------------------------------------------------- a lead's list, and a member's
// Every list is between two: the supervisor and a lead, or a lead and one of their members. What goes on below a lead is told in
// theirs by a row of faces under the lead's last bubble of each task of the supervisor's (updateCrew); a face leads to the list
// of that member and the lead.
//
// Members hand in by a turn of the lead's own (reportOf): what they wrote is in their list already as their own words, so only what
// is said nowhere else is kept from it. The plan: `entries`, the lead's list in the order it is read, each { m } or { topic };
// `said`, each member's list; `asides`, what a report adds to an answer listed; `stand`, the row to go to for a report, which is
// drawn nowhere itself.
function teamPlan(ctx, lead) {
  const shown = ChatSwarm.channelMessages(ctx, { lead, key: lead }, true);
  const { owner, byId } = ctx.channels, topics = [], list = [], said = new Map(), asides = new Map(), stand = new Map();
  const callOf = (m) => m.delegation || byId.get(m.reply_to)?.delegation || ctx.delegations.get(m.approval?.invocation_id) || null;
  // A lead who is only told to go on has a turn without a record of its own: what then comes is for the task last given.
  const known = (inv) => topics.findLast((t) => t.inv === inv), earlier = (inv) => ctx.delegations.get(inv)?.message;
  const topicAt = (inv) => (inv && (known(inv) || ((earlier(inv) || topics.at(-1)?.inv) && open(null, inv)))) || topics.at(-1) || open(null);
  function open(m, inv = m && callOf(m)?.invocation_id) { // null: its task is further back than the list goes, and so comes first
    // `under`: the entry its row hangs from, the lead's last bubble or else the task itself.
    const topic = { id: m?.id || `earlier:${inv || `${ctx.c.group}|${lead}`}`, task: m, inv, members: new Map(), conflicts: new Set(), waiting: [], rest: [], unread: [], lost: [], under: m && { m } };
    if (m) {
      topics.push(topic);
      list.push(topic.under);
    } else topics.splice(topics.filter((t) => !t.task).length, 0, topic);
    return topic;
  }
  const memberOf = (topic, key, name) => {
    key = ctx.aliases?.get(key) || key;
    if (!topic.members.has(key)) topic.members.set(key, { key, name, messages: [] });
    return topic.members.get(key);
  };
  const tell = (who, m) => {
    who.messages.push(m);
    if (!said.has(who.key)) said.set(who.key, []);
    said.get(who.key).push(m);
  };
  // A nested dispatch is under whoever dispatched it, and with them under the same task.
  const parentOf = (m) => {
    let call = callOf(m);
    for (let hops = 0; call && hops < 8; hops++) {
      const parent = call.parent_invocation_id, above = ctx.delegations.get(parent);
      if (parent && (known(parent) || !above?.parent_invocation_id)) return parent;
      call = above;
    }
    return null;
  };
  const answered = new Set(shown.filter((m) => m.kind === "reply" || m.kind === "notice").map((m) => m.reply_to));
  for (const m of shown) {
    const report = wholeReport(m), inv = callOf(m)?.invocation_id;
    if (owner.get(m.id)) tell(memberOf(topicAt(parentOf(m)), m.desk), m);
    else if (report) {
      const topic = topicAt(inv), words = report.guidance.filter((text) => !shown.some((one) => one.kind === "steer" && callOf(one)?.invocation_id === inv && one.text?.trim() === text.trim()));
      stand.set(m.id, `crew:${topic.id}`);
      report.events.forEach((e, i) => handIn(topic, m, e, `${m.id}#${i}`, !answered.has(m.id)));
      report.conflicts.forEach((path) => topic.conflicts.add(path));
      if (!report.partial) topic.waiting = report.waiting;
      if (report.rest) topic.rest.push(report.rest);
      if (report.lost) topic.lost.push(m.id);
      if (report.raw) topic.unread.push(report.raw);
      if (words.length) list.push({ m: { ...m, text: words.join("\n\n"), guidance: true, truncated: false, body_locator: null } });
    } else if (m.kind === "prompt" && isBoss(m) && AN.messageBody.isUpdate(m.text)) {
      // The service sent it for members, in a form unknown here: no words of the supervisor's, so it waits folded in the row.
      const topic = topicAt(inv);
      stand.set(m.id, `crew:${topic.id}`);
      topic.unread.push(m.text);
    } else if (m.kind === "prompt" && !(inv && (known(inv) || (earlier(inv) && earlier(inv) !== m.id)))) open(m);
    else {
      const entry = { m };
      list.push(entry);
      if (!isSender(m) && (["reply", "notice", "typing"].includes(m.kind) || isAsking(m))) topicAt(inv).under = entry;
    }
  }
  function handIn(topic, m, e, id, fresh) {
    const mine = (one) => callOf(one)?.invocation_id === e.invocation_id;
    const desk = [...topic.members.values()].find((one) => one.messages.some(mine))?.key || ctx.delegations.get(e.invocation_id)?.desk;
    const who = memberOf(topic, desk || `call:${e.invocation_id}`, e.title), there = who.messages.filter(mine);
    const add = (more) => {
      const from = there.at(-1), d = ctx.desks.get(who.key);
      tell(who, { id, relayed: true, kind: "reply", conversation: from?.conversation || m.conversation, desk: who.key, thread: { kind: "desk", key: who.key }, time: m.time, visibility: "private", to: [],
        speaker: from && !isSender(from) ? from.speaker : { role: "member", provider: d?.provider, model: d?.model, identity: d?.identity, effort: d?.effort, account: d?.account, ...(!d && { identity: { role: e.title || L("组员", "Member"), model_source: "unknown" } }) },
        delegation: { invocation_id: e.invocation_id }, ...more });
    };
    // Until the lead's turn on it is over the question stands; then it is something the member once said.
    const ask = (approval) => add(fresh ? { kind: "approval", text: "", approval: { ...approval, status: "pending", invocation_id: e.invocation_id } } : { asked: true, text: reportText(e) });
    if (e.event === "child_prompt") {
      const hasApproval = (items) => items.some((one) => one.kind === "approval" && (!one.approval?.prompt_id || !e.prompt_id || one.approval.prompt_id === e.prompt_id));
      if (!hasApproval(there) && !hasApproval(shown.filter((one) => owner.get(one.id) && mine(one)))) ask({ kind: e.kind, tool_name: e.tool_name, tool_input: e.tool_input, questions: e.questions });
      return;
    }
    if (e.event === "child_ask") return ask({ kind: "question", questions: [e.question, e.context].filter(Boolean).map((question) => ({ question: typeof question === "string" ? question : JSON.stringify(question) })) });
    if (e.event === "child_blocked") return add({ kind: "notice", status: "blocked", text: AN.MEMBER.blocked[0], detail: reportText(e) });
    const results = there.filter((one) => one.kind === "reply" || one.kind === "notice").filter((one) => !one.relayed);
    if (!results.length) return add(["succeeded", "review"].includes(e.status) ? { status: e.status, text: reportText(e) || L("没有正文。", "No text.") } : { kind: "notice", status: e.status, text: pick(AN.MEMBER, e.status)[0], detail: reportText(e) });
    const more = reportParts(e).filter((part) => !results.some((one) => tells(one, part)));
    const last = results.at(-1).id;
    if (more.length) asides.set(last, [asides.get(last), ...more].filter(Boolean).join("\n\n"));
  }
  // A relayed pending ask from a lead's report arrives before the member's typing bubble in `shown`;
  // place it after that invocation's typing bubble to match the server's timeline order.
  const placeRelayedAsks = (messages) => {
    const live = new Set(messages.filter((one) => one.kind === "typing").map((one) => callOf(one)?.invocation_id).filter(Boolean));
    if (!live.size || !messages.some((one) => one.relayed && isAsking(one) && live.has(callOf(one)?.invocation_id))) return;
    const attached = new Map(), kept = [];
    for (const one of messages) {
      const inv = isAsking(one) && callOf(one)?.invocation_id;
      if (inv && live.has(inv)) (attached.get(inv) || attached.set(inv, []).get(inv)).push(one);
      else kept.push(one);
    }
    messages.length = 0;
    for (const one of kept) {
      messages.push(one);
      const inv = one.kind === "typing" && callOf(one)?.invocation_id;
      if (inv && attached.has(inv)) {
        messages.push(...attached.get(inv).sort((a, b) => (AN.at(a.time) || 0) - (AN.at(b.time) || 0)));
        attached.delete(inv);
      }
    }
  };
  for (const list of said.values()) placeRelayedAsks(list);
  for (const topic of topics) for (const who of topic.members.values()) placeRelayedAsks(who.messages);
  for (const topic of topics) {
    topic.live = ["running", "pending"].includes(ctx.delegations.get(topic.inv)?.status);
    // Whom the last report still waited for, and who has no message in the list to tell how it went.
    const listed = new Set([...topic.members.values()].flatMap((one) => one.messages.map((m) => callOf(m)?.invocation_id)));
    for (const inv of topic.waiting) {
      const call = ctx.delegations.get(inv), status = call?.status || (topic.live ? "running" : "unknown");
      if (listed.has(inv) || !["running", "pending"].includes(status)) continue;
      const who = memberOf(topic, call?.desk || `call:${inv}`);
      who.status = status;
      if (!said.has(who.key)) said.set(who.key, []); // a list there is, with nothing in it yet
    }
  }
  const rows = topics.filter((t) => t.members.size || t.conflicts.size || t.rest.length || t.unread.length || t.lost.length);
  const entries = [...rows.filter((t) => !t.under).map((topic) => ({ topic })), ...list.flatMap((entry) => [entry, ...rows.filter((t) => t.under === entry).map((topic) => ({ topic }))])];
  return { entries, said, asides, stand };
}
// A long report is listed cut short, and what it alone says stands at its end: the rest is fetched, and until it is here
// what there is of it is used. `lost`: it could not be fetched. `raw`: it was, and does not read as a report.
function wholeReport(m) {
  const part = reportOf(m);
  if (!part || m.truncated !== true) return part;
  const cache = (state.reports ||= new Map()), url = AN.messageBody.path(m);
  if (!url) return { ...part, partial: true, lost: true };
  if (!cache.has(m.id)) {
    cache.set(m.id, { ...part, partial: true });
    AN.messageBody.fetchText(url).then((text) => AN.messageBody.report(text) || { ...part, partial: true, raw: text }, () => ({ ...part, partial: true, lost: true })).then((report) => {
      cache.set(m.id, report);
      if (state.reports === cache && state.chat) renderConv(state.chat, state.ctx);
    });
  }
  return cache.get(m.id);
}
// Whether a message says what a report quotes of it; either may have been cut short.
function tells(m, part) {
  const flat = (text) => String(text || "").replace(/\s+/g, " ").trim(), said = flat(m.text), want = flat(part);
  return !want || flat(m.detail).includes(want) || said.startsWith(want) || (m.truncated === true && want.startsWith(said.slice(0, 160)));
}
// The record on screen for a message; for a report, the row of those who handed in.
const nodeOf = (id) => state.nodes.get(id) || state.nodes.get(state.stand?.get(id));
const isAsking = (m) => m.approval?.status === "pending";
// Whether a question still stands: neither has its call ended nor was an answer handed in for it. What came of an earlier call says nothing of it.
function stillAsks(m, messages, ctx) {
  const callOf = (one) => one.delegation?.invocation_id || one.approval?.invocation_id || ctx.channels.byId.get(one.reply_to)?.delegation?.invocation_id, inv = callOf(m);
  return isAsking(m) && !["succeeded", "failed", "blocked", "cancelled", "interrupted"].includes(ctx.delegations.get(inv)?.status)
    && !messages.some((one) => (one.kind === "reply" || one.kind === "notice") && !one.asked && callOf(one) === inv);
}
// Where a member stands with a task, by the last that was said.
function memberState({ key, messages, status: told }, ctx) {
  const last = messages.findLast((m) => m.kind !== "steer" && m.kind !== "approval" && !m.asked);
  const over = last && (last.kind === "reply" || last.kind === "notice"), call = (m) => ctx.delegations.get(m?.delegation?.invocation_id)?.status;
  const status = !last ? told || call(messages.at(-1)) || "unknown" : last.kind === "typing" ? "running" : over ? last.status || "succeeded" : call(last) || "pending";
  const active = ["running", "pending"].includes(status);
  if (messages.some((m) => stillAsks(m, messages, ctx)) || (!over && active && ctx.desks.get(key)?.swarm?.asking)) return { word: L("待答复", "Needs answer"), tone: "ask", active: true };
  return { word: pick(AN.MEMBER, status)[0], tone: active ? "run" : status === "succeeded" || status === "review" ? "done" : ["failed", "blocked"].includes(status) ? "bad" : "off", active, why: last?.kind === "notice" ? tpFirst(humanNoticeDetail(last.detail)) : "" };
}
// ---- the row of faces: whom the office would show of so many comes first (ChatSwarm.shown), the others wait behind "+N" with
// their names. While there is room for all, everyone is here, however their work ended.
function createCrew() {
  const rec = { sep: true, ones: new Map(), faces: h("div.crew-faces", { role: "group" }), more: h("button.crew-more", { type: "button" }), rest: h("div.crew-rest"), notes: h("div.crew-notes") };
  rec.moreText = h("span");
  rec.moreMark = h("i", { "aria-hidden": "true" });
  rec.more.append(rec.moreText, rec.moreMark);
  rec.el = h("div.crew", {}, rec.faces, rec.rest, rec.notes);
  rec.more.addEventListener("click", () => {
    const end = nearBottom();
    rec.open = !rec.open;
    setAttr(rec.more, "aria-expanded", String(rec.open));
    setHidden(rec.rest, !rec.open);
    if (end) el.tl.scrollTop = el.tl.scrollHeight;
  });
  return rec;
}
function createFace(key) {
  const one = { key, face: h("span.crew-face"), sign: h("i"), name: h("span.crew-name"), word: h("span.crew-word") };
  one.el = h("button.crew-one", { type: "button" }, h("span.crew-ava", {}, one.face, one.sign), one.name, one.word);
  one.el.addEventListener("click", () => openMember(one));
  return one;
}
function updateCrew(rec, topic, ctx) {
  const focus = document.activeElement, was = rec.ones, members = [...topic.members.values()].map((member) => ({ ...member, now: memberState(member, ctx) }));
  const over = !topic.live && !members.some(({ now }) => now.active), full = members.length > ChatSwarm.SHOWN;
  const time = (list) => list.at(-1)?.time;
  const { places, others } = ChatSwarm.shown(members.map(({ key, messages, now }) => ({
    key, status: now.tone === "ask" ? "review" : now.active ? "running" : full && now.tone !== "done" ? "failed" : "idle",
    last_prompted: time(messages.filter((m) => m.kind === "prompt")), last_active: time(messages),
  })), rec.places);
  rec.places = places;
  rec.ones = new Map(members.map((member) => {
    const one = was.get(member.key) || createFace(member.key);
    updateFace(one, member, topic, ctx, over);
    return [member.key, one];
  }));
  const rest = others.map(({ key }) => rec.ones.get(key)), count = (tone, list = members) => list.filter((one) => one.now.tone === tone).length, asks = count("ask", rest);
  setHidden(rec.more, !rest.length);
  setText(rec.moreText, `+${rest.length}`);
  setText(rec.moreMark, asks ? "?" : "");
  setAttr(rec.more, "data-tone", asks ? "ask" : null);
  setAttr(rec.more, "aria-expanded", String(Boolean(rec.open)));
  const more = [AN.plural(rest.length, `另有 ${rest.length} 位组员`, `${rest.length} more member`, `${rest.length} more members`), asks && L(`${asks} 位待答复`, `${asks} waiting for an answer`)].filter(Boolean).join(L("，", ", "));
  setAttr(rec.more, "aria-label", more);
  setAttr(rec.more, "title", more);
  reconcile(rec.faces, [...places.map((key) => rec.ones.get(key).el), rec.more]);
  reconcile(rec.rest, rest.map((one) => one.el));
  setHidden(rec.rest, !rec.open || !rest.length);
  setHidden(rec.faces, !members.length);
  if (rec.el.contains?.(focus) && document.activeElement !== focus) (focus.closest("[hidden]") ? rec.more : focus).focus({ preventScroll: true });
  rec.asks = count("ask");
  setAttr(rec.el, "data-over", over ? "" : null);
  setAttr(rec.faces, "aria-label", [topic.task ? "" : L("更早的任务", "An earlier task"), AN.plural(members.length, `${members.length} 位组员`, `${members.length} member`, `${members.length} members`), count("run") && L(`${count("run")} 位进行中`, `${count("run")} at work`), rec.asks && L(`${rec.asks} 位待答复`, `${rec.asks} waiting for an answer`)].filter(Boolean).join(L("，", ", ")));
  const notes = [topic.conflicts.size && L("多人改了同一文件：", "Changed by several members: ") + [...topic.conflicts].join(L("、", ", ")), ...topic.rest].filter(Boolean);
  const key = JSON.stringify([document.documentElement.lang, notes, topic.unread, topic.lost]);
  if (rec.notesKey !== key) {
    rec.notesKey = key;
    const retry = topic.lost.length && h("button.crew-retry", { type: "button" }, L("有回报没读全，重试", "A report is incomplete. Retry"));
    if (retry) retry.addEventListener("click", () => {
      for (const id of topic.lost) state.reports?.delete(id);
      renderConv(state.chat, state.ctx);
    });
    rec.notes.replaceChildren(...[...notes.map((text) => h("p", {}, text)), retry,
      ...topic.unread.map((text) => h("details", {}, h("summary", {}, L("有一条回报无法识别", "A report could not be read")), h("pre", {}, text)))].filter(Boolean));
  }
  setHidden(rec.notes, !rec.notes.children.length);
}
function updateFace(one, member, topic, ctx, over) {
  const { key, messages, now } = member, desk = ctx.desks.get(key), spoke = messages.findLast((m) => !isSender(m));
  const speaker = spoke ? spoke.speaker : targetWho(targets(messages[0] || {}, ctx)[0] || {}), role = desk?.role || speaker?.identity?.role;
  const model = desk || speaker?.identity ? deskName(speaker?.identity ? speaker : desk) : "", name = role || model || member.name || L("组员", "Member");
  const rank = messageRank(spoke || { desk: key, speaker: { role: "member" }, delegation: messages[0]?.delegation }, ctx), tasks = messages.filter((m) => m.kind === "prompt");
  one.now = now;
  one.title = desk ? null : name;
  one.at = (spoke || messages.at(-1))?.id;
  const faceKey = `${!!ctx.logo}|${desk ? (ctx.logo ? modelLogoKey(desk) : deskChar(desk)) : `${speaker?.provider}|${speaker?.model}`}|${ART.version()}`;
  if (one.faceKey !== faceKey) {
    one.faceKey = faceKey;
    one.face.replaceChildren(ctx.logo?.(desk || speaker || {}) || ART.head(desk ? deskChar(desk) : ART.character(speaker?.provider, speaker?.model), "idle"));
  }
  setAttr(one.el, "data-tone", now.tone);
  OfficeLook.sign(one.sign, now.tone, now.tone === "run");
  setText(one.name, name);
  setText(one.word, now.word);
  const called = rank === L("评审", "Review") && name !== rank ? `${rank} · ${name}` : name;
  setAttr(one.el, "aria-label", [called, now.word, now.why].filter(Boolean).join(L("，", ", ")));
  setAttr(one.el, "title", [
    [called, role && model, accountOf(speaker || {})].filter(Boolean).join(" · "),
    [now.word, tasks.length > 1 && AN.plural(tasks.length, "来回 {count} 轮", "{count} round", "{count} rounds")].filter(Boolean).join(" · "),
    tasks.length ? tpFirst(tasks[0].text) : member.name !== name && member.name, now.why,
  ].filter(Boolean).join("\n"));
}
// From a face to that member's list, at what they last said on that task, and from there back to the lead's as it was left.
function openMember(one) {
  const { drawer } = state;
  openScope({ kind: "channel", lead: drawer.lead || drawer.key, key: one.key, ...(one.title && { name: one.title }) }, null, one.at, false);
  if (state.left) state.left.from = one.el;
  el.drBack.focus({ preventScroll: true });
}
function backToLead() {
  const { lead, key } = state.drawer, from = state.left?.from;
  showMessageScope({ kind: "channel", lead, key: lead });
  const face = from?.isConnected ? from : [...state.nodes.values()].findLast((rec) => rec.ones?.has(key))?.ones.get(key).el;
  (face?.closest("[hidden]") ? face.closest(".crew").querySelector(".crew-more") : face)?.focus({ preventScroll: Boolean(from) });
}
// A lead's list is put aside as it is while a member of theirs is read: what was opened in it, and where the reader stood.
// Says whether the list to be shown now is one that was put aside.
function swapLists(c, ctx) {
  const d = state.drawer, idOf = (key) => ctx.aliases?.get(key) || key || null, own = d.kind === "channel" && ChatSwarm.isLead(ctx, d);
  const lead = d.kind === "channel" ? idOf(own ? d.key || d.lead : d.lead) : null, same = (one) => Boolean(one && lead && one.group === c.group && idOf(one.lead) === lead);
  // A list that went out of sight, or whose place another kind took, has nothing to put aside.
  const on = state.scopeKey && state.nodes.size && state.list?.nodes === state.nodes ? state.list : null;
  const back = own && same(state.left) ? state.left : null;
  if (!own && same(on)) state.left = { ...on, seenIds: state.seenIds, expanded: state.expanded, messageBodies: state.messageBodies, unseen: state.unseen, children: [...el.inner.children], top: el.tl.scrollTop };
  else if (own || !same(state.left)) state.left = null;
  if (!same(state.reportsOf)) {
    state.reports = new Map();
    state.reportsOf = { group: c.group, lead };
  }
  const { nodes = new Map(), seenIds = new Set(), expanded = new Set(), messageBodies = new Map(), unseen = 0, children = [], top = 0 } = back || {};
  Object.assign(state, { nodes, seenIds, expanded, messageBodies, unseen });
  state.list = own ? { group: c.group, lead, nodes } : null;
  el.inner.replaceChildren(...children);
  el.tl.scrollTop = top;
  return Boolean(back);
}

const ofReport = (t, m) => t.kind === "task" && t.prompt.desk === m.desk && t.prompt.delegation?.invocation_id === m.delegation?.invocation_id;
function tpTopics(list) {
  const topics = [];
  const byKey = new Map();
  const add = (key, topic) => {
    byKey.set(key, topic);
    topics.push(topic);
    return topic;
  };
  for (const m of list) {
    // A question goes to the lead in a report, and stands until the lead's turn on it is over.
    for (const e of reportOf(m)?.events || []) {
      const t = e.event === "child_ask" && topics.findLast((one) => one.kind === "task" && e.invocation_id && one.prompt.delegation?.invocation_id === e.invocation_id);
      if (t) t.asked = m.id;
    }
    if (m.reply_to && (m.kind === "reply" || m.kind === "notice")) for (const t of topics) if (t.asked === m.reply_to) t.asked = null;
    if (m.kind === "approval" && m.approval?.status === "pending" && byKey.has(m.reply_to)) byKey.get(m.reply_to).asking = true;
    if (m.kind === "approval" || m.kind === "steer") continue;
    const room = m.thread?.kind === "room";
    if (room && m.round > 0) {
      const key = tpRoundKey(m);
      const t = byKey.get(key) || add(key, { kind: "round", conversation: m.conversation, round: m.round, prompt: null, replies: [], time: m.time });
      t.time = m.time;
      if (isBoss(m)) t.prompt ||= m.kind === "prompt" ? m : null;
      else t.replies.push(m);
    } else if (!room && m.kind === "prompt" && reportOf(m) && topics.some((t) => ofReport(t, m))) {
      // Members handing in to their lead is the same task of the supervisor's going on.
      byKey.set(m.id, topics.findLast((t) => ofReport(t, m)));
    } else if (!room && m.kind === "prompt") {
      add(m.id, { kind: "task", conversation: m.conversation, prompt: m, replies: [], time: m.time });
    } else if (m.reply_to && byKey.has(m.reply_to)) {
      const t = byKey.get(m.reply_to);
      t.replies.push(m);
      t.time = m.time;
    }
  }
  return topics;
}
function tpSummary(m) {
  if (m.kind === "notice") return tpFirst(m.detail || m.text);
  if (m.kind === "typing") {
    const lines = plain(m.text).split("\n").filter((l) => l.trim());
    const tool = Array.isArray(m.tools) && m.tools.length ? String(m.tools.at(-1)) : "";
    return lines.at(-1) || typingStatus(m) || tool;
  }
  return tpFirst(m.text);
}
function tpBadge(status) {
  return status ? h(`span.tp-badge.tone-${status[1]}`, {}, status[0]) : null;
}
const tpBad = (m) => m?.kind === "notice" && AN.pick(AN.MEMBER, m.status)[1] === "bad";
function tpDirectory(c, ctx) {
  const topics = tpTopics(c.messages);
  const items = [];
  for (const room of ctx.rooms.values()) {
    const last = topics.filter((t) => t.kind === "round" && t.conversation === room.id).at(-1);
    const failed = room.status === "failed" || last?.replies.some(tpBad);
    const review = room.status === "review" || last?.replies.some((m) => m.status === "review") || room.pending_review > 0;
    const running = room.status === "running";
    const said = last ? [...last.replies].reverse().find((m) => m.kind === "reply") : null;
    const live = running && last ? [...last.replies].reverse().find((m) => m.kind === "typing" && tpSummary(m)) : null;
    const total = last ? Math.max(last.replies.length, last.prompt?.recipients?.length || 0) : 0;
    items.push({
      id: `room:${room.id}`,
      ...tpWhen(last, last?.replies.some((m) => m.kind === "typing")),
      tag: AN.L("会议", "Meeting"),
      title: room.title,
      status: review ? [AN.L("待审核", "Review"), "review"] : failed ? [AN.L("有失败", "Failed"), "bad"] : running ? [AN.L("进行中", "Running"), "run"] : [AN.L("已结束", "Ended"), "idle"],
      faces: room.seats.map((s) => ctx.desks.get(s.desk)).filter(Boolean).slice(0, 4),
      meta: last ? AN.L(`第 ${last.round} 轮 · ${last.replies.filter((m) => m.kind === "reply").length}/${total} 已答`, `Round ${last.round} · ${last.replies.filter((m) => m.kind === "reply").length}/${total} replied`) : AN.L("还没开始", "Not started"),
      line: said ? tpFirst(said.text) : live ? tpSummary(live) : last?.prompt ? tpFirst(last.prompt.text) : "",
      scope: { kind: "room", id: room.id },
    });
  }
  const taskTopics = topics.filter((x) => x.kind === "task");
  const firstTaskByThread = new Map();
  const threadKeyOf = (t) => (t.conversation ? `${t.conversation}|${t.prompt.desk || ""}` : "");
  for (const t of taskTopics) {
    const key = threadKeyOf(t);
    if (key && !firstTaskByThread.has(key)) {
      firstTaskByThread.set(key, {
        id: t.prompt.id,
        title: t.prompt.task_title || gistOf(t.prompt, ctx),
      });
    }
  }
  const under = (one, inv) => {
    let up = one.prompt.delegation?.parent_invocation_id;
    for (let hops = 0; up && up !== inv && hops < 8; hops++) up = ctx.delegations?.get(up)?.parent_invocation_id;
    return Boolean(up) && up === inv;
  };
  // A turn the service woke the lead with, whether or not it can be read.
  const woken = (m) => {
    const began = ctx.delegations?.get(m.delegation?.invocation_id)?.message;
    return Boolean(reportOf(m)) || Boolean(AN.messageBody?.isUpdate(m.text)) || Boolean(began && began !== m.id);
  };
  const team = (t) => (t.prompt.delegation?.invocation_id ? taskTopics.filter((one) => one !== t && under(one, t.prompt.delegation.invocation_id)) : []);
  for (const t of taskTopics) {
    const last = t.replies.at(-1), members = team(t);
    const desk = ctx.desks.get(t.prompt.desk) || ctx.desks.get(last?.desk);
    const named = last?.speaker?.identity
      ? last.speaker
      : (t.prompt.to || t.prompt.recipients || []).find((target) => target.identity) || {};
    const live = (one) => one.replies.some((m) => m.kind === "typing"), running = live(t) || members.some(live);
    const bad = tpBad(last), ended = last?.kind === "notice" ? pick(AN.MEMBER, last.status) : [AN.L("已完成", "Done"), "done"];
    const lead = ctx.channels?.owner.get(t.prompt.id), role = desk?.role || named.identity?.role;
    const giver = lead ? AN.stripRolePrefix(channelName(ctx, lead), ["组长", "Lead"]) : isBoss(t.prompt) && !woken(t.prompt) ? AN.L("主管", "Supervisor") : "";
    const key = threadKeyOf(t);
    const first = key ? firstTaskByThread.get(key) : null;
    const resumed = (Number(t.prompt.turn_index) || 1) > 1 || (first && first.id !== t.prompt.id);
    // What the supervisor gives someone again is new work, and is called by its own first sentence. Anything else that goes
    // on, a lead sending work back or a wake-up by the service, keeps the title it began with.
    const anew = resumed && isBoss(t.prompt) && !woken(t.prompt) ? tpSentence(t.prompt.text) : "";
    const title = anew || (resumed && (t.prompt.task_title || first?.title)) || gistOf(t.prompt, ctx);
    items.push({
      id: t.prompt.id,
      ...tpWhen(t, running),
      tag: AN.L("任务", "Task"),
      title,
      status: bad ? ended : (t.asking || t.asked) && (!last || last.kind === "typing") ? [AN.L("待答复", "Needs answer"), "review"] : running ? [AN.L("进行中", "Running"), "run"] : last ? ended : [AN.L("等待中", "Pending"), "idle"],
      faces: desk ? [desk] : [],
      name: role ? AN.stripRolePrefix(role, members.length || ctx.channels?.leadKeys.has(t.prompt.desk) ? ["组长", "Lead"] : null) : "",
      from: !giver ? "" : resumed ? AN.L(`${giver} 再次派给`, `${giver} again to`) : AN.L(`${giver} 派给`, `${giver} to`),
      meta: [deskName(named), accountOf(named)].filter(Boolean).join(" · "),
      line: last ? tpSummary(last) : "",
      scope: ctx.channels ? tpScopeOf(t.prompt, ctx) : desk ? { kind: "desk", key: desk.key } : null,
    });
  }
  // A handoff belongs to no meeting or desk, so its note is read here, folded until asked for.
  const handoffs = c.messages.filter((x) => x.kind === "handoff");
  const pending = c.handoff === "pending";
  const explicitPending = handoffs.some((x) => x.status === "pending");
  const latestHandoff = handoffs.reduce((best, x) => (!best || AN.at(x.time) >= AN.at(best.time) ? x : best), null);
  const isPendingCard = (m) => pending && (m.status === "pending" || (!explicitPending && m === latestHandoff));
  if (pending && !handoffs.some(isPendingCard)) {
    handoffs.push({ id: `${c.group}:handoff:pending`, status: "pending", time: c.updated || "", text: "" });
  }
  for (const m of handoffs) {
    const awaiting = isPendingCard(m);
    items.push({
      id: m.id,
      ...tpWhen(m),
      tag: AN.L("交接", "Handoff"),
      title: m.speaker?.label || AN.L("工作区交接", "Workspace handoff"),
      faces: [],
      meta: "",
      line: m.text,
      next: awaiting,
      note: m.detail ? { id: m.id, text: m.detail } : null,
      scope: null,
    });
  }
  // The latest word is always on top.
  items.sort((x, y) => y.at - x.at || y.since - x.since);
  const omitted = c.omitted ? [h("div.sep", {}, AN.L(`更早的 ${c.omitted} 条没有列出`, `${c.omitted} earlier items omitted`))] : [];
  const was = tp.cards;
  tp.cards = new Map(items.map((item) => [item.id, tpCard(item, was.get(item.id), c, ctx)]));
  if (!items.length) return [...omitted, h("div.dr-empty", {}, AN.L("这里还没有消息。", "No messages yet."))];
  return [...[...tp.cards.values()].map((card) => card.el), ...omitted];
}
// When a card's last word was said. Whoever is still at it speaks now: those come first, the latest dispatched on top,
// so they do not change places with every word.
const tpWhen = (t, live) => ({ time: t?.time || "", at: live ? Number.MAX_VALUE : AN.at(t?.time) || 0, since: AN.at(t?.prompt?.time) || 0 });
function tpClock(time) {
  if (!time) return "";
  const today = new Date(AN.at(time)).toDateString() === new Date().toDateString();
  return today ? clock(time) : `${dayLabel(time)} ${clock(time)}`;
}
// A card stays the same node for as long as it says the same, so the list is drawn again under the reader's pointer.
function tpCard(item, old, c, ctx) {
  const time = tpClock(item.time);
  const key = JSON.stringify([document.documentElement.lang, c.group, item.tag, item.title, item.status, item.name, item.from, item.meta, item.line, time, item.scope, item.note,
    item.next && AN.chatName(c), ART.version(), item.faces.map((d) => (ctx.logo ? modelLogoKey(d) : deskChar(d)))]);
  if (old?.key === key) return Object.assign(old, { at: item.at });
  const card = h(
    item.scope ? "button.tp-card" : "div.tp-card",
    item.scope ? { type: "button" } : {},
    h("span.tp-card-top", {}, h("span.tp-tag", {}, item.tag), h("b", {}, item.title), tpBadge(item.status)),
    h("span.tp-card-meta", {}, h("span.tp-faces", {}, item.faces.map((d) => ctx.logo?.(d) || ART.head(deskChar(d)))), item.from ? h("span.tp-card-from", {}, item.from) : null, item.name ? h("span.tp-card-name", {}, item.name) : null, h("span.tp-card-who", { title: item.meta }, item.meta), h("time", {}, time)),
    item.line ? h("span.tp-card-line", {}, item.line) : null,
    item.next ? handoffNext(c) : null,
    item.note ? handoffNote(item.note) : null,
  );
  if (item.scope) card.onclick = () => openScope(item.scope, card);
  if (item.scope?.kind === "room") card.addEventListener?.("contextmenu", (e) => Actions.roomMenu(item.scope.id, e));
  return { key, at: item.at, el: card };
}
function handoffNext(c) {
  const name = AN.chatName(c);
  const cmd = AN.L(`接手 AgentNave 工作区「${name}」（${c.group}）`, `Take over AgentNave workspace "${name}" (${c.group})`);
  const button = (label, run) => {
    const node = h("button.tp-btn", { type: "button" }, label);
    node.addEventListener("click", () => run(c.group));
    return node;
  };
  return h(
    "div.tp-handoff-next",
    {},
    h("span.tp-handoff-hint", {}, AN.L("到任意主管的聊天里说：", "In a chat with any supervisor, say:")),
    h("code.tp-handoff-cmd", {}, cmd),
    h("div.tp-handoff-actions", {}, AN.copyButton(cmd, "tp-btn"),
      button(AN.L("标为已接手", "Mark as taken over"), Actions.markTakenOver),
      button(AN.L("取消交接", "Cancel handoff"), Actions.cancelHandoff)),
  );
}
// The fold survives the list being drawn again.
function handoffNote(note) {
  const box = h("details.tp-card-note", { open: state.expanded.has(note.id) },
    h("summary", {}, AN.L("交接说明", "Handoff notes")), h("span.tp-card-line.whole", {}, note.text));
  box.ontoggle = () => (box.open ? state.expanded.add(note.id) : state.expanded.delete(note.id));
  return box;
}
// Everything that goes on in the workspace, the latest first. It opens at its top; new words come in above without moving
// what the reader has scrolled to.
function renderDirectory(c, ctx) {
  const scope = scopeKeyOf(c.group, { kind: "all" }), opened = state.scopeKey !== scope;
  state.scopeKey = scope;
  // The stream's nodes are not on screen; picking a card builds them afresh.
  state.nodes.clear();
  const head = `dir|${c.host}|${c.label}`;
  if (el.drIco.dataset.key !== head) {
    el.drIco.dataset.key = head;
    el.drIco.replaceChildren(hostTile(c.app || c.host, c.label));
  }
  setText(el.drTitle, AN.L("全部消息", "All messages"));
  setText(el.drSub, AN.groupLabel ? AN.groupLabel(c) : c.label);
  for (const node of [el.drTitle, el.drSub]) setAttr(node, "title", null);
  el.drAll.hidden = true;
  el.drBack.hidden = true;
  el.jump.hidden = true;
  setAttr(el.drawer, "aria-label", AN.L("全部消息", "All messages"));
  const key = JSON.stringify([
    document.documentElement.lang, c.group, c.handoff, AN.chatName(c),
    Array.isArray(c.conversations) ? c.conversations.length : Boolean(c.conversations),
    !!ctx.logo, ART.version(), new Date().toDateString(),
    c.messages.map((m) => [m.id, m.status, m.kind === "typing" ? m.text : (m.text || "").length, m.detail, m.doing, m.kind === "typing" ? m.tools?.at(-1) : null, m.speaker?.identity, m.speaker?.effort, m.speaker?.account, m.to?.[0]?.account, m.approval?.status]),
    [...ctx.rooms.values()].map((r) => [r.id, r.title, r.status, r.pending_review]),
    [...ctx.desks.values()].map((d) => [d.key, d.role, deskName(d)]),
    c.omitted,
  ]);
  if (opened || tp.key !== key || !el.inner.querySelector(".tp-card, .dr-empty")) {
    tp.key = key;
    const held = !opened && el.tl.scrollTop > 0 ? tpHold() : null;
    const nodes = tpDirectory(c, ctx);
    AN.reconcile(el.inner, nodes);
    held?.();
  }
  if (opened) el.tl.scrollTop = 0;
}
// Keeps what the reader looks at where it is: the first card mostly in view that has nothing new to say. One that has
// goes up, maybe to right below a card of which only the foot still shows.
function tpHold() {
  const top = el.tl.getBoundingClientRect().top;
  const seen = [...tp.cards].map(([id, { at, el }]) => ({ id, at, box: el.getBoundingClientRect() })).filter(({ box }) => box.bottom > top);
  return () => {
    const still = seen.filter(({ id, at }) => tp.cards.get(id)?.at === at), same = still.find(({ box }) => (box.top + box.bottom) / 2 >= top) || still[0];
    const by = same ? tp.cards.get(same.id).el.getBoundingClientRect().top - same.box.top : 0;
    if (by) el.tl.scrollTop += by;
  };
}

// ---------------------------------------------------------------- isolated directories
// Built when drawn: this file loads before the language helper.
const isolatedStatus = (status) =>
  ({
    using: [L("使用中", "In use"), "tone-run"],
    unfinished: [L("需要处理", "Needs attention"), "tone-review"],
    collapsed: [L("已收起", "Collapsed"), "tone-idle"],
  })[status] || [L("任务已结束", "Task ended"), "tone-idle"];
function isolatedCard(d, ctx) {
  const gitExtra = typeof ChatGit !== "undefined" ? ChatGit.isolatedNodes?.(d, ctx) : null;
  const inUse = d.status === "using";
  const [word, tone] = isolatedStatus(d.status);
  const desk = d.task && ctx.desks.get(d.task.desk);
  const who = [desk && deskName(desk), d.task?.text].filter(Boolean).join(" · ");
  const workspace = ctx.c?.group || state?.chat?.group || "";
  const cleanupKept = typeof ChatIsolatedCleanup !== "undefined" ? ChatIsolatedCleanup.keptReason(d.id) : "";
  const del = h(
    "button.iso-del",
    {
      type: "button",
      disabled: inUse,
      title: inUse
        ? L("任务正在使用这个隔离目录，暂时不能删除", "In use by a task; cannot delete right now")
        : L("检查并确认后删除这个隔离目录和受管分支", "Inspect and confirm deleting this isolated directory and managed branch"),
      "aria-label": inUse
        ? L("隔离目录使用中，不能删除", "Isolated directory in use; cannot delete")
        : L(`删除隔离目录 ${d.branch || d.path}`, `Delete isolated directory ${d.branch || d.path}`),
    },
    L("删除", "Delete"),
  );
  if (!inUse) del.addEventListener("click", () => Actions.deleteIsolated(workspace, d, del));
  const extraNodes = gitExtra?.nodes || [];
  const hasUserNode = extraNodes.some((n) => n?.className === "iso-user");
  const whoText = who ? L(`建立者：${who}`, `Created by: ${who}`) : "";
  return h(
    "div.iso-card",
    {},
    h(
      "div.iso-top",
      {},
      h("b.iso-branch", { title: d.branch || d.path }, d.branch || d.path),
      h("span.iso-top-end", {}, h(`span.pill.${tone}`, {}, word), del),
    ),
    ...extraNodes,
    !hasUserNode && whoText ? h("div.iso-line", { title: whoText }, whoText) : null,
    d.created && Number.isFinite(AN.at(d.created)) ? h("div.iso-line", {}, L(`建立于 ${relTime(d.created)}`, `Created ${relTime(d.created)}`)) : null,
    cleanupKept ? h("div.iso-line", {}, L(`未清理：${cleanupKept}`, `Kept: ${cleanupKept}`)) : null,
    d.attention ? h("div.iso-line.iso-warn", {}, L(`上次清理未完成：${d.attention}`, `Last cleanup incomplete: ${d.attention}`)) : null,
    h("div.iso-path", { title: d.path }, d.path),
  );
}
function renderIsolatedDrawer(c, ctx) {
  state.scopeKey = "";
  state.nodes.clear();
  const dirs = c.isolated || [];
  const icoKey = `isolated|${document.documentElement.lang}`;
  if (el.drIco.dataset.key !== icoKey) {
    el.drIco.dataset.key = icoKey;
    el.drIco.replaceChildren(h("span", {}, L("隔", "I")));
  }
  setText(el.drTitle, L("隔离目录", "Isolated directories"));
  setText(el.drSub, shownName(c));
  setAttr(el.drSub, "title", null);
  el.drAll.hidden = false;
  el.drBack.hidden = true;
  el.jump.hidden = true;
  setAttr(el.drawer, "aria-label", L("隔离目录", "Isolated directories"));
  const gitVer = typeof ChatGit !== "undefined" ? (ChatGit.version?.() || 0) : 0;
  const cleanup = typeof ChatIsolatedCleanup !== "undefined" ? ChatIsolatedCleanup : null;
  cleanup?.ensureLoaded();
  const key = JSON.stringify(["isolated", document.documentElement.lang, c.group, dirs, [...ctx.desks.values()].map((d) => [d.key, deskName(d)]), gitVer, cleanup?.version() || 0, Math.floor(Date.now() / 30000)]);
  if (tp.key === key && el.inner.querySelector(".iso-clean")) return;
  tp.key = key;
  el.inner.replaceChildren(...(cleanup ? [cleanup.panel(c.group)] : []), ...dirs.map((d) => isolatedCard(d, ctx)));
}
