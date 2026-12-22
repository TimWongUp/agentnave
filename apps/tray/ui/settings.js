"use strict";
{
  const S = AN.settings ||= {};
  const {
    $, L, discardAdvanced, el, loadMembers, loadStatus, probeWhenStale, refreshDetection,
    setTab, triggerCheckUpdate, unsaved
  } = S;
  Object.assign(S, { renderLeaveConfirm, confirmLeave });
  const OLD_TABS = { "#hosts": "apps", "#members": "apps", "#voice-settings": "voice", "#updates": "about", "#skills": "advanced", "#scorer": "decision" }; // Preserve old links.
  const tabFromHash = () => OLD_TABS[location.hash] || (["apps", "general", "bots", "decision", "memory", "orchestration", "avatars", "voice", "storage", "advanced", "about"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "apps");
  window.addEventListener("hashchange", () => setTab(tabFromHash()));
  setTab(tabFromHash());

  const refreshBtn = $("refresh-apps") || $("refresh-detection");
  refreshBtn?.addEventListener("click", () => {
    if (typeof S.refreshAllApps === "function") void S.refreshAllApps();
    else void refreshDetection();
  });
  window.addEventListener("focus", probeWhenStale);
  document.addEventListener("visibilitychange", probeWhenStale);
  $("max-running").addEventListener("change", () => { void S.saveLimitImmediate?.(); });

  $("btn-check-update").addEventListener("click", () => triggerCheckUpdate());
  // Updating goes through the shared dialog: it shows what changed first and then the progress.
  $("btn-apply-update").addEventListener("click", () => AN.updateFlow());
  $("btn-retry-update").addEventListener("click", () => AN.updateFlow());

  let leaveDialog = null;
  function closeLeaveDialog() {
    if (!leaveDialog) return;
    const dialog = leaveDialog;
    leaveDialog = null;
    if (dialog.open && globalThis.ANMotion?.dialogClose) return globalThis.ANMotion.dialogClose(dialog, () => { dialog.open = false; dialog.remove?.(); });
    if (dialog.open) dialog.close?.();
    dialog.open = false;
    dialog.remove?.();
  }

  function discardAllLeaveChanges() {
    S.dirty = false;
    S.discardMembersDraft?.();
    window.AgentNaveVoiceSettings?.discardDrafts?.();
    window.AgentNaveDecision?.discard?.();
    window.AgentNaveSeats?.discardKeyDraft?.();
    window.AgentNaveBotsSettings?.discardDrafts?.();
    discardAdvanced();
  }

  function proceedLeaveTarget() {
    const target = S.leaveTarget;
    S.leaveTarget = null;
    discardAllLeaveChanges();
    closeLeaveDialog();
    for (const id of ["advanced-leave-confirm", "decision-leave-confirm"]) {
      const box = $(id);
      if (box) {
        box.hidden = true;
        box.replaceChildren();
      }
    }
    if (typeof target === "function") target();
    else if (!window.AgentNaveSettingsFrame?.navigate(target)) location.href = target;
  }

  function renderInlineLeaveConfirm(box, show) {
    if (!box) return;
    box.hidden = !show;
    if (!show) box.replaceChildren();
    else if (!box.childElementCount) {
      const stay = el("button", { type: "button", onClick: () => { S.leaveTarget = null; renderLeaveConfirm(); } }, L("继续编辑", "Keep editing"));
      box.replaceChildren(
        el("p", {}, L("有未保存的修改，离开设置页会丢失这些修改。", "You have unsaved changes. Leaving Settings will discard them.")),
        el("div", { className: "btn-group" }, stay,
          el("button", { type: "button", className: "danger", onClick: proceedLeaveTarget }, L("放弃修改并离开", "Discard and leave"))));
      stay.focus({ preventScroll: true });
    }
  }

  // The app's web view does not show beforeunload prompts, so hold back in-app navigation.
  function renderLeaveConfirm() {
    const showAdvanced = Boolean(S.leaveTarget) && S.advancedChanges().length > 0 && ["orchestration", "advanced"].includes(S.currentTab);
    const showDecision = Boolean(S.leaveTarget) && !showAdvanced && Boolean(window.AgentNaveDecision?.changed?.()) && S.currentTab === "decision";
    renderInlineLeaveConfirm($("advanced-leave-confirm"), showAdvanced);
    renderInlineLeaveConfirm($("decision-leave-confirm"), showDecision);
    const showDialog = Boolean(S.leaveTarget) && !showAdvanced && !showDecision;
    if (!showDialog) {
      closeLeaveDialog();
      return;
    }
    if (leaveDialog) return;
    const stay = el("button", { type: "button", onClick: () => { S.leaveTarget = null; renderLeaveConfirm(); } }, L("继续编辑", "Keep editing"));
    const leave = el("button", { type: "button", className: "danger", onClick: proceedLeaveTarget }, L("放弃修改并离开", "Discard and leave"));
    const body = S.busy
      ? L("正在保存设置，现在离开可能会丢失未完成的修改。", "Settings are still saving. Leaving now may lose unfinished changes.")
      : L("有未保存的修改或草稿，离开设置页会丢失这些内容。", "You have unsaved changes or drafts. Leaving Settings will discard them.");
    leaveDialog = el("dialog", { className: "upd leave-dialog", "aria-label": L("离开设置页", "Leave settings") },
      el("h2", { className: "upd-title" }, L("离开设置页", "Leave settings")),
      el("p", { className: "upd-p" }, body),
      el("div", { className: "upd-row" }, stay, leave));
    leaveDialog.addEventListener("cancel", (e) => {
      e.preventDefault();
      S.leaveTarget = null;
      renderLeaveConfirm();
    });
    document.body?.appendChild?.(leaveDialog);
    if (typeof leaveDialog.showModal === "function") { leaveDialog.showModal(); globalThis.ANMotion?.dialogEnter?.(leaveDialog); }
    else leaveDialog.open = true;
    stay.focus?.({ preventScroll: true });
  }
  function confirmLeave(target) {
    if (!(unsaved() || S.busy)) return false;
    S.leaveTarget = target;
    // The confirmation sits in the save bar of the page holding the edits when advanced changes exist.
    if (S.advancedChanges().length > 0) {
      const tab = ["orchestration", "advanced"].includes(S.currentTab) ? S.currentTab
        : (S.orchestrationChanged() || window.AgentNaveSeats?.changed() || window.AgentNaveT3Seats?.seatsChanged()) ? "orchestration" : "advanced";
      if (S.currentTab !== tab) {
        setTab(tab);
        history.replaceState(null, "", `#${tab}`);
      }
    } else if (window.AgentNaveDecision?.changed?.() && S.currentTab !== "decision") {
      setTab("decision");
      history.replaceState(null, "", "#decision");
    }
    renderLeaveConfirm();
    return true;
  }
  document.querySelector("header.bar").addEventListener("click", (e) => {
    const link = e.target.closest("a[href]");
    // The settings link points at this page; following it would reload and drop the edits.
    if (link?.getAttribute("href") === "/settings/") return e.preventDefault();
    if (link && confirmLeave(link.href)) e.preventDefault();
  }, true);

  window.addEventListener("beforeunload", (e) => {
    if (unsaved() || S.busy) {
      e.preventDefault();
      e.returnValue = "";
    }
  });

  // Initialize: show the cached detection at once, then re-probe for newly added models.
  loadMembers().then(() => refreshDetection(true));
  loadStatus();

  // The role tag and one-line explanation under the boss, employees and Bot page titles.
  for (const node of document.querySelectorAll("[data-role]")) node.replaceWith(AN.roleTag(node.dataset.role));
  for (const node of document.querySelectorAll("[data-role-note]")) node.textContent = AN.ROLES[node.dataset.roleNote].note;

  // Model names: short (without the routing prefix) or full; shared with every window.
  (function () {
    const buttons = { short: document.getElementById("model-names-short"), full: document.getElementById("model-names-full") };
    function show() {
      const full = AN.fullModelNames();
      for (const [key, button] of Object.entries(buttons)) {
        const on = (key === "full") === full;
        button.classList.toggle("active", on);
        button.setAttribute("aria-checked", on ? "true" : "false");
      }
      document.getElementById("model-names-example").setAttribute("aria-label", full
        ? L("显示原始 ID，如 claude-opus-5-5、opencode-go/deepseek-v4.1-flash", "Shows the raw ID, as in claude-opus-5-5 or opencode-go/deepseek-v4.1-flash")
        : L("显示易读的名字，如 Opus 5.5、DeepSeek V4.1 Flash", "Shows readable names, as in Opus 5.5 or DeepSeek V4.1 Flash"));
    }
    for (const [key, button] of Object.entries(buttons))
      button.addEventListener("click", () => { AN.setFullModelNames(key === "full"); show(); });
    show();
    // Another window (or the embedded frame's parent) may change it; the cards in view are drawn again.
    window.addEventListener("agentnave:model-names", () => {
      show();
      if (!$("pane-apps")?.hidden) S.renderCards();
      if (!$("pane-advanced").hidden || !$("pane-orchestration").hidden) { S.renderReviewSeats(); S.renderOrchestration(); }
    });
  })();
}
