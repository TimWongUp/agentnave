"use strict";
// The menu bar panel's decision-model strip (ADR-0150 §5), shown while any boss dispatches by the
// decision model: two lines, the two newest things it did, seat picks and scoring tasks by when
// they started. Each stays live in place; a new one slides in at the bottom and pushes the older
// one up. A click opens that view of the scoring page.
{
  const { h, L, href } = AN;
  const Logic = window.SeatPickLogic;
  const strip = document.getElementById("decision");
  const reel = document.getElementById("decision-reel");
  const PACE_MS = 1500;
  const SLIDE_MS = 450;
  let timer = 0, seq = 0, keys = [];

  const cli = provider => AN.cliName(provider);
  const modelMark = (source, model) => (window.Avatars ? Avatars.create("model", source, model, "decision-logo") : h("span.decision-logo"));

  function pickParts(record, now) {
    if (Logic.live(record, now)) {
      return ["running", [modelMark(record.decider?.source, record.decider?.model),
        h("b", {}, Logic.deciderName(record.decider) || L("决策模型", "Decision model")), h("span.decision-note", {}, L("打分中…", "scoring…"))]];
    }
    if (record.outcome !== "picked") {
      const why = Logic.ended(record, now) ? L("没有结果", "No result")
        : record.outcome === "failed" ? L("决策模型出错", "Decision model failed") : L("没有可用工位", "No seat available");
      return [record.outcome === "failed" ? "failed" : "none", [h("span.decision-note", {}, why)]];
    }
    const first = Logic.pickedCandidate(record);
    const label = Logic.pickedLabel(record, L);
    return ["picked", [h("b", { title: record.picked }, label),
      ...(first ? [AN.hostTile(first.provider), h("span.decision-who", {}, Logic.who(first, cli)), h("code", {}, Logic.modelText(first))] : [])]];
  }

  const SCORE_STATUS = () => ({ finished: L("已完成", "done"), cancelled: L("已取消", "cancelled"), interrupted: L("已中断", "interrupted"), error: L("出错", "failed") });
  function scoreParts(task) {
    const running = task.status === "running";
    const tone = running ? "running" : task.status === "error" ? "failed" : "done";
    return [tone, [modelMark(task.source?.provider, task.source?.model), h("b", {}, task.source?.model || ""),
      h("span.decision-count", {}, `${task.completed}/${task.total}`),
      h("span.decision-note", {}, running ? L("打分中…", "scoring…") : SCORE_STATUS()[task.status] || task.status)]];
  }

  function scoreTitle(task) {
    if (task?.title) return task.title;
    const at = Date.parse(task?.created_at);
    return [Number.isFinite(at) ? Logic.stamp(at) : "", task?.source?.model].filter(Boolean).join(" · ");
  }

  // The newest two, the newer at the bottom; a scoring task counts from when it was created.
  function newest(picks, tasks, now) {
    const items = [
      ...(picks || []).map(record => ({ key: `pick:${record.id}`, at: record.at, kind: "pick", page: "picks", parts: pickParts(record, now), title: record.task || "" })),
      ...(tasks || []).map(task => ({ key: `score:${task.score_id}`, at: Date.parse(task.created_at) || 0, kind: "score", page: "score", parts: scoreParts(task), title: scoreTitle(task) })),
    ];
    return items.sort((a, b) => b.at - a.at).slice(0, 2).reverse();
  }
  function line(item) {
    const [tone, kids] = item.parts;
    const node = h("a.decision-line", { href: href("/score/"), title: item.title, "data-tone": tone, "data-key": item.key },
      h("span.decision-label", {}, item.kind === "pick" ? L("选位", "Seat") : L("打分", "Score")), h("span.decision-body", {}, ...kids));
    node.addEventListener("click", () => {
      try { localStorage.setItem("agentnave.score.page", item.page); } catch { /* the page opens on its last view */ }
    });
    return node;
  }

  function render(items) {
    // A slide still under way ends first, so the old top line is the one still showing.
    if (reel.children.length > keys.length) reel.replaceChildren(...[...reel.children].slice(1));
    const next = items.map(item => item.key);
    // One new item at the bottom: draw it under the old two and slide them up by one line.
    const pushed = next.length === 2 && keys.length === 2 && next[0] === keys[1] && next[1] !== keys[1]
      && !AN.isHidden() && !window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    keys = next;
    if (!pushed) {
      reel.classList.toggle("sliding", false);
      reel.replaceChildren(...items.map(line));
      return;
    }
    reel.classList.toggle("sliding", false);
    reel.replaceChildren(reel.children[0] || h("span"), ...items.map(line));
    void reel.offsetWidth;
    reel.classList.toggle("sliding", true);
    setTimeout(() => {
      if (keys !== next) return;
      reel.classList.toggle("sliding", false);
      reel.replaceChildren(...[...reel.children].slice(1));
    }, SLIDE_MS);
  }

  async function load() {
    clearTimeout(timer);
    const mine = ++seq;
    try {
      const [picks, scores] = await Promise.all([AN.load("/app/seat-picks"), AN.load("/app/scores")]);
      if (mine !== seq) return;
      const items = picks.decision_mode ? newest(picks.records, scores.tasks, Date.now()) : [];
      strip.hidden = !items.length;
      const sig = JSON.stringify(items.map(item => [item.key, item.title, item.parts[0], item.parts[1].map(kid => kid.textContent)]));
      if (!strip.hidden && sig !== strip.dataset.sig) {
        strip.dataset.sig = sig;
        render(items);
      }
    } catch { /* The strip keeps the last answer; the next look tries again. */ }
    if (!AN.isHidden()) timer = setTimeout(load, PACE_MS);
  }

  AN.onVisibility(() => { if (AN.isHidden()) clearTimeout(timer); else load(); });
  load();
}
