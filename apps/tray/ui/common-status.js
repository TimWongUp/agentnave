"use strict";

// The window header's update button: always there as an icon, so nothing beside it moves. It
// marks an update that is ready, spins while one runs and ticks after one finished. A click with
// something to show (an update, an upgrade, one running or one that failed) opens the update flow;
// with nothing known it checks in the background and only the icon answers.
(function () {
  const { h, L, load, post } = AN;
  const end = document.querySelector("header.bar .bar-end");
  if (!end) return;
  // Glyphs, like the theme switch beside it.
  const GLYPHS = { check: "↻", busy: "↻", available: "↑", updated: "✓", failed: "!" };
  const glyph = h("span", { "aria-hidden": "true" });
  const button = h("button.bar-update", { type: "button" }, glyph);
  end.prepend(button);
  let status = null;
  // Every status that lands takes the next number; a read that started before it and ends after is stale and dropped.
  let statusSeq = 0;
  let checking = false; // a background check started by a click
  let note = null; // {kind, title}: what that check answered, shown on the icon for a moment
  const draw = kind => { if (glyph.textContent !== GLYPHS[kind]) glyph.textContent = GLYPHS[kind]; };
  function percent(update) {
    return update?.step === "download" && update.total > 0 ? ` ${Math.min(100, Math.floor(update.downloaded / update.total * 100))}%` : "";
  }
  function render() {
    button.hidden = Boolean(status?.dogfood);
    const update = status?.update?.state;
    const service = status?.service?.state;
    const busy = update === "installing" || ["upgrading", "installing"].includes(service);
    const found = update === "available" || service === "outdated";
    const updated = !busy && !found && status?.updated;
    const told = !busy && !found && !checking && note;
    const kind = busy || checking ? "busy" : found ? "available" : told ? note.kind : updated ? "updated" : "check";
    draw(kind);
    button.dataset.state = kind;
    button.title = checking && !busy ? L("正在检查更新…", "Checking for updates…")
      : told ? (typeof note.title === "function" ? note.title() : note.title)
      : busy ? L(`更新中${percent(status.update) || "…"}`, `Updating${percent(status.update) || "…"}`)
      : update === "available" ? L(`可更新到 v${status.update.version}`, `Update to v${status.update.version}`)
      : found ? L("可升级本机服务", "Service upgrade available")
      : updated ? L(`已更新到 v${status.updated}`, `Updated to v${status.updated}`)
      : L("检查更新", "Check for updates");
    button.setAttribute("aria-label", button.title);
  }
  render();
  async function refresh() {
    if (AN.isHidden ? AN.isHidden() : document.hidden) return;
    const seq = ++statusSeq;
    let answer;
    try { answer = await load("/app/status"); } catch { return; }
    // A newer status landed while this read was in flight; its answer is older news.
    if (seq !== statusSeq) return;
    status = answer;
    render();
    window.dispatchEvent(new CustomEvent("agentnave:status", { detail: status }));
  }
  // Fast only while an update runs, which another window may have started.
  const busyNow = () => status?.update?.state === "installing" || ["upgrading", "installing"].includes(status?.service?.state);
  async function tick() {
    await refresh();
    setTimeout(tick, busyNow() ? 1000 : 60000);
  }
  // An update, an upgrade, one in progress or an install that stopped: the flow has something to show.
  function actionable() {
    const update = status?.update, service = status?.service?.state;
    return ["available", "installing"].includes(update?.state) || (update?.state === "failed" && update.step)
      || ["outdated", "upgrading", "installing", "failed"].includes(service);
  }
  async function checkQuietly() {
    if (checking) return;
    checking = true;
    note = null;
    render();
    let failure = null;
    let unreachable = false;
    try {
      const answer = await post("/app/update/check");
      status = answer;
      statusSeq++;
      // A silent check this one waited for restores the earlier state when it fails; only this says so.
      if (answer.update?.state === "failed") failure = answer.update.error || "";
      else if (answer.check_answered === false) unreachable = true;
      window.dispatchEvent(new CustomEvent("agentnave:status", { detail: answer }));
    } catch (error) { failure = error.message || ""; }
    checking = false;
    if (failure !== null || unreachable) {
      note = {
        kind: "failed",
        title: () => {
          const msg = unreachable ? L("没有连上更新源", "could not reach the update source") : failure;
          return L(`检查更新失败${msg ? `：${msg}` : ""}`, `Update check failed${msg ? `: ${msg}` : ""}`);
        },
      };
    }
    // A check still running after the wait has told nothing yet; the regular refresh picks up its result.
    else if (!actionable() && status.update?.state !== "checking") {
      const ver = status.version;
      note = { kind: "updated", title: () => L(`已是最新版本 v${ver}`, `Up to date: v${ver}`) };
    }
    render();
    const shown = note;
    if (shown) setTimeout(() => { if (note === shown) { note = null; render(); } }, 6000);
  }
  button.addEventListener("click", () => {
    if (status?.dogfood) return;
    if (!actionable()) checkQuietly();
    else AN.updateFlow();
  });
  // The settings page and the update flow read the status themselves; reuse what they got.
  addEventListener("agentnave:status", ({ detail }) => {
    if (detail === status) return;
    status = detail;
    statusSeq++;
    render();
  });
  addEventListener("agentnave:language", render);
  (AN.onVisibility || ((fn) => document.addEventListener("visibilitychange", fn)))(refresh);
  // After every deferred script has initialized.
  addEventListener("DOMContentLoaded", tick);
})();

// The brand's N lets its dot drip when the pointer comes over it, as the menu bar icon does on a
// click; once started it plays to the end.
for (const brand of document.querySelectorAll(".brand")) {
  brand.addEventListener("mouseenter", () => {
    const mark = brand.querySelector(".mark");
    if (!mark || mark.classList.contains("drip") || window.ANAppearance.reducedMotion.matches) return;
    mark.classList.add("drip");
    mark.querySelector(".drop").addEventListener("animationend", () => mark.classList.remove("drip"), { once: true });
  });
}
