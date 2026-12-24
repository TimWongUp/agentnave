"use strict";
// The task snapshot and file cursor advance independently. Only mounted, expanded tasks poll.
// The steps live with the member's own bubble: open inside it while the task runs, folded under it once it holds the result.
globalThis.ChatTimeline = (() => {
  const active = new Set();
  const settled = s => s && !["running", "pending"].includes(s.status);
  const when = value => Date.parse(value) || 0;
  const taskKey = m => m?.task_id && m.conversation ? `${m.conversation}/${m.task_id}` : null;

  function merge(flow, page) {
    if (page.reset || !flow.items) {
      flow.items = new Map();
      flow.seq = 0;
      flow.gap = false;
      flow.finished = false;
    }
    for (const e of page.events || []) {
      if (e.v !== 1 || e.seq <= flow.seq || e.task_id !== flow.tid || e.conversation_id !== flow.cid) continue;
      const old = flow.items.get(e.item_id);
      const data = { ...old?.data, ...e.data };
      if (e.kind === "assistant" && e.op === "append") data.text = (old?.data.text || "") + (e.data.text || "");
      if (e.kind === "gap" || e.seq > flow.seq + 1) flow.gap = true;
      if (e.kind === "phase" && e.data.phase === "finished") flow.finished = true;
      flow.seq = e.seq;
      flow.items.set(e.item_id, { ...e, data, at: old?.at || e.at });
    }
    if (page.damaged) flow.gap = true;
    flow.cursor = page.cursor;
    flow.snapshot = page.snapshot;
    flow.incomplete = Boolean(page.incomplete || flow.gap);
  }

  function rows(flow) {
    const snapshot = flow.snapshot;
    const result = [...flow.items.values()].filter(e => e.kind !== "gap" && !["executing", "finished"].includes(e.data.phase));
    const last = result.findLast(e => e.kind === "assistant");
    if (!flow.finished && snapshot.phase && !result.some(e => e.data.phase === snapshot.phase))
      result.push({ kind: "phase", item_id: "phase:current", state: "waiting", at: result.at(-1)?.at,
        data: { phase: snapshot.phase, pending_asks: snapshot.pending_asks } });
    const final = snapshot.final, live = flow.answer === "typing";
    const said = last?.data.text?.trim(), told = final?.output?.trim();
    // The result is told once: where it streamed while that bubble stands, then by the answer that replaces it.
    const same = said && told && (final.truncated ? flow.answer === "reply" && said.startsWith(told.slice(0, 200)) : said === told);
    if (same && !live) result.splice(result.indexOf(last), 1);
    // What the supervisor says or is asked has messages of its own beside a running member's bubble.
    for (const s of (!live && snapshot.steers) || []) {
      result.push({ kind: "steer", item_id: `steer:${s.steer_id}`, at: s.sent_at, data: s });
    }
    for (const p of (!live && snapshot.prompts) || []) {
      result.push({ kind: "prompt", item_id: `prompt:${p.prompt_id}`, at: p.created_at, data: p, state: p.status === "pending" ? "waiting" : "" });
    }
    result.sort((a, b) => when(a.at) - when(b.at));
    const grouped = [];
    for (let e of result) {
      if (settled(snapshot) && e.state === "running" && ["thinking", "tool"].includes(e.kind)) e = { ...e, state: "interrupted" };
      if (e.kind === "tool" && e.state === "succeeded") {
        const prev = grouped.at(-1);
        if (prev?.kind === "tools") prev.tools.push(e);
        else grouped.push({ kind: "tools", item_id: `tools:${e.item_id}`, tools: [e] });
      } else grouped.push(e);
    }
    if (flow.incomplete) grouped.push({ kind: "gap", item_id: "gap" });
    if (final && !final.truncated && !flow.answer) grouped.push({ kind: "final", item_id: "final", state: snapshot.status, data: final });
    return grouped;
  }

  function status(value) {
    return ({ running: L("执行中", "Running"), waiting: L("等待中", "Waiting"), succeeded: L("完成", "Done"),
      failed: L("失败", "Failed"), cancelled: L("已取消", "Cancelled"), interrupted: L("已中断", "Interrupted"),
      blocked: L("受阻", "Blocked"), pending: L("排队中", "Queued"), unknown: L("结果未知", "Unknown") })[value] || "";
  }
  function toolText(e) {
    const d = e.data;
    const name = d.name || ({ command: L("命令", "Command"), mcp: "MCP", search: L("搜索", "Search"), file: L("文件", "File") })[d.category] || L("工具", "Tool");
    return [name, status(e.state), d.exit_code != null && L(`退出码 ${d.exit_code}`, `Exit ${d.exit_code}`),
      d.duration_ms != null && `${d.duration_ms} ms`].filter(Boolean).join(" · ");
  }
  function label(e) {
    const d = e.data || {};
    switch (e.kind) {
      case "tool": return toolText(e);
      case "assistant": return d.text || "";
      case "file": return [({ add: L("新增", "Added"), delete: L("删除", "Deleted"), update: L("修改", "Updated"),
        read: L("读取", "Read"), write: L("写入", "Written"), rename: L("重命名", "Renamed") })[d.action] || L("文件", "File"), d.path].filter(Boolean).join(" · ");
      case "plan": return L("计划", "Plan") + " · " + (d.title || status(e.state));
      case "phase": return (({ waiting_children: L("等待下级回报", "Waiting for reports"), processing_updates: L("处理下级回报", "Processing reports"),
        waiting_answer: L("等待主管答复", "Waiting for supervisor") })[d.phase] || L("阶段更新", "Phase update")) + (d.pending_asks ? L(` · ${d.pending_asks} 项待答复`, ` · ${d.pending_asks} pending`) : "");
      case "usage": return [({ cumulative: L("累计", "Cumulative"), delta: L("增量", "Increment"), message: L("本条", "Message"), turn: L("本轮", "Turn"), session: L("会话", "Session") })[d.scope],
        d.input_tokens != null && L(`输入 ${d.input_tokens}`, `Input ${d.input_tokens}`), d.output_tokens != null && L(`输出 ${d.output_tokens}`, `Output ${d.output_tokens}`),
        d.total_tokens != null && L(`共 ${d.total_tokens} tokens`, `${d.total_tokens} tokens`)].filter(Boolean).join(" · ");
      case "error": return d.code === "retrying" ? L("客户端正在重试", "Client retrying") : L("客户端报告错误", "Client reported an error");
      case "gap": return L("部分执行过程不可用", "Some steps are unavailable");
      default: return "";
    }
  }
  function render(entry, e) {
    const d = e.data || {};
    entry.dataset.kind = e.kind;
    entry.dataset.state = e.state || "";
    if (e.kind === "thinking" || e.kind === "tools") {
      const tools = e.tools;
      const title = tools ? L(`已完成 ${tools.length} 次工具调用`, `${tools.length} tool calls completed`)
        : [L("思考", "Thinking"), status(e.state), d.duration_ms != null && `${(d.duration_ms / 1000).toFixed(1)} s`].filter(Boolean).join(" · ");
      const summary = entry.firstChild || h("summary");
      setText(summary, title);
      const body = tools ? tools.map(tool => h("div", {}, toolText(tool))) : [h("div", {}, L("仅记录状态与耗时", "Only status and duration are recorded"))];
      entry.replaceChildren(summary, ...body);
    } else if (e.kind === "steer") {
      if (!entry.firstChild) entry.append(h("small"), h("span"));
      setText(entry.firstChild, L("主管插话", "Supervisor steer") + " · " + steerDelivery(d.delivery_status));
      setText(entry.lastChild, d.message || "");
    } else if (e.kind === "prompt") {
      const question = d.answer?.actor ? "" : (d.questions || []).map(q => q.question).filter(Boolean).join("\n");
      setText(entry, [approvalText({ approval: d }), question].filter(Boolean).join("\n"));
    } else if (e.kind === "final") {
      entry.replaceChildren(h("small", {}, e.state === "succeeded" ? L("最终交付", "Final result") : status(e.state)),
        h("span", {}, [d.output, d.error].filter(Boolean).join("\n")));
    } else setText(entry, label(e));
  }

  // Nothing is shown twice: in a running member's bubble the steps take the place of its short tail, and steps
  // that hang under their dispatch stand in for the messages they repeat.
  function cover(flow, on) {
    if (flow.answer === "typing") {
      const kinds = on && flow.snapshot ? [...flow.items.values()].map(e => e.kind) : [];
      flow.host.el.toggleAttribute("data-steps", kinds.length > 1);
      flow.host.el.toggleAttribute("data-streamed", kinds.includes("assistant"));
    }
    if (flow.answer) on = false;
    for (const rec of state.nodes.values()) {
      const m = rec.message;
      if (!m || m === flow.rec.message || m.conversation !== flow.cid) continue;
      if (m.reply_to !== flow.rec.id && taskKey(m) !== flow.key && !m.id.startsWith(`${flow.cid}:task:${flow.tid}:`)) continue;
      const s = flow.snapshot;
      const hide = on && s && (m.kind === "steer" && s.steers?.length || m.kind === "approval" && s.prompts?.length ||
        m.kind === "typing" && flow.items.size > 1 || ["reply", "notice"].includes(m.kind) && s.final && !s.final.truncated);
      rec.el.toggleAttribute("data-timeline-covered", !!hide);
    }
  }
  function paint(flow) {
    // The message the reader is being taken to comes first: steps that arrive on the way do not leave them short of it.
    const aim = state.nodes.get(state.flashId)?.el;
    const follow = nearBottom() && !aim;
    const top = el.tl.scrollTop;
    const box = flow.host.el.getBoundingClientRect(), above = box.bottom <= el.tl.getBoundingClientRect().top;
    const { list } = flow, tail = list.scrollHeight - list.scrollTop - list.clientHeight < 48;
    const ended = ["reply", "notice"].includes(flow.answer);
    const visible = rows(flow);
    const count = flow.nodes.size;
    const next = new Map();
    const expandedTools = new Set();
    for (const node of flow.nodes.values()) {
      if (node.open && node.toolIds) for (const id of node.toolIds) expandedTools.add(id);
    }
    const children = visible.map(e => {
      const node = flow.nodes.get(e.item_id) || h(["thinking", "tools"].includes(e.kind) ? "details" : "div");
      const signature = JSON.stringify(e);
      if (node.signature !== signature) {
        render(node, e);
        if (e.kind === "tools") {
          node.toolIds = e.tools.map(tool => tool.item_id);
          node.open = node.toolIds.some(id => expandedTools.has(id));
        }
        node.signature = signature;
      }
      next.set(e.item_id, node);
      return node;
    });
    flow.nodes = next;
    const turn = flow.snapshot.turn_index || flow.rec.message.turn_index || 1;
    setText(flow.heading, L(`第 ${turn} 轮`, `Turn ${turn}`) + " · " + status(flow.snapshot.status));
    reconcile(flow.list, [flow.heading, ...children]);
    cover(flow, true);
    flow.stale = false;
    if (flow.answer === "typing") {
      flow.tall = flow.host.bub.offsetHeight;
      if (tail) list.scrollTop = list.scrollHeight; // a long run scrolls inside its bubble
    }
    if (follow && !ended && (count || flow.answer)) el.tl.scrollTop = el.tl.scrollHeight;
    else if (aim) aim.scrollIntoView({ block: "center" });
    else {
      // What comes in above the reader does not push what they read.
      const at = top + (above ? flow.host.el.getBoundingClientRect().height - box.height : 0);
      el.tl.scrollTop = at;
      if (!follow && !ended && count && children.length > count) state.unseen += children.length - count;
    }
    updateJump();
  }
  function stop(flow) {
    active.delete(flow);
    flow.controller?.abort();
    flow.controller = null;
    cover(flow, false);
  }
  function clear() {
    for (const flow of active) stop(flow);
  }
  function current(flow, ctrl) {
    return flow.controller === ctrl && active.has(flow) && flow.list.isConnected && flow.scope === state.scopeKey && state.selected === flow.group;
  }
  async function read(flow) {
    if (flow.controller || flow.done || !active.has(flow)) return;
    const ctrl = flow.controller = new AbortController();
    try {
      do {
        const suffix = flow.cursor ? `/after/${encodeURIComponent(flow.cursor)}` : "";
        const page = await AN.fetchJson(`/app/conversations/${flow.cid}/timeline/${flow.tid}${suffix}`, { signal: ctrl.signal });
        if (!current(flow, ctrl)) return;
        if (page.v !== 1 || page.task_id !== flow.tid || page.conversation_id !== flow.cid || !page.snapshot) throw Error("timeline");
        if (page.has_more && (!page.cursor || page.cursor === flow.cursor)) throw Error("cursor");
        const changed = flow.dirty || page.reset || !flow.snapshot || page.events.length || Boolean(page.incomplete || flow.gap) !== flow.incomplete || JSON.stringify(page.snapshot) !== JSON.stringify(flow.snapshot);
        merge(flow, page);
        flow.dirty = changed;
        if (!page.has_more) {
          if (flow.dirty) paint(flow);
          flow.dirty = false;
          // A lead may have saved its result before its wait for children ends.
          flow.done = settled(page.snapshot) && (flow.finished || !page.snapshot.waiting_for_children);
          break;
        }
        await new Promise(resolve => setTimeout(resolve, 0));
      } while (current(flow, ctrl));
    } catch {
      if (current(flow, ctrl)) {
        setText(flow.heading, L("执行过程暂不可用", "Execution details unavailable"));
        flow.list.replaceChildren(flow.heading);
        flow.snapshot = null;
        flow.cursor = null;
        flow.items = null;
        cover(flow, false);
      }
    } finally {
      if (flow.controller === ctrl) flow.controller = null;
    }
  }
  // The bubble closes around the result instead of jumping to its size. The height it gives up is taken from
  // its margin, so nothing around it moves.
  function shrink(rec, tall) {
    const motion = globalThis.ANMotion;
    if (!tall || !rec.bub.animate || !motion?.visibleAndFocused() || motion.reduced()) return;
    requestAnimationFrame(() => {
      const to = rec.bub.offsetHeight, from = Math.min(tall, to + 240);
      if (from <= to) return;
      const timing = { duration: motion.ms("--dur-slide", 280), easing: motion.EASE_OUT };
      rec.bub.animate([{ height: `${from}px`, marginBottom: `${to - from}px` }, { height: `${to}px`, marginBottom: "0px" }], timing);
      rec.md.animate([{ opacity: 0 }, { opacity: 1 }], timing);
    });
  }
  // Puts a task's steps with the message that answers it. A task that ended with only a notice, or has not
  // started, keeps them under its dispatch.
  function place(flow, host) {
    const kind = host?.message.kind;
    const home = ["typing", "reply"].includes(kind) ? host : flow.rec;
    const parent = kind === "typing" ? home.bub : home.el;
    if (flow.parent !== parent) {
      // A desk's next turn types in the same bubble: leave it as it was, and take out steps nobody moved on.
      cover(flow, false);
      if (home.execution?.parentNode === parent) home.execution.remove();
      home.execution = flow.section;
      flow.parent = parent;
      parent.append(flow.section);
    }
    flow.host = home;
    if (flow.answer !== kind) {
      flow.answer = kind;
      flow.stale = true;
    }
    if (kind === "typing" && flow.auto == null) {
      flow.auto = flow.open = true;
      flow.show();
    }
    if (flow.auto && ["reply", "notice"].includes(kind)) {
      // Only what the reader opened stays open.
      flow.auto = flow.open = false;
      flow.show();
      if (kind === "reply") {
        const was = flow.was, now = home.el.getBoundingClientRect(), view = el.tl.getBoundingClientRect();
        // A reader inside the steps lands on the result; one further down stays where they are.
        if (was && was.top < view.top) el.tl.scrollTop += was.bottom <= view.top ? now.bottom - was.bottom : now.top - view.top - 12;
        shrink(home, flow.tall);
      }
    }
    if (flow.open && flow.stale && flow.snapshot) paint(flow);
  }
  function sync(rec, m) {
    if (m.kind === "reply") {
      const flow = state.nodes.get(m.reply_to)?.flow;
      if (flow?.auto && flow.answer === "typing") flow.was = flow.host.el.getBoundingClientRect();
      return;
    }
    if (m.kind !== "prompt" || !taskKey(m) || m.thread?.kind !== "desk" || ![m.task_id, m.conversation].every(id => /^[\w-]{1,64}$/.test(id))) return;
    let flow = rec.flow;
    if (!flow) {
      const toggle = h("button", { type: "button" });
      const heading = h("div", { "data-kind": "round" }, L("正在读取…", "Loading…"));
      const list = h("div.execution-flow", {}, heading);
      const section = h("section.execution", {}, toggle, list);
      rec.el.append(section);
      // `auto` until the reader folds or unfolds it: null before the task runs, true while it does, then false.
      flow = rec.flow = { rec, auto: null, section, parent: rec.el, host: rec, list, heading, scope: state.scopeKey, group: state.selected, nodes: new Map(),
        cid: m.conversation, tid: m.task_id, key: taskKey(m), open: false };
      rec.execution = section;
      const show = flow.show = () => {
        toggle.hidden = Boolean(flow.auto);
        list.hidden = !flow.open;
        toggle.setAttribute("aria-expanded", String(flow.open));
        setText(toggle, flow.open ? L("收起执行过程", "Hide execution") : L("查看执行过程", "View execution"));
        if (flow.open) { active.add(flow); read(flow); }
        else stop(flow);
      };
      toggle.onclick = () => {
        flow.auto = false;
        flow.open = !flow.open;
        show();
        if (flow.open && flow.snapshot) flow.stale ? paint(flow) : cover(flow, true);
      };
      show();
    }
    flow.scope = state.scopeKey;
    if (flow.open) active.add(flow);
  }
  function refresh() {
    const answers = new Map();
    for (const rec of state.nodes.values()) {
      const kind = rec.message?.kind, id = rec.message?.reply_to;
      if (!id || !["typing", "reply", "notice"].includes(kind)) continue;
      // A failed run's partial answer comes with a notice; the answer is the one with a bubble.
      if (kind === "reply" || !answers.has(id)) answers.set(id, rec);
    }
    for (const rec of [...state.nodes.values()]) if (rec.flow) place(rec.flow, answers.get(rec.id));
    for (const flow of active) {
      if (!flow.list.isConnected || flow.scope !== state.scopeKey || flow.group !== state.selected || !state.convVisible) stop(flow);
      else {
        if (flow.snapshot) cover(flow, true);
        if (!document.hidden) read(flow);
      }
    }
  }
  globalThis.addEventListener?.("pagehide", clear);
  return { sync, clear, refresh, merge, rows };
})();
