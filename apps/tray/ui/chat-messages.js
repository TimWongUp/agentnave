"use strict";
function renderInlineLink(label, rawUrl) {
  const url = String(rawUrl || "").trim();
  let node;
  if (/^https?:\/\//i.test(url)) {
    node = h("a", { href: url, target: "_blank", rel: "noopener noreferrer" });
  } else if (/^file:\/\//i.test(url)) {
    node = h("span.md-file", { title: url });
  } else {
    node = h("span");
  }
  return inline(node, label, false);
}
function inline(parent, text, allowLinks = true) {
  let last = 0;
  const pattern = allowLinks
    ? /`[^`\n]+`|\[([^\]\n]+)\]\(((?:[^\s()]|\([^\s()]*\))+)\)|\*\*[^*\n]+\*\*/g
    : /`[^`\n]+`|\*\*[^*\n]+\*\*/g;
  for (const m of text.matchAll(pattern)) {
    if (m.index > last) parent.append(text.slice(last, m.index));
    if (m[0][0] === "`") {
      parent.append(h("code", {}, m[0].slice(1, -1)));
    } else if (allowLinks && m[0][0] === "[") {
      parent.append(renderInlineLink(m[1], m[2]));
    } else {
      parent.append(h("strong", {}, m[0].slice(2, -2)));
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) parent.append(text.slice(last));
  return parent;
}
// A table row's cells. A bar the text itself needs is written \|.
const tableCells = (line) => line.replaceAll("\\|", "\0").trim().replace(/^\||\|$/g, "").split("|").map((cell) => cell.replaceAll("\0", "|").trim());
// The table that starts at lines[at], as [node, the line after it]; nothing if none does.
function markdownTable(lines, at) {
  if (!lines[at].includes("|") || !AN.TABLE_RULE.test(lines[at + 1] || "")) return null;
  const head = tableCells(lines[at]), rule = tableCells(lines[at + 1]);
  if (head.length !== rule.length) return null;
  const sides = rule.map((cell) => (cell.endsWith(":") ? (cell.startsWith(":") ? "center" : "right") : null));
  // A word or two stays on one line; the long cells give way instead.
  const row = (tag, cells) => h("tr", {}, sides.map((side, i) => inline(h(tag, { "data-side": side, "data-short": (cells[i] || "").length <= 10 ? "" : null }), cells[i] || "")));
  let next = at + 2;
  const body = [];
  for (; next < lines.length && lines[next].includes("|") && !/^\s*```/.test(lines[next]); next++) body.push(row("td", tableCells(lines[next])));
  return [h("div.md-table", {}, h("table", {}, h("thead", {}, row("th", head)), h("tbody", {}, body))), next];
}
function renderMarkdown(root, text) {
  const raw = String(text || "").trim();
  const candidate = raw.replace(/^```(?:json)?\s*\n([\s\S]*?)\n```$/i, "$1");
  if (/^[\[{]/.test(candidate)) {
    try {
      JSON.parse(candidate);
      root.replaceChildren(h("pre", {}, h("code", {}, candidate)));
      return;
    } catch {
      /* Incomplete JSON remains ordinary message content. */
    }
  }
  const lines = String(text || "")
    .replace(/\r/g, "")
    .split("\n");
  const out = [];
  let para = [],
    list = null;
  const flush = () => {
    if (para.length) out.push(inline(h("p"), para.join("\n")));
    para = [];
    list = null;
  };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const table = markdownTable(lines, i);
    let m;
    if (table) {
      flush();
      out.push(table[0]);
      i = table[1] - 1;
    } else if (/^\s*```/.test(line)) {
      flush();
      const code = [];
      while (++i < lines.length && !/^\s*```/.test(lines[i]))
        code.push(lines[i]);
      out.push(h("pre", {}, h("code", {}, code.join("\n"))));
    } else if ((m = /^\s{0,3}#{1,6}\s+(.*)$/.exec(line))) {
      flush();
      out.push(inline(h("p.md-h"), m[1]));
    } else if ((m = /^\s*([-*]|\d+\.)\s+(.*)$/.exec(line))) {
      const ordered = /\d/.test(m[1]);
      if (!list || list.ordered !== ordered) {
        flush();
        list = { ordered, node: h(ordered ? "ol" : "ul") };
        out.push(list.node);
      }
      list.node.append(inline(h("li"), m[2]));
    } else if (!line.trim()) flush();
    else {
      if (list) list = null;
      para.push(line);
    }
  }
  flush();
  root.replaceChildren(...out);
}

// ---------------------------------------------------------------- reading a message
// ctx = lookup tables of the payload being rendered (see contextOf).
const isBoss = (m) => m.speaker?.role === "manager";
const isUser = (m) => m.speaker?.role === "user";
// A task a bot dispatched (ADR-0144 §8) speaks as that bot.
const isDelegator = (m) => m.speaker?.role === "delegator";
const isSender = (m) => isBoss(m) || isUser(m) || isDelegator(m);
// Members handing in to their lead comes as a turn of the lead's; the supervisor said none of it (message-body.js).
const reports = new WeakMap();
function reportOf(m) {
  if (m?.kind !== "prompt" || !isBoss(m)) return null;
  if (!reports.has(m)) reports.set(m, AN.messageBody?.report?.(m.text, m.truncated === true) || null);
  return reports.get(m);
}
const isReport = (m) => Boolean(reportOf(m)?.events.length);
// Who hands in: the name on their desk, else what the report calls their task.
function reporter(e, ctx) {
  const key = ctx?.delegations?.get(e.invocation_id)?.desk, desk = key && ctx.desks.get(key), title = e.title || "";
  if (desk?.role) return { desk, name: desk.role, note: deskName(desk) };
  return desk ? { desk, name: deskName(desk), note: title } : { name: title || L("组员", "Member"), note: "" };
}
function reporterNames(m, ctx) {
  const names = [...new Set(reportOf(m).events.map((e) => reporter(e, ctx).name))];
  return names.slice(0, 3).join(L("、", ", ")) + (names.length > 3 ? L(` 等 ${names.length} 人`, ` and ${names.length - 3} more`) : "");
}
// What a message says, in a line.
function gistOf(m, ctx) {
  const report = reportOf(m);
  if (!report) return tpFirst(m.text);
  return report.events.length ? `${reporterNames(m, ctx)}${L("：", ": ")}${tpFirst(reportText(report.events[0]))}` : tpFirst(report.guidance[0]);
}
const cutNote = (cut) => (cut ? L(`内容不完整：仅显示前 ${cut.shown_chars} 字，原文共 ${cut.total_chars} 字。`, `Incomplete: first ${cut.shown_chars} of ${cut.total_chars} characters.`) : "");
function reportText(e) {
  const words = (v) => (v == null || v === "" ? "" : typeof v === "string" ? v : JSON.stringify(v, null, 2));
  const list = (v) => (Array.isArray(v) ? v : v ? [v] : []);
  if (e.event === "child_ask") return [words(e.question), words(e.context)].filter(Boolean).join("\n\n");
  if (e.event === "child_blocked") return words(e.code);
  if (e.event === "child_prompt")
    return e.kind === "question"
      ? list(e.questions).map((q) => [q?.question || q?.header || words(q), ...list(q?.options).map((o) => `- ${o?.label || words(o)}`)].join("\n")).join("\n\n")
      : [L(`请求使用 ${e.tool_name || "工具"}`, `Asks to use ${e.tool_name || "a tool"}`), words(e.tool_input), cutNote(e.tool_input_truncated)].filter(Boolean).join("\n\n");
  return reportParts(e).join("\n\n");
}
function reportParts(e) {
  const words = (v) => (v == null || v === "" ? "" : typeof v === "string" ? v : JSON.stringify(v, null, 2));
  return [words(e.output), words(e.error), ...[e.warnings || []].flat().map(words), e.capture_incomplete && L("输出可能不完整。", "The output may be incomplete.")].filter(Boolean);
}
function renderReport(root, report, ctx) {
  const part = (head, text) => {
    const body = h("div.md");
    renderMarkdown(body, text);
    return h("section.report", {}, h("div.report-h", {}, head), body);
  };
  root.replaceChildren(...[
    ...report.events.map((e) => {
      const { name, note } = reporter(e, ctx);
      const [word, tone] = e.event === "child_result" ? pick(AN.MEMBER, e.status) : e.event === "child_blocked" ? AN.MEMBER.blocked : [L("待答复", "Needs answer"), "review"];
      return part([h("b", {}, name), note && h("span", {}, note), h(`span.tp-badge.tone-${tone}`, {}, word)], reportText(e) || L("没有正文。", "No text."));
    }),
    ...report.guidance.map((text) => part([h("b", {}, L("主管指导", "Supervisor’s guidance"))], text)),
    report.conflicts.length && h("p.report-note", {}, L("多人改了同一文件：", "Changed by several members: ") + report.conflicts.join(L("、", ", "))),
    report.pending && h("p.report-note", {}, L(`还有 ${report.pending} 位组员没有回报`, `${report.pending} more to report`)),
    report.rest && h("p", {}, report.rest),
  ].filter(Boolean));
}
function speakerDesk(m, ctx) {
  return m.desk && ctx.desks.get(m.desk);
}
// Everyone goes by one name all the way through, the one on their desk in the office; what they ran on comes second.
const calledName = (desk, who) => desk?.role || who?.identity?.role || (desk ? deskName(desk) : AN.deskName(who || {}));
function speakerName(m, ctx) {
  const s = m.speaker || {};
  if (s.role === "system") return AN.i18nCodes?.stageSpeakerLabel?.(s) || L("系统", "System");
  if (isUser(m)) return L("用户", "User");
  if (isReport(m)) return L("组员回报", "Member report");
  if (isBoss(m)) return L("主管", "Supervisor");
  if (isDelegator(m)) {
    const desk = s.desk && ctx?.desks?.get(s.desk);
    // A specialist with no role of its own goes by the name it was made under.
    const made = ctx?.delegations?.get(m.delegation?.parent_invocation_id)?.kind === "bot" && s.label;
    return desk ? desk.role || made || calledName(desk) : s.label || AN.deskName(s);
  }
  // A message signs with the name it was said under, not what its desk goes by now.
  return AN.deskName(s);
}
// The role leads the name; the account it ran on follows, or its CLI where that says nothing.
function speakerRole(m) {
  return isSender(m) ? "" : m.speaker?.identity?.role || "";
}
function speakerSub(m, all = false) {
  const s = m.speaker || {};
  if (s.role === "system" || isBoss(m) || isUser(m)) return "";
  const account = AN.accountOf(s);
  return all ? [AN.cliOf(s), account].filter(Boolean).join(" · ") : account || AN.cliOf(s);
}
// Delegate to the single shared helper on AN (common.js).
const stripRolePrefix = (name, rank) => (AN.stripRolePrefix ? AN.stripRolePrefix(name, rank) : name || "");
function bossModelText(m, ctx) {
  const s = m.speaker || {};
  if (!s.model) return "";
  const { name, effort } = AN.deskParts({
    identity: { provider: s.provider || ctx?.c?.host, model: s.model, model_short: s.model },
    effort: s.effort || "",
  });
  return effort ? `${name} · ${effort}` : name;
}
function speakerModelText(m, ctx) {
  const s = m.speaker || {};
  if (s.role === "system" || isUser(m)) return "";
  if (isReport(m)) return reporterNames(m, ctx);
  if (isBoss(m)) return bossModelText(m, ctx);
  if (isDelegator(m)) {
    const desk = s.desk && ctx?.desks?.get(s.desk);
    if (desk) return AN.deskName(desk);
    return s.model ? bossModelText(m, ctx) : "";
  }
  return AN.deskName(s);
}
function speakerDisplay(m, ctx, rank) {
  if (m.speaker?.role === "system" || isUser(m)) return { name: speakerName(m, ctx), fullName: speakerName(m, ctx), model: "" };
  if (isReport(m)) return { name: L("组员回报", "Member report"), fullName: L("组员回报", "Member report"), model: reporterNames(m, ctx) };
  if (isBoss(m)) {
    const fullName = (AN.groupLabel ? AN.groupLabel(ctx?.c) : ctx?.c?.label) || AN.i18nCodes?.stageSpeakerLabel?.(m.speaker) || L("主管", "Supervisor");
    return { name: stripRolePrefix(fullName, rank), fullName, model: bossModelText(m, ctx) };
  }
  if (isDelegator(m)) {
    const fullName = speakerName(m, ctx);
    const name = stripRolePrefix(fullName, rank);
    const model = speakerModelText(m, ctx);
    return { name, fullName, model: model && model !== fullName && model !== name ? model : "" };
  }
  const role = speakerDesk(m, ctx)?.role || speakerRole(m);
  const model = AN.deskName(m.speaker || {});
  if (role) {
    const name = stripRolePrefix(role, rank);
    return { name, fullName: role, model: model && model !== role && model !== name ? model : "" };
  }
  return { name: model, fullName: model, model: "" };
}
function targetNames(m, ctx) {
  return targets(m, ctx)
    .map((t) => {
      if (t.kind === "boss") return L("主管", "Supervisor");
      if (t.kind === "all") return L("所有人", "everyone");
      const who = targetWho(t);
      const role = t.d?.role || who.identity?.role || "";
      if (role) return stripRolePrefix(role, L("组长", "Lead"));
      return who.identity ? AN.deskName(who) : "";
    })
    .filter(Boolean);
}
function messageRecipientSummary(m, ctx) {
  const names = targetNames(m, ctx);
  if (names.length) return names.join(L("、", ", "));
  if (m.thread?.kind === "room") {
    const room = ctx.rooms.get(m.thread.id);
    return room ? L(`会议「${room.title}」`, `meeting "${room.title}"`) : L("会议室", "meeting room");
  }
  if (isReport(m)) return L("组长", "Lead");
  if (!isSender(m)) return ctx.channels?.owner.get(m.id) ? L("组长", "Lead") : L("主管", "Supervisor");
  return "";
}
// Stable key for consecutive same-speaker collapsing (avatar + role + header omitted together).
function messageSpeakerKey(m, ctx) {
  if (!m || m.kind === "notice" || m.kind === "approval" || m.kind === "handoff" || m.kind === "typing") return "";
  const s = m.speaker || {};
  const rank = messageRank(m, ctx);
  const { name, model } = speakerDisplay(m, ctx, rank);
  return JSON.stringify([isReport(m), s.role || "", s.desk || m.desk || "", rank, name, model]);
}
function speakerFace(m, ctx) {
  const s = m.speaker || {};
  if (s.role === "system") return null;
  if (isUser(m)) return h("span.avatar.user-ava", {}, L("用", "U"));
  if (isReport(m)) {
    const { desk } = reporter(reportOf(m).events[0], ctx);
    return desk ? ctx.logo?.(desk) || ART.head(deskChar(desk), "idle") : null;
  }
  // A boss wears the character of the model it ran when it spoke, a former boss included.
  if (ctx.logo) {
    const desk = isDelegator(m) ? ctx.desks.get(s.desk) : speakerDesk(m, ctx);
    return ctx.logo(isBoss(m) ? { provider: s.provider || ctx.c.host, model: s.model } : desk || s);
  }
  if (isBoss(m)) return ART.head(ART.character(s.provider || ctx.c.host, s.model), "idle");
  const d = isDelegator(m) ? ctx.desks.get(s.desk) : speakerDesk(m, ctx);
  return ART.head(d ? deskChar(d) : ART.character(s.provider, s.model), "idle");
}
// Recipients as chips. New payloads carry `to: [{key, handle, identity}]`; older ones only `recipients`.
function targets(m, ctx) {
  if (Array.isArray(m.to) && m.to.length && typeof m.to[0] === "object")
    return m.to.map((t) => {
      if (t.key === "@boss") return { kind: "boss" };
      if (t.key === "@all") return { kind: "all" };
      const d = ctx.desks.get(t.key);
      return { kind: "desk", d, who: t };
    });
  const list = (m.recipients || []).map((r) => {
    const key = r.seat ? ctx.seatDesk.get(`${m.conversation}|${r.seat}`) : null;
    const d =
      (key && ctx.desks.get(key)) ||
      (m.thread?.kind === "desk" ? ctx.desks.get(m.desk) : null);
    return { kind: "desk", d, who: r };
  });
  const room = m.thread?.kind === "room" && ctx.rooms.get(m.thread.id);
  if (room && list.length > 1 && list.length === room.seats.length)
    return [{ kind: "all" }];
  return list;
}
// A historical recipient only carries the identity recorded on that message.
const targetWho = (t) => t.who || {};
function chip(t, logo) {
  if (t.kind === "boss") return h("span.at.boss", {}, "@boss");
  if (t.kind === "all")
    return h("span.at.all", { title: L("会议室里的所有人", "Everyone in the meeting room") }, "@all");
  const who = targetWho(t);
  const role = t.d?.role || who.identity?.role;
  // One run of inline text, so a long name wraps back under the @ instead of beside the head.
  return h(
    "span.at.who",
    { title: AN.fullHandle(who) },
    h(
      "span.at-name",
      {},
      "@",
      t.d ? logo?.(t.d) || ART.head(deskChar(t.d)) : null,
      role ? h("span.at-role", {}, role) : null,
      AN.deskName(who),
    ),
  );
}
function steerDelivery(status) {
  if (status === "delivered_to_runtime") return L("已确认送达", "Delivery confirmed");
  if (status === "rejected") return L("已拒绝", "Rejected");
  return L("投递状态未知", "Delivery unknown");
}
// Like an office chat: what boss sends carries a kind tag (任务, 议题, 转发) and its
// recipients; a reply sits under it with no verb, plus a badge only when it needs attention.
// Returns [tag, recipients, note, badge].
function verbOf(m, ctx) {
  const t = m.thread;
  const room = t?.kind === "room" ? ctx.rooms.get(t.id) : null;
  if (m.kind === "handoff") return ["", []];
  // Its bubble says what it is at. When the others in a meeting get to read it depends on the round, so no more than this is said.
  if (m.kind === "typing") return ["", [], "", t?.kind === "room" && m.visibility !== "public" ? L("未公开", "Unpublished") : ""];
  if (isUser(m)) return ["", []];
  if (m.kind === "instruction") return ["", targets(m, ctx), "", L("仅 TA 可见", "Private")];
  // A private task has one recipient, so only a meeting names who a message is for inside the bubble.
  const to = t?.kind === "room" ? targets(m, ctx) : [];
  if (m.kind === "steer") {
    const names = targetNames(m, ctx);
    const label = names.length ? L(`插话给 ${names.join("、")}`, `Steer to ${names.join(", ")}`) : L("插话", "Steer");
    return [label, to, steerDelivery(m.status)];
  }
  if (m.kind === "forward") {
    const names = targetNames(m, ctx);
    const label = names.length ? L(`转发给 ${names.join("、")}`, `Forwarded to ${names.join(", ")}`) : L("转发", "Forward");
    return [label, to];
  }
  if (isDelegator(m)) {
    const names = targetNames(m, ctx);
    const label = names.length ? L(`派给 ${names.join("、")}`, `Assigned to ${names.join(", ")}`) : L("派活", "Dispatch");
    const branch = m.isolation_branch ? L(`隔离目录 · ${m.isolation_branch}`, `Isolated dir · ${m.isolation_branch}`) : "";
    return [label, to, branch];
  }
  if (isReport(m)) return ["", []];
  if (isBoss(m)) {
    if (t?.kind !== "room") {
      const names = targetNames(m, ctx);
      const label = m.guidance || reportOf(m)
        ? L(`指导 ${names.join("、")}`, `Guidance for ${names.join(", ")}`).trim()
        : names.length
          ? L(`派给 ${names.join("、")}`, `Assigned to ${names.join(", ")}`)
          : L("任务", "Task");
      return [label, to, m.isolation_branch ? L(`隔离目录 · ${m.isolation_branch}`, `Isolated dir · ${m.isolation_branch}`) : ""];
    }
    const round = m.round > 0 ? L(`第 ${m.round} 轮`, `Round ${m.round}`) : "";
    const where = state.drawer.kind === "room" || !room ? round : L(`「${room.title}」${round}`, `"${room.title}"${round ? ` · ${round}` : ""}`);
    return [m.round > 0 ? L("议题", "Topic") : L("发言", "Note"), to, where];
  }
  // Kept from the other seats in review: a reply only boss sees, never deleted.
  if (m.kept_private) return ["", [], "", L("未公开 · 仅主管可见", "Unpublished · supervisor only")];
  if (m.status === "review") return ["", [], "", L("待主管审核", "Awaiting supervisor review")];
  // A parallel round shows the answers to the other seats once every seat has answered.
  if (t?.kind === "room" && m.visibility !== "public") return ["", [], "", L("本轮结束后公开", "Visible after round")];
  return ["", []];
}
// Who answers this round, shown by face; the answers themselves follow right below.
function answeringDesks(m, ctx) {
  return (m.answering || []).map((key) => ctx.desks.get(key)).filter(Boolean);
}
function metaOf(m, ctx) {
  if (m.kind === "steer" && m.status === "rejected") return m.detail || "";
  if (Array.isArray(m.answering) && m.answering.length)
    return L(`${m.answering.length} 位回答`, `${m.answering.length} answering`);
  if (m.status === "review" && !m.kept_private)
    return L("主管公开后，会议室里的其他人才看得到", "Visible to others in the room once the supervisor publishes it");
  return "";
}
// Native prompt fields are subagent data: format their words without interpreting markup.
// A member of a team asks their lead, everyone else the supervisor.
function approvalText(m, ctx) {
  const p = m.approval || {}, a = p.answer || {};
  const question = p.kind === "question";
  const tool = p.tool_name || L("工具", "tool");
  const led = Boolean(m.relayed || ctx?.channels?.owner.get(m.id));
  const actor = led ? L("组长", "Lead") : L("主管", "Supervisor");
  const actorLower = led ? L("组长", "lead") : L("主管", "supervisor");
  if (p.tool_name === "ExitPlanMode") return planText(p, a, actor, actorLower);
  let text;
  if (a.actor === "service_cancel")
    text = question ? L("取消时自动拒绝了提问", "Automatically denied the question on cancellation")
      : L(`取消时自动拒绝了 ${tool}`, `Automatically denied ${tool} on cancellation`);
  else if (a.actor === "boss") {
    if (question) {
      const answers = Object.entries(a.answers || {}).map(([q, answer]) => `${q} → ${answer}`).join(L("；", "; "));
      text = L(`${actor}回答了提问`, `${actor} answered the question`) + (answers ? L(`：${answers}`, `: ${answers}`) : "");
    } else if (a.decision === "allow") text = L(`${actor}允许了 ${tool}`, `${actor} allowed ${tool}`);
    else text = L(`${actor}拒绝了 ${tool}`, `${actor} denied ${tool}`) + (a.message ? L(`：${a.message}`, `: ${a.message}`) : "");
  } else if (p.status === "closed")
    text = question ? L("提问已结束，未回答", "Question closed without an answer")
      : L(`${tool} 的请求已结束，未回答`, `${tool} request closed without an answer`);
  else text = question ? L(`等${actorLower}回答提问`, `Waiting for the ${actorLower} to answer the question`)
    : L(`等${actorLower}决定：${tool}`, `Waiting for the ${actorLower} to decide: ${tool}`);
  if (p.status === "closed" && a.actor) text += L("（答复未送达）", " (answer not delivered)");
  return text;
}
// Approving a plan is what the user sees in Claude Code, not a tool name.
function planText(p, a, actor, actorLower) {
  let text;
  if (a.actor === "service_cancel") text = L("取消时自动退回了计划", "Automatically sent the plan back on cancellation");
  else if (a.actor === "boss")
    text = a.decision === "allow" ? L(`${actor}批准了计划`, `${actor} approved the plan`)
      : L(`${actor}退回了计划`, `${actor} sent the plan back`) + (a.message ? L(`：${a.message}`, `: ${a.message}`) : "");
  else if (p.status === "closed") text = L("计划确认已结束，未回答", "Plan approval closed without an answer");
  else text = L(`等${actorLower}批准计划`, `Waiting for the ${actorLower} to approve the plan`);
  if (p.status === "closed" && a.actor) text += L("（答复未送达）", " (answer not delivered)");
  return text;
}
function approvalInput(m) {
  let input = m.approval?.tool_input || "";
  try {
    const data = JSON.parse(input);
    input = data?.file_path || data?.path || data?.command || data?.plan || input;
  } catch { /* A non-JSON input is still plain text. */ }
  const chars = Array.from(String(input).replace(/\s+/gu, " ").trim());
  return chars.length > 80 ? chars.slice(0, 79).join("") + "…" : chars.join("");
}
// One-line ticker / screen-reader sentence for a message.
// It calls people by the name on their desk: two of one model would read the same.
function eventText(m, ctx) {
  const isLeadDesk = (desk) => Boolean(desk && (ctx?.teams?.get?.(desk.key)?.lead?.key === desk.key || (desk.swarm && !desk.swarm.lead)));
  const called = (who, desk, stripLead) => {
    const full = who.identity?.role || desk?.role || AN.deskName(who);
    return stripLead && isLeadDesk(desk) ? stripRolePrefix(full, ["组长", "Lead"]) : full;
  };
  const own = !isSender(m) && m.speaker?.role !== "system";
  const format = (stripLead) => {
    const delegatorFull = ctx.desks.get(m.speaker.desk)?.role || speakerName(m);
    const who = isDelegator(m)
      ? (stripLead ? stripRolePrefix(delegatorFull, ["组长", "Lead"]) : delegatorFull)
      : own
        ? called(m.speaker || {}, speakerDesk(m, ctx), stripLead)
        : speakerName(m);
    if (m.kind === "approval") return { who, text: who + L("：", ": ") + approvalText(m, ctx) };
    const room = m.thread?.kind === "room" ? ctx.rooms.get(m.thread.id) : null;
    const to = targets(m, ctx)
      .map((t) => (t.kind === "desk" ? called(targetWho(t), t.d, stripLead) : t.kind))
      .join(L("、", ", "));
    if (m.kind === "steer")
      return { who, text: L(`${who} 向 ${to || "工位"} 插话`, `${who} sent a steer to ${to || "a desk"}`) };
    const text =
      m.kind === "handoff"
        ? m.text
        : m.kind === "instruction"
        ? `${L("主管", "Supervisor")} @${to}`
        : m.kind === "forward"
          ? L(`主管转发了一条消息${room ? `到「${room.title}」` : ""}`, `Supervisor forwarded a message${room ? ` to "${room.title}"` : ""}`)
          : isDelegator(m)
            ? L(`${who} 派活`, `${who} dispatched a task`)
          : isReport(m)
            ? L(`${reporterNames(m, ctx)} 向 ${to || "组长"} 回报`, `${reporterNames(m, ctx)} reported to ${to || "the lead"}`)
          : isBoss(m)
            ? room
              ? L(`主管在「${room.title}」提出议题`, `Supervisor raised a topic in "${room.title}"`)
              : L(`主管给 ${to || "工位"} 布置了任务`, `Supervisor assigned a task to ${to || "desk"}`)
            : m.kind === "notice"
              ? `${who} ${m.text}`
              : m.status === "review"
                ? L(`${who} 提交了回答，等主管审核`, `${who} submitted a reply, awaiting supervisor review`)
                : room
                  ? L(`${who} 在「${room.title}」回复了议题`, `${who} replied in "${room.title}"`)
                  : L(`${who} 回复了任务`, `${who} replied to the task`);
    return { who, text };
  };
  const shown = format(true);
  const full = format(false);
  return { who: shown.who, text: shown.text, fullText: full.text };
}

// ---------------------------------------------------------------- message nodes
function createMessage(m) {
  const rec = { kind: m.kind, text: null };
  rec.time = h("time");
  rec.face = h("span.m-face");
  rec.rank = h("span.m-rank");
  rec.ava = h("span.m-ava", {}, rec.face, rec.rank);
  rec.role = h("span.m-role");
  rec.name = h("b.m-name");
  rec.model = h("span.m-model");
  rec.who = h("span.m-who");
  rec.way = h("span.m-way");
  if (m.kind === "notice" || m.kind === "approval") {
    const approval = m.kind === "approval";
    rec.sign = h("i");
    rec.pending = h("b.ask-status", { hidden: true }, L("待答复", "Needs answer"));
    rec.question = h("div.ask-question", { hidden: true });
    rec.text_ = h("span.note-text");
    rec.detail = h("small.note-detail");
    rec.head = h("div.m-h.note-head", {}, rec.ava, h("div.m-row1", {}, rec.name, rec.time), h("div.m-row2", {}, rec.model));
    if (approval) rec.bub = h("div.bub", {}, h("div.m-mark", {}, rec.sign, rec.pending), rec.text_, rec.question, rec.detail);
    else {
      rec.tree = h("div.dlg-tree", { hidden: true });
      rec.progress = h("div.bub-progress", { hidden: true });
      rec.divider = h("hr.bub-divider", { hidden: true });
      rec.bub = h("div.bub", {}, rec.progress, rec.divider, h("div.m-mark", {}, rec.sign, rec.text_), rec.detail);
      rec.usage = h("div.m-usage", { hidden: true });
      rec.more = h("button.more", { type: "button", hidden: true }, L("展开全文", "Show more"));
      rec.more.addEventListener("click", () => toggleMessage(rec));
    }
    rec.el = h("div.note", {}, rec.head, rec.bub, rec.usage, rec.more, rec.tree);
    return rec;
  }
  rec.whom = h("span.m-verb");
  rec.verb = h("span.m-verb");
  rec.to = h("div.m-to");
  rec.verb2 = h("span.m-verb");
  rec.lock = h("span");
  rec.markSign = h("i");
  rec.mark = h("div.m-mark", { hidden: true }, rec.markSign, rec.lock);
  rec.fwd = h("div.fwds", { hidden: true });
  rec.fwdBtns = [];
  rec.quote = h("button.reply-quote", { type: "button", hidden: true });
  rec.quote.addEventListener("click", () => {
    const origin = nodeOf(rec.message.reply_to);
    if (origin) flash(origin.el);
  });
  rec.aside = h("p.m-aside", { hidden: true });
  rec.md = h("div.md");
  if (m.kind === "typing") {
    rec.roll = h("div.run-roll");
    rec.since = h("span.run-since");
    rec.stream = h("div.run-text", { hidden: true });
    rec.said = new Map();
  } else {
    rec.progress = h("div.bub-progress", { hidden: true });
    rec.divider = h("hr.bub-divider", { hidden: true });
  }
  rec.tree = h("div.dlg-tree", { hidden: true });
  const expanded = typeof state !== "undefined" && state?.expanded?.has?.(m.id);
  rec.bub = h(
    m.kind === "typing" || expanded ? "div.bub" : "div.bub.fold",
    {},
    // Read aloud, every step would be an announcement.
    m.kind === "typing" ? [rec.mark, h("div.run-strip", { "aria-live": "off" }, (rec.sign = h("i.run-dot")), h("div.run-window", {}, rec.roll), rec.since), rec.stream] : [rec.mark, rec.fwd, rec.to, rec.progress, rec.divider, rec.md, rec.quote],
  );
  rec.metaFaces = h("span.tp-faces");
  rec.metaText = h("span");
  rec.meta = h("div.m-meta", { hidden: true }, rec.metaFaces, rec.metaText);
  rec.usage = m.kind !== "typing" ? h("div.m-usage", { hidden: true }) : null;
  if (m.kind !== "typing") {
    rec.more = h("button.more", { type: "button", hidden: true }, L("展开全文", "Show more"));
    rec.more.addEventListener("click", () => toggleMessage(rec));
  }
  rec.head = h(
    "div.m-h",
    {},
    rec.ava,
    h("div.m-row1", {}, rec.name, rec.time),
    h("div.m-row2", {}, rec.model, rec.whom, rec.verb, rec.verb2),
  );
  rec.el = h(
    "article.msg",
    {},
    rec.head,
    rec.bub,
    rec.aside,
    rec.meta,
    rec.usage || null,
    rec.more || null,
    rec.tree,
  );
  return rec;
}
function setFace(rec, m, ctx) {
  const s = m.speaker || {};
  const key = `${document.documentElement.lang}|${!!ctx.logo}|${s.role}|${s.provider}|${s.model}|${m.desk}|${s.desk || ""}|${isBoss(m) ? `${ctx.c.host}|${ctx.c.app || ""}` : ""}|${isReport(m) ? reporter(reportOf(m).events[0], ctx).desk?.key : ""}|${ART.version()}`;
  if (rec.avKey === key) return;
  rec.avKey = key;
  const face = speakerFace(m, ctx);
  rec.face.replaceChildren(...(face ? [face] : []));
}
// A long run's tail can sit unchanged for minutes: say what the CLI is doing and how long the
// reply has been quiet, so a thinking CLI does not look stuck.
const STALE_TAIL_MS = 60_000;
function activityDuration(start) {
  const at = Date.parse(start);
  if (!Number.isFinite(at)) return "";
  const seconds = Math.max(0, Math.floor((Date.now() - at) / 1000));
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m${String(seconds % 60).padStart(2, "0")}s`;
}
function typingDoing(m) {
  // Tool names stay as the CLI reports them; only the app's own words follow the language.
  const d = m.doing || "";
  return d === "thinking"
    ? L("思考中", "Thinking")
    : d === "retrying"
      ? L("重试中", "Retrying")
      : d.startsWith("tool:")
        ? d.slice(5) || L("使用工具中", "Using a tool")
        : "";
}
function typingQuiet(m) {
  const quiet = m.text && m.output_at && Date.now() - Date.parse(m.output_at) >= STALE_TAIL_MS;
  return quiet ? L(`上次输出 ${relTime(m.output_at)}`, `Last output ${relTime(m.output_at)}`) : "";
}
function typingStatus(m) {
  const doing = typingDoing(m);
  return [doing, doing && m.doing_since ? activityDuration(m.doing_since) : "", typingQuiet(m)].filter(Boolean).join(" · ");
}

// ---------------------------------------------------------------- a running member's bubble
// Its first line says what the member is doing and rolls on with every step, always one line high; below it streams
// what the member writes. Both are read from the task's record where there is one, else from the few facts the office
// polls. Once the result is in, none of this is left: the bubble holds the result alone.
const STEP_LINE = 20; // px: .run-window in chat-timeline.css
function removeSegTime(container, owner, prop = "timeEl") {
  const prev = owner?.[prop];
  if (prev?.parentNode) prev.remove();
  if (owner) {
    owner[prop] = null;
    owner[`${prop}At`] = "";
  }
  const orphan = container?.querySelector?.(".seg-at");
  if (orphan) orphan.remove();
}
// Prefix an assistant segment with its first-seen local HH:MM timestamp: inline on plain paragraphs,
// or on its own line above headings, lists, code blocks, tables, or blockquotes.
function applySegTime(container, at, rawText, owner, prop = "timeEl") {
  if (!container) return;
  const ms = at ? AN.at(at) : 0;
  if (!at || !ms) return removeSegTime(container, owner, prop);
  let node = owner?.[prop];
  if (!node) {
    node = h("time.seg-at");
    if (owner) owner[prop] = node;
  }
  if (owner?.[`${prop}At`] !== at) {
    const full = fullTime(at);
    setText(node, clock(at));
    setAttr(node, "datetime", at);
    setAttr(node, "title", full);
    setAttr(node, "aria-label", full);
    if (owner) owner[`${prop}At`] = at;
  }
  const first = [...(container.children || [])].find((child) => child !== node);
  const inlineOk = first?.tagName === "P" && !first.classList?.contains?.("md-h") && !/^\s*>/.test(String(rawText || ""));
  setClass(node, inlineOk ? "seg-at" : "seg-at seg-at-block");
  const host = inlineOk ? first : container;
  if (node.parentNode !== host || host.childNodes?.[0] !== node) host.prepend(node);
}
function drawTyping(rec) {
  const m = rec.message, live = globalThis.ChatTimeline?.live(rec);
  const turnKey = m.reply_to || m.task_id || "";
  if (rec.turnKey !== turnKey) {
    rec.turnKey = turnKey;
    rec.settle?.();
    rec.step = null;
    rec.steps = 0;
  }
  const tools = (Array.isArray(m.tools) ? m.tools : []).map(String);
  const own = typingDoing(m) || tools.at(-1);
  const steps = live?.steps.length ? live.steps : [{ id: JSON.stringify([m.doing, m.doing_since, tools]), state: "running", at: own ? m.doing_since : null,
    text: own || (m.text || live?.said.length ? L("正在输出", "Writing") : L("正在处理", "Working")) }];
  rollSteps(rec, steps);
  tickTyping(rec);
  const said = live?.said.length ? live.said : m.text ? [{ id: "", text: m.text, at: "" }] : [];
  const { stream } = rec, tail = stream.scrollHeight - stream.scrollTop - stream.clientHeight < 32;
  const was = rec.said;
  rec.said = new Map(said.map(({ id, text, at }) => {
    const part = was.get(id) || { el: h(id ? "div.md" : "div.tail") };
    const textChanged = part.text !== text;
    if (textChanged) id ? renderMarkdown(part.el, text) : setText(part.el, text);
    if (id && (textChanged || part.at !== (at || ""))) applySegTime(part.el, at, text, part);
    return [id, Object.assign(part, { text, at: at || "" })];
  }));
  AN.reconcile(stream, [...rec.said.values()].map((part) => part.el));
  setHidden(stream, !said.length);
  if (tail) stream.scrollTop = stream.scrollHeight; // a long run scrolls inside its bubble
}
// The step in hand: the one that began last and is not over, else the last one there was.
function rollSteps(rec, steps) {
  const now = steps.findLast((step) => step.state === "running") || steps.at(-1);
  const line = (step) => h("div.run-step", { "data-state": step.state, title: step.text }, step.text);
  const { roll } = rec, first = !rec.step;
  if (!first && rec.step.id === now.id) {
    setText(roll.lastChild, now.text);
    setAttr(roll.lastChild, "title", now.text);
    setAttr(roll.lastChild, "data-state", now.state);
  } else {
    // Steps that came and went between two looks still pass by, the last few of them.
    const passed = first ? [] : steps.slice(rec.steps).filter((step) => step !== now).slice(-2);
    rec.settle?.();
    roll.append(...[...passed, now].map(line));
    const settle = rec.settle = () => {
      rec.settle = null;
      roll.replaceChildren(roll.lastChild);
      run?.cancel();
    };
    const motion = globalThis.ANMotion, count = roll.children.length - 1;
    const run = count && roll.animate && motion?.visibleAndFocused() && !motion.reduced()
      ? roll.animate([{ transform: "none" }, { transform: `translateY(${-count * STEP_LINE}px)` }], { duration: 160 + 120 * count, easing: motion.EASE_OUT, fill: "forwards" }) : null;
    if (run) run.onfinish = settle; else settle();
  }
  rec.step = now;
  rec.steps = steps.length;
  const ended = Boolean(rec.source?.finished || (rec.source?.snapshot && !["running", "pending"].includes(rec.source.snapshot.status)));
  const shown = now.state === "waiting" && !now.asks ? "running" : now.state;
  setAttr(rec.bub, "data-state", shown);
  setAttr(rec.el, "data-state", shown);
  const tone = now.asks ? "ask" : ended ? (now.state === "failed" ? "bad" : "done") : "run";
  globalThis.OfficeLook?.sign(rec.sign, tone, tone === "run" && !ended);
}
// The only part that moves with the clock.
function tickTyping(rec) {
  const { state: at, ms, at: since } = rec.step;
  const took = at === "running" ? since && activityDuration(since) : ms != null ? (ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`) : "";
  setText(rec.since, [took, typingQuiet(rec.message)].filter(Boolean).join(" · "));
}
const SOURCE_STAMP = / · (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))$/;
function localizeSourceTime(text) {
  return text.replace(SOURCE_STAMP, (suffix, iso) => {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return suffix;
    const shown = date.getFullYear() === new Date().getFullYear()
      ? `${dayLabel(iso)} ${clock(iso)}` : fullTime(iso);
    return ` · ${shown}`;
  });
}
function showMessageScope(scope) {
  state.drawer = scope;
  renderAll(state.chat);
  if (typeof Orbit !== "undefined") Orbit?.follow(state.drawer);
}

// A forward may quote a message from another desk or room.
function jumpToMessage(mid) {
  const find = () =>
    [...el.inner.querySelectorAll("[data-mid]")]
      .filter((n) => n.dataset.mid === mid)
      .pop();
  let target = find();
  if (!target) {
    const message = state.chat.messages.find((m) => m.message_id === mid);
    if (!message) return;
    showMessageScope(tpScopeOf(message, state.ctx));
    target = find() || nodeOf(message.id)?.el;
  }
  if (target) flash(target);
}

// A forwarded entry quotes a message by id, and a private task lists the ones it carries; each
// card jumps to its message while that message is still listed.
function showForwards(rec, m, ctx) {
  const fwds = m.forward ? [m.forward] : m.forwards || [];
  rec.fwd.hidden = !fwds.length;
  if (rec.fwdBtns.length !== fwds.length) {
    rec.fwdBtns = fwds.map(() => {
      const btn = h("button.fwd", { type: "button" });
      btn.addEventListener("click", () => btn.fwdId && jumpToMessage(btn.fwdId));
      return btn;
    });
    rec.fwd.replaceChildren(...rec.fwdBtns);
  }
  fwds.forEach((f, i) => {
    const btn = rec.fwdBtns[i];
    btn.fwdId = ctx.sources.has(f.message_id) ? f.message_id : null;
    const source = f.source && localizeSourceTime(f.source);
    const ordinal = fwds.length > 1 ? `#${i + 1} ` : "";
    setText(btn, L(`↪ ${ordinal}转发自 ${source || "其他消息"}`, `↪ ${ordinal}Forwarded from ${source || "another message"}`));
    setClass(btn, btn.fwdId ? "fwd" : "fwd dead");
    setAttr(btn, "aria-disabled", btn.fwdId ? null : "true");
    setAttr(
      btn,
      "title",
      btn.fwdId ? L("跳到原消息", "Jump to original message") : L("原消息不在当前列表中", "Original message not in current view"),
    );
  });
}
function bodyKey(m) {
  const path = AN.messageBody?.path(m);
  return path ? JSON.stringify([path, m.full_chars, m.text]) : null;
}

function cachedMessage(rec) {
  const found = state.messageBodies?.get(rec.id);
  return found?.key === rec.bodyKey ? found?.text : undefined;
}

async function toggleMessage(rec) {
  const id = rec.id;
  const m = rec.message;
  const render = () => {
    if (m.kind !== "notice") renderMessageBody(rec, rec.message, state.peers?.has(id));
    globalThis.ChatTimeline?.syncBody?.(rec);
    applyFolds([rec]);
  };
  if (rec.bodyLoading) return;
  if (state.expanded.delete(id)) {
    render();
    return;
  }
  if (m?.truncated !== true || cachedMessage(rec) !== undefined) {
    state.expanded.add(id);
    render();
    return;
  }
  const url = AN.messageBody?.path(m);
  const key = rec.bodyKey;
  const cache = state.messageBodies;
  rec.bodyError = false;
  rec.bodyLoading = true;
  applyFolds([rec]);
  try {
    if (!url) throw new Error("Message locator unavailable");
    const text = await AN.messageBody.fetchText(url);
    if (state.messageBodies === cache && rec.bodyKey === key) {
      cache.set(id, { key, text });
      state.expanded.add(id);
    }
  } catch {
    if (state.messageBodies === cache && rec.bodyKey === key) {
      rec.bodyError = true;
      const announce = document.getElementById("announce");
      if (announce) announce.textContent = L("全文加载失败，可重试。", "Full text could not load. Try again.");
    }
  } finally {
    if (state.messageBodies === cache && rec.bodyKey === key) {
      rec.bodyLoading = false;
      render();
    }
  }
}

function humanNoticeDetail(detail) {
  const text = String(detail || "").trim();
  if (text === "owner_exited; previous invocation cannot resume")
    return L("负责这次任务的进程已退出，已产出的内容仍保留；需要继续请重新派一次。", "The process running this task exited; any output so far is kept. Dispatch again to continue.");
  if (text === "server_restarted; previous invocation cannot resume")
    return L("AgentNave 服务已重启，无法续接，已产出的内容仍保留；需要继续请重新派一次。", "The AgentNave service restarted so this run could not resume; any output so far is kept. Dispatch again to continue.");
  return text;
}

function showQuestion(rec, approval) {
  rec.pending.hidden = approval?.status !== "pending";
  const questions = Array.isArray(approval?.questions) ? approval.questions : [];
  const key = JSON.stringify(questions);
  if (rec.questionKey === key) return;
  rec.questionKey = key;
  rec.question.hidden = !questions.length;
  rec.question.replaceChildren(...questions.map(q => h("div", {},
    h("p", {}, q.question || q.header),
    (Array.isArray(q.options) ? q.options : []).map(o => h("span", { title: o.description }, o.label || String(o))))));
}

// Whom an answer is for, in a conversation of two: as the task says whom it is given to.
function answerTo(m, ctx) {
  if (m.kind !== "reply" || state.drawer?.kind !== "channel" || m.thread?.kind === "room") return "";
  const lead = m.relayed ? speakerDesk(m, ctx)?.swarm?.lead || state.drawer.lead : ctx.channels?.owner.get(m.id);
  const who = lead ? stripRolePrefix(calledName(ctx.desks.get(lead), {}), ["组长", "Lead"]) : L("主管", "the supervisor");
  return m.asked ? L(`提问 ${who}`, `Asked ${who}`) : L(`回复 ${who}`, `To ${who}`);
}
function messageRank(m, ctx) {
  const desk = ctx.desks.get(m.desk);
  if (m.speaker?.role === "system") return "";
  if (isUser(m)) return L("用户", "User");
  if (isDelegator(m) && (ctx.channels?.owner.get(m.id) || ctx.channels?.leadKeys.has(m.speaker?.desk))) return L("组长", "Lead");
  if (isReport(m)) return L("组员", "Member");
  if (isBoss(m)) return L("主管", "Supervisor");
  if (isDelegator(m)) return L("专业", "Pro");
  if (ctx.channels?.leadKeys.has(m.desk)) return L("组长", "Lead");
  if (m.delegation?.bot || desk?.bot) return L("专业", "Pro");
  if (desk?.swarm?.review || /^review-/.test(m.delegation?.seat || "") || /review|评审/i.test(speakerRole(m))) return L("评审", "Review");
  if (m.thread?.kind === "room") return L("席位", "Seat");
  // Someone the supervisor gave the work to directly is in nobody's team.
  if (ctx.channels?.owner.get(m.id) === null) return L("员工", "Worker");
  return L("组员", "Member");
}

// Reporting upward to the lead/supervisor is the default, so no upward arrow label is shown.
function messageWay() {
  return "";
}

function applyMessageUsage(rec, m, group, deskKey) {
  if (!rec?.usage) return;
  const info =
    deskKey &&
    m?.desk === deskKey &&
    typeof m.id === "string" &&
    m.id.endsWith(":result") &&
    typeof ChatUsage !== "undefined"
      ? ChatUsage.turnInfo?.(group, deskKey, m.conversation, m.task_id)
      : null;
  if (!info) {
    rec.usage.hidden = true;
    return;
  }
  setText(rec.usage, info.text);
  setAttr(
    rec.usage,
    "title",
    info.unpriced
      ? L("本轮 token · 缓存命中率", "turn tokens · cache hit rate")
      : L("本轮折算花费 · token · 缓存命中率", "turn estimated cost · tokens · cache hit rate"),
  );
  rec.usage.hidden = false;
}

function updateMessage(rec, m, ctx, id) {
  rec.id = id;
  rec.message = m;
  rec.ctx = ctx;
  const key = bodyKey(m);
  if (rec.bodyKey !== key) {
    rec.bodyKey = key;
    rec.bodyLoading = false;
    rec.bodyError = false;
    rec.dirty = true;
  }
  const flashing = state.litId === id ? " flash" : "";
  setAttr(rec.el, "data-id", id);
  setAttr(rec.el, "data-conv", m.conversation);
  setAttr(rec.el, "data-mid", m.message_id);
  setAttr(rec.el, "data-kind", m.kind);
  const peer = state.peers?.has(id);
  setAttr(rec.el, "data-peer", peer ? m.desk : null);
  setFace(rec, m, ctx);
  const rank = messageRank(m, ctx);
  const { name, fullName, model } = speakerDisplay(m, ctx, rank);
  const accountTip = speakerSub(m, true);
  const recipient = messageRecipientSummary(m, ctx);
  const headerTip = [fullName, model, accountTip].filter(Boolean).join(" · ");
  setText(rec.rank, rank);
  setText(rec.way, messageWay(m, ctx));
  setText(rec.role, speakerRole(m));
  setText(rec.name, name);
  setAttr(rec.name, "title", headerTip || null);
  setText(rec.model, model);
  setAttr(rec.model, "title", [model, accountTip].filter(Boolean).join(" · ") || null);
  setText(rec.who, "");
  setAttr(rec.who, "title", accountTip || null);
  if (rec.head) setAttr(rec.head, "title", headerTip || null);
  setAttr(
    rec.el,
    "aria-label",
    [
      rank,
      fullName,
      model,
      accountTip,
      recipient ? L(`发给 ${recipient}`, `to ${recipient}`) : "",
    ]
      .filter(Boolean)
      .join(L("，", ", ")) || null,
  );
  setText(rec.time, m.kind === "typing" ? "" : clock(m.time));
  setAttr(rec.time, "title", m.kind === "typing" ? null : fullTime(m.time));
  if (m.kind === "notice" || m.kind === "approval") {
    const approval = m.kind === "approval";
    const tone = approval ? "idle" : pick(AN.MEMBER, m.status)[1];
    showQuestion(rec, m.approval);
    const hasProgress = !approval && rec.el.classList?.contains?.("has-progress") ? " has-progress" : "";
    setClass(rec.el, `note tone-${tone}${!approval || !rec.pending.hidden ? " said" : ""}${!rec.pending.hidden ? " ask-card" : ""}${hasProgress}${flashing}`);
    globalThis.OfficeLook?.sign(rec.sign, approval || tone === "review" ? "ask" : tone === "bad" ? "bad" : "off");
    setText(rec.text_, approval ? approvalText(m, ctx) : m.text);
    setText(rec.detail, approval ? approvalInput(m) : humanNoticeDetail(m.detail));
    if (!approval) globalThis.ChatTimeline?.sync(rec, m);
    if (!approval && rec.usage) {
      const d = state.drawer;
      const deskKey = d?.kind === "channel" || d?.kind === "desk" ? (d.key || d.lead) : null;
      applyMessageUsage(rec, m, ctx.c?.group, deskKey);
    }
    if (rec.tree) renderDelegationTree(rec, m, ctx);
    return;
  }
  if (!m.relayed) AN.voice?.decorate(rec, m, ctx);
  const [verb, to, verb2 = "", lock = ""] = verbOf(m, ctx);
  const priv =
    m.kind === "instruction" ||
    (m.thread?.kind === "room" && m.visibility !== "public" && !isBoss(m));
  const original = ctx.channels?.byId.get(m.reply_to);
  rec.quote.hidden = !original || m.kind === "typing" || !original.text;
  if (!rec.quote.hidden) setText(rec.quote, `${speakerName(original, ctx)} · ${gistOf(original, ctx).slice(0, 140)}`);
  const depth = Number(m.delegation?.depth) || 0;
  const superior = isSender(m) && !isReport(m); // whoever gives the work: on the right, in the one green
  setClass(
    rec.el,
    `msg${superior ? " boss" : ""}${depth > 1 ? ` delegated depth-${Math.min(depth, 3)}` : ""}${priv ? " private" : ""}${m.status === "review" ? " pending" : ""}${m.reply_to ? " reply" : ""}${m.kind === "typing" ? " typing-msg" : ""}${m.kind === "forward" ? " forward" : ""}${flashing}`,
  );
  setText(rec.verb, verb);
  setText(rec.verb2, verb2);
  setText(rec.lock, lock);
  rec.mark.hidden = !lock;
  if (lock) globalThis.OfficeLook?.sign(rec.markSign, m.status === "review" && !m.kept_private ? "ask" : "lock");
  const toKey = JSON.stringify([document.documentElement.lang, !!ctx.logo, ART.version(), ...to.map((t) => [t.kind, t.d?.key, t.kind === "desk" && [AN.deskName(targetWho(t)), AN.fullHandle(targetWho(t))]])]);
  if (rec.toKey !== toKey) {
    rec.toKey = toKey;
    rec.to.replaceChildren(...to.map(t => chip(t, ctx.logo)));
  }
  const meta = metaOf(m, ctx);
  rec.meta.hidden = !meta;
  setClass(rec.meta, m.answering?.length ? "m-meta m-round" : "m-meta");
  setText(rec.metaText, meta);
  const faces = answeringDesks(m, ctx);
  setAttr(rec.meta, "title", faces.length ? faces.map(AN.fullHandle).join("\n") : null);
  const facesKey = JSON.stringify([!!ctx.logo, ART.version(), ...faces.map((d) => d.key)]);
  if (rec.facesKey !== facesKey) {
    rec.facesKey = facesKey;
    rec.metaFaces.replaceChildren(...faces.map((d) => ctx.logo?.(d) || ART.head(deskChar(d))));
  }
  if (m.kind !== "typing") {
    showForwards(rec, m, ctx);
  }
  if (m.kind === "typing") {
    if (!peer) globalThis.ChatTimeline?.sync(rec, m);
    drawTyping(rec);
  } else {
    renderMessageBody(rec, m, peer);
    if (!peer && m.kind === "reply") globalThis.ChatTimeline?.sync(rec, m);
    if (rec.usage) {
      const d = state.drawer;
      const deskKey = d?.kind === "channel" || d?.kind === "desk" ? (d.key || d.lead) : null;
      applyMessageUsage(rec, m, ctx.c?.group, deskKey);
    }
  }
  if (rec.tree) renderDelegationTree(rec, m, ctx);
}

// ---------------------------------------------------------------- dispatch tree
// Under a bot's task: what it dispatched, and what those dispatched, three levels at most. Each
// node opens its own task.
function delegationNodes(root, ctx) {
  const rows = [];
  const walk = (node, level) => {
    rows.push({ node, level });
    if (level < 3) for (const child of ctx.delegationChildren?.get(node.invocation_id) || []) walk(child, level + 1);
  };
  walk(root, 1);
  return rows;
}
function delegationRow({ node, level }, ctx) {
  const tone = pick(AN.MEMBER, node.status)[1];
  const live = ctx.ids?.has(node.message);
  const badges = [
    node.access === "write" ? L("写", "Write") : L("只读", "Read"),
    node.isolation_branch ? L("隔离", "Isolated") : "",
    node.turns > 1 ? L(`${node.turns} 轮`, `${node.turns} turns`) : "",
  ].filter(Boolean);
  const sources = (node.source_result_ids || []).map((id) => `#${String(id).slice(-6)}`).join(" ");
  const btn = h(
    `button.dlg-node.lvl-${level}`,
    { type: "button", title: node.prompt_preview || "" },
    h(`span.dlg-dot.tone-${tone}`, { title: pick(AN.MEMBER, node.status)[0] }),
    h("b.dlg-name", {}, node.target || node.label || ""),
    node.kind === "seat" ? h("span.dlg-kind", {}, L("工位", "Seat")) : null,
    ...badges.map((text) => h("span.dlg-badge", {}, text)),
    h("span.dlg-line", {}, node.output_preview || node.prompt_preview || ""),
    sources ? h("span.dlg-src", {}, L(`依据 ${sources}`, `From ${sources}`)) : null,
  );
  setAttr(btn, "data-inv", node.invocation_id);
  if (live) btn.addEventListener("click", () => jumpToTask(node.message));
  else setAttr(btn, "aria-disabled", "true");
  return btn;
}
function renderDelegationTree(rec, m, ctx) {
  // Only under the message that opened the run: a task's first turn, or a room seat's
  // running, answered, or absent message.
  const node = ctx.delegations?.get(m.delegation?.invocation_id);
  const root =
    (m.kind === "prompt" || m.kind === "reply" || m.kind === "typing" || m.kind === "notice") &&
    node?.message === m.id &&
    node;
  // The supervisor group never embeds a preview of a team's internal conversation.
  const separate = state.drawer?.kind === "channel" && root?.swarm_role === "sub_boss";
  const rows = root && !separate && ctx.delegationChildren?.has(root.invocation_id) ? delegationNodes(root, ctx) : [];
  rec.tree.hidden = !rows.length;
  const key = JSON.stringify([document.documentElement.lang, rec.treeShut, ...rows.map(({ node, level }) => [level, node.invocation_id, node.status, node.output_preview, node.turns, ctx.ids?.has(node.message)])]);
  if (rec.treeKey === key) return;
  rec.treeKey = key;
  if (!rows.length) return rec.tree.replaceChildren();
  const toggle = h("button.dlg-head", { type: "button", "aria-expanded": rec.treeShut ? "false" : "true" },
    L(`派活树 · ${rows.length - 1}`, `Dispatch tree · ${rows.length - 1}`));
  toggle.addEventListener("click", () => {
    rec.treeShut = !rec.treeShut;
    renderDelegationTree(rec, m, ctx);
  });
  rec.tree.replaceChildren(toggle, ...(rec.treeShut ? [] : rows.map((row) => delegationRow(row, ctx))));
}

function renderMessageBody(rec, m, peer) {
  const id = rec.id;
  const open = state.expanded.has(id);
  const text = open ? cachedMessage(rec) ?? m.text : m.text;
  const summary = peer && !open;
  // Keep the handoff detail and peer summary in the same existing fold control.
  const brief = m.kind === "handoff" && !!m.detail;
  rec.el.toggleAttribute("data-brief", brief);
  const note = brief && open ? m.detail : "";
  const body = m.kind === "handoff" ? [m.text, note].filter(Boolean).join("\n\n") : summary ? tpFirst(m.text) : text;
  if (rec.brief !== brief) {
    rec.brief = brief;
    rec.dirty = true;
  }
  // The whole text may read as a report where its beginning did, or not: then it is shown as it is.
  const report = text === m.text ? reportOf(m) : reportOf(m) && AN.messageBody.report(text);
  const by = report ? JSON.stringify([document.documentElement.lang, ...report.events.map((e) => reporter(e, rec.ctx).name)]) : "";
  if (rec.text === body && rec.summary === summary && rec.by === by) return;
  rec.by = by;
  rec.text = body;
  rec.summary = summary;
  if (m.kind === "handoff") {
    setClass(rec.md, "md handoff-text");
    setText(rec.md, body);
  } else if (summary) {
    setText(rec.md, body);
  } else if (report) {
    renderReport(rec.md, report, rec.ctx);
  } else {
    renderMarkdown(rec.md, body);
    if (rec.finalAt && m.kind === "reply" && !isBoss(m) && !isUser(m)) applySegTime(rec.md, rec.finalAt, body, rec, "finalTimeEl");
  }
  rec.dirty = true;
  rec.bub?.classList?.toggle?.("fold", !open && !rec.bub.classList?.contains?.("has-progress"));
}
