"use strict";
// The task snapshot and file cursor advance independently. Only mounted tasks that run or are unfolded poll.
// While a task runs its record feeds the member's bubble (drawTyping): the latest step and the words. The whole of it
// is folded under that bubble, then under the result. A finished task that left no record offers nothing to unfold.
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

  const running = flow => flow.answer === "typing";
  // What happened, without the marks that say nothing to a reader.
  function events(flow) {
    const { snapshot } = flow;
    const result = [...flow.items.values()].filter(e => e.kind !== "gap" && !["executing", "finished"].includes(e.data.phase));
    if (!flow.finished && snapshot?.phase && !result.some(e => e.data.phase === snapshot.phase))
      result.push({ kind: "phase", item_id: "phase:current", state: "waiting", at: result.at(-1)?.at,
        data: { phase: snapshot.phase, pending_asks: snapshot.pending_asks } });
    return result;
  }
  // For the bubble of a running member: its steps in the order they began, and what it wrote between them.
  function live(rec) {
    const flow = rec.source;
    if (!flow?.items || flow.rec.id !== rec.message.reply_to) return null;
    const steps = [], said = [];
    for (const e of events(flow)) {
      if (e.kind === "assistant") {
        if (e.data.text?.trim()) said.push({ id: e.item_id, text: e.data.text });
      } else if (e.kind !== "usage") steps.push({ id: e.item_id, text: stepText(e), state: e.state, at: e.at, ms: e.data.duration_ms });
    }
    return { steps, said };
  }
  function stepText(e) {
    if (e.kind === "thinking") return e.state === "running" ? L("思考中", "Thinking") : L("思考", "Thought");
    return e.kind === "tool" ? [toolName(e.data), e.state !== "running" && e.state !== "succeeded" && status(e.state)].filter(Boolean).join(" · ") : label(e);
  }

  function rows(flow) {
    const snapshot = flow.snapshot, live = running(flow);
    // Words that stream in the bubble above are not repeated here.
    const result = events(flow).filter(e => !live || e.kind !== "assistant");
    const last = result.findLast(e => e.kind === "assistant");
    const final = snapshot.final;
    const said = last?.data.text?.trim(), told = final?.output?.trim();
    // The answer above tells the result already.
    if (said && told && (final.truncated ? flow.answer === "reply" && said.startsWith(told.slice(0, 200)) : said === told)) result.splice(result.indexOf(last), 1);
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
  const toolName = d => d.name || ({ command: L("命令", "Command"), mcp: "MCP", search: L("搜索", "Search"), file: L("文件", "File") })[d.category] || L("工具", "Tool");
  function toolText(e) {
    const d = e.data;
    return [toolName(d), status(e.state), d.exit_code != null && L(`退出码 ${d.exit_code}`, `Exit ${d.exit_code}`),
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

  // Nothing is shown twice: steps that hang under their dispatch stand in for the messages they repeat.
  function cover(flow, on) {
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
  // The unfolded record. Returns how many entries are new to a reader who had it open.
  function list(flow) {
    const visible = rows(flow), count = flow.nodes.size;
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
    setText(flow.heading, [L(`第 ${turn} 轮`, `Turn ${turn}`), status(flow.snapshot.status), !children.length && L("还没有记录", "Nothing recorded yet")].filter(Boolean).join(" · "));
    reconcile(flow.list, [flow.heading, ...children]);
    cover(flow, true);
    return count ? Math.max(0, children.length - count) : 0;
  }
  function paint(flow) {
    // The message the reader is being taken to comes first: steps that arrive on the way do not leave them short of it.
    const aim = state.nodes.get(state.flashId)?.el;
    const follow = nearBottom() && !aim, top = el.tl.scrollTop;
    const box = flow.host.el.getBoundingClientRect(), above = box.bottom <= el.tl.getBoundingClientRect().top;
    if (running(flow)) drawTyping(flow.host);
    flow.show();
    const read = flow.nodes.size, fresh = flow.open ? list(flow) : 0;
    if (follow && (running(flow) || (read && !flow.answer))) el.tl.scrollTop = el.tl.scrollHeight;
    else if (aim) aim.scrollIntoView({ block: "center" });
    else {
      // What comes in above the reader does not push what they read.
      const to = top + (above ? flow.host.el.getBoundingClientRect().height - box.height : 0);
      if (el.tl.scrollTop !== to) el.tl.scrollTop = to;
      if (!follow) state.unseen += fresh;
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
        flow.nodes.clear();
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
  // A running task is followed for its bubble, a finished one only while it is unfolded.
  function tend(flow) {
    if (!flow.open && !running(flow)) return stop(flow);
    active.add(flow);
    read(flow);
  }
  // Puts a task's record under the message that answers it. A task that ended with only a notice, or has not
  // started, keeps it under its dispatch.
  function place(flow, host) {
    const kind = host?.message.kind, was = flow.answer;
    const home = ["typing", "reply"].includes(kind) ? host : flow.rec;
    if (flow.host !== home) {
      // A desk's next turn types in the same bubble: take out the record nobody moved on.
      cover(flow, false);
      if (home.execution?.parentNode === home.el) home.execution.remove();
      home.execution = flow.section;
      home.el.append(flow.section);
      flow.host = home;
    }
    if (kind === was) return;
    flow.answer = kind;
    flow.show();
    if (kind === "typing") {
      home.source = flow;
      drawTyping(home);
    } else if (was === "typing" && kind === "reply" && flow.left) {
      const { box, tall } = flow.left, now = home.el.getBoundingClientRect(), view = el.tl.getBoundingClientRect();
      // A reader inside the running bubble lands on the result; one further down stays where they are.
      if (box.top < view.top) el.tl.scrollTop += box.bottom <= view.top ? now.bottom - box.bottom : now.top - view.top - 12;
      shrink(home, tall);
    }
    tend(flow);
    if (flow.open && flow.snapshot) paint(flow);
  }
  function sync(rec, m) {
    if (m.kind === "reply") {
      const flow = state.nodes.get(m.reply_to)?.flow;
      if (flow && running(flow)) flow.left = { box: flow.host.el.getBoundingClientRect(), tall: flow.host.bub.offsetHeight };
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
      flow = rec.flow = { rec, section, host: rec, list, heading, scope: state.scopeKey, group: state.selected, nodes: new Map(),
        cid: m.conversation, tid: m.task_id, key: taskKey(m), open: false };
      rec.execution = section;
      flow.show = () => {
        // Only what is there is offered: a task at work, or one that left a record.
        const offered = running(flow) || flow.rec.message.has_timeline === true || flow.items?.size > 0;
        if (!offered) flow.open = false;
        setHidden(section, !offered);
        setHidden(list, !flow.open);
        setAttr(toggle, "aria-expanded", String(flow.open));
        setText(toggle, flow.open ? L("收起执行过程", "Hide execution") : L("查看执行过程", "View execution"));
      };
      toggle.onclick = () => {
        flow.open = !flow.open;
        flow.show();
        tend(flow);
        if (flow.open && flow.snapshot) paint(flow);
        else cover(flow, false);
      };
    }
    flow.show();
    flow.scope = state.scopeKey;
    if (flow.open || running(flow)) active.add(flow);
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
  return { sync, clear, refresh, merge, rows, live };
})();
