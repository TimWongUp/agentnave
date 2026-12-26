"use strict";
{
  // Settings -> 评审: the two switches both clients share (review-settings.json, ADR-0172). A switch
  // never touched is left out of the file: `auto_depth` then shows what the seat table's picker says
  // and `prefer_different_family` is on. A save sends only the switches just changed, through the
  // page's runner (autosave.js). advanced.js draws them with the seats, into the card skills.js builds.

  const S = AN.settings ||= {};
  const { $, L, el, showNotice } = S;
  let saved = null; // The document as saved; null until read.
  let fileError = null; // review-settings.json is damaged: told above, nothing to switch.
  let readError = null; // Why the first reading failed.
  let draft = {}; // Switches changed and not saved yet.

  const seats = () => window.AgentNaveSeats;
  const picked = (key) => draft[key] ?? saved?.[key];
  const changed = () => Object.keys(draft).length > 0;

  async function load() {
    try {
      const data = await S.readSettled(async () => {
        const response = await fetch("/app/review-settings", { cache: "no-store" });
        if (!response.ok) throw new Error(L(`读取失败（${response.status}）`, `Load failed (${response.status})`));
        return response.json();
      });
      fileError = data.error || null;
      saved = data.document || null;
      readError = null;
    } catch (error) {
      readError = L(`无法读取评审开关：${error.message}`, `Failed to load the review switches: ${error.message}`);
      showNotice(readError, true);
    }
    render();
    S.renderRules?.();
  }

  async function save() {
    const sent = draft;
    const data = await S.postJson("/app/review-settings", sent).catch((error) => {
      if (error.status === 409) void load(); // The file was damaged since: tell it above, once this save ends.
      throw error;
    });
    saved = data.document || { ...saved, ...sent };
    // A switch turned again meanwhile waits for the next pass.
    draft = Object.fromEntries(Object.entries(draft).filter(([key, on]) => sent[key] !== on));
    return data;
  }

  function set(key, on) {
    draft = { ...draft, [key]: on };
    render();
    S.advancedEdited();
  }

  // What keeps 自动选 from working, with a way to where it is set up. The seat table matters only
  // while the switch follows it.
  function autoProblem(on) {
    if (picked("auto_depth") === undefined && seats()?.tableError?.()) return [L("工位表读取出错", "Seat table unreadable"), L("去查看", "View"), "orchestration"];
    if (on && !seats()?.modelConfigured?.()) return [L("决策模型未配置", "Decision model not set up"), L("去配置", "Set up"), "decision"];
    return null;
  }

  function autoRow() {
    const on = picked("auto_depth") ?? seats()?.picker?.() === "decision";
    const row = S.switchRow("review/auto-depth", on, (value) => set("auto_depth", value), L("决策模型自动选", "Decision model picks depth"),
      L("由决策模型决定免审、快审、标准或深审，只发送改动标题、说明和文件增删行数；你点名评审或深度时照你说的做。关闭时由主管判断。没动过时跟随「谁来挑工位」。",
        "The decision model picks no review, quick, standard or deep from the change’s title, description and per-file line counts only; a review or depth you name is done as you say. Off: the supervisor decides. Until changed, it follows “Who picks seats”."));
    const problem = autoProblem(on);
    if (!problem) return row;
    const [text, label, target] = problem;
    const input = row.children[1];
    return el("div", { className: "s-row" }, row.children[0], el("div", { className: "s-control" }, input,
      el("span", { className: "s-muted is-bad", role: "status" }, text),
      el("button", { type: "button", dataset: { focusKey: "review/auto-depth/setup" }, onClick: () => { location.hash = target; } }, label)));
  }

  function render() {
    const box = $("review-switches");
    if (!box) return;
    const focusKey = document.activeElement?.dataset?.focusKey;
    box.hidden = Boolean(fileError);
    if (fileError) return box.replaceChildren();
    if (!saved || !seats()?.read?.()) {
      const error = readError || seats()?.readError?.();
      return box.replaceChildren(el("div", { className: "s-row is-stack" },
        el("span", { className: `s-muted${error ? " is-bad" : ""}`, role: "status" }, error || L("正在读取…", "Loading…"))));
    }
    box.replaceChildren(autoRow(),
      S.switchRow("review/different-family", picked("prefer_different_family") ?? true, (value) => set("prefer_different_family", value), L("优先不同模型系列", "Prefer a different model family"),
        L("评审先用与实现者不同系列的可用候选，没有才用同系列，并写进评审记录。关闭后严格按候选顺序。你点名的模型不受影响。",
          "Reviews go to an available candidate of another model family than the implementer’s first; a same-family review is noted in the review record. Off: strictly in candidate order. Models you name are not affected.")));
    if (focusKey) box.querySelector?.(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
  }

  const alerts = (alert) => [fileError && alert(L("评审开关配置（review-settings.json）有错误，暂时不能保存", "Review switches config (review-settings.json) has errors and cannot be saved"),
    L(`${fileError}。请修复数据目录里的这个文件（删除会恢复初始设置）后重新打开设置。`, `${fileError}. Fix this file in the data folder (deleting it resets both switches), then reopen Settings.`))];

  S.addSaveSection({
    name: "review-switches", label: L("评审开关", "Review switches"), save,
    due: changed, draft: () => [draft], revert: () => { draft = {}; },
  });

  window.AgentNaveReviewSwitches = { load, render, changed, alerts, discard: () => { draft = {}; } };
}
