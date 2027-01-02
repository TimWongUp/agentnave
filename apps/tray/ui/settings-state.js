"use strict";
{
  // Settings page logic: Members & Models, Versions & Updates.
  // Adheres strictly to CSP: Pure DOM construction, no HTML string parsing.

  const S = AN.settings ||= {};
  const $ = (id) => document.getElementById(id);
  const L = AN.L || ((zh) => zh);

  // Safe DOM element creation
  function el(tag, attrs, ...children) {
    const element = document.createElement(tag);
    if (attrs) {
      for (const [key, val] of Object.entries(attrs)) {
        if (val == null) continue;
        if (key === "className" || key === "class") {
          element.className = val;
        } else if (key === "dataset") {
          for (const [dKey, dVal] of Object.entries(val)) {
            element.dataset[dKey] = dVal;
          }
        } else if (key.startsWith("on") && typeof val === "function") {
          element.addEventListener(key.slice(2).toLowerCase(), val);
        } else if (typeof val === "boolean") {
          if (val) {
            element.setAttribute(key, "");
          } else {
            element.removeAttribute(key);
          }
          if (key === "checked") element.checked = val;
          if (key === "disabled") element.disabled = val;
          if (key === "hidden") element.hidden = val;
        } else {
          element.setAttribute(key, val);
        }
      }
    }
    for (const child of children.flat(Infinity)) {
      if (child == null || child === false) continue;
      if (typeof child === "string" || typeof child === "number") {
        element.appendChild(document.createTextNode(String(child)));
      } else if (child && (typeof Node !== "undefined" ? child instanceof Node : (child.nodeType || child.tagName))) {
        element.appendChild(child);
      }
    }
    return element;
  }

  function textNode(content) {
    return document.createTextNode(String(content == null ? "" : content));
  }

  // A circled question mark that shows its hint on hover or focus; `end` opens the hint leftwards near
  // the right edge. Clicking it inside a label leaves that label's control alone.
  function settingTip(text, end = false) {
    return el("span", { className: `setting-tip${end ? " end" : ""}`, tabindex: "0", role: "note", "aria-label": text, onClick: (e) => e.preventDefault() }, "?");
  }

  // Supported CLI providers
  const PROVIDERS = ["codex", "claude", "codebuddy", "grok", "antigravity", "pi", "deepseek", "opencode", "acp", "zcode"];
  const PROVIDER_NAMES = AN.providerHealth.names;

  // Application state
  let currentDoc = {
    version: 1,
    clis: {},
    modes: {},
  };
  let detected = {};
  const TABS = ["apps", "general", "bots", "memory", "extensions", "orchestration", "review", "avatars", "voice", "storage", "about"];
  // Sections that moved: old links still open the page that holds them now, at their part of it.
  const MOVED_TABS = { updates: ["about"], hosts: ["apps"], members: ["apps"], decision: ["orchestration", "decision"], advanced: ["review"] };
  let currentTab = "apps"; // One of TABS.
  let disabledMembers = {}; // Stashed per-provider scene configs from members-disabled.json.
  let dirty = false;
  let savedSnapshot = ""; // The document as last loaded or saved; dirty compares against it.
  let savedVersion = 0;
  let leaveTarget = null; // A navigation held back while there are unsaved changes.
  let busy = false;
  let probing = false; // A CLI re-probe is running; it never blocks saving.
  let probedAt = 0;
  let documentError = null;
  let documentLoadFailed = false;
  const DEFAULT_REVIEW_SLOTS = [
    {
      id: "review-main",
      name_zh: "主审",
      name_en: "Primary",
      hint_zh: "默认主力评审：完整 diff、行为缺陷与规格契约",
      hint_en: "Default reviewer: full diff, behavior defects, spec & contract",
      fallback_slot: null,
      unset_zh: "未设（默认自动选）",
      unset_en: "Unset (auto-pick)",
    },
    {
      id: "review-quick",
      name_zh: "快审",
      name_en: "Quick",
      hint_zh: "小型局部改动用；宜配快模型",
      hint_en: "For small local changes; prefer a fast model",
      fallback_slot: "review-main",
      unset_zh: "同主审",
      unset_en: "Same as Primary",
    },
    {
      id: "review-verify",
      name_zh: "独立验证",
      name_en: "Verify",
      hint_zh: "高危二意见、整改反证与争议阻断项核实",
      hint_en: "High-risk second pass, adversarial check, disputed blockers",
      fallback_slot: "review-main",
      unset_zh: "同主审（新线程）",
      unset_en: "Same as Primary (fresh thread)",
    },
  ];
  let reviewSlotsMeta = DEFAULT_REVIEW_SLOTS;
  let reviewSeats = {}; // review-slots.json local slots.
  let t3ReviewSeats = {}; // review-slots.json t3 slots.
  let reviewError = null;
  let permissionTiers = null; // permissions.json tiers by CLI; a CLI not in it runs "full".
  let permissionsError = null;
  let accounts = []; // Named accounts from accounts.json: { id, label, dir, managed }.
  let cleanAccounts = []; // Clean accounts from accounts.json: { id, provider, label, dir, managed, kind, shares? }.
  let cleanProviders = []; // The CLIs a clean account can be made for here.
  let defaultLabels = {}; // The names given to the CLIs' default accounts, by CLI.
  let accountsError = null;
  let providerHealth = {};
  let reviewSaves = 0; // Seats or tiers saved so far; a probe answered before a save carries old ones.
  let docVersion = 0; // Monotonic counter for save race detection
  // Keep unfinished option edits across drawer/mode changes without writing invalid values.
  const optionDrafts = new WeakMap();
  let operatedControl = null;

  const DEFAULT_SYNC_TIMEOUT_MS = 5000;

  // API Helpers
  // No default short timeout: cold-start loadMembers() may wait for prepare (up to 60s) and CLI
  // probing (up to 45s per CLI). Only callers holding enqueueMemberOp (syncHosts) pass timeoutMs.
  async function apiGetMembers(refresh = false, { timeoutMs = 0 } = {}) {
    const opts = refresh
      ? { method: "POST", headers: { "X-AgentNave-Action": "1" }, cache: "no-store" }
      : { cache: "no-store" };
    const formatStatus = (status) => L(`获取成员配置失败（${status}）`, `Failed to load worker settings (${status})`);
    let data;
    if (typeof AN.fetchJson === "function") {
      data = await AN.fetchJson("/settings/members", {
        ...opts,
        timeoutMs: refresh ? 0 : timeoutMs,
        timeoutMessage: L("读取配置超时", "Loading settings timed out"),
        formatStatus,
      });
    } else {
      const res = await fetch("/settings/members", opts);
      if (!res.ok) throw new Error(formatStatus(res.status));
      data = await res.json();
    }
    accounts = data.accounts?.accounts || [];
    cleanAccounts = data.accounts?.clean || [];
    cleanProviders = data.accounts?.clean_providers || [];
    defaultLabels = data.accounts?.default_labels || {};
    accountsError = data.accounts?.error || null;
    providerHealth = data.provider_health || {};
    renderProviderHealth(providerHealth);
    return data;
  }

  function renderProviderHealth(providers) {
    const box = $("provider-health");
    if (!box?.replaceChildren) return;
    const active = AN.providerHealth.rows(providers);
    const section = $("provider-health-section");
    if (section) section.hidden = !active.length;
    const labels = Object.fromEntries([...accounts, ...cleanAccounts].map((account) => [account.id, account.label]));
    const resume = async (row) => {
      try {
        const res = await fetch("/app/provider-health/clear", { method: "POST", headers: { "Content-Type": "application/json", "X-AgentNave-Action": "1" }, body: JSON.stringify(AN.providerHealth.clearBody(row)) });
        const data = await res.json();
        if (!res.ok || data.error) throw new Error(data.error || res.status);
        await apiGetMembers();
        S.renderCards?.();
      } catch (error) { showNotice(L(`解除失败：${error.message}`, `Could not clear cooldown: ${error.message}`), true); }
    };
    box.replaceChildren(...active.map((row) => el("div", { className: "s-row is-lead" },
      el("span", { className: "s-label" }, [AN.providerHealth.name(row, labels), row.model || row.quotaGroup, AN.providerHealth.reason(row.item, L), AN.providerHealth.recovery(row.item, L)].filter(Boolean).join(" · ")),
      el("button", { type: "button", onClick: () => resume(row) }, L("立即恢复", "Resume now")))));
  }

  // Answers a function that takes the reading in, so the caller can drop one a save overtook.
  async function apiGetReviewSlots() {
    const res = await fetch("/app/review-slots", { cache: "no-store" });
    if (!res.ok) throw new Error(L(`获取评审工位失败（${res.status}）`, `Failed to load review slots (${res.status})`));
    const data = await res.json();
    return () => {
      if (Array.isArray(data.slots) && data.slots.length) reviewSlotsMeta = data.slots;
      reviewSeats = data.document?.local || {};
      t3ReviewSeats = data.document?.t3 || {};
      reviewError = data.error || null;
    };
  }

  // The one POST of the pages that save by themselves; a refusal carries its status, so a value the
  // server found invalid (400) can be told from a write that failed.
  async function postJson(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-AgentNave-Action": "1" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.error) throw Object.assign(new Error(data.error || L(`操作没有完成（${res.status}）`, `The action did not complete (${res.status})`)), { status: res.status });
    return data;
  }

  function takeReview(data) {
    permissionTiers = data.permissions?.clis || null;
    permissionsError = data.permissions_error || null;
  }

  async function apiPostPermissions(doc) {
    const res = await fetch("/app/permissions", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-AgentNave-Action": "1" },
      body: JSON.stringify(doc),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.error) throw new Error(data.error || L(`保存失败（${res.status}）`, `Save failed (${res.status})`));
  }

  // What each tier means for each CLI when a task runs unattended; the server maps the tier to
  // that CLI's own options, "full" unless the user picked "auto". Pi has no approval step.
  const TIERS = [["auto", L("自动", "Auto")], ["full", L("完全放开", "Full access")]];
  // CLIs without a usable automatic reviewer: both tiers grant full access, so there is no choice.
  const FULL_ONLY = {
    codebuddy: L("CodeBuddy 的自动模式在派发时连查看目录都会拒绝，所以直接执行任何命令和改动。", "CodeBuddy’s auto mode rejects even directory listing when dispatched, so it runs with full access."),
    deepseek: L("DeepSeek 没有自动审核，所以直接执行任何命令和改动。", "DeepSeek has no automatic review, so it runs with full access."),
    zcode: L("ZCode 的 auto 模式尚未实现，所以直接执行任何命令和改动。", "ZCode’s auto mode is not implemented yet, so it runs with full access."),
  };
  const TIER_TEXT = {
    auto: {
      any: L("CLI 自带的自动审核放行常规命令和改动，明显危险的操作仍会被拦下。", "The CLI’s built-in auto-review allows routine commands and edits while blocking obviously dangerous operations."),
      antigravity: L("Antigravity 自动放行常规改动和安全命令，需要确认时由派发者代答。", "Antigravity approves routine edits and safe commands, and asks the dispatcher when approval is needed."),
      codex: L("Codex 自动审核放行命令，读写限在工作目录内。", "Codex auto-review allows commands while keeping reads and writes within the working directory."),
      claude: L("Claude Code 自动审核放行常规命令和改动，明显危险的操作仍会被拦下；这台电脑或账号用不了自动审核时，改为完全放开。", "Claude Code’s auto-review allows routine commands and edits while blocking obviously dangerous operations; where auto-review is unavailable, it runs with full access instead."),
    },
    full: {
      any: L("不再审核，直接执行任何命令和改动。只在你信任派给它的任务时选。", "Runs any command or edit without review. Choose only when you trust the dispatched tasks."),
      codex: L("不审核也不进沙箱，直接执行任何命令和改动。只在你信任派给它的任务时选。", "Runs any command or edit without review or sandbox. Choose only when you trust the dispatched tasks."),
      claude: L("不再审核，直接执行任何命令和改动；完全放开被禁用时，改用自动审核。只在你信任派给它的任务时选。", "Runs any command or edit without review; where full access is disabled, it uses auto-review instead. Choose only when you trust the dispatched tasks."),
    },
  };

  function permissionTier(provider) {
    return permissionTiers?.[provider] || "full";
  }

  async function setPermissionTier(provider, tier) {
    if (S.isProviderLocked?.(provider)) return;
    if (permissionsError) return showNotice(L(`${permissionsError}；请先修复或删除这个文件`, `${permissionsError}; fix or delete this file first`), true);
    if (busy) return showNotice(L("正在保存，请稍后再选", "Saving in progress; please try again shortly"), true);
    const clis = { ...(permissionTiers || {}), [provider]: tier };
    busy = true;
    S.updateControls();
    try {
      await apiPostPermissions({ version: 1, clis });
      permissionTiers = clis;
      reviewSaves += 1;
      showNotice(L(`已保存：${PROVIDER_NAMES[provider]} 的权限改为「${TIERS.find(([t]) => t === tier)[1]}」，之后单独干活和新开的会都生效`, `Saved: ${PROVIDER_NAMES[provider]} permissions set to “${TIERS.find(([t]) => t === tier)[1]}” for future solo tasks and new meetings`));
    } catch (err) {
      showNotice(L(`权限保存失败: ${err.message}`, `Failed to save permissions: ${err.message}`), true);
    } finally {
      busy = false;
      S.updateControls();
    }
    S.renderCards();
  }

  function renderPermission(provider) {
    if (provider === "pi") return null;
    if (FULL_ONLY[provider]) {
      return el("div", { className: "s-row" },
        el("span", { className: "s-label" }, textNode(L("权限", "Permissions")), settingTip(FULL_ONLY[provider])),
        el("div", { className: "s-control" }, el("span", { className: "member-muted" }, L("完全放开", "Full access"))));
    }
    const tier = permissionTier(provider);
    const tierText = (key) => TIER_TEXT[key][provider] || TIER_TEXT[key].any;
    return el("div", { className: "s-row" },
      el("span", { className: "s-label" },
        textNode(L("权限", "Permissions")),
        settingTip(L(`自动：${tierText("auto")} 完全放开：${tierText("full")} 选完立即保存。`, `Auto: ${tierText("auto")} Full access: ${tierText("full")} Saved immediately when selected.`))),
      el("div", { className: "s-control" },
        el("select", {
          className: "member-model",
          title: permissionsError,
          "aria-label": L("权限", "Permissions"),
          dataset: { focusKey: `${provider}/tier` },
          disabled: Boolean(permissionsError),
          onChange: (e) => setPermissionTier(provider, e.target.value),
        }, TIERS.map(([value, label]) => el("option", { value, selected: value === tier }, label))),
        permissionsError && el("p", { className: "member-error" }, L(
          "权限配置有误，请修复数据目录里的 permissions.json 后重开设置",
          "Permissions config has errors; fix permissions.json in the data folder and reopen Settings",
        ))));
  }

  const clone = (v) => (typeof structuredClone === "function" ? structuredClone(v) : JSON.parse(JSON.stringify(v)));

  async function apiPostMembers(doc, baseDoc) {
    const document = S.confirmScenes(clone(doc));
    const base = baseDoc
      ? S.confirmScenes(clone(baseDoc))
      : S.confirmScenes(JSON.parse(savedSnapshot || JSON.stringify({ version: 1, clis: {}, modes: { task: {}, discussion: {} } })));
    const res = await fetch("/app/members", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-AgentNave-Action": "1",
      },
      body: JSON.stringify({ base, document }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.error) {
      const err = new Error(data.error || L(`保存失败（服务返回 ${res.status}），请稍后重试`, `Save failed (server returned ${res.status}); please try again`));
      err.status = res.status;
      throw err;
    }
    return data;
  }

  async function apiPostMemberToggle(provider, enabled) {
    const res = await fetch("/app/members/toggle", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-AgentNave-Action": "1",
      },
      body: JSON.stringify({ provider, enabled: Boolean(enabled) }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.error) {
      throw new Error(data.error || L(`保存失败（服务返回 ${res.status}），请稍后重试`, `Save failed (server returned ${res.status}); please try again`));
    }
    return data;
  }

  // Bosses sharing a rules file have one mode: the first set among them, else the default.
  const bossMode = (doc, boss) => boss.keys.map((key) => doc.apps?.[key]).find(Boolean) ?? doc.preset;

  // A row's mode lives in `apps` only where it differs from `preset`.
  function withModes(doc, preset, modes) {
    const apps = { ...doc.apps, ...modes };
    for (const key of Object.keys(apps)) if (apps[key] === preset) delete apps[key];
    const next = { ...doc, preset, apps };
    if (!Object.keys(apps).length) delete next.apps;
    return next;
  }

  async function apiGetStatus() {
    const res = await fetch("/app/status", { cache: "no-store" });
    if (!res.ok) throw new Error(L(`获取状态失败（${res.status}）`, `Failed to load status (${res.status})`));
    return res.json();
  }

  async function apiCheckUpdate(quiet = false) {
    // quiet: a failed check keeps the previous state instead of reporting a failure.
    const res = await fetch(quiet ? "/app/update/check?quiet=1" : "/app/update/check", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-AgentNave-Action": "1",
      },
    });
    if (!res.ok) throw new Error(L(`检查更新失败（${res.status}）`, `Update check failed (${res.status})`));
    return res.json();
  }

  // Notice display
  // Settings name the two modes by what the employees do in them.
  const SCENES = { task: L("单独干活", "Solo tasks"), discussion: L("开会", "Meetings") };
  function showNotice(msg, isError = false) {
    const notice = $("notice");
    notice.textContent = msg;
    notice.classList.toggle("error", isError);
  }

  let validationNoticeShown = false;

  // Single serial queue for every frontend operation that reads/merges/writes members.json:
  // saveMembers, toggleProvider, syncHosts, and advanced.js listPickModel. When idle, starts
  // synchronously up to its first await so callers see immediate state transitions.
  let memberOpTail = null;
  const isMemberOpBusy = () => Boolean(memberOpTail);
  function enqueueMemberOp(fn) {
    let run;
    if (!memberOpTail) {
      try {
        run = Promise.resolve(fn());
      } catch (err) {
        run = Promise.reject(err);
      }
    } else {
      run = memberOpTail.then(fn, fn);
    }
    const tail = run.then(() => {}, () => {}).finally(() => {
      if (memberOpTail === tail) memberOpTail = null;
    });
    memberOpTail = tail;
    return run;
  }

  function markSaved(snapshot = JSON.stringify(currentDoc), version = docVersion) {
    savedSnapshot = snapshot;
    savedVersion = version;
    S.refreshDirty();
  }

  function discardMembersDraft() {
    if (savedSnapshot) currentDoc = JSON.parse(savedSnapshot);
    savedVersion = docVersion;
    validationNoticeShown = false;
    S.refreshDirty();
    S.renderCards?.();
  }

  // Three-way rebase mirroring Rust merge_members: unchanged fields relative to `base` adopt
  // `server`, while local unsaved edits (`local !== base`) are replayed onto `server`.
  function rebaseMembers(base, local, server) {
    const out = clone(server || { version: 1, clis: {}, modes: { task: {}, discussion: {} } });
    out.clis ||= {};
    out.modes ||= {};
    for (const provider of PROVIDERS) {
      const bCli = base?.clis?.[provider] ?? null;
      const lCli = local?.clis?.[provider] ?? null;
      if (!sameJson(lCli, bCli)) {
        const sCli = clone(out.clis[provider] || { models: {} });
        sCli.models ||= {};
        for (const field of ["allowed_models", "executable_source"]) {
          const bVal = bCli && Object.hasOwn(bCli, field) ? bCli[field] : undefined;
          const lVal = lCli && Object.hasOwn(lCli, field) ? lCli[field] : undefined;
          if (!sameJson(lVal ?? null, bVal ?? null) || (lVal === undefined) !== (bVal === undefined)) {
            if (lVal === undefined) delete sCli[field];
            else sCli[field] = clone(lVal);
          }
        }
        const bModels = bCli?.models || {};
        const lModels = lCli?.models || {};
        const keys = new Set([...Object.keys(bModels), ...Object.keys(lModels), ...Object.keys(sCli.models)]);
        for (const model of keys) {
          const bM = Object.hasOwn(bModels, model) ? bModels[model] : undefined;
          const lM = Object.hasOwn(lModels, model) ? lModels[model] : undefined;
          if (!sameJson(lM ?? null, bM ?? null) || (lM === undefined) !== (bM === undefined)) {
            if (lM === undefined) delete sCli.models[model];
            else sCli.models[model] = clone(lM);
          }
        }
        if (!lCli && !Object.keys(sCli.models).length && !Object.hasOwn(sCli, "allowed_models") && !Object.hasOwn(sCli, "executable_source")) {
          delete out.clis[provider];
        } else {
          out.clis[provider] = sCli;
        }
      }
      const normScene = (s) => (s ? { overrides: {}, ...s } : null);
      for (const scene of SCENE_IDS) {
        if (!Object.hasOwn(out.modes, scene)) continue;
        const bScene = base?.modes?.[scene]?.[provider] ?? null;
        const lScene = local?.modes?.[scene]?.[provider] ?? null;
        const sHas = Object.hasOwn(out.modes[scene], provider);
        if (!sameJson(normScene(lScene), normScene(bScene))) {
          // Single rule matching Rust merge_members: a scene present in base but absent on server
          // was closed elsewhere and must never be re-inserted from a stale local draft.
          if (bScene && !sHas) continue;
          if (lScene) out.modes[scene][provider] = clone(lScene);
          else delete out.modes[scene][provider];
        }
      }
    }
    return out;
  }

  // Single entry point for applying any authoritative server document (save, toggle, syncHosts,
  // listPickModel, refresh): savedSnapshot becomes serverDoc; if there were no unsaved edits,
  // currentDoc adopts serverDoc directly, otherwise local edits are rebased onto serverDoc.
  function applyServerMembers(serverDoc, serverDisabled, { baseDoc = null, docVersionAtStart = null } = {}) {
    const nextServer = clone(serverDoc || { version: 1, clis: {}, modes: {} });
    if (serverDisabled && typeof serverDisabled === "object") {
      disabledMembers = clone(serverDisabled);
    }
    const hadDraft = dirty || (docVersionAtStart != null && docVersion !== docVersionAtStart);
    if (!hadDraft) {
      currentDoc = clone(nextServer);
      markSaved(JSON.stringify(nextServer));
      return;
    }
    const prevBase = baseDoc
      ? S.confirmScenes(clone(baseDoc))
      : S.confirmScenes(JSON.parse(savedSnapshot || JSON.stringify(nextServer)));
    currentDoc = rebaseMembers(prevBase, S.confirmScenes(clone(currentDoc)), S.confirmScenes(clone(nextServer)));
    savedSnapshot = JSON.stringify(nextServer);
    S.refreshDirty();
  }

  // Key order carries no meaning: turning a CLI off and on again moves it to the end of its scene.
  const canonical = (value) => Array.isArray(value) ? value.map(canonical)
    : value && typeof value === "object"
      ? Object.fromEntries(Object.keys(value).sort().map((key) => [key, canonical(value[key])]))
      : value;
  const sameJson = (a, b) => JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));

  // Unsaved means the document differs from the saved one, or an edit left an option draft
  // that cannot be written yet.
  function refreshDirty() {
    dirty = limitChanged() || (docVersion !== savedVersion &&
      (!sameJson(currentDoc, JSON.parse(savedSnapshot || "null")) || configurationErrors().length > 0));
  }

  function incDocVersion() {
    docVersion++;
    S.refreshDirty();
    S.updateControls();
  }

  function formatDroppedNotice(dropped) {
    if (!Array.isArray(dropped) || !dropped.length) return "";
    const names = dropped.map((p) => PROVIDER_NAMES[p] || p).join(L("、", ", "));
    return L(
      `${names} 已在其他位置关闭，对它的修改未保存`,
      `${names} was turned off elsewhere; changes to it were not saved`,
    );
  }

  // Single pointer-press guard shared by the redraw entry points of the pages that save by themselves:
  // while the primary button is pressed on a non-select control—and through pointerup microtasks
  // until native click dispatch finishes—redraws are coalesced and flushed once against live state.
  let pointerPressed = false;
  let accountDialogOpen = false;
  let pressReleaseTimer = null;
  let pressCapTimer = null;
  const deferredRenders = new Map();

  function shouldDefer(key) {
    return pointerPressed || (accountDialogOpen && (key === "cards" || key === "hosts"));
  }
  function flushDeferredRenders() {
    if (!deferredRenders.size) return;
    if (deferredRenders.has("hosts") && !shouldDefer("hosts")) deferredRenders.delete("cards"); // It draws the cards too.
    const ready = [];
    for (const [key, render] of deferredRenders) {
      if (!shouldDefer(key)) {
        ready.push(render);
        deferredRenders.delete(key);
      }
    }
    for (const render of ready) render();
  }
  function releasePress() {
    if (pressReleaseTimer) { clearTimeout(pressReleaseTimer); pressReleaseTimer = null; }
    if (pressCapTimer) { clearTimeout(pressCapTimer); pressCapTimer = null; }
    if (!pointerPressed) return;
    pointerPressed = false;
    flushDeferredRenders();
  }
  function setAccountDialogOpen(open) {
    const next = Boolean(open);
    if (accountDialogOpen === next) return;
    accountDialogOpen = next;
    if (!accountDialogOpen) flushDeferredRenders();
  }
  function isNativeMenuControl(target) {
    if (!target) return false;
    const tag = String(target.tagName || "").toUpperCase();
    if (["SELECT", "OPTION", "OPTGROUP"].includes(tag)) return true;
    return Boolean(target.closest?.("select, option, optgroup"));
  }
  if (typeof window?.addEventListener === "function") {
    window.addEventListener("pointerdown", (e) => {
      if (e && e.button != null && e.button !== 0) return;
      if (isNativeMenuControl(e?.target)) return;
      if (pressReleaseTimer) { clearTimeout(pressReleaseTimer); pressReleaseTimer = null; }
      pointerPressed = true;
      if (pressCapTimer) clearTimeout(pressCapTimer);
      pressCapTimer = setTimeout(releasePress, 1000);
    }, true);
    window.addEventListener("pointerup", () => {
      if (!pointerPressed) return;
      if (!pressReleaseTimer) pressReleaseTimer = setTimeout(releasePress, 0);
    }, true);
    window.addEventListener("pointercancel", releasePress, true);
    window.addEventListener("contextmenu", releasePress, true);
    window.addEventListener("blur", releasePress);
  }
  function deferIfPressed(key, fn) {
    if (!shouldDefer(key)) return false;
    deferredRenders.set(key, fn);
    return true;
  }
  const isPointerPressed = () => pointerPressed;

  // Host cards publish after a connection. Reload a clean employee editor, or add the CLIs the
  // connection confirmed to unsaved edits, so a later save cannot drop them.
  // The key is only recorded once a read was applied. Host cards publish only on change, so a read
  // that was skipped or overtaken retries by itself with the latest hosts.
  let membersHostsKey = "";
  let membersHostsReading = false;
  let membersHostsPromise = null;
  let membersHosts = null;
  let membersHostsRetry = null;
  const hostsKey = (hosts) => JSON.stringify((hosts?.hosts || [])
    .filter((host) => host.status === "connected")
    .map((host) => [host.id, host.last_action?.at]));
  const retryHosts = () => { membersHostsRetry ||= setTimeout(() => { membersHostsRetry = null; void syncHosts(); }, 1000); };

  window.addEventListener("agentnave:hosts", ({ detail }) => {
    membersHosts = detail;
    return syncHosts();
  });

  // Single synchronization path after host changes (both event-driven and awaited by connect()).
  // Passes an explicit timeout because this queued read runs only after initial loadMembers() has
  // populated savedSnapshot, and must never wedge enqueueMemberOp or keep a connect lock stuck.
  function syncHosts({ awaitInFlight = false } = {}) {
    const key = hostsKey(membersHosts);
    if (key === membersHostsKey) return awaitInFlight ? Promise.resolve() : undefined;
    if (membersHostsReading) return awaitInFlight ? (membersHostsPromise || Promise.resolve()) : undefined;
    if (!savedSnapshot) {
      retryHosts();
      return awaitInFlight ? Promise.resolve() : undefined;
    }
    membersHostsReading = true;
    let done = false;
    const p = enqueueMemberOp(async () => {
      try {
        if (!savedSnapshot) {
          retryHosts();
          return;
        }
        const before = docVersion;
        const snapshot = savedSnapshot;
        const data = await apiGetMembers(false, { timeoutMs: S.readTimeoutMs ?? DEFAULT_SYNC_TIMEOUT_MS });
        if (savedSnapshot !== snapshot) {
          retryHosts();
          return;
        }
        if (data.error) {
          documentError = data.error;
          documentLoadFailed = false;
          S.renderErrorBanner();
          S.updateControls();
          retryHosts();
          return;
        }
        const serverDoc = data.document || { version: 1, clis: {}, modes: {} };
        const prevDocStr = JSON.stringify(currentDoc);
        const prevDisabledStr = JSON.stringify(disabledMembers);
        const hadDocError = Boolean(documentError);
        applyServerMembers(serverDoc, data.disabled_members, { docVersionAtStart: before });
        if (hadDocError || (!dirty && docVersion === before)) {
          documentError = data.error || null;
          documentLoadFailed = false;
          S.renderErrorBanner();
        }
        membersHostsKey = key;
        if (hadDocError || JSON.stringify(currentDoc) !== prevDocStr || JSON.stringify(disabledMembers) !== prevDisabledStr || (!dirty && docVersion === before)) {
          S.renderCards();
        }
      } catch {
        retryHosts();
      } finally {
        done = true;
        membersHostsReading = false;
        membersHostsPromise = null;
        // Hosts published during the read are read again now.
        if (hostsKey(membersHosts) !== key) void syncHosts();
      }
    });
    if (!done) membersHostsPromise = p;
    return p;
  }

  function optionRows(config) {
    return optionDrafts.get(config) || Object.entries(config.options || {}).map(([key, value]) => ({
      key, type: typeof value, raw: String(value),
    }));
  }

  function parseOptionRows(rows) {
    const entries = [];
    const errors = [];
    const keys = new Set();
    for (const [index, row] of rows.entries()) {
      const label = L(`参数第 ${index + 1} 行`, `Option row ${index + 1}`);
      if (!row.key.trim()) errors.push(L(`${label}：请填写参数键`, `${label}: Enter an option key`));
      if (row.key.trim() && keys.has(row.key)) errors.push(L(`${label}：参数键 ${row.key} 重复`, `${label}: Duplicate option key ${row.key}`));
      if (["model", "effort"].includes(row.key)) errors.push(L(`${label}：不能使用 ${row.key} 键`, `${label}: Cannot use ${row.key} as an option key`));
      keys.add(row.key);
      let value = row.raw;
      if (row.type === "number") {
        value = Number(row.raw);
        if (!row.raw.trim() || !Number.isFinite(value)) errors.push(L(`${label}：必须为有效有限数字`, `${label}: Must be a valid finite number`));
      } else if (row.type === "boolean") {
        value = row.raw === "true";
      }
      entries.push([row.key, value]);
    }
    return { options: Object.fromEntries(entries), errors };
  }

  function effortError(config) {
    if (Object.hasOwn(config, "effort") && !config.effort) {
      return L("默认思考档位不可为空，请选择具体档位或清除默认设置（覆盖时选择继承）", "Default effort cannot be empty; choose a level or clear the default (or inherit when overriding)");
    }
    if (Object.hasOwn(config, "effort") && config.efforts?.length && !config.efforts.includes(config.effort)) {
      return L(`默认思考档位“${config.effort}”不在允许档位中，请重新选择默认档位或调整允许档位（覆盖时也可改为继承）`, `Default effort “${config.effort}” is not in allowed levels; choose another default or adjust allowed levels (or inherit when overriding)`);
    }
    return null;
  }

  // Validate every mode, including collapsed drawers and inherited defaults in other modes.
  function configurationErrors() {
    const errors = [];
    const add = (provider, model, scope, message) => {
      if (message) errors.push({ provider, model, scope, message: L(`${scope} / ${provider} / ${S.modelText(provider, model)}：${message}`, `${scope} / ${provider} / ${S.modelText(provider, model)}: ${message}`) });
    };
    const check = (config, provider, model, scope) => {
      add(provider, model, scope, effortError(config));
      for (const error of parseOptionRows(optionRows(config)).errors) add(provider, model, scope, error);
    };
    for (const [provider, cli] of Object.entries(currentDoc.clis || {})) {
      for (const [model, shared] of Object.entries(cli.models)) check(shared, provider, model, L("共享", "Shared"));
      const pool = cli.allowed_models;
      if (Array.isArray(pool) && pool.length === 0) {
        add(provider, L("可用模型", "Available models"), L("共享", "Shared"), L("至少选一个模型", "Select at least one model"));
      }
    }
    for (const [mode, providers] of Object.entries(currentDoc.modes || {})) {
      const scope = SCENES[mode];
      for (const [provider, selection] of Object.entries(providers)) {
        const models = currentDoc.clis?.[provider]?.models || {};
        for (const model of selection.models) {
          if (!Object.hasOwn(models, model)) add(provider, model, scope, L("模型尚未配置", "Model is not configured"));
        }
        if (Object.hasOwn(selection, "default") &&
            (!Object.hasOwn(models, selection.default) || (!S.hasPool(provider) && selection.models.length && !selection.models.includes(selection.default)))) {
          add(provider, selection.default, scope, L("默认模型不在允许范围内", "Default model is not in the allowed list"));
        }
        for (const [model, override] of Object.entries(selection.overrides || {})) {
          if (!Object.hasOwn(models, model)) add(provider, model, scope, L("覆盖的模型尚未配置", "Overridden model is not configured"));
          add(provider, model, scope, effortError({ ...models[model], ...override }));
          for (const error of parseOptionRows(optionRows(override)).errors) add(provider, model, scope, error);
        }
      }
    }
    for (const [mode, providers] of Object.entries(currentDoc.defaults || {})) {
      const scope = SCENES[mode];
      for (const [provider, model] of Object.entries(providers)) {
        if (!Object.hasOwn(currentDoc.clis?.[provider]?.models || {}, model)) add(provider, model, scope, L("默认模型尚未配置", "Default model is not configured"));
      }
    }
    // A chosen default model runs at a chosen level; only one left to the CLI may go without.
    for (const scene of SCENE_IDS) {
      for (const provider of PROVIDERS) {
        const current = S.slot(scene, provider);
        if (current.model && !current.effort && S.effortLevels(provider, current.model).length > 1) {
          add(provider, current.model, SCENES[scene], L("要选一个思考档位", "Choose an effort level"));
        }
        if (current.enabled && current.allowed && !current.model) {
          add(provider, L("默认模型", "default model"), SCENES[scene], L("要选一个默认模型", "Choose a default model"));
        }
        if (current.enabled && current.model && S.outOfPool(provider, current.model)) {
          add(provider, current.model, SCENES[scene], L("不在可用模型里", "Not in the available models"));
        }
      }
    }
    return errors;
  }

  // Why the employees cannot be saved as they stand, or null.
  function memberValidationError() {
    if (documentError) return documentError;
    const errors = S.memberSaveErrors?.() || configurationErrors();
    return errors.length ? errors[0].message : null;
  }

  function updateControls() {
    if (!unsaved() && !busy) leaveTarget = null;
    S.renderLeaveConfirm();
    S.renderBadge();

    const errors = S.memberSaveErrors?.() || configurationErrors();

    const maxRunning = $("max-running");
    if (maxRunning) maxRunning.disabled = busy;
    const officeLimit = $("office-desk-limit");
    if (officeLimit) officeLimit.disabled = busy || !limitDoc || Boolean(limitError);
    if (typeof document.querySelectorAll === "function") {
      for (const sw of document.querySelectorAll(".app-exec-switch")) {
        const provider = sw.dataset?.provider || sw.dataset?.focusKey?.split("/")?.[0];
        sw.disabled = busy || Boolean(S.isProviderLocked?.(provider)) || Boolean(documentError) || !savedSnapshot;
      }
    }
    const hostsRefreshing = Boolean(AN.hosts?.isRefreshing?.());
    const refreshing = probing || hostsRefreshing;
    const refreshBtn = $("refresh-apps");
    if (refreshBtn) {
      refreshBtn.disabled = busy || refreshing || S.cliBusy() || Boolean(AN.hosts?.isBatch?.());
      refreshBtn.textContent = refreshing ? L("刷新中…", "Refreshing…") : L("刷新", "Refresh");
      refreshBtn.classList?.toggle?.("pending", refreshing);
    }

    if (errors.length && dirty) {
      validationNoticeShown = true;
      showNotice(errors[0].message, true);
    } else if (validationNoticeShown) {
      validationNoticeShown = false;
      showNotice("");
    }

    // Readonly state if document error
    const paneApps = $("pane-apps");
    if (paneApps) {
      paneApps.classList.toggle("pane-readonly", Boolean(documentError));
    }
  }

  // settings.json, read by the service before each start. The running limit is saved with 员工 and its
  // draft is the menu itself; the per-CLI settings are saved as soon as they are picked.
  let limitDoc = null;
  let limitBounds = null;
  let limitError = null;
  let limitRevision = 0; // Ignore reads started before an immediate save.
  const DEFAULT_MAX_RUNNING = 12; // as the service and the tray have it
  const DEFAULT_OFFICE_DESK_LIMIT = 6;
  const MAX_OFFICE_DESK_LIMIT = 12;
  const limitSaved = () => limitDoc?.max_running ?? DEFAULT_MAX_RUNNING;
  const limitChanged = () => Boolean($("max-running").options.length) && Number($("max-running").value) !== limitSaved();

  const syncOfficeLimit = () => {
    const menu = $("office-desk-limit");
    if (!menu) return;
    $("office-limit-label").textContent = L("办公室最多显示的完整小人数", "Max full desks in office");
    const min = limitBounds?.min ?? 1;
    const max = limitBounds?.max ?? MAX_OFFICE_DESK_LIMIT;
    const def = limitBounds?.default ?? DEFAULT_OFFICE_DESK_LIMIT;
    const boundsKey = `${min}|${max}|${def}|${document.documentElement?.lang || ""}`;
    if (!menu.options.length || menu.dataset?.boundsKey !== boundsKey) {
      menu.replaceChildren?.();
      for (let n = min; n <= max; n += 1)
        menu.append(el("option", { value: String(n) }, n === def ? L(`${n}（默认）`, `${n} (default)`) : String(n)));
      if (menu.dataset) menu.dataset.boundsKey = boundsKey;
    }
    menu.value = String(limitDoc?.office_desk_limit ?? def);
    menu.disabled = busy || !limitDoc || Boolean(limitError);
  };

  // Built-in extensions (ADR-0181), and the section each one owns.
  const EXTENSIONS = ["score", "specialists", "memory_dream", "voice"];
  const EXTENSION_TABS = { bots: "specialists", memory: "memory_dream", voice: "voice" };
  const extensionOff = tab => Object.hasOwn(EXTENSION_TABS, tab) && AN.extensions?.()?.[EXTENSION_TABS[tab]] === false;
  let extensionsBusy = false;
  async function loadExtensions() {
    if (extensionsBusy) return;
    extensionsBusy = true;
    const status = $("extensions-status");
    const inputs = EXTENSIONS.map(key => [key, $("extension-" + key)]);
    const report = message => { status.textContent = message; status.hidden = !message; };
    const lock = on => { extensionsBusy = on; for (const [, input] of inputs) input.disabled = on; };
    for (const key of EXTENSIONS) {
      const art = $(`extension-${key}-art`);
      if (!art.src) art.src = AN.art.url(`extensions/${key}.webp`);
    }
    lock(true);
    report("");
    try {
      const data = await AN.fetchJson("/app/settings");
      if (data.error) throw new Error(data.error);
      AN.setExtensions(data.settings.extensions || {});
      for (const [key, input] of inputs) {
        input.checked = data.settings.extensions?.[key] === true;
        input.onchange = async () => {
          const enabled = input.checked;
          lock(true);
          report("");
          try {
            const result = await AN.post("/app/settings", { version: 1, extensions: { [key]: enabled } });
            AN.setExtensions({ [key]: enabled });
            window.AgentNaveSettingsFrame?.extensions({ [key]: enabled });
            if (result.failures?.length) report(L("已保存，部分应用未同步。", "Saved. Some apps could not sync."));
          } catch (error) {
            input.checked = !enabled;
            report(error.message);
          } finally {
            lock(false);
          }
        };
      }
      lock(false);
    } catch (error) {
      report(error.message);
    } finally {
      extensionsBusy = false;
    }
  }

  // An extension that is off has no section; one open at that moment gives way to the extensions page.
  function syncExtensionTabs() {
    const values = AN.extensions();
    for (const [tab, key] of Object.entries(EXTENSION_TABS)) {
      const nav = $("nav-" + tab);
      if (nav) nav.hidden = values?.[key] !== true;
    }
    for (const key of EXTENSIONS) {
      const link = $(`extension-${key}-link`);
      if (link) link.hidden = values?.[key] !== true;
    }
    if (extensionOff(currentTab)) setTab(currentTab);
  }
  window.addEventListener("agentnave:extensions", syncExtensionTabs);

  async function loadLimit() {
    const revision = limitRevision;
    if (!$("max-running").options.length) {
      for (let n = 1; n <= 32; n += 1) $("max-running").append(el("option", { value: String(n) }, n === DEFAULT_MAX_RUNNING ? L(`${n}（默认）`, `${n} (default)`) : String(n)));
      $("max-running").value = String(DEFAULT_MAX_RUNNING);
    }
    try {
      const response = await fetch("/app/settings", { cache: "no-store" });
      if (!response.ok) throw new Error(L(`读取失败（${response.status}）`, `Load failed (${response.status})`));
      const data = await response.json();
      if (busy || revision !== limitRevision) return;
      const keep = limitChanged();
      limitDoc = data.settings;
      limitBounds = data.limits?.office_desk_limit || limitBounds;
      limitError = data.error || null;
      if (!keep) $("max-running").value = String(data.settings.max_running);
      if (data.error) showNotice(L(`${data.error}；保存会用当前值覆盖`, `${data.error}; saving will overwrite with the current value`), true);
    } catch (error) {
      if (busy || revision !== limitRevision) return;
      limitDoc = null;
      limitError = null;
      showNotice(L(`无法读取员工运行设置：${error.message}`, `Failed to load worker runtime settings: ${error.message}`), true);
    }
    syncOfficeLimit();
    S.refreshDirty();
    S.renderCards();
  }

  async function postSettings(change, failure) {
    const response = await fetch("/app/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-AgentNave-Action": "1" },
      body: JSON.stringify({ version: 1, ...change }),
    });
    const data = await response.json();
    if (!response.ok || data.error) throw new Error(data.error || failure(response.status));
  }

  async function saveLimit() {
    const value = Number($("max-running").value);
    // A broken file is repaired by writing the other settings back at their defaults.
    const repaired = limitError ? { history_retention_days: null, account_concurrency: {} } : {};
    await postSettings({ max_running: value, ...repaired },
      (status) => L(`同时执行的任务上限保存失败（服务返回 ${status}），请稍后重试`, `Failed to save max concurrent tasks (server returned ${status}); please try again`));
    limitDoc = { ...(limitDoc || {}), version: 1, max_running: value, ...repaired };
    limitError = null;
    limitRevision += 1;
  }

  async function saveLimitImmediate() {
    if (busy) {
      $("max-running").value = String(limitSaved());
      return;
    }
    busy = true;
    limitRevision += 1;
    S.updateControls();
    // A repair can preserve a valid office limit that the failed read did not expose.
    const reload = !limitDoc || limitError;
    try {
      await saveLimit();
      showNotice(L("设置已保存", "Settings saved"));
    } catch (error) {
      $("max-running").value = String(limitSaved());
      showNotice(error.message, true);
      return;
    } finally {
      busy = false;
      limitRevision += 1;
      S.refreshDirty();
      S.updateControls();
    }
    if (reload) await loadLimit();
  }

  // A setting that applies to both scenes and is saved as soon as it is selected. A failed write
  // redraws the control with the saved value.
  async function saveNow(change, failed) {
    if (busy || !limitDoc || limitError) return S.renderCards();
    busy = true;
    limitRevision += 1;
    S.updateControls();
    try {
      await postSettings(change, (status) => L(`保存失败（服务返回 ${status}），请稍后重试`, `Save failed (server returned ${status}); please try again`));
      limitDoc = { ...limitDoc, ...change };
      showNotice(L("设置已保存", "Settings saved"));
    } catch (error) {
      showNotice(failed(error.message), true);
    } finally {
      busy = false;
      limitRevision += 1;
      S.renderCards();
    }
  }

  async function saveOfficeLimit() {
    await saveNow({ office_desk_limit: Number($("office-desk-limit").value) },
      reason => L(`办公室显示上限保存失败：${reason}`, `Failed to save office desk limit: ${reason}`));
    syncOfficeLimit();
  }

  // The whole map goes out, so the other CLIs' limits, unknown ones included, stay.
  const setAccountConcurrency = (provider, limit) => saveNow(
    { account_concurrency: { ...limitDoc?.account_concurrency, [provider]: limit } },
    (reason) => L(`单账号并发上限保存失败：${reason}`, `Failed to save per-account concurrency: ${reason}`));

  const unsaved = () => dirty || S.orchestrationUnsaved()
    || Boolean(window.AgentNaveVoiceSettings?.hasDrafts?.())
    || Boolean(window.AgentNaveSeats?.hasKeyDraft?.())
    || Boolean(window.AgentNaveBotsSettings?.hasDrafts?.());

  // Switch tabs
  function setTab(tab) {
    let part = null;
    if (Object.hasOwn(MOVED_TABS, tab)) [tab, part = null] = MOVED_TABS[tab];
    if (extensionOff(tab)) {
      tab = "extensions";
      globalThis.history?.replaceState(null, "", "#extensions");
    }
    const changed = currentTab !== tab;
    // Status lines belong to the tab that produced them.
    if (changed) {
      showNotice("");
      window.scrollTo(0, 0); // A section opens at its top, not where the last one was left.
    }
    currentTab = tab;
    window.AgentNavePaneLoader?.show(tab);
    for (const id of TABS) {
      const nav = $("nav-" + id);
      if (nav) {
        if (tab === id) nav.setAttribute("aria-current", "page");
        else nav.removeAttribute("aria-current");
      }
      const pane = $("pane-" + id);
      if (pane) pane.hidden = tab !== id;
    }
    if (tab === "general") {
      window.AgentNaveLanguageSettings?.load();
      window.AgentNaveGeneralSettings?.load();
      window.AgentNaveAlertsSettings?.load();
    }
    if (tab === "avatars") {
      window.AgentNaveGeneralSettings?.load();
    }
    if (tab === "voice") window.AgentNaveVoiceSettings?.load();
    if (tab === "extensions") loadExtensions();
    if (tab === "memory") window.AgentNaveMemorySettings?.load();
    if (tab === "bots") window.AgentNaveBotsSettings?.load();
    // Shown on the memory page, or on the specialists page while that is all it organizes.
    if (tab === "memory" || tab === "bots") window.AgentNaveMemoryDream?.load();
    else window.AgentNaveMemoryDream?.sync?.();
    if (tab === "about") S.loadStatus().then(S.checkIfStale);
    if (tab === "apps") {
      S.loadOrchestration();
      loadLimit();
    }
    if (tab === "orchestration") {
      if (part === "decision") S.openDecision?.();
      S.loadReviewSlots?.(); // T3 orchestration may be turned on with review seats alone.
      S.loadOrchestration();
      loadLimit();
    }
    if (tab === "review") {
      window.AgentNaveSkills?.load();
      window.AgentNaveReviewSwitches?.load();
      S.loadReviewSlots?.();
      S.loadOrchestration(); // Also reads whether T3 Code is there.
    }
    if (tab === "storage") {
      window.AgentNaveStorageSettings?.load();
      window.AgentNaveIsolatedCleanupSettings?.load();
    }
  }

  const SCENE_IDS = ["task", "discussion"];
  const OFF = "\u0000off"; // The model menu entry that stops a scene from using a CLI.

  // State other files reassign is reached through these accessors, so every file sees the live value.
  S.share = (accessors) => {
    for (const [name, [get, set]] of Object.entries(accessors)) {
      Object.defineProperty(S, name, { get, set, enumerable: true, configurable: true });
    }
  };
  Object.assign(S, {
    $, L, el, textNode, settingTip, PROVIDERS, PROVIDER_NAMES, apiGetMembers,
    apiGetReviewSlots, postJson, takeReview, renderPermission, apiPostMembers, apiPostMemberToggle, apiGetStatus, apiCheckUpdate, SCENES,
    bossMode, withModes, memberValidationError, TABS, MOVED_TABS,
    showNotice, enqueueMemberOp, isMemberOpBusy, rebaseMembers, applyServerMembers, formatDroppedNotice, deferIfPressed, isPointerPressed, setAccountDialogOpen, syncHosts, markSaved, discardMembersDraft, sameJson, refreshDirty, incDocVersion, configurationErrors,
    updateControls, limitChanged, loadLimit, saveLimit, saveLimitImmediate, saveOfficeLimit, setAccountConcurrency, unsaved, setTab, SCENE_IDS, OFF
  });
  S.share({
    currentDoc: [() => currentDoc, (v) => { currentDoc = v; }],
    disabledMembers: [() => disabledMembers, (v) => { disabledMembers = v && typeof v === "object" ? v : {}; }],
    docVersion: [() => docVersion],
    detected: [() => detected, (v) => { detected = v; }],
    currentTab: [() => currentTab],
    dirty: [() => dirty, (v) => { dirty = v; }],
    savedSnapshot: [() => savedSnapshot, (v) => { savedSnapshot = v; }],
    leaveTarget: [() => leaveTarget, (v) => { leaveTarget = v; }],
    busy: [() => busy, (v) => { busy = v; }],
    probing: [() => probing, (v) => { probing = v; }],
    probedAt: [() => probedAt, (v) => { probedAt = v; }],
    documentError: [() => documentError, (v) => { documentError = v; documentLoadFailed = false; }],
    documentLoadFailed: [() => documentLoadFailed, (v) => { documentLoadFailed = Boolean(v); }],
    reviewSlotsMeta: [() => reviewSlotsMeta, (v) => { reviewSlotsMeta = v; }],
    reviewSeats: [() => reviewSeats, (v) => { reviewSeats = v; }],
    t3ReviewSeats: [() => t3ReviewSeats, (v) => { t3ReviewSeats = v; }],
    reviewError: [() => reviewError, (v) => { reviewError = v; }],
    permissionTiers: [() => permissionTiers],
    permissionsError: [() => permissionsError],
    accounts: [() => accounts, (v) => { accounts = v; }],
    clean: [() => cleanAccounts, (v) => { cleanAccounts = v; }],
    cleanProviders: [() => cleanProviders, (v) => { cleanProviders = v; }],
    defaultLabels: [() => defaultLabels, (v) => { defaultLabels = v; }],
    accountsError: [() => accountsError, (v) => { accountsError = v; }],
    providerHealth: [() => providerHealth, (v) => { providerHealth = v; }],
    reviewSaves: [() => reviewSaves, (v) => { reviewSaves = v; }],
    operatedControl: [() => operatedControl, (v) => { operatedControl = v; }],
    limitDoc: [() => limitDoc, (v) => { limitDoc = v; }],
    limitError: [() => limitError],
  });
}
