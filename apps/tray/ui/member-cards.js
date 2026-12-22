"use strict";
{
  const S = AN.settings ||= {};
  const {
    $, L, OFF, PROVIDERS, PROVIDER_NAMES, SCENES, SCENE_IDS, apiGetMembers,
    apiPostMembers, changeSlot, cliBusy, cliEffort, confirmScenes, effortLevels, el,
    getAllModelIds, hasModel, hasPool, isSplit, known, limitChanged, loadCliInstallCommands, loadCliUpdates, markSaved, modelChoice, modelText,
    nativeDefault, outOfPool, renderCliInstallations, renderCliUpdate, renderCliUpdateError,
    renderCliUpdateSummary, renderCliVersion, renderCodexSource, renderMissingClis, renderPermission,
    sameJson, sameModel, saveLimit, savedEffort, sceneEffort, setAccountConcurrency, setDeepSeekRoute, setProviderEnabled, setSplit, settingTip,
    showNotice, shownPool, slot, takeReview, textNode, unlisted, writePool
  } = S;

  let selectedMember = null; // "cli:<provider>"
  let pendingCleanFocus = null; // provider whose isolated-environment section should be focused after render

  function openClientEnvironment(provider = null) {
    const cleanProviders = S.cleanProviders || [];
    const target = (provider && cleanProviders.includes(provider))
      ? provider
      : cleanProviders.find((id) => S.detected?.[id]?.installed) || cleanProviders[0] || null;
    if (target) {
      selectedMember = `cli:${target}`;
      pendingCleanFocus = target;
    }
    if (S.currentTab !== "members" && typeof S.setTab === "function") {
      S.setTab("members");
    }
    if (location.hash !== "#members") location.hash = "members";
    renderCards();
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
    const tip = scene === "discussion" ? null : settingTip(L("单独干活只用于没开编排的 boss，开会始终按这里设置。分开设置可以给两者选不同的默认模型和档位，或只停用其中一个。", "Solo tasks only serve bosses without orchestration; meetings always use these settings. Separate lets the two use different default models and efforts, or turns off just one.") + (scope ? ` ${scope}` : ""));
    const label = el("span", { className: "s-label" }, split ? [SCENES[scene], tip]
      : [L(`${SCENES.task}、${SCENES.discussion}`, `${SCENES.task}, ${SCENES.discussion}`), tip]);
    const pick = (change) => changeSlot(provider, scene, change);
    // Turning a CLI off for both scenes asks first when it drops settings.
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
      el("option", { value: OFF }, L("不用", "Off")),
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

  // What the pool row reads: scenes of an older file can still hold lists of their own.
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

  // One list per CLI; every scene and seat of the CLI picks its model from it.
  function poolRows(provider) {
    const key = `${provider}/pool`;
    const all = getAllModelIds(provider);
    const pool = shownPool(provider);
    // Keep every configured pool entry (even ones the CLI no longer lists) until the user unticks it.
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
      // With every model on, unticking one leaves the rest ticked, so the saved list names them.
      const toggle = (m, on) => {
        if (!chosen && on) return;
        const list = chosen || all;
        writePool(provider, on ? (hasModel(provider, list, m) ? list : [...list, m]) : list.filter((x) => !sameModel(provider, x, m)));
      };
      // An older file may still limit one scene by its own list; every model lifts that too.
      const sceneLimited = !hasPool(provider) && SCENE_IDS.some((s) => slot(s, provider).allowed);
      const useAll = () => {
        if (!chosen && !sceneLimited) return;
        writePool(provider, null);
      };
      const useTicked = () => {
        if (!chosen) writePool(provider, all);
      };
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
          chosen ? el("button", { type: "button", dataset: { focusKey: `${key}/none` },
            onClick: () => writePool(provider, []),
          }, L("全不选", "Clear all")) : null,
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

  // Bindings the pool no longer has and pool entries the CLI no longer lists stay as saved, each
  // named on its CLI's card until changed.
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

  function renderMembership(provider, enabled) {
    return el("button", {
      type: "button",
      className: enabled ? "member-toggle danger" : "member-toggle",
      dataset: { focusKey: `${provider}/membership` },
      onClick: () => setProviderEnabled(provider, !enabled),
    }, enabled ? L("移除", "Remove") : L("启用", "Enable"));
  }

  // CLIs whose per-account concurrency defaults to 5; all other CLIs default to unlimited (ADR-0127).
  const DEFAULT_CONCURRENCY_CLIS = new Set(["codex", "antigravity", "claude"]);

  // Runs at once on one account of a CLI: null is no limit.
  function renderConcurrency(provider) {
    const hasDefaultFive = DEFAULT_CONCURRENCY_CLIS.has(provider);
    const saved = S.limitDoc?.account_concurrency?.[provider];
    const chosen = saved === undefined ? (hasDefaultFive ? "5" : "") : String(saved ?? "");
    const label = L("单账号并发上限", "Per-account concurrency");
    const unlimitedLabel = hasDefaultFive ? L("不限", "Unlimited") : L("不限（默认）", "Unlimited (default)");
    const choices = [["", unlimitedLabel], ...Array.from({ length: 10 }, (_, i) => String(i + 1))
      .map((n) => [n, hasDefaultFive && n === "5" ? L("5（默认）", "5 (default)") : n])];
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
    const listErr = info.error ? [el("p", { className: "member-error" }, L(`读取模型列表失败：${info.error}`, `Failed to load model list: ${info.error}`))] : [];
    const accountsErr = provider === "claude" && S.accountsError ? [el("p", { className: "member-error" }, S.accountsError)] : [];
    return [...conflicts, ...config, ...listErr, ...accountsErr];
  }

  function cliStatus(provider, info, enabled) {
    const healthRows = (AN.providerHealth?.rows?.(S.providerHealth || {}) || [])
      .filter((row) => row.provider === provider && !row.account);
    const updating = S.isCliUpdating?.(provider) || false;
    const hasUpdate = S.hasCliUpdate?.(provider) || false;
    const updateErr = Boolean(S.cliUpdateErrors?.[provider]);
    if (!info.installed) return { text: L("未安装", "Not installed"), tone: "bad" };
    if (updating) return { text: L("更新中…", "Updating…"), tone: "run" };
    if (healthRows.length) {
      const tip = healthRows
        .map((row) => [row.model || row.quotaGroup, AN.providerHealth.reason(row.item, L), AN.providerHealth.recovery(row.item, L)].filter(Boolean).join(" · "))
        .join("\n");
      return { text: L("冷却中", "Cooldown"), title: tip, tone: "warn" };
    }
    if (info.error || updateErr) return { text: L("读取失败", "Error"), title: info.error || S.cliUpdateErrors?.[provider] || "", tone: "bad" };
    if (!enabled) return { text: hasUpdate ? L("已停用 · 有更新", "Disabled · Update available") : L("已停用", "Disabled"), tone: hasUpdate ? "warn" : "muted" };
    if (hasUpdate) return { text: L("有更新", "Update available"), tone: "warn" };
    if (provider === "claude") {
      const auth = S.claudeDefaultListStatus?.(info);
      if (auth) return auth;
    }
    return { text: L("已启用", "Enabled"), tone: "run" };
  }

  function renderListRow(item, selected) {
    const provider = item.provider;
    const name = PROVIDER_NAMES[provider] || provider;
    const version = S.cliListVersion?.(provider, item.info) || "";
    const status = cliStatus(provider, item.info, item.enabled);
    const dimmed = !item.enabled && !selected;

    return el("button", {
      type: "button",
      className: `member-list-item${selected ? " is-selected" : ""}${dimmed ? " is-off" : ""}`,
      "aria-pressed": String(selected),
      dataset: {
        focusKey: `select/${item.key}`,
        memberKey: item.key,
        provider,
      },
      onClick: () => {
        if (selectedMember === item.key) return;
        selectedMember = item.key;
        S.pendingDisable = null;
        S.clearAccountPending?.();
        S.renderCards();
      },
    },
    el("span", { className: "cli-icon", "aria-hidden": "true" }, AN.hostTile(provider, name)),
    el("span", { className: "member-item-body" },
      el("span", { className: "member-item-top" },
        el("span", { className: "member-item-name", title: name }, name),
        version ? el("span", { className: "member-item-version" }, version) : null,
        item.hasError ? el("span", { className: "member-item-flag is-error", title: L("有配置错误", "Configuration error"), "aria-label": L("有配置错误", "Configuration error") }, "!") : null,
        item.isDirty ? el("span", { className: "member-item-flag is-dirty", title: L("有未保存的修改", "Unsaved changes"), "aria-label": L("有未保存的修改", "Unsaved changes") }) : null),
      el("span", { className: "member-item-status" },
        el("span", { className: `member-status-dot tone-${status.tone}`, "aria-hidden": "true" }),
        el("span", { className: "member-item-status-text", title: status.title || status.text }, status.text))));
  }

  function refreshClaudeFlags() {
    if (typeof document.querySelector !== "function") return;
    const row = document.querySelector('[data-member-key="cli:claude"]');
    if (!row) return;
    const info = S.detected.claude || { installed: false, source: "none", path: null, error: null, models: [], efforts: [] };
    const saved = confirmScenes(JSON.parse(S.savedSnapshot || JSON.stringify(S.currentDoc)));
    const current = confirmScenes(structuredClone(S.currentDoc));
    const hasError = cliErrors("claude", info).length > 0
      || Boolean(S.cliUpdateErrors?.claude)
      || Boolean(S.accountHasError?.());
    const isDirty = providerDirty("claude", current, saved)
      || Boolean(S.accountHasDirty?.());
    const top = row.querySelector(".member-item-top");
    if (top) {
      let errFlag = top.querySelector(".is-error");
      if (hasError && !errFlag) {
        errFlag = el("span", { className: "member-item-flag is-error", title: L("有配置错误", "Configuration error"), "aria-label": L("有配置错误", "Configuration error") }, "!");
        top.appendChild(errFlag);
      } else if (!hasError && errFlag) {
        errFlag.remove();
      }
      let dirtyFlag = top.querySelector(".is-dirty");
      if (isDirty && !dirtyFlag) {
        dirtyFlag = el("span", { className: "member-item-flag is-dirty", title: L("有未保存的修改", "Unsaved changes"), "aria-label": L("有未保存的修改", "Unsaved changes") });
        top.appendChild(dirtyFlag);
      } else if (!isDirty && dirtyFlag) {
        dirtyFlag.remove();
      }
    }
    const title = document.querySelector('.detail-panel[data-provider="claude"] .detail-head .member-title');
    if (title) {
      let badge = title.querySelector(".badge-warning");
      if (isDirty && !badge) {
        title.appendChild(el("span", { className: "badge badge-warning" }, L("未保存", "Unsaved")));
      } else if (!isDirty && badge) {
        badge.remove();
      }
    }
  }

  function renderCliDetail({ provider, info, enabled, isDirty }) {
    const name = PROVIDER_NAMES[provider] || provider;
    const split = enabled && isSplit(provider);
    const head = el("div", { className: "detail-head" },
      el("div", { className: "member-title" },
        el("span", { className: "cli-icon", "aria-hidden": "true" }, AN.hostTile(provider, name)),
        el("span", { className: "cli-name", title: name }, name),
        renderCliVersion(provider, info),
        info.installed ? null : el("span", { className: "badge badge-bad" }, L("未安装", "Not installed")),
        isDirty ? el("span", { className: "badge badge-warning" }, L("未保存", "Unsaved")) : null),
      renderCliUpdate(provider));

    const splitRow = enabled ? el("div", { className: "s-row" },
      el("span", { className: "s-label" }, L("场景设置", "Scenes")),
      el("div", { className: "s-control" },
        el("div", { className: "segment-control", role: "radiogroup", "aria-label": L(`${name} 的两个场景`, `Two scenes for ${name}`) },
          [[false, L("一起设置", "Together")], [true, L("分开设置", "Separate")]].map(([value, text]) => el("button", {
            type: "button",
            role: "radio",
            className: `segment-btn${value === split ? " active" : ""}`,
            "aria-checked": String(value === split),
            dataset: { focusKey: `${provider}/split/${value}` },
            onClick: () => value !== split && setSplit(provider, value),
          }, text))))) : null;

    const slotList = split ? SCENE_IDS.flatMap((s) => slotRows(provider, s, true)) : slotRows(provider, null, false);
    const rows = el("div", { className: "detail-rows" },
      renderCliInstallations(provider),
      provider === "codex" ? renderCodexSource() : null,
      // Sign-in and isolated environments come first: a client is usable only once they are set.
      provider === "claude" ? S.renderClaudeAccountsSection?.() : null,
      S.renderCleanAccountsSection?.(provider),
      splitRow,
      ...poolRows(provider),
      ...slotList,
      ...cliErrors(provider, info),
      ...(provider === "deepseek" && enabled ? deepSeekRouteRows() : []),
      renderPermission(provider),
      renderConcurrency(provider),
      renderCliUpdateError(provider));

    const confirm = S.pendingDisable === provider
      ? el("div", { className: "disable-confirm", role: "group", "aria-label": L(`确认移除 ${name}`, `Confirm removing ${name}`) },
        el("p", {}, L(`移除会清除 ${name} 的默认模型，重新启用不会恢复。`, `Removing clears default models for ${name}. Re-enabling will not restore them.`)),
        el("div", { className: "btn-group" },
          el("button", { type: "button", dataset: { focusKey: `${provider}/cancel-disable` }, onClick: () => { S.pendingDisable = null; S.renderCards(); } }, L("保留", "Keep")),
          el("button", { type: "button", className: "danger", dataset: { focusKey: `${provider}/confirm-disable` }, onClick: () => setProviderEnabled(provider, false, true) }, L("确认移除", "Remove"))))
      : null;

    const foot = el("div", { className: "detail-foot" },
      confirm,
      el("div", { className: "detail-foot-actions" }, renderMembership(provider, enabled)));

    return el("div", {
      className: `detail-panel${enabled ? "" : " off"}`,
      dataset: { provider },
    }, head, provider === "claude" ? S.renderClaudeTopStatus?.(info) : null, rows, foot);
  }

  // Left compact CLI list + right detail (with Claude named accounts inside Claude Code's detail);
  // uninstalled CLIs fold below.
  function renderCards() {
    const container = $("cli-cards");
    // Build off-screen: emptying the live list first clamps the document scroll position.
    // Restore the operated control after replacement without native focus auto-scrolling.
    // WebKit does not focus every checkbox/button on a pointer click.
    const active = S.operatedControl?.isConnected ? S.operatedControl : document.activeElement;
    const focusKey = active?.dataset.focusKey;
    const anchorTop = focusKey ? active.getBoundingClientRect().top : null;
    const selectionRange = typeof active?.selectionStart === "number"
      ? [active.selectionStart, active.selectionEnd] : null;
    const cards = document.createDocumentFragment();
    const missing = [];
    $("cli-update-info").replaceChildren(renderCliUpdateSummary());

    const saved = confirmScenes(JSON.parse(S.savedSnapshot || JSON.stringify(S.currentDoc)));
    const current = confirmScenes(structuredClone(S.currentDoc));
    const hired = (provider) => SCENE_IDS.some((s) => saved.modes?.[s]?.[provider]);
    const items = [];
    const accounts = S.accounts || [];

    for (const provider of [...PROVIDERS].sort((a, b) => hired(b) - hired(a))) {
      const info = S.detected[provider] || { installed: false, source: "none", path: null, error: null, models: [], efforts: [] };
      const enabled = SCENE_IDS.some((s) => slot(s, provider).enabled);
      const listed = known(provider, saved);
      const clean = (S.clean || []).some((account) => account.provider === provider);
      if (!info.installed && !listed && !(provider === "claude" && accounts.length) && !clean) {
        missing.push(provider);
        continue;
      }
      const errors = cliErrors(provider, info);
      const hasError = errors.length > 0
        || Boolean(S.cliUpdateErrors?.[provider])
        || (provider === "codex" && codexSourceUnavailable())
        || (provider === "claude" && Boolean(S.accountHasError?.()));
      const isDirty = providerDirty(provider, current, saved)
        || (provider === "claude" && Boolean(S.accountHasDirty?.()));
      items.push({ kind: "cli", key: `cli:${provider}`, provider, info, enabled, hasError, isDirty });
    }

    if (!items.some((item) => item.key === selectedMember)) {
      selectedMember = items[0]?.key || null;
    }
    const selectedItem = items.find((item) => item.key === selectedMember) || null;

    if (items.length) {
      const listPane = el("div", { className: "members-list-pane" },
        el("div", { className: "members-list-items", role: "listbox", "aria-label": L("客户端列表", "Clients") },
          ...items.map((item) => renderListRow(item, item.key === selectedMember))));

      const detailContent = selectedItem
        ? renderCliDetail(selectedItem)
        : el("div", { className: "detail-empty member-muted" }, L("暂无可用客户端", "No clients available"));

      const detailPane = el("div", { className: "members-detail-pane" }, detailContent);
      cards.appendChild(el("div", { className: "members-split" }, listPane, detailPane));
    }

    if (missing.length) cards.appendChild(renderMissingClis(missing));

    container.replaceChildren(cards);
    S.updateControls();
    if (pendingCleanFocus) {
      const target = pendingCleanFocus;
      pendingCleanFocus = null;
      if (selectedItem?.provider === target) {
        const cleanRow = container.querySelector?.('[data-kind="clean"]');
        cleanRow?.scrollIntoView?.({ block: "nearest" });
        cleanRow?.querySelector?.(".accounts-add-btn, .account-item-toggle")?.focus?.({ preventScroll: true });
      }
    } else if (focusKey) {
      const controls = [...container.querySelectorAll("[data-focus-key]")];
      const replacement = controls.find((control) => control.dataset.focusKey === focusKey)
        || (focusKey.endsWith("-disable") ? controls.find((control) => control.dataset.focusKey === `${focusKey.split("/")[0]}/both/model`) : null);
      if (replacement && !replacement.disabled) {
        replacement.focus({ preventScroll: true });
        if (selectionRange && typeof replacement.setSelectionRange === "function") {
          try { replacement.setSelectionRange(selectionRange[0], selectionRange[1]); } catch (_) {}
        }
        // A confirmation button returns focus to the switch, not its screen position.
        if (replacement.dataset.focusKey === focusKey) {
          window.scrollBy(0, replacement.getBoundingClientRect().top - anchorTop);
        }
      }
    }
    S.renderReviewSeats();
    if (S.orchestration) S.renderOrchestration();
    window.AgentNaveMemoryDream?.render?.();
  }

  let memberSaving = false;
  let activeSavePromise = null;
  let saveQueued = false;

  async function flushMemberSaves() {
    let anySourceChanged = false;
    try {
      do {
        saveQueued = false;
        if (S.documentError) continue;
        const invalid = S.memberValidationError();
        if (invalid) {
          showNotice(invalid, true);
          S.updateControls();
          continue;
        }
        const savingDoc = confirmScenes(structuredClone(S.currentDoc));
        const saving = JSON.stringify(savingDoc);
        if (saving === S.savedSnapshot) {
          S.markSaved(S.savedSnapshot);
          S.updateControls();
          continue;
        }
        const versionAtStart = S.docVersion;
        const savedObj = JSON.parse(S.savedSnapshot || "{}");
        const sourceChanged = S.currentDoc.clis?.codex?.executable_source !== savedObj.clis?.codex?.executable_source;
        S.busy = true;
        S.updateControls();
        try {
          await apiPostMembers(savingDoc);
          S.markSaved(saving, versionAtStart);
          anySourceChanged ||= sourceChanged;
          if (!saveQueued) {
            S.renderCards();
            showNotice(L("设置已保存", "Settings saved"));
          }
        } catch (err) {
          if (!saveQueued && S.docVersion === versionAtStart && S.savedSnapshot) {
            S.currentDoc = JSON.parse(S.savedSnapshot);
            S.markSaved(S.savedSnapshot);
            S.renderCards();
          } else {
            S.refreshDirty();
          }
          showNotice(err.message, true);
        } finally {
          S.busy = false;
          S.updateControls();
        }
      } while (saveQueued);
    } finally {
      memberSaving = false;
      activeSavePromise = null;
      if (anySourceChanged) void refreshDetection(true);
    }
  }

  // Auto-save members.json immediately, serializing rapid edits without dropping updates.
  function saveMembers() {
    if (memberSaving) {
      saveQueued = true;
      return activeSavePromise;
    }
    memberSaving = true;
    activeSavePromise = flushMemberSaves();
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

  // Re-probe the CLIs. A quiet probe runs when Settings opens or regains focus and only speaks
  // up when the lists changed.
  async function refreshDetection(quiet = false) {
    if (S.busy || S.probing || cliBusy()) return;
    S.probing = true;
    S.probedAt = Date.now();
    const before = S.savedSnapshot;
    const seatsBefore = S.reviewSaves;
    S.updateControls();
    if (!quiet) showNotice(L("正在重新检测 CLI 与模型…", "Re-detecting CLIs and models…"));
    try {
      const data = await apiGetMembers(true);
      const changed = JSON.stringify(data.detected || {}) !== JSON.stringify(S.detected);
      S.detected = data.detected || {};
      const tiersBefore = JSON.stringify([S.permissionTiers, S.permissionsError]);
      if (!S.busy && S.reviewSaves === seatsBefore) takeReview(data);
      const tiersChanged = JSON.stringify([S.permissionTiers, S.permissionsError]) !== tiersBefore;
      // Without unsaved edits, or a save while probing, take the file as read too.
      // An unchanged file keeps the current objects, which the rendered cards still edit.
      const fileDoc = data.document || { version: 1, clis: {}, modes: {} };
      const fresh = !S.dirty && !S.busy && S.savedSnapshot === before;
      const reloaded = fresh && JSON.stringify(fileDoc) !== S.savedSnapshot;
      if (reloaded) {
        S.currentDoc = fileDoc;
        markSaved();
      }
      if (fresh) {
        S.documentError = data.error || null;
        S.renderErrorBanner();
      }
      if (!quiet) showNotice(L("检测结果已刷新", "Detection refreshed"));
      else if (changed && S.currentTab === "members") showNotice(L("检测到工具或模型列表有变化，已自动刷新", "Detected changes in tools or models; refreshed automatically"));
      // A quiet probe that found nothing new leaves the cards, and any input in them, alone.
      if (!quiet || changed || reloaded || tiersChanged) S.renderCards();
      void loadCliUpdates();
    } catch (err) {
      if (!quiet) showNotice(L(`刷新检测失败: ${err.message}`, `Refresh failed: ${err.message}`), true);
    } finally {
      S.probing = false;
      S.updateControls();
    }
  }

  function probeWhenStale() {
    if (!cliBusy() && document.visibilityState === "visible" && Date.now() - S.probedAt > 30_000) refreshDetection(true);
  }

  // Load initial members data
  async function loadMembers() {
    if (S.currentTab === "members") showNotice(L("正在读取成员与模型配置…", "Loading employee and model settings…"));
    try {
      await loadCliInstallCommands();
      const data = await apiGetMembers(false);
      S.detected = data.detected || {};
      S.currentDoc = data.document || { version: 1, clis: {}, modes: {} };
      markSaved();
      S.documentError = data.error || null;
      takeReview(data);
      S.loadReviewSlots?.();
      S.renderErrorBanner();

      if (S.documentError) {
        showNotice(L(`配置文件损坏: ${S.documentError}。当前只读，禁止保存。`, `Configuration file corrupted: ${S.documentError}. Read-only; saving is disabled.`), true);
      } else if (S.currentTab === "members") {
        showNotice("");
      }

      S.renderCards();
      void loadCliUpdates();
    } catch (err) {
      S.documentError = err.message;
      S.documentLoadFailed = true;
      S.renderErrorBanner();
      showNotice(L(`读取失败: ${err.message}`, `Load failed: ${err.message}`), true);
      S.updateControls();
    }
  }

  // Helpers for version check

  function slotEffortLine({ provider, scene, current, model, key, pick }) {
    const conf = S.currentDoc.modes?.[scene || "task"]?.[provider]?.overrides?.[model];
    // A scene's own range, even an empty one, replaces the shared one.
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
    slotRows, poolSummary, poolRows, poolConflicts, renderConcurrency, deepSeekRouteRows, renderCards, saveMembers,
    renderErrorBanner, refreshDetection, probeWhenStale, loadMembers, refreshClaudeFlags, openClientEnvironment
  });
  S.share({
    selectedMember: [() => selectedMember, (v) => { selectedMember = v; }],
  });
}
