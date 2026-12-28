"use strict";
// Each mounted desk task keeps a single flow keyed by conversation/task id.
// Running tasks stream their latest step (one rolling line) and intermediate text into the typing bubble.
// Finished tasks show their intermediate text above a divider inside the same bubble, fetched on demand
// only when the bubble enters the conversation viewport.
globalThis.ChatTimeline = (() => {
  const flows = new Map();
  const active = new Set();
  const observed = new WeakMap();
  let observer = null;
  let scrollHost = null;
  let lastScope = null;
  let lastGroup = null;
  const settled = (s) => s && !["running", "pending"].includes(s.status);
  const validId = (id) => typeof id === "string" && /^[\w-]{1,64}$/.test(id);
  const taskRef = (m, prompts) => {
    if (!m) return null;
    // What woke a lead has no bubble of its own in their list.
    const prompt = m.reply_to ? prompts?.get(m.reply_to) || state.nodes.get(m.reply_to)?.message || state.ctx?.channels?.byId.get(m.reply_to) : null;
    const thread = m.thread?.kind || prompt?.thread?.kind;
    if (thread !== "desk") return null;
    const cid = m.conversation || prompt?.conversation;
    const tid = m.task_id || prompt?.task_id;
    if (!validId(cid) || !validId(tid)) return null;
    return {
      cid,
      tid,
      key: `${cid}/${tid}`,
      recorded: m.has_timeline === true || prompt?.has_timeline === true,
    };
  };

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

  const running = (flow) => flow.answer === "typing";

  function events(flow) {
    const { snapshot } = flow;
    const result = [...(flow.items?.values() || [])].filter(
      (e) => e.kind !== "gap" && !["executing", "finished"].includes(e.data?.phase),
    );
    if (!flow.finished && snapshot?.phase && !result.some((e) => e.data?.phase === snapshot.phase)) {
      result.push({
        kind: "phase",
        item_id: "phase:current",
        state: "waiting",
        at: result.at(-1)?.at,
        data: { phase: snapshot.phase, pending_asks: snapshot.pending_asks },
      });
    }
    return result;
  }

  function status(value) {
    return (
      {
        running: L("执行中", "Running"),
        waiting: L("等待中", "Waiting"),
        succeeded: L("完成", "Done"),
        failed: L("失败", "Failed"),
        cancelled: L("已取消", "Cancelled"),
        interrupted: L("已中断", "Interrupted"),
        blocked: L("受阻", "Blocked"),
        pending: L("排队中", "Queued"),
        unknown: L("结果未知", "Unknown"),
      }[value] || ""
    );
  }
  const toolName = (d) =>
    d.name ||
    ({ command: L("命令", "Command"), mcp: "MCP", search: L("搜索", "Search"), file: L("文件", "File") })[d.category] ||
    L("工具", "Tool");
  function stepLabel(e) {
    const d = e.data || {};
    switch (e.kind) {
      case "thinking":
        return e.state === "running" ? L("思考中", "Thinking") : L("思考", "Thought");
      case "tool":
        return [toolName(d), e.state !== "running" && e.state !== "succeeded" && status(e.state)].filter(Boolean).join(" · ");
      case "file":
        return [
          ({ add: L("新增", "Added"), delete: L("删除", "Deleted"), update: L("修改", "Updated"), read: L("读取", "Read"), write: L("写入", "Written"), rename: L("重命名", "Renamed") })[d.action] || L("文件", "File"),
          d.path,
        ]
          .filter(Boolean)
          .join(" · ");
      case "plan":
        return L("计划", "Plan") + " · " + (d.title || status(e.state));
      case "phase":
        return (
          ({
            waiting_children: L("等待下级回报", "Waiting for reports"),
            processing_updates: L("处理下级回报", "Processing reports"),
            waiting_answer: L("等待答复", "Waiting for an answer"),
          }[d.phase] || L("阶段更新", "Phase update")) +
          (d.pending_asks ? L(` · ${d.pending_asks} 项待答复`, ` · ${d.pending_asks} pending`) : "")
        );
      case "error":
        return d.code === "retrying" ? L("客户端正在重试", "Client retrying") : L("客户端报告错误", "Client reported an error");
      default:
        return "";
    }
  }

  // A lead who waits for reports or works through them is at work: only what somebody has to answer asks for attention.
  const asks = ({ state, data }) => state === "waiting" && !(["waiting_children", "processing_updates"].includes(data?.phase) && !data.pending_asks);

  // For a running member's bubble: its steps in order, and intermediate text written between them.
  function live(rec) {
    const flow = rec.source;
    const ref = taskRef(rec.message);
    if (!flow?.items || flow.host !== rec || (ref && flow.key !== ref.key)) return null;
    const steps = [];
    const said = [];
    for (const e of events(flow)) {
      if (e.kind === "assistant") {
        if (e.data.text?.trim()) said.push({ id: e.item_id, text: e.data.text, at: e.at || "" });
      } else if (e.kind !== "usage") {
        const text = stepLabel(e);
        if (text) steps.push({ id: e.item_id, text, state: e.state, asks: asks(e), at: e.at, ms: e.data.duration_ms });
      }
    }
    return { steps, said };
  }

  // Intermediate text for a finished bubble, deduplicating the final segment when it repeats the reply.
  // Carries `said.finalAt`: the deduplicated final entry's `at`, or the message's own time when progress exists.
  function progress(flow, rec) {
    const said = [];
    said.finalAt = "";
    if (!flow?.items) return said;
    for (const e of flow.items.values()) {
      if (e.kind === "assistant" && e.data?.text?.trim()) {
        said.push({ id: e.item_id, text: e.data.text, at: e.at || "" });
      }
    }
    if (!said.length) return said;
    if (rec?.kind === "reply") {
      const m = rec.message;
      const cached = typeof cachedMessage === "function" ? cachedMessage(rec) : undefined;
      const finalText = cached ?? m?.text ?? flow.snapshot?.final?.output ?? "";
      const told = String(finalText || "").trim();
      if (told) {
        const last = said.at(-1).text.trim();
        const truncated = cached === undefined && Boolean(m?.truncated || flow.snapshot?.final?.truncated);
        const same = last === told || (truncated && told.length >= 200 && last.startsWith(told.slice(0, 200)));
        if (same) said.finalAt = said.pop().at || "";
      }
      if (!said.finalAt && said.length) said.finalAt = m?.time || "";
    }
    return said;
  }

  function drawProgress(rec, flow) {
    if (!rec?.progress || !rec?.divider) return false;
    const said = progress(flow, rec);
    const finalAt = rec?.kind === "reply" ? (said.finalAt || "") : "";
    const key = JSON.stringify([finalAt, ...said.map((item) => [item.id, item.text, item.at || ""])]);
    if (rec.progressKey === key) return false;
    rec.progressKey = key;
    if (!said.length) {
      rec.progress.replaceChildren();
      rec.progressParts = new Map();
      setHidden(rec.progress, true);
      setHidden(rec.divider, true);
      rec.bub?.classList?.remove?.("has-progress");
      rec.progress.classList?.remove?.("fold");
      rec.md?.classList?.remove?.("fold");
      rec.detail?.classList?.remove?.("fold");
      if (rec.kind === "notice") {
        rec.el.classList?.remove?.("has-progress");
        if (rec.more) setHidden(rec.more, true);
      }
    } else {
      const was = rec.progressParts || new Map();
      rec.progressParts = new Map(
        said.map(({ id, text, at }) => {
          const part = was.get(id) || { el: h("div.md") };
          const textChanged = part.text !== text;
          if (textChanged) renderMarkdown(part.el, text);
          if (textChanged || part.at !== (at || "")) {
            if (typeof applySegTime === "function") applySegTime(part.el, at, text, part);
          }
          return [id, Object.assign(part, { text, at: at || "" })];
        }),
      );
      reconcile(
        rec.progress,
        [...rec.progressParts.values()].map((part) => part.el),
      );
      setHidden(rec.progress, false);
      setHidden(rec.divider, false);
      rec.bub?.classList?.add?.("has-progress");
      rec.bub?.classList?.remove?.("fold");
      if (rec.kind === "notice") rec.el.classList?.add?.("has-progress");
    }
    rec.finalAt = finalAt;
    if (
      rec.kind === "reply" &&
      rec.md &&
      !rec.summary &&
      !(typeof isBoss === "function" && isBoss(rec.message)) &&
      !(typeof isUser === "function" && isUser(rec.message)) &&
      !(typeof reportOf === "function" && reportOf(rec.message))
    ) {
      if (typeof applySegTime === "function") applySegTime(rec.md, finalAt, rec.text, rec, "finalTimeEl");
    }
    rec.dirty = true;
    if (typeof applyFolds === "function") applyFolds([rec]);
    return true;
  }

  function ensureObserver() {
    if (observer || typeof IntersectionObserver !== "function" || !el.tl) return observer;
    try {
      observer = new IntersectionObserver(
        (entries) => {
          for (const entry of entries) {
            if (!entry.isIntersecting) continue;
            const flow = observed.get(entry.target);
            if (!flow || flow.scope !== state.scopeKey || flow.group !== state.selected || !state.convVisible) continue;
            flow.visible = true;
            observer?.unobserve(entry.target);
            observed.delete(entry.target);
            tend(flow);
          }
        },
        { root: el.tl, rootMargin: "120px 0px" },
      );
    } catch {
      observer = null;
    }
    return observer;
  }

  function inView(node) {
    const box = node?.getBoundingClientRect?.();
    const view = el.tl?.getBoundingClientRect?.();
    if (!box || !view) return false;
    const viewHeight = view.bottom > view.top ? view.bottom - view.top : el.tl?.clientHeight || 0;
    if (viewHeight <= 0) return true;
    const top = view.top - 120;
    const bottom = view.top + viewHeight + 120;
    return box.bottom >= top && box.top <= bottom;
  }

  function checkVisible() {
    if (observer || !state.convVisible) return;
    for (const flow of flows.values()) {
      if (running(flow) || flow.visible || flow.done || flow.failed || !flow.recorded) continue;
      if (flow.host?.el?.isConnected && inView(flow.host.el)) {
        flow.visible = true;
        tend(flow);
      }
    }
  }

  function ensureScrollFallback() {
    if (observer || scrollHost === el.tl || !el.tl?.addEventListener) return;
    scrollHost = el.tl;
    el.tl.addEventListener("scroll", checkVisible, { passive: true });
  }

  function watchVisibility(flow) {
    const target = flow.host?.el;
    if (!target || flow.visible || flow.done || flow.failed || !flow.recorded) return;
    const io = ensureObserver();
    if (io) {
      if (observed.get(target) !== flow) {
        observed.set(target, flow);
        io.observe(target);
      }
    } else {
      ensureScrollFallback();
      if (inView(target)) {
        flow.visible = true;
        tend(flow);
      }
    }
  }

  function unwatch(target) {
    if (!target || !observed.has(target)) return;
    observer?.unobserve(target);
    observed.delete(target);
  }

  function paint(flow) {
    const aim = state.nodes.get(state.flashId)?.el;
    const follow = nearBottom() && !aim;
    const top = el.tl.scrollTop;
    const hostEl = flow.host?.el;
    const box = hostEl?.getBoundingClientRect?.();
    const viewTop = el.tl?.getBoundingClientRect?.().top ?? 0;
    const above = box && box.bottom <= viewTop;
    if (running(flow)) drawTyping(flow.host);
    else if (flow.host) drawProgress(flow.host, flow);
    if (follow) el.tl.scrollTop = el.tl.scrollHeight;
    else if (aim) aim.scrollIntoView({ block: "center" });
    else if (box) {
      // Content arriving above what the reader looks at keeps their scroll position steady.
      const to = top + (above ? hostEl.getBoundingClientRect().height - box.height : 0);
      if (el.tl.scrollTop !== to) el.tl.scrollTop = to;
    }
    updateJump();
  }

  function stop(flow) {
    active.delete(flow);
    flow.controller?.abort();
    flow.controller = null;
    unwatch(flow.host?.el);
  }

  function clear() {
    for (const flow of flows.values()) stop(flow);
    for (const flow of active) stop(flow);
    flows.clear();
    active.clear();
    observer?.disconnect();
    observer = null;
    lastScope = null;
    lastGroup = null;
  }

  function current(flow, ctrl) {
    return (
      flow.controller === ctrl &&
      active.has(flow) &&
      flow.host?.el?.isConnected &&
      flow.scope === state.scopeKey &&
      state.selected === flow.group
    );
  }

  async function read(flow) {
    if (flow.controller || flow.done || flow.failed || !active.has(flow)) return;
    const ctrl = (flow.controller = new AbortController());
    try {
      do {
        const suffix = flow.cursor ? `/after/${encodeURIComponent(flow.cursor)}` : "";
        const page = await AN.fetchJson(`/app/conversations/${flow.cid}/timeline/${flow.tid}${suffix}`, {
          signal: ctrl.signal,
        });
        if (!current(flow, ctrl)) return;
        if (page.v !== 1 || page.task_id !== flow.tid || page.conversation_id !== flow.cid || !page.snapshot)
          throw Error("timeline");
        if (page.has_more && (!page.cursor || page.cursor === flow.cursor)) throw Error("cursor");
        const changed =
          flow.dirty ||
          page.reset ||
          !flow.snapshot ||
          page.events.length ||
          Boolean(page.incomplete || flow.gap) !== flow.incomplete ||
          JSON.stringify(page.snapshot) !== JSON.stringify(flow.snapshot);
        merge(flow, page);
        flow.dirty = changed;
        if (!page.has_more) {
          if (flow.dirty) paint(flow);
          flow.dirty = false;
          // A lead may save its result before its wait for children ends.
          // Only settle on missing when the server snapshot itself is settled, so a stale
          // running-phase missing response never suppresses a newly flushed finished record.
          flow.done =
            settled(page.snapshot) &&
            (page.missing || flow.finished || !page.snapshot.waiting_for_children);
          if (flow.done) active.delete(flow);
          break;
        }
        await new Promise((resolve) => setTimeout(resolve, 0));
      } while (current(flow, ctrl));
    } catch {
      if (current(flow, ctrl)) {
        if (!running(flow)) {
          flow.failed = true;
          active.delete(flow);
        }
      }
    } finally {
      if (flow.controller === ctrl) flow.controller = null;
    }
  }

  function tend(flow) {
    if (running(flow)) {
      active.add(flow);
      read(flow);
      return;
    }
    if (flow.recorded && flow.visible && !flow.done && !flow.failed) {
      active.add(flow);
      read(flow);
      return;
    }
    active.delete(flow);
  }

  function place(flow, host) {
    const kind = host.message.kind;
    const was = flow.answer;
    const prevHost = flow.host;
    if (prevHost && prevHost !== host) {
      unwatch(prevHost.el);
      if (prevHost.source === flow) prevHost.source = null;
    }
    flow.host = host;
    flow.answer = kind;
    if (kind === "typing") {
      host.source = flow;
      flow.visible = true;
      drawTyping(host);
    } else {
      // Render any already-loaded intermediate text synchronously so running -> finished never flashes.
      if (flow.items?.size) drawProgress(host, flow);
      if (was === "typing") {
        flow.visible = true;
        if (flow.controller) {
          flow.controller.abort();
          flow.controller = null;
        }
        if (flow.left) {
          const { box } = flow.left;
          flow.left = null;
          const now = host.el.getBoundingClientRect?.();
          const view = el.tl.getBoundingClientRect?.();
          if (box && now && view && box.top < view.top) {
            el.tl.scrollTop += box.bottom <= view.top ? now.bottom - box.bottom : now.top - view.top - 12;
          }
        }
        if (!flow.finished) flow.done = false;
      } else if (flow.recorded && !flow.done && !flow.failed && !flow.visible) {
        watchVisibility(flow);
      }
    }
    tend(flow);
  }

  function sync(rec, m) {
    if (m.kind === "typing") {
      const ref = taskRef(m);
      if (rec.source && (!ref || rec.source.key !== ref.key)) rec.source = null;
      return;
    }
    if (m.kind === "reply" || m.kind === "notice") {
      const ref = taskRef(m);
      const flow = ref && flows.get(ref.key);
      if (flow && running(flow) && flow.host?.el) {
        flow.left = { box: flow.host.el.getBoundingClientRect?.() };
      }
    }
  }

  function syncBody(rec) {
    const ref = taskRef(rec?.message);
    const flow = ref && flows.get(ref.key);
    if (flow && flow.host === rec && flow.items?.size) drawProgress(rec, flow);
  }

  function refresh() {
    if (!state.convVisible || !["channel", "desk"].includes(state.drawer?.kind)) {
      clear();
      return;
    }
    if (flows.size && (lastScope !== state.scopeKey || lastGroup !== state.selected)) {
      clear();
    }
    lastScope = state.scopeKey;
    lastGroup = state.selected;
    const prompts = new Map();
    for (const rec of state.nodes.values()) {
      if (rec.message?.kind === "prompt") prompts.set(rec.id, rec.message);
    }
    const hosts = new Map();
    const rank = { notice: 1, reply: 2, typing: 3 };
    for (const rec of state.nodes.values()) {
      const m = rec.message;
      if (!m || !rank[m.kind] || state.peers?.has(rec.id)) continue;
      const ref = taskRef(m, prompts);
      if (!ref) continue;
      const prev = hosts.get(ref.key);
      if (!prev || rank[m.kind] > rank[prev.rec.message.kind]) {
        hosts.set(ref.key, { rec, ...ref });
      }
    }
    for (const [key, flow] of [...flows.entries()]) {
      if (!hosts.has(key)) {
        stop(flow);
        flows.delete(key);
      }
    }
    for (const [key, info] of hosts) {
      let flow = flows.get(key);
      if (!flow) {
        flow = {
          key,
          cid: info.cid,
          tid: info.tid,
          scope: state.scopeKey,
          group: state.selected,
          recorded: info.recorded,
          visible: false,
          done: false,
          failed: false,
        };
        flows.set(key, flow);
      } else {
        flow.scope = state.scopeKey;
        flow.group = state.selected;
        flow.recorded = flow.recorded || info.recorded || Boolean(flow.items?.size);
      }
      place(flow, info.rec);
    }
    for (const flow of [...active]) {
      if (!flow.host?.el?.isConnected || flow.scope !== state.scopeKey || flow.group !== state.selected || !state.convVisible) {
        stop(flow);
      } else if (!document.hidden) {
        read(flow);
      }
    }
  }

  globalThis.addEventListener?.("pagehide", clear);
  return { sync, syncBody, clear, refresh, merge, live, progress };
})();
