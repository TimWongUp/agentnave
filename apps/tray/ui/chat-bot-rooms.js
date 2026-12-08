"use strict";
// Bot rooms in the office (ADR-0144): direct and on-demand group chats with no boss. The sidebar lists
// them above the agents. An open room takes the conversation drawer: its members' states, the saved
// messages drawn as any meeting's, the native permission cards and a composer that stays usable while
// a round runs (the tray queues what is sent). Message loading reuses the office's workspace payload.
const ChatBotRooms = (() => {
  const { h, L } = AN;
  const PREFIX = "botroom-";
  const HOST = "bot-room";
  const STEWARD = "steward";
  const OFFER_DRAFT_KEY = "agentnave:bot-offer-draft";
  const INFO_MS = 10e3; // how often the bots and rooms themselves are read again
  // A seat only moves forward within a round, so a late or partial reading never flickers it back.
  const RANK = { reading: 1, working: 2, done: 3, skipped: 3, failed: 3 };
  const STAGE = {
    idle: L("待命", "Standing by"), reading: L("已读", "Read"), working: L("输入中", "Typing"),
    done: L("完成", "Done"), skipped: L("已跳过", "Skipped"), failed: L("失败", "Failed"),
  };
  const PASS = /^[\s`]*\[PASS\][\s`]*$/i;
  const r = {
    info: null, // GET /app/bots
    infoAt: 0,
    runtime: {}, // room id -> runtime
    open: null, // the room in the drawer
    drawn: "", // room and conversation whose messages are on screen
    groups: [], // every workspace of the last list, bot rooms' own included
    workspace: new Map(), // conversation id -> the workspace that holds it
    locks: new Map(), // room id -> { round, stages }
    inputs: new Map(), // room id -> unsent text
    items: new Map(), // room id -> sidebar row
    head: null,
    page: 0, // the permission card shown
    card: "", // the card on screen, kept while the reader types in it
    error: "",
    sending: false,
    answering: false,
    menu: [], // @ candidates
    picked: 0,
    dom: null,
  };

  const roomIdOf = (group) => (typeof group === "string" && group.startsWith(PREFIX) ? group.slice(PREFIX.length) : null);
  const path = (id) => `/chat/?botRoom=${encodeURIComponent(id)}`;
  const stewardEnabled = () => r.info?.steward_enabled !== false;
  const roomVisible = (room) => stewardEnabled() || !(room.bots || []).includes(STEWARD);
  const roomOf = (id) => r.info?.rooms.find((room) => room.id === id && roomVisible(room));
  const botOf = (id) => r.info?.bots.find((bot) => bot.id === id);
  const botName = (id) => botOf(id)?.name || id;
  const conversationOf = (room) => r.runtime[room.id]?.conversation_id || room.conversation_id || null;
  const kindLabel = (kind) => (kind === "direct" ? L("单聊", "Direct") : L("群聊", "Group"));
  const icon = (kind) => h("span.bot-ico", { "data-kind": kind, "aria-hidden": "true" });
  const button = (tag, attrs, run, ...kids) => {
    const node = h(tag, { type: "button", ...attrs }, ...kids);
    node.addEventListener("click", run);
    return node;
  };

  // ---------------------------------------------------------------- data
  async function update() {
    const wanted = roomIdOf(state.selected);
    if (Date.now() - r.infoAt > INFO_MS || (wanted != null && !roomOf(wanted))) {
      r.infoAt = Date.now();
      try { r.info = await AN.load("/app/bots"); } catch { /* keep what is shown */ }
    }
    if (!r.info?.rooms.length) { r.runtime = {}; return; }
    try { r.runtime = (await AN.load("/app/bots/rooms/runtime")).rooms || {}; } catch { /* keep what is shown */ }
  }
  function apply(id, runtime) {
    if (runtime) r.runtime[id] = runtime;
  }
  // The rooms' own workspaces are listed here as rooms, not again among the agents.
  function agents(groups) {
    r.groups = groups;
    return groups.filter((group) => group.host !== HOST);
  }

  // ---------------------------------------------------------------- sidebar
  const listKey = () => [stewardEnabled(), ...(r.info?.rooms || []).filter(roomVisible).map((room) => [room.id, room.title, room.kind, room.bots, r.runtime[room.id]?.running, r.runtime[room.id]?.pending_prompts?.length])];

  function item(room) {
    let rec = r.items.get(room.id);
    if (!rec) {
      rec = {
        ico: h("span.gi-host"),
        label: h("b.gi-label"),
        count: h("span.bot-members-n"),
        running: h("i.bot-running", { title: L("运行中", "Running") }),
        waiting: h("span.bot-waiting"),
      };
      rec.el = h("a.gi.bot-room-item", {}, rec.ico, h("span.gi-body", {}, h("span.gi-top", {}, rec.label, rec.count, rec.running, rec.waiting)));
      rec.el.addEventListener("click", (event) => {
        if (event.button) return;
        event.preventDefault();
        go(path(room.id));
      });
      r.items.set(room.id, rec);
    }
    const runtime = r.runtime[room.id];
    const active = Boolean(runtime?.running || runtime?.starting);
    const waiting = runtime?.pending_prompts?.length || 0;
    const on = roomIdOf(state.selected) === room.id;
    AN.setClass(rec.el, `gi bot-room-item${on ? " on" : ""}`);
    AN.setAttr(rec.el, "aria-current", on ? "true" : null);
    // the icon rail has no room for the body, so its icon carries the state
    AN.setAttr(rec.el, "data-state", waiting ? "waiting" : active ? "running" : null);
    AN.setAttr(rec.el, "href", AN.href(path(room.id)));
    AN.setAttr(rec.el, "title", `${room.title} · ${kindLabel(room.kind)}`);
    if (rec.kind !== room.kind) {
      rec.kind = room.kind;
      rec.ico.replaceChildren(icon(room.kind));
    }
    AN.setText(rec.label, room.title);
    rec.count.hidden = room.kind === "direct";
    AN.setText(rec.count, String(room.bots.length));
    rec.running.hidden = !active;
    rec.waiting.hidden = !waiting;
    AN.setText(rec.waiting, String(waiting));
    AN.setAttr(rec.waiting, "title", L(`${waiting} 个权限请求待回答`, `${waiting} permission requests waiting`));
    return rec.el;
  }

  function nodes(query = "") {
    const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const rooms = (r.info?.rooms || []).filter((room) => {
      if (!roomVisible(room)) return false;
      const text = [room.title, ...room.bots, ...room.bots.map(botName)].join(" ").toLowerCase();
      return terms.every((term) => text.includes(term));
    });
    if (!rooms.length) return [];
    if (!r.head) {
      const label = L("管理 Bot 房间", "Manage bot rooms");
      // The row is inside the section title, so the title still hides with the others in the icon rail.
      r.head = h("div.gl-sec", {}, h("div.bot-rooms-head", {}, h("span", {}, L("Bot 房间", "Bot rooms")),
        button("button.bot-rooms-add", { title: label, "aria-label": label }, () => go("/settings/#bots"), "+")));
    }
    return [r.head, ...rooms.map(item)];
  }

  // ---------------------------------------------------------------- the drawer
  function dom() {
    if (r.dom) return r.dom;
    const d = {
      bar: document.getElementById("bot-room-bar"),
      dock: document.getElementById("bot-approval-dock"),
      composer: document.getElementById("bot-composer"),
      queue: h("div.bot-queue"),
      error: h("p.bot-error", { role: "alert", hidden: true }),
      menu: h("div.bot-mentions", { role: "listbox", hidden: true }),
      input: h("textarea.bot-input", { rows: "2", "aria-label": L("消息", "Message"), placeholder: L("发消息，@ 点名", "Message, @ to mention") }),
    };
    d.send = button("button.bot-send", {}, () => void send(), L("发送", "Send"));
    d.stop = button("button.bot-stop", { hidden: true }, () => void cancel(), L("停止", "Stop"));
    d.composer.replaceChildren(d.queue, d.error, d.menu, h("div.bot-line", {}, d.input, d.send, d.stop));
    d.input.addEventListener("input", () => {
      r.inputs.set(r.open, d.input.value);
      suggest();
    });
    d.input.addEventListener("click", () => suggest());
    d.input.addEventListener("blur", () => setTimeout(closeMenu, 150));
    d.input.addEventListener("keydown", onKey);
    document.getElementById("dr-close")?.addEventListener("click", () => { if (r.open != null) go("/chat/"); });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !event.defaultPrevented && r.open != null && overlay.matches) go("/chat/");
    });
    return (r.dom = d);
  }

  function clearMessages() {
    state.scopeKey = "";
    state.nodes.clear();
    state.seenIds.clear();
    state.expanded.clear();
    state.messageBodies = new Map();
    state.unseen = 0;
    el.inner.replaceChildren();
    el.jump.hidden = true;
  }

  function enter(id) {
    const d = dom();
    r.open = id;
    r.drawn = "";
    r.page = 0;
    r.card = "";
    r.error = "";
    closeMenu();
    el.app.dataset.botRoom = "1";
    el.app.dataset.view = "chat";
    el.drawer.hidden = false;
    el.drawer.classList.add("bot-mode");
    el.drawer.classList.remove("folded", "tp-room");
    for (const node of [el.office, el.head, el.blank, el.ticker, el.convToggle, el.drAll]) node.hidden = true;
    state.chat = null;
    state.ctx = null;
    state.loaded = null;
    state.chatKey = null;
    state.headKey = "";
    state.drawer = { kind: "botroom", id };
    state.convOpen = true;
    clearMessages();
    if (typeof ChatTerminal !== "undefined") ChatTerminal.column(PREFIX + id, HOST);
    AN.voice?.controls(false);
    d.input.value = r.inputs.get(id) || "";
  }

  function leave() {
    if (r.open == null) return;
    r.open = null;
    delete el.app.dataset.botRoom;
    el.drawer.classList.remove("bot-mode");
    const d = dom();
    d.bar.hidden = d.dock.hidden = d.composer.hidden = true;
    d.dock.replaceChildren();
    delete el.drIco.dataset.key;
    state.drawer = { kind: "all" };
    state.convOpen = false;
    clearMessages();
  }

  // A draft handed over by the link (the memory center's "discuss") goes into the composer once.
  function takeDraft() {
    const params = new URLSearchParams(location.search);
    if (!params.has("draft")) return;
    const draft = params.get("draft");
    params.delete("draft");
    history.replaceState({}, "", `${location.pathname}?${params}${location.hash}`);
    const { input } = dom();
    input.value = input.value.trim() ? `${input.value}\n${draft}` : draft;
    r.inputs.set(r.open, input.value);
    input.focus();
    input.setSelectionRange?.(input.value.length, input.value.length);
  }

  async function show(id) {
    if (r.open !== id) enter(id);
    const room = roomOf(id);
    if (!room) {
      const d = dom();
      d.bar.hidden = d.dock.hidden = d.composer.hidden = true;
      AN.setText(el.drTitle, r.info ? L("找不到这个房间", "Room not found") : L("正在读取…", "Loading…"));
      AN.setText(el.drSub, "");
      return;
    }
    takeDraft();
    paint(room);
    await timeline(room);
  }

  function paint(room = roomOf(r.open)) {
    if (!room) return;
    const follow = nearBottom();
    const key = `bot|${room.kind}`;
    if (el.drIco.dataset.key !== key) {
      el.drIco.dataset.key = key;
      el.drIco.replaceChildren(icon(room.kind));
    }
    AN.setText(el.drTitle, room.title);
    AN.setText(el.drSub, room.kind === "direct" ? `${kindLabel(room.kind)} · ${botName(room.bots[0])}`
      : `${kindLabel(room.kind)} · ${L(`${room.bots.length} 个成员`, `${room.bots.length} members`)}`);
    AN.setAttr(el.drSub, "title", room.cwd || null);
    AN.setAttr(el.drawer, "aria-label", L(`${room.title} 的对话`, `${room.title} conversation`));
    members(room);
    approvals(room);
    composer(room);
    const d = dom();
    el.drawer.style.setProperty?.("--bot-foot", `${(d.dock.offsetHeight || 0) + (d.composer.offsetHeight || 0)}px`);
    if (follow) el.tl.scrollTop = el.tl.scrollHeight;
  }

  // ---------------------------------------------------------------- members
  function stages(room) {
    const runtime = r.runtime[room.id];
    const lock = r.locks.get(room.id) || { round: null, stages: {} };
    const round = runtime?.active_round_id || lock.round;
    if (round !== lock.round) {
      lock.round = round;
      lock.stages = {};
    }
    for (const [seat, stage] of Object.entries(runtime?.seat_stages || {}))
      if ((RANK[stage] || 0) >= (RANK[lock.stages[seat]] || 0)) lock.stages[seat] = stage;
    // Once nothing runs, no seat is still reading or typing.
    if (!runtime?.running)
      for (const [seat, stage] of Object.entries(lock.stages)) if (RANK[stage] < RANK.done) delete lock.stages[seat];
    r.locks.set(room.id, lock);
    return lock.stages;
  }

  function members(room) {
    const d = dom();
    const current = stages(room);
    d.bar.hidden = false;
    const key = JSON.stringify([room.id, room.bots.map((id) => [botName(id), botOf(id)?.provider, botOf(id)?.model]), current, AN.art.version()]);
    if (d.bar.dataset.key === key) return;
    d.bar.dataset.key = key;
    d.bar.replaceChildren(...room.bots.map((id) => {
      const bot = botOf(id);
      const stage = STAGE[current[id]] ? current[id] : "idle";
      const label = `${botName(id)} · ${STAGE[stage]}`;
      return button("button.bot-member", { "data-bot": id, "data-stage": stage, title: `@${id} · ${STAGE[stage]}`, "aria-label": label },
        () => insert(id),
        AN.art.head(AN.art.character(bot?.provider, bot?.model)),
        h("span.bot-member-name", {}, botName(id)),
        h("i.bot-stage", { "aria-hidden": "true" }),
        h("span.bot-stage-word", {}, STAGE[stage]));
    }));
  }

  // ---------------------------------------------------------------- @ mentions
  function insert(id) {
    const { input } = dom();
    const at = input.selectionStart ?? input.value.length;
    const before = input.value.slice(0, at);
    const text = `${before && !/\s$/.test(before) ? " " : ""}@${id} `;
    input.value = before + text + input.value.slice(at);
    r.inputs.set(r.open, input.value);
    input.focus();
    input.setSelectionRange?.(at + text.length, at + text.length);
    closeMenu();
  }

  const tokenAt = (input) => /(^|[^\w.@])@([^\s@]*)$/.exec(input.value.slice(0, input.selectionStart ?? input.value.length));

  function suggest() {
    const { input } = dom();
    const room = roomOf(r.open);
    const token = room && tokenAt(input);
    if (!token) return closeMenu();
    const query = token[2].toLowerCase();
    const all = room.kind === "group" ? [{ id: "all", name: L("全员", "Everyone") }] : [];
    r.menu = [...room.bots.map((id) => ({ id, name: botName(id) })), ...all]
      .filter(({ id, name }) => id.includes(query) || name.toLowerCase().includes(query));
    r.picked = 0;
    drawMenu();
  }

  function drawMenu() {
    const { menu } = dom();
    menu.hidden = !r.menu.length;
    menu.replaceChildren(...r.menu.map((entry, index) => {
      const option = h(`button.bot-mention${index === r.picked ? ".active" : ""}`, { type: "button", role: "option", "aria-selected": index === r.picked ? "true" : "false", "data-id": entry.id },
        h("span", {}, entry.name), h("code", {}, `@${entry.id}`));
      // Before the field's blur, which would close the list under the pointer.
      option.addEventListener("mousedown", (event) => { event.preventDefault(); complete(entry); });
      return option;
    }));
  }

  function closeMenu() {
    r.menu = [];
    if (r.dom) r.dom.menu.hidden = true;
  }

  function complete(entry) {
    const { input } = dom();
    const at = input.selectionStart ?? input.value.length;
    const token = tokenAt(input);
    if (!token) return closeMenu();
    const start = at - token[2].length - 1;
    input.value = `${input.value.slice(0, start)}@${entry.id} ${input.value.slice(at)}`;
    r.inputs.set(r.open, input.value);
    const caret = start + entry.id.length + 2;
    input.focus();
    input.setSelectionRange?.(caret, caret);
    closeMenu();
  }

  function onKey(event) {
    if (event.isComposing || event.keyCode === 229) return;
    if (r.menu.length) {
      const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
      if (step) {
        event.preventDefault();
        r.picked = (r.picked + step + r.menu.length) % r.menu.length;
        return drawMenu();
      }
      if (event.key === "Enter" || event.key === "Tab") {
        event.preventDefault();
        return complete(r.menu[r.picked]);
      }
      if (event.key === "Escape") {
        event.preventDefault();
        return closeMenu();
      }
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void send();
    }
  }

  // @<bot id> names members; @all and @everyone call the whole room.
  function mentionsIn(text, bots) {
    const mentions = [];
    let all = false;
    for (const match of text.matchAll(/(?<![\w.@])@([a-z0-9_-]+)/gi)) {
      const id = match[1].toLowerCase();
      if (id === "all" || id === "everyone") all = true;
      else if (bots.includes(id) && !mentions.includes(id)) mentions.push(id);
    }
    return { mentions, all };
  }

  // ---------------------------------------------------------------- composer
  function composer(room) {
    const d = dom();
    const runtime = r.runtime[room.id];
    d.composer.hidden = false;
    const queued = runtime?.queued_messages || [];
    const key = JSON.stringify(queued);
    if (d.queue.dataset.key !== key) {
      d.queue.dataset.key = key;
      d.queue.replaceChildren(...queued.map((message) => {
        const label = L("取消这条排队消息", "Cancel this queued message");
        return h("div.bot-queued", { "data-queue": message.id },
          h("span", { title: message.text }, message.text),
          button("button.bot-unqueue", { title: label, "aria-label": label }, () => void cancel(message.id), "×"));
      }));
    }
    d.stop.hidden = !(runtime?.running || runtime?.starting);
    d.send.disabled = r.sending;
    const error = r.error || runtime?.last_error || "";
    d.error.hidden = !error;
    AN.setText(d.error, error);
  }

  async function send() {
    const d = dom();
    const room = roomOf(r.open);
    const text = d.input.value.trim();
    if (!room || !text || r.sending) return;
    const body = { room_id: room.id, prompt: text };
    const { mentions, all } = mentionsIn(text, room.bots);
    if (mentions.length) body.mentions = mentions;
    if (all) body.all_members = true;
    const conversation = conversationOf(room);
    if (conversation) body.conversation_id = conversation;
    const sent = d.input.value;
    r.sending = true;
    r.error = "";
    closeMenu();
    composer(room);
    try {
      const result = await AN.post("/app/bots/rooms/send", body);
      apply(room.id, result.runtime);
      if (r.inputs.get(room.id) === sent) r.inputs.delete(room.id);
      if (r.open === room.id && d.input.value === sent) d.input.value = "";
    } catch (error) {
      if (r.open === room.id) r.error = error.message;
    } finally {
      r.sending = false;
    }
    paint();
    void window.refresh?.();
  }

  // Without `queueId` the running round stops; with it only that queued message is dropped.
  async function cancel(queueId) {
    const id = r.open;
    try {
      const result = await AN.post("/app/bots/rooms/cancel", queueId ? { room_id: id, queue_id: queueId } : { room_id: id });
      apply(id, result.runtime);
      r.error = "";
    } catch (error) {
      r.error = error.message;
    }
    paint();
    void window.refresh?.();
  }

  // ---------------------------------------------------------------- permission cards
  function approvals(room) {
    const d = dom();
    const prompts = r.runtime[room.id]?.pending_prompts || [];
    d.dock.hidden = !prompts.length;
    if (!prompts.length) {
      r.card = "";
      d.dock.replaceChildren();
      return;
    }
    r.page = Math.max(0, Math.min(r.page, prompts.length - 1));
    const prompt = prompts[r.page];
    const key = JSON.stringify([room.id, prompt.invocation_id, prompt.prompt_id, r.page, prompts.length]);
    if (r.card === key) return;
    r.card = key;
    const turn = (step) => () => {
      r.page = (r.page + step + prompts.length) % prompts.length;
      approvals(room);
    };
    const pager = prompts.length > 1 && h("div.bot-pager", {},
      button("button.bot-prev", { "aria-label": L("上一条", "Previous") }, turn(-1), "‹"),
      h("span", {}, `${r.page + 1} / ${prompts.length}`),
      button("button.bot-next", { "aria-label": L("下一条", "Next") }, turn(1), "›"));
    d.dock.replaceChildren(h("div.bot-prompt", { "data-prompt": prompt.prompt_id },
      h("div.bot-prompt-head", {},
        h("b", {}, botName(prompt.seat_id)),
        prompt.kind !== "question" && h("code", {}, prompt.tool_name || ""),
        pager),
      prompt.kind === "question" ? questions(room, prompt) : permission(room, prompt)));
  }

  // The whole request stays readable: the main field first, every other parameter one click away.
  function inputOf(value) {
    let data = value;
    if (typeof data === "string") {
      try { data = JSON.parse(data); } catch { /* plain text */ }
    }
    if (!data || typeof data !== "object") return [h("pre.bot-tool-input", {}, String(data ?? ""))];
    const field = ["command", "file_path", "path", "plan"].find((name) => typeof data[name] === "string");
    const full = JSON.stringify(data, null, 2);
    if (!field) return [h("pre.bot-tool-input", {}, full)];
    return [h("pre.bot-tool-input", {}, data[field]),
      Object.keys(data).length > 1 && h("details.bot-tool-full", {}, h("summary", {}, L("完整参数", "All parameters")), h("pre.bot-tool-input", {}, full))];
  }

  function permission(room, prompt) {
    return [
      ...inputOf(prompt.tool_input),
      h("div.bot-prompt-actions", {},
        button("button.bot-allow", {}, () => void answer(room.id, prompt, { decision: "allow" }), L("允许", "Allow")),
        button("button.bot-deny", {}, () => void answer(room.id, prompt, { decision: "deny" }), L("拒绝", "Deny"))),
    ];
  }

  // Every listed question needs an answer, keyed by its exact text.
  function questions(room, prompt) {
    const list = prompt.questions || [];
    const answers = list.map(() => ({ picked: new Set(), text: "" }));
    const value = ({ picked, text }) => text.trim() || [...picked].join(", ");
    const submit = button("button.bot-submit", { disabled: true }, () => {
      void answer(room.id, prompt, { answers: Object.fromEntries(list.map((q, i) => [q.question, value(answers[i])])) });
    }, L("提交", "Submit"));
    const ready = () => { submit.disabled = !answers.every((entry) => value(entry)); };
    const blocks = list.map((q, index) => {
      const entry = answers[index];
      const options = (q.options || []).map((option) => {
        const box = h("input", { type: q.multiSelect ? "checkbox" : "radio", name: `bot-q-${index}`, value: option.label });
        box.addEventListener("change", () => {
          if (!q.multiSelect) entry.picked.clear();
          if (box.checked) entry.picked.add(option.label);
          else entry.picked.delete(option.label);
          ready();
        });
        return h("label.bot-option", { title: option.description }, box, h("span", {}, option.label));
      });
      const other = h("input.bot-answer", { type: "text", "aria-label": q.question, autocomplete: "off" });
      other.addEventListener("input", () => {
        entry.text = other.value;
        ready();
      });
      return h("div.bot-question", {}, h("p", {}, q.question), options, other);
    });
    return [...blocks, h("div.bot-prompt-actions", {}, submit)];
  }

  async function answer(roomId, prompt, reply) {
    if (r.answering) return;
    r.answering = true;
    try {
      const result = await AN.post("/app/bots/rooms/answer-prompt", { room_id: roomId, invocation_id: prompt.invocation_id, prompt_id: prompt.prompt_id, ...reply });
      apply(roomId, result.runtime);
      r.error = "";
    } catch (error) {
      r.error = error.message;
    } finally {
      r.answering = false;
    }
    paint();
    void window.refresh?.();
  }

  // ---------------------------------------------------------------- messages
  // A conversation is read through the workspace that owns it; the answer is remembered.
  async function workspaceOf(conversation) {
    if (r.workspace.has(conversation)) return r.workspace.get(conversation);
    const own = r.groups.filter((group) => group.host === HOST);
    const named = own.find((group) => group.title_id === conversation);
    if (named) {
      r.workspace.set(conversation, named.group);
      return named.group;
    }
    for (const group of own) {
      const chat = await AN.load(`/app/chats/${encodeURIComponent(group.group)}`);
      for (const item of chat.conversations || []) r.workspace.set(item.id, group.group);
      if (r.workspace.has(conversation)) break;
    }
    return r.workspace.get(conversation);
  }

  // Real speech only: skipped seats and the approval records the cards already cover stay out. The
  // user's own words read as theirs, and each member signs with its bot's name.
  function spoken(chat, conversation) {
    const seats = chat.rooms.find((room) => room.id === conversation)?.seats || [];
    const names = new Map(seats.map((seat) => [seat.desk, botName(seat.bot || seat.seat)]));
    return chat.messages
      .filter((m) => m.conversation === conversation && !["approval", "instruction"].includes(m.kind)
        && !m.skipped && !(m.kind === "reply" && PASS.test(m.text || "")))
      .map((m) => (m.speaker?.role === "manager" ? { ...m, speaker: { role: "user" } }
        : names.has(m.desk) ? { ...m, bot_name: names.get(m.desk) } : m));
  }

  async function timeline(room) {
    const conversation = conversationOf(room);
    let ctx = { c: { host: HOST, messages: [] }, desks: new Map(), rooms: new Map(), seatDesk: new Map(), sources: new Set() };
    let shown = [];
    if (conversation) {
      try {
        const workspace = await workspaceOf(conversation);
        if (!workspace) return;
        const chat = await AN.load(`/app/chats/${encodeURIComponent(workspace)}/focus/${encodeURIComponent(conversation)}`);
        if (r.open !== room.id) return;
        ctx = contextOf(chat);
        shown = threaded(spoken(chat, conversation));
      } catch {
        return; // keep what is shown; the next poll tries again
      }
    }
    if (r.open !== room.id) return;
    const key = `${room.id}|${conversation || ""}`;
    const reset = r.drawn !== key;
    if (reset) {
      clearMessages();
      r.drawn = key;
    }
    state.peers = new Set();
    renderConversationMessages(shown, ctx, reset);
  }

  // ---------------------------------------------------------------- propose-bot cards
  function offerStatus(offer) {
    const createdOffers = r.info?.created_offers || {};
    const bots = r.info?.bots || [];
    const createdBotId = createdOffers[offer.offer_id];
    if (createdBotId) {
      return bots.some((bot) => bot.id === createdBotId) ? "created" : "deleted";
    }
    if (bots.some((bot) => bot.id === offer.id)) return "name_taken";
    return "pending";
  }

  function offerRenderKey(offer) {
    return JSON.stringify([offer.offer_id, offerStatus(offer), r.sending]);
  }

  function resolveOfferDefaults(offer) {
    const steward = botOf(STEWARD);
    const clean = r.info?.clean_accounts || [];
    const modelsMap = r.info?.models_by_provider || {};
    const provider = offer.provider || steward?.provider || clean[0]?.provider || "";
    const matchingAccounts = clean.filter((acc) => acc.provider === provider);
    const account = offer.account && matchingAccounts.some((acc) => acc.id === offer.account)
      ? offer.account
      : (steward?.provider === provider && steward?.account && matchingAccounts.some((acc) => acc.id === steward.account)
        ? steward.account
        : matchingAccounts[0]?.id || "");
    const providerModels = (modelsMap[provider] || []).map((m) => (typeof m === "string" ? m : m.id));
    const model = offer.model || (steward?.provider === provider ? steward.model : "") || providerModels[0] || "";
    return { provider, account, model };
  }

  function openOfferEditor(offer) {
    try {
      sessionStorage.setItem(OFFER_DRAFT_KEY, JSON.stringify(offer));
    } catch { /* ignore storage errors */ }
    go("/settings/#bots");
  }

  async function createFromOffer(offer) {
    const { provider, account, model } = resolveOfferDefaults(offer);
    if (!provider || !account || !model) {
      openOfferEditor(offer);
      return;
    }
    try {
      await AN.post("/app/bots/save", {
        id: offer.id,
        name: offer.name,
        description: offer.description,
        provider,
        account,
        model,
        persona_text: offer.persona || "",
        offer_id: offer.offer_id,
        team: [],
      });
      r.info = await AN.load("/app/bots");
      r.infoAt = Date.now();
      r.error = "";
    } catch (error) {
      r.error = error.message;
    }
    paint();
    const room = roomOf(r.open);
    if (room) await timeline(room);
  }

  async function ignoreOffer(offer) {
    const room = roomOf(r.open);
    if (!room || r.sending) return;
    const text = L(`已忽略新建 Bot 提议：${offer.name} (${offer.id})`, `Ignored create-bot proposal: ${offer.name} (${offer.id})`);
    const body = { room_id: room.id, prompt: text };
    const conversation = conversationOf(room);
    if (conversation) body.conversation_id = conversation;
    r.sending = true;
    r.error = "";
    composer(room);
    try {
      const result = await AN.post("/app/bots/rooms/send", body);
      apply(room.id, result.runtime);
    } catch (error) {
      if (r.open === room.id) r.error = error.message;
    } finally {
      r.sending = false;
    }
    paint();
    void window.refresh?.();
  }

  function renderOfferCard(rec, m) {
    const offer = m.bot_offer;
    if (!offer) return false;
    const status = offerStatus(offer);
    const key = offerRenderKey(offer);
    if (rec.offerKey === key) return true;
    rec.offerKey = key;
    const statusLabels = {
      pending: [L("新建 Bot 提议", "Create bot proposal"), "muted"],
      created: [L("已创建", "Created"), "run"],
      deleted: [L("已创建后删除", "Created then deleted"), "warning"],
      name_taken: [L("名字被占", "ID already taken"), "bad"],
    };
    const [statusText, tone] = statusLabels[status];
    const meta = [
      offer.provider && AN.cliName(offer.provider),
      offer.model && AN.modelName(offer.model),
      offer.account && (r.info?.clean_accounts || []).find((a) => a.id === offer.account)?.label,
    ].filter(Boolean);
    const actions = status === "pending"
      ? h("div.bot-offer-actions", {},
          button("button.bot-offer-create", {}, () => void createFromOffer(offer), L("创建", "Create")),
          button("button.bot-offer-edit", {}, () => openOfferEditor(offer), L("编辑", "Edit")),
          button("button.bot-offer-ignore", {}, () => void ignoreOffer(offer), L("忽略", "Ignore")))
      : null;
    rec.md.replaceChildren(
      h("div.bot-offer-card", { "data-offer": offer.offer_id, "data-status": status },
        h("div.bot-offer-head", {},
          h("b.bot-offer-name", {}, offer.name || offer.id),
          h("code.bot-offer-id", {}, offer.id),
          h(`span.badge.badge-${tone}`, {}, statusText)),
        h("p.bot-offer-desc", {}, offer.description || ""),
        meta.length ? h("div.bot-offer-meta", {}, ...meta.map((t) => h("span.badge.badge-muted", {}, t))) : null,
        offer.persona
          ? h("details.bot-offer-persona", {},
              h("summary", {}, L("人设草稿", "Persona draft")),
              h("pre", {}, offer.persona))
          : null,
        actions),
    );
    rec.dirty = true;
    rec.bub?.classList?.remove?.("fold");
    return true;
  }

  return { PREFIX, roomIdOf, refresh: update, agents, listKey, nodes, show, leave, mentionsIn, renderOfferCard };
})();
