"use strict";
{
  // The meeting row of Settings -> 编排与工位: how many sit in a meeting and who. A seat (and each of
  // its fallbacks) is a CLI with an optional account; without `pinned` it follows what 应用 sets for
  // meetings, so nothing is stored twice, and with it it runs that model and effort (ADR-0166).
  // advanced.js owns the document; the generic seat rows (seatBlock) draw the fallbacks.

  const S = AN.settings ||= {};
  const { L, el, PROVIDER_NAMES, slot, nativeDefault, cliEffort, savedEffort, sceneEffort, effortLevels, hasModel, sameModel, modelKey, modelText, modelChoice, outOfPool, unlisted } = S;

  const COUNTS = [2, 3, 4, 5, 6];
  const MODES = ["meetings", "split"];
  const expanded = new Set(); // Whether the row is open, kept in memory.

  const defaultCount = () => S.orchestration?.presets?.meeting_parts?.default_count ?? 3;
  const trimSeats = (seats) => {
    const list = [...seats];
    while (list.length && !list.at(-1)) list.pop();
    return list;
  };
  // A choice as this page saves it. A model or effort an older file left beside the CLI is dropped.
  const choiceOf = (choice) => (choice?.provider ? {
    provider: choice.provider,
    ...(choice.account ? { account: choice.account } : {}),
    ...(choice.pinned?.model ? { pinned: choice.pinned } : {}),
  } : null);
  const seatOf = (seat) => S.withFallbacks(choiceOf(seat), (seat?.fallbacks || []).map(choiceOf).filter(Boolean));
  const meetingOf = (doc) => ({
    count: doc?.meeting?.count ?? defaultCount(),
    seats: trimSeats(doc?.meeting?.seats || []).map((seat) => (seat?.provider ? seatOf(seat) : null)),
  });
  const choiceKnown = (choice) => Boolean(choice && PROVIDER_NAMES[choice.provider] && (!choice.account || S.accountLabel(choice.account)));

  // The meeting line of the rules, from the same parts the rules file uses.
  function meetingLine(doc) {
    const parts = S.orchestration?.presets?.meeting_parts;
    if (!parts || !doc?.meeting) return "";
    const { count, seats } = meetingOf(doc);
    const configured = seats.slice(0, count).filter((seat) => seat && [seat, ...(seat.fallbacks || [])].some(choiceKnown)).length;
    const template = !configured ? parts.none : configured === count ? parts.all : parts.some;
    return template.replace("{count}", String(count));
  }

  // ---- one choice ----

  // Two choices of a seat differ by CLI, account or pinned model; following the App is a choice too.
  const choiceKey = ({ provider, account, pinned }) => `${provider}\u0000${account || ""}\u0000${pinned?.model ? modelKey(provider, pinned.model) : ""}`;
  // The models a meeting may run on a CLI: its pool, or the list an older file kept for meetings.
  function modelsOf(provider) {
    const allowed = slot("discussion", provider).allowed;
    const models = S.seatModels(provider);
    return allowed ? models.filter((model) => hasModel(provider, allowed, model)) : models;
  }
  function pin(provider, account, model) {
    const effort = savedEffort(provider, model, sceneEffort("discussion", provider, model));
    return { provider, ...(account ? { account } : {}), pinned: { model, ...(effort ? { effort } : {}) } };
  }
  // The first free way to run a CLI account: following the App, else a model not taken yet.
  function freeChoice(provider, account, taken) {
    if (!modelsOf(provider).length) return null;
    const follow = { provider, ...(account ? { account } : {}) };
    if (!taken.has(choiceKey(follow))) return follow;
    const model = modelsOf(provider).find((one) => !taken.has(choiceKey({ ...follow, pinned: { model: one } })));
    return model ? pin(provider, account, model) : null;
  }
  // What the CLI runs in a meeting now, as the service resolves it.
  function followed(provider) {
    const current = slot("discussion", provider);
    const model = current.enabled ? current.model || (current.allowed ? "" : nativeDefault(provider).model) || "" : "";
    return { model, effort: model ? current.effort || cliEffort(provider, model) || "" : "" };
  }
  const pinIssue = ({ provider, pinned }) => Boolean(pinned?.model) && (outOfPool(provider, pinned.model) || unlisted(provider, pinned.model));

  // The model and effort selects of a seat's choice; advanced.js puts the CLI select before them.
  function modelSelects({ key, name, modelLabel, seat, taken, onSet, select }) {
    const model = `${key}/model`, effort = `${key}/effort`, effortLabel = L(`${name}的思考档位`, `Effort for ${name}`);
    if (!seat) return [];
    const { provider, account, pinned, fallbacks } = seat;
    const base = { provider, ...(account ? { account } : {}) };
    const set = (choice) => onSet(S.withFallbacks(choice, fallbacks));
    const app = followed(provider);
    const appModel = app.model && modelText(provider, app.model);
    const follow = appModel ? L(`跟随应用（${appModel}）`, `Follow app (${appModel})`) : L("跟随应用", "Follow app");
    const models = modelsOf(provider);
    const shown = pinned && (S.findModel(provider, models, pinned.model) ?? pinned.model);
    const missing = pinned && !hasModel(provider, models, pinned.model);
    const levels = pinned ? [...effortLevels(provider, pinned.model)] : [];
    if (pinned?.effort && !levels.includes(pinned.effort)) levels.push(pinned.effort);
    return [
      select(model, modelLabel, shown || "", [
        ["", follow, Boolean(pinned) && taken.has(choiceKey(base))],
        ...(missing ? [[shown, L(`${modelText(provider, shown)}（不在可用模型里）`, `${modelText(provider, shown)} (not available)`), true]] : []),
        ...models.map((one) => [one, modelChoice(provider, one), taken.has(choiceKey({ ...base, pinned: { model: one } })) && !(pinned && sameModel(provider, one, pinned.model))]),
      ], (next) => set(next ? pin(provider, account, next) : base)),
      select(effort, effortLabel, pinned?.effort || "",
        !pinned ? [["", app.effort || "—"]] : levels.length ? [...(pinned.effort ? [] : [["", L("默认", "Default")]]), ...levels.map((level) => [level, level])] : [["", "—"]],
        (next) => set({ ...base, pinned: { ...pinned, effort: next } }), !pinned || !levels.length),
    ];
  }

  // ---- the row ----

  // Count and seats are saved together; no seat picked at the default count leaves the key out.
  // A smaller count drops the seats past it.
  function setMeeting({ count = meetingOf(S.orchestrationShown()).count, seats = meetingOf(S.orchestrationShown()).seats }) {
    const kept = trimSeats(seats.slice(0, count));
    S.setOption("meeting", kept.length ? { count, seats: kept } : count === defaultCount() ? undefined : { count });
  }
  function setMeetingSeat(index, seat) {
    const { count, seats } = meetingOf(S.orchestrationShown());
    setMeeting({ seats: Array.from({ length: count }, (_, i) => (i === index ? seat : seats[i] ?? null)) });
  }

  const seatName = (index) => L(`席位 ${index + 1}`, `Seat ${index + 1}`);
  // "3 人 · Pi · Claude Code（Opus 5.5）· 其余自动"
  function summaryOf({ count, seats }) {
    const named = seats.slice(0, count).filter(Boolean).map(({ provider, pinned }) => {
      const cli = PROVIDER_NAMES[provider] || provider;
      return pinned ? L(`${cli}（${modelText(provider, pinned.model)}）`, `${cli} (${modelText(provider, pinned.model)})`) : cli;
    });
    const rest = named.length === count ? [] : [named.length ? L("其余自动", "others automatic") : L("成员自动挑选", "members picked automatically")];
    const seatCount = AN.plural
      ? AN.plural(count, "{count} 人", "{count} seat", "{count} seats")
      : L(`${count} 人`, count === 1 ? "1 seat" : `${count} seats`);
    return [seatCount, ...named, ...rest].join(" · ");
  }

  function bodyRows({ count, seats }) {
    const label = L("开会人数", "Meeting size");
    const sizes = el("div", { className: "segment-control", role: "radiogroup", "aria-label": label },
      ...COUNTS.map((n) => el("button", {
        type: "button", className: `segment-btn${n === count ? " active" : ""}`, role: "radio", dataset: { focusKey: `meeting/count/${n}` },
        "aria-checked": String(n === count), onClick: () => setMeeting({ count: n }),
      }, String(n))));
    return [
      el("div", { className: "s-row is-sub" }, el("span", { className: "s-label" }, label), sizes),
      ...(S.membersReady() ? Array.from({ length: count }, (_, i) =>
        S.seatRow(`meeting/${i}`, seatName(i), seatName(i), seats[i] ?? null, (seat) => setMeetingSeat(i, seat), L("自动", "Auto"), "discussion", true))
        : [S.readingRow()]),
    ];
  }

  function renderMeetingSettings(preset, editable) {
    const box = S.$("orchestration-meeting");
    box.hidden = !MODES.includes(preset) || !editable || !S.orchestration.presets?.meeting_parts;
    if (box.hidden) return box.replaceChildren();
    const focusKey = document.activeElement?.dataset?.focusKey;
    const meeting = meetingOf(S.orchestrationShown());
    box.replaceChildren(S.seatRowItem({
      cid: "meeting", focusPrefix: "meeting", name: L("会议", "Meetings"),
      tip: L("席位选「自动」时，由服务从可开会的应用里补齐。模型默认跟随「应用」里的开会设置；你在对话里点名的成员和模型优先。", "A seat on “Auto” is filled from the apps that may join meetings. Models follow the meeting settings in Apps by default; members and models you name in chat come first."),
      summary: summaryOf(meeting),
      status: S.membersReady() ? S.summarizeCardHealth(meeting.seats.slice(0, meeting.count).map((seat, i) => {
        const picks = seat ? [seat, ...(seat.fallbacks || [])] : [];
        return { label: seatName(i), total: picks.length, broken: picks.filter((pick) => S.seatPickIssue(pick, "discussion")).length };
      })) : null,
      renderBody: () => bodyRows(meeting),
    }, expanded, () => S.renderOrchestration()));
    if (focusKey) box.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
  }

  S.meetings = { MODES, meetingOf, meetingLine, choiceKey, freeChoice, modelSelects, pinIssue, renderMeetingSettings, expanded };
}
