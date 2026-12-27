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
// Takes the reader to what a member waits for, else to their latest words; a lead's list just opens at its end.
function locateMember(key, jump = false) {
  // In the chat's order: a member's typing bubble is an old node with their newest words.
  const messages = state.chat.messages.filter(m => m.desk === key && state.nodes.has(m.id)).map(m => state.nodes.get(m.id));
  const target = messages.find(rec => rec.message.approval?.status === "pending") || (key === state.drawer.lead ? null : messages.at(-1));
  if (target) flash(target.el, jump);
}
function channelName(ctx, lead) {
  const desk = ctx.desks.get(lead);
  return desk?.role || (desk && deskName(desk)) || lead;
}
function channelTitle(ctx, d) {
  const key = d.key || d.lead, title = channelName(ctx, key);
  if (!ChatSwarm.isLead(ctx, d)) return title;
  const short = AN.stripRolePrefix ? AN.stripRolePrefix(title, ["组长", "Lead"]) : title;
  return L(`${short} · 小组群`, `${short} · Team`);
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
  const about = isLead ? team ? L(`与主管、${team} 位组员`, `With the supervisor and ${team} members`) : L("与主管 · 还没派组员", "With the supervisor · no members yet")
    : d.lead ? L(`与组长「${leadShort}」`, `With their lead, ${leadShort}`) : L("与主管", "With the supervisor");
  const fullAbout = !isLead && d.lead ? L(`与组长「${leadFull}」`, `With their lead, ${leadFull}`) : about;
  const title = channelTitle(ctx, d);
  const fullTitle = isLead ? L(`${fullName} · 小组群`, `${fullName} · Team`) : fullName;
  const sub = [who && deskName(who), accountOf(who), about].filter(Boolean).join(" · ");
  const fullSub = [who && deskName(who), accountOf(who), fullAbout].filter(Boolean).join(" · ");
  return {
    key: `channel|${!!ctx.logo}|${key}|${ctx.logo ? modelLogoKey(icon) : who ? deskChar(who) : ctx.c.host}`,
    ico: () => ctx.logo?.(icon)
      || (who ? ART.head(deskChar(who)) : hostTile(ctx.c.app || ctx.c.host, ctx.c.label)),
    title, fullTitle, sub, fullSub,
  };
}

