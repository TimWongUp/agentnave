"use strict";

// Updating, as one flow everywhere (header button, settings, the menu's "检查更新"): check first,
// show what changed since this version, and only on "立即更新" upgrade the service, install the App
// and restart. An update already running shows its progress. The release notes are plain text set
// with textContent, never as HTML.
{
  const { h, L, load, post } = AN;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  let dialog = null;
  let running = false;
  // The check whose dialog is up; closing the dialog cancels it, and its late answer only syncs the App's status.
  let checking = null;

  // A small subset of the release notes' Markdown: "## " headings, "- " bullets, paragraphs and
  // `code`.
  function inline(text) {
    return text.split(/(`[^`]+`)/).filter(Boolean).map((part) =>
      part.startsWith("`") && part.endsWith("`") ? h("code", {}, part.slice(1, -1)) : part.replace(/\*\*/g, ""));
  }
  function notesNode(text) {
    const out = [];
    let list = null;
    for (const raw of text.split("\n")) {
      const line = raw.trim();
      if (!line) { list = null; continue; }
      if (line.startsWith("#")) {
        list = null;
        out.push(h("h4.upd-h", {}, ...inline(line.replace(/^#+\s*/, ""))));
      } else if (/^[-*] /.test(line)) {
        if (!list) out.push((list = h("ul.upd-list")));
        list.append(h("li", {}, ...inline(line.slice(2))));
      } else {
        list = null;
        out.push(h("p.upd-p", {}, ...inline(line)));
      }
    }
    return out;
  }

  let lastTitle = "";
  function show(title, body, buttons) {
    if (!dialog) {
      dialog = h("dialog.upd");
      dialog.addEventListener("cancel", (e) => { if (running) e.preventDefault(); else dropCheck(); });
      // Not dropCheck here: the user's close already did, and an exit ending late must not cancel a check reopened meanwhile.
      dialog.addEventListener("close", () => { lastTitle = ""; });
      document.body.append(dialog);
    }
    // A dialog playing its exit is still open; showing it again keeps it and plays the entrance.
    const wasOpen = dialog.open && !globalThis.ANMotion?.dialogClosing?.(dialog);
    const stageChanged = wasOpen && title !== lastTitle;
    lastTitle = title;
    const row = h("div.upd-row", {}, ...buttons.map(([label, run, primary]) => {
      const b = h(`button${primary ? ".primary" : ""}`, { type: "button" }, label);
      b.addEventListener("click", run);
      return b;
    }));
    const bodyEl = h("div.upd-body", {}, ...body);
    dialog.replaceChildren(h("h2.upd-title", {}, title), bodyEl, row);
    if (!wasOpen) {
      if (!dialog.open) dialog.showModal();
      globalThis.ANMotion?.dialogEnter?.(dialog);
    } else if (stageChanged) {
      globalThis.ANMotion?.reveal?.(bodyEl, { dy: 0, duration: "--dur-hover" });
    }
    dialog.querySelector(".primary")?.focus();
  }
  // The user closing the dialog drops its check at once, not when the exit ends, so a late answer cannot reopen it.
  function dropCheck() {
    if (checking) { checking.cancelled = true; checking = null; }
  }
  function close() {
    dropCheck();
    return globalThis.ANMotion?.dialogClose ? globalThis.ANMotion.dialogClose(dialog) : dialog?.close();
  }
  const done = (status) => window.dispatchEvent(new CustomEvent("agentnave:status", { detail: status }));

  const STEPS = [
    ["download", L("下载 App 更新包", "Download app update")],
    ["service", L("更新本机服务", "Update local service")],
    ["app", L("安装 App", "Install app")],
    ["restart", L("重启并更新 Skill", "Restart and update skills")],
  ];
  const mb = (bytes) => (bytes / 1048576).toFixed(1);
  const took = (seconds) => seconds >= 60
    ? L(`已用 ${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`, `${Math.floor(seconds / 60)}m ${seconds % 60}s elapsed`)
    : L(`已用 ${seconds} 秒`, `${seconds}s elapsed`);
  function stepList(update, elapsed, failed) {
    const at = STEPS.findIndex(([key]) => key === update.step);
    return h("ol.upd-steps", {}, ...STEPS.map(([key, label], i) => {
      if (i !== at) return h(`li.${i < at ? "done" : "todo"}`, {}, label);
      if (failed) return h("li.bad", {}, label);
      if (key !== "download") return h(`li.now${elapsed >= 3 ? ".told" : ""}`, {}, label, elapsed >= 3 && h("span.upd-detail", {}, took(elapsed)));
      const known = update.total > 0;
      const percent = known ? Math.min(100, Math.floor(update.downloaded / update.total * 100)) : 0;
      return h(`li.now${update.downloaded > 0 ? ".told" : ""}`, {}, label, update.downloaded > 0 && h("span.upd-detail", {}, known
        ? L(`${percent}%（${mb(update.downloaded)} / ${mb(update.total)} MB）`, `${percent}% (${mb(update.downloaded)} / ${mb(update.total)} MB)`)
        : L(`已下载 ${mb(update.downloaded)} MB`, `${mb(update.downloaded)} MB downloaded`)),
        known && h("div.upd-bar", {}, h("i", { style: `transform:scaleX(${(percent / 100).toFixed(4)})` })));
    }));
  }
  function progress(status) {
    const update = status.update;
    const title = L(`正在更新到 v${update.version}`, `Updating to v${update.version}`);
    // Reuse the progress bar node during download polls so scaleX interpolates smoothly.
    if (dialog?.open && lastTitle === title && update.step === "download" && update.total > 0) {
      const bar = dialog.querySelector?.(".upd-bar i");
      if (bar) {
        const percent = Math.min(100, Math.floor(update.downloaded / update.total * 100));
        bar.style.transform = `scaleX(${(percent / 100).toFixed(4)})`;
        if (update.downloaded > 0) {
          const text = L(`${percent}%（${mb(update.downloaded)} / ${mb(update.total)} MB）`, `${percent}% (${mb(update.downloaded)} / ${mb(update.total)} MB)`);
          let detail = dialog.querySelector?.(".upd-detail");
          if (detail) {
            detail.textContent = text;
          } else {
            const barWrap = bar.parentNode;
            const row = barWrap?.parentNode;
            if (row && typeof row.insertBefore === "function") {
              detail = h("span.upd-detail", {}, text);
              row.classList?.add("told");
              row.insertBefore(detail, barWrap);
            }
          }
        }
        return;
      }
    }
    show(title, [
      stepList(update, status.elapsed),
      h("p.upd-note", {}, L("更新期间已暂停新工作，已有任务仍可答复、收取或取消。", "New work is paused during update; existing tasks can still be answered, collected, or cancelled.")),
    ], []);
  }
  function serviceProgress(status) {
    show(L("正在升级本机服务", "Upgrading local service"), [
      h("p.upd-p", {}, status.elapsed >= 3
        ? L(`约需一分钟，${took(status.elapsed)}。`, `About a minute, ${took(status.elapsed)}.`)
        : L("约需一分钟。", "About a minute.")),
      h("p.upd-note", {}, L("升级前会检查未结工作，升级期间已暂停新工作。", "Unsettled work is checked first and new work is paused during upgrade.")),
    ], []);
  }

  function friendlyError(raw, fallback) {
    const text = String(raw || "").trim();
    if (!text) return fallback;
    if (/^(failed to fetch|load failed|networkerror|the internet connection appears to be offline)/i.test(text))
      return L("网络连接中断，请检查网络或代理后重试。", "Network connection failed. Please check your network or proxy and try again.");
    return text;
  }

  function blockerList(blockers) {
    if (!Array.isArray(blockers) || !blockers.length) return [];
    return [h("ul.upd-list", {}, ...blockers.map((item) => {
      const rendered = AN.i18nCodes?.updateBlocker?.(item) || { summary: item.summary || "", action: item.action || "" };
      return h("li", {}, `${rendered.summary || ""} — ${rendered.action || ""}`);
    }))];
  }

  function localizedNotes(item) {
    const lang = document.documentElement.lang.startsWith("en") ? "en" : "zh";
    const i18n = item?.notes_i18n;
    if (i18n && typeof i18n === "object") {
      const picked = typeof i18n[lang] === "string" ? i18n[lang].trim() : "";
      if (picked) return picked;
    }
    return typeof item?.notes === "string" ? item.notes : "";
  }

  function failure(update) {
    const blocked = Array.isArray(update.blockers) && update.blockers.length > 0;
    const summaryText = blocked
      ? L("存在未结工作，已暂缓更新。请先处理以下项目后再重试：", "Update deferred due to unsettled work. Resolve the items below and try again:")
      : friendlyError(update.error, L("更新失败，请稍后重试。", "Update failed. Please try again later."));
    const body = [
      ...(update.step ? [stepList(update, 0, true)] : []),
      h("p.upd-p.upd-error", {}, summaryText),
      ...blockerList(update.blockers),
    ];
    const retryAction = update.version ? () => apply(update.version, false) : () => run(true);
    show(
      blocked ? L("更新已暂缓", "Update deferred") : L("更新没有完成", "Update incomplete"),
      body,
      [[L("关闭", "Close"), close], [L("重试", "Retry"), retryAction, true]],
    );
  }

  // Report what a started update does until it ends; on a real App update the restart ends it.
  async function follow(status, serviceOnly) {
    running = true;
    const version = status.update?.version;
    try {
      for (;;) {
        done(status);
        const update = status.update;
        const service = status.service;
        if (!serviceOnly && update?.state === "failed") {
          running = false;
          if (update.step || update.blockers?.length) return failure(update);
          throw new Error(friendlyError(update.error, L("更新失败，请稍后重试。", "Update failed. Please try again later.")));
        }
        if (serviceOnly) {
          if (service?.state === "failed") {
            running = false;
            if (service.blockers?.length) {
              return show(L("服务升级已暂缓", "Service upgrade deferred"), [
                h("p.upd-p.upd-error", {}, L("存在未结工作，已暂缓升级。请先处理以下项目后再重试：", "Service upgrade deferred due to unsettled work. Resolve the items below and try again:")),
                ...blockerList(service.blockers),
              ], [[L("关闭", "Close"), close], [L("重试升级", "Retry upgrade"), () => apply(status.version, true), true]]);
            }
            throw new Error(friendlyError(service.error, L("升级本机服务失败，请稍后重试。", "Failed to upgrade local service. Please try again later.")));
          }
          if (!["upgrading", "installing"].includes(service?.state)) break;
          serviceProgress(status);
        } else if (update?.state === "installing") {
          progress(status);
        } else if (status.version === version) {
          break;
        }
        await sleep(1000);
        status = await load("/app/status");
      }
      running = false;
      // The App normally restarts before this point.
      show(serviceOnly ? L("本机服务已升级", "Local service upgraded") : L(`已更新到 v${version}`, `Updated to v${version}`), [h("p.upd-p", {}, L("服务已安装，各主管重连后使用新版本。", "Service installed. Each supervisor will use the new version after reconnecting."))], [[L("好", "OK"), close, true]]);
    } catch (error) {
      running = false;
      show(L("更新没有完成", "Update incomplete"), [
        h("p.upd-p.upd-error", {}, friendlyError(error.message, L("更新失败，当前版本不受影响，请稍后重试。", "Update failed; your current version is unaffected. Please try again later."))),
      ], [[L("关闭", "Close"), close], [L("重新检查", "Check again"), () => run(true), true]]);
    }
  }

  async function apply(version, serviceOnly) {
    running = true;
    try {
      if (serviceOnly) serviceProgress({});
      else progress({ update: { version, step: "download" } });
      const status = await post(serviceOnly ? "/app/update/apply?service=1" : "/app/update/apply");
      if (!status.started) throw new Error(L("另一项检查或更新正在进行，请稍后重试。", "Another check or update is in progress. Please try again later."));
      return follow(status, serviceOnly);
    } catch (error) {
      running = false;
      show(L("更新没有完成", "Update incomplete"), [
        h("p.upd-p.upd-error", {}, friendlyError(error.message, L("更新失败，当前版本不受影响，请稍后重试。", "Update failed; your current version is unaffected. Please try again later."))),
      ], [[L("关闭", "Close"), close], [L("重新检查", "Check again"), () => run(true), true]]);
    }
  }

  async function run(recheck = false) {
    if (running || checking) return;
    const check = checking = { cancelled: false };
    try { await runCheck(recheck, check); } finally { if (checking === check) checking = null; }
  }

  async function runCheck(recheck, check) {
    let status = null;
    if (!recheck) {
      try { status = await load("/app/status"); } catch { /* A check below reports the trouble. */ }
      const update = status?.update;
      if (update?.state === "installing") return follow(status, false);
      if (["upgrading", "installing"].includes(status?.service?.state)) return follow(status, true);
      if (update?.state === "failed" && (update.step || update.blockers?.length)) return failure(update);
      if (status?.guard?.state === "service_upgraded") {
        const targetVer = status.guard.target_version || "";
        return show(L("等待完成 App 更新", "Finish App update"), [
          h("p.upd-p.upd-error", {}, L(`本机服务已升级至 v${targetVer}，但 App 尚未完成更新，已暂停新工作。`, `Local service is upgraded to v${targetVer}, but the App update is incomplete. New work is paused.`)),
        ], [[L("稍后", "Later"), close], [L("重试更新", "Retry update"), () => run(true), true]]);
      }
    }
    // A found update, or a service upgrade that needs no network, stays if this check fails, so
    // only those may fail silently.
    const found = status?.update?.state === "available";
    const quiet = found || ["outdated", "failed"].includes(status?.service?.state);
    const reason = found
      ? L("正在确认有没有更新的版本…", "Checking for a newer version…")
      : L("正在检查最新版本…", "Checking for the latest version…");
    show(L("检查更新", "Check for updates"), [h("p.upd-p", {}, reason)], [[L("取消", "Cancel"), () => { check.cancelled = true; close(); }]]);
    try {
      status = await post(quiet ? "/app/update/check?quiet=1" : "/app/update/check");
    } catch (error) {
      if (check.cancelled) return void load("/app/status").then(done, () => {});
      return show(L("检查更新失败", "Update check failed"), [h("p.upd-p.upd-error", {}, friendlyError(error.message, L("请检查网络后重试。", "Please check your network and try again.")))], [[L("关闭", "Close"), close], [L("重试", "Retry"), () => run(true), true]]);
    }
    done(status);
    if (check.cancelled) return;
    const update = status.update;
    const service = status.service;
    if (update?.state === "installing") return follow(status, false);
    if (update?.state === "failed")
      return show(L("检查更新失败", "Update check failed"), [h("p.upd-p.upd-error", {}, friendlyError(update.error, L("请检查网络后重试。", "Please check your network and try again.")))], [[L("关闭", "Close"), close], [L("重试", "Retry"), () => run(true), true]]);
    if (update?.state === "available") {
      const items = update.notes?.items || [];
      const link = update.notes?.link;
      const notes = [
        ...(items.length
          ? items.map((item) => h("section.upd-ver", {}, h("h3.upd-v", {}, `v${item.version}`), ...notesNode(localizedNotes(item))))
          : [h("p.upd-p", {}, L("这个版本没有附带更新说明。", "No release notes included for this version."))]),
        // With items, the link covers the releases older than those the manifest carries.
        ...(link ? [h("a.upd-link", { href: link, target: "_blank", rel: "noopener" }, items.length ? L("更早版本的更新说明见 GitHub", "Older release notes on GitHub") : L("在 GitHub 查看更新说明", "View release notes on GitHub"))] : []),
      ];
      return show(L(`有新版本 v${update.version}`, `New version v${update.version}`), [
        h("p.upd-sub", {}, L(`当前 v${status.version}`, `Current v${status.version}`)),
        h("div.upd-notes", {}, ...notes),
        h("p.upd-note", {}, L("更新前仅核验当前数据根内受管任务、审批、队列与终端（其他数据根或外部未受管进程需自行确认收尾）；先升级本机服务，再安装 App 并自动重启。", "Preflight checks managed tasks, approvals, queues, and terminals under the current data root only (wrap up other data roots or unmanaged processes manually); upgrades the local service first, then installs the app and restarts.")),
      ], [[L("稍后", "Later"), close], [L("立即更新", "Update now"), () => apply(update.version, false), true]]);
    }
    if (service?.state === "failed")
      return show(
        service.blockers?.length ? L("服务升级已暂缓", "Service upgrade deferred") : L("升级本机服务失败", "Service upgrade failed"),
        [h("p.upd-p.upd-error", {}, service.blockers?.length
          ? L("存在未结工作，已暂缓升级。请先处理以下项目后再重试：", "Service upgrade deferred due to unsettled work. Resolve the items below and try again:")
          : (service.error || L("升级本机服务失败", "Failed to upgrade local service"))), ...blockerList(service.blockers)],
        [[L("关闭", "Close"), close], [L("重试升级", "Retry upgrade"), () => apply(status.version, true), true]],
      );
    if (service?.state === "outdated")
      return show(L("升级本机服务", "Upgrade local service"), [h("p.upd-p", {}, L(`本机服务 v${service.version} 比 App v${status.version} 旧。升级前会检查未结工作，请先完成答复、收取、取消或关闭终端。`, `Local service v${service.version} is older than app v${status.version}. Unsettled work is checked before upgrading.`))],
        [[L("稍后", "Later"), close], [L("升级", "Upgrade"), () => apply(status.version, true), true]]);
    show(L("已是最新版本", "Up to date"), [h("p.upd-p", {}, L(`App 与本机服务都是 v${status.version}。`, `Both app and local service are on v${status.version}.`))], [[L("好", "OK"), close, true]]);
  }
  AN.updateFlow = () => {
    if (!window.AgentNaveSettingsFrame?.navigate("/chat/?check-update")) return run();
  };
  // The tray menu's "检查更新" and the panel's retry open the main window with ?check-update.
  addEventListener("DOMContentLoaded", () => {
    const url = new URL(location.href);
    if (!url.searchParams.has("check-update")) return;
    url.searchParams.delete("check-update");
    history.replaceState(null, "", url);
    run();
  });
}
