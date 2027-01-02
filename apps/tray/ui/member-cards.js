"use strict";
{
  const S = AN.settings ||= {};
  const {
    $, L, OFF, PROVIDERS, PROVIDER_NAMES, SCENES, SCENE_IDS, apiGetMembers,
    apiPostMembers, changeSlot, cliBusy, cliEffort, confirmScenes, effortLevels, el,
    getAllModelIds, hasModel, hasPool, isSplit, known, loadCliInstallCommands, loadCliUpdates, markSaved, modelChoice, modelText,
    nativeDefault, outOfPool, renderCliInstallations, renderCliUpdate, renderCliUpdateError,
    renderCliUpdateSummary, renderCliVersion, renderCodexSource, renderMissingClis, renderPermission,
    sameJson, sameModel, savedEffort, sceneEffort, setAccountConcurrency, setDeepSeekRoute, setProviderEnabled, setSplit, settingTip,
    showNotice, shownPool, slot, takeReview, textNode, unlisted, writePool
  } = S;

  let selectedMember = null; // Currently expanded app key, e.g. "codex" or "hermes" (or "cli:<provider>" for legacy helpers).
  const advancedOpen = new Set(); // App keys whose "高级" fold is expanded.
  let pendingCleanFocus = null; // Provider whose isolated-environment section should be focused after render.
  let pendingFocusKey = null; // Control focusKey restored across async busy/disabled round-trips (e.g. switch toggle).
  const togglingProviders = new Map(); // provider -> target enabled state while queued/in-flight.
  const isProviderToggling = (provider) => Boolean(provider && togglingProviders.has(provider));
  const isProviderLocked = (provider) => Boolean(provider && (isProviderToggling(provider) || AN.hosts?.isAppConnecting?.(provider)));
  const hasToggling = () => togglingProviders.size > 0;

  function disableControls(node) {
    if (!node || typeof node !== "object") return;
    const tag = String(node.tagName || node.tag || "").toUpperCase();
    if (tag === "SELECT" || tag === "INPUT" || tag === "BUTTON" || tag === "TEXTAREA") {
      node.disabled = true;
      node.setAttribute?.("disabled", "");
    }
    for (const child of node.children || []) disableControls(child);
  }

  const keyToApp = (key) => (typeof key === "string" && key.startsWith("cli:") ? key.slice(4) : key);
  const appKeyOfHost = (host) => AN.hosts?.appKeyOfHost?.(host) || (() => {
    const id = String(host?.id || "");
    const boss = host?.boss || (id === "claude-desktop" ? "claude" : id.split("@")[0]);
    return boss === "workbuddy" ? "codebuddy" : boss;
  })();

  function openApp(key, { focusClean = false } = {}) {
    const target = keyToApp(key);
    if (target) {
      selectedMember = target;
      if (focusClean) pendingCleanFocus = target;
    }
    if (S.currentTab !== "apps" && typeof S.setTab === "function") {
      S.setTab("apps");
    }
    if (location.hash !== "#apps") location.hash = "apps";
    renderCards();
    const row = typeof document.querySelector === "function"
      ? document.querySelector(`.app-item[data-app="${target}"]`)
      : null;
    row?.scrollIntoView?.({ block: "nearest", behavior: globalThis.ANMotion?.scrollBehavior?.() || "smooth" });
  }

  function openAppByHost(host) {
    if (!host) return;
    openApp(appKeyOfHost(host));
  }

  function openClientEnvironment(provider = null) {
    const cleanProviders = S.cleanProviders || [];
    const target = (provider && cleanProviders.includes(provider))
      ? provider
      : cleanProviders.find((id) => S.detected?.[id]?.installed) || cleanProviders[0] || null;
    openApp(target, { focusClean: Boolean(target) });
  }

  function slotRows(provider, scene, split) {
    const current = slot(scene || "task", provider);
    const key = `${provider}/${scene || "both"}`;
    const native = nativeDefault(provider);
    const all = getAllModelIds(provider);
    const offered = current.allowed ? all.filter((m) => hasModel(provider, current.allowed, m)) : all;
    const isNative = (m) => sameModel(provider, m, native.model);
    const optionText = (m) => {
      const name = modelChoice(provider, m);
      return isNative(m) ? L(`${name}（CLI 当前设置）`, `${name} (CLI current)`) : name;
    };
    const scope = S.taskScopeNote?.();
    const tip = scene === "discussion" ? null : settingTip(L("单独干活只用于没开编排的主管，开会始终按这里设置。可在下方「高级」里分开设置两者的默认模型和档位。", "Solo tasks only serve supervisors without orchestration; meetings always use these settings. Split them under “Advanced” below to use different defaults.") + (scope ? ` ${scope}` : ""));
    const label = el("span", { className: "s-label" }, split ? [SCENES[scene], tip]
      : [L("默认模型", "Default model"), tip]);
    const pick = (change) => changeSlot(provider, scene, change);
    const off = () => (scene ? pick({ enabled: false }) : setProviderEnabled(provider, false));

    if (!current.enabled) {
      return [el("div", { className: "s-row" }, label, el("div", { className: "s-control" },
        el("select", {
          className: "member-model",
          dataset: { focusKey: `${key}/model` },
          "aria-label": L("默认模型", "Default model"),
          onChange: (e) => pick({ enabled: true, model: e.target.value, effort: savedEffort(provider, e.target.value || native.model, "") }),
        }, el("option", { value: OFF, selected: true }, L("不用", "Off")),
        ...(native.model || current.allowed ? [] : [el("option", { value: "" }, L("CLI 自己决定", "Follow CLI"))]),
        ...offered.map((m) => el("option", { value: m }, optionText(m)))), el("span", { className: "member-reset-slot" })))];
    }

    const model = current.model || (current.allowed ? "" : native.model) || "";
    const options = [
      // In split mode each individual scene can still be turned off; in combined mode the row switch controls it.
      ...(split ? [el("option", { value: OFF }, L("不用", "Off"))] : []),
      ...(current.allowed && !model ? [el("option", { value: "", selected: true, disabled: true }, L("选一个默认模型", "Choose default model"))]
        : native.model ? [] : [el("option", { value: "", selected: !model }, L("CLI 自己决定", "Follow CLI"))]),
      ...(model && !hasModel(provider, offered, model) ? [el("option", { value: model, selected: true, disabled: true }, L(`${modelText(provider, model)}（不在可用模型里）`, `${modelText(provider, model)} (not available)`))] : []),
      ...offered.map((m) => el("option", { value: m, selected: sameModel(provider, m, model) }, optionText(m))),
    ];
    const modelLine = el("div", { className: "s-control" },
      el("select", {
        className: "member-model",
        dataset: { focusKey: `${key}/model` },
        "aria-label": L("默认模型", "Default model"),
        onChange: (e) => {
          const value = e.target.value;
          if (value === OFF) return off();
          const id = value || native.model;
          pick({ model: value, effort: savedEffort(provider, id, sceneEffort(scene || "task", provider, id)) });
        },
      }, ...options),
      current.model && hasModel(provider, offered, native.model) && !isNative(current.model)
        ? el("button", {
          type: "button",
          className: "member-reset",
          dataset: { focusKey: `${key}/model-reset` },
          title: L(`改回 CLI 当前设置（${modelText(provider, native.model)}）`, `Reset to CLI current (${modelText(provider, native.model)})`),
          "aria-label": L("改回 CLI 当前设置", "Reset to CLI current"),
          onClick: () => pick({ model: native.model, effort: savedEffort(provider, native.model, sceneEffort(scene || "task", provider, native.model)) }),
        }, "↺")
        : el("span", { className: "member-reset-slot" }));

    return [el("div", { className: "s-row" }, label, modelLine, slotEffortLine({ provider, scene, current, model, key, pick }))];
  }

  const cleanPool = (list) => (list ? [...new Set(list.filter((id) => typeof id === "string" && id.trim()))] : null);

  function poolSummary(provider, all, pool) {
    const visible = (list) => cleanPool(list);
    const count = (list) => (list ? L(`${list.length} 个`, `${list.length}`) : L(`全部 ${all.length} 个`, `All ${all.length}`));
    const scenes = SCENE_IDS.filter((s) => slot(s, provider).enabled);
    const lists = scenes.map((s) => visible(slot(s, provider).allowed));
    if (!hasPool(provider) && lists.length > 1 && !sameJson(lists[0], lists[1])) {
      return scenes.map((s, i) => `${SCENES[s]} ${count(lists[i])}`).join(L("、", ", "));
    }
    if (!pool) return L("全部（含以后新出的）", "All, including future ones");
    const shown = visible(pool);
    if (!shown.length) return L("未选择", "None selected");
    const names = shown.slice(0, 3).map((m) => modelText(provider, m)).join(L("、", ", "));
    return L(`${shown.length} 个：${names}${shown.length > 3 ? " 等" : ""}`, `${shown.length}: ${names}${shown.length > 3 ? ", etc." : ""}`);
  }

  function poolRows(provider) {
    const key = `${provider}/pool`;
    const all = getAllModelIds(provider);
    const pool = shownPool(provider);
    const chosen = cleanPool(pool);
    const extra = chosen ? chosen.filter((id) => !hasModel(provider, all, id)) : [];
    const options = [...all, ...extra];
    const open = S.pickerOpen === key;
    const rows = [el("div", { className: "s-row" },
      el("span", { className: "s-label" }, L("可用模型", "Available models")),
      el("button", {
        type: "button",
        className: "member-list",
        dataset: { focusKey: `${key}/list` },
        title: L("单独干活、开会和工位都从这里选", "Solo tasks, meetings and seats pick from these"),
        "aria-expanded": String(open),
        onClick: () => { S.pickerOpen = open ? null : key; S.renderCards(); },
      }, el("span", {}, poolSummary(provider, all, pool)), el("span", { className: "member-muted" }, open ? "▴" : "▾")))];
    if (open) {
      const toggle = (m, on) => {
        if (!chosen && on) return;
        const list = chosen || all;
        writePool(provider, on ? (hasModel(provider, list, m) ? list : [...list, m]) : list.filter((x) => !sameModel(provider, x, m)));
      };
      const sceneLimited = !hasPool(provider) && SCENE_IDS.some((s) => slot(s, provider).allowed);
      const useAll = () => { if (!chosen && !sceneLimited) return; writePool(provider, null); };
      const useTicked = () => { if (!chosen) writePool(provider, all); };
      const tier = (active, text, onClick, focus, disabled) => el("button", {
        type: "button", className: `segment-btn${active ? " active" : ""}`, role: "radio",
        dataset: { focusKey: `${key}/${focus}` }, "aria-checked": String(active), disabled, onClick,
      }, text);
      const defaults = SCENE_IDS.map((s) => slot(s, provider).model);
      rows.push(el("div", { className: "member-picker" },
        el("div", { className: "member-picker-actions" },
          el("div", { className: "segment-control", role: "radiogroup", "aria-label": L("可用模型", "Available models") },
            tier(!chosen && !sceneLimited, L("全部模型（含以后新出的）", "All models, including future ones"), useAll, "all"),
            tier(Boolean(chosen), L("只用勾选的", "Only the ticked"), useTicked, "ticked", !options.length)),
          chosen ? el("button", { type: "button", dataset: { focusKey: `${key}/none` }, onClick: () => writePool(provider, []) }, L("全不选", "Clear all")) : null,
          el("span", {}, L(`已选 ${chosen ? chosen.length : all.length}`, `Selected ${chosen ? chosen.length : all.length}`)),
          chosen ? el("span", { className: "member-muted" }, L("建议每个 CLI 不超过 10 个模型", "Up to 10 models per CLI recommended")) : null),
        ...options.map((m) => el("label", { className: "member-option" },
          el("input", {
            type: "checkbox",
            dataset: { focusKey: `${key}/allow/${m}` },
            checked: !chosen || hasModel(provider, chosen, m),
            onChange: (e) => toggle(m, e.target.checked),
          }),
          el("span", { className: "member-option-id", title: m }, modelChoice(provider, m)),
          unlisted(provider, m) ? el("span", { className: "badge badge-warning" }, L("CLI 未列出", "Not listed by CLI")) : null,
          hasModel(provider, defaults, m) ? el("span", { className: "badge badge-muted" }, L("默认", "Default")) : null))));
    }
    return rows;
  }

  function poolConflicts(provider) {
    const unlistedPool = (cleanPool(shownPool(provider)) || []).filter((id) => unlisted(provider, id));
    const unlistedNames = unlistedPool.map((id) => modelText(provider, id));
    const pool = unlistedPool.length
      ? [L(`可用模型 ${unlistedNames.join("、")} 不在 CLI 列出的模型里`, `Available models not listed by CLI: ${unlistedNames.join(", ")}`)]
      : [];
    const scenes = SCENE_IDS.map((s) => [SCENES[s], slot(s, provider)])
      .filter(([, current]) => current.enabled && current.model && (outOfPool(provider, current.model) || unlisted(provider, current.model)))
      .map(([name, current]) => L(`${name}的默认模型 ${modelText(provider, current.model)} 不在可用模型里`, `${name} default model ${modelText(provider, current.model)} is not in the available models`));
    const seats = S.seatConflicts().filter(({ seat }) => seat.provider === provider).map(S.seatConflictText);
    return [...pool, ...scenes, ...seats].map((text) => el("p", { className: "member-error" }, text));
  }

  const DEFAULT_CONCURRENCY = 6; // for every CLI, as the service has it (ADR-0127)

  function renderConcurrency(provider) {
    const saved = S.limitDoc?.account_concurrency?.[provider];
    const chosen = String((saved === undefined ? DEFAULT_CONCURRENCY : saved) ?? "");
    const label = L("单账号并发上限", "Per-account concurrency");
    const choices = [["", L("不限", "Unlimited")], ...Array.from({ length: 10 }, (_, i) => i + 1)
      .map((n) => [String(n), n === DEFAULT_CONCURRENCY ? L(`${n}（默认）`, `${n} (default)`) : String(n)])];
    return el("div", { className: "s-row" },
      el("span", { className: "s-label" }, label),
      el("div", { className: "s-control" },
        el("select", {
          className: "member-model",
          "aria-label": label,
          dataset: { focusKey: `${provider}/concurrency` },
          disabled: S.busy || !S.limitDoc || Boolean(S.limitError),
          onChange: (e) => setAccountConcurrency(provider, e.target.value ? Number(e.target.value) : null),
        }, choices.map(([value, text]) => el("option", { value, selected: value === chosen }, text)))));
  }

  function deepSeekRouteRows() {
    const rows = getAllModelIds("deepseek")
      .filter((model) => model.startsWith("deepseek-"))
      .map((model) => {
        const options = S.currentDoc.clis?.deepseek?.models?.[model]?.options || {};
        const route = options.provider === "deepseek-account" && options.stored_credentials === true ? "account"
          : options.provider === "deepseek-official" && !Object.hasOwn(options, "stored_credentials") ? "official"
          : !Object.hasOwn(options, "provider") && !Object.hasOwn(options, "stored_credentials") ? "default" : "custom";
        const label = L(`${modelText("deepseek", model)} 的连接方式`, `Connection for ${modelText("deepseek", model)}`);
        const tip = L("仅指定此模型时生效，适用于任务、会议和工位；场景自定义参数或调用方显式参数优先。账号方式使用 DeepSeek Harness 已登录的账号。", "Applies when this model is selected for tasks, meetings and seats. Scene overrides and explicit call options take precedence. Account uses the signed-in DeepSeek Harness account.");
        return el("div", { className: "s-row" },
          el("span", { className: "s-label" }, label, settingTip(tip)),
          el("select", { className: "member-model", dataset: { focusKey: `deepseek/route/${model}` },
            "aria-label": label, onChange: (e) => setDeepSeekRoute(model, e.target.value) },
            el("option", { value: "default", selected: route === "default" }, L("沿用 CLI 设置", "Follow CLI settings")),
            el("option", { value: "account", selected: route === "account" }, L("登录账号", "Signed-in account")),
            el("option", { value: "official", selected: route === "official" }, L("官方 API Key", "Official API key")),
            route === "custom" ? el("option", { value: "custom", selected: true, disabled: true }, L("自定义参数", "Custom options")) : null));
      });
    if (!rows.length) return [];
    return [...rows, el("p", { className: "member-muted member-note" }, L(
      "在 DeepSeek Harness 登录账号后，为所选模型选择“登录账号”即可使用该账号；“官方 API Key”使用官方 API 方式；“沿用 CLI 设置”不改变路由；仅选中对应模型时生效。",
      "After signing in to DeepSeek Harness, select “Signed-in account” for the chosen model; “Official API key” uses the official API route; “Follow CLI settings” leaves routing unchanged. Applies only when that model is selected."))];
  }

  function codexSourceUnavailable() {
    const selected = S.currentDoc.clis?.codex?.executable_source || "auto";
    if (selected === "auto") return false;
    const installs = S.cliUpdates?.clis?.codex?.installations || [];
    return !installs.some((install) => install.id === selected);
  }

  function providerDirty(provider, currentDoc, saved) {
    if (!sameJson(currentDoc.clis?.[provider] ?? null, saved.clis?.[provider] ?? null)) return true;
    return SCENE_IDS.some((s) => !sameJson(currentDoc.modes?.[s]?.[provider] ?? null, saved.modes?.[s]?.[provider] ?? null));
  }

  function cliErrors(provider, info) {
    const conflicts = poolConflicts(provider);
    const config = (S.configurationErrors?.() || [])
      .filter((e) => e.provider === provider && !/不在可用模型里|Not in the available models/.test(e.message))
      .map((e) => el("p", { className: "member-error" }, e.message));
    const listErr = info.installed && info.error ? [el("p", { className: "member-error" }, L(`读取模型列表失败：${info.error}`, `Failed to load model list: ${info.error}`))] : [];
    const accountsErr = provider === "claude" && S.accountsError ? [el("p", { className: "member-error" }, S.accountsError)] : [];
    const sourceErr = provider === "codex" && codexSourceUnavailable()
      ? [el("p", { className: "member-error" }, L("所选 Codex 运行来源不可用，请在下方「高级」里更换。", "Selected Codex CLI source is unavailable; change it under “Advanced” below."))]
      : [];
    return [...conflicts, ...config, ...listErr, ...accountsErr, ...sourceErr];
  }

  function providerHealthRows(provider) {
    return (AN.providerHealth?.rows?.(S.providerHealth || {}) || []).filter((row) => row.provider === provider);
  }

  // Collect all alerts for one app group so they stay visible outside the Advanced fold (Rule 6).
  function collectAlerts(group) {
    const pills = [];
    const seen = new Set();
    const add = (text, tone) => {
      if (seen.has(text)) return;
      seen.add(text);
      pills.push({ text, tone });
    };
    const hosts = group.hosts || [];
    if (hosts.some((h) => h.status === "needs_attention" || Boolean(h.attention) || (h.last_action && !h.last_action.ok))) {
      add(L("需要处理", "Needs attention"), "bad");
    }
    if (hosts.some((h) => h.fault)) {
      add(L("连接中断", "Connection lost"), "bad");
    }
    if (hosts.some((h) => AN.hosts?.reloadPending?.(h))) {
      add(L("待重开", "Restart pending"), "warn");
    }
    if (hosts.some((h) => h.launcher?.stale)) {
      add(L("启动器过期", "Launcher outdated"), "warn");
    }
    for (const host of hosts) {
      for (const issue of AN.hosts?.hostSkillIssues?.(host) || []) {
        add(issue.pill, "warn");
      }
    }
    if (group.provider) {
      const rows = providerHealthRows(group.provider);
      const health = rows.filter((r) => r.item?.code !== "frozen");
      if (rows.length > health.length) add(L("已冻结", "Frozen"), "warn");
      if (health.some((r) => r.item?.code === "auth")) {
        add(L("登录失效", "Sign-in expired"), "warn");
      } else if (health.length) {
        add(L("冷却中", "Cooldown"), "warn");
      }
      if (S.hasCliUpdate?.(group.provider)) {
        add(L("有更新", "Update available"), "warn");
      }
      if (poolConflicts(group.provider).length) {
        add(L("模型冲突", "Model conflict"), "bad");
      } else if (cliErrors(group.provider, group.info).length || Boolean(S.cliUpdateErrors?.[group.provider])) {
        add(L("有错误", "Error"), "bad");
      }
    }
    return pills;
  }

  // Build unified App Groups from /app/hosts and /settings/members.
  function buildAppGroups() {
    const hostsList = AN.hosts?.data?.hosts || [];
    const byApp = new Map();
    for (const host of hostsList) {
      const key = appKeyOfHost(host);
      if (!byApp.has(key)) byApp.set(key, []);
      byApp.get(key).push(host);
    }

    const saved = confirmScenes(JSON.parse(S.savedSnapshot || JSON.stringify(S.currentDoc)));
    const accounts = S.accounts || [];
    const groups = [];
    const missing = [];
    const handled = new Set();

    for (const provider of PROVIDERS) {
      const info = S.detected[provider] || { installed: false, source: "none", path: null, error: null, models: [], efforts: [] };
      const hosts = byApp.get(provider) || [];
      const enabled = SCENE_IDS.some((s) => slot(s, provider).enabled);
      const listed = known(provider, saved);
      const stashed = Boolean(S.disabledMembers?.[provider]);
      const clean = (S.clean || []).some((account) => account.provider === provider);
      if (!info.installed && !listed && !stashed && !hosts.length && !(provider === "claude" && accounts.length) && !clean) {
        missing.push(provider);
        continue;
      }
      handled.add(provider);
      const hostDisplay = (h) => (AN.hostLabel ? AN.hostLabel(h) : h?.label || "");
      const onlyWorkbuddy = provider === "codebuddy" && !info.installed && hosts.length > 0 && hosts.every((h) => h.id === "workbuddy");
      const name = onlyWorkbuddy ? hostDisplay(hosts[0]) : (PROVIDER_NAMES[provider] || hostDisplay(hosts[0]) || provider);
      const mark = onlyWorkbuddy ? (hosts[0].mark || "workbuddy") : provider;
      const connectedCount = hosts.filter((h) => h.status === "connected").length;
      const availableHosts = hosts.filter((h) => h.status === "available");
      groups.push({
        key: provider,
        provider,
        executable: true,
        hosts,
        mark,
        name,
        info,
        enabled,
        connectedCount,
        availableHosts,
        onlyOrphan: hosts.length > 0 && hosts.every((h) => h.status === "orphaned") && !info.installed && !enabled,
      });
    }

    // Non-executable host-only apps (e.g. Hermes).
    for (const [key, hosts] of byApp.entries()) {
      if (handled.has(key)) continue;
      const connectedCount = hosts.filter((h) => h.status === "connected").length;
      const availableHosts = hosts.filter((h) => h.status === "available");
      groups.push({
        key,
        provider: null,
        executable: false,
        hosts,
        mark: hosts[0]?.mark || key,
        name: (AN.hostLabel ? AN.hostLabel(hosts[0]) : hosts[0]?.label) || key,
        info: { installed: true, models: [], efforts: [] },
        enabled: false,
        connectedCount,
        availableHosts,
        onlyOrphan: hosts.every((h) => h.status === "orphaned"),
      });
    }

    // Sort: active (connected or enabled) first, then available/unconnected, then orphaned-only.
    const rank = (g) => (g.connectedCount > 0 || g.enabled ? 0 : g.onlyOrphan ? 2 : 1);
    groups.sort((a, b) => rank(a) - rank(b));
    return { groups, missing };
  }

  // Whether this app row displays the "Can run tasks" switch (Rule 1 & 2, #10):
  // shown for connected apps, legacy already-enabled apps, legacy unconnected apps with stashed
  // settings (so turning OFF still lets the user turn ON again), or standalone tests without hosts.js.
  const hasSwitch = (group) => group.executable && (
    group.connectedCount > 0
    || group.enabled
    || Boolean(S.disabledMembers?.[group.provider])
    || !AN.hosts
  );

  function subtitleText(group, alerts = []) {
    const alertTexts = new Set(alerts.map((a) => a.text));
    const parts = [];
    const hosts = group.hosts;
    if (hosts.length > 1) {
      if (group.connectedCount === hosts.length) parts.push(AN.plural ? AN.plural(hosts.length, "已接入 · {count} 个入口", "Connected · {count} entry", "Connected · {count} entries") : L(`已接入 · ${hosts.length} 个入口`, hosts.length === 1 ? "Connected · 1 entry" : `Connected · ${hosts.length} entries`));
      else if (group.connectedCount > 0) parts.push(L(`已接入 ${group.connectedCount}/${hosts.length}`, `Connected ${group.connectedCount}/${hosts.length}`));
      else parts.push(AN.plural ? AN.plural(hosts.length, "未接入 · {count} 个入口", "Not connected · {count} entry", "Not connected · {count} entries") : L(`未接入 · ${hosts.length} 个入口`, hosts.length === 1 ? "Not connected · 1 entry" : `Not connected · ${hosts.length} entries`));
    } else if (hosts.length === 1) {
      const h = hosts[0];
      if (h.status === "connected") parts.push(L("已接入", "Connected"));
      else if (h.status === "available") parts.push(L("未接入", "Not connected"));
      else if (h.status === "needs_attention") parts.push(L("需要处理", "Needs attention"));
      else if (h.status === "orphaned") parts.push(L("已卸载但仍有条目", "Uninstalled (entry remains)"));
    } else if (group.provider) {
      if (!group.info.installed) parts.push(L("CLI 未安装", "CLI not installed"));
      else if (AN.hosts && !AN.hosts.data) parts.push(L("正在读取接入状态…", "Checking connection…"));
      else parts.push(L("未接入", "Not connected"));
    }

    if (group.provider === "claude" && group.info.installed) {
      const auth = S.claudeDefaultListStatus?.(group.info);
      if (auth?.text) parts.push(auth.text);
    }
    if (group.executable && group.connectedCount > 0 && !group.enabled) {
      parts.push(L("执行已关", "Execution off"));
    }
    return parts.filter((text) => text && !alertTexts.has(text)).join(" · ");
  }

  function renderProviderCooldownAlerts(provider) {
    const rows = providerHealthRows(provider);
    if (!rows.length) return [];
    const labels = Object.fromEntries([...(S.accounts || []), ...(S.clean || [])].map((account) => [account.id, account.label]));
    return rows.map((row) => el("div", { className: "hc-note info hc-reload" },
      el("div", { className: "hc-reload-head" },
        el("div", {},
          el("strong", {}, AN.providerHealth.reason(row.item, L)),
          el("p", {}, [AN.providerHealth.name(row, labels), row.model || row.quotaGroup, AN.providerHealth.recovery(row.item, L)].filter(Boolean).join(" · "))),
        el("button", {
          type: "button",
          onClick: async () => {
            try {
              const res = await fetch("/app/provider-health/clear", {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-AgentNave-Action": "1" },
                body: JSON.stringify(AN.providerHealth.clearBody(row)),
              });
              const data = await res.json();
              if (!res.ok || data.error) throw new Error(data.error || res.status);
              await apiGetMembers();
              renderCards();
            } catch (error) {
              showNotice(L(`解除失败：${error.message}`, `Could not clear cooldown: ${error.message}`), true);
            }
          },
        }, L("立即恢复", "Resume now")))));
  }

  function renderAppDetail(group) {
    const { key, provider, executable, hosts, info, enabled } = group;
    const isAdvOpen = advancedOpen.has(key);
    const multiHosts = hosts.length > 1;
    const alertNodes = [
      ...hosts.flatMap((host) => AN.hosts?.renderHostAlerts?.(host, multiHosts) || []),
      ...(provider ? renderProviderCooldownAlerts(provider) : []),
      ...(provider ? cliErrors(provider, info) : []),
    ].filter(Boolean);

    // CLI update row outside Advanced so updates are never hidden (Rule 6).
    const cliUpdateNode = provider && (S.hasCliUpdate?.(provider) || S.isCliUpdating?.(provider) || S.cliUpdateErrors?.[provider])
      ? el("div", { className: "s-row is-compact" },
        el("span", { className: "s-label" }, L("版本更新", "CLI update"), renderCliVersion(provider, info)),
        el("div", { className: "s-control" },
          renderCliUpdate(provider) || (S.cliUpdates?.clis?.[provider]?.installations || []).filter((i) => i.id === "standalone").map((i) => renderCliInstallations(provider)),
          S.cliUpdateErrors?.[provider] ? renderCliUpdateError(provider) : null))
      : null;

    // Connection rows: single available host gets a clean Connect row; multiple host entries each get their own row.
    const connectionNodes = [];
    if (hosts.length === 1 && hosts[0].status === "available") {
      const host = hosts[0];
      connectionNodes.push(el("div", { className: "s-row host-row", dataset: { host: host.id } },
        el("span", { className: "s-label" },
          L("作为主管接入", "Connect as supervisor"),
          !host.tested ? el("span", { className: "badge badge-muted", title: L("还没有经过真实接入验证：写入逻辑按官方文档实现，遇到问题请反馈。", "Not verified with a live connection yet: implemented per official docs; please report any issues.") }, L("未实测", "Untested")) : null),
        el("div", { className: "s-control" }, ...(AN.hosts?.renderHostConnectButton?.(host) || []))));
    } else if (multiHosts) {
      connectionNodes.push(el("div", { className: "app-connections" },
        el("div", { className: "app-sub-title" }, L("接入入口", "Connections")),
        ...hosts.map((host) => {
          const state = AN.hosts?.hostState?.(host) || { text: host.status, tone: "muted" };
          const readers = AN.hosts?.readersText?.(host) || "";
          const actions = AN.hosts?.renderHostConnectButton?.(host, { primary: host.status !== "available" }) || [];
          const label = AN.hostLabel ? AN.hostLabel(host) : host.label;
          return el("div", { className: "s-row is-compact app-conn-row", dataset: { host: host.id } },
            el("span", { className: "s-label" },
              el("span", { className: "app-conn-name", title: label }, label),
              readers ? el("span", { className: "badge badge-muted" }, readers) : null,
              !host.tested && host.status === "available" ? el("span", { className: "badge badge-muted" }, L("未实测", "Untested")) : null),
            el("div", { className: "s-control app-conn-ctrl" },
              el("span", { className: `hc-status tone-${state.tone}${state.busy ? " is-busy" : ""}` },
                el("i", { className: "dot", "aria-hidden": "true" }),
                state.text),
              ...actions));
        })));
    }

    // Common items (Rule 6): Accounts & Isolated Environments, Default Model & Effort, Permissions, Per-account concurrency.
    const split = executable && enabled && isSplit(provider);
    const commonNodes = [];
    if (executable) {
      if (provider === "claude") {
        const top = S.renderClaudeTopStatus?.(info);
        if (top) commonNodes.push(top);
        const acc = S.renderClaudeAccountsSection?.();
        if (acc) commonNodes.push(acc);
      }
      const cleanSec = S.renderCleanAccountsSection?.(provider);
      if (cleanSec) commonNodes.push(cleanSec);
      if (enabled) {
        const slotList = split ? SCENE_IDS.flatMap((s) => slotRows(provider, s, true)) : slotRows(provider, null, false);
        commonNodes.push(...slotList);
        const perm = renderPermission(provider);
        if (perm) commonNodes.push(perm);
        commonNodes.push(renderConcurrency(provider));
      } else if (group.connectedCount > 0 && info.installed) {
        commonNodes.push(el("div", { className: "s-row is-compact" },
          el("span", { className: "s-muted" }, L("已关闭执行任务；打开上方开关可恢复原有模型和档位设置。", "Task execution is off; switch on above to restore saved model and effort settings."))));
      } else if (!info.installed && group.connectedCount > 0) {
        commonNodes.push(el("div", { className: "s-row is-compact" },
          el("span", { className: "s-muted" }, L("未检测到对应的本机 CLI，暂不能执行任务。", "Local CLI not detected; cannot run tasks yet."))));
      }
    }

    // Advanced disclosure (Rule 6): Available models, Split scenes, Same-CLI tasks,
    // Codex source, DeepSeek route, Host connection details, Disconnect.
    const advNodes = [];
    if (isAdvOpen) {
      if (executable && enabled) {
        advNodes.push(...poolRows(provider));
        advNodes.push(el("div", { className: "s-row" },
          el("span", { className: "s-label" }, L("场景设置", "Scenes")),
          el("div", { className: "s-control" },
            el("div", { className: "segment-control", role: "radiogroup", "aria-label": L(`${group.name} 的两个场景`, `Two scenes for ${group.name}`) },
              [[false, L("一起设置", "Together")], [true, L("分开设置", "Separate")]].map(([value, text]) => el("button", {
                type: "button",
                role: "radio",
                className: `segment-btn${value === split ? " active" : ""}`,
                "aria-checked": String(value === split),
                dataset: { focusKey: `${provider}/split/${value}` },
                onClick: () => value !== split && setSplit(provider, value),
              }, text))))));
      }
      if (provider === "codex") {
        const installs = renderCliInstallations("codex");
        if (installs) advNodes.push(installs);
        advNodes.push(renderCodexSource());
      }
      if (provider === "deepseek" && enabled) {
        advNodes.push(...deepSeekRouteRows());
      }
      const cliEntries = [];
      const seenBossKeys = new Set();
      for (const host of hosts) {
        const probe = AN.hosts?.renderHostCliRow?.(host);
        if (probe && !seenBossKeys.has(probe.bossKey)) {
          seenBossKeys.add(probe.bossKey);
          cliEntries.push({ host, probe });
        }
      }
      for (const { host, probe } of cliEntries) {
        if (cliEntries.length > 1) {
          const labeled = AN.hosts?.renderHostCliRow?.(host, { entryLabel: AN.hostLabel ? AN.hostLabel(host) : host.label });
          if (labeled) advNodes.push(labeled.node);
        } else {
          advNodes.push(probe.node);
        }
      }
      for (const host of hosts) {
        const entry = AN.hosts?.renderHostAdvancedEntry?.(host);
        if (entry) advNodes.push(entry);
      }
    }

    const advToggle = el("button", {
      type: "button",
      className: "app-adv-toggle",
      "aria-expanded": String(isAdvOpen),
      dataset: { focusKey: `${key}/adv` },
      onClick: () => {
        if (isAdvOpen) advancedOpen.delete(key);
        else advancedOpen.add(key);
        renderCards();
      },
    }, el("span", { className: "cli-chevron", "aria-hidden": "true" }), L("高级", "Advanced"));

    const detail = el("div", {
      className: `app-detail detail-panel${executable && !enabled ? " off" : ""}`,
      dataset: provider ? { provider } : { app: key },
    },
    alertNodes.length ? el("div", { className: "app-alerts" }, ...alertNodes) : null,
    el("div", { className: "detail-rows" },
      cliUpdateNode,
      ...connectionNodes,
      ...commonNodes),
    el("div", { className: "app-adv-wrap" },
      advToggle,
      isAdvOpen ? el("div", { className: "app-adv-body detail-rows" }, ...advNodes) : null));

    detail.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        AN.hosts?.handleEscape?.(hosts.map((h) => h.id));
      }
    });
    if (isProviderLocked(provider)) disableControls(detail);
    return detail;
  }

  function renderAppItem(group, isOpen) {
    const { key, provider, executable, hosts, mark, name, info, enabled, connectedCount, availableHosts } = group;
    const version = provider ? (S.cliListVersion?.(provider, info) || "") : "";
    const alerts = collectAlerts(group);
    const untestedOnly = connectedCount === 0 && availableHosts.length > 0 && availableHosts.every((h) => !h.tested);
    const toggleOpen = () => {
      if (isOpen) {
        selectedMember = null;
      } else {
        selectedMember = key;
        S.clearAccountPending?.();
      }
      AN.hosts?.clearTransientConfirm?.();
      renderCards();
    };

    const showSwitch = hasSwitch(group);
    const toggling = isProviderToggling(provider);
    const locked = isProviderLocked(provider);
    const connectHost = connectedCount === 0 && availableHosts.length >= 1
      ? (availableHosts.length === 1 ? availableHosts[0] : (availableHosts.find((h) => h.tested) || availableHosts[0]))
      : null;
    const quickConnect = connectHost
      ? el("button", {
        type: "button",
        className: `app-quick-connect${!showSwitch && executable ? " primary" : ""}`,
        disabled: Boolean(AN.hosts?.isBusy?.(connectHost.id)) || Boolean(AN.hosts?.isBatch?.()) || Boolean(AN.hosts?.isInstallBusy?.()) || toggling,
        dataset: { focusKey: `${key}/quick-connect`, host: connectHost.id, act: "connect" },
        onClick: () => AN.hosts.connect(connectHost),
      }, AN.hosts?.isBusy?.(connectHost.id) ? L("接入中…", "Connecting…") : L("接入", "Connect"))
      : null;

    const shownEnabled = toggling ? togglingProviders.get(provider) : enabled;
    const rightControl = showSwitch
      ? el("input", {
        type: "checkbox",
        className: "switch-input app-exec-switch",
        "aria-label": L(`${name} 可执行任务`, `${name} can run tasks`),
        dataset: { focusKey: `${provider}/membership`, provider },
        checked: shownEnabled,
        disabled: S.busy || locked || Boolean(S.documentError) || !S.savedSnapshot,
        onChange: (e) => toggleProvider(provider, e.target.checked),
      })
      : !executable
        ? el("span", { className: "app-chat-only" }, L("仅聊天", "Chat only"))
        : null;

    const isDirty = provider
      ? (providerDirty(provider, confirmScenes(structuredClone(S.currentDoc)), confirmScenes(JSON.parse(S.savedSnapshot || JSON.stringify(S.currentDoc))))
        || (provider === "claude" && Boolean(S.accountHasDirty?.())))
      : false;
    const hasBadPill = alerts.some((a) => a.tone === "bad");
    const hasUnlabeledError = !hasBadPill && provider === "claude" && Boolean(S.accountHasError?.());
    const focusSelect = provider ? `select/cli:${provider}` : `select/${key}`;
    const sub = subtitleText(group, alerts);
    return el("div", {
      className: `app-item${isOpen ? " is-open" : ""}${executable && !enabled && connectedCount === 0 ? " is-muted" : ""}`,
      "aria-busy": locked ? "true" : null,
      dataset: { app: key, ...(provider ? { provider, memberKey: `cli:${provider}` } : {}) },
    },
    el("div", { className: "app-row" },
      el("button", {
        type: "button",
        className: "app-row-pick",
        "aria-expanded": String(isOpen),
        dataset: { focusKey: focusSelect, ...(provider ? { memberKey: `cli:${provider}`, provider } : { app: key }) },
        onClick: toggleOpen,
      },
      el("span", { className: "cli-icon app-row-icon", "aria-hidden": "true" }, AN.hostTile(mark, name)),
      el("span", { className: "app-row-main" },
        el("span", { className: "app-row-top" },
          el("span", { className: "app-row-name", title: name }, name),
          version ? el("span", { className: "cli-version" }, version) : null,
          hasUnlabeledError ? el("span", { className: "member-item-flag is-error", title: L("有配置错误", "Configuration error"), "aria-label": L("有配置错误", "Configuration error") }, "!") : null,
          isDirty ? el("span", { className: "member-item-flag is-dirty", title: L("有未保存的修改", "Unsaved changes"), "aria-label": L("有未保存的修改", "Unsaved changes") }) : null,
          untestedOnly ? el("span", { className: "badge badge-muted" }, L("未实测", "Untested")) : null,
          ...alerts.map((a) => el("span", { className: `badge badge-${a.tone === "bad" ? "bad is-error" : "warning"}` }, a.text))),
        sub ? el("span", { className: "app-row-sub" }, sub) : null)),
      el("div", { className: "app-row-actions" },
        quickConnect,
        rightControl,
        el("button", {
          type: "button",
          className: "app-row-chev",
          "aria-expanded": String(isOpen),
          "aria-label": isOpen ? L(`收起 ${name}`, `Collapse ${name}`) : L(`展开 ${name}`, `Expand ${name}`),
          onClick: toggleOpen,
        }, el("span", { className: "cli-chevron", "aria-hidden": "true" })))),
    isOpen ? renderAppDetail(group) : null);
  }

  function refreshClaudeFlags() {
    if (typeof document.querySelector !== "function") return;
    const item = document.querySelector('.app-item[data-app="claude"]');
    const top = item?.querySelector?.(".app-row-top");
    if (!top) return;
    const saved = confirmScenes(JSON.parse(S.savedSnapshot || JSON.stringify(S.currentDoc)));
    const isDirty = providerDirty("claude", confirmScenes(structuredClone(S.currentDoc)), saved)
      || Boolean(S.accountHasDirty?.());
    const hasBadPill = Boolean(top.querySelector?.(".badge-bad"));
    const hasErr = !hasBadPill && Boolean(S.accountHasError?.());
    const syncFlag = (cls, present, attrs, text) => {
      const existing = top.querySelector?.(`.member-item-flag.${cls}`);
      if (present && !existing) {
        const flag = el("span", { className: `member-item-flag ${cls}`, ...attrs }, text);
        top.appendChild(flag);
      } else if (!present && existing) {
        if (typeof existing.remove === "function") existing.remove();
        else if (Array.isArray(top.children)) {
          const idx = top.children.indexOf(existing);
          if (idx >= 0) top.children.splice(idx, 1);
        }
      }
    };
    syncFlag("is-error", hasErr, { title: L("有配置错误", "Configuration error"), "aria-label": L("有配置错误", "Configuration error") }, "!");
    syncFlag("is-dirty", isDirty, { title: L("有未保存的修改", "Unsaved changes"), "aria-label": L("有未保存的修改", "Unsaved changes") }, null);
  }

  function renderCards() {
    if (S.deferIfPressed?.("cards", renderCards)) return;
    const container = $("cli-cards");
    if (!container) return;
    const active = S.operatedControl?.isConnected ? S.operatedControl : document.activeElement;
    const focusKey = active?.dataset?.focusKey;
    const anchorTop = focusKey && typeof active.getBoundingClientRect === "function" ? active.getBoundingClientRect().top : null;
    const selectionRange = typeof active?.selectionStart === "number"
      ? [active.selectionStart, active.selectionEnd] : null;
    const cards = document.createDocumentFragment();
    $("cli-update-info")?.replaceChildren(renderCliUpdateSummary());

    const { groups, missing } = buildAppGroups();
    const currentKey = keyToApp(selectedMember);
    if (currentKey && !groups.some((g) => g.key === currentKey)) {
      selectedMember = null;
    }
    const openKey = keyToApp(selectedMember);

    if (groups.length) {
      const anySwitch = groups.some(hasSwitch);
      const card = el("div", { className: "s-card apps-card" },
        anySwitch ? el("div", { className: "apps-cap" },
          el("span", { className: "apps-cap-label" }, L("可执行任务", "Can run tasks"))) : null,
        ...groups.map((g) => renderAppItem(g, g.key === openKey)));
      cards.appendChild(card);
    } else {
      cards.appendChild(el("div", { className: "cards-empty" },
        el("strong", {}, L("没有检测到支持的应用", "No supported apps detected")),
        L("安装下方任意应用后点「刷新」。", "Install any supported app below and click “Refresh”.")));
    }

    // When hosts.js is absent (standalone unit tests), fall back to renderMissingClis inside cli-cards.
    if (AN.hosts) {
      if (AN.hosts.data) AN.hosts.renderOthers(missing);
    } else if (missing.length) {
      cards.appendChild(renderMissingClis(missing));
    }

    container.replaceChildren(cards);
    S.updateControls();
    const effectiveFocusKey = focusKey || pendingFocusKey;
    pendingFocusKey = null;
    if (pendingCleanFocus) {
      const target = pendingCleanFocus;
      pendingCleanFocus = null;
      if (openKey === target) {
        const cleanRow = container.querySelector?.('[data-kind="clean"]');
        cleanRow?.scrollIntoView?.({ block: "nearest" });
        cleanRow?.querySelector?.(".accounts-add-btn, .account-item-toggle")?.focus?.({ preventScroll: true });
      }
    } else if (effectiveFocusKey && typeof container.querySelectorAll === "function") {
      const controls = [...container.querySelectorAll("[data-focus-key]")];
      const replacement = controls.find((control) => control.dataset.focusKey === effectiveFocusKey);
      if (replacement && !replacement.disabled) {
        replacement.focus({ preventScroll: true });
        if (selectionRange && typeof replacement.setSelectionRange === "function") {
          try { replacement.setSelectionRange(selectionRange[0], selectionRange[1]); } catch (_) {}
        }
        if (anchorTop != null && typeof replacement.getBoundingClientRect === "function") {
          window.scrollBy?.(0, replacement.getBoundingClientRect().top - anchorTop);
        }
      }
    }
    S.renderReviewSeats?.();
    if (S.orchestration) S.renderOrchestration?.();
    window.AgentNaveMemoryDream?.render?.();
  }

  let memberSaving = false;
  let activeSavePromise = null;
  let saveQueued = false;

  const enqueueOp = (fn) => (typeof S.enqueueMemberOp === "function" ? S.enqueueMemberOp(fn) : fn());

  function providerHasDraft(provider) {
    const saved = confirmScenes(JSON.parse(S.savedSnapshot || JSON.stringify(S.currentDoc)));
    if (providerDirty(provider, confirmScenes(structuredClone(S.currentDoc)), saved)) return true;
    return (S.configurationErrors?.() || []).some((e) => e.provider === provider);
  }

  async function flushWholeDocOnce({ deferNotice = false } = {}) {
    if (!S.savedSnapshot || S.documentError) return { saved: false, sourceChanged: false, dropped: [] };
    const invalid = S.memberValidationError();
    if (invalid) {
      showNotice(invalid, true);
      S.updateControls();
      return { saved: false, sourceChanged: false, dropped: [] };
    }
    const baseDoc = confirmScenes(JSON.parse(S.savedSnapshot));
    const savingDoc = confirmScenes(structuredClone(S.currentDoc));
    const saving = JSON.stringify(savingDoc);
    if (saving === S.savedSnapshot) {
      S.markSaved(S.savedSnapshot);
      S.updateControls();
      return { saved: true, sourceChanged: false, dropped: [] };
    }
    const versionAtStart = S.docVersion;
    const sourceChanged = S.currentDoc.clis?.codex?.executable_source !== baseDoc.clis?.codex?.executable_source;
    S.busy = true;
    S.updateControls();
    try {
      const resp = await apiPostMembers(savingDoc, baseDoc);
      S.busy = false;
      const dropped = Array.isArray(resp?.dropped_providers) ? resp.dropped_providers : [];
      S.applyServerMembers(resp?.document || savingDoc, resp?.disabled_members, {
        baseDoc: savingDoc,
        docVersionAtStart: versionAtStart,
      });
      if (!saveQueued && !deferNotice) {
        S.renderCards();
        const droppedMsg = S.formatDroppedNotice?.(dropped);
        showNotice(droppedMsg || L("设置已保存", "Settings saved"));
      }
      return { saved: true, sourceChanged, dropped };
    } catch (err) {
      S.busy = false;
      // 400 validation conflicts keep the draft so the user can fix it; 500/network errors
      // revert to savedSnapshot when no newer edit arrived (auto-save has no retry/discard bar).
      if (err.status !== 400 && !saveQueued && S.docVersion === versionAtStart && S.savedSnapshot) {
        S.currentDoc = JSON.parse(S.savedSnapshot);
        S.markSaved(S.savedSnapshot);
        S.renderCards();
      } else {
        S.refreshDirty();
        S.renderCards();
      }
      showNotice(err.message, true);
      return { saved: false, sourceChanged: false, dropped: [] };
    } finally {
      S.busy = false;
      S.updateControls();
    }
  }

  function toggleProvider(provider, enabled) {
    if (isProviderLocked(provider)) return Promise.resolve();
    const switchFocusKey = `${provider}/membership`;
    const hadFocus = document.activeElement?.dataset?.focusKey === switchFocusKey
      || S.operatedControl?.dataset?.focusKey === switchFocusKey;
    const restoreSwitchFocus = () => {
      if (!hadFocus) return;
      const active = document.activeElement;
      if (!active || active === document.body || active.dataset?.focusKey === switchFocusKey) {
        pendingFocusKey = switchFocusKey;
      }
    };
    // Lock and hold the user's chosen toggle state synchronously before queuing so back-to-back
    // toggles on multiple apps never snap back or leave connect buttons unlocked while queued.
    togglingProviders.set(provider, Boolean(enabled));
    S.renderCards();
    return enqueueOp(async () => {
      try {
        if (!S.savedSnapshot || S.documentError) {
          togglingProviders.delete(provider);
          restoreSwitchFocus();
          S.renderCards();
          return;
        }
        if (S.dirty && !S.memberValidationError()) {
          const { sourceChanged } = await flushWholeDocOnce();
          if (sourceChanged) void refreshDetection(true);
        }
        // Refuse toggling a provider whose own draft cannot be saved yet, rather than overwriting
        // its unsaved edits with stale disk scenes. Unrelated providers remain toggleable.
        if (S.dirty && providerHasDraft(provider)) {
          togglingProviders.delete(provider);
          restoreSwitchFocus();
          S.renderCards();
          showNotice(L(
            `${PROVIDER_NAMES[provider] || provider} 有未保存的修改，请先补完并保存后再切换开关`,
            `${PROVIDER_NAMES[provider] || provider} has unsaved changes; finish and save them before toggling`,
          ), true);
          return;
        }
        const versionAtStart = S.docVersion;
        const data = await S.apiPostMemberToggle(provider, enabled);
        togglingProviders.delete(provider);
        S.applyServerMembers(data.document, data.disabled_members, { docVersionAtStart: versionAtStart });
        restoreSwitchFocus();
        S.renderCards();
        showNotice(L("设置已保存", "Settings saved"));
      } catch (err) {
        togglingProviders.delete(provider);
        restoreSwitchFocus();
        S.renderCards();
        showNotice(err.message, true);
      } finally {
        if (togglingProviders.has(provider)) {
          togglingProviders.delete(provider);
          S.updateControls();
        }
      }
    });
  }

  function saveMembers() {
    if (memberSaving) {
      saveQueued = true;
      return activeSavePromise;
    }
    // When nothing is in flight and the draft cannot be saved yet, report immediately without
    // occupying the serial queue so a synchronous follow-up fix can start saving right away.
    if (!S.isMemberOpBusy?.()) {
      if (!S.savedSnapshot || S.documentError) return Promise.resolve();
      const invalid = S.memberValidationError();
      if (invalid) {
        showNotice(invalid, true);
        S.updateControls();
        return Promise.resolve();
      }
    }
    memberSaving = true;
    activeSavePromise = enqueueOp(async () => {
      let anySourceChanged = false;
      let lastSaved = false;
      const allDropped = [];
      try {
        do {
          saveQueued = false;
          const { saved, sourceChanged, dropped } = await flushWholeDocOnce({ deferNotice: true });
          lastSaved = saved;
          anySourceChanged ||= sourceChanged;
          for (const p of dropped || []) {
            if (!allDropped.includes(p)) allDropped.push(p);
          }
        } while (saveQueued);
        if (lastSaved) {
          S.renderCards();
          const droppedMsg = S.formatDroppedNotice?.(allDropped);
          showNotice(droppedMsg || L("设置已保存", "Settings saved"));
        }
      } finally {
        memberSaving = false;
        activeSavePromise = null;
        if (anySourceChanged) void refreshDetection(true);
      }
    });
    return activeSavePromise;
  }

  function renderErrorBanner() {
    const errBanner = $("error-banner");
    const errTitle = $("error-title");
    const errDesc = $("error-desc");
    if (!errBanner) return;
    if (S.documentError) {
      errBanner.hidden = false;
      if (errTitle) {
        errTitle.textContent = S.documentLoadFailed
          ? L("暂时无法读取客户端配置", "Could not load client settings")
          : L("客户端配置（members.json）有错误，暂时不能保存", "Client config (members.json) has errors and cannot be saved");
      }
      if (errDesc) {
        if (S.documentLoadFailed) {
          errDesc.textContent = L(`${S.documentError}。请稍后重试或重新打开设置。`, `${S.documentError}. Try again later or reopen Settings.`);
        } else {
          const hasHint = /修复|删除|fix or delete/i.test(S.documentError);
          errDesc.textContent = hasHint
            ? S.documentError
            : L(
                `${S.documentError}。请修复数据目录里的 members.json（删除会恢复默认、丢失原有设置）后重新打开设置。`,
                `${S.documentError}. Fix members.json in the data folder (deleting it resets to defaults and removes saved settings), then reopen Settings.`,
              );
        }
      }
    } else {
      errBanner.hidden = true;
    }
  }

  async function refreshDetection(quiet = false) {
    if (S.busy || S.probing || cliBusy()) return;
    S.probing = true;
    S.probedAt = Date.now();
    const before = S.savedSnapshot;
    const seatsBefore = S.reviewSaves;
    S.updateControls();
    if (!quiet) showNotice(L("正在刷新应用与模型列表…", "Refreshing apps and models…"));
    try {
      const data = await apiGetMembers(true);
      const changed = JSON.stringify(data.detected || {}) !== JSON.stringify(S.detected);
      S.detected = data.detected || {};
      const tiersBefore = JSON.stringify([S.permissionTiers, S.permissionsError]);
      if (!S.busy && S.reviewSaves === seatsBefore) takeReview(data);
      const tiersChanged = JSON.stringify([S.permissionTiers, S.permissionsError]) !== tiersBefore;
      const fileDoc = data.document || { version: 1, clis: {}, modes: {} };
      const fresh = !S.dirty && !S.busy && !hasToggling() && S.savedSnapshot === before;
      const reloaded = !data.error && fresh && JSON.stringify(fileDoc) !== S.savedSnapshot;
      if (data.error) {
        S.documentError = data.error;
        S.documentLoadFailed = false;
        S.renderErrorBanner();
      } else {
        if (S.documentError) {
          S.documentError = null;
          S.documentLoadFailed = false;
          S.renderErrorBanner();
        }
        if (fresh) {
          S.applyServerMembers(fileDoc, data.disabled_members);
          S.renderErrorBanner();
        }
      }
      window.AgentNaveBotsSettings?.refreshSeat();
      if (!quiet) showNotice(L("检测结果已刷新", "Detection refreshed"));
      else if (changed && S.currentTab === "apps") showNotice(L("检测到应用或模型列表有变化，已自动刷新", "Detected changes in apps or models; refreshed automatically"));
      if (!quiet || changed || reloaded || tiersChanged) S.renderCards();
      void loadCliUpdates();
    } catch (err) {
      if (!quiet) showNotice(L(`刷新失败: ${err.message}`, `Refresh failed: ${err.message}`), true);
    } finally {
      S.probing = false;
      S.updateControls();
    }
  }

  // Single "Refresh" button runs both host detection and CLI model detection together (Rule 7).
  async function refreshAllApps() {
    await Promise.allSettled([
      AN.hosts?.refreshAll?.(),
      refreshDetection(false),
    ]);
  }

  function probeWhenStale() {
    if (!cliBusy() && document.visibilityState === "visible" && Date.now() - S.probedAt > 30_000) refreshDetection(true);
  }

  async function loadMembers() {
    if (S.currentTab === "apps") showNotice(L("正在读取应用与模型配置…", "Loading apps and model settings…"));
    try {
      await loadCliInstallCommands();
      const data = await apiGetMembers(false);
      S.detected = data.detected || {};
      S.currentDoc = data.document || { version: 1, clis: {}, modes: {} };
      S.disabledMembers = data.disabled_members && typeof data.disabled_members === "object"
        ? structuredClone(data.disabled_members)
        : {};
      markSaved();
      S.documentError = data.error || null;
      takeReview(data);
      S.loadReviewSlots?.();
      S.renderErrorBanner();

      if (S.documentError) {
        showNotice(L(`配置文件损坏: ${S.documentError}。当前只读，禁止保存。`, `Configuration file corrupted: ${S.documentError}. Read-only; saving is disabled.`), true);
      } else if (S.currentTab === "apps") {
        showNotice("");
      }

      S.renderCards();
      window.AgentNaveBotsSettings?.refreshSeat();
      S.renderOrchestration?.(); // Its seats wait for the models read here.
      void loadCliUpdates();
    } catch (err) {
      S.documentError = err.message;
      S.documentLoadFailed = true;
      S.renderErrorBanner();
      S.redrawOrchestration?.();
      showNotice(L(`读取失败: ${err.message}`, `Load failed: ${err.message}`), true);
      S.updateControls();
    }
  }

  function slotEffortLine({ provider, scene, current, model, key, pick }) {
    const conf = S.currentDoc.modes?.[scene || "task"]?.[provider]?.overrides?.[model];
    const range = (conf && Object.hasOwn(conf, "efforts") ? conf.efforts : S.currentDoc.clis?.[provider]?.models?.[model]?.efforts) || [];
    const levels = model ? effortLevels(provider, model).filter((l) => !range.length || range.includes(l)) : [];
    const cli = model ? cliEffort(provider, model) : null;
    let effortLine = el("span");
    if (!model) effortLine = el("span", { className: "member-muted" }, L("CLI 自己决定", "Follow CLI"));
    else if (levels.length === 1) effortLine = el("span", { className: "member-muted" }, L(`只有 ${levels[0]} 一档`, `Only ${levels[0]}`));
    else if (levels.length > 1) {
      const shown = current.effort || (levels.includes(cli) ? cli : null);
      effortLine = el("div", { className: "s-control" },
        el("div", { className: "segment-control member-efforts", role: "radiogroup", "aria-label": L("思考档位", "Effort") },
          levels.map((level) => el("button", {
            type: "button",
            role: "radio",
            className: `segment-btn${level === shown ? " active" : ""}`,
            "aria-checked": String(level === shown),
            title: level === cli ? L("CLI 当前设置", "CLI current") : null,
            dataset: { focusKey: `${key}/effort/${level}` },
            onClick: () => pick({ effort: level }),
          }, level))),
        !shown ? el("span", { className: "member-muted" }, L("选一个档位", "Choose effort"))
          : current.effort && cli && levels.includes(cli) && current.effort !== cli
            ? el("button", {
              type: "button",
              className: "member-reset",
              dataset: { focusKey: `${key}/effort-reset` },
              title: L(`改回 CLI 当前设置（${cli}）`, `Reset to CLI current (${cli})`),
              "aria-label": L("改回 CLI 当前设置", "Reset to CLI current"),
              onClick: () => pick({ effort: cli }),
            }, "↺")
            : el("span", { className: "member-reset-slot" }));
    }
    return effortLine;
  }

  Object.assign(S, {
    slotRows, poolSummary, poolRows, poolConflicts, renderConcurrency, deepSeekRouteRows, renderCards, saveMembers, toggleProvider,
    isProviderToggling, isProviderLocked, hasToggling, renderErrorBanner, refreshDetection, refreshAllApps, probeWhenStale, loadMembers, refreshClaudeFlags,
    openClientEnvironment, openApp, openAppByHost, appKeyOfHost, buildAppGroups,
  });
  S.share({
    selectedMember: [() => selectedMember, (v) => { selectedMember = v; }],
    advancedOpen: [() => advancedOpen],
  });
}
