"use strict";
// Terminals in the office (ADR-0103), laid out after herdr. Since ADR-0153 the App no longer starts,
// resumes or hands chats over to a CLI here: chats live in the host. What remains shows a terminal
// still listed by the App and lets it be ended or closed.
const ChatTerminal = (() => {
  const { h, L } = AN;
  const PREFIX = "term-";
  const t = {
    list: [],
    listGen: 0,
    since: new Map(), // terminal id -> when the office first saw it, to order the list
    terminal: new Map(), // workspace -> whether its column shows the terminal
    frames: new Map(), // terminal id -> its frame, kept so the screen survives switching
    shown: null,
    openOnce: null,
  };
  const act = (path, body = "{}") =>
    fetch(path, { method: "POST", headers: { "X-AgentNave-Action": "1", "Content-Type": "application/json" }, body });
  const folder = (p) => (p || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop() || p || "";
  const byId = (id) => t.list.find((x) => x.id === id);
  const pendingId = (group) => {
    if (typeof group !== "string" || !group.startsWith(PREFIX)) return null;
    const raw = group.slice(PREFIX.length);
    return /^\d+$/.test(raw) ? Number(raw) : null;
  };
  // The terminal whose CLI is currently in this workspace (the latest confirmed one).
  const ofWorkspace = (group) => t.list.find((x) => x.workspaces.at(-1) === group);
  const terminalOf = (group) => byId(pendingId(group)) || ofWorkspace(group);

  async function refresh() {
    const gen = ++t.listGen;
    let current;
    try {
      current = await AN.load("/app/terminal/state");
    } catch {
      return; // keep what is shown
    }
    if (gen !== t.listGen) return;
    const processes = new Map(t.list.map((x) => [x.id, x.started]));
    t.list = current.sessions;
    const now = new Date().toISOString();
    for (const x of t.list) if (!t.since.has(x.id)) t.since.set(x.id, now);
    // a frame stops reading once its process has ended, so one started in the same row needs its own
    for (const id of t.frames.keys()) {
      const x = byId(id);
      if (!x || (processes.has(id) && processes.get(id) !== x.started)) dropFrame(id);
    }
  }

  // The CLI's name, with the named account it runs as after it.
  const cliLabel = (x) => AN.cliName(x.provider) + (x.account_label ? L(`（${x.account_label}）`, ` (${x.account_label})`) : "");

  function toItemRow(x) {
    const rowId = PREFIX + x.id;
    const live = x.exit == null;
    return {
      group: rowId,
      terminal: x.id,
      has_terminal: true,
      host: x.provider,
      app: x.provider,
      boss_art_model: x.art_model || "",
      label: cliLabel(x),
      display_title: x.display_title ?? null,
      title: x.display_title || L("新 agent", "New agent"),
      status: live ? "running" : "idle",
      live,
      created: t.since.get(x.id),
      updated: t.since.get(x.id),
      project_key: x.project_key,
      project_label: x.project_label || folder(x.cwd),
      project_path: x.project_path || x.cwd,
      preview: live ? folder(x.cwd) : L("已结束", "Exited"),
      color: 0,
      desks_count: 0,
      rooms_count: 0,
      isolated_count: 0,
      exit: x.exit ?? null,
      pending_results: x.pending_results ?? 0,
      cwd: x.cwd || "",
    };
  }

  // Agents that have never confirmed a workspace, shaped like workspaces so the list places them.
  function pending() {
    return t.list
      .filter((x) => !x.workspaces?.length)
      .map((x) => toItemRow(x));
  }

  // The office of an agent that has not dispatched: its boss and nothing else yet.
  function office(group) {
    const row = pending().find((g) => g.group === group);
    if (!row) throw Object.assign(new Error("404"), { status: 404 });
    return {
      ...row,
      title: row.title,
      title_id: null,
      project: row.project_label,
      handoff: null,
      conversations: [],
      members: [],
      desks: [],
      optimized: { count: 0 },
      rooms: [],
      messages: [],
      isolated: [],
    };
  }

  // Once a fresh agent has dispatched and confirmed its workspace, follow it cleanly.
  function follow(selected) {
    if (!selected) return selected;
    const id = pendingId(selected);
    const x = id != null ? byId(id) : null;
    if (!x || !x.workspaces.length) return selected;
    const group = x.workspaces.at(-1);
    t.terminal.set(group, true);
    return group;
  }

  // A failed request says why, as the office's other actions do.
  async function reply(response) {
    const result = await response.json().catch(() => ({}));
    if (!response.ok) Actions.say(result.error || L("操作失败", "Failed"), true);
    return response.ok ? result : null;
  }

  // ---------------------------------------------------------------- the list
  // A workspace whose boss runs in a terminal here says so; an agent's row has its own menu.
  function decorate(rec, g) {
    if (!rec.term) {
      rec.term = h("span.gi-term", { "aria-hidden": "true" }, ">_");
      rec.label.after(rec.term);
    }
    const x = g.terminal != null ? byId(g.terminal) : ofWorkspace(g.group);
    rec.term.hidden = !x || x.exit != null;
    rec.term.title = L("主管在终端里运行", "Supervisor runs in a terminal");
  }
  function menu(id, e) {
    const x = byId(pendingId(id));
    if (!x) return false;
    Actions.openMenu(e, [
      { label: L("打开", "Open"), run: () => go(`/chat/${id}`) },
      { label: L("结束终端", "End terminal"), danger: true, run: () => close(x.id) },
    ]);
    return true;
  }
  function hasRunningMembers(x) {
    const ws = x?.workspaces?.at(-1);
    if (!ws) return false;
    if (state.chat?.group === ws && Array.isArray(state.chat.desks)) {
      if (state.chat.desks.some((d) => AN.activities?.(d).some((a) => a.status === "running"))) return true;
    }
    return state.groupsData?.find((g) => g.group === ws)?.status === "running";
  }
  async function confirmStop(x) {
    // Ending skips the question only for a terminal whose CLI has already exited; a live new agent
    // that has dispatched nothing cannot be reconnected afterwards.
    if (x && x.exit != null) return true;

    const running = x ? hasRunningMembers(x) : false;

    const reasons = [];
    if (x) {
      if (!x.workspaces?.length) {
        reasons.push(h("p.act-note", {}, L(
          "这个新 agent 还没有派过活，结束终端后不能在 App 里续接这段对话。",
          "This new agent has not dispatched any work yet; ending the terminal means it cannot be resumed from the App.",
        )));
      } else {
        reasons.push(h("p.act-note", {}, L(
          "App 不再在内嵌终端里新开或续接聊天，结束后请在宿主里继续这段对话。",
          "The App no longer starts or resumes chats in its terminal; once ended, carry on in your host.",
        )));
      }
      if (running) {
        reasons.push(h("p.act-note.warn", {}, L(
          "这个 agent 目前仍有组员在运行任务。",
          "This agent still has members running tasks.",
        )));
      }
    }

    if (!reasons.length) return true;

    const answer = await Actions.ask({
      title: L("结束终端？", "End terminal?"),
      body: reasons,
      buttons: [
        { label: L("取消", "Cancel"), focus: true },
        { label: L("结束终端", "End terminal"), danger: true, value: "stop" },
      ],
    });
    return answer?.value === "stop";
  }
  async function close(id) {
    const closing = byId(id);
    if (closing && !(await confirmStop(closing))) return;
    if (!(await reply(await act(`/app/terminal/close?session=${id}`, "")))) return;
    const shownPending = pendingId(state.selected) === id;
    await refresh();
    if (shownPending) return go("/chat/", true);
    refreshOffice();
  }
  function refreshOffice() {
    state.listKey = null;
    state.chatKey = null;
    window.refresh();
  }

  // ---------------------------------------------------------------- the column
  const modes = h("div.dr-mode", { role: "group" });
  const toMessages = h("button", { type: "button" }, L("消息", "Messages"));
  const toTerminal = h("button", { type: "button" }, L("终端", "Terminal"));
  const stopButton = h("button.dr-stop", { type: "button" }, L("结束终端", "End terminal"));
  // Beside a desk, a room or the isolated directories the controls still belong to the boss's terminal;
  // its mark sits before them so that is never in doubt.
  const bossTag = h("span.dr-boss", { role: "img", hidden: true });
  const box = h("div.dr-term");
  modes.append(toMessages, toTerminal);
  const modeThumb = globalThis.ANMotion?.attachThumb?.(modes, '[aria-pressed="true"]');
  // Right of 「‹ 全部」, which comes and goes: the header is right-aligned, so these stay put.
  el.drAll.after(modes, stopButton);
  modes.before(bossTag);
  el.tl.after(box);
  const switchTo = (on) => () => {
    if (!state.loaded) return;
    t.terminal.set(state.loaded, on);
    if (state.chat && typeof renderAll === "function") {
      renderAll(state.chat);
      if (on && t.shown != null) focusFrame(t.shown);
    } else {
      column(state.loaded);
    }
  };
  toMessages.addEventListener("click", switchTo(false));
  toTerminal.addEventListener("click", switchTo(true));
  stopButton.addEventListener("click", () => {
    const x = byId(t.owned);
    if (x) void close(x.id);
  });

  function frame(id) {
    let f = t.frames.get(id);
    if (!f) {
      f = h("iframe.dr-term-frame", { src: AN.href(`/terminal/?session=${id}`), title: L("终端", "Terminal") });
      t.frames.set(id, f);
      box.append(f);
    }
    return f;
  }
  function dropFrame(id) {
    t.frames.get(id)?.remove();
    t.frames.delete(id);
    if (t.shown === id) t.shown = null;
  }
  function focusFrame(id) {
    const f = t.frames.get(id);
    if (!f) return;
    const origin = location.origin === "null" ? "*" : location.origin;
    const notify = () => {
      f.focus?.({ preventScroll: true });
      f.contentWindow?.postMessage({ type: "agentnave:terminal", action: "shown" }, origin);
    };
    if (f.dataset.loaded) requestAnimationFrame(notify);
    else f.addEventListener("load", () => { f.dataset.loaded = "1"; notify(); }, { once: true });
  }
  function usesTermWidth(group) {
    if (!group) return false;
    return Boolean(byId(pendingId(group)) || ofWorkspace(group));
  }
  function stateFor(group) {
    const x = terminalOf(group);
    const on = t.terminal.get(group) ?? true;
    const term = x && on ? x : null;
    return { x, on, term, hasWidth: usesTermWidth(group) };
  }
  // The stop button names whose terminal it acts on, and the boss's mark stands before the controls
  // whenever the drawer is about something else than the boss.
  function describeControls(x, action) {
    const name = L("主管", "Supervisor");
    const bossHost = x?.provider || null;
    const cliText = x ? cliLabel(x) : (bossHost ? AN.cliName(bossHost) : "");
    const who = cliText ? L(`${name}（${cliText}）`, `${name} (${cliText})`) : name;
    const label = action ? L(`${action[0]}${who}的终端`, `${action[1]} ${who} terminal`) : stopButton.textContent;
    setAttr(stopButton, "title", label);
    setAttr(stopButton, "aria-label", label);
    const kind = typeof state !== "undefined" ? state?.drawer?.kind : null;
    const aside = Boolean(bossHost) && ["desk", "room", "channel", "isolated"].includes(kind) && !(el.drawer?.classList?.contains?.("term-mode"));
    bossTag.hidden = !aside || (modes.hidden && stopButton.hidden);
    if (bossTag.hidden) return;
    const tip = L(`右侧的终端操作属于 ${who}`, `The terminal controls at right belong to ${who}`);
    setAttr(bossTag, "title", tip);
    setAttr(bossTag, "aria-label", tip);
    if (bossTag.dataset.key !== bossHost) {
      bossTag.dataset.key = bossHost;
      bossTag.replaceChildren(AN.hostTile(bossHost));
    }
  }
  // The office's terminal `x`, shown in place of the messages when `on`. The switch and the stop
  // button depend only on the terminal, never on which side is showing, so neither moves.
  function show(x, on, group = state?.loaded, view = null) {
    const wasTerm = Boolean(el.drawer?.classList?.contains?.("term-mode"));
    const term = view ? view.term : (x && on ? x : null);
    const hasWidth = view ? view.hasWidth : (group ? usesTermWidth(group) : Boolean(x));
    el.drawer.classList.toggle("has-term", hasWidth);
    if (el.app?.dataset) el.app.dataset.hasTerm = hasWidth ? "1" : "0";
    el.drawer.classList.toggle("term-mode", !!term);
    modes.hidden = !x;
    // One place for the terminal's action: end it while it runs, close it once it ended. Chats
    // are no longer started, resumed or handed over here (ADR-0153).
    const ended = x?.exit != null;
    t.owned = x?.id ?? null;
    stopButton.hidden = !x;
    stopButton.disabled = false;
    stopButton.classList.remove("start");
    setText(stopButton, ended ? L("关闭终端", "Close terminal") : L("结束终端", "End terminal"));
    const action = ended ? ["关闭", "Close"] : ["结束", "End"];
    describeControls(x, action);
    setAttr(toMessages, "aria-pressed", term ? "false" : "true");
    setAttr(toTerminal, "aria-pressed", term ? "true" : "false");
    modeThumb?.sync(false);
    for (const [id, f] of t.frames) f.hidden = !term || id !== term.id;
    if (!term) {
      t.shown = null;
      if (wasTerm) {
        if (typeof measureAll === "function") measureAll();
        else if (typeof applyFolds === "function" && typeof state !== "undefined" && state?.nodes)
          applyFolds([...state.nodes.values()].filter((rec) => rec.dirty));
      }
      return;
    }
    frame(term.id);
    el.drIco.dataset.key = `term:${term.provider}`;
    el.drIco.replaceChildren(AN.hostTile(term.provider));
    setText(el.drTitle, L("主管", "Supervisor"));
    const cli = cliLabel(term);
    const subText = term.pending_results
      ? L(`${term.pending_results} 项结果待主管收取`, `${term.pending_results} results waiting for the supervisor`)
      : term.exit == null
        ? cli
        : L(`${cli} · 已结束`, `${cli} · Exited`);
    setText(el.drSub, subText);
    setAttr(el.drSub, "title", term.cwd || null);
    el.drAll.hidden = true;
    setAttr(el.drawer, "aria-label", L("主管终端", "Supervisor terminal"));
    if (t.shown !== term.id) {
      t.shown = term.id;
      focusFrame(term.id);
    }
  }
  // There is only one PTY in this workspace, owned by the supervisor. Member output
  // comes from the live snapshot. Never bind its controls or stdin to that PTY.
  let outputMode = "", outputTarget = null;
  function setOutput(mode) {
    outputMode = mode;
    const wide = mode === "wide";
    el.drawer.classList.toggle("member-wide", wide);
    el.drawer.classList.toggle("member-only", mode === "only");
    el.memberTerminal.hidden = !mode;
    for (const button of el.channels.querySelectorAll("[data-output]"))
      setAttr(button, "aria-pressed", String(button.dataset.output === mode));
  }
  function memberControls(nav) {
    for (const [mode, label] of [["only", L("终端", "Output")], ["wide", L("并排", "Split")]]) {
      const button = h("button", { type: "button", "data-output": mode, "aria-pressed": String(outputMode === mode) }, label);
      button.onclick = () => {
        setOutput(mode === outputMode ? "" : mode);
        measureAll();
      };
      nav.append(button);
    }
  }
  function memberOutput(ctx, desk) {
    const { group } = ctx.c, { kind } = state.drawer;
    const previous = outputTarget;
    const reset = !desk || !previous || previous.group !== group || previous.kind !== kind ||
      (ctx.aliases.get(previous.key) || previous.key) !== desk.key;
    outputTarget = desk ? { group, kind, key: desk.key } : null;
    if (reset && outputMode) setOutput("");
    if (!desk) return;
    const box = el.memberTerminal;
    const tail = reset || box.scrollHeight - box.scrollTop - box.clientHeight < 48;
    const lines = [];
    for (const m of ctx.c.messages) {
      if (m.desk !== desk.key || !["typing", "notice", "reply", "approval"].includes(m.kind)) continue;
      const text = m.kind === "approval" ? approvalText(m) : m.text;
      lines.push([clock(m.time), m.doing, ...(Array.isArray(m.tools) ? m.tools : []), text, m.detail].filter(Boolean).join("\n"));
    }
    const content = lines.join("\n\n") || L("暂无输出", "No output yet");
    const title = L("实时输出", "Live output") + " · " + (desk.role || deskName(desk));
    if (reset || !box.firstChild)
      box.replaceChildren(h("b"), h("pre"));
    setText(box.firstChild, title);
    setText(box.lastChild, content);
    if (tail) box.scrollTop = box.scrollHeight;
  }
  function prepare(group) {
    const view = stateFor(group);
    el.drawer?.classList?.toggle?.("has-term", view.hasWidth);
    if (el.app?.dataset) el.app.dataset.hasTerm = view.hasWidth ? "1" : "0";
    el.drawer?.classList?.toggle?.("term-mode", !!view.term);
  }
  // After the conversation column is drawn for `group`: its terminal, shown unless the messages
  // were asked for.
  function column(group, host, app) {
    const view = stateFor(group);
    show(view.x, view.on, group, view);
  }
  function consumeOpen(group) {
    if (t.openOnce !== group) return false;
    t.openOnce = null;
    return true;
  }
  const hasTerminal = (group) => Boolean(byId(pendingId(group)) || ofWorkspace(group));
  const bossActivity = (group) => {
    const x = byId(pendingId(group)) || ofWorkspace(group);
    if (!x || x.exit != null) return null;
    const a = x.activity;
    return a === "blocked" || a === "working" || a === "idle" ? a : "unknown";
  };
  const displayState = (group) => {
    const x = terminalOf(group);
    return [x ? [x.id, x.started, x.exit != null, x.activity] : null, bossActivity(group)];
  };
  const bossOpensTerminal = (group) => {
    const agent = byId(pendingId(group));
    const workspace = ofWorkspace(group);
    return Boolean(agent || (workspace && workspace.exit == null));
  };
  // The CLI in this workspace's terminal is still running.
  const running = (group) => {
    const x = terminalOf(group);
    return Boolean(x && x.exit == null);
  };
  const showing = () => Boolean(t.shown != null && el.drawer?.classList?.contains?.("term-mode"));
  // The workspace's own terminal, running or ended (ADR-0132: either way the row offers to end it).
  const workspaceTerminalOf = (group) => ofWorkspace(group) || null;
  function openBoss() {
    if (!state.loaded) return false;
    const x = terminalOf(state.loaded);
    if (!x || !bossOpensTerminal(state.loaded)) return false;
    const alreadyShown = t.shown === x.id;
    t.terminal.set(state.loaded, true);
    state.drawer = { kind: "channel", lead: null }; // what its messages side shows, as without a terminal
    state.opener = el.boss;
    state.convOpen = true;
    if (!state.convPeek && typeof setCollapsed === "function") setCollapsed(false);
    if (state.chat && typeof renderAll === "function") renderAll(state.chat);
    else show(x, true);
    if (alreadyShown) focusFrame(x.id);
    return true;
  }
  // Opening a desk, a room or everything is asking to read: the column turns to the messages.
  function readMessages(on = false) {
    if (state.loaded) t.terminal.set(state.loaded, Boolean(on));
  }
  // Theme and language changes reach the frames as they reach settings.
  addEventListener("agentnave:preferences", (event) => {
    for (const f of t.frames.values())
      f.contentWindow?.postMessage({ type: "agentnave:terminal", action: "preferences", general: event.data || event.detail }, location.origin === "null" ? "*" : location.origin);
  });
  addEventListener("message", (event) => {
    const msg = event.data;
    if (!msg || msg.type !== "agentnave:terminal" || msg.action !== "exited") return;
    const x = byId(msg.session);
    if (x) {
      if (x.exit == null) x.exit = msg.code ?? 0;
      const current = state.loaded && terminalOf(state.loaded)?.id === x.id;
      if (current) column(state.loaded, state.chat?.host, state.chat?.app);
    }
    void refresh().then(() => refreshOffice());
  });

  return {
    refresh, all: () => t.list, pending, follow, pendingId, decorate,
    menu, prepare, column, office, readMessages, consumeOpen, hasTerminal, memberControls, memberOutput,
    displayState, bossOpensTerminal, bossActivity, running, showing, workspaceTerminalOf,
    openBoss, close,
  };
})();
