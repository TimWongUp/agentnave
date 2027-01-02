"use strict";
// Auto-organize memory block on the general-memory page. Proposals waiting for adoption sit in
// their own card on top. Below: idle auto-organize toggle, direct CLI/account/model/effort choice
// (or legacy seat display), last actual change summary, and a two-view activity area: "Recent"
// (memories written or adopted in the last 24h) or "All records" (full timeline, minus the
// proposals already on top), so a memory never shows twice. Manual run stays beside the view switch.
// Repository lessons live apart in a folded "Project lessons" block with their own switch.
// With general memory off and specialists on (ADR-0181) the block moves to the specialists page and
// keeps only what organizes their methods: switch, model, manual run, and their records with undo.
{
  const { h, $, L, load, post, isHidden, onVisibility } = AN;
  const S = AN.settings ||= {};
  const root = $("memory-dream");
  const POLL_MS = 3000;
  const IDLE_POLL_MS = 5000;
  const REGRET_WINDOW_MS = 24 * 60 * 60 * 1000;

  let data = null;
  let lastDataJson = "";
  let busy = false;
  let inFlight = 0;
  let stateVersion = 0;
  let pollTimer = 0;
  let draft = null; // Pending { provider, account } while waiting for the user to pick a concrete model.
  let pendingRender = false;
  let recordsOpen = false;
  let recordsFilter = "";

  let lessonsOpen = false;
  let collectExceptionsOpen = false;
  let statusBox = null;
  let usageBox = null;
  let usage;
  let usageVersion = 0;
  let pendingSlot = null;
  let collectSlot = null;
  let lessonsSlot = null;
  const openDigests = new Set();

  const SPECIALIST_COMPLETED_RE = /^completed: promoted=(\d+) replaced=(\d+) retracted=(\d+) duplicates=(\d+) kept_in_log=(\d+) rejected=(\d+) \(scope=p-[0-9a-f]{24}\)$/;
  const SPECIALIST_RECOVERED_RE = /^completed: recovered_partial_commit \(scope=p-[0-9a-f]{24}\)$/;
  const GENERAL_SUMMARY_RE = /^通用记忆\s+\d{4}-\d{2}-\d{2}：\d+\s*个来源，(.+?)(?:；提醒：.*)?[。.]?$/;
  const LEGACY_NO_CHANGE_RE = /没有改动/;
  const DIFF_COUNTS_RE = /\+(\d+)\/-(\d+)/g;
  const SCOPE_SUFFIX_RE = /\s*\(scope=p-[0-9a-f]{24}\)/g;

  function say(text, bad = false) {
    const notice = $("notice");
    if (!notice) return;
    notice.textContent = text;
    notice.classList.toggle("error", bad);
  }

  const methodsOnly = () => {
    const on = AN.extensions?.();
    return Boolean(on && on.memory_dream === false && on.specialists === true);
  };
  // A run may hold items of both kinds; only those of an extension that is on are shown.
  const kindShown = (item) => AN.extensions?.()?.[item?.bot == null ? "memory_dream" : "specialists"] !== false;
  const shownRun = (run) => (Array.isArray(run?.items) ? { ...run, items: run.items.filter(kindShown) } : run);
  function place() {
    const home = methodsOnly() ? $("bot-methods") : $("pane-memory");
    if (home && root.parentElement !== home) home.append?.(root);
  }

  const cleanStr = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);

  function schedule() {
    const raw = data?.schedule || {};
    const collectDisabled = Array.isArray(raw.collect_disabled_apps)
      ? raw.collect_disabled_apps
        .filter((k) => typeof k === "string" && k.trim())
        .map((k) => k.trim().toLowerCase())
      : [];
    return {
      version: 1,
      enabled: Boolean(raw.enabled),
      seat: cleanStr(raw.seat),
      provider: cleanStr(raw.provider),
      account: cleanStr(raw.account),
      model: cleanStr(raw.model),
      effort: cleanStr(raw.effort),
      repo_lessons: raw.repo_lessons === true,
      collect_disabled_apps: [...new Set(collectDisabled)],
    };
  }

  const providers = () => S.PROVIDERS || [];
  const providerName = (p) => S.PROVIDER_NAMES?.[p] || p;
  const modelText = (p, id) => S.modelText?.(p, id) ?? (AN.modelName ? AN.modelName(id) : id);
  const modelChoice = (p, id) => S.modelChoice?.(p, id) ?? modelText(p, id);
  const catalogReady = () => Boolean(S.detected && Object.keys(S.detected).length > 0);
  const isInstalled = (p) => S.detected?.[p]?.installed === true;

  const registeredAccounts = () => [...(S.accounts || []), ...(S.clean || [])];
  const accountsOf = (p) => [null, ...registeredAccounts().filter((a) => a.provider === p).map((a) => a.id)];
  const accountEntry = (p, id) => (id ? registeredAccounts().find((a) => a.id === id && a.provider === p) || null : null);
  const accountLabel = (p, id) => {
    if (!id) return S.defaultLabels?.[p] || "";
    const entry = accountEntry(p, id);
    if (!entry) return null;
    return entry.kind === "clean" ? L(`${entry.label} · 干净`, `${entry.label} · isolated`) : entry.label;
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

  // Matches dream/catalog.rs::model_problem and member_policy.py (scenario=False, mode="task").
  const EFFORT_ORDER = ["off", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"];
  const sortEfforts = (list) => {
    const rank = (e) => {
      const idx = EFFORT_ORDER.indexOf(e);
      return idx < 0 ? EFFORT_ORDER.length : idx;
    };
    return [...new Set(list.filter((e) => typeof e === "string" && e))].sort((a, b) => rank(a) - rank(b));
  };
  const cliConfirmed = (p) => {
    const modes = S.currentDoc?.modes;
    if (!modes || typeof modes !== "object") return true;
    const hasTask = Object.hasOwn(modes, "task");
    const hasDiscussion = Object.hasOwn(modes, "discussion");
    if (hasTask && hasDiscussion) {
      return Object.values(modes).some((sel) => sel && typeof sel === "object" && Object.hasOwn(sel, p));
    }
    return !hasTask || (modes.task && typeof modes.task === "object" && Object.hasOwn(modes.task, p));
  };
  const allowedPoolOf = (p) => {
    const cli = S.currentDoc?.clis?.[p];
    if (cli && Object.hasOwn(cli, "allowed_models")) {
      return Array.isArray(cli.allowed_models) ? cli.allowed_models : null;
    }
    const modes = S.currentDoc?.modes;
    const selection = modes?.task?.[p] ?? modes?.discussion?.[p];
    return Array.isArray(selection?.models) && selection.models.length ? selection.models : null;
  };
  const savedModelName = (p, id) => {
    const models = S.currentDoc?.clis?.[p]?.models;
    return (id && models && S.findModel?.(p, Object.keys(models), id)) || id;
  };
  const knownModelsOf = (p) => (S.getAllModelIds ? S.getAllModelIds(p) : []);
  const availableModelsOf = (p) => {
    const all = knownModelsOf(p);
    const pool = allowedPoolOf(p);
    return Array.isArray(pool) ? pool.filter((id) => S.hasModel(p, all, id)) : all;
  };
  const effortLevelsOf = (p, model) => {
    if (!p || !model) return [];
    const saved = savedModelName(p, model);
    const shared = S.currentDoc?.clis?.[p]?.models?.[saved] || {};
    if (Array.isArray(shared.efforts) && shared.efforts.length) {
      return sortEfforts(shared.efforts);
    }
    const listed = (S.detected?.[p]?.models || []).find(
      (m) => m.id === model || m.aliases?.includes(model),
    );
    const own = listed?.efforts;
    const detectedEfforts = Array.isArray(own) ? own : S.detected?.[p]?.efforts || [];
    return sortEfforts([...detectedEfforts, shared.effort]);
  };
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
      const desc = entry.model ? `${entry.label || entry.id} · ${modelText(entry.provider, entry.model)}` : (entry.label || entry.id);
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
    if (!catalogReady()) return { kind: "direct", runnable: false };

    const issues = [];
    const installed = isInstalled(s.provider);
    const confirmed = cliConfirmed(s.provider);
    const cliUsable = installed && confirmed;
    if (!installed) {
      issues.push(L(`客户端「${providerName(s.provider)}」未安装或不可用，未自动替换`, `Client “${providerName(s.provider)}” is not installed or unavailable; kept as saved`));
    } else if (!confirmed) {
      issues.push(L(`客户端「${providerName(s.provider)}」未在应用里启用，未自动替换`, `Client “${providerName(s.provider)}” is disabled in the App; kept as saved`));
    }
    if (s.account && S.accountsError) {
      issues.push(L(`无法确认所选账号：${S.accountsError}`, `Could not verify selected account: ${S.accountsError}`));
    } else if (s.account && !accountEntry(s.provider, s.account)) {
      issues.push(L(`账号「${s.account}」已移除或不属于该客户端，未自动替换`, `Account “${s.account}” was removed or does not match this client; kept as saved`));
    }
    const known = knownModelsOf(s.provider);
    const models = availableModelsOf(s.provider);
    const modelOk = cliUsable && Boolean(S.hasModel?.(s.provider, models, s.model));
    if (cliUsable && !modelOk) {
      const detectErr = S.detected?.[s.provider]?.error;
      if (!known.length && detectErr) {
        issues.push(L(`无法获取「${providerName(s.provider)}」的模型列表：${detectErr}`, `Could not load models for “${providerName(s.provider)}”: ${detectErr}`));
      } else if (S.hasModel?.(s.provider, known, s.model)) {
        issues.push(L(`模型「${modelText(s.provider, s.model)}」不在该客户端的可用模型中，未自动替换`, `Model “${modelText(s.provider, s.model)}” is not in this client’s available models; kept as saved`));
      } else {
        issues.push(L(`模型「${modelText(s.provider, s.model)}」当前不可用，未自动替换`, `Model “${modelText(s.provider, s.model)}” is currently unavailable; kept as saved`));
      }
    }
    const levels = effortLevelsOf(s.provider, s.model);
    if (s.effort && cliUsable && modelOk && !levels.includes(s.effort)) {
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
      seat: hasDirect ? null : next.seat,
      provider: hasDirect ? next.provider : null,
      account: hasDirect ? next.account : null,
      model: hasDirect ? next.model : null,
      effort: hasDirect ? next.effort : null,
      ...(next.repo_lessons ? { repo_lessons: true } : {}),
      ...(next.collect_disabled_apps?.length ? { collect_disabled_apps: next.collect_disabled_apps } : {}),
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
      say(err.message || L("无法开始整理", "Could not start organizing"), true);
    } finally {
      busy = false;
      pendingRender = false;
      render();
      watch();
    }
  }

  async function adoptProposal(runId, proposalIndex) {
    if (busy || !data) return;
    busy = true;
    stateVersion += 1;
    clearTimeout(pollTimer);
    render();
    try {
      const next = await post("/app/memory/dream/adopt", { run_id: runId, proposal_index: proposalIndex });
      const res = next?.result;
      data = next;
      lastDataJson = JSON.stringify(data);
      const msg = formatDisplayText(res?.summary) || L("已采纳", "Adopted");
      say(msg, res?.status === "conflict");
    } catch (err) {
      say(err.message || L("采纳失败", "Failed to adopt"), true);
    } finally {
      busy = false;
      pendingRender = false;
      render();
      watch();
    }
  }

  async function dismissProposal(runId, proposalIndex) {
    if (busy || !data) return;
    busy = true;
    stateVersion += 1;
    clearTimeout(pollTimer);
    render();
    try {
      const next = await post("/app/memory/dream/dismiss", { run_id: runId, proposal_index: proposalIndex });
      const res = next?.result;
      data = next;
      lastDataJson = JSON.stringify(data);
      const msg = formatDisplayText(res?.summary) || L("已忽略", "Dismissed");
      say(msg, res?.status === "conflict");
    } catch (err) {
      say(err.message || L("忽略失败", "Failed to dismiss"), true);
    } finally {
      busy = false;
      pendingRender = false;
      render();
      watch();
    }
  }

  // target: null undoes the whole run; { applied_index } or { proposal_index } deletes one memory.
  async function undoRun(runId, target = null) {
    if (busy || !data) return;
    busy = true;
    stateVersion += 1;
    clearTimeout(pollTimer);
    render();
    try {
      const next = await post("/app/memory/dream/undo", { run_id: runId, ...target });
      const res = next?.result;
      data = next;
      lastDataJson = JSON.stringify(data);
      const fallback = L("已撤销", "Undone");
      const msg = formatDisplayText(res?.summary) || fallback;
      say(msg, res?.status === "conflict");
    } catch (err) {
      say(err.message || L("撤销失败", "Failed to undo"), true);
    } finally {
      busy = false;
      pendingRender = false;
      render();
      watch();
    }
  }

  async function openPage(page) {
    if (!page) return;
    try {
      await post("/app/memory/dream/open", { page });
    } catch (err) {
      say(err.message || L("无法打开页面", "Could not open page"), true);
    }
  }

  async function deleteExternalLine(page, line) {
    if (busy || !data) return;
    busy = true;
    stateVersion += 1;
    clearTimeout(pollTimer);
    render();
    try {
      const res = await post("/app/memory/delete-line", { page, line });
      const next = await load("/app/memory/dream").catch(() => null);
      if (next) {
        data = next;
        lastDataJson = JSON.stringify(data);
      }
      const firstFail = Array.isArray(res?.failures) ? res.failures[0] : null;
      if (firstFail) {
        say(firstFail?.error || L("已删除，但部分宿主同步失败", "Deleted, but some host updates failed"), true);
      } else {
        say(L("已删除", "Deleted"));
      }
    } catch (err) {
      say(err.message || L("删除失败", "Failed to delete"), true);
    } finally {
      busy = false;
      pendingRender = false;
      render();
      watch();
    }
  }

  function setRecordsOpen(open) {
    if (recordsOpen === open) return;
    recordsOpen = open;
    rerenderStatus();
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

  function autoToggleRow(disabled, target) {
    const s = schedule();
    const label = L("后台空闲时自动整理", "Auto-organize when idle");
    const toggleDisabled = disabled || (!s.enabled && (!target.runnable || Boolean(draft)));
    return h("div.s-row", {},
      h("span.s-label", {}, label),
      toggle(Boolean(s.enabled), label, (on) => void save({ enabled: on }), toggleDisabled));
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
      const confirmed = cliConfirmed(p);
      const models = availableModelsOf(p);
      if ((!installed || !confirmed) && p !== currentProvider) continue;
      for (const account of accountsOf(p)) {
        const val = cliValue(p, account);
        const isCurrent = val === shownCli;
        if (!ready && !isCurrent) continue;
        const suffix = !ready ? ""
          : !installed ? L("（未安装）", " (not installed)")
            : !confirmed ? L("（未启用）", " (disabled)")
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
        : providerName(currentProvider) + (ready && !isInstalled(currentProvider)
          ? L("（未安装）", " (not installed)")
          : ready && !cliConfirmed(currentProvider) ? L("（未启用）", " (disabled)") : "");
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
        modelOptions.push([currentModel, modelText(currentProvider, currentModel) + suffix, ready]);
      } else if (!currentModel) {
        modelOptions.push(["", L("请选择模型", "Choose model")]);
      }
      for (const id of models) modelOptions.push([id, modelChoice(currentProvider, id), false]);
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
      if (!isInstalled(nextProvider) || !cliConfirmed(nextProvider)) return;
      const nextModels = availableModelsOf(nextProvider);
      if (!nextModels.length) return;
      if (!s.seat && nextProvider === savedProvider && nextAccount === savedAccount) {
        draft = null;
        return render();
      }
      if (!s.seat && nextProvider === savedProvider && savedModel && S.hasModel?.(nextProvider, nextModels, savedModel)) {
        const nextLevels = effortLevelsOf(nextProvider, savedModel);
        const nextEffort = savedEffort && nextLevels.includes(savedEffort) ? savedEffort : null;
        return void save({ seat: null, provider: nextProvider, account: nextAccount, model: savedModel, effort: nextEffort });
      }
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
    const modelDisabled = disabled || !currentProvider || (ready && (!isInstalled(currentProvider) || !cliConfirmed(currentProvider))) || (!models.length && !currentModel);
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

  const errorLabels = new Map([
    ["project_leak_detected", ["含项目专属信息，不能写入通用方法", "Project-specific details cannot be saved as a shared method"]],
    ["unknown_source", ["找不到引用的来源", "The cited source was not found"]],
    ["source_changed", ["整理期间来源已变更", "The source changed during processing"]],
    ["no_pending_source_cited", ["未引用本次待整理的来源", "No pending source was cited"]],
    ["untrusted_origin_source", ["引用的来源不可信", "The cited source has an untrusted origin"]],
    ["target_text_mismatch", ["原文与待修改内容不一致", "The original text no longer matches"]],
    ["concurrent_modification", ["整理期间文件被其他操作修改", "Another operation changed the file"]],
    ["missing_sources", ["缺少来源", "Missing sources"]],
    ["invalid_source_format", ["来源格式有误", "Invalid source format"]],
    ["out_of_scope_source", ["来源超出本次整理范围", "Source outside this run’s scope"]],
    ["secret_detected", ["内容可能包含密钥", "Possible secret detected"]],
    ["duplicate_method", ["已有相同方法", "Method already exists"]],
  ]);

  function formatDisplayText(text) {
    if (typeof text !== "string") return "";
    return text
      .replace(SCOPE_SUFFIX_RE, "")
      .replace(/\b[a-z]+(?:_[a-z]+)+\b/g, (code) => {
        const label = errorLabels.get(code);
        return label ? `${L(...label)} (${code})` : code;
      })
      .replace(/\s{2,}/g, " ")
      .trim();
  }

  function isChangedItem(item) {
    if (!item || item.status !== "completed") return false;
    if (typeof item.changed === "boolean") return item.changed;
    if (item.stats && typeof item.stats.memory_applied === "number") return item.stats.memory_applied > 0;
    if (item.status_code === "no_changes") return false;
    const raw = typeof item.summary === "string" ? item.summary : "";
    if (item.bot == null && LEGACY_NO_CHANGE_RE.test(raw)) return false;
    // A general run that only touched repo lessons changed no memory page.
    if (item.bot == null && GENERAL_SUMMARY_RE.test(raw) && formatGeneralDetail(raw) === null) return false;
    return true;
  }

  function isProblemItem(item) {
    return Boolean(item && (item.status === "failed" || item.status === "conflict" || item.status === "unknown"));
  }

  function itemName(item) {
    if (item.bot == null) return L("通用记忆", "General memory");
    return data?.names?.[item.bot] || L("专业员工", "Specialist");
  }

  function formatGeneralDetail(raw) {
    const m = raw.match(GENERAL_SUMMARY_RE);
    if (!m) return null;
    let added = 0;
    let removed = 0;
    let matched = false;
    const memoryPart = m[1].split("；").filter((part) => !isRepoPage(part.trim())).join("；");
    for (const hit of memoryPart.matchAll(DIFF_COUNTS_RE)) {
      added += Number(hit[1]);
      removed += Number(hit[2]);
      matched = true;
    }
    if (!matched) return null;
    if (added > 0 && removed > 0) return L(`新增 ${added} 条、删除 ${removed} 条`, `${added} added, ${removed} removed`);
    if (added > 0) return L(`新增 ${added} 条`, `${added} added`);
    if (removed > 0) return L(`删除 ${removed} 条`, `${removed} removed`);
    return L("无改动", "no changes");
  }

  function formatItemDetail(item) {
    const structured = AN.i18nCodes?.dreamItemDetail?.(item);
    if (structured) return structured;
    const raw = typeof item.summary === "string" ? item.summary.trim() : "";
    if (item.bot == null) {
      const formatted = formatGeneralDetail(raw);
      if (formatted) return formatted;
      const clean = formatDisplayText(raw).replace(/^通用记忆(?:\s+\d{4}-\d{2}-\d{2})?[：:]\s*/, "");
      if (clean) return clean;
    } else {
      const m = raw.match(SPECIALIST_COMPLETED_RE);
      if (m) {
        const [, promoted, replaced, retracted] = m.map(Number);
        const parts = [];
        if (promoted) parts.push(L(`新增方法 ${promoted} 条`, `${promoted} promoted`));
        if (replaced) parts.push(L(`替换方法 ${replaced} 条`, `${replaced} replaced`));
        if (retracted) parts.push(L(`撤销方法 ${retracted} 条`, `${retracted} retracted`));
        return parts.length ? parts.join(L("，", ", ")) : L("已更新方法", "methods updated");
      }
      if (SPECIALIST_RECOVERED_RE.test(raw)) {
        return L("已恢复写入", "recovered commit");
      }
      const clean = formatDisplayText(raw);
      if (clean) return clean;
    }
    if (item.status === "failed") return L("整理失败", "failed");
    if (item.status === "conflict") return L("有冲突", "conflict");
    if (item.status === "unknown") return L("结果未知", "unknown");
    return "";
  }

  function formatChangedItem(item) {
    const name = itemName(item);
    const detail = formatItemDetail(item);
    return detail ? `${name}${L("：", ": ")}${detail}` : name;
  }

  function effectiveRun() {
    const effective = shownRun(data?.last_effective);
    if (effective && (!Array.isArray(effective.items) || effective.items.length)) return effective;
    const last = shownRun(data?.last);
    if (last && last.state === "finished" && !last.error && Array.isArray(last.items) && last.items.some(isChangedItem)) {
      return last;
    }
    return null;
  }

  function lastProblem(last) {
    if (!last || data?.running || last.state === "running") return null;
    if (last.state === "interrupted") return L(`${last.day || ""} 整理中断，部分结果未知`, `${last.day || ""} interrupted; some results unknown`).trim();
    if (last.error) return formatDisplayText(last.error);
    const bad = Array.isArray(last.items) ? last.items.find(isProblemItem) : null;
    if (!bad) return null;
    const name = itemName(bad);
    const detail = formatItemDetail(bad);
    return detail ? `${name}${L("：", ": ")}${detail}` : `${name}${L("整理未完成", " failed")}`;
  }

  function formatRecordTime(rec) {
    const raw = rec?.finished_at || rec?.started_at;
    if (typeof raw === "string" && raw) {
      const dt = new Date(raw);
      if (!Number.isNaN(dt.getTime())) {
        const pad = (n) => String(n).padStart(2, "0");
        return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
      }
    }
    return rec?.day || "";
  }

  function recordOutcomeLabel(rec) {
    if (!rec) return "";
    if (rec.state === "running") return L("进行中", "Running");
    if (rec.state === "interrupted") return L("中断", "Interrupted");
    if (rec.error) return L("失败", "Failed");
    const items = Array.isArray(rec.items) ? rec.items : [];
    if (items.some(isProblemItem)) {
      return items.some((i) => i.status === "conflict") ? L("有冲突", "Conflict") : L("失败", "Failed");
    }
    if (items.some(isChangedItem)) return L("有变化", "Updated");
    return L("无变化", "No changes");
  }

  function recentRecords() {
    const list = [];
    const eff = effectiveRun();
    const last = shownRun(data?.last) || null;
    const same = last && eff && JSON.stringify(last) === JSON.stringify(eff);
    if (last && !same) list.push(last);
    if (eff) list.push(eff);
    return list;
  }

  function auditRuns() {
    return Array.isArray(data?.runs) ? data.runs.filter(kindShown) : [];
  }

  function runScopeName(run) {
    if (run.bot == null) return L("通用记忆", "General memory");
    return data?.names?.[run.bot] || run.bot || L("专业员工", "Specialist");
  }

  // Memory files shown by their section name; the file name stays in the tooltip.
  const PAGE_NAMES = new Map([
    ["profile", ["个人档案", "Profile"]],
    ["preferences", ["偏好", "Preferences"]],
    ["work", ["工作", "Work"]],
    ["projects", ["项目", "Projects"]],
    ["life", ["生活", "Life"]],
    ["environment", ["环境", "Environment"]],
    ["people", ["人物", "People"]],
    ["taste", ["品味", "Taste"]],
    ["methods", ["员工方法", "Methods"]],
  ]);

  const isRepoPage = (page) => typeof page === "string" && page.startsWith("repo:");
  // A repository lesson, landed or not, shows only in the "Project lessons" block.
  const isLessonItem = (item) => isRepoPage(item?.page) || item?.kind === "lesson";

  function pageLabel(page) {
    if (typeof page !== "string" || !page) return "";
    if (isRepoPage(page)) {
      const rest = page.slice("repo:".length);
      const repo = rest.split("/")[0] || rest;
      return L(`${repo} · 踩坑经验`, `${repo} · Lessons`);
    }
    const parts = page.replace(/\.md$/i, "").split("/").filter(Boolean);
    return parts.map((part, i) => {
      const known = i === 0 ? PAGE_NAMES.get(part) : null;
      return known ? L(known[0], known[1]) : part;
    }).join(" / ");
  }

  // A memory line reads as plain prose: no list bullet, no [stated] tag, no trailing [YYYY-MM-DD].
  const LINE_BULLET_RE = /^[-*+]\s+/;
  const STATED_TAG_RE = /^\[stated\]\s*/;
  const LINE_DATE_RE = /\s*\[\d{4}-\d{2}-\d{2}\]$/;

  function readableText(text) {
    if (typeof text !== "string") return "";
    return text
      .split("\n")
      .map((line) => line.trim().replace(LINE_BULLET_RE, "").replace(STATED_TAG_RE, "").replace(LINE_DATE_RE, "").trim())
      .filter(Boolean)
      .join("\n");
  }

  function formatAuditTime(run) {
    if (typeof run?.at === "string" && run.at) {
      const dt = new Date(run.at);
      if (!Number.isNaN(dt.getTime())) {
        const pad = (n) => String(n).padStart(2, "0");
        return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
      }
    }
    return run?.day || "";
  }

  function isRecentTime(at, nowMs = Date.now()) {
    if (typeof at !== "string" || !at) return false;
    const atMs = Date.parse(at);
    if (Number.isNaN(atMs)) return false;
    const age = nowMs - atMs;
    return age >= -60_000 && age <= REGRET_WINDOW_MS;
  }

  function isWithinRegretWindow(run, nowMs = Date.now()) {
    if (!run || run.bot != null || run.undone) return false;
    return isRecentTime(run.at, nowMs);
  }

  const adoptedAt = (run, item) => (typeof item?.adopted_at === "string" && item.adopted_at) || run.at;

  // An adopted resident-page memory keeps its own 24h regret window, counted from adoption.
  function isDeletableAdoption(run, item, nowMs = Date.now()) {
    return Boolean(
      run && run.bot == null && run.run_id
      && item?.adopted === true
      && item.reverted !== true
      && (item.action === "add" || item.action === "replace")
      && isRecentTime(adoptedAt(run, item), nowMs),
    );
  }

  const isPendingProposal = (run, item) => Boolean(
    run && run.bot == null && run.run_id
    && item?.adoptable === true && item.adopted !== true && item.dismissed !== true,
  );

  function formatShortTime(run) {
    const full = formatAuditTime(run);
    return full.length >= 16 ? full.slice(5, 16) : full;
  }

  function activeAppliedOf(run) {
    const applied = Array.isArray(run?.applied) ? run.applied : [];
    return applied.filter((op) => op && op.reverted !== true && !isLessonItem(op));
  }

  function pendingProposals(runs) {
    const items = [];
    for (const run of runs) {
      const list = Array.isArray(run?.unapplied) ? run.unapplied : [];
      list.forEach((item, index) => {
        if (isPendingProposal(run, item)) items.push({ run, item, index });
      });
    }
    return items;
  }

  // Last 24h, newest first: memories the run wrote itself plus resident-page proposals the user
  // adopted. Each keeps the index its delete call needs.
  function rollingMemories(runs, nowMs = Date.now()) {
    const items = [];
    for (const run of runs) {
      if (!run?.run_id || run.bot != null) continue;
      if (isWithinRegretWindow(run, nowMs)) {
        (Array.isArray(run.applied) ? run.applied : []).forEach((item, index) => {
          if (
            item
            && item.reverted !== true
            && !isLessonItem(item)
            && (item.action === "retire" || item.action === "split"
              || ((item.action === "add" || item.action === "replace")
                && typeof item.new_text === "string" && item.new_text.trim()))
          ) {
            items.push({ run, item, index, adopted: false, at: run.at });
          }
        });
      }
      (Array.isArray(run.unapplied) ? run.unapplied : []).forEach((item, index) => {
        if (isDeletableAdoption(run, item, nowMs)) items.push({ run, item, index, adopted: true, at: adoptedAt(run, item) });
      });
    }
    return items.sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
  }

  function summarizeAppliedRun(run) {
    const applied = activeAppliedOf(run);
    if (!applied.length) return L("无变化", "no changes");
    if (run.bot == null) {
      let added = 0;
      let removed = 0;
      let splits = 0;
      for (const op of applied) {
        if (op.action === "add") added += 1;
        else if (op.action === "retire") removed += 1;
        else if (op.action === "replace") { added += 1; removed += 1; }
        else if (op.action === "split") splits += 1;
      }
      const parts = [];
      if (added > 0) parts.push(L(`新增 ${added} 条`, `${added} added`));
      if (removed > 0) parts.push(L(`删除 ${removed} 条`, `${removed} removed`));
      if (splits > 0) parts.push(L(`拆页 ${splits} 次`, `${splits} split`));
      return parts.length ? parts.join(L("、", ", ")) : L("已更新", "updated");
    }
    let promoted = 0;
    let replaced = 0;
    let retracted = 0;
    let splits = 0;
    for (const op of applied) {
      if (op.action === "promote") promoted += 1;
      else if (op.action === "replace") replaced += 1;
      else if (op.action === "retract") retracted += 1;
      else if (op.action === "split") splits += 1;
    }
    const parts = [];
    if (promoted) parts.push(L(`新增方法 ${promoted} 条`, `${promoted} promoted`));
    if (replaced) parts.push(L(`替换方法 ${replaced} 条`, `${replaced} replaced`));
    if (retracted) parts.push(L(`撤销方法 ${retracted} 条`, `${retracted} retracted`));
    if (splits) parts.push(L(`拆页 ${splits} 次`, `${splits} split`));
    return parts.length ? parts.join(L("，", ", ")) : L("已更新方法", "methods updated");
  }

  function filterOptionsFor(runs) {
    const pages = new Set();
    let hasSpecialist = false;
    for (const run of runs) {
      if (run.bot != null) {
        hasSpecialist = true;
        continue;
      }
      for (const list of [run.applied, run.unapplied]) {
        if (!Array.isArray(list)) continue;
        for (const item of list) {
          if (isLessonItem(item)) continue;
          if (typeof item?.page === "string" && item.page) pages.add(item.page);
          if (typeof item?.subpage === "string" && item.subpage) pages.add(item.subpage);
        }
      }
    }
    const opts = [["", L("全部", "All"), false]];
    for (const page of [...pages].sort()) opts.push([page, pageLabel(page), false]);
    if (hasSpecialist) opts.push(["__specialist__", L("专业员工", "Specialists"), false]);
    return opts;
  }

  function actionButton(cls, label, disabled, onClick) {
    const btn = h(`button.dream-act.${cls}`, { type: "button", disabled }, label);
    btn.addEventListener("click", () => void onClick());
    return btn;
  }

  const badge = (tone, text) => h(`span.dream-badge.${tone}`, {}, text);

  // Section name, time and provenance on the left, prose and reasons in the middle, actions on the right.
  function renderChangeItem(
    run,
    item,
    {
      unapplied = false,
      proposalIndex = -1,
      appliedIndex = -1,
      canDelete = false,
      at = null,
      disabled = false,
    } = {},
  ) {
    const titleKids = [h("span.dream-change-page", { title: item.page || null }, pageLabel(item.page))];
    if (at) {
      const when = formatShortTime({ at });
      if (when) titleKids.push(h("span.dream-change-time", {}, when));
    }
    const badges = [];
    const lines = [item.old_text, item.new_text, ...(Array.isArray(item.moved_lines) ? item.moved_lines : [])];
    if (item.stated === true || lines.some((line) => typeof line === "string" && /^\s*(?:[-*+]\s+)?\[stated\]/m.test(line))) {
      titleKids.push(badge("is-stated", "[stated]"));
    }
    if (!unapplied && item.action === "retire") titleKids.push(badge("is-retired", L("自动撤回", "Auto-retired")));
    const actions = [];
    if (run.bot == null && item.page && !isLessonItem(item)) {
      actions.push(actionButton("dream-open-btn", L("打开", "Open"), busy, () => openPage(item.page)));
    }
    const editable = canDelete && run.bot == null && run.run_id && !isLessonItem(item) && (item.action === "add" || item.action === "replace");
    const restore = item.action === "replace";
    const deleteButton = (target) => actionButton(restore ? "dream-delete-btn" : "dream-delete-btn.is-danger",
      restore ? L("恢复原内容", "Restore") : L("删除这条", "Delete"), disabled, () => undoRun(run.run_id, target));
    if (!unapplied) {
      if (item.reverted === true) badges.push(badge("is-deleted", restore ? L("已恢复", "Restored") : L("已删除", "Deleted")));
      else if (editable && appliedIndex >= 0) actions.push(deleteButton({ applied_index: appliedIndex }));
    } else if (item.adopted === true) {
      if (item.reverted === true) {
        badges.push(badge("is-deleted", restore ? L("已恢复", "Restored") : L("已删除", "Deleted")));
      } else {
        badges.push(badge("is-adopted", L("已采纳", "Adopted")));
        if (editable && proposalIndex >= 0) actions.push(deleteButton({ proposal_index: proposalIndex }));
      }
    } else if (item.dismissed === true) {
      badges.push(badge("is-dismissed", L("已忽略", "Dismissed")));
    } else if (item.adoptable === true && run.bot == null) {
      actions.push(actionButton("dream-dismiss-btn", L("忽略", "Dismiss"), disabled, () => dismissProposal(run.run_id, proposalIndex)));
      actions.push(actionButton("dream-adopt-btn.is-primary", L("采纳", "Adopt"), disabled, () => adoptProposal(run.run_id, proposalIndex)));
    } else {
      badges.push(badge("is-rejected", L("未采用", "Not applied")));
    }

    const body = [];
    if (item.action === "split") {
      const moved = (Array.isArray(item.moved_lines) ? item.moved_lines : []).map(readableText).filter(Boolean);
      const sub = pageLabel(item.subpage);
      body.push(h("div.dream-split-summary", { title: item.subpage || null }, L(`拆出子页「${sub}」`, `Split into “${sub}”`)));
      if (moved.length) {
        body.push(
          h(
            "details.dream-split-lines",
            {},
            h("summary", {}, AN.plural ? AN.plural(moved.length, "搬迁的 {count} 条", "{count} moved line", "{count} moved lines") : L(`搬迁的 ${moved.length} 条`, moved.length === 1 ? "1 moved line" : `${moved.length} moved lines`)),
            h("ul.dream-split-list", {}, ...moved.map((line) => h("li.dream-split-line", {}, line))),
          ),
        );
      }
    }
    const oldText = readableText(item.old_text);
    if (oldText) body.push(h("div.dream-text-old", {}, oldText));
    const newText = readableText(item.new_text);
    if (newText) body.push(h("div.dream-text-new", {}, newText));
    const refs = Array.isArray(item.refs) ? item.refs.filter((ref) => typeof ref === "string" && ref.trim()) : [];
    if (refs.length) body.push(h("div.dream-change-refs", {}, L("来源 ", "Sources ") + refs.join(" · ")));
    const reason = formatDisplayText(item.reason);
    if (reason) body.push(h("div.dream-change-reason", { title: reason }, reason));
    if (unapplied && item.adoptable !== true) {
      const reject = formatDisplayText(item.reject_reason);
      if (reject) body.push(h("div.dream-reject-reason", { title: reject }, reject));
    }
    return h(`div.dream-change-item${unapplied ? ".is-unapplied" : ""}`, {},
      h("div.dream-item-title", {}, ...titleKids),
      h("div.dream-item-body", {}, ...body),
      h("div.dream-item-side", {}, ...badges, actions.length ? h("div.dream-item-actions", {}, ...actions) : null));
  }

  function renderDigestFold(run, digests) {
    const providerByAlias = new Map();
    if (Array.isArray(run?.sources)) {
      for (const src of run.sources) {
        if (typeof src?.alias === "string" && src.alias && typeof src?.provider === "string" && src.provider) {
          providerByAlias.set(src.alias, providerName(src.provider));
        }
      }
    }
    const fold = h(
      "details.dream-digests-fold",
      {},
      h("summary", {}, AN.plural ? AN.plural(digests.length, "查看本次扫描的 {count} 个会话", "View {count} scanned session", "View {count} scanned sessions") : L(`查看本次扫描的 ${digests.length} 个会话`, digests.length === 1 ? "View 1 scanned session" : `View ${digests.length} scanned sessions`)),
      h(
        "div.dream-digests",
        {},
        ...digests.map((d) => {
          const prov = typeof d?.source === "string" ? providerByAlias.get(d.source) : null;
          const text = formatDisplayText(d.summary);
          return h(
            "div.dream-digest-line",
            {},
            ...(prov ? [h("span.dream-digest-src", {}, prov)] : []),
            h("span", {}, text),
          );
        }),
      ),
    );
    if (run?.run_id && openDigests.has(run.run_id)) fold.open = true;
    fold.addEventListener("toggle", () => {
      if (!run?.run_id) return;
      if (fold.open) openDigests.add(run.run_id);
      else openDigests.delete(run.run_id);
    });
    return fold;
  }

  function sectionLabel(label, count) {
    return h("div.dream-section-label", {}, h("span", {}, label), h("span.dream-count", {}, String(count)));
  }

  // Proposals waiting for the user sit in their own card above the whole block; none, no card.
  function pendingCard(runs, disabled) {
    const pending = pendingProposals(runs);
    if (!pending.length) return [];
    return [h("section.s-card.dream-pending-box", {},
      sectionLabel(L("待采纳", "Pending"), pending.length),
      h("div.dream-list", {}, ...pending.map(({ run, item, index }) =>
        renderChangeItem(run, item, { unapplied: true, proposalIndex: index, at: run.at, disabled }))))];
  }

  function recentExternalStated() {
    const raw = Array.isArray(data?.recent_external_stated) ? data.recent_external_stated : [];
    return raw.filter((entry) => entry && typeof entry.page === "string" && entry.page && typeof entry.line === "string" && entry.line.trim());
  }

  function renderExternalStatedItem(entry, disabled) {
    const titleKids = [h("span.dream-change-page", { title: entry.page }, pageLabel(entry.page))];
    if (entry.at) {
      const when = formatShortTime({ at: entry.at });
      if (when) titleKids.push(h("span.dream-change-time", {}, when));
    }
    titleKids.push(badge("is-external", L("外部新增原话", "Externally added note")));
    const actions = [
      actionButton("dream-open-btn", L("打开", "Open"), busy, () => openPage(entry.page)),
      actionButton("dream-delete-btn.dream-external-delete-btn.is-danger", L("删除", "Delete"), disabled, () => deleteExternalLine(entry.page, entry.line)),
    ];
    return h("div.dream-change-item.is-external", {},
      h("div.dream-item-title", {}, ...titleKids),
      h("div.dream-item-body", {},
        h("div.dream-text-new.dream-external-line", {}, entry.line),
        h("div.dream-change-reason", {}, L("可能由对话中的 AI 刚写入，或你在 Obsidian 中手写", "May have been written by an AI in chat or edited by you in Obsidian"))),
      h("div.dream-item-side", {}, h("div.dream-item-actions", {}, ...actions)));
  }

  // Recent changes include retirements, splits, and external [stated] lines added in the last 24h.
  // The full history lives only in the "All records" view.
  function feedRows(runs, disabled) {
    const rolling = rollingMemories(runs).map((entry) => ({ kind: "dream", at: entry.at, entry }));
    const external = recentExternalStated().map((entry) => ({ kind: "external", at: entry.at || "", entry }));
    const combined = [...rolling, ...external].sort((a, b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0));
    if (!combined.length) return [];
    const items = combined.map((row) => (row.kind === "external"
      ? renderExternalStatedItem(row.entry, disabled)
      : renderChangeItem(row.entry.run, row.entry.item, row.entry.adopted
        ? { unapplied: true, proposalIndex: row.entry.index, canDelete: true, at: row.entry.at, disabled }
        : { appliedIndex: row.entry.index, canDelete: true, at: row.entry.at, disabled })));
    return [h("div.s-row.is-stack.dream-feed", {},
      h("section.dream-section.dream-recent-box", {},
        sectionLabel(L("24 小时滚动记忆", "Last 24h"), items.length),
        h("div.dream-list", {}, ...items)))];
  }

  function disabledBosses() {
    const list = Array.isArray(S.memoryBosses) ? S.memoryBosses : [];
    return list.filter((boss) => boss && boss.enabled === false && Array.isArray(boss.keys) && boss.keys.length > 0);
  }

  function collectExceptionsBlock(disabled) {
    const offBosses = disabledBosses();
    if (!offBosses.length) return null;
    const selected = new Set(schedule().collect_disabled_apps);
    const selectedCount = offBosses.filter((boss) => boss.keys.some((k) => selected.has(String(k).toLowerCase()))).length;
    const options = offBosses.map((boss) => {
      const keys = boss.keys.map((k) => String(k).toLowerCase());
      const labels = AN.bossLabels ? AN.bossLabels(boss) : (Array.isArray(boss.labels) && boss.labels.length ? boss.labels : keys);
      const labelText = labels.join(L("、", ", "));
      const checked = keys.some((k) => selected.has(k));
      const checkbox = h("input.dream-collect-check", {
        type: "checkbox",
        checked,
        disabled,
        "data-keys": keys.join(","),
      });
      checkbox.checked = checked;
      checkbox.addEventListener("change", () => {
        const next = new Set(schedule().collect_disabled_apps);
        for (const k of keys) {
          if (checkbox.checked) next.add(k);
          else next.delete(k);
        }
        void save({ collect_disabled_apps: [...next].sort() });
      });
      return h("label.dream-collect-option", {}, checkbox, h("span", {}, labelText));
    });
    const fold = h("details.dream-collect-fold", {},
      h("summary.s-title.is-fold", {},
        h("span", {}, L("高级采集例外", "Collection exceptions")),
        selectedCount ? h("span.dream-count", {}, String(selectedCount)) : null),
      h("div.s-card", {},
        h("div.s-row.is-stack.dream-collect-row", {},
          h("span.s-muted.dream-note", {},
            L("仍从以下已关闭记忆的客户端采集聊天记录", "Still collect chat history from these clients with memory turned off")),
          h("div.dream-collect-list", {}, ...options))));
    fold.open = collectExceptionsOpen;
    fold.addEventListener("toggle", () => { collectExceptionsOpen = fold.open; });
    return fold;
  }

  // Newest first, landed and refused alike; the runs already come newest first.
  function lessonEntries(runs) {
    const items = [];
    for (const run of runs) {
      if (!run?.run_id || run.bot != null) continue;
      (Array.isArray(run.applied) ? run.applied : []).forEach((item) => {
        if (isLessonItem(item)) items.push({ run, item, unapplied: false });
      });
      (Array.isArray(run.unapplied) ? run.unapplied : []).forEach((item) => {
        if (isLessonItem(item) && !item.expired) items.push({ run, item, unapplied: true });
      });
    }
    return items;
  }

  function lessonsBlock(disabled) {
    const entries = lessonEntries(auditRuns());
    const label = L("补写项目踩坑经验", "Backfill project lessons");
    const kids = [
      h("div.s-row", {},
        h("span.s-label", {}, label),
        toggle(schedule().repo_lessons, label, (on) => void save({ repo_lessons: on }), disabled)),
      h("div.s-row.dream-note-row", {}, h("span.s-muted.dream-lessons-note", {},
        L("开启后会直接写入对应 Git 仓库主工作树的 docs/lessons.md，托盘不支持撤销。",
          "Writes directly to docs/lessons.md in each Git repository’s main working tree. The tray cannot undo these changes."))),
    ];
    if (entries.length) {
      kids.push(h("div.s-row.is-stack.dream-feed", {},
        h("div.dream-list", {}, ...entries.map(({ run, item, unapplied }) =>
          renderChangeItem(run, item, { unapplied, at: run.at, disabled })))));
    }
    const fold = h("details.dream-lessons", {},
      h("summary.s-title.is-fold", {},
        h("span", {}, L("项目踩坑经验", "Project lessons")),
        entries.length ? h("span.dream-count", {}, String(entries.length)) : null),
      h("div.s-card", {}, ...kids));
    fold.open = lessonsOpen;
    fold.addEventListener("toggle", () => { lessonsOpen = fold.open; });
    return fold;
  }

  function rerenderStatus() {
    if (statusBox && data) renderStatusSection(busy || Boolean(data.error), inspectTarget(schedule()));
  }

  function recordsFilterSelect(runs) {
    const options = filterOptionsFor(runs);
    if (!options.some(([val]) => val === recordsFilter)) recordsFilter = "";
    return selectBox(
      "dream-filter",
      L("按页或范围筛选", "Filter by page or scope"),
      recordsFilter,
      options,
      (val) => {
        recordsFilter = val;
        rerenderStatus();
      },
      false,
    );
  }

  function auditRecordsPanel(runs, disabled) {
    const filter = methodsOnly() ? "" : recordsFilter;
    const isPageFilter = Boolean(filter && recordsFilter !== "__specialist__");
    const onFilteredPage = (i) => i?.page === recordsFilter || i?.subpage === recordsFilter;
    const matching = runs.filter((run) => {
      if (!filter) return true;
      if (filter === "__specialist__") return run.bot != null;
      if (run.bot != null) return false;
      const inApplied = Array.isArray(run.applied) && run.applied.some(onFilteredPage);
      const inUnapplied = Array.isArray(run.unapplied) && run.unapplied.some((i) => !i?.expired && !isPendingProposal(run, i) && onFilteredPage(i));
      return inApplied || inUnapplied;
    });

    const entries = matching.map((run) => {
      const allApplied = Array.isArray(run.applied) ? run.applied : [];
      const withinRegret = isWithinRegretWindow(run);
      const shownApplied = allApplied
        .map((item, index) => ({ item, index }))
        .filter(({ item }) => !isLessonItem(item) && (!isPageFilter || onFilteredPage(item)));
      // Proposals still waiting are shown once, in the pending card at the top.
      const rawUnapplied = Array.isArray(run.unapplied) ? run.unapplied : [];
      const hidesPending = rawUnapplied.some((item) => isPendingProposal(run, item));
      const hasLessons = [...allApplied, ...rawUnapplied].some(isLessonItem);
      const shownUnapplied = rawUnapplied
        .map((item, index) => ({ item, index }))
        .filter(({ item }) => !item?.expired && !isLessonItem(item) && !isPendingProposal(run, item) && (!isPageFilter || onFilteredPage(item)));
      const digests = Array.isArray(run.digests) ? run.digests.filter((d) => typeof d?.summary === "string" && d.summary.trim()) : [];
      const showDigests = digests.length > 0 && !isPageFilter;
      const empty = !shownApplied.length && !shownUnapplied.length && !showDigests;
      if (empty && (hidesPending || hasLessons)) return null;

      const titleKids = [h("span.dream-record-meta", {}, [formatAuditTime(run), runScopeName(run)].filter(Boolean).join(" · "))];
      if (run.status === "conflict") titleKids.push(badge("is-conflict", L("有冲突", "Conflict")));
      else if (run.status === "failed" && !empty) titleKids.push(badge("is-failed", L("失败", "Failed")));
      let headAction = null;
      if (run.undone) {
        headAction = badge("is-undone", L("已撤销", "Undone"));
      } else if (run.run_id && activeAppliedOf(run).length) {
        const ops = activeAppliedOf(run);
        const pages = new Set(ops.flatMap((op) => [op.page, op.subpage]).filter(Boolean));
        const label = isPageFilter
          ? L(`撤销本次全部 ${ops.length} 条，涉及 ${pages.size} 页`, `Undo all ${ops.length} changes across ${pages.size} pages`)
          : L("撤销本次", "Undo run");
        headAction = actionButton("dream-undo-btn", label, disabled, () => undoRun(run.run_id));
      }

      const kids = [h("div.dream-record-head", {}, h("div.dream-record-title", {}, ...titleKids), headAction)];
      if (shownApplied.length || shownUnapplied.length) {
        kids.push(
          h(
            "div.dream-list",
            {},
            ...shownApplied.map(({ item, index }) =>
              renderChangeItem(run, item, { appliedIndex: index, canDelete: withinRegret, disabled })),
            ...shownUnapplied.map(({ item, index }) =>
              renderChangeItem(run, item, { unapplied: true, proposalIndex: index, canDelete: isDeletableAdoption(run, item), disabled })),
          ),
        );
      }
      if (showDigests) kids.push(renderDigestFold(run, digests));
      if (empty) {
        const failed = run.status === "failed";
        const msg = failed ? formatDisplayText(run.summary) || L("整理失败", "Failed") : L("本次整理无内容变化", "No changes in this run");
        kids.push(h(`div.dream-record-line${failed ? ".is-bad" : ".s-muted"}`, {}, msg));
      }
      return h(`div.dream-record-entry${run.undone ? ".is-reverted" : ""}`, {}, ...kids);
    }).filter(Boolean);

    return h("div.s-row.is-stack.dream-records-panel", {},
      ...(entries.length
        ? entries
        : [h("span.s-muted.dream-note", {}, L("没有匹配的整理记录", "No matching records"))]));
  }

  function recordsPanel(disabled) {
    const runs = auditRuns();
    if (runs.length) return auditRecordsPanel(runs, disabled);
    const records = recentRecords();
    if (!records.length) {
      return h("div.s-row.dream-records-panel", {},
        h("span.s-muted.dream-note", {}, L("还没有整理记录", "No organization records yet")));
    }
    return h("div.s-row.is-stack.dream-records-panel", {},
      ...records.map((rec) => {
        const when = formatRecordTime(rec);
        const trigger = rec.trigger === "manual" ? L("手动", "Manual") : L("自动", "Auto");
        const outcome = recordOutcomeLabel(rec);
        const meta = [when, trigger, outcome].filter(Boolean).join(" · ");
        const lines = [];
        if (rec.error) {
          lines.push(h("div.dream-record-line.is-bad", {}, formatDisplayText(rec.error)));
        } else {
          const allItems = Array.isArray(rec.items) ? rec.items : [];
          const items = allItems.filter((i) => isChangedItem(i) || isProblemItem(i));
          if (items.length) {
            for (const item of items) {
              lines.push(h(`div.dream-record-line${isProblemItem(item) ? ".is-bad" : ""}`, {}, formatChangedItem(item)));
            }
          } else if (rec.state === "finished") {
            const msg = allItems.length === 0
              ? L("没有新增需要整理的内容", "No new sources to organize")
              : L("本次整理无内容变化", "No changes in this run");
            lines.push(h("div.dream-record-line.s-muted", {}, msg));
          }
        }
        return h("div.dream-record-entry", {},
          h("div.dream-record-meta", {}, meta),
          ...lines);
      }));
  }

  function summaryText() {
    const running = Boolean(data?.running || data?.last?.state === "running");
    if (running) return L("正在整理…", "Organizing…");
    const runs = auditRuns();
    if (runs.length) {
      const latestEffective = runs.find((r) => !r.undone && activeAppliedOf(r).length > 0);
      if (latestEffective) {
        const day = latestEffective.day || formatAuditTime(latestEffective).slice(0, 10);
        const detail = `${runScopeName(latestEffective)}${L("：", ": ")}${summarizeAppliedRun(latestEffective)}`;
        return day ? `${day} · ${detail}` : detail;
      }
    }
    const eff = effectiveRun();
    if (!eff) return L("暂无整理变化", "No changes yet");
    const changed = (Array.isArray(eff.items) ? eff.items : []).filter(isChangedItem);
    const detail = changed.map(formatChangedItem).join(L("；", "; "));
    return detail ? `${eff.day} · ${detail}` : L("暂无整理变化", "No changes yet");
  }

  function viewSwitch() {
    const option = (cls, label, open) => {
      const on = recordsOpen === open;
      const btn = h(`button.segment-btn.${cls}${on ? ".active" : ""}`, { type: "button", "aria-pressed": String(on) }, label);
      btn.addEventListener("click", () => setRecordsOpen(open));
      return btn;
    };
    return h("div.segment-control.dream-view-switch", { role: "group", "aria-label": L("整理动态", "Organization activity") },
      option("dream-view-recent", L("最近", "Recent"), false),
      option("dream-records-btn", L("全部记录", "All records"), true));
  }

  const compactTokens = new Intl.NumberFormat("en-US", { notation: "compact", maximumSignificantDigits: 3 });

  function usagePeriod(label, item) {
    const { total_tokens: tokens, unpriced_tokens: unpriced, cost_usd: cost } = item;
    const amount = cost > 0 && cost < 0.01 ? "<$0.01" : `$${cost.toFixed(2)}`;
    const price = unpriced > 0 && unpriced >= tokens ? L("未定价", "Unpriced")
      : unpriced > 0 ? `${amount} · ${L("部分未定价", "Partly unpriced")}` : amount;
    const fmtInt = (v) => (AN.formatNumber ? AN.formatNumber(v) : Number(v).toLocaleString(L("zh-CN", "en-US")));
    const title = `${fmtInt(tokens)} tokens` + (unpriced > 0
      ? L(`，其中 ${fmtInt(unpriced)} 未定价`, `, ${fmtInt(unpriced)} unpriced`) : "");
    return h("div.dream-usage-period", { title },
      h("span.s-muted", {}, label),
      h("b", {}, `${compactTokens.format(tokens)} tokens`),
      h("span.s-muted", {}, price));
  }

  function renderUsage() {
    if (!usageBox) return;
    const summary = usage?.["30d"]?.total_tokens > 0
      ? h("div.dream-usage-periods", {},
          usagePeriod(L("今日", "Today"), usage.today),
          usagePeriod(L("7 天", "7 days"), usage["7d"]),
          usagePeriod(L("30 天", "30 days"), usage["30d"]))
      : h("span.s-muted", {}, usage === null ? L("用量暂不可用", "Usage unavailable")
          : usage === undefined || usage.scanning ? L("正在统计…", "Counting…")
          : L("近 30 天暂无用量", "No usage in the last 30 days"));
    usageBox.replaceChildren(h("span.s-label", {}, L("模型用量", "Model usage")), summary);
  }

  // Keep the usage read independent of settings, including when the usage database is busy.
  async function refreshUsage(fromPoll, finished) {
    const version = ++usageVersion;
    // A short run can finish within the normal scan throttle after opening settings.
    if (finished) await post("/app/usage/refresh", {}).catch(() => {});
    const next = await load(fromPoll ? "/app/usage/dream" : "/app/usage/dream?refresh=1").catch(() => null);
    if (version !== usageVersion) return;
    usage = next;
    renderUsage();
    if (!busy && !data?.running && !data?.schedule?.enabled) watch();
  }

  function statusRows(disabled, target) {
    const running = Boolean(data?.running || data?.last?.state === "running");
    const text = summaryText();
    const runs = auditRuns();
    const runBtn = h("button.dream-run-btn", {
      type: "button",
      disabled: disabled || running || Boolean(draft) || !target.runnable,
    }, running ? L("正在整理…", "Organizing…") : L("立即整理", "Organize now"));
    runBtn.addEventListener("click", () => void runNow());
    const tools = [runBtn];
    if (!methodsOnly()) {
      if (recordsOpen && runs.length) tools.push(recordsFilterSelect(runs));
      tools.push(viewSwitch());
    }

    const rows = [
      h("div.s-row.is-lead.dream-activity-head", {},
        h("span.s-label.dream-last", { title: text }, text),
        h("div.dream-head-tools", {}, ...tools)),
    ];

    const problem = lastProblem(shownRun(data?.last));
    if (problem) {
      rows.push(h("div.s-row.dream-note-row", {},
        h("span.dream-note.is-bad", { role: "status", title: problem }, problem)));
    }

    rows.push(...(recordsOpen || methodsOnly() ? [recordsPanel(disabled)] : feedRows(runs, disabled)));
    return rows;
  }

  function isEditingControl() {
    const active = document.activeElement;
    if (!active || !root?.contains?.(active)) return false;
    return active.tagName === "SELECT";
  }

  function renderStatusSection(disabled, target) {
    if (!statusBox) return;
    statusBox.replaceChildren(...statusRows(disabled, target));
    if (methodsOnly()) return;
    pendingSlot?.replaceChildren(...pendingCard(auditRuns(), disabled));
    const collectFold = collectExceptionsBlock(disabled);
    collectSlot?.replaceChildren(...(collectFold ? [collectFold] : []));
    lessonsSlot?.replaceChildren(lessonsBlock(disabled));
  }

  function render() {
    if (!root || !data) return;
    place();
    const disabled = busy || Boolean(data.error);
    const target = inspectTarget(schedule());
    if (data.error) say(data.error, true);
    pendingSlot = h("div.dream-pending-slot");
    collectSlot = h("div.dream-collect-slot");
    lessonsSlot = h("div.dream-lessons-slot");
    usageBox = h("div.s-row.is-compact.dream-usage");
    renderUsage();
    statusBox = h("div.s-wrap.dream-run-section");
    renderStatusSection(disabled, target);
    root.replaceChildren(
      h("h2.s-title", {}, methodsOnly() ? L("方法自动整理", "Method organization") : L("自动整理", "Auto-organize")),
      pendingSlot,
      h("div.s-card.dream-main-card", {},
        autoToggleRow(disabled, target),
        ...modelRows(disabled, target),
        usageBox,
        statusBox),
      collectSlot,
      lessonsSlot,
    );
  }

  const visible = () => !$(methodsOnly() ? "pane-bots" : "pane-memory")?.hidden && !isHidden();
  const shouldPoll = () => visible() && Boolean(data?.running || data?.schedule?.enabled || usage?.scanning);
  const controlsKey = (d) => JSON.stringify({ schedule: d?.schedule || null, seats: d?.seats || null, error: d?.error || null });

  function watch() {
    wasVisible = visible();
    clearTimeout(pollTimer);
    pollTimer = 0;
    if (shouldPoll()) {
      const delay = data?.running ? POLL_MS : IDLE_POLL_MS;
      pollTimer = setTimeout(() => void refresh(true), delay);
    }
  }

  async function refresh(fromPoll = false) {
    if (!root || busy) return;
    place();
    if (!visible()) return watch();
    if (fromPoll && (!visible() || inFlight > 0)) {
      if (!visible()) watch();
      return;
    }
    const seq = ++stateVersion;
    inFlight += 1;
    try {
      const next = await load("/app/memory/dream");
      if (busy || seq !== stateVersion) return;
      const finished = !next.running && (data?.running || (fromPoll && JSON.stringify(data?.last) !== JSON.stringify(next.last)));
      if (!fromPoll || finished || usage?.scanning) void refreshUsage(fromPoll, finished);
      const nextJson = JSON.stringify(next);
      if (fromPoll && data && nextJson === lastDataJson) return;
      const prevControls = data ? controlsKey(data) : null;
      data = next;
      lastDataJson = nextJson;
      if (fromPoll && statusBox && (isEditingControl() || prevControls === controlsKey(next))) {
        const disabled = busy || Boolean(data.error);
        renderStatusSection(disabled, inspectTarget(schedule()));
        if (isEditingControl() && prevControls !== controlsKey(next)) pendingRender = true;
      } else {
        pendingRender = false;
        render();
      }
    } catch (err) {
      if (!busy && seq === stateVersion) {
        say(err.message || L("无法读取自动整理设置", "Failed to load auto-organize settings"), true);
      }
    } finally {
      inFlight -= 1;
      if (inFlight === 0) watch();
    }
  }

  let wasVisible = visible();
  function onVisibilityOrRoute() {
    const nowVisible = visible();
    if (nowVisible === wasVisible) return;
    wasVisible = nowVisible;
    if (nowVisible) void refresh();
    else watch();
  }

  onVisibility(onVisibilityOrRoute);
  addEventListener("focus", () => visible() && void refresh());
  addEventListener("hashchange", () => {
    wasVisible = visible();
    if (!wasVisible) watch();
  });
  addEventListener("agentnave:accounts-changed", () => render());
  addEventListener("agentnave:model-names", () => render());
  addEventListener("agentnave:memory-apps-changed", () => render());
  addEventListener("agentnave:extensions", () => {
    place();
    if (visible()) void refresh();
    else watch();
  });
  window.AgentNaveMemoryDream = { load: refresh, render, sync: watch };
  if (!$("pane-memory")?.hidden) void refresh();
}
