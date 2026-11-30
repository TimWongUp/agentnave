"use strict";
// Terminals in the office (ADR-0103), laid out after herdr: a project's "+" starts a new agent, an
// installed CLI in the project's folder. Its CLI is a boss; once it dispatches, its workspace is
// listed as usual and the conversation column can show the terminal instead of the messages.
// Until then the agent is listed on its own, its terminal in that column.
const ChatTerminal = (() => {
  const { h, L } = AN;
  const PREFIX = "term-";
  // CLIs whose ended terminal can continue its chat (the App's cli_args).
  const RESUMES = new Set(["claude", "codex", "grok", "antigravity"]);
  const t = {
    list: [],
    listGen: 0,
    clis: null,
    cwd: null,
    since: new Map(), // terminal id -> when the office first saw it, to order the list
    terminal: new Map(), // workspace -> whether its column shows the terminal
    frames: new Map(), // terminal id -> its frame, kept so the screen survives switching
    shown: null,
    openOnce: null,
  };
  const TERM_FONT = '13px "SF Mono", Menlo, Monaco, Consolas, "Noto Sans Mono CJK SC", monospace';
  const CELL_HEIGHT = Math.ceil(13 * 1.3);
  const PAD_X = 24;
  const PAD_Y = 24;
  const RULER_W = 14;
  let cachedCellWidth = 0;
  function cellWidth() {
    if (cachedCellWidth > 0) return cachedCellWidth;
    try {
      const ctx = typeof document !== "undefined" ? document.createElement?.("canvas")?.getContext?.("2d") : null;
      if (ctx) {
        ctx.font = TERM_FONT;
        const w = ctx.measureText("W").width;
        if (w > 0) return (cachedCellWidth = w);
      }
    } catch { /* canvas unavailable in non-DOM tests */ }
    return 7.8;
  }
  function storedNumber(key) {
    try { return Number(localStorage.getItem(key)) || 0; } catch { return 0; }
  }
  function measureSize() {
    if (typeof window === "undefined" || typeof document === "undefined") return { cols: 100, rows: 30 };
    const vw = window.innerWidth || document.documentElement?.clientWidth || 0;
    const vh = window.innerHeight || document.documentElement?.clientHeight || 0;
    let width = box?.clientWidth > 0 && el.drawer?.classList?.contains?.("has-term") ? box.clientWidth : 0;
    if (!width && vw > 0) {
      if (vw <= 760) width = vw;
      else if (vw <= 920) width = Math.min(760, vw - 64);
      else if (vw <= 1100) width = Math.min(660, vw - 64 - 360);
      else {
        const appW = el.app?.getBoundingClientRect?.().width || vw;
        const sideW = state.sideCollapsed ? 0 : (el.app?.querySelector?.(".side")?.getBoundingClientRect?.().width || 248);
        const share = storedNumber("agentnave.office.conv.term");
        const desired = share > 0 ? Math.max(300, share * appW) : 684;
        width = Math.min(desired, appW - sideW - 350);
      }
    }
    let height = box?.clientHeight > 0 ? box.clientHeight : 0;
    if (!height) {
      const appH = el.app?.clientHeight || (vh > 48 ? vh - 48 : 0);
      const headH = el.drawer?.querySelector?.(".conv-head")?.offsetHeight || 57;
      if (appH > headH) height = appH - headH;
    }
    if (width <= PAD_X + RULER_W || height <= PAD_Y) return { cols: 100, rows: 30 };
    const cols = Math.max(20, Math.min(500, Math.floor((width - PAD_X - RULER_W) / cellWidth())));
    const rows = Math.max(5, Math.min(200, Math.floor((height - PAD_Y) / CELL_HEIGHT)));
    return { cols, rows };
  }
  const act = (path, body = "{}") =>
    fetch(path, { method: "POST", headers: { "X-AgentNave-Action": "1", "Content-Type": "application/json" }, body });
  // Grok paints its own background, so it starts in the theme the App shows.
  const light = () => document.documentElement.dataset.theme === "light";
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
    t.cwd = current.cwd;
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
      handover: null,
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

  // ---------------------------------------------------------------- new agents
  async function clis() {
    if (!t.clis) t.clis = (await AN.load("/app/terminal/clis")).clis;
    return t.clis;
  }
  // Pick a CLI to start in `cwd`, or in a folder picked first when there is none.
  async function newAgent(e, cwd, workspace = null) {
    const position = { clientX: e.clientX, clientY: e.clientY, preventDefault() {}, stopPropagation() {} };
    e.preventDefault();
    e.stopPropagation();
    const found = (await clis().catch(() => [])).filter(({ provider }) => !workspace || ["claude", "codex"].includes(provider));
    if (!found.length) {
      Actions.openMenu(position, [{ label: L("没有检测到已安装的 CLI", "No installed CLI found"), run() {} }]);
      return;
    }
    // A CLI with named accounts offers each as its own entry after the default one.
    Actions.openMenu(
      position,
      found.flatMap(({ provider, accounts }) => [
        { label: h("span.ctx-cli", {}, AN.hostTile(provider), AN.cliName(provider)), run: () => workspace ? handover(workspace, provider) : start(provider, cwd) },
        ...(accounts || []).map((account) => ({
          label: h("span.ctx-cli", {}, AN.hostTile(provider), L(`${AN.cliName(provider)}（${account.label}）`, `${AN.cliName(provider)} (${account.label})`)),
          run: () => workspace ? handover(workspace, provider, account.id) : start(provider, cwd, account.id),
        })),
      ]),
    );
  }
  // A failed request says why, as the office's other actions do.
  async function reply(response) {
    const result = await response.json().catch(() => ({}));
    if (!response.ok) Actions.say(result.error || L("操作失败", "Failed"), true);
    return response.ok ? result : null;
  }
  async function start(provider, cwd, account) {
    try {
      if (!cwd) {
        const picked = await reply(await act("/app/terminal/pick"));
        cwd = picked?.cwd;
        if (!cwd) return;
      }
      const { cols, rows } = measureSize();
      const result = await reply(await act("/app/terminal/start", JSON.stringify({ provider, account, cwd, cols, rows, light: light() })));
      if (!result) return;
      t.openOnce = PREFIX + result.session.id;
      await refresh();
      go(`/chat/${PREFIX}${result.session.id}`);
    } catch (error) {
      Actions.say(String(error?.message || error), true);
    }
  }
  async function handover(workspace, provider, account) {
    try {
      const { cols, rows } = measureSize();
      const result = await reply(await act("/app/terminal/handover", JSON.stringify({ workspace, provider, account, cols, rows, light: light() })));
      if (!result) return;
      t.openOnce = PREFIX + result.session.id;
      await refresh();
      go(`/chat/${PREFIX}${result.session.id}`);
    } catch (error) {
      Actions.say(String(error?.message || error), true);
    }
  }

  // The "+" on a project's header in the list; "other" has no folder, so one is picked. A
  // project's key is its whole path; the path it shows may be shortened.
  function headAction(rec) {
    if (!rec.add) {
      rec.add = h("span.gl-grp-add", { role: "button", tabindex: "0" }, "+");
      const run = (e) => newAgent(e, rec.section?.other ? null : rec.section?.key);
      rec.add.addEventListener("click", run);
      rec.add.addEventListener("keydown", (e) => {
        const tag = String(e.target?.tagName || "").toUpperCase();
        if (e.target?.isContentEditable || tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT") return;
        if (e.key === "Enter" || e.key === " ") run(e);
      });
      rec.el.append(rec.add);
    }
    const label = L("在这个项目里新开 agent", "New agent in this project");
    rec.add.hidden = !!rec.section?.pinned;
    rec.add.title = label;
    rec.add.setAttribute("aria-label", label);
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
    rec.term.title = L("boss 在终端里运行", "boss runs in a terminal");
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
  const canResume = (x) => Boolean(x?.workspaces?.length && RESUMES.has(x.provider));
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
    const resumable = x && canResume(x);

    const reasons = [];
    if (x) {
      if (!x.workspaces?.length) {
        reasons.push(h("p.act-note", {}, L(
          "这个新 agent 还没有派过活，结束终端后不能在 App 里续接这段对话。",
          "This new agent has not dispatched any work yet; ending the terminal means it cannot be resumed from the App.",
        )));
      } else if (!resumable) {
        reasons.push(h("p.act-note", {}, L(
          `App 暂不支持在终端里续接 ${AN.cliName(x.provider)} 的对话，结束后无法从这里接回。`,
          `The App cannot resume ${AN.cliName(x.provider)} conversations yet; once ended, it cannot be resumed here.`,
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
  async function confirmElsewhere(elsewhere) {
    const appName = elsewhere.app || L("另一个程序", "another app");
    const statusWord = elsewhere.paused ? L("已暂停", "paused") : L("运行中", "running");
    const answer = await Actions.ask({
      title: L("这段聊天正在别处打开", "This chat is open elsewhere"),
      body: [
        h("p.act-note", {}, L(`这段聊天当前正在 ${appName} 中打开（${statusWord}）。`, `This chat is currently open in ${appName} (${statusWord}).`)),
        h("p.act-note.warn", {}, L("如果原处恢复或继续运行，两边同时操作会发生冲突。", "If the original session resumes or continues, both sides will conflict.")),
      ],
      buttons: [
        { label: L("取消", "Cancel") },
        { label: L("仍然续接", "Continue anyway"), primary: true, value: "confirm" },
      ],
    });
    return answer?.value === "confirm";
  }
  async function postAttach(basePath) {
    const { cols, rows } = measureSize();
    const url = `${basePath}&light=${Number(light())}&cols=${cols}&rows=${rows}`;
    let response = await act(url, "");
    if (response.status === 409) {
      const data = await response.json().catch(() => ({}));
      if (data.elsewhere) {
        if (!(await confirmElsewhere(data.elsewhere))) return null;
        response = await act(`${url}&confirm=1`, "");
      } else {
        Actions.say(data.error || L("操作失败", "Failed"), true);
        return null;
      }
    }
    return await reply(response);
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
  // Continues the chat an ended terminal was the boss of, or starts its CLI afresh, in its place.
  async function restart(id) {
    const result = await postAttach(`/app/terminal/restart?session=${id}`);
    if (!result) return;
    await refresh();
    if (state.loaded) t.terminal.set(state.loaded, true);
    if (pendingId(state.selected) === id) {
      t.openOnce = PREFIX + result.session.id;
      return go(`/chat/${PREFIX}${result.session.id}`);
    }
    refreshOffice();
  }
  // Continues a workspace's chat in a new terminal, in the folder it ran in.
  async function resume(group) {
    const result = await postAttach(`/app/terminal/resume?workspace=${encodeURIComponent(group)}`);
    if (!result) return;
    t.terminal.set(group, true);
    await refresh();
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
  stopButton.addEventListener("click", (event) => {
    const x = byId(t.owned);
    if (t.handover) void newAgent(event, null, t.handover);
    else if (x) void (x.exit == null ? close(x.id) : restart(x.id));
    else if (t.resumable) void resume(t.resumable);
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
    const name = "boss";
    const bossHost = x?.provider || (t.resumable || t.handover ? state?.chat?.host : null);
    const cliText = x ? cliLabel(x) : (bossHost ? AN.cliName(bossHost) : "");
    const who = cliText ? L(`${name}（${cliText}）`, `${name} (${cliText})`) : name;
    const label = action ? L(`${action[0]} ${who}的终端`, `${action[1]} ${who} terminal`) : stopButton.textContent;
    setAttr(stopButton, "title", label);
    setAttr(stopButton, "aria-label", label);
    const kind = typeof state !== "undefined" ? state?.drawer?.kind : null;
    const aside = Boolean(bossHost) && ["desk", "room", "isolated"].includes(kind) && !(el.drawer?.classList?.contains?.("term-mode"));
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
    // One place for the terminal's action: end it while it runs, start/resume it once it ended.
    const ended = x?.exit != null;
    t.owned = x?.id ?? null;
    stopButton.hidden = Boolean(!x && !t.resumable && !t.handover);
    stopButton.disabled = false;
    stopButton.classList.toggle("start", !x || ended);
    const resuming = !x || (ended && x.workspaces.length && RESUMES.has(x.provider));
    const btnLabel = t.handover ? L("转交到终端", "Hand over to terminal") : resuming ? L("续接", "Resume") : ended ? L("启动", "Start") : L("结束终端", "End terminal");
    setText(stopButton, btnLabel);
    const action = t.handover ? null : resuming ? ["续接", "Resume"] : ended ? ["启动", "Start"] : ["结束", "End"];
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
    setText(el.drTitle, "boss");
    const cli = cliLabel(term);
    const subText = term.pending_results
      ? L(`${term.pending_results} 项结果待 boss 收取`, `${term.pending_results} results waiting for boss`)
      : term.exit == null
        ? cli
        : L(`${cli} · 已结束`, `${cli} · Exited`);
    setText(el.drSub, subText);
    setAttr(el.drSub, "title", term.cwd || null);
    el.drAll.hidden = true;
    setAttr(el.drawer, "aria-label", L("boss 终端", "boss terminal"));
    if (t.shown !== term.id) {
      t.shown = term.id;
      focusFrame(term.id);
    }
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
    t.handover = (!view.x || view.x.exit != null) && ["claude-desktop", "antigravity-desktop"].includes(app) ? group : null;
    t.resumable = !view.x && !t.handover && RESUMES.has(host) ? group : null;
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
    state.drawer = { kind: "all" };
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
    refresh, all: () => t.list, pending, terminalOf, follow, pendingId, headAction, decorate,
    menu, prepare, column, office, readMessages, newAgent, clis, start, consumeOpen, hasTerminal,
    displayState, bossOpensTerminal, bossActivity, running, showing, workspaceTerminalOf,
    openBoss, focusFrame, close,
  };
})();
