"use strict";
// First-run guide: a modal over the office that asks one thing per step. It opens for a user with no
// boss connected or no employee confirmed, and again from 设置 → 关于; only the user ends it. Every
// step reads its state live from the App and saves the way the settings pages do.
(() => {
  const { h, L, load, post, installService, href } = AN;
  const { evaluate, autoOpen, startStep, modeChanges } = window.ANOnboarding;
  const S = AN.settings;
  const SOURCES = {
    status: "/app/status",
    hosts: "/app/hosts",
    members: "/settings/members",
    orchestration: "/app/orchestration",
    prefs: "/app/preferences",
    bots: "/app/bots",
  };
  const POLL_MS = 5000;
  const STARTUP_TRIES = 12; // The App answers within a minute of starting, or not in this window.
  const LAST = 3;
  const data = {};
  const picks = { bosses: new Map(), employees: new Map(), mode: null }; // What the user ticked.
  let dialog = null;
  let shown = false; // The guide is on in this window, though settings may be covering it.
  let covered = false;
  let decided = false; // Whether it opens by itself has been settled.
  let step = 0;
  let session = 0; // Each opening; work started in an earlier one stops.
  let busy = false;
  let problem = null; // Why the last press on this step failed.
  let drawn = "";
  let drawnStep = null;
  let timer = 0;
  let reading = Promise.resolve();
  let pending = 0;
  let saving = Promise.resolve(); // Writes go out one after another, so a later state lands last.

  // null while preferences could not be read, so nothing is decided or written.
  const savedState = () =>
    data.prefs && !data.prefs.error ? data.prefs.preferences?.onboarding?.state || "" : null;

  function saveState(state) {
    saving = saving.then(async () => {
      try {
        const saved = await post("/app/preferences", { onboarding: { state } });
        data.prefs = { ...data.prefs, preferences: saved.preferences };
      } catch {
        // The next start decides again from what was saved.
      }
    });
  }

  // Reads run one after another, each answer drawn as it lands; a failed one keeps what was known.
  function read() {
    pending += 1;
    reading = reading.then(async () => {
      await Promise.all(Object.entries(SOURCES).map(async ([key, path]) => {
        try {
          data[key] = await load(path);
          render();
        } catch {
          /* keep what was last known */
        }
      }));
      pending -= 1;
    });
    return reading;
  }

  function watch() {
    clearInterval(timer);
    timer = setInterval(() => {
      if (!AN.isHidden() && !busy && !covered && !pending) void read();
    }, POLL_MS);
  }

  function show(from) {
    decided = true;
    shown = true;
    session += 1;
    step = from;
    busy = false;
    problem = null;
    drawn = "";
    drawnStep = null;
    picks.bosses.clear();
    picks.employees.clear();
    picks.mode = null;
    watch();
    render();
  }

  function end(state) {
    shown = false;
    session += 1;
    clearInterval(timer);
    if (dialog?.open) dialog.close();
    saveState(state);
  }

  function goTo(next) {
    step = next;
    problem = null;
    render();
  }

  // One press of the primary button: busy until it answers, then on to the next step or the reason.
  async function advance(run) {
    const mine = session;
    const current = () => shown && mine === session;
    busy = true;
    problem = null;
    render();
    try {
      await run(current);
      if (!current()) return;
      busy = false;
      goTo(step + 1);
    } catch (error) {
      if (!current()) return;
      busy = false;
      problem = error.message || L("没有完成", "Did not finish");
      render();
    }
  }

  // ---- step 1: apps -------------------------------------------------------------------
  // The first default stays for this opening, so connecting one app never ticks another.
  function bossPicked(row) {
    if (row.status !== "available") return row.status === "connected";
    if (!picks.bosses.has(row.id)) picks.bosses.set(row.id, row.checked);
    return picks.bosses.get(row.id);
  }
  const toConnect = (boss) => boss.rows.filter((row) => row.status === "available" && bossPicked(row));

  async function connectBosses(boss, current) {
    const wanted = toConnect(boss);
    if (boss.service.state !== "done") await installService();
    const failures = [];
    for (const row of wanted) {
      if (!current()) return;
      const result = await post("/app/hosts/connect", { id: row.id });
      if (!result.ok) {
        const reason = result.message || L("未能完成接入", "Could not connect");
        failures.push(L(`${row.label}（${reason}）`, `${row.label} (${reason})`));
      }
    }
    await read();
    if (!failures.length) return;
    throw new Error(failures.length === 1 ? failures[0] : L(
      `${failures.length} 个 boss 接入失败：${failures.join("、")}`,
      `${failures.length} bosses failed to connect: ${failures.join(", ")}`,
    ));
  }

  const settingsLink = (hash, text) =>
    h("a.ob-link", { href: href(`/settings/${hash}`), draggable: "false", "data-key": `link/${hash}/${text}` }, text);

  function choiceRow(key, mark, label, { checked, disabled, onChange }, side) {
    const box = h("input", { type: "checkbox", "data-key": key, checked, disabled: disabled || busy });
    box.checked = checked;
    box.addEventListener("change", () => {
      onChange(box.checked);
      problem = null;
      render();
    });
    return h("li.ob-row", {},
      h("label.ob-pick", {}, box, h("span.ob-icon", { "aria-hidden": "true" }, AN.hostTile(mark, label)), h("span.ob-name", {}, label)),
      side);
  }

  // Labels are built when drawn: the office can switch language without reloading.
  const otherStatus = (status) => ({
    needs_attention: L("需要处理", "Needs attention"),
    orphaned: L("已卸载但仍有条目", "Uninstalled (entry remains)"),
  })[status];

  function appRow(row) {
    const other = otherStatus(row.status);
    if (other) {
      return h("li.ob-row", {},
        h("span.ob-pick.is-off", {}, h("span.ob-box"), h("span.ob-icon", { "aria-hidden": "true" }, AN.hostTile(row.mark, row.label)), h("span.ob-name", {}, row.label)),
        settingsLink("#hosts", `${other} ›`));
    }
    const connected = row.status === "connected";
    return choiceRow(`boss/${row.id}`, row.mark, row.label,
      { checked: bossPicked(row), disabled: connected, onChange: (on) => picks.bosses.set(row.id, on) },
      connected ? h("span.ob-pill.is-ok", {}, L("已接入", "Connected")) : null);
  }

  function appsStep(steps) {
    const title = L("你在哪些应用里用 AI？", "Which apps do you use AI in?");
    const boss = steps?.[0];
    if (!boss) return { title, role: "boss", body: [loading()], primary: { label: L("继续", "Continue") } };
    const installing = boss.service.state === "busy";
    const failure = problem || (boss.service.state === "failed" && (boss.service.error || L("安装失败", "Installation failed")));
    const body = [
      boss.rows.length
        ? h("ul.ob-list", {}, ...boss.rows.map(appRow))
        : h("p.ob-note", {}, L("没有检测到支持的应用。", "No supported app detected."), " ", settingsLink("#hosts", L("去设置里查看", "Check in Settings"))),
      boss.service.state !== "done"
        ? h("p.ob-note", { role: "status" }, installing || busy
          ? L("正在安装本机服务，大约需要一分钟…", "Installing the local service, about a minute…")
          : L("继续时会先安装本机服务。", "Continuing installs the local service first."))
        : null,
    ];
    const label = boss.service.state === "failed" || problem ? L("重试", "Retry")
      : toConnect(boss).length ? L("接入并继续", "Connect and continue") : L("继续", "Continue");
    return {
      title,
      role: "boss",
      body,
      failure,
      primary: {
        label,
        busy: installing,
        run: () => advance((current) => connectBosses(boss, current)),
      },
    };
  }

  // ---- step 2: employees --------------------------------------------------------------
  const employeePicked = (row) => picks.employees.get(row.id) ?? row.confirmed;

  // The settings page's document edits and save, applied to a fresh read of the file.
  async function saveEmployees() {
    const wanted = [...picks.employees];
    if (!wanted.length) return;
    const fresh = await S.apiGetMembers();
    if (fresh.error) throw new Error(fresh.error);
    S.detected = fresh.detected || {};
    S.currentDoc = fresh.document;
    S.documentError = null;
    const confirmed = (id) => S.SCENE_IDS.some((scene) => S.currentDoc.modes?.[scene]?.[id]);
    const changed = wanted.filter(([id, on]) => confirmed(id) !== on);
    if (!changed.length) return;
    for (const [id, on] of changed) S.useProvider(id, on);
    S.confirmScenes();
    const invalid = S.memberValidationError();
    if (invalid) throw new Error(invalid);
    await S.apiPostMembers(S.currentDoc);
    picks.employees.clear();
    await read();
  }

  function employeePill(row) {
    const blocked = AN.providerHealth.rows(data.members.provider_health)
      .find((entry) => entry.provider === row.id && !entry.account && !entry.model && !entry.quotaGroup);
    const [text, tone] = !row.installed ? [L("未安装", "Not installed"), "bad"]
      : blocked?.item.code === "auth" ? [L("要登录", "Sign-in needed"), "warn"]
      : blocked ? [L("暂停派活", "Dispatch paused"), "warn"]
      : row.error ? [L("读取失败", "Error"), "bad"]
      : row.confirmed ? [L("已确认", "Confirmed"), "ok"]
      : [L("未确认", "Not confirmed"), "idle"];
    return h(`span.ob-pill.is-${tone}`, { title: row.error }, text);
  }

  function employeesStep(steps) {
    const title = L("谁来当员工？", "Who will be your employees?");
    const failure = problem || data.members?.error;
    const next = { label: L("继续", "Continue"), run: () => advance(saveEmployees) };
    if (!steps?.[1]) {
      // A broken file can only be passed by; one still being read is waited for.
      const broken = Boolean(data.members?.error);
      return { title, role: "employee", body: broken ? [] : [loading()], failure, primary: broken ? next : { label: next.label } };
    }
    const order = (row) => S.PROVIDERS.indexOf(row.id);
    const rows = [...steps[1].rows].sort((a, b) => order(a) - order(b));
    const name = (id) => AN.providerHealth.names[id] || id;
    const dropped = rows.filter((row) => !employeePicked(row) && S.dropsSettings(row.id, data.members.document));
    return {
      title,
      role: "employee",
      failure,
      primary: next,
      body: rows.length ? [
        h("ul.ob-list", {}, ...rows.map((row) => choiceRow(`employee/${row.id}`, row.id, name(row.id),
          { checked: employeePicked(row), onChange: (on) => picks.employees.set(row.id, on) }, employeePill(row)))),
        dropped.length ? h("p.ob-note.is-warn", {}, L(
          `取消勾选会清除 ${dropped.map((row) => name(row.id)).join("、")} 的默认模型，重新勾选不会恢复。`,
          `Unticking clears default models for ${dropped.map((row) => name(row.id)).join(", ")}; ticking again will not restore them.`)) : null,
        h("p.ob-note", {}, L("模型先跟着各 CLI 自己的设置。", "Models follow each CLI’s own settings for now.")),
      ] : [h("p.ob-note", {}, L("没有检测到 CLI。", "No CLI detected."), " ", settingsLink("#members", L("去设置里查看", "Check in Settings")))],
    };
  }

  // ---- step 3: how the boss uses them -------------------------------------------------
  const modeName = (mode) => ({
    split: L("分工协作", "Split work"),
    meetings: L("只开会", "Meetings only"),
    off: L("先不开", "Not yet"),
    decision: L("决策模型", "Decision model"),
    custom: L("自定义", "Custom"),
  })[mode];
  const modeNote = (mode) => ({
    split: L("boss 会主动把活派给员工，用到它们的额度", "The boss hands work to employees on its own, using their quota"),
    meetings: L("boss 只拉员工开会，不私下派活", "The boss only holds meetings, with no private delegation"),
    off: L("boss 按自己的习惯做事", "The boss works its own way"),
  })[mode];

  // Saved through the orchestration route, which also writes the bosses' rules, and only when some
  // boss is not on the pick yet. "Keep current" keeps every boss as it is. Once handled the pick is
  // dropped, so coming back to this step shows what is saved, not an old choice.
  async function saveMode() {
    const fresh = await load(SOURCES.orchestration);
    if (fresh.error) throw new Error(fresh.error);
    data.orchestration = fresh;
    const now = evaluate(data)?.[2];
    const mode = picks.mode;
    if (!now || now.locked || !mode) return;
    if (!modeChanges(fresh, mode)) {
      picks.mode = null;
      return;
    }
    const modes = Object.fromEntries((fresh.bosses || []).flatMap((boss) => boss.keys.map((key) => [key, mode])));
    const saved = await S.apiPostOrchestration(S.withModes(fresh.document, mode, modes));
    picks.mode = null;
    await read();
    const failed = saved.failures || [];
    if (failed.length) {
      const list = failed.map((f) => L(`${f.path}（${f.error}）`, `${f.path} (${f.error})`)).join(L("、", ", "));
      throw new Error(L(`已保存，但 ${list} 未能写入`, `Saved, but failed to write ${list}`));
    }
  }

  function modeCard(mode, picked, locked) {
    const keep = mode === "decision" || mode === "custom";
    const input = h("input", { type: "radio", name: "ob-mode", value: mode, "data-key": `mode/${mode}`, disabled: locked || busy });
    input.checked = mode === picked;
    input.addEventListener("change", () => {
      picks.mode = mode;
      problem = null;
      render();
    });
    return h("label.ob-card", {},
      input,
      h("span.ob-card-text", {},
        h("span.ob-card-title", {},
          keep ? L(`保持当前：${modeName(mode)}`, `Keep current: ${modeName(mode)}`) : modeName(mode),
          mode === "split" ? h("span.ob-tag", {}, L("推荐", "Recommended")) : null),
        keep ? null : h("span.ob-card-note", {}, modeNote(mode))));
  }

  function modesStep(steps) {
    const title = L("boss 怎么用员工？", "How should the boss use employees?");
    const mode = steps?.[2];
    const failure = problem || data.orchestration?.error;
    if (!mode || !data.orchestration) return { title, body: [loading()], failure, primary: { label: L("继续", "Continue") } };
    const picked = mode.locked ? null : picks.mode ?? mode.picked;
    const cards = ["split", "meetings", "off", ...(mode.keep ? [mode.keep] : [])];
    return {
      title,
      failure,
      body: [
        h("div.ob-cards", { role: "radiogroup", "aria-labelledby": "ob-title" }, ...cards.map((card) => modeCard(card, picked, mode.locked))),
        h("p.ob-note", {}, !steps[0].connected
          ? L("先接入一个 boss 才能设置。", "Connect a boss first.")
          : L("所选方式会写进 boss 的全局规则文件。", "Your choice is written into the boss apps’ global rules files.")),
      ],
      primary: {
        label: L("继续", "Continue"),
        run: () => {
          picks.mode = picked;
          return advance(saveMode);
        },
      },
    };
  }

  // ---- step 4: done -------------------------------------------------------------------
  function specialistSummaryLink() {
    if (data.bots && !data.bots.bots_error && Array.isArray(data.bots.bots)) {
      const count = data.bots.bots.filter((bot) => bot.id !== "steward").length;
      if (count > 0) {
        return settingsLink("#bots", L(`已建 ${count} 位 · 管理 ›`, `${count} created · Manage ›`));
      }
      return settingsLink("#bots", L("新建专业员工 ›", "Create specialist ›"));
    }
    return settingsLink("#bots", L("去设置 ›", "Open Settings ›"));
  }

  function doneStep(steps) {
    const title = L("好了", "All set");
    const line = (label, value, tag) => h("div.ob-sum", {}, h("dt", {}, label, tag), h("dd", {}, value));
    return {
      title,
      body: [
        steps?.[1] ? h("dl.ob-summary", {},
          line("boss", L(`已接入 ${steps[0].connected} 个`, `${steps[0].connected} connected`)),
          line(L("员工", "Employees"), L(`已确认 ${steps[1].count} 个`, `${steps[1].count} confirmed`)),
          line(L("协作方式", "Collaboration"), steps[2].current === "off" ? L("未开启", "Off") : modeName(steps[2].current)),
          line(L("专业员工", "Specialists"), specialistSummaryLink(), AN.roleTag("bot"))) : loading(),
        h("p.ob-note", {}, L("角色形象、语音也在设置里随时开。", "Characters and voice are also in Settings any time.")),
      ],
      primary: { label: L("去办公室", "Go to the office"), run: () => end("done") },
    };
  }

  // ---- the dialog ---------------------------------------------------------------------
  const STEPS = [appsStep, employeesStep, modesStep, doneStep];
  const loading = () => h("p.ob-note", { role: "status" }, h("i.ob-spin", { "aria-hidden": "true" }), L("正在检测…", "Detecting…"));

  function button(cls, key, label, run, disabled) {
    const node = h(`button${cls}`, { type: "button", "data-key": key, disabled }, label);
    if (run) node.addEventListener("click", run);
    return node;
  }

  function create() {
    dialog = h("dialog.ob", { role: "dialog", "aria-modal": "true", "aria-labelledby": "ob-title" });
    // Esc is "later", not just a hidden dialog.
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      end("skipped");
    });
    document.body.append(dialog);
  }

  function draw() {
    const view = STEPS[step](evaluate(data));
    const working = busy || view.primary.busy;
    const primary = working
      ? h("button.primary.ob-primary.is-busy", { type: "button", "data-key": "primary", disabled: true },
        h("i.ob-spin", { "aria-hidden": "true" }), L("处理中", "Working"))
      : button(".primary.ob-primary", "primary", view.primary.label, view.primary.run, !view.primary.run);
    return h("div.ob-frame", {},
      h("div.ob-progress", { role: "img", "aria-label": L(`第 ${step + 1} 步，共 ${STEPS.length} 步`, `Step ${step + 1} of ${STEPS.length}`) },
        ...STEPS.map((_, i) => h(i <= step ? "i.is-on" : "i"))),
      h("div.ob-head", {}, h("h2", { id: "ob-title", tabindex: "-1" }, view.title), view.role ? AN.roleTag(view.role) : null),
      view.role ? h("p.ob-role", {}, AN.ROLES[view.role].note) : null,
      h("div.ob-body", {}, ...view.body, view.failure ? h("p.ob-error", { role: "alert" }, view.failure) : null),
      h("div.ob-foot", {},
        step < LAST ? button(".ob-later", "later", L("以后再设置", "Set up later"), () => end("skipped")) : null,
        h("span.ob-gap"),
        step > 0 ? button(".ob-back", "back", L("上一步", "Back"), () => goTo(step - 1), busy) : null,
        primary));
  }

  function render() {
    if (!shown || covered) return;
    if (!dialog) create();
    const frame = draw();
    // Reads that change nothing leave the controls alone, so a focused one keeps its focus.
    const key = frame.outerHTML + [...frame.querySelectorAll("input")].map((input) => Number(input.checked)).join("");
    const opening = !dialog.open;
    if (key === drawn && !opening) return;
    drawn = key;
    const focused = dialog.contains(document.activeElement) ? document.activeElement.dataset.key : null;
    const turned = drawnStep !== step;
    const forward = step > (drawnStep ?? -1);
    drawnStep = step;
    dialog.replaceChildren(frame);
    if (opening) {
      dialog.showModal();
      globalThis.ANMotion?.dialogEnter(dialog);
    } else if (turned) {
      // A step slides in from the side it lies on: forward comes from the right, back from the left.
      globalThis.ANMotion?.reveal(frame.querySelector(".ob-body"), { dx: forward ? 6 : -6, dy: 0, duration: "--dur-in" });
    }
    const target = !turned && !opening && focused
      ? [...dialog.querySelectorAll("[data-key]")].find((node) => node.dataset.key === focused && !node.disabled)
      : null;
    // Never onto "later" by itself: while busy the title holds the focus, so a second Enter skips nothing.
    (target || dialog.querySelector(".ob-primary:enabled") || dialog.querySelector("h2"))?.focus({ preventScroll: true });
  }

  addEventListener("agentnave:status", ({ detail }) => {
    const installed = detail?.service?.state === "done" && data.status?.service?.state !== "done";
    data.status = detail;
    if (!shown) return;
    // The install finished: the hosts answer says so too, so read it instead of drawing a gap.
    if (installed) void read();
    else render();
  });

  // Asked once per window; while the App cannot answer yet, asked again shortly. A guide already
  // finished or skipped reads nothing but the preferences.
  async function decide(tries = 0) {
    try {
      data.prefs = await load(SOURCES.prefs);
    } catch {
      /* asked again below */
    }
    let steps = null;
    let verdict = autoOpen(savedState(), steps);
    if (verdict !== "no") {
      await read();
      steps = evaluate(data);
      verdict = autoOpen(savedState(), steps);
    }
    if (decided) return;
    if (verdict !== "no" && !(verdict && steps)) {
      if (tries < STARTUP_TRIES) setTimeout(decide, POLL_MS, tries + 1);
      return;
    }
    decided = true;
    if (verdict === "no") return;
    if (verdict === "start") saveState("active");
    show(startStep(steps));
  }

  AN.onboarding = {
    // Settings or Usage opened over the office, or closed again.
    cover(on) {
      covered = on;
      if (!shown) return;
      if (covered) {
        if (dialog?.open) dialog.close();
      } else {
        render();
        void read(); // Settings may have changed what the steps show.
      }
    },
    // From 设置 → 关于: always the first step.
    reopen() {
      show(0);
      void read();
    },
  };

  const params = new URLSearchParams(location.search);
  if (params.has("onboarding")) {
    params.delete("onboarding");
    const query = params.toString();
    history.replaceState(history.state, "", `${location.pathname}${query ? `?${query}` : ""}${location.hash}`);
    AN.onboarding.reopen();
  } else {
    void decide();
  }
})();
