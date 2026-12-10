"use strict";
// The menu bar panel's decision-model strip (ADR-0150 §5), shown while any boss dispatches by the
// decision model: two lines that take turns, the newest seat pick and the newest scoring task,
// each live. A line still running holds the strip; a click opens that view of the scoring page.
{
  const { h, L, href } = AN;
  const Logic = window.SeatPickLogic;
  const strip = document.getElementById("decision");
  const lines = { pick: document.getElementById("decision-pick"), score: document.getElementById("decision-score") };
  const PACE_MS = 1500;
  const TURN_MS = 4000;
  let timer = 0, seq = 0, turn = 0, shown = "pick";
  const keys = { pick: null, score: null };
  const busy = { pick: false, score: false };

  const cli = provider => AN.cliName(provider);
  const modelMark = (source, model) => (window.Avatars ? Avatars.create("model", source, model, "decision-logo") : h("span.decision-logo"));

  function pickParts(record, now) {
    if (!record) return ["none", [h("span.decision-note", {}, L("还没有选位", "No picks yet"))]];
    if (Logic.live(record, now)) {
      return ["running", [modelMark(record.decider?.source, record.decider?.model),
        h("b", {}, Logic.deciderName(record.decider) || L("决策模型", "Decision model")), h("span.decision-note", {}, L("打分中…", "scoring…"))]];
    }
    if (record.outcome !== "picked") {
      const why = Logic.ended(record, now) ? L("没有结果", "No result")
        : record.outcome === "failed" ? L("决策模型出错", "Decision model failed") : L("没有可用工位", "No seat available");
      return [record.outcome === "failed" ? "failed" : "none", [h("span.decision-note", {}, why)]];
    }
    const seat = Logic.pickedSeat(record);
    const first = Logic.pickedCandidate(record);
    const label = [seat?.kind === "image" ? L("生图", "Image") : seat?.name || record.picked, seat ? Logic.tier(seat, L) : ""].filter(Boolean).join(" · ");
    return ["picked", [h("b", { title: record.picked }, label),
      ...(first ? [AN.hostTile(first.provider), h("span.decision-who", {}, Logic.who(first, cli)), h("code", {}, Logic.modelText(first))] : [])]];
  }

  const SCORE_STATUS = () => ({ finished: L("已完成", "done"), cancelled: L("已取消", "cancelled"), interrupted: L("已中断", "interrupted"), error: L("出错", "failed") });
  function scoreParts(task) {
    if (!task) return ["none", [h("span.decision-note", {}, L("还没有打分", "No scoring yet"))]];
    const running = task.status === "running";
    const tone = running ? "running" : task.status === "error" ? "failed" : "done";
    return [tone, [modelMark(task.source?.provider, task.source?.model), h("b", {}, task.source?.model || ""),
      h("span.decision-count", {}, `${task.completed}/${task.total}`),
      h("span.decision-note", {}, running ? L("打分中…", "scoring…") : SCORE_STATUS()[task.status] || task.status)]];
  }

  // Redraws a line whose text moved (a task's progress) and says whether it is news: another pick
  // or task, or a new state of it, which brings the line up.
  const drawn = { pick: null, score: null };
  function fill(kind, [tone, kids], key, text) {
    busy[kind] = tone === "running";
    if (drawn[kind] !== text) {
      drawn[kind] = text;
      document.getElementById(`decision-${kind}-body`).replaceChildren(...kids);
      lines[kind].dataset.tone = tone;
    }
    if (keys[kind] === key) return false;
    const news = keys[kind] !== null;
    keys[kind] = key;
    return news;
  }

  // Lines take turns; one still running holds the strip, and a line that just changed comes up.
  function show(kind) {
    shown = kind;
    strip.dataset.shown = kind;
  }

  async function load() {
    clearTimeout(timer);
    const mine = ++seq;
    try {
      const [picks, scores] = await Promise.all([AN.load("/app/seat-picks"), AN.load("/app/scores")]);
      if (mine !== seq) return;
      strip.hidden = !picks.decision_mode;
      if (!strip.hidden) {
        const now = Date.now();
        const record = picks.records?.[0] || null;
        const task = (scores.tasks || []).find(each => each.status === "running") || scores.tasks?.[0] || null;
        const pickTone = pickParts(record, now);
        const scoreTone = scoreParts(task);
        const pickNew = fill("pick", pickTone, `${record?.id}|${pickTone[0]}`, `${record?.id}|${pickTone[0]}|${Math.floor(now / 60e3)}`);
        const scoreNew = fill("score", scoreTone, `${task?.score_id}|${task?.status}`, `${task?.score_id}|${task?.status}|${task?.completed}`);
        if (pickNew || scoreNew) { show(pickNew ? "pick" : "score"); turn = 0; }
        else if (busy.pick !== busy.score) show(busy.pick ? "pick" : "score");
        else if ((turn += PACE_MS) >= TURN_MS) { show(shown === "pick" ? "score" : "pick"); turn = 0; }
      }
    } catch { /* The strip keeps the last answer; the next look tries again. */ }
    if (!AN.isHidden()) timer = setTimeout(load, PACE_MS);
  }

  for (const [kind, page] of [["pick", "picks"], ["score", "score"]]) {
    lines[kind].setAttribute("href", href("/score/"));
    lines[kind].addEventListener("click", () => {
      try { localStorage.setItem("agentnave.score.page", page); } catch { /* the page opens on its last view */ }
    });
  }
  show("pick");
  AN.onVisibility(() => { if (AN.isHidden()) clearTimeout(timer); else load(); });
  load();
}
