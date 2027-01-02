"use strict";
{
  const S = AN.settings ||= {};
  const { $, L, apiCheckUpdate, apiGetStatus, bindAdvanced, showNotice } = S;
  let appStatus = null;
  // Every status that lands takes the next number; a read that started before it and ends after is stale and dropped.
  let statusSeq = 0;
  const applyStatus = (status) => { appStatus = status; statusSeq++; };
  let installedService = null;
  let statusPollTimer = null;
  function isVersionOlder(a, b) {
    if (!a || !b) return false;
    const parts = (version) => String(version).replace(/^v/, "").split("+", 1)[0].split(".").map(Number);
    const partsA = parts(a);
    const partsB = parts(b);
    for (let i = 0; i < Math.max(partsA.length, partsB.length); i++) {
      const numA = partsA[i] || 0;
      const numB = partsB[i] || 0;
      if (numA !== numB) return numA < numB;
    }
    return false;
  }

  function formatTime(iso) {
    if (!iso) return L("尚未检查", "Never");
    try {
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return iso;
      const opts = {
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      };
      return AN.formatDateTime ? AN.formatDateTime(d, opts) : d.toLocaleString(L("zh-CN", "en-US"), opts);
    } catch {
      return iso;
    }
  }

  const CJK_RE = /[\u3400-\u4dbf\u4e00-\u9fff]/;
  const isEnglish = () => Boolean(document?.documentElement?.lang?.startsWith("en"));
  function guardText(guardInfo) {
    const targetVer = String(guardInfo?.target_version || "").trim();
    const appVer = String(guardInfo?.app_version || "").trim();
    const rawMessage = typeof guardInfo?.message === "string" ? guardInfo.message.trim() : "";
    const fallback = () => targetVer
      ? (appVer
        ? L(
          `本机服务已升级至 v${targetVer}（App 仍为 v${appVer}），App 尚未完成更新，已暂停新工作，请重试更新。`,
          `Local service is upgraded to v${targetVer} (App is still v${appVer}), so the App update is incomplete. New work is paused; please retry.`,
        )
        : L(
          `本机服务已升级至 v${targetVer}，但 App 尚未完成更新，已暂停新工作，请重试更新。`,
          `Local service is upgraded to v${targetVer}, but the App update is incomplete. New work is paused; please retry.`,
        ))
      : L(
        "本机服务已升级，但 App 尚未完成更新，已暂停新工作，请重试更新。",
        "Local service is upgraded, but the App update is incomplete. New work is paused; please retry.",
      );
    if (isEnglish()) {
      if (targetVer || appVer) return fallback();
      if (rawMessage && !CJK_RE.test(rawMessage)) return rawMessage;
      return fallback();
    }
    return rawMessage || fallback();
  }

  // Render Updates panel
  function renderUpdates() {
    if (!appStatus) return;

    const version = appStatus.install_version || appStatus.version;
    const dogfood = Boolean(appStatus.dogfood);
    $("app-version").textContent = version ? `v${version}` : "—";
    const appBadge = $("app-badge");
    const updateInfo = appStatus.update;

    if (dogfood) {
      appBadge.hidden = false;
      appBadge.className = "tag available";
      appBadge.textContent = L(`试跑 · ${appStatus.dogfood}`, `Dogfood · ${appStatus.dogfood}`);
    } else if (updateInfo?.state === "available") {
      appBadge.hidden = false;
      appBadge.className = "tag available";
      appBadge.textContent = L(`发现新版 v${updateInfo.version}`, `New version v${updateInfo.version}`);
    } else if (updateInfo?.state === "installing") {
      appBadge.hidden = false;
      appBadge.className = "tag installing";
      appBadge.textContent = L("正在下载更新…", "Downloading update…");
    } else if (updateInfo?.state === "failed") {
      appBadge.hidden = false;
      appBadge.className = "tag failed";
      appBadge.textContent = L("更新失败", "Update failed");
    } else if (updateInfo?.state === "none") {
      appBadge.hidden = false;
      appBadge.className = "tag done";
      appBadge.textContent = L("已是最新版本", "Up to date");
    } else {
      appBadge.hidden = true;
    }

    const serviceInfo = appStatus.service;
    renderServiceStatus(serviceInfo);
    $("update-check-row").hidden = dogfood;
    $("update-auto-check").hidden = dogfood;
    $("update-action-area").hidden = dogfood;

    $("last-checked").textContent = formatTime(appStatus.last_checked);

    // Update action buttons and progress
    const hasAppUpdate = updateInfo?.state === "available";
    const isServiceOutdated =
      serviceInfo &&
      (serviceInfo.state === "outdated" ||
        (serviceInfo.version && isVersionOlder(serviceInfo.version, appStatus.version)));
    const hasUpdate = hasAppUpdate || Boolean(isServiceOutdated);

    const isUpdating =
      updateInfo?.state === "checking" ||
      updateInfo?.state === "installing" ||
      ["upgrading", "installing"].includes(serviceInfo?.state);

    const btnCheck = $("btn-check-update");
    const btnApply = $("btn-apply-update");
    const updateHint = $("update-hint");
    const progressBox = $("update-progress-box");
    const progressText = $("update-progress-text");
    const errorBox = $("update-error-box");
    const errorText = $("update-error-text");

    // One action at a time: with an update found, "更新" leads and checking again stays secondary.
    const updateBadge = $("update-badge");
    const showUpdateBadge = !dogfood && (hasUpdate || updateInfo?.state === "installing");
    updateBadge.hidden = !showUpdateBadge;
    const updateBadgeTip = updateInfo?.state === "installing"
      ? L("正在更新", "Updating")
      : hasAppUpdate
        ? L("有新版本", "Update available")
        : isServiceOutdated
          ? L("本机服务可升级", "Local service upgrade available")
          : "";
    if (showUpdateBadge && updateBadgeTip) {
      updateBadge.setAttribute("title", updateBadgeTip);
      updateBadge.setAttribute("aria-label", updateBadgeTip);
    } else {
      updateBadge.removeAttribute?.("title");
      updateBadge.removeAttribute?.("aria-label");
    }
    btnCheck.disabled = isUpdating;
    btnCheck.textContent = hasUpdate ? L("重新检查", "Check again") : L("立即检查", "Check now");
    // While anything runs the progress line says what; a disabled action would only contradict it.
    btnApply.hidden = !hasUpdate || isUpdating;
    btnApply.textContent = hasAppUpdate ? L(`更新到 v${updateInfo.version}…`, `Update to v${updateInfo.version}…`) : L("升级本机服务…", "Upgrade local service…");
    updateHint.hidden = !hasUpdate || isUpdating;

    if (hasUpdate) {
      if (hasAppUpdate) {
        updateHint.textContent = L("先看更新内容，确认后一次完成：升级本机服务，再安装 App 并自动重启。", "Review release notes first; once confirmed, it upgrades the local service, installs the App, and restarts automatically.");
      } else {
        updateHint.textContent = L("本机服务比 App 旧。升级约需一分钟，宿主重连后生效。", "Local service is older than the App. Upgrading takes ~1 min and takes effect after reconnecting the host.");
      }
    }

    if (isUpdating) {
      progressBox.hidden = false;
      if (updateInfo?.state === "checking") {
        progressText.textContent = L("正在检查更新…", "Checking for updates…");
      } else if (updateInfo?.state === "installing") {
        const percent = updateInfo.total > 0 ? ` ${Math.min(100, Math.floor(updateInfo.downloaded / updateInfo.total * 100))}%` : "";
        progressText.textContent = {
          service: L("正在更新本机服务，约需一分钟…", "Updating local service (~1 min)…"),
          app: L("正在安装 App…", "Installing App…"),
          restart: L("正在重启并更新 Skill…", "Restarting and updating Skill…"),
        }[updateInfo.step] || L(`正在下载 App 更新包${percent}…`, `Downloading App update${percent}…`);
      } else if (["upgrading", "installing"].includes(serviceInfo?.state)) {
        progressText.textContent = L("正在安装或升级本机服务，约需一分钟…", "Installing or upgrading local service (~1 min)…");
      }
    } else {
      progressBox.hidden = true;
    }

    const guardInfo = appStatus.guard;
    const guardPending = guardInfo?.state === "service_upgraded";
    const hasError = guardPending || updateInfo?.state === "failed" || serviceInfo?.state === "failed" || Boolean(updateInfo?.error);
    $("btn-retry-update").hidden = isUpdating;
    if (hasError && !isUpdating) {
      errorBox.hidden = false;
      const updateFailed = updateInfo?.state === "failed" || Boolean(updateInfo?.error);
      const activeBlockers = updateFailed
        ? (Array.isArray(updateInfo?.blockers) && updateInfo.blockers.length ? updateInfo.blockers : null)
        : (Array.isArray(serviceInfo?.blockers) && serviceInfo.blockers.length ? serviceInfo.blockers : null);
      const hasBlockers = Boolean(activeBlockers?.length);
      const baseText = guardPending
        ? guardText(guardInfo)
        : hasBlockers
          ? L("存在未结工作，已暂缓更新", "Update deferred due to unsettled work")
          : (updateInfo?.error || serviceInfo?.error || L("操作失败，请重试。", "Operation failed. Please try again."));
      if (hasBlockers) {
        const summaries = activeBlockers
          .map((b) => (AN.i18nCodes?.updateBlocker?.(b)?.summary || b.summary || "").trim())
          .filter(Boolean);
        const detail = summaries.join(L("；", "; "));
        errorText.textContent = detail ? `${baseText}${L("（", " (")}${detail}${L("）", ")")}` : baseText;
      } else {
        errorText.textContent = baseText;
      }
    } else {
      errorBox.hidden = true;
    }

    updateStatusPolling(isUpdating);
  }

  window.addEventListener("agentnave:hosts", ({ detail }) => {
    installedService = detail.service;
    renderUpdates();
  });
  window.addEventListener("agentnave:service-installed", () => loadStatus());
  // The update dialog reports each status it reads; skip the ones this page sent itself.
  window.addEventListener("agentnave:status", ({ detail }) => {
    if (detail === appStatus) return;
    applyStatus(detail);
    renderUpdates();
  });
  // A hidden window skips the update poll; catch up as soon as it is shown again.
  const isHidden = () => (AN.isHidden ? AN.isHidden() : document.hidden);
  (AN.onVisibility || ((fn) => document.addEventListener("visibilitychange", fn)))(
    () => isHidden() || !statusPollTimer || loadStatus(),
  );

  async function loadStatus() {
    try {
      const seq = statusSeq;
      const status = await apiGetStatus();
      if (seq !== statusSeq) return;
      applyStatus(status);
      renderUpdates();
      window.dispatchEvent(new CustomEvent("agentnave:status", { detail: appStatus }));
    } catch (err) {
      showNotice(L(`获取版本状态失败: ${err.message}`, `Failed to load version status: ${err.message}`), true);
    }
  }

  // Opening this tab follows the selected automatic interval. A failed silent check is retried
  // after ten minutes, like the background loop.
  async function checkIfStale() {
    if (appStatus?.dogfood) return;
    const hours = await window.AgentNaveAboutSettings?.interval() ?? 4;
    if (!hours) return;
    const update = appStatus?.update?.state;
    const service = appStatus?.service?.state;
    if (!appStatus || ["checking", "installing", "available", "failed"].includes(update) || ["upgrading", "installing"].includes(service)) return;
    const checked = Date.parse(appStatus.last_checked || "");
    if (Number.isNaN(checked) || Date.now() - checked >= (appStatus.check_answered === false ? 10 * 60 * 1000 : hours * 60 * 60 * 1000)) triggerCheckUpdate(true);
  }

  async function triggerCheckUpdate(quiet = false) {
    if (!appStatus || appStatus.dogfood) return;
    const btnCheck = $("btn-check-update");
    btnCheck.disabled = true;
    const previous = appStatus;
    try {
      // The server refuses updates while it checks; show that instead of a live button.
      applyStatus({ ...appStatus, update: { state: "checking", version: null, error: null } });
      renderUpdates();
      if (!quiet) showNotice(L("正在检查更新…", "Checking for updates…"));
      applyStatus(await apiCheckUpdate(quiet));
      const state = appStatus?.update?.state;
      if (!quiet || state === "available") showNotice(
        state === "failed" ? L("检查更新失败", "Update check failed") : state === "available" ? L(`发现新版 v${appStatus.update.version}`, `New version v${appStatus.update.version}`) : state === "none" ? L("已是最新版本", "Up to date") : L("检查更新完成", "Update check complete"),
        state === "failed",
      );
    } catch (err) {
      applyStatus(previous);
      if (quiet) await loadStatus();
      else showNotice(L(`检查更新失败: ${err.message}`, `Update check failed: ${err.message}`), true);
    } finally {
      renderUpdates();
    }
  }

  // Bind top-level event listeners
  for (const event of ["click", "change"]) $("cli-cards").addEventListener(event, (e) => {
    S.operatedControl = e.target.closest("[data-focus-key]");
    queueMicrotask(() => { S.operatedControl = null; });
  }, true);
  bindAdvanced();

  function renderServiceStatus(serviceInfo) {
    // Service status
    const serviceBadge = $("service-badge");
    const serviceMsg = $("service-msg");

    if (!serviceInfo) {
      $("service-version").textContent = installedService?.version ? `v${installedService.version}` : "—";
      serviceBadge.hidden = true;
      serviceMsg.hidden = Boolean(installedService?.installed);
      if (typeof serviceMsg.replaceChildren === "function" && typeof document.createElement === "function") {
        const link = document.createElement("a");
        link.className = "inline-link";
        link.setAttribute("href", "#apps");
        link.textContent = L("应用页", "Apps section");
        link.addEventListener("click", (e) => {
          if (typeof S.setTab === "function") {
            e.preventDefault();
            if (typeof history?.replaceState === "function") history.replaceState(null, "", "#apps");
            S.setTab("apps");
          }
        });
        const parts = AN.LNodes
          ? AN.LNodes(["请在", link, "安装本机服务。"], ["Install the local service in the ", link, "."])
          : L(["请在", link, "安装本机服务。"], ["Install the local service in the ", link, "."]);
        serviceMsg.replaceChildren(...parts);
      } else {
        serviceMsg.textContent = L("请在应用页安装本机服务。", "Install the local service in the Apps section.");
      }
    } else {
      $("service-version").textContent = serviceInfo.version ? `v${serviceInfo.version}` : "—";
      const isServiceOutdated =
        serviceInfo.state === "outdated" ||
        (serviceInfo.version && isVersionOlder(serviceInfo.version, appStatus.version));

      if (["upgrading", "installing"].includes(serviceInfo.state)) {
        serviceBadge.hidden = false;
        serviceBadge.className = "tag upgrading";
        serviceBadge.textContent = serviceInfo.state === "installing" ? L("正在安装…", "Installing…") : L("正在升级…", "Upgrading…");
        serviceMsg.hidden = false;
        serviceMsg.textContent = L("正在从 GitHub 安装或升级本机服务，约需一分钟…", "Installing or upgrading local service from GitHub (~1 min)…");
      } else if (serviceInfo.state === "failed") {
        serviceBadge.hidden = false;
        serviceBadge.className = "tag failed";
        serviceBadge.textContent = L("升级失败", "Upgrade failed");
        serviceMsg.hidden = false;
        serviceMsg.textContent = serviceInfo.error || L("升级服务失败，请重试", "Failed to upgrade service; please try again");
      } else if (isServiceOutdated) {
        serviceBadge.hidden = false;
        serviceBadge.className = "tag outdated";
        serviceBadge.textContent = L("比 App 旧，需要升级", "Older than App; upgrade needed");
        serviceMsg.hidden = true;
      } else if (serviceInfo.state === "done") {
        serviceBadge.hidden = false;
        serviceBadge.className = "tag done";
        serviceBadge.textContent = L("安装完成", "Installed");
        serviceMsg.hidden = false;
        serviceMsg.textContent = L("服务已安装，各主管重连后使用新版本。", "Service installed. Each supervisor will use the new version after reconnecting.");
      } else {
        serviceBadge.hidden = true;
        serviceMsg.hidden = true;
      }
    }

  }

  function updateStatusPolling(isUpdating) {
    // Manage polling
    if (isUpdating && !statusPollTimer) {
      statusPollTimer = setInterval(() => isHidden() || loadStatus(), 2000);
    } else if (!isUpdating && statusPollTimer) {
      clearInterval(statusPollTimer);
      statusPollTimer = null;
    }
  }

  Object.assign(S, { loadStatus, checkIfStale, triggerCheckUpdate });
}
