"use strict";
// The menu bar panel's seat-pick strip (ADR-0150 §5): the newest pick only, live: the decision
// model while it scores, then the seat it picked and the model sent first. A click opens the full
// stage on the scoring page. Read-only, like the stage itself.
{
  const { h, L, href } = AN;
  const Logic = window.SeatPickLogic;
  const strip = document.getElementById("pick");
  const body = document.getElementById("pick-body");
  const PACE_MS = 1500;
  let timer = 0, seq = 0, shownKey = null;

  const cli = provider => AN.cliName(provider);
  // The model's own logo when the decision model is still scoring; the CLI's mark once picked.
  const deciderMark = decider => (decider && window.Avatars ? Avatars.create("model", decider.source, decider.model, "pick-logo") : h("span.pick-logo"));

  function parts(record, now) {
    if (Logic.live(record, now)) {
      return ["running", [deciderMark(record.decider), h("b", {}, Logic.deciderName(record.decider) || L("决策模型", "Decision model")),
        h("span.pick-note", {}, L("打分中…", "scoring…"))]];
    }
    if (record.outcome !== "picked") {
      const why = Logic.ended(record, now) ? L("没有结果", "No result")
        : record.outcome === "failed" ? L("决策模型出错", "Decision model failed") : L("没有可用工位", "No seat available");
      return [record.outcome === "failed" ? "failed" : "none", [h("span.pick-note", {}, why)]];
    }
    const seat = Logic.pickedSeat(record);
    const first = Logic.pickedCandidate(record);
    const label = [seat?.kind === "image" ? L("生图", "Image") : seat?.name || record.picked, seat ? Logic.tier(seat, L) : ""].filter(Boolean).join(" · ");
    return ["picked", [h("b", { title: record.picked }, label),
      ...(first ? [AN.hostTile(first.provider), h("span.pick-who", {}, Logic.who(first, cli)), h("code", {}, Logic.modelText(first))] : [])]];
  }

  function render(data) {
    const record = data?.records?.[0];
    strip.hidden = !record;
    if (!record) return;
    const now = Date.now();
    const [tone, kids] = parts(record, now);
    const key = `${record.id}|${tone}|${Math.floor(now / 60e3)}`;
    if (key === shownKey) return;
    const fresh = shownKey !== null && !shownKey.startsWith(`${record.id}|${tone}|`);
    shownKey = key;
    body.replaceChildren(...kids);
    strip.dataset.tone = tone;
    strip.title = record.task || "";
    if (fresh) { strip.classList.remove("fresh"); void strip.offsetWidth; strip.classList.add("fresh"); }
  }

  async function load() {
    clearTimeout(timer);
    const mine = ++seq;
    try {
      const data = await AN.load("/app/seat-picks");
      if (mine === seq) render(data);
    } catch { /* The strip keeps the last answer; the next look tries again. */ }
    if (!AN.isHidden()) timer = setTimeout(load, PACE_MS);
  }

  strip.addEventListener("click", () => {
    try { localStorage.setItem("agentnave.score.page", "picks"); } catch { /* the page opens on its last view */ }
  });
  strip.setAttribute("href", href("/score/"));
  AN.onVisibility(() => { if (AN.isHidden()) clearTimeout(timer); else load(); });
  load();
}
