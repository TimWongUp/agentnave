"use strict";
{
  // Settings -> 评审规则 and 编排与工位: Skills, orchestration and review seats. Viewing and picking
  // only change the drafts here; nothing is written until 保存设置. Sections save independently, so
  // one that fails stays unsaved for another try while the others land.

  const S = AN.settings ||= {};
  const {
    $, PROVIDERS, PROVIDER_NAMES, SCENE_IDS, apiGetReviewSlots, apiPostMembers, apiPostOrchestration, apiPostReviewSlots, bossMode, withModes, cliEffort, configurationErrors,
    confirmScenes, effortLevels, el, findModel, getAllModelIds, hasModel, isRestricted, known, listedPool, modelKey, modelChoice, modelText,
    nativeDefault, outOfPool, sameJson, sameModel, savedEffort, sceneEffort, settingTip, showNotice, slot, unlisted
  } = S;
  // Orchestration lives in orchestration.json: the rules text each boss gets, by mode (`apps`, with
  // `preset` for rows without one, and bosses connected later), the user's own text and the modes'
  // switches. The seats, which groups are on and who picks a seat live in the seat table
  // (seats.js, ADR-0155); the seat fields an older App kept in orchestration.json are passed back as
  // read. The App writes the modes into the connected boss apps' global rules. The rules files are
  // listed one row per file with every app that reads it.
  const ORCHESTRATION_EFFECTS = {
    off: AN.L("不写入全局规则，boss 按自己的习惯派发。", "Does not write global rules; the boss dispatches in its own way."),
    meetings: AN.L("写入所选 boss 的全局规则：boss 只用 AgentNave 会议室，不私聊派活；是否主动开会由下方开关决定。", "Writes to selected bosses' global rules: the boss only uses AgentNave meeting rooms and does not delegate privately; the switch below controls whether it may call meetings on its own."),
    split: AN.L("写入所选 boss 的全局规则：boss 未被点名也会把活派给已开启的角色，会用到它们的额度；并行写入与是否主动开会由下方开关决定。", "Writes to selected bosses' global rules: even when not named, the boss delegates to the roles turned on, using their quota; the switches below control parallel writes and whether it may call meetings on its own."),
    custom: AN.L("写入你自己的规则，起始内容是选自定义前的档位。", "Writes your own rules, starting from the preset selected before Custom."),
  };
  // Medium is optional: a group without it leaves the row unset and its rules line without it.
  const DIFFICULTIES = [["easy", AN.L("简单", "Easy")], ["medium", AN.L("中等", "Medium")], ["hard", AN.L("困难", "Hard")]];
  const ROLE_ACCESS = { read: AN.L("只读", "Read-only"), write: AN.L("可写", "Writable") };
  const SEAT_UNSET = AN.L("未配置", "Not configured");
  const orchestrationSeat = (doc, role, difficulty) => difficulty ? doc[role]?.[difficulty] : doc[role];
  const ORCHESTRATION_NAMES = { off: AN.L("关闭", "Off"), meetings: AN.L("只开会", "Meetings only"), split: AN.L("分工协作", "Split"), custom: AN.L("自定义", "Custom") };
  let orchestration = null; // { document, error, presets, roles, files, bosses } from GET /app/orchestration: what is saved.
  let orchestrationDraft = null; // The document as picked, without the custom text, which the editor holds.
  let orchestrationView = "off"; // The mode being looked at; looking changes nothing.
  let ruleOpenError = null; // { path, message }: why a rules file did not open, shown on its row.
  let customTouched = false; // Typed into the editor, so its text is saved even with no boss on it yet.
  const expandedRoles = new Set();
  const orchestrationShown = () => orchestrationDraft || orchestration?.document;
  // The groups and the image seat as the seat table holds them, in the shape the role rows edit.
  const seatsModule = () => window.AgentNaveSeats;
  const seatView = () => seatsModule()?.view?.() || {};
  const setSeatView = (next) => seatsModule()?.setView?.(next);
  const pickerOf = () => seatsModule()?.picker?.() || "boss";
  // The sentences that differ by who picks, and seat="auto" a picker of the boss's leaves unread.
  const AUTO_RESIDUE = /seat`?\s*(?:=|用|:)\s*["'`]?auto\b/i;
  // Whether a mode sends work to the orchestration seats; off and meetings-only never do.
  const usesSeats = (mode) => Boolean(mode) && mode !== "off" && mode !== "meetings";
  // The default meeting line from `meeting: { count, seats? }`, built from the same parts the rules file
  // uses; a seat left empty is one the boss picks. A seat is its CLI alone: the model and effort come
  // from 员工 when the meeting runs, so an older seat's saved ones are ignored.
  const MEETING_COUNTS = [2, 3, 4, 5, 6];
  const MEETING_MODES = ["meetings", "split"];
  const meetingDefaultCount = () => orchestration?.presets?.meeting_parts?.default_count ?? 3;
  const trimSeats = (seats) => {
    const list = [...seats];
    while (list.length && !list.at(-1)) list.pop();
    return list;
  };
  const meetingChoice = (choice) => (choice?.provider ? { provider: choice.provider, ...(choice.account ? { account: choice.account } : {}) } : null);
  const meetingSeat = (seat) => {
    const base = meetingChoice(seat);
    if (!base) return null;
    const fallbacks = (seat.fallbacks || []).map(meetingChoice).filter(Boolean);
    return fallbacks.length ? { ...base, fallbacks } : base;
  };
  const meetingOf = (doc) => ({
    count: doc?.meeting?.count ?? meetingDefaultCount(),
    seats: trimSeats(doc?.meeting?.seats || []).map(meetingSeat),
  });
  const meetingLive = (doc) => Boolean(doc) && [doc.preset, ...Object.values(doc.apps || {})].some((mode) => MEETING_MODES.includes(mode));
  const meetingChoiceKnown = (choice) => Boolean(choice && PROVIDER_NAMES[choice.provider] && (!choice.account || accountLabel(choice.account)));
  function meetingLine(doc) {
    const parts = orchestration?.presets?.meeting_parts;
    if (!parts || !doc?.meeting) return "";
    const { count, seats } = meetingOf(doc);
    const configured = seats.slice(0, count).filter((seat) =>
      Boolean(seat) && [seat, ...(seat.fallbacks || [])].some(meetingChoiceKnown)
    ).length;
    const template = !configured ? parts.none : configured === count ? parts.all : parts.some;
    return template.replace("{count}", String(count));
  }
  const usesCustom = (doc) => doc?.preset === "custom" || Object.values(doc?.apps || {}).includes("custom");
  // The fixed catalog, or nothing from a page that was not given one: its roles are then left as saved.
  const roleCatalog = () => orchestration?.roles || [];
  const roleName = (role) => AN.L(role.name_zh, role.name_en);
  const seatPresets = () => orchestration?.seat_presets || [];
  // A role's rules line, which names its medium seat once one is picked.
  const roleSection = (presets, doc, group) =>
    (doc?.[group]?.medium ? presets.role_sections_medium?.[group] : null) ?? presets.role_sections?.[group] ?? "";
  // A document without the list keeps the groups from before the switches.
  const enabledGroups = (doc) => doc?.enabled_roles ?? roleCatalog().filter((role) => role.legacy_enabled).map((role) => role.group);
  function orchestrationWanted() {
    const wanted = orchestrationShown();
    if (usesCustom(wanted) || customTouched) return { ...wanted, custom: $("custom-text").value };
    return typeof wanted.custom === "string" ? { ...wanted, custom: customRoleText(wanted.custom) } : wanted;
  }
  // The custom text with the generated role and image lines of the seat table, and our dispatch
  // sentences in the wording of whoever picks the seats; the user's own lines stay as typed.
  function customRoleText(text, doc = seatView(), picker = pickerOf()) {
    const presets = orchestration?.presets || {};
    const sections = [...Object.values(presets.role_sections || {}), ...Object.values(presets.role_sections_medium || {})];
    const generated = new Set([...sections, presets.image_generation || ""].flatMap((section) => section.split("\n").filter(Boolean)));
    const swap = (line) => specialistLines(line, picker);
    const base = text.split("\n").filter((line) => !generated.has(line.replace(/\r$/, ""))).map(swap).join("\n").trimEnd();
    const enabled = enabledGroups(doc);
    return [base, ...roleCatalog().filter((role) => enabled.includes(role.group)).map((role) => roleSection(presets, doc, role.group)), doc.image_generation ? presets.image_generation || "" : ""].join("");
  }
  // Lines of the custom text still asking for seat="auto" while the boss picks: nothing reads them.
  const autoResidue = (text) => (pickerOf() === "boss" ? text.split("\n").filter((line) => AUTO_RESIDUE.test(line)) : []);
  const orchestrationChanged = () => {
    if (!orchestration || orchestration.error) return false;
    const saved = orchestration.document;
    const baseline = typeof saved.custom === "string" ? { ...saved, custom: customRoleText(saved.custom) } : saved;
    return !sameJson(orchestrationWanted(), baseline);
  };
  // The mode the page opens on: one the saved document uses, else the default.
  function savedView() {
    const modes = orchestration.bosses.map((boss) => bossMode(orchestration.document, boss));
    return modes.find((mode) => mode !== "off") || orchestration.document.preset;
  }

  async function loadOrchestration() {
    try {
      const response = await fetch("/app/orchestration", { cache: "no-store" });
      if (!response.ok) throw new Error(AN.L(`读取失败（${response.status}）`, `Load failed (${response.status})`));
      const loaded = await response.json();
      // Asked once the answer is in: an edit made while it was on its way stays.
      const keep = orchestrationChanged();
      // A file error while an unsaved draft stands keeps the last good baseline, so the draft survives the next good load.
      if (!(loaded.error && keep)) orchestration = loaded;
      if (loaded.error) showNotice(AN.L(`${loaded.error}；请先修复或删除这个文件`, `${loaded.error}; fix or delete this file first`), true);
      if (!keep) {
        orchestrationDraft = null;
        customTouched = false;
        $("custom-text").value = typeof orchestration.document.custom === "string"
          ? customRoleText(orchestration.document.custom) : "";
        orchestrationView = savedView();
      }
    } catch (error) {
      // Only a page that never loaded has no baseline; otherwise the last good one keeps tracking the draft.
      showNotice(AN.L(`无法读取编排设置：${error.message}`, `Failed to load orchestration settings: ${error.message}`), true);
    }
    // The seat table draws inside this page, so it is read once the page has its role catalog.
    await seatsModule()?.load();
    renderOrchestration();
    window.AgentNaveT3Seats?.load();
    // Review seats depend on whether any boss orchestrates.
    renderReviewSeats();
    renderAdvancedBar();
    // Cards name the seats their pool left out.
    S.renderCards();
  }

  async function saveOrchestration() {
    const wanted = orchestrationWanted();
    const data = await apiPostOrchestration(wanted);
    orchestration.document = wanted;
    orchestration.files = data.files;
    orchestration.bosses = data.bosses;
    orchestrationDraft = null;
    customTouched = false;
    // The choice is saved even when a rules file could not take it; the list below shows which one.
    const failed = data.failures || [];
    if (failed.length) throw new Error(AN.L(`已保存，但 ${failed.map((f) => `${f.path}（${f.error}）`).join("、")} 未能写入`, `Saved, but failed to write ${failed.map((f) => `${f.path} (${f.error})`).join(", ")}`));
  }

  // The T3 sections the draft would add in a mode while some CLI is selected for T3 Code; split
  // work and custom text take the decision model's while it picks the seats.
  const t3Key = (mode) => (pickerOf() === "decision" && (mode === "split" || mode === "custom") ? "decision" : mode);
  function t3Sections(presets, mode) {
    const t3 = window.AgentNaveT3Seats;
    if (!t3?.enabled?.() || !presets?.t3?.[mode]) return "";
    return (t3.bosses?.() || []).length ? presets.t3[mode] : "";
  }

  // The rules as the draft would write them: the mode's text, then the lines of the roles turned on
  // in catalog order, then the image line, with T3 sectioning when T3 orchestration is on.
  function specialistLines(text, picker = pickerOf()) {
    const presets = orchestration?.presets || {};
    const active = presets.has_configured_bots !== false && orchestrationShown()?.auto_specialists !== false;
    const target = (active ? presets.picker_lines : presets.named_picker_lines)?.[picker];
    if (!target) return text;
    for (const variants of [presets.picker_lines, presets.named_picker_lines]) {
      for (const lines of Object.values(variants || {})) {
        lines.forEach((line, i) => { if (target[i]) text = text.replaceAll(line, target[i]); });
      }
    }
    return text;
  }

  function orchestrationPresetText(mode, includeT3 = true) {
    const presets = orchestration?.presets;
    const decision = pickerOf() === "decision";
    const t3Suffix = includeT3 ? t3Sections(presets, t3Key(mode)) : "";
    const t3On = Boolean(t3Suffix);
    const nonT3Heading = t3On ? (presets.non_t3_heading || "") : "";
    if (mode === "custom") return t3Suffix ? specialistLines(t3Suffix.trim()) : undefined;
    const text = presets?.[mode];
    if (!text) return text;
    const shown = orchestrationShown();
    if (mode === "meetings") {
      const { head, tail, meetings_asked = "", meetings_own = "" } = presets.meetings_parts || {};
      return head == null ? text : head + (shown?.meetings_options?.meetings ? meetings_own : meetings_asked) + meetingLine(shown) + tail;
    }
    const parts = mode === "split" ? (decision ? presets.decision_parts : presets.split_parts) : null;
    let base;
    if (parts) {
      const options = shown?.split_options;
      base = parts.base
        + (options?.parallel_writes ? parts.parallel_writes_own : parts.parallel_writes_asked)
        + (parts.checks || "")
        + (options?.meetings ? parts.meetings_own : parts.meetings_asked)
        + meetingLine(shown)
        + nonT3Heading
        + (parts.tail || "");
      if (shown?.lead_only && presets.lead) base = base.replace(presets.lead.asked, presets.lead.always);
      if (shown?.boss_core && presets.core) base = base.replace(presets.core.asked, presets.core.always);
    } else {
      base = presets.role_base?.[mode] ?? text.replace(presets.image_generation || "", "");
    }
    // The decision model is sent the seats itself: no group lines and no image line.
    if (decision && mode === "split") return specialistLines(base + t3Suffix);
    const seats = seatView();
    const enabled = enabledGroups(seats);
    const sections = roleCatalog().filter((role) => enabled.includes(role.group))
      .map((role) => roleSection(presets, seats, role.group));
    const image = presets.image_generation || "";
    return specialistLines([base, ...sections, seats.image_generation ? image : ""].join("") + t3Suffix);
  }

  function renderOrchestrationText() {
    const text = orchestrationPresetText(orchestrationView);
    const textFold = $("orchestration-text-fold");
    if (textFold) textFold.hidden = !text;
    $("orchestration-text").hidden = !text;
    $("orchestration-text").textContent = text || "";
  }

  function viewMode(mode) {
    const editor = $("custom-text");
    // The editor starts from the mode the user leaves; never copy the appended T3 suffix into it.
    if (mode === "custom" && !editor.value.trim()) {
      editor.value = orchestrationPresetText(orchestrationView === "off" ? "split" : orchestrationView, false) || "";
    }
    orchestrationView = mode;
    renderOrchestration();
    renderAdvancedBar();
  }

  function setBossMode(boss, mode) {
    const shown = orchestrationShown();
    orchestrationDraft = withModes(shown, shown.preset, Object.fromEntries(boss.keys.map((key) => [key, mode])));
    renderOrchestration();
    advancedEdited();
  }

  // Rows keep the mode they had when the default for later bosses moves.
  function setDefaultMode(mode) {
    const shown = orchestrationShown();
    const modes = Object.fromEntries(orchestration.bosses.flatMap((boss) => boss.keys.map((key) => [key, bossMode(shown, boss)])));
    orchestrationDraft = withModes(shown, mode, modes);
    renderOrchestration();
    advancedEdited();
  }

  // In the mode being looked at, a boss on it can be taken off (to 关闭), any other brought onto it.
  function modeChip(key, label, tile, mode, savedMode, onSet) {
    const on = mode === orchestrationView;
    const b = el("button", {
      type: "button", className: tile ? "skill-chip" : "skill-chip no-tile", dataset: { focusKey: key, pending: String(mode !== savedMode) },
      "aria-pressed": String(on), disabled: Boolean(orchestration.error),
    }, tile, label,
      mode !== savedMode ? el("small", {}, AN.L("待保存", "Unsaved")) : !on && mode !== "off" ? el("small", {}, AN.L(`现用${ORCHESTRATION_NAMES[mode]}`, `Using ${ORCHESTRATION_NAMES[mode]}`)) : null);
    b.addEventListener("click", () => {
      if (!on) onSet(orchestrationView);
      else if (mode !== "off") onSet("off");
    });
    return b;
  }

  function renderBossChips() {
    const box = $("orchestration-bosses");
    if (!orchestration) return box.replaceChildren();
    const focusKey = document.activeElement?.dataset?.focusKey;
    const shown = orchestrationShown();
    const saved = orchestration.document;
    box.replaceChildren(...orchestration.bosses.map((boss) => modeChip(`boss/${boss.keys[0]}`, boss.labels.join(AN.L("、", ", ")),
      AN.hostTile ? AN.hostTile(boss.mark, boss.labels[0]) : null,
      bossMode(shown, boss), bossMode(saved, boss), (mode) => setBossMode(boss, mode))),
    modeChip("boss/later", AN.L("之后新接入的 boss", "Future connected bosses"), null, shown.preset, saved.preset, setDefaultMode));
    if (focusKey) box.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
  }

  // The boss page saves a boss's choice for its own kind of CLI by itself; both the saved document
  // and a pending draft take it, so saving this page later keeps it.
  function adoptHostCli(hostCli) {
    const apply = (doc) => {
      if (!doc) return doc;
      const { host_cli: _, ...rest } = doc;
      return Object.keys(hostCli).length ? { ...rest, host_cli: hostCli } : rest;
    };
    if (orchestration?.document) orchestration.document = apply(orchestration.document);
    orchestrationDraft = apply(orchestrationDraft);
  }
  window.addEventListener("agentnave:host-cli", (event) => adoptHostCli(event.detail));

  // A group seat of the seat table.
  function setOrchestrationSeat(role, difficulty, seat) {
    const shown = seatView();
    const value = { ...(shown[role] || {}) };
    if (seat) value[difficulty] = seat;
    else delete value[difficulty];
    const next = { ...shown, [role]: value };
    if (!Object.keys(value).length) delete next[role];
    setSeatView(next);
  }

  // A group turned off keeps its seats, out of use until it is turned on again.
  function setRoleEnabled(group, on) {
    const enabled = new Set(enabledGroups(seatView()));
    if (on) enabled.add(group);
    else enabled.delete(group);
    setSeatView({ ...seatView(), enabled_roles: roleCatalog().map((role) => role.group).filter((key) => enabled.has(key)) });
  }

  // Bosses on a saved mode dispatch through the seats, each boss by its own row.
  // The employees' scene hint names them, so the page needs no paragraph of its own.
  function taskScopeNote() {
    const on = orchestration && !orchestration.error
      ? orchestration.bosses.filter((boss) => usesSeats(bossMode(orchestration.document, boss))) : [];
    const names = on.flatMap((boss) => boss.labels).join(AN.L("、", ", "));
    return on.length ? AN.L(`${names} 已启用编排，用“编排”里的工位派活；单独干活只提供给未启用编排的 boss。`, `${names} use orchestration and dispatch through the seats in Orchestration; solo tasks are offered only to bosses without orchestration.`) : "";
  }

  function seatRow(group, label, name, seat, onSet, unset = SEAT_UNSET, scene = "task", sub = false, weighted = false) {
    return seatBlock(el("div", { className: `s-row${sub ? " is-sub" : ""}` },
      el("span", { className: "s-label" }, label),
      el("div", { className: "s-seat" }, ...seatSelects(group, name, seat, onSet, unset, undefined, scene))), group, name, seat, onSet, scene, weighted);
  }
  // Task seats draw their candidates by weight while the seat table's random switch is on.
  const randomTiers = () => Boolean(seatsModule()?.randomCandidates?.());

  // A switch put back to what is saved restores the saved form of its key, so an explicit default is no edit.
  function setOption(key, matchesSaved, plain) {
    const saved = orchestration.document;
    const { [key]: _, ...rest } = orchestrationShown();
    const next = matchesSaved && Object.hasOwn(saved, key) ? saved[key] : plain;
    orchestrationDraft = next === undefined ? rest : { ...rest, [key]: next };
    renderOrchestration();
    advancedEdited();
  }

  // Whether the boss may call meetings without being asked in meetings-only mode (off by default).
  const meetingsOnlyOn = (doc) => doc.meetings_options?.meetings === true;
  const setMeetingsOnly = (on) => setOption("meetings_options", on === meetingsOnlyOn(orchestration.document), on ? { meetings: true } : undefined);

  // Split work's two "who does it" switches, which say opposite things: the boss hands out all the
  // work (lead_only), or writes the core itself (boss_core). Turning one on turns the other off.
  function setWhoDoesIt(key, on) {
    const other = key === "lead_only" ? "boss_core" : "lead_only";
    if (on && orchestrationShown()[other] === true) {
      const { [other]: _, ...rest } = orchestrationShown();
      orchestrationDraft = Object.hasOwn(orchestration.document, other) && orchestration.document[other] !== true
        ? { ...rest, [other]: orchestration.document[other] } : rest;
    }
    setOption(key, on === (orchestration.document[key] === true), on ? true : undefined);
  }

  // Split work's own two switches, both off by default, saved as the ones that are on, whoever picks the seats.
  const dispatchOptionOn = (doc, preset, field) => doc[`${preset}_options`]?.[field] === true;
  function setDispatchOption(preset, field, on) {
    const key = `${preset}_options`;
    const onlyOn = (options) => Object.fromEntries(Object.entries(options || {}).filter(([, value]) => value === true));
    const next = onlyOn({ ...orchestrationShown()[key], [field]: on });
    setOption(key, sameJson(next, onlyOn(orchestration.document[key])), Object.keys(next).length ? next : undefined);
  }

  // A switch lives in the control column; its words and hint are the row's label.
  function switchRow(focusKey, checked, onChange, label, tip, sub = false) {
    const id = `switch-${focusKey.replace(/[^\w-]/g, "-")}`;
    return el("div", { className: `s-row${sub ? " is-sub" : ""}` },
      el("label", { className: "s-label", htmlFor: id }, label, tip ? settingTip(tip) : null),
      el("input", { type: "checkbox", id, className: "switch-input", dataset: { focusKey }, checked, onChange: (e) => onChange(e.target.checked) }));
  }

  function renderSplitOptions(preset, editable) {
    const box = $("orchestration-split");
    box.hidden = !["meetings", "split"].includes(preset) || !editable;
    if (box.hidden) return box.replaceChildren();
    const shown = orchestrationShown();
    const meetingsTip = AN.L("打开后遇到有实质取舍或分歧的问题，boss 会自己召集几个员工开会讨论再定，会用到他们的额度；关闭时只在你要求时开会。", "On: when a choice has real trade-offs or disagreement, the boss calls a few employees into a meeting before deciding, using their quota. Off: meetings happen only when you ask.");
    if (preset === "meetings") {
      box.replaceChildren(switchRow("meetings/meetings", meetingsOnlyOn(shown), setMeetingsOnly, AN.L("boss 可主动开会", "Boss may call meetings"), meetingsTip));
      return;
    }
    box.replaceChildren(
      switchRow(`${preset}/parallel-writes`, dispatchOptionOn(shown, preset, "parallel_writes"), (on) => setDispatchOption(preset, "parallel_writes", on),
        AN.L("并行写入由 boss 判断", "Boss decides on parallel writes"),
        AN.L("打开后，计划确认后互不依赖的写入任务（含 boss 自己改文件）由 boss 决定是否同时进行；关闭时须你对当前任务指明，否则一次只进行一个。", "On: once the plan is confirmed, the boss decides whether independent write tasks, its own edits included, run at the same time. Off: they run one at a time unless you say so for the task.")),
      switchRow(`${preset}/meetings`, dispatchOptionOn(shown, preset, "meetings"), (on) => setDispatchOption(preset, "meetings", on),
        AN.L("有分歧时主动开会", "Hold meetings on trade-offs"), meetingsTip),
      switchRow("lead-only", shown.lead_only === true, (on) => setWhoDoesIt("lead_only", on), AN.L("boss 只负责编排", "Boss only orchestrates"),
        AN.L("打开后 boss 已掌握上下文的单块工作也交给员工，boss 只拆分、写简报和验收；更慢，也更费员工额度。关闭时这类工作 boss 自己做，你也可以对某个任务说「这次只负责编排」。", "On: even a single piece of work whose context the boss already holds goes to employees, and the boss only splits work, writes briefs and checks results; slower and uses more employee quota. Off: the boss does such work itself, and you can still say \"only orchestrate this time\" for one task.")),
      switchRow("boss-core", shown.boss_core === true, (on) => setWhoDoesIt("boss_core", on), AN.L("主干保守", "Boss keeps the core"),
        AN.L("打开后核心设计和主干代码 boss 自己写，只把调查、调研、不碰主干的独立改动、专业员工与生图的活和跑测试、构建这类杂活派出；更稳，也更费 boss 的额度。", "On: the boss writes the core design and main code itself and hands out only investigation, research, independent changes outside the core, specialist and image work, and chores such as tests and builds; steadier, and uses more of the boss's quota.")),
      switchRow("auto-specialists", shown.auto_specialists !== false,
        (on) => setOption("auto_specialists", on === (orchestration.document.auto_specialists !== false), on ? undefined : false),
        AN.L("主动使用专业员工", "Auto-use specialists"),
        AN.L("开启后，自动选位与 boss 会按职责主动匹配已配置的专业员工。关闭后，仅在你明确点名时调用。未配置专业员工时等同关闭。", "When on, automatic selection and the boss match configured specialists by responsibility. When off, only specialists you name are used. With no specialists configured, this has no effect.")));
  }

  // Count and seats are saved together; no seat picked at the default count leaves the key out, and
  // a pick that comes back to what is saved restores the saved form. A smaller count drops the seats past it.
  function setMeeting({ count = meetingOf(orchestrationShown()).count, seats = meetingOf(orchestrationShown()).seats }) {
    const saved = orchestration.document;
    const { meeting: _, ...rest } = orchestrationShown();
    const kept = trimSeats(seats.slice(0, count));
    const next = kept.length ? { count, seats: kept } : { count };
    const empty = !kept.length && count === meetingDefaultCount();
    const same = Object.hasOwn(saved, "meeting") && sameJson(meetingOf(saved), { count, seats: kept });
    orchestrationDraft = same ? { ...rest, meeting: saved.meeting } : empty ? rest : { ...rest, meeting: next };
    renderOrchestration();
    advancedEdited();
  }

  function setMeetingSeat(index, seat) {
    const seats = Array.from({ length: Math.max(index + 1, meetingOf(orchestrationShown()).seats.length) },
      (_, i) => meetingOf(orchestrationShown()).seats[i] ?? null);
    seats[index] = seat;
    setMeeting({ seats });
  }

  function renderMeetingSettings(preset, editable) {
    const box = $("orchestration-meeting");
    box.hidden = !MEETING_MODES.includes(preset) || !editable || !orchestration.presets?.meeting_parts;
    if (box.hidden) return box.replaceChildren();
    const focusKey = document.activeElement?.dataset?.focusKey;
    const { count, seats } = meetingOf(orchestrationShown());
    const sizeLabel = AN.L("开会人数", "Meeting size");
    const sizes = el("div", { className: "segment-control", role: "radiogroup", "aria-label": sizeLabel },
      ...MEETING_COUNTS.map((n) => el("button", {
        type: "button", className: `segment-btn${n === count ? " active" : ""}`, role: "radio", dataset: { focusKey: `meeting/count/${n}` },
        "aria-checked": String(n === count), onClick: () => setMeeting({ count: n }),
      }, String(n))));
    box.replaceChildren(el("div", { className: "s-row" }, el("span", { className: "s-label" }, sizeLabel),
      el("div", { className: "s-control" }, sizes,
        el("span", { className: "s-muted" }, AN.L("会议席位的模型从「应用」中选择", "Meeting seat models are chosen in Apps")))),
      ...Array.from({ length: count }, (_, i) => {
        const label = AN.L(`席位 ${i + 1}`, `Seat ${i + 1}`);
        return seatRow(`meeting/${i}`, label, label, seats[i] ?? null, (seat) => setMeetingSeat(i, seat),
          AN.L("由 boss 选", "Chosen by boss"), "discussion");
      }));
    if (focusKey) box.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
  }

  function roleDescriptor(entry, doc) {
    const { group } = entry;
    const name = roleName(entry);
    const on = enabledGroups(doc).includes(group);
    const tiers = DIFFICULTIES.map(([difficulty, label]) => [label, orchestrationSeat(doc, group, difficulty)]);
    const summary = S.summarizeTiers(tiers.map(([label, seat]) =>
      [label, seat?.model && modelText(seat.provider, seat.model)]), true);
    const status = on ? S.summarizeCardHealth(tiers.map(([label, seat]) => {
      const picks = seat ? [seat, ...(seat.fallbacks || [])] : [];
      return { label, total: picks.length, broken: picks.filter((pick) => seatPickIssue(pick)).length };
    })) : null;
    return {
      cid: group, focusPrefix: group, name, access: ROLE_ACCESS[entry.access],
      summary: summary.text, status,
      enabled: on, invalid: on && summary.unset,
      onEnable: (checked) => setRoleEnabled(group, checked),
      renderBody: () => DIFFICULTIES.map(([difficulty, level]) => seatRow(`${group}/${difficulty}`, level, `${name} · ${level}`,
        orchestrationSeat(doc, group, difficulty), (next) => setOrchestrationSeat(group, difficulty, next), SEAT_UNSET, "task", true, randomTiers())),
    };
  }

  function renderRoleSections(describe, expanded, onToggle) {
    const section = (title, entries) => el("div", { className: "s-group" },
      el("h2", { className: "s-title" }, title),
      el("div", { className: "s-card seat-rows-card" },
        ...entries.map((entry) => S.seatRowItem({ ...describe(entry), expandInvalid: false }, expanded, onToggle))));
    return [section(AN.L("通用", "General"), roleCatalog())];
  }
  const roleSections = (doc) => renderRoleSections((entry) => roleDescriptor(entry, doc), expandedRoles, renderOrchestration);

  function renderOrchestration() {
    const editor = $("custom-text");
    if (orchestration && !orchestration.error && editor.value?.trim()) {
      editor.value = customRoleText(editor.value);
    }
    const preset = orchestrationView;
    for (const button of $("orchestration-presets").querySelectorAll("button")) {
      const active = button.dataset.preset === preset;
      button.classList.toggle("active", active);
      button.setAttribute("aria-checked", String(active));
      button.disabled = !orchestration || Boolean(orchestration.error);
    }
    $("orchestration-effect").setAttribute("aria-label", orchestration ? ORCHESTRATION_EFFECTS[preset] : "");
    seatsModule()?.renderFront?.();
    renderBossChips();
    renderOrchestrationText();
    // An unread or broken file cannot take edits: nothing here could be saved or discarded.
    const editable = orchestration && !orchestration.error;
    renderSplitOptions(preset, editable);
    renderMeetingSettings(preset, editable);
    $("orchestration-custom").hidden = preset !== "custom" || !editable;
    renderAutoResidue();
    const roles = $("orchestration-roles");
    // The seat table: its groups and the user's own cards where a mode dispatches through seats,
    // and the image cards in every mode but meetings only.
    const seats = seatsModule();
    roles.hidden = !editable || !seats || seats.locked();
    if (!roles.hidden) {
      const focusKey = document.activeElement?.dataset?.focusKey;
      const view = seatView();
      // An image card's model is the one the CLI talks to, which calls the image service.
      const imageModel = (key, name, pick, set) => seatBlock(el("div", { className: "s-row is-sub" },
        el("span", { className: "s-label" }, AN.L("模型", "Model"),
          settingTip(AN.L("这里选的是和 CLI 对话的模型；图片由那个 CLI 调用它自己能用的生图服务来出。", "This picks the model you talk to in the CLI; the image itself comes from whatever image service that CLI can call."))),
        el("div", { className: "s-seat" }, ...seatSelects(key, name, pick, set, SEAT_UNSET, AN.L(`${name}的对话模型`, `Chat model for ${name}`)))),
      key, name, pick, set);
      const table = usesSeats(preset) ? [...roleSections(view), seats.customSection()] : [];
      if (preset !== "meetings") table.push(seats.imageSection(imageModel));
      roles.replaceChildren(...table.filter(Boolean));
      if (focusKey) roles.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
    } else roles.replaceChildren();
    renderRuleFiles();
    window.AgentNaveT3Seats?.render();
    S.syncScopeViews?.();
  }

  // The custom text's lines still asking for seat="auto", in red, while the boss picks the seats.
  function renderAutoResidue() {
    const box = $("custom-residue");
    if (!box) return;
    const lines = $("orchestration-custom").hidden ? [] : autoResidue($("custom-text").value || "");
    box.hidden = !lines.length;
    box.replaceChildren(...(lines.length ? [
      el("p", {}, AN.L("boss 自己挑工位时，下面几行的 seat=\"auto\" 不会生效：", "While the boss picks seats, seat=\"auto\" in these lines does nothing:")),
      ...lines.map((line) => el("code", { className: "is-bad" }, line.trim())),
    ] : []));
  }

  function renderRuleFiles() {
    const list = $("rule-files");
    if (!orchestration) return list.replaceChildren();
    list.replaceChildren(...orchestration.files.map((file) => {
      const state = !file.target ? null
        : file.current ? ["written", AN.L("已写入", "Written")]
          : file.blocked ? ["failed", AN.L("经过符号链接（软链接），无法写入", "Goes through a symlink; cannot write")] : ["failed", AN.L("未写入", "Not written")];
      return el("div", { className: "s-row rule-file-row" },
        el("span", { className: "s-label" }, file.readers.join(AN.L("、", ", "))),
        el("div", { className: "s-control" },
          el("code", { className: "s-value is-mono rule-file-path", title: file.path }, file.path),
          state && el("span", { className: `rule-state ${state[0]}`, title: state[1] }, state[1]),
          ruleOpenError?.path === file.path && el("span", { className: "rule-state failed", title: ruleOpenError.message }, ruleOpenError.message),
          file.exists
            ? el("button", { type: "button", onClick: () => openRuleFile(file) }, AN.L("打开", "Open"))
            : el("span", { className: "s-muted" }, AN.L("未找到", "Not found"))));
    }));
  }

  async function openRuleFile(file) {
    try {
      const response = await fetch("/app/rules/open", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-AgentNave-Action": "1" },
        body: JSON.stringify({ path: file.path }),
      });
      const data = await response.json();
      if (!response.ok || data.error) throw new Error(data.error || AN.L(`打开失败（${response.status}）`, `Open failed (${response.status})`));
      ruleOpenError = null;
    } catch (error) {
      ruleOpenError = { path: file.path, message: error.message };
    }
    renderRuleFiles();
  }

  // Three review slots from GET /app/review-slots (review-main, review-quick, review-verify), saved in review-slots.json.
  const reviewSlots = () => S.reviewSlotsMeta || [];
  const slotName = (item) => AN.L(item.name_zh, item.name_en);
  const slotHint = (item) => AN.L(item.hint_zh, item.hint_en);
  const slotUnset = (item) => AN.L(item.unset_zh, item.unset_en);
  let seatsDraft = null; // Local review slots as picked; `reviewSeats` holds what is saved.
  const seatsShown = () => seatsDraft || S.reviewSeats;
  const seatsChanged = () => !sameJson(seatsShown(), S.reviewSeats);

  async function loadReviewSlots() {
    const keepLocal = seatsChanged();
    const keepT3 = Boolean(window.AgentNaveT3Seats?.reviewChanged?.());
    const prevLocal = S.reviewSeats;
    const prevT3 = S.t3ReviewSeats;
    try {
      await apiGetReviewSlots();
      if (keepLocal) S.reviewSeats = prevLocal;
      if (keepT3) S.t3ReviewSeats = prevT3;
    } catch (error) {
      showNotice(AN.L(`无法读取评审工位：${error.message}`, `Failed to load review slots: ${error.message}`), true);
    }
    renderReviewSeats();
    renderAdvancedBar();
    S.renderCards?.();
  }

  // Every seat in use with a model its CLI's pool left out, which blocks saving its section, or one
  // the CLI no longer lists, which is only shown. Orchestration seats wait unused while no boss runs
  // orchestration.
  function seatConflicts() {
    const review = reviewSlots().map((item) => ({ section: "review", name: AN.L(`${slotName(item)}评审`, `${slotName(item)} review`), seat: seatsShown()[item.id] }));
    const doc = orchestrationShown();
    const live = Boolean(doc) && [doc.preset, ...Object.values(doc.apps || {})].some(usesSeats);
    const table = !live ? [] : (seatsModule()?.offeredSeats?.() || []).map((one) => ({ ...one, section: "seats" }));
    return [...review, ...table]
      .flatMap((one) => [one, ...(one.seat?.fallbacks || []).map((seat, i) => ({ ...one, name: AN.L(`${one.name} · 备选 ${i + 1}`, `${one.name} · fallback ${i + 1}`), seat }))])
      .filter(({ seat }) => seat && (outOfPool(seat.provider, seat.model) || unlisted(seat.provider, seat.model)))
      .map((conflict) => ({ ...conflict, blocking: outOfPool(conflict.seat.provider, conflict.seat.model) }));
  }
  const seatConflictText = ({ name, seat }) => AN.L(`${name} 用的 ${modelText(seat.provider, seat.model)} 不在 ${PROVIDER_NAMES[seat.provider]} 的可用模型里`, `${name} uses ${modelText(seat.provider, seat.model)}, which is not in the available models of ${PROVIDER_NAMES[seat.provider]}`);
  const memberSaveErrors = () => configurationErrors();

  // A picked model missing from that CLI's configured models is added to the last saved
  // members.json, where the server looks for it; unsaved 员工 edits stay unsaved. A CLI with a pool
  // already configures all it may run, so a model it left out is refused instead.
  async function listSeatModel(seat) {
    for (const pick of [seat, ...(seat.fallbacks || [])]) await listPickModel(pick);
  }
  async function listPickModel(seat) {
    const run = async () => {
      const add = (doc) => {
        doc.clis ||= {};
        doc.clis[seat.provider] ||= { models: {} };
        doc.clis[seat.provider].models ||= {};
        doc.clis[seat.provider].models[seat.model] ||= {};
        return doc;
      };
      // Until 员工 is read there is nothing to add to: an empty document would replace the file.
      if (!S.savedSnapshot && !S.documentError) throw new Error(AN.L("客户端配置还在读取，请稍后再保存", "Client settings are still loading; please save in a moment"));
      const base = confirmScenes(JSON.parse(S.savedSnapshot || JSON.stringify({ version: 1, clis: {}, modes: { task: {}, discussion: {} } })));
      const pool = base.clis?.[seat.provider]?.allowed_models;
      if (pool && !hasModel(seat.provider, pool, seat.model)) throw new Error(AN.L(`${modelText(seat.provider, seat.model)} 不在 ${PROVIDER_NAMES[seat.provider]} 的可用模型里`, `${modelText(seat.provider, seat.model)} is not in the available models of ${PROVIDER_NAMES[seat.provider]}`));
      if (hasModel(seat.provider, Object.keys(base.clis?.[seat.provider]?.models || {}), seat.model)) return;
      if (S.documentError) throw new Error(AN.L("配置文件有错误，请先在「应用」里修复", "Configuration file has errors; fix them in “Apps” first"));
      const next = add(structuredClone(base));
      const resp = await apiPostMembers(next, base);
      if (typeof S.applyServerMembers === "function") {
        S.applyServerMembers(resp?.document || next, resp?.disabled_members);
        const droppedMsg = S.formatDroppedNotice?.(resp?.dropped_providers);
        if (droppedMsg) S.showNotice?.(droppedMsg);
      } else {
        S.savedSnapshot = JSON.stringify(resp?.document || next);
        add(S.currentDoc);
        confirmScenes();
        S.refreshDirty();
      }
    };
    return typeof S.enqueueMemberOp === "function" ? S.enqueueMemberOp(run) : run();
  }

  async function saveReviewSlots() {
    const local = seatsShown();
    const t3 = window.AgentNaveT3Seats?.reviewShown?.() ?? S.t3ReviewSeats;
    for (const item of reviewSlots()) {
      if (local[item.id] && !sameJson(local[item.id], S.reviewSeats[item.id])) await listSeatModel(local[item.id]);
    }
    const data = await apiPostReviewSlots({ version: 1, local, t3 });
    S.reviewSeats = local;
    S.t3ReviewSeats = t3;
    S.reviewError = null;
    seatsDraft = null;
    window.AgentNaveT3Seats?.commitReview?.(t3);
    S.reviewSaves += 1;
    if (orchestration && data?.files) {
      orchestration.files = data.files;
      if (data.bosses) orchestration.bosses = data.bosses;
      renderRuleFiles();
    }
    const failed = data?.failures || [];
    if (failed.length) {
      throw new Error(AN.L(`已保存，但 ${failed.map((f) => `${f.path}（${f.error}）`).join("、")} 未能写入`, `Saved, but failed to write ${failed.map((f) => `${f.path} (${f.error})`).join(", ")}`));
    }
  }

  function setReviewSeat(role, seat) {
    if (S.reviewError) {
      showNotice(AN.L(`${S.reviewError}；请先修复或删除这个文件`, `${S.reviewError}; fix or delete this file first`), true);
      return renderReviewSeats();
    }
    const seats = { ...seatsShown() };
    if (seat) seats[role] = seat;
    else delete seats[role];
    seatsDraft = seats;
    renderReviewSeats();
    advancedEdited();
  }

  function reviewSelect(key, label, value, options, onPick, disabled = false) {
    return el("select", {
      dataset: { focusKey: key }, "aria-label": label, disabled,
      onChange: (e) => onPick(e.target.value),
    }, options.map(([v, text, off]) => el("option", { value: v, selected: v === value, disabled: Boolean(off) }, text)));
  }

  const seatModels = (provider) => listedPool(provider)
    ? listedPool(provider).filter((id) => hasModel(provider, getAllModelIds(provider), id)) : getAllModelIds(provider);

  // The CLIs a seat may pick: only CLIs Employees has enabled; a meeting seat follows the 开会 scene.
  // A boss's own CLI gets no exception: seats are shared by every boss (ADR-0053, 2026-11-17).
  function cliUsable(scene) {
    // Orchestrated bosses use confirmed CLI configurations, not the hidden solo-task switches.
    const doc = orchestrationShown();
    const orchestrated = doc && [doc.preset, ...Object.values(doc.apps || {})].some(usesSeats);
    const inScene = (p, scene) => Object.hasOwn(S.currentDoc.modes?.[scene] || {}, p);
    const confirmed = (p) => {
      if (SCENE_IDS.every(isRestricted)) return SCENE_IDS.some((scene) => inScene(p, scene));
      if (isRestricted("task")) return inScene(p, "task");
      return Object.hasOwn(S.currentDoc.clis || {}, p) || SCENE_IDS.some((scene) => inScene(p, scene));
    };
    const usable = (p) => scene !== "task" ? known(p) && slot(scene, p).enabled
      : known(p) && (orchestrated ? confirmed(p) : slot("task", p).enabled);
    return usable;
  }

  // A seat saves the level it runs at, as a member does; a named account is saved by its id, and
  // the default account by nothing.
  function seatPick(next, model, scene, account) {
    const effort = savedEffort(next, model, sceneEffort(scene, next, model));
    return { provider: next, ...(account ? { account } : {}), model, ...(effort ? { effort } : {}) };
  }
  const withFallbacks = (pick, list) => (list?.length ? { ...pick, fallbacks: list } : pick);
  // What tells two picks apart: effort does not, an account does; meeting seats have no model of their own.
  const pairKey = (provider, model, account) => `${provider}\u0000${account || ""}\u0000${modelKey(provider, model)}`;
  const discussionPairKey = (provider, account) => `${provider}\u0000${account || ""}`;
  const pickKey = (pick) => pairKey(pick.provider, pick.model, pick.account);
  const choiceKey = (pick, scene) => (scene === "discussion" ? discussionPairKey(pick.provider, pick.account) : pickKey(pick));
  // The accounts a CLI can run as, the default one (null) first: Claude's named accounts and the
  // clean accounts of any CLI.
  const registeredAccounts = () => [...S.accounts, ...(S.clean || [])];
  const accountsOf = (provider) => [null, ...registeredAccounts().filter((account) => account.provider === provider).map((account) => account.id)];
  // A clean account's name carries a mark, so it never passes for the account it shares quota with.
  const accountLabel = (id) => {
    const account = registeredAccounts().find((one) => one.id === id);
    if (!account) return undefined;
    return account.kind === "clean" ? AN.L(`${account.label} · 干净`, `${account.label} · clean`) : account.label;
  };
  // A CLI and account as one menu value; the default account is the CLI alone.
  const cliValue = (provider, account) => (account ? `${provider}@${account}` : provider);
  const parseCli = (value) => {
    const [provider, account = null] = value.split("@");
    return { provider, account };
  };
  const MAX_FALLBACKS = 3;

  // The first CLI, account (and model for task seats) no pick of the seat has taken, a CLI other
  // than the seat's own first.
  function freshPick(scene, taken, own) {
    const usable = cliUsable(scene);
    for (const provider of PROVIDERS.filter(usable).sort((a, b) => (a === own) - (b === own))) {
      const models = seatModels(provider);
      if (!models.length) continue;
      for (const account of accountsOf(provider)) {
        if (scene === "discussion") {
          if (taken.has(discussionPairKey(provider, account))) continue;
          return account ? { provider, account } : { provider };
        }
        const free = models.filter((model) => !taken.has(pairKey(provider, model, account)));
        if (!free.length) continue;
        const preferred = slot(scene, provider).model || nativeDefault(provider).model;
        return seatPick(provider, findModel(provider, free, preferred) ?? free[0], scene, account);
      }
    }
    return null;
  }

  // A seat's row gets a button in its last column that adds a fallback while there are fewer than
  // three; with fallbacks, the row comes with one line under it for each, in order: the same three
  // selects as the seat and a button to remove it. A task seat drawn at random (`weighted`) calls
  // them candidates and, with two or more, shows each one's weight and chance of being drawn.
  function seatBlock(row, key, name, seat, onSet, scene = "task", weighted = false) {
    if (!seat?.provider || (scene === "task" ? !seat?.model : scene !== "discussion")) return row;
    const list = seat.fallbacks || [];
    const store = (next) => {
      const { fallbacks, ...rest } = seat;
      onSet(next.length ? { ...rest, fallbacks: next } : rest);
    };
    const takenBy = (skip) => new Set([seat, ...list.filter((_, i) => i !== skip)].map((pick) => choiceKey(pick, scene)));
    const main = row.querySelector?.(".s-seat") || row;
    if (list.length < MAX_FALLBACKS) {
      const fresh = freshPick(scene, takenBy(-1), seat.provider);
      main.appendChild(el("button", {
        type: "button", disabled: !fresh, dataset: { focusKey: `${key}/fb-add` }, onClick: () => store([...list, fresh]),
      }, weighted ? AN.L("添加候选", "Add candidate") : AN.L("添加备选", "Add fallback")));
    }
    if (!list.length) return row;
    const weights = [seat, ...list].map(S.weightOf);
    if (weighted) {
      main.appendChild(S.weightControl(key, name, weights, 0, (weight) => onSet(S.withWeight(seat, weight))));
    }
    return el("div", { className: "s-wrap" }, row, ...list.map((pick, index) => {
      const label = weighted ? AN.L(`候选 ${index + 2}`, `Candidate ${index + 2}`) : AN.L(`备选 ${index + 1}`, `Fallback ${index + 1}`);
      const set = (next) => store(list.map((one, i) => (i === index ? next : one)));
      return el("div", { className: "s-row is-sub", dataset: { fallback: "true" } },
        el("span", { className: "s-label" }, label),
        el("div", { className: "s-seat" },
          ...seatSelects(`${key}/fb${index}`, `${name} · ${label}`, pick, set, null, undefined, scene, takenBy(index)),
          el("button", {
            type: "button", dataset: { focusKey: `${key}/fb${index}/remove` }, "aria-label": AN.L(`移除${name}的${label}`, `Remove ${label} of ${name}`),
            onClick: () => store(list.filter((_, i) => i !== index)),
          }, AN.L("移除", "Remove")),
          weighted && S.weightControl(`${key}/fb${index}`, `${name} · ${label}`, weights, index + 1, (weight) => set(S.withWeight(pick, weight)))));
    }));
  }

  function seatPickIssue(pick, scene = "task") {
    if (!pick?.provider) return false;
    const provider = pick.provider;
    if (!cliUsable(scene)(provider)) return true;
    if (pick.account && !accountLabel(pick.account)) return true;
    if (!seatModels(provider).length) return true;
    if (scene !== "discussion" && pick.model && (outOfPool(provider, pick.model) || unlisted(provider, pick.model))) {
      return true;
    }
    return false;
  }

  // A seat's CLI, then one of that CLI's models, then an effort or the member's default.
  function seatSelects(key, name, seat, onSet, unset = AN.L("自动", "Auto"), modelLabel = AN.L(`${name}的模型`, `Model for ${name}`), scene = "task", taken = new Set((seat?.fallbacks || []).map((pick) => choiceKey(pick, scene)))) {
    const provider = seat?.provider || "";
    const usable = cliUsable(scene);
    const note = (p) => !usable(p) ? AN.L("（客户端里已停用）", " (disabled in Clients)")
      : seatModels(p).length ? "" : AN.L("（没有可选模型）", " (no models available)");
    const free = (p, account) => seatModels(p).filter((m) => !taken.has(pairKey(p, m, account)));
    const hasChoice = (p, account) => scene === "discussion"
      ? Boolean(seatModels(p).length) && !taken.has(discussionPairKey(p, account))
      : Boolean(free(p, account).length);
    const clis = PROVIDERS.filter((p) => usable(p) || p === provider).flatMap((p) => accountsOf(p).map((account) => {
      const current = p === provider && (account || null) === (seat?.account || null);
      const label = account ? accountLabel(account) : S.defaultLabels?.[p];
      const name = PROVIDER_NAMES[p] + (label ? AN.L(`（${label}）`, ` (${label})`) : "");
      return [cliValue(p, account), name + note(p), (Boolean(note(p)) || !hasChoice(p, account)) && !current];
    }));
    // A seat that names an account since removed keeps showing it, so the file is never changed unseen.
    if (seat?.account && !accountLabel(seat.account)) {
      clis.push([cliValue(provider, seat.account), AN.L(`${PROVIDER_NAMES[provider]}（已移除的账号）`, `${PROVIDER_NAMES[provider]} (removed account)`), true]);
    }
    const shownCli = seat ? cliValue(provider, seat.account) : "";
    // A meeting seat stores its CLI and optional account, and shows what Employees sets for it in that scene.
    if (scene === "discussion") {
      // As the server runs it: nothing while 开会 has the CLI off, and a model list needs a default.
      const current = provider ? slot(scene, provider) : { enabled: false };
      const model = current.enabled ? current.model || (current.allowed ? "" : nativeDefault(provider).model) || "" : "";
      const effort = model ? current.effort || cliEffort(provider, model) || "" : "";
      const readonlySeat = (focusKey, label, value) => el("span", {
        className: "s-seat-readonly", dataset: { focusKey }, "aria-label": label, ...(value ? { title: value } : {}),
      }, value || "—");
      const pickMeeting = (value) => {
        if (!value) return onSet(null);
        const { provider: next, account } = parseCli(value);
        const kept = (seat?.fallbacks || []).filter((pick) => discussionPairKey(pick.provider, pick.account) !== discussionPairKey(next, account));
        onSet(withFallbacks(account ? { provider: next, account } : { provider: next }, kept));
      };
      return [
        reviewSelect(`${key}/cli`, AN.L(`${name}的 CLI`, `CLI for ${name}`), shownCli, [...(unset === null ? [] : [["", unset]]), ...clis], pickMeeting),
        readonlySeat(`${key}/model`, modelLabel, modelText(provider, model)),
        readonlySeat(`${key}/effort`, AN.L(`${name}的思考档位`, `Effort for ${name}`), effort),
      ];
    }
    const models = provider ? seatModels(provider) : [];
    const excluded = seat?.model && (outOfPool(provider, seat.model) || unlisted(provider, seat.model));
    if (seat?.model && !excluded && !hasModel(provider, models, seat.model)) models.unshift(seat.model);
    // A seat saved under the other name of a listed model shows as that model.
    const shownModel = seat?.model ? findModel(provider, models, seat.model) ?? seat.model : "";
    const levels = seat?.model ? effortLevels(provider, seat.model) : [];
    if (seat?.effort && !levels.includes(seat.effort)) levels.push(seat.effort);
    // A new CLI or model stays in the candidate's place, so it keeps the candidate's weight.
    const seatModel = (next, model, account) => withFallbacks(S.withWeight(seatPick(next, model, scene, account), seat?.weight), seat?.fallbacks);
    const pickCli = (value) => {
      if (!value) return onSet(null);
      const { provider: next, account } = parseCli(value);
      const ids = free(next, account);
      const preferred = slot(scene, next).model || nativeDefault(next).model;
      onSet(seatModel(next, findModel(next, ids, preferred) ?? ids[0], account));
    };
    const pickModel = (model) => onSet(seatModel(provider, model, seat?.account));
    const pickEffort = (effort) => onSet({ ...seat, effort });
    const efforts = !seat || !levels.length ? [["", "—"]]
      : [...(seat.effort ? [] : [["", AN.L("选一个档位", "Choose effort"), true]]), ...levels.map((l) => [l, l])];
    return [
      reviewSelect(`${key}/cli`, AN.L(`${name}的 CLI`, `CLI for ${name}`), shownCli, [...(unset === null ? [] : [["", unset]]), ...clis], pickCli),
      reviewSelect(`${key}/model`, modelLabel, shownModel,
        seat ? [...(excluded ? [[seat.model, AN.L(`${modelText(provider, seat.model)}（不在可用模型里）`, `${modelText(provider, seat.model)} (not available)`), true]] : []), ...models.map((m) => [m, modelChoice(provider, m), taken.has(pairKey(provider, m, seat.account)) && !sameModel(provider, m, seat.model)])] : [["", "—"]], pickModel, !seat),
      reviewSelect(`${key}/effort`, AN.L(`${name}的思考档位`, `Effort for ${name}`), seat?.effort || "", efforts, pickEffort, !seat || !levels.length),
    ];
  }

  // One row per slot (review-main, review-quick, review-verify).
  function renderReviewSeats() {
    const box = $("review-seats");
    if (!box) return;
    const focusKey = document.activeElement?.dataset?.focusKey;
    if (S.reviewError) {
      box.replaceChildren(el("div", { className: "s-alert is-bad" },
        el("div", { className: "s-alert-body" },
          el("strong", {}, AN.L("评审工位配置（review-slots.json）有错误，暂时不能保存", "Review seats config (review-slots.json) has errors and cannot be saved")),
          el("p", {}, AN.L(`${S.reviewError}。请修复数据目录里的 review-slots.json（删除会恢复默认、丢失原有设置）后重新打开设置。`, `${S.reviewError}. Fix review-slots.json in the data folder (deleting it resets to defaults and removes saved settings), then reopen Settings.`)))));
      window.AgentNaveT3Seats?.renderReview();
      S.syncScopeViews?.();
      return;
    }
    const shown = seatsShown();
    const rows = reviewSlots().map((item) => {
      const name = slotName(item);
      const seat = shown[item.id];
      const label = AN.L(`${name}评审`, `${name} review`);
      const set = (next) => setReviewSeat(item.id, next);
      return seatBlock(el("div", { className: "s-row" },
        el("span", { className: "s-label" }, name, settingTip(slotHint(item))),
        el("div", { className: "s-seat" }, ...seatSelects(item.id, label, seat, set, slotUnset(item)))), item.id, label, seat, set);
    });
    box.replaceChildren(...rows);
    window.AgentNaveT3Seats?.renderReview();
    S.syncScopeViews?.();
    if (focusKey) box.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
  }

  // What 保存设置 would write, by section.
  function advancedChanges() {
    return [
      window.AgentNaveSkills?.changed() && AN.L("评审 Skill 安装", "Review Skill"),
      seatsChanged() && AN.L("评审工位", "Review seats"),
      orchestrationChanged() && AN.L("编排", "Orchestration"),
      seatsModule()?.changed() && AN.L("工位", "Seats"),
      window.AgentNaveT3Seats?.seatsChanged() && "T3 Code",
      window.AgentNaveT3Seats?.reviewChanged() && AN.L("T3 评审工位", "T3 review seats"),
    ].filter(Boolean);
  }

  const customEmpty = () => usesCustom(orchestrationShown()) && !$("custom-text").value.trim();
  // A changed section cannot save while one of its seats is outside its CLI's pool.
  const blockedSeat = () => seatConflicts().find(({ section, blocking }) => blocking && (section === "review" ? seatsChanged() : Boolean(seatsModule()?.changed())));

  function renderAdvancedBar() {
    const changes = advancedChanges();
    const blocked = blockedSeat();
    const decisionProblem = seatsModule()?.changed() ? seatsModule().problem() : null;
    const t3Problem = window.AgentNaveT3Seats?.changed() ? window.AgentNaveT3Seats.problem() : null;
    const invalid = (orchestrationChanged() && customEmpty()) || Boolean(blocked) || Boolean(decisionProblem) || Boolean(t3Problem);
    $("advanced-dirty").textContent = changes.length ? AN.L(`未保存：${changes.join("、")}`, `Unsaved: ${changes.join(", ")}`) : "";
    $("advanced-badge").hidden = !(orchestrationChanged() || seatsModule()?.changed() || window.AgentNaveT3Seats?.seatsChanged());
    $("skills-badge").hidden = !(window.AgentNaveSkills?.changed() || seatsChanged() || window.AgentNaveT3Seats?.reviewChanged());
    $("advanced-save").disabled = S.busy || !changes.length || invalid;
    $("advanced-discard").disabled = S.busy || !changes.length;
    const feedback = $("advanced-feedback");
    if (invalid) {
      feedback.textContent = blocked ? seatConflictText(blocked)
        : (orchestrationChanged() && customEmpty()) ? AN.L("自定义规则不能为空；不想写入时选「关闭」", "Custom rules cannot be empty; choose “Off” if you don’t want to write rules")
        : decisionProblem || t3Problem;
      feedback.className = "save-feedback error";
      feedback.dataset.validation = "true";
    } else if (feedback.dataset.validation === "true") {
      delete feedback.dataset.validation;
      feedback.textContent = "";
      feedback.className = "save-feedback";
    }
    S.syncScopeViews?.();
  }

  // An edit makes the last save's result stale.
  function advancedEdited() {
    const feedback = $("advanced-feedback");
    delete feedback.dataset.validation;
    feedback.textContent = "";
    feedback.className = "save-feedback";
    S.updateControls();
  }

  function discardAdvanced() {
    seatsDraft = null;
    orchestrationDraft = null;
    customTouched = false;
    $("custom-text").value = orchestration?.document.custom ?? "";
    if (orchestration) orchestrationView = savedView();
    expandedRoles.clear();
    window.AgentNaveSkills?.discard();
    seatsModule()?.discard();
    window.AgentNaveT3Seats?.discard();
    renderOrchestration();
    renderReviewSeats();
    advancedEdited();
  }

  async function saveAdvanced() {
    if (S.busy || !advancedChanges().length || (orchestrationChanged() && customEmpty()) || blockedSeat()) return;
    if (seatsModule()?.changed() && seatsModule().problem()) return;
    if (window.AgentNaveT3Seats?.changed() && window.AgentNaveT3Seats.problem()) return;
    S.busy = true;
    $("pane-advanced").inert = $("pane-orchestration").inert = true;
    S.updateControls();
    const feedback = $("advanced-feedback");
    feedback.textContent = AN.L("正在保存…", "Saving…");
    feedback.className = "save-feedback";
    const failures = [];
    // True when there was nothing to save or it was saved.
    const attempt = async (changed, name, save) => {
      if (!changed()) return true;
      try {
        await save();
        return true;
      } catch (error) {
        failures.push(AN.L(`${name}：${error.message}`, `${name}: ${error.message}`));
        return false;
      }
    };
    await attempt(
      () => seatsChanged() || Boolean(window.AgentNaveT3Seats?.reviewChanged?.()),
      AN.L("评审工位", "Review seats"),
      saveReviewSlots,
    );
    // The seat table first, so the rules the modes write next already read it.
    await attempt(() => seatsModule()?.changed(), AN.L("工位", "Seats"), saveSeats);
    await attempt(orchestrationChanged, AN.L("编排", "Orchestration"), saveOrchestration);
    await attempt(() => window.AgentNaveT3Seats?.seatsChanged?.(), AN.L("T3 Code", "T3 Code"), window.AgentNaveT3Seats?.save);
    failures.push(...await window.AgentNaveSkills.save());
    S.busy = false;
    $("pane-advanced").inert = $("pane-orchestration").inert = false;
    feedback.textContent = failures.length ? failures.join(AN.L("；", "; ")) : AN.L("设置已保存", "Settings saved");
    feedback.className = `save-feedback ${failures.length ? "error" : "success"}`;
    renderOrchestration();
    renderReviewSeats();
    S.updateControls();
  }

  // The rules files the seat table's save rewrote are listed as the modes' are.
  async function saveSeats() {
    const data = await seatsModule().save();
    if (orchestration && data?.files) {
      orchestration.files = data.files;
      if (data.bosses) orchestration.bosses = data.bosses;
    }
    const failed = data?.failures || [];
    if (failed.length) throw new Error(AN.L(`已保存，但 ${failed.map((f) => `${f.path}（${f.error}）`).join("、")} 未能写入`, `Saved, but failed to write ${failed.map((f) => `${f.path} (${f.error})`).join(", ")}`));
  }

  function bindAdvanced() {
    for (const button of $("orchestration-presets").querySelectorAll("button")) {
      button.addEventListener("click", () => {
        if (button.dataset.preset !== orchestrationView) viewMode(button.dataset.preset);
      });
    }
    $("custom-text").addEventListener("input", () => {
      customTouched = true;
      renderAutoResidue();
      advancedEdited();
    });
    $("advanced-save").addEventListener("click", saveAdvanced);
    $("advanced-discard").addEventListener("click", discardAdvanced);
  }

  Object.assign(S, {
    orchestrationWanted, orchestrationChanged, loadOrchestration, saveOrchestration, orchestrationPresetText,
    renderOrchestrationText, orchestrationSupportsT3: () => orchestrationView !== "meetings", // off still gets the T3-only block
    viewMode, setOrchestrationSeat, taskScopeNote, renderOrchestration, renderRuleFiles, seatsShown, seatConflicts,
    seatConflictText, memberSaveErrors, listSeatModel, setReviewSeat, seatSelects, seatBlock, seatPickIssue, renderReviewSeats,
    loadReviewSlots, reviewSlots,
    advancedChanges, renderAdvancedBar, advancedEdited, discardAdvanced, bindAdvanced,
    orchestrationShown, bossMode, setBossMode, roleCatalog, seatPresets, roleName, renderRoleSections, orchestrationSeat, seatModels, customRoleText, autoResidue, saveSeats,
    reviewSeatsChanged: seatsChanged,
  });
  S.share({
    orchestration: [() => orchestration, (v) => { orchestration = v; }],
  });
}