// ---------------------------------------------------------------- a lead's list
// It is between the supervisor and the lead. What the lead and the members say to each other hangs indented under the task
// of the supervisor's it was for, a row for each member, which opens on all that passed between the two.
//
// Members hand in by a turn of the lead's own (reportOf): what they wrote is there already as their own words, so only what is
// said nowhere else is kept from it. The plan: `entries` in the order they are read, each { m } or { topic }; `asides`, what a
// report adds to an answer listed; `stand`, which message to go to for a report that is drawn nowhere itself.
function teamPlan(shown, ctx) {
  const { owner, byId } = ctx.channels, topics = [], entries = [], asides = new Map(), stand = new Map();
  const callOf = (m) => m.delegation || byId.get(m.reply_to)?.delegation || ctx.delegations.get(m.approval?.invocation_id) || null;
  // A lead who is only told to go on has a turn without a record of its own: what then comes is for the task last given.
  const known = (inv) => topics.findLast((t) => t.inv === inv), earlier = (inv) => ctx.delegations.get(inv)?.message;
  const topicAt = (inv) => (inv && (known(inv) || ((earlier(inv) || topics.at(-1)?.inv) && open(null, inv)))) || topics.at(-1) || open(null);
  function open(m, inv = m && callOf(m)?.invocation_id) { // null: its task is further back than the list goes, and so comes first
    const topic = { id: m?.id || `earlier:${inv || `${ctx.c.group}|${state.drawer?.lead}`}`, task: m, inv, members: new Map(), conflicts: new Set(), waiting: [], rest: [] };
    if (m) {
      topics.push(topic);
      entries.push({ m }, { topic });
    } else {
      const at = topics.filter((t) => !t.task).length;
      topics.splice(at, 0, topic);
      entries.splice(at, 0, { topic });
    }
    return topic;
  }
  const memberOf = (topic, key, name) => {
    key = ctx.aliases?.get(key) || key;
    if (!topic.members.has(key)) topic.members.set(key, { key, name, messages: [] });
    return topic.members.get(key);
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
    if (owner.get(m.id)) memberOf(topicAt(parentOf(m)), m.desk).messages.push(m);
    else if (report) {
      const topic = topicAt(inv), said = report.guidance.filter((text) => !shown.some((one) => one.kind === "steer" && callOf(one)?.invocation_id === inv && one.text?.trim() === text.trim()));
      report.events.forEach((e, i) => {
        const id = handIn(topic, m, e, `${m.id}#${i}`, !answered.has(m.id));
        if (!stand.has(m.id)) stand.set(m.id, id);
      });
      report.conflicts.forEach((path) => topic.conflicts.add(path));
      if (!report.partial) topic.waiting = report.waiting;
      if (report.rest) topic.rest.push(report.rest);
      if (said.length) entries.push({ m: { ...m, text: said.join("\n\n"), guidance: true, truncated: false, body_locator: null } });
      else if (!report.events.length) stand.set(m.id, topic.id);
    } else if (m.kind === "prompt" && !(inv && (known(inv) || (earlier(inv) && earlier(inv) !== m.id)))) open(m);
    else entries.push({ m }); // also a turn that wakes the lead for a task given before, when what it says cannot be read
  }
  function handIn(topic, m, e, id, fresh) {
    const mine = (one) => callOf(one)?.invocation_id === e.invocation_id;
    const desk = [...topic.members.values()].find((one) => one.messages.some(mine))?.key || ctx.delegations.get(e.invocation_id)?.desk;
    const who = memberOf(topic, desk || `call:${e.invocation_id}`, e.title), there = who.messages.filter(mine);
    const add = (more) => {
      const from = there.at(-1), d = ctx.desks.get(who.key);
      who.messages.push({ id, relayed: true, kind: "reply", conversation: from?.conversation || m.conversation, desk: who.key, thread: { kind: "desk", key: who.key }, time: m.time, visibility: "private", to: [],
        speaker: from && !isSender(from) ? from.speaker : { role: "member", provider: d?.provider, model: d?.model, identity: d?.identity, effort: d?.effort, account: d?.account, ...(!d && { identity: { role: e.title || L("组员", "Member"), model_source: "unknown" } }) },
        delegation: { invocation_id: e.invocation_id }, ...more });
      return id;
    };
    // Until the lead's turn on it is over the question stands; then it is something the member once said.
    const ask = (approval) => add(fresh ? { kind: "approval", text: "", approval: { ...approval, status: "pending", invocation_id: e.invocation_id } } : { asked: true, text: reportText(e) });
    if (e.event === "child_prompt") return there.find((one) => one.kind === "approval" && (!one.approval?.prompt_id || !e.prompt_id || one.approval.prompt_id === e.prompt_id))?.id || ask({ kind: e.kind, tool_name: e.tool_name, tool_input: e.tool_input, questions: e.questions });
    if (e.event === "child_ask") return ask({ kind: "question", questions: [e.question, e.context].filter(Boolean).map((question) => ({ question: typeof question === "string" ? question : JSON.stringify(question) })) });
    if (e.event === "child_blocked") return add({ kind: "notice", status: "blocked", text: AN.MEMBER.blocked[0], detail: reportText(e) });
    const results = there.filter((one) => one.kind === "reply" || one.kind === "notice").filter((one) => !one.relayed);
    if (!results.length) return add(["succeeded", "review"].includes(e.status) ? { status: e.status, text: reportText(e) || L("没有正文。", "No text.") } : { kind: "notice", status: e.status, text: pick(AN.MEMBER, e.status)[0], detail: reportText(e) });
    const more = reportParts(e).filter((part) => !results.some((one) => tells(one, part)));
    const last = results.at(-1).id;
    if (more.length) asides.set(last, [asides.get(last), ...more].filter(Boolean).join("\n\n"));
    return last;
  }
  return { entries: entries.filter(({ topic }) => !topic || topic.members.size || topic.conflicts.size || topic.rest.length), asides, stand };
}
// A long report is listed cut short, and what it alone says stands at its end: the rest is fetched, and until it is here
// what there is of it is used. null: it stays a message of its own, which opens in full by hand.
function wholeReport(m) {
  const part = reportOf(m);
  if (!part || m.truncated !== true) return part;
  const cache = (state.reports ||= new Map()), url = AN.messageBody.path(m);
  if (!url) return null;
  if (!cache.has(m.id)) {
    cache.set(m.id, { ...part, partial: true });
    AN.messageBody.fetchText(url).then((text) => AN.messageBody.report(text), () => null).then((report) => {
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
// The record on screen for a message; what a report said is read in its members' own words.
const nodeOf = (id) => state.nodes.get(id) || state.nodes.get(state.stand?.get(id));
const isAsking = (m) => m.approval?.status === "pending";
// Where a member stands, by the last that was said.
function memberState({ messages }, ctx) {
  const last = messages.findLast((m) => m.kind !== "steer" && m.kind !== "approval" && !m.asked);
  const over = last && (last.kind === "reply" || last.kind === "notice");
  if (!over && messages.some(isAsking)) return { word: L("待答复", "Needs answer"), tone: "review", active: true, asks: true };
  const status = !last ? ctx.delegations.get(messages.at(-1)?.delegation?.invocation_id)?.status || "unknown" : last.kind === "typing" ? "running" : over ? last.status || "succeeded" : ctx.delegations.get(last.delegation?.invocation_id)?.status || "pending";
  const [word, tone] = pick(AN.MEMBER, status);
  return { word, tone, active: ["running", "pending"].includes(status), failed: last?.kind === "notice" ? humanNoticeDetail(last.detail) : "" };
}
// What the reader opened or closed stays so. Left alone, someone at work or waiting shows the last of it, and whoever is through a row.
const teamChoice = (topic, key, ctx) => [key, ...(ctx.desks.get(key)?.aliases || [])].map((k) => state.teamOpen?.get(`${topic.id}|${k}`)).find((v) => v !== undefined);
function setTeamOpen(one, open) {
  (state.teamOpen ||= new Map()).set(`${one.topic.id}|${one.key}`, open);
  showMember(one);
}
function showMember(one) {
  const choice = teamChoice(one.topic, one.key, state.ctx), mode = choice === true ? "open" : choice === false || !one.active ? "shut" : "peek";
  const opens = one.mode !== mode && mode !== "shut";
  one.mode = mode;
  setAttr(one.el, "data-mode", mode);
  setAttr(one.row, "aria-expanded", mode === "open" ? "true" : "false");
  setHidden(one.body, mode === "shut");
  if (opens) applyFolds(one.records || []);
}
function createMember(topic, key) {
  const one = { topic, key, face: h("span.tm-face"), rank: h("span.tm-rank"), name: h("b.tm-name"), model: h("span.tm-model"), times: h("span.tm-times"), word: h("span.tp-badge"), line: h("span.tm-line"), why: h("span.tm-why"), body: h("div.tm-body") };
  one.row = h("button.tm-row", { type: "button" }, h("span.tm-ava", {}, one.face, one.rank), h("span.tm-who", {}, one.name, one.model), h("span.tm-end", {}, one.times, one.word), one.line, one.why);
  one.el = h("div.tm-one", {}, one.row, one.body);
  one.row.addEventListener("click", () => { setTeamOpen(one, one.mode !== "open"); one.block.head(); });
  one.el.reveal = () => { if (one.mode !== "open") { setTeamOpen(one, true); one.block.head(); } };
  return one;
}
function createTeam() {
  const rec = { sep: true, ones: new Map(), title: h("span.tm-title"), all: h("button.tm-all", { type: "button" }), list: h("div.tm-list"), notes: h("div.tm-notes") };
  rec.el = h("section.tm", {}, h("div.tm-head", {}, rec.title, rec.all), rec.list, rec.notes);
  const allOpen = () => [...rec.ones.values()].every((one) => one.mode === "open");
  rec.head = () => setText(rec.all, allOpen() ? L("全部收起", "Close all") : L("全部展开", "Open all"));
  rec.all.addEventListener("click", () => {
    const open = !allOpen();
    for (const one of rec.ones.values()) setTeamOpen(one, open);
    rec.head();
  });
  return rec;
}
// `stream` draws a run of messages and returns their records (chat.js).
function updateTeam(rec, topic, ctx, stream) {
  const was = rec.ones;
  rec.ones = new Map();
  let waiting = 0;
  for (const member of topic.members.values()) {
    const { key, messages } = member, desk = ctx.desks.get(key), one = was.get(key) || createMember(topic, key);
    rec.ones.set(key, one);
    Object.assign(one, { topic, block: rec });
    const tasks = messages.filter((m) => m.kind === "prompt"), now = memberState(member, ctx), who = messages.findLast((m) => !isSender(m)) || messages.at(-1);
    const speaker = who && !isSender(who) ? who.speaker : targetWho(targets(messages[0] || {}, ctx)[0] || {}), role = desk?.role || speaker?.identity?.role;
    const model = desk || speaker?.identity ? deskName(speaker?.identity ? speaker : desk) : "";
    one.active = now.active;
    if (now.active) waiting++;
    const faceKey = `${!!ctx.logo}|${desk ? deskChar(desk) : speaker?.provider}|${ART.version()}`;
    if (one.faceKey !== faceKey) {
      one.faceKey = faceKey;
      one.face.replaceChildren(ctx.logo?.(desk || speaker || {}) || ART.head(desk ? deskChar(desk) : ART.character(speaker?.provider, speaker?.model), "idle"));
    }
    setText(one.name, role || model || member.name || L("组员", "Member"));
    setText(one.model, role ? model : "");
    setText(one.times, tasks.length > 1 ? L(`来回 ${tasks.length} 轮`, `${tasks.length} rounds`) : "");
    setText(one.word, now.word);
    setClass(one.word, `tp-badge tone-${now.tone}`);
    setText(one.line, tasks.length ? tpFirst(tasks[0].text) : member.name || "");
    setText(one.rank, messageRank(who && !isSender(who) ? who : { desk: key, speaker: { role: "member" }, delegation: who?.delegation }, ctx));
    setAttr(one.el, "data-asks", now.asks ? "" : null);
    setText(one.why, now.failed ? tpFirst(now.failed) : "");
    setAttr(one.row, "title", [role, model, accountOf(speaker || {})].filter(Boolean).join(" · ") || null);
    one.records = stream(messages);
    for (const { el, message } of one.records) setAttr(el, "data-live", message && (message.kind === "typing" || isAsking(message)) ? "" : null);
    reconcile(one.body, one.records.map((r) => r.el));
    showMember(one);
  }
  reconcile(rec.list, [...rec.ones.values()].map((one) => one.el));
  // Whom the last report still waited for, and who has no message in the list to tell how it went.
  const listed = new Set([...topic.members.values()].flatMap((one) => one.messages.map((m) => m.delegation?.invocation_id)));
  waiting += topic.waiting.filter((inv) => !listed.has(inv) && ["running", "pending", undefined].includes(ctx.delegations.get(inv)?.status)).length;
  setText(rec.title, (topic.task ? "" : L("更早的交代 · ", "An earlier task · ")) + L(`组长与 ${topic.members.size} 位组员`, `Lead and ${topic.members.size} members`) + (waiting ? L(` · 还有 ${waiting} 位没有回报`, ` · ${waiting} more to report`) : ""));
  setHidden(rec.all, !topic.members.size);
  rec.head();
  const notes = [topic.conflicts.size && L("多人改了同一文件：", "Changed by several members: ") + [...topic.conflicts].join(L("、", ", ")), ...topic.rest].filter(Boolean);
  if (rec.notesKey !== notes.join("\n")) {
    rec.notesKey = notes.join("\n");
    rec.notes.replaceChildren(...notes.map((text) => h("p", {}, text)));
  }
  setHidden(rec.notes, !notes.length);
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
      title: m.speaker?.label || AN.L("agent 交接", "Agent handoff"),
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
  setText(el.drSub, c.label);
  for (const node of [el.drTitle, el.drSub]) setAttr(node, "title", null);
  el.drAll.hidden = true;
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
  if (el.drIco.dataset.key !== "isolated") {
    el.drIco.dataset.key = "isolated";
    el.drIco.replaceChildren(h("span", {}, L("隔", "I")));
  }
  setText(el.drTitle, L("隔离目录", "Isolated directories"));
  setText(el.drSub, shownName(c));
  setAttr(el.drSub, "title", null);
  el.drAll.hidden = false;
  el.jump.hidden = true;
  setAttr(el.drawer, "aria-label", L("隔离目录", "Isolated directories"));
  const gitVer = typeof ChatGit !== "undefined" ? (ChatGit.version?.() || 0) : 0;
  const cleanup = typeof ChatIsolatedCleanup !== "undefined" ? ChatIsolatedCleanup : null;
  cleanup?.ensureLoaded();
  const key = JSON.stringify(["isolated", c.group, dirs, [...ctx.desks.values()].map((d) => [d.key, deskName(d)]), gitVer, cleanup?.version() || 0, Math.floor(Date.now() / 30000)]);
  if (tp.key === key && el.inner.querySelector(".iso-clean")) return;
  tp.key = key;
  el.inner.replaceChildren(...(cleanup ? [cleanup.panel(c.group)] : []), ...dirs.map((d) => isolatedCard(d, ctx)));
}
