"use strict";
// Dreaming on the general-memory page: the daily schedule, the direct CLI/account/model/effort
// choice (or legacy seat display), the optional score prefilter, a manual run and the last run's
// results. The service does the work; this block reuses the loaded settings catalog, saves the
// choice, starts a run and shows what came back.
{
  const { h, $, L, load, post } = AN;
  const S = AN.settings ||= {};
  const root = $("memory-dream");
  const POLL_MS = 3000;
  const IDLE_POLL_MS = 5000;

  let data = null;
  let lastDataJson = "";
  let busy = false;
  let inFlight = 0;
  let stateVersion = 0;
  let pollTimer = 0;
  let draft = null; // Pending { provider, account } while waiting for the user to pick a concrete model.
  let timeDraft = null;
  let pendingRender = false;
  let statusBox = null;

  const SPECIALIST_COMPLETED_RE = /^completed: promoted=(\d+) replaced=(\d+) retracted=(\d+) duplicates=(\d+) kept_in_log=(\d+) rejected=(\d+) \(scope=p-[0-9a-f]{24}\)$/;
  const SPECIALIST_SKIPPED_RE = /^skipped: no_verified_changes duplicates=(\d+) kept_in_log=(\d+) rejected=(\d+) \(scope=p-[0-9a-f]{24}\)$/;
  const SPECIALIST_NO_PENDING_RE = /^skipped: no_pending_sources \(scope=p-[0-9a-f]{24}\)$/;
  const SPECIALIST_RECOVERED_RE = /^completed: recovered_partial_commit \(scope=p-[0-9a-f]{24}\)$/;

  const STATUS = {
    completed: ["badge-accent", () => L("已完成", "Done")],
    skipped: ["badge-muted", () => L("已跳过", "Skipped")],
    failed: ["badge-bad", () => L("失败", "Failed")],
    conflict: ["badge-warning", () => L("有冲突", "Conflict")],
    unknown: ["badge-warning", () => L("结果未知", "Unknown")],
    not_run: ["badge-muted", () => L("未运行", "Not run")],
    pending: ["badge-muted", () => L("排队中", "Queued")],
    running: ["badge-run", () => L("进行中", "Running")],
  };

  function say(text, bad = false) {
    const notice = $("notice");
    if (!notice) return;
    notice.textContent = text;
    notice.classList.toggle("error", bad);
  }

  const cleanStr = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);

  function schedule() {
    const raw = data?.schedule || {};
    return {
      version: 1,
      enabled: Boolean(raw.enabled),
      time: typeof raw.time === "string" && raw.time ? raw.time : "23:30",
      seat: cleanStr(raw.seat),
      provider: cleanStr(raw.provider),
      account: cleanStr(raw.account),
      model: cleanStr(raw.model),
      effort: cleanStr(raw.effort),
      prefilter: Boolean(raw.prefilter),
    };
  }

  const providers = () => S.PROVIDERS || [];
  const providerName = (p) => S.PROVIDER_NAMES?.[p] || p;
  const modelText = (id) => (AN.modelName ? AN.modelName(id) : id);
  const catalogReady = () => Boolean(S.detected && Object.keys(S.detected).length > 0);
  const isInstalled = (p) => S.detected?.[p]?.installed === true;

  const registeredAccounts = () => [...(S.accounts || []), ...(S.clean || [])];
  const accountsOf = (p) => [null, ...registeredAccounts().filter((a) => a.provider === p).map((a) => a.id)];
  const accountEntry = (p, id) => (id ? registeredAccounts().find((a) => a.id === id && a.provider === p) || null : null);
  const accountLabel = (p, id) => {
    if (!id) return S.defaultLabels?.[p] || "";
    const entry = accountEntry(p, id);
    if (!entry) return null;
    return entry.kind === "clean" ? L(`${entry.label} · 干净`, `${entry.label} · clean`) : entry.label;
  };
  const cliValue = (p, account) => (account ? `${p}@${account}` : p);
  const parseCli = (value) => {
    const i = value.indexOf("@");
    return i < 0 ? { provider: value, account: null } : { provider: value.slice(0, i), account: value.slice(i + 1) || null };
  };
  const cliDisplay = (p, account) => {
    const label = accountLabel(p, account);
    return providerName(p) + (label ? L(`（${label}）`, ` (${label})`) : "");
  };

  // Matches dream/catalog.rs::model_problem by reusing member-models.js shared catalog helpers.
  const knownModelsOf = (p) => (S.getAllModelIds ? S.getAllModelIds(p) : []);
  const availableModelsOf = (p) => {
    const all = knownModelsOf(p);
    const pool = S.listedPool?.(p);
    return Array.isArray(pool) ? pool.filter((id) => S.hasModel(p, all, id)) : all;
  };
  const effortLevelsOf = (p, model) => (p && model && S.effortLevels ? S.effortLevels(p, model) : []);
  const nativeEffortOf = (p, model) => (p && model && S.cliEffort ? S.cliEffort(p, model) : null);

  function legacySeatEntry(seatId) {
    if (!seatId || !Array.isArray(data?.seats)) return null;
    return data.seats.find((item) => item.id === seatId) || null;
  }

  function inspectTarget(s) {
    const hasDirectFields = Boolean(s.provider || s.account || s.model || s.effort);
    if (s.seat && hasDirectFields) {
      return {
        kind: "invalid",
        runnable: false,
        issue: L("当前同时包含旧工位与模型直选，请重新选择模型", "Both a legacy seat and a direct model are set; choose a model again"),
      };
    }
    if (s.seat) {
      const entry = legacySeatEntry(s.seat);
      if (!entry) {
        return {
          kind: "legacy",
          runnable: false,
          legacy: null,
          issue: L(`旧工位「${s.seat}」已不可用，不会自动替换；请改选上方模型`, `Legacy seat “${s.seat}” is unavailable and will not be replaced; choose a model above`),
        };
      }
      const desc = entry.model ? `${entry.label || entry.id} · ${modelText(entry.model)}` : (entry.label || entry.id);
      return {
        kind: "legacy",
        runnable: true,
        legacy: entry,
        note: L(`当前沿用旧工位：${desc}（改选上方模型后会移除旧工位）`, `Using legacy seat: ${desc} (choosing a model above removes the legacy seat)`),
      };
    }
    if (!hasDirectFields) return { kind: "empty", runnable: false };
    if (!s.provider || !s.model) {
      return {
        kind: "invalid",
        runnable: false,
        issue: L("模型配置不完整，请重新选择客户端与具体模型", "Model selection is incomplete; choose a client and concrete model"),
      };
    }
    if (!catalogReady()) return { kind: "direct", runnable: true };

    const issues = [];
    if (!isInstalled(s.provider)) {
      issues.push(L(`客户端「${providerName(s.provider)}」未安装或不可用，未自动替换`, `Client “${providerName(s.provider)}” is not installed or unavailable; kept as saved`));
    }
    if (s.account && S.accountsError) {
      issues.push(L(`无法确认所选账号：${S.accountsError}`, `Could not verify selected account: ${S.accountsError}`));
    } else if (s.account && !accountEntry(s.provider, s.account)) {
      issues.push(L(`账号「${s.account}」已移除或不属于该客户端，未自动替换`, `Account “${s.account}” was removed or does not match this client; kept as saved`));
    }
    const known = knownModelsOf(s.provider);
    const models = availableModelsOf(s.provider);
    const modelOk = isInstalled(s.provider) && Boolean(S.hasModel?.(s.provider, models, s.model));
    if (isInstalled(s.provider) && !modelOk) {
      const detectErr = S.detected?.[s.provider]?.error;
      if (!known.length && detectErr) {
        issues.push(L(`无法获取「${providerName(s.provider)}」的模型列表：${detectErr}`, `Could not load models for “${providerName(s.provider)}”: ${detectErr}`));
      } else if (S.hasModel?.(s.provider, known, s.model)) {
        issues.push(L(`模型「${modelText(s.model)}」不在该客户端的可用模型中，未自动替换`, `Model “${modelText(s.model)}” is not in this client’s available models; kept as saved`));
      } else {
        issues.push(L(`模型「${modelText(s.model)}」当前不可用，未自动替换`, `Model “${modelText(s.model)}” is currently unavailable; kept as saved`));
      }
    }
    const levels = effortLevelsOf(s.provider, s.model);
    if (s.effort && isInstalled(s.provider) && modelOk && !levels.includes(s.effort)) {
      issues.push(L(`推理档「${s.effort}」不被当前模型支持，未自动替换`, `Effort “${s.effort}” is not supported by this model; kept as saved`));
    }
    return {
      kind: "direct",
      runnable: issues.length === 0,
      modelOk,
      issue: issues[0] || null,
    };
  }

  function buildPayload(change) {
    const next = { ...schedule(), ...change };
    const hasDirect = Boolean(next.provider || next.account || next.model || next.effort);
    return {
      version: 1,
      enabled: Boolean(next.enabled),
      time: next.time,
      seat: hasDirect ? null : next.seat,
      provider: hasDirect ? next.provider : null,
      account: hasDirect ? next.account : null,
      model: hasDirect ? next.model : null,
      effort: hasDirect ? next.effort : null,
      prefilter: Boolean(next.prefilter),
    };
  }

  async function save(change) {
    if (busy || !data) return;
    busy = true;
    stateVersion += 1;
    clearTimeout(pollTimer);
    render();
    try {
      data = await post("/app/memory/dream/settings", buildPayload(change));
      lastDataJson = JSON.stringify(data);
      if (Object.hasOwn(change, "time")) timeDraft = null;
      if (Object.hasOwn(change, "provider") || Object.hasOwn(change, "model")) draft = null;
      say(L("已保存", "Saved"));
    } catch (err) {
      say(err.message || L("保存失败", "Failed to save"), true);
    } finally {
      busy = false;
      pendingRender = false;
      render();
      watch();
    }
  }

  async function runNow() {
    if (busy || !data) return;
    busy = true;
    stateVersion += 1;
    clearTimeout(pollTimer);
    render();
    try {
      data = await post("/app/memory/dream/run", {});
      lastDataJson = JSON.stringify(data);
    } catch (err) {
      say(err.message || L("无法开始做梦", "Could not start dreaming"), true);
    } finally {
      busy = false;
      pendingRender = false;
      render();
      watch();
    }
  }

  function toggle(checked, label, onChange, disabled) {
    const input = h("input.switch-input", { type: "checkbox", checked, disabled, "aria-label": label });
    input.checked = checked;
    input.addEventListener("change", () => onChange(input.checked));
    return input;
  }

  function flushPendingRender() {
    if (!pendingRender || busy) return;
    pendingRender = false;
    render();
  }

  function selectBox(cls, label, value, options, onChange, disabled) {
    const select = h(`select.${cls}`, { disabled, "aria-label": label },
      ...options.map(([val, text, off]) => h("option", { value: val, selected: val === value, disabled: Boolean(off) }, text)));
    select.value = value;
    select.addEventListener("change", () => onChange(select.value));
    select.addEventListener("blur", flushPendingRender);
    return select;
  }

  function scheduleRow(disabled, target) {
    const s = schedule();
    const label = L("每天定时", "Daily");
    const shownTime = timeDraft ?? s.time;
    const time = h("input.dream-time", { type: "time", value: shownTime, disabled, "aria-label": L("时间", "Time") });
    time.value = shownTime;
    time.addEventListener("input", () => {
      timeDraft = time.value === schedule().time ? null : time.value;
    });
    time.addEventListener("change", () => {
      if (time.value) void save({ time: time.value });
    });
    time.addEventListener("blur", flushPendingRender);
    const toggleDisabled = disabled || (!s.enabled && (!target.runnable || Boolean(draft)));
    return h("div.s-row", {},
      h("span.s-label", {}, label),
      h("div.dream-inline", {}, time,
        toggle(Boolean(s.enabled), label, (on) => void save({ enabled: on }), toggleDisabled)));
  }

  function modelRows(disabled, target) {
    const s = schedule();
    const ready = catalogReady();
    const savedProvider = s.seat ? null : s.provider;
    const savedAccount = s.seat ? null : s.account;
    const savedModel = s.seat ? null : s.model;
    const savedEffort = s.seat ? null : s.effort;
    const currentProvider = draft ? draft.provider : savedProvider;
    const currentAccount = draft ? draft.account : savedAccount;
    const currentModel = draft ? null : savedModel;
    const currentEffort = draft ? null : savedEffort;
    const shownCli = currentProvider ? cliValue(currentProvider, currentAccount) : "";

    const cliOptions = [];
    const seenCli = new Set();
    for (const p of providers()) {
      const installed = isInstalled(p);
      const models = availableModelsOf(p);
      if (!installed && p !== currentProvider) continue;
      for (const account of accountsOf(p)) {
        const val = cliValue(p, account);
        const isCurrent = val === shownCli;
        if (!ready && !isCurrent) continue;
        const suffix = !ready ? ""
          : !installed ? L("（未安装）", " (not installed)")
            : !models.length ? L("（没有可选模型）", " (no models available)") : "";
        cliOptions.push([val, cliDisplay(p, account) + suffix, Boolean(suffix) && !isCurrent]);
        seenCli.add(val);
      }
    }
    if (currentProvider && !seenCli.has(shownCli)) {
      const label = currentAccount
        ? (ready
          ? L(`${providerName(currentProvider)}（已移除的账号：${currentAccount}）`, `${providerName(currentProvider)} (removed account: ${currentAccount})`)
          : L(`${providerName(currentProvider)}（${currentAccount}）`, `${providerName(currentProvider)} (${currentAccount})`))
        : providerName(currentProvider) + (ready && !isInstalled(currentProvider) ? L("（未安装）", " (not installed)") : "");
      cliOptions.push([shownCli, label, ready]);
    }
    const placeholder = s.seat && !draft ? L("改用直选模型", "Choose a model")
      : cliOptions.some(([, , off]) => !off) || !ready ? L("请选择客户端", "Choose client")
        : L("没有可用客户端", "No clients available");
    const cliMenu = [["", placeholder], ...cliOptions];

    const models = currentProvider ? availableModelsOf(currentProvider) : [];
    const matchedModel = currentProvider && currentModel ? S.findModel?.(currentProvider, models, currentModel) : null;
    const shownModel = matchedModel || currentModel || "";
    const modelOptions = [];
    if (!currentProvider) {
      modelOptions.push(["", "—"]);
    } else {
      if (currentModel && !matchedModel) {
        const suffix = ready ? L("（不可用）", " (unavailable)") : "";
        modelOptions.push([currentModel, modelText(currentModel) + suffix, ready]);
      } else if (!currentModel) {
        modelOptions.push(["", L("请选择模型", "Choose model")]);
      }
      for (const id of models) modelOptions.push([id, modelText(id), false]);
    }

    const levels = currentProvider && currentModel ? effortLevelsOf(currentProvider, currentModel) : [];
    const nativeEff = currentProvider && currentModel ? nativeEffortOf(currentProvider, currentModel) : null;
    const defaultEffLabel = nativeEff
      ? L(`原生默认（${nativeEff}）`, `Native default (${nativeEff})`)
      : L("原生默认", "Native default");
    const effortMissing = Boolean(currentEffort && !levels.includes(currentEffort));
    const effortOptions = !currentProvider || !currentModel
      ? [["", "—"]]
      : levels.length || currentEffort
        ? [
          ["", defaultEffLabel],
          ...(effortMissing ? [[currentEffort, ready ? L(`${currentEffort}（不支持）`, `${currentEffort} (unsupported)`) : currentEffort, ready]] : []),
          ...levels.map((l) => [l, l, false]),
        ]
        : [["", "—"]];

    const onPickCli = (value) => {
      if (!value) {
        draft = null;
        if (s.seat || s.provider || s.account || s.model || s.effort || s.enabled) {
          return void save({ seat: null, provider: null, account: null, model: null, effort: null, enabled: false });
        }
        return render();
      }
      const { provider: nextProvider, account: nextAccount } = parseCli(value);
      const nextModels = availableModelsOf(nextProvider);
      if (!nextModels.length) return;
      // Returning to the saved CLI/account cancels the pending draft without writing.
      if (!s.seat && nextProvider === savedProvider && nextAccount === savedAccount) {
        draft = null;
        return render();
      }
      // Switching account on the same CLI keeps an already-valid chosen model and supported effort.
      if (!s.seat && nextProvider === savedProvider && savedModel && S.hasModel?.(nextProvider, nextModels, savedModel)) {
        const nextLevels = effortLevelsOf(nextProvider, savedModel);
        const nextEffort = savedEffort && nextLevels.includes(savedEffort) ? savedEffort : null;
        return void save({ seat: null, provider: nextProvider, account: nextAccount, model: savedModel, effort: nextEffort });
      }
      // Changing CLI enters a pending draft until the user picks a concrete model.
      draft = { provider: nextProvider, account: nextAccount };
      render();
    };

    const onPickModel = (model) => {
      if (!currentProvider || !model) return;
      const nextLevels = effortLevelsOf(currentProvider, model);
      const nextEffort = !draft && savedEffort && nextLevels.includes(savedEffort) ? savedEffort : null;
      void save({ seat: null, provider: currentProvider, account: currentAccount, model, effort: nextEffort });
    };

    const onPickEffort = (effort) => {
      if (draft || !currentProvider || !currentModel) return;
      void save({ seat: null, provider: currentProvider, account: currentAccount, model: currentModel, effort: effort || null });
    };

    const cliDisabled = disabled || (!cliOptions.length && !shownCli);
    const modelDisabled = disabled || !currentProvider || (!models.length && !currentModel);
    const effortDisabled = disabled || Boolean(draft) || !currentProvider || !currentModel || (ready && !target.modelOk) || (!levels.length && !currentEffort);

    const rows = [
      h("div.s-row", {},
        h("span.s-label", {}, L("模型", "Model")),
        h("div.dream-model-picks", {},
          selectBox("dream-cli", L("客户端与账号", "Client and account"), shownCli, cliMenu, onPickCli, cliDisabled),
          selectBox("dream-model", L("模型", "Model"), shownModel, modelOptions, onPickModel, modelDisabled),
          selectBox("dream-effort", L("推理档", "Effort"), currentEffort || "", effortOptions, onPickEffort, effortDisabled),
        )),
    ];
    if (draft) {
      const hint = s.seat
        ? L(`请为「${cliDisplay(draft.provider, draft.account)}」选定具体模型后保存（保存前保持原旧工位）`, `Choose a concrete model for “${cliDisplay(draft.provider, draft.account)}” to save (legacy seat kept until saved)`)
        : L(`请为「${cliDisplay(draft.provider, draft.account)}」选定具体模型后保存`, `Choose a concrete model for “${cliDisplay(draft.provider, draft.account)}” to save`);
      rows.push(h("div.s-row.dream-note-row", {},
        h("span.s-muted.dream-note", { role: "status" }, hint)));
    } else if (target.issue) {
      rows.push(h("div.s-row.dream-note-row", {},
        h("span.dream-note.is-bad", { role: "status" }, target.issue)));
    } else if (target.note) {
      rows.push(h("div.s-row.dream-note-row", {},
        h("span.s-muted.dream-note", {}, target.note)));
    }
    return rows;
  }

  function prefilterRow(disabled) {
    const label = L("先用打分过滤闲聊", "Prefilter with scoring");
    return h("div.s-row", {}, h("span.s-label", {}, label),
      toggle(Boolean(schedule().prefilter), label, (on) => void save({ prefilter: on }), disabled));
  }

  function lastText(last) {
    if (data.running || last?.state === "running") return L(`正在整理 ${last?.day || ""}`, `Dreaming ${last?.day || ""}`);
    if (!last) return L("还没做过梦", "No dreams yet");
    const when = `${last.day}${last.trigger === "manual" ? L(" · 手动", " · manual") : ""}`;
    if (last.state === "interrupted") return L(`${when} · 中断，部分结果未知`, `${when} · interrupted, some results unknown`);
    if (last.error) return `${when} · ${last.error}`;
    if (!last.items?.length) return L(`${when} · 没有新材料`, `${when} · nothing new`);
    return when;
  }

  function runRow(disabled, target) {
    const last = data.last;
    const running = Boolean(data.running);
    const btn = h("button", { type: "button", disabled: disabled || running || Boolean(draft) || !target.runnable }, L("立即做梦", "Dream now"));
    btn.addEventListener("click", () => void runNow());
    return h("div.s-row", {},
      h(`span.s-label.dream-last${last?.error ? ".is-bad" : ""}`, { title: last?.error || "" }, lastText(last)),
      btn);
  }

  function formatItemSummary(item) {
    const raw = typeof item.summary === "string" ? item.summary : "";
    if (!raw || item.bot == null || (item.status !== "completed" && item.status !== "skipped")) return raw;
    let m = item.status === "completed" ? raw.match(SPECIALIST_COMPLETED_RE) : null;
    if (m) {
      const [, promoted, replaced, retracted, duplicates, kept, rejected] = m.map(Number);
      const parts = [];
      if (promoted) parts.push(L(`新增方法 ${promoted} 条`, `${promoted} promoted`));
      if (replaced) parts.push(L(`替换方法 ${replaced} 条`, `${replaced} replaced`));
      if (retracted) parts.push(L(`撤销方法 ${retracted} 条`, `${retracted} retracted`));
      if (kept) parts.push(L(`保留日志 ${kept} 条`, `${kept} kept in log`));
      if (duplicates) parts.push(L(`重复 ${duplicates} 条`, `${duplicates} duplicate`));
      if (rejected) parts.push(L(`未通过校验 ${rejected} 条`, `${rejected} rejected`));
      return parts.length ? parts.join(L("，", ", ")) : L("已更新方法", "Methods updated");
    }
    m = item.status === "skipped" ? raw.match(SPECIALIST_SKIPPED_RE) : null;
    if (m) {
      const [, duplicates, kept, rejected] = m.map(Number);
      const parts = [];
      if (kept) parts.push(L(`保留日志 ${kept} 条`, `${kept} kept in log`));
      if (duplicates) parts.push(L(`重复 ${duplicates} 条`, `${duplicates} duplicate`));
      if (rejected) parts.push(L(`未通过校验 ${rejected} 条`, `${rejected} rejected`));
      const head = L("未写入新方法", "No new methods");
      return parts.length ? `${head} · ${parts.join(L("，", ", "))}` : head;
    }
    if (item.status === "skipped" && SPECIALIST_NO_PENDING_RE.test(raw)) {
      return L("没有待整理的新观察", "No new observations");
    }
    if (item.status === "completed" && SPECIALIST_RECOVERED_RE.test(raw)) {
      return L("已恢复上次未完成写入", "Recovered partial commit");
    }
    return raw;
  }

  function itemRows() {
    const items = Array.isArray(data.last?.items) ? data.last.items : [];
    return items.map((item) => {
      const [cls, text] = STATUS[item.status] || STATUS.unknown;
      const name = item.bot == null ? L("通用记忆", "General memory") : (data.names?.[item.bot] || item.bot);
      const summary = formatItemSummary(item);
      return h("div.s-row.dream-item", { title: item.summary || "" },
        h("span.dream-item-name", {}, name, summary ? h("span.s-muted.dream-item-summary", {}, summary) : null),
        h(`span.badge.${cls}`, {}, text()));
    });
  }

  function isEditingControl() {
    const active = document.activeElement;
    if (!active || !root?.contains?.(active)) return false;
    return active.tagName === "SELECT" || (active.tagName === "INPUT" && active.className?.includes("dream-time"));
  }

  function renderRunSection(disabled, target) {
    if (!statusBox) return;
    statusBox.replaceChildren(runRow(disabled, target), ...itemRows());
  }

  function render() {
    if (!root || !data) return;
    const disabled = busy || Boolean(data.error);
    const target = inspectTarget(schedule());
    if (data.error) say(data.error, true);
    statusBox = h("div.s-wrap.dream-run-section");
    renderRunSection(disabled, target);
    root.replaceChildren(
      h("h2.s-title", {}, L("做梦", "Dreaming")),
      h("div.s-card", {},
        scheduleRow(disabled, target),
        ...modelRows(disabled, target),
        prefilterRow(disabled),
        statusBox),
    );
  }

  const visible = () => !$("pane-memory")?.hidden && !document.hidden;
  const shouldPoll = () => visible() && Boolean(data?.running || data?.schedule?.enabled);
  const controlsKey = (d) => JSON.stringify({ schedule: d?.schedule || null, seats: d?.seats || null, error: d?.error || null });

  // Poll while visible and either a run is active or a daily schedule is enabled.
  function watch() {
    clearTimeout(pollTimer);
    pollTimer = 0;
    if (shouldPoll()) {
      const delay = data?.running ? POLL_MS : IDLE_POLL_MS;
      pollTimer = setTimeout(() => void refresh(true), delay);
    }
  }

  async function refresh(fromPoll = false) {
    if (!root || busy) return;
    if (fromPoll && (!visible() || inFlight > 0)) {
      if (!visible()) watch();
      return;
    }
    const seq = ++stateVersion;
    inFlight += 1;
    try {
      const next = await load("/app/memory/dream");
      if (busy || seq !== stateVersion) return;
      const nextJson = JSON.stringify(next);
      if (fromPoll && data && nextJson === lastDataJson) return;
      const prevControls = data ? controlsKey(data) : null;
      data = next;
      lastDataJson = nextJson;
      if (fromPoll && statusBox && (isEditingControl() || prevControls === controlsKey(next))) {
        const disabled = busy || Boolean(data.error);
        renderRunSection(disabled, inspectTarget(schedule()));
        if (isEditingControl() && prevControls !== controlsKey(next)) pendingRender = true;
      } else {
        pendingRender = false;
        render();
      }
    } catch (err) {
      if (!busy && seq === stateVersion) {
        say(err.message || L("无法读取做梦设置", "Failed to load dreaming settings"), true);
      }
    } finally {
      inFlight -= 1;
      if (inFlight === 0) watch();
    }
  }

  function onVisibilityOrRoute() {
    if (visible()) void refresh();
    else watch();
  }

  document.addEventListener("visibilitychange", onVisibilityOrRoute);
  addEventListener("focus", () => visible() && void refresh());
  addEventListener("hashchange", onVisibilityOrRoute);
  addEventListener("agentnave:accounts-changed", () => render());
  addEventListener("agentnave:model-names", () => render());
  window.AgentNaveMemoryDream = { load: refresh, render };
  if (!$("pane-memory")?.hidden) void refresh();
}
