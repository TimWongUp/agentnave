"use strict";
// Pure helpers of the seat-pick view (ADR-0150 §5): how one record of the service's seat-picks/
// files reads as text. Nothing here touches the page or the network.
window.SeatPickLogic = (() => {
  const pad = value => String(value).padStart(2, "0");
  const number = value => (typeof value === "number" && Number.isFinite(value) ? value : null);

  // Local month-day and time, as the scoring page writes its task times.
  function stamp(ms) {
    if (number(ms) == null) return "";
    const date = new Date(ms);
    return `${date.getMonth() + 1}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
  }
  const resetLabel = (ms, L) => (number(ms) == null ? "" : L(`${stamp(ms)} 恢复`, `back ${stamp(ms)}`));

  // A blocked candidate's reason; when the record carries the reset time, the reason's own UTC
  // "until …" tail gives way to the local time shown next to it.
  function reasonText(reason, resetsAt) {
    const text = String(reason || "").trim();
    return number(resetsAt) == null ? text : text.replace(/\s+until\s+\S+$/i, "");
  }
  const blockedText = (candidate, L) =>
    [reasonText(candidate.reason, candidate.resets_at) || L("不可用", "unavailable"), resetLabel(candidate.resets_at, L)].filter(Boolean).join(" · ");

  // A T3 instance names itself; otherwise the CLI (as `cli` spells it) and the account, if not the default.
  const candidateName = (candidate, cli = name => name) =>
    [candidate.instance || [cli(candidate.provider), candidate.account].filter(Boolean).join("·"), candidate.model, candidate.effort].filter(Boolean).join(" · ") || "—";
  const deciderName = decider => (decider ? [decider.source, decider.model].filter(Boolean).join(" · ") : "");
  const pickedSeat = record => (record.picked ? (record.seats || []).find(seat => seat.id === record.picked) || null : null);
  const pickedCandidate = record => (pickedSeat(record)?.candidates || []).find(candidate => candidate.status === "first") || null;

  // Ordered seats for display: picked seat first (if any), then the rest by probability descending,
  // preserving configured order when probabilities tie or are absent.
  function orderedSeats(record) {
    const seats = record?.seats || [];
    const prob = seat => (typeof seat?.probability === "number" && Number.isFinite(seat.probability) ? seat.probability : -1);
    return seats
      .map((seat, index) => ({ seat, index, picked: Boolean(record?.picked && seat?.id === record.picked) }))
      .sort((a, b) => Number(b.picked) - Number(a.picked) || prob(b.seat) - prob(a.seat) || a.index - b.index)
      .map(item => item.seat);
  }

  // The seats shown while collapsed, in display order: the picked seat, the next `others` seats,
  // and any further seat that had a candidate skipped.
  function visibleSeats(seats, record, others) {
    let kept = 0;
    return seats.filter(seat => {
      if (record?.picked && seat.id === record.picked) return true;
      if (kept < others) { kept += 1; return true; }
      return (seat.candidates || []).some(candidate => candidate.status === "skipped");
    });
  }

  // Rerouted when the picked seat has at least one skipped candidate ordered before its first candidate.
  function rerouted(record) {
    if (record?.outcome !== "picked") return false;
    const candidates = pickedSeat(record)?.candidates || [];
    const first = candidates.findIndex(candidate => candidate.status === "first");
    return first > 0 && candidates.slice(0, first).some(candidate => candidate.status === "skipped");
  }

  // "How this one was picked" (seats go by the id the boss sees in its receipt): what decided, then each blocked candidate (○), then the pick (●)
  // or what went wrong (✕). Kinds: info, skip, pick, fail.
  function steps(record, L, cli) {
    const out = [];
    const seats = record.seats || [];
    if (record.decider) {
      out.push({
        kind: "info",
        text: seats.length
          ? L(`${deciderName(record.decider)} 给 ${seats.length} 个工位打分`, `${deciderName(record.decider)} scored ${seats.length} seats`)
          : L(`调用 ${deciderName(record.decider)}`, `Called ${deciderName(record.decider)}`),
      });
    } else if (record.outcome === "picked") {
      out.push({ kind: "info", text: L("只有一个可用工位，未调用决策模型", "Only one seat was usable; no decision model was called") });
    } else if (record.outcome === "unavailable") {
      out.push({ kind: "info", text: L("没有可用工位，未调用决策模型", "No seat was usable; no decision model was called") });
    }
    const skipLines = list => list.filter(candidate => candidate.status === "skipped").map(candidate => ({ kind: "skip", text: `${candidateName(candidate, cli)}${L("：", ": ")}${blockedText(candidate, L)}` }));
    if (record.outcome === "picked") {
      const seat = pickedSeat(record), first = pickedCandidate(record);
      out.push(...skipLines(seat?.candidates || []));
      out.push({ kind: "pick", text: L(`选中 ${record.picked}${first ? ` · ${candidateName(first, cli)}` : ""}`, `Picked ${record.picked}${first ? ` · ${candidateName(first, cli)}` : ""}`) });
    } else if (record.outcome === "unavailable") {
      for (const seat of orderedSeats(record)) out.push(...skipLines(seat.candidates || []).map(step => ({ ...step, text: `${seat.id} · ${step.text}` })));
      out.push({ kind: "fail", text: L("没有可用的候选", "No candidate was available") });
    } else {
      out.push({ kind: "fail", text: L("决策模型调用失败", "The decision model call failed"), raw: [record.error?.code, record.error?.message].filter(Boolean).join(": ") || null });
    }
    return out;
  }

  return { stamp, resetLabel, reasonText, blockedText, candidateName, deciderName, pickedSeat, pickedCandidate, orderedSeats, visibleSeats, rerouted, steps };
})();
