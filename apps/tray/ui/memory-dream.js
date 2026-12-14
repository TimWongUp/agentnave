"use strict";
// Auto-organize memory block on the general-memory page: idle auto-organize toggle, direct
// CLI/account/model/effort choice (or legacy seat display), last actual change summary with
// records entry, and manual run tucked inside an Advanced fold.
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
  let pendingRender = false;
  let recordsOpen = false;
  let advancedOpen = false;
  let statusBox = null;

  const SPECIALIST_COMPLETED_RE = /^completed: promoted=(\d+) replaced=(\d+) retracted=(\d+) duplicates=(\d+) kept_in_log=(\d+) rejected=(\d+) \(scope=p-[0-9a-f]{24}\)$/;
  const SPECIALIST_RECOVERED_RE = /^completed: recovered_partial_commit \(scope=p-[0-9a-f]{24}\)$/;
  const GENERAL_SUMMARY_RE = /^通用记忆\s+\d{4}-\d{2}-\d{2}：\d+\s*个来源，(.+?)(?:；提醒：.*)?[。.]?$/;
  const DIFF_COUNTS_RE = /\+(\d+)\/-(\d+)/g;
  const SCOPE_SUFFIX_RE = /\s*\(scope=p-[0-9a-f]{24}\)/g;
  const ABS_PATH_RE = /(?:\/[A-Za-z0-9._-]+){2,}|[A-Za-z]:\\[^\s]+/g;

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
      seat: cleanStr(raw.seat),
      provider: cleanStr(raw.provider),
      account: cleanStr(raw.account),
      model: cleanStr(raw.model),
      effort: cleanStr(raw.effort),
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
        issues.push(L(`模型「${modelText(s.model)}」不在该客户端的可用模型中，未自动替换`, `Model “${modelText(s.model)}” is not in this client’s available models; kept as saved`));
      } else {
        issues.push(L(`模型「${modelText(s.model)}」当前不可用，未自动替换`, `Model “${modelText(s.model)}” is currently unavailable; kept as saved`));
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

  function toggleRecords() {
    recordsOpen = !recordsOpen;
    if (statusBox && data) {
      const disabled = busy || Boolean(data.error);
      renderStatusSection(disabled, inspectTarget(schedule()));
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

  function sanitizeText(text) {
    if (typeof text !== "string") return "";
    return text
      .replace(SCOPE_SUFFIX_RE, "")
      .replace(ABS_PATH_RE, "")
      .replace(/\s{2,}/g, " ")
      .trim();
  }

  function isChangedItem(item) {
    if (!item || item.status !== "completed") return false;
    const raw = typeof item.summary === "string" ? item.summary : "";
    if (item.bot == null && raw.includes("没有改动")) return false;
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
    for (const hit of m[1].matchAll(DIFF_COUNTS_RE)) {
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
    const raw = typeof item.summary === "string" ? item.summary.trim() : "";
    if (item.bot == null) {
      const formatted = formatGeneralDetail(raw);
      if (formatted) return formatted;
      const clean = sanitizeText(raw).replace(/^通用记忆(?:\s+\d{4}-\d{2}-\d{2})?[：:]\s*/, "");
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
      const clean = sanitizeText(raw);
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
    if (data?.last_effective) return data.last_effective;
    const last = data?.last;
    if (last && last.state === "finished" && !last.error && Array.isArray(last.items) && last.items.some(isChangedItem)) {
      return last;
    }
    return null;
  }

  function lastProblem(last) {
    if (!last || data?.running || last.state === "running") return null;
    if (last.state === "interrupted") return L(`${last.day || ""} 整理中断，部分结果未知`, `${last.day || ""} interrupted; some results unknown`).trim();
    if (last.error) return sanitizeText(last.error);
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
    const last = data?.last || null;
    const same = last && eff && JSON.stringify(last) === JSON.stringify(eff);
    if (last && !same) list.push(last);
    if (eff) list.push(eff);
    return list;
  }

  function recordsPanel() {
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
          lines.push(h("div.dream-record-line.is-bad", {}, sanitizeText(rec.error)));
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
    const eff = effectiveRun();
    if (!eff) return L("暂无整理变化", "No changes yet");
    const changed = (Array.isArray(eff.items) ? eff.items : []).filter(isChangedItem);
    const detail = changed.map(formatChangedItem).join(L("；", "; "));
    return detail ? `${eff.day} · ${detail}` : eff.day;
  }

  function statusRows(disabled, target) {
    const running = Boolean(data?.running || data?.last?.state === "running");
    const text = summaryText();
    const recordsBtn = h("button.dream-records-btn", {
      type: "button",
      "aria-expanded": String(recordsOpen),
    }, recordsOpen ? L("收起记录", "Hide records") : L("记录", "Records"));
    recordsBtn.addEventListener("click", toggleRecords);

    const rows = [
      h("div.s-row", {},
        h("span.s-label.dream-last", { title: text }, text),
        recordsBtn),
    ];

    const problem = lastProblem(data?.last);
    if (problem) {
      rows.push(h("div.s-row.dream-note-row", {},
        h("span.dream-note.is-bad", { role: "status", title: problem }, problem)));
    }

    if (recordsOpen) {
      rows.push(recordsPanel());
    }

    const runBtn = h("button.dream-run-btn", {
      type: "button",
      disabled: disabled || running || Boolean(draft) || !target.runnable,
    }, running ? L("正在整理…", "Organizing…") : L("立即整理", "Organize now"));
    runBtn.addEventListener("click", () => void runNow());

    const fold = h("details.s-fold.dream-advanced", {},
      h("summary", {}, L("高级", "Advanced")),
      h("div.dream-advanced-row", {}, runBtn));
    fold.open = advancedOpen;
    fold.addEventListener("toggle", () => { advancedOpen = fold.open; });
    rows.push(h("div.s-row.is-stack", {}, fold));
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
  }

  function render() {
    if (!root || !data) return;
    const disabled = busy || Boolean(data.error);
    const target = inspectTarget(schedule());
    if (data.error) say(data.error, true);
    statusBox = h("div.s-wrap.dream-run-section");
    renderStatusSection(disabled, target);
    root.replaceChildren(
      h("h2.s-title", {}, L("自动整理", "Auto-organize")),
      h("div.s-card", {},
        autoToggleRow(disabled, target),
        ...modelRows(disabled, target),
        statusBox),
    );
  }

  const visible = () => !$("pane-memory")?.hidden && !document.hidden;
  const shouldPoll = () => visible() && Boolean(data?.running || data?.schedule?.enabled);
  const controlsKey = (d) => JSON.stringify({ schedule: d?.schedule || null, seats: d?.seats || null, error: d?.error || null });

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
