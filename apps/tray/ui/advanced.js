"use strict";
{
  // Settings -> 编排与工位: how the main assistants work together, the review seats and the seat
  // rows every seat list shares. An edit changes the draft here and saves at once through the
  // page's one runner (autosave.js); only the custom text waits for its own button.

  const S = AN.settings ||= {};
  const {
    $, PROVIDERS, PROVIDER_NAMES, SCENE_IDS, apiGetReviewSlots, apiPostMembers, bossMode, withModes, configurationErrors,
    confirmScenes, effortLevels, el, findModel, getAllModelIds, hasModel, isRestricted, known, listedPool, modelKey, modelChoice, modelText,
    nativeDefault, outOfPool, postJson, sameJson, sameModel, savedEffort, sceneEffort, settingTip, showNotice, slot, unlisted
  } = S;
  // Orchestration lives in orchestration.json: the rules text each boss gets, by mode (`apps`, with
  // `preset` for rows without one, and bosses connected later), the user's own text and the modes'
  // switches. The seats, which groups are on and who picks a seat live in the seat table
  // (seats.js, ADR-0155); the seat fields an older App kept in orchestration.json are passed back as
  // read. The App writes the modes into the connected boss apps' global rules. The rules files are
  // listed one row per file with every app that reads it.
  const ORCHESTRATION_EFFECTS = {
    off: AN.L("不写入全局规则，主管按自己的习惯派发。", "Does not write global rules; the supervisor dispatches in its own way."),
    meetings: AN.L("写入主管的全局规则：只用 AgentNave 会议室，不私聊派活。", "Writes to the supervisors' global rules: they only use AgentNave meeting rooms and do not delegate privately."),
    split: AN.L("写入主管的全局规则：没被点名也会把活派给已开启的工位，会用到它们的额度。", "Writes to the supervisors' global rules: even when not named, they delegate to the seats turned on, using their quota."),
    custom: AN.L("把「高级」里你自己写的规则写入主管的全局规则。", "Writes the rules you wrote under Advanced to the supervisors' global rules."),
  };
  // Medium is optional: a group without it leaves the row unset and its rules line without it.
  const { DIFFICULTIES } = S;
  const ROLE_ACCESS = { read: AN.L("只读", "Read-only"), write: AN.L("可写", "Writable") };
  const SEAT_UNSET = AN.L("未配置", "Not configured");
  const orchestrationSeat = (doc, role, difficulty) => difficulty ? doc[role]?.[difficulty] : doc[role];
  const ORCHESTRATION_NAMES = { off: AN.L("关闭", "Off"), meetings: AN.L("只开会", "Meetings only"), split: AN.L("分工协作", "Split work"), custom: AN.L("自定义", "Custom") };
  let orchestration = null; // { document, error, presets, roles, files, bosses } from GET /app/orchestration: what is saved.
  let orchestrationDraft = null; // The document as edited; null while it is what is saved.
  let orchestrationView = "off"; // The mode the page shows: the one its main assistants are on.
  let customRefused = null; // { text, message } of a custom text the server refused.
  let followers = null; // The boss keys (and LATER) the mode control moves; null: those on the mode shown.
  let loadSeq = 0; // GET answers that started before a save ended are dropped.
  let ruleOpenError = null; // { path, message }: why a rules file did not open, shown on its row.
  let customSeed = null; // What the editor was filled with to start from; dropped again if left as it is.
  let customTouched = false; // The editor holds text of its own rather than what is saved.
  let languageBusy = false; // The rules are being rewritten in the language picked.
  const LATER = "later"; // Stands for the bosses connected later, which take the document's `preset`.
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
  const withCustomText = (doc) => (typeof doc.custom === "string" ? { ...doc, custom: customRoleText(doc.custom) } : doc);
  const orchestrationWanted = () => withCustomText(orchestrationShown());
  // Our generated lines in the rules language and in the other one: a custom text copied before the
  // language changed keeps the lines it has, which still follow the seats and the picker.
  const lineSets = (presets) => [presets, presets.other_language].filter(Boolean);
  // The custom text with the generated role and image lines of the seat table, and our dispatch
  // sentences in the wording of whoever picks the seats; the user's own lines stay as typed.
  function customRoleText(text, doc = seatView(), picker = pickerOf()) {
    const presets = orchestration?.presets || {};
    const sections = lineSets(presets).flatMap((set) => [...Object.values(set.role_sections || {}), ...Object.values(set.role_sections_medium || {}), set.image_generation || ""]);
    const generated = new Set(sections.flatMap((section) => section.split("\n").filter(Boolean)));
    const swap = (line) => specialistLines(line, picker);
    const base = text.split("\n").filter((line) => !generated.has(line.replace(/\r$/, ""))).map(swap).join("\n").trimEnd();
    const enabled = enabledGroups(doc);
    return [base, ...roleCatalog().filter((role) => enabled.includes(role.group)).map((role) => roleSection(presets, doc, role.group)), doc.image_generation ? presets.image_generation || "" : ""].join("");
  }
  // Lines of the custom text still asking for seat="auto" while the boss picks: nothing reads them.
  const autoResidue = (text) => (pickerOf() === "boss" ? text.split("\n").filter((line) => AUTO_RESIDUE.test(line)) : []);
  const orchestrationChanged = () => Boolean(orchestration) && !orchestration.error
    && !sameJson(orchestrationWanted(), withCustomText(orchestration.document));
  // Without a text of the user's own there is none, not the lines a text would be given.
  const savedCustom = () => (orchestration?.document.custom?.trim() ? customRoleText(orchestration.document.custom) : "");
  // The editor's text waits for its own button.
  const customUnsaved = () => customTouched && Boolean(orchestration) && $("custom-text").value.trim() !== savedCustom().trim();
  // The mode the page shows: the first one a boss is on, else the default for bosses to come.
  function viewOf(doc) {
    const modes = orchestration.bosses.map((boss) => bossMode(doc, boss));
    return modes.length ? modes.find((mode) => mode !== "off") || "off" : doc.preset;
  }
  function resetView() {
    // Text still being written turns 自定义 on for the same bosses once it is saved.
    if (orchestrationView === "custom" && customUnsaved()) return;
    orchestrationView = viewOf(orchestrationShown());
    followers = null;
  }

  async function loadOrchestration() {
    const seq = loadSeq;
    try {
      const loaded = await S.readSettled(async () => {
        const response = await fetch("/app/orchestration", { cache: "no-store" });
        if (!response.ok) throw new Error(AN.L(`读取失败（${response.status}）`, `Load failed (${response.status})`));
        return response.json();
      });
      if (seq === loadSeq || !orchestration) {
        // Asked once the answer is in: an edit made while it was on its way stays.
        const keep = orchestrationChanged();
        // A file error while an unsaved draft stands keeps the last good baseline, so the draft survives the next good load.
        if (!(loaded.error && keep)) orchestration = loaded;
        if (loaded.error) showNotice(AN.L(`${loaded.error}；请先修复或删除这个文件`, `${loaded.error}; fix or delete this file first`), true);
        if (!keep) orchestrationDraft = null;
        if (!customUnsaved()) {
          customTouched = false;
          $("custom-text").value = savedCustom();
        }
        if (!keep) resetView();
      }
    } catch (error) {
      // Only a page that never loaded has no baseline; otherwise the last good one keeps tracking the draft.
      showNotice(AN.L(`无法读取编排设置：${error.message}`, `Failed to load orchestration settings: ${error.message}`), true);
    }
    window.AgentNaveBotsSettings?.refreshSeat();
    // The seat table draws inside this page, so it is read once the page has its role catalog.
    await seatsModule()?.load();
    renderOrchestration();
    window.AgentNaveT3Seats?.load();
    // Review seats depend on whether any boss orchestrates.
    renderReviewSeats();
    S.updateControls();
    // Cards name the seats their pool left out.
    S.renderCards();
    revealDecision();
  }

  // A meeting seat's own model is listed in 应用 first, as a task seat's is.
  async function saveOrchestration() {
    const wanted = orchestrationWanted();
    const before = orchestration.document.meeting?.seats || [];
    for (const [index, seat] of (wanted.meeting?.seats || []).entries()) {
      if (seat && !sameJson(seat, before[index])) await listSeatModel(seat);
    }
    const data = await postJson("/app/orchestration", wanted);
    loadSeq++;
    orchestration.document = wanted;
    if (!orchestrationChanged()) orchestrationDraft = null;
    return data;
  }
  function revertOrchestration(refusal = null) {
    const text = $("custom-text").value;
    // The text the server refused stays in the editor, with the reason beside its button.
    customRefused = refusal && customUnsaved() && orchestrationDraft?.custom === text ? { text, message: refusal } : null;
    orchestrationDraft = null;
    resetView();
  }
  // Every save of this page answers the rules files it rewrote.
  function takeRules(data) {
    if (!orchestration || !data?.files) return;
    orchestration.files = data.files;
    if (data.bosses) orchestration.bosses = data.bosses;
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
    // Same order as apply_specialists in rules/catalog.rs: a text copied while the extension was off
    // first gets the wording the lines below look for.
    const active = presets.specialists !== false && presets.has_configured_bots !== false && orchestrationShown()?.auto_specialists !== false;
    for (const set of lineSets(presets)) {
      const clauses = set.specialists_off || [];
      for (const { on, off } of clauses) text = text.replaceAll(off, on);
      const target = (active ? set.picker_lines : set.named_picker_lines)?.[picker];
      if (!target) continue;
      for (const variants of [set.picker_lines, set.named_picker_lines]) {
        for (const lines of Object.values(variants || {})) {
          lines.forEach((line, i) => { if (target[i]) text = text.replaceAll(line, target[i]); });
        }
      }
      if (presets.specialists === false) for (const { on, off } of clauses) text = text.replaceAll(on, off);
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
      return head == null ? text : head + (shown?.meetings_options?.meetings ? meetings_own : meetings_asked) + S.meetings.meetingLine(shown) + tail;
    }
    const parts = mode === "split" ? (decision ? presets.decision_parts : presets.split_parts) : null;
    let base;
    if (parts) {
      const options = shown?.split_options;
      base = parts.base
        + (options?.parallel_writes ? parts.parallel_writes_own : parts.parallel_writes_asked)
        + (parts.checks || "")
        + (options?.meetings ? parts.meetings_own : parts.meetings_asked)
        + S.meetings.meetingLine(shown)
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

  // Every boss kept on its mode of `doc` except those in `moved`, which go to `mode`.
  function withMode(doc, moved, mode) {
    const modes = Object.fromEntries(orchestration.bosses.flatMap((boss) => boss.keys.map((key) => [key, moved.has(key) ? mode : bossMode(doc, boss)])));
    return withModes(doc, moved.has(LATER) ? mode : doc.preset, modes);
  }

  // The mode control moves the bosses that are on the mode it shows, and the same ones again on the
  // next pick, so a boss set apart under 高级 keeps its own mode.
  function setMode(mode) {
    const shown = orchestrationShown();
    followers ??= new Set([
      ...orchestration.bosses.filter((boss) => bossMode(shown, boss) === orchestrationView).flatMap((boss) => boss.keys),
      ...(shown.preset === orchestrationView ? [LATER] : []),
    ]);
    const editor = $("custom-text");
    if (customSeed !== null && editor.value === customSeed) {
      editor.value = savedCustom();
      customTouched = false;
    }
    customSeed = null;
    orchestrationView = mode;
    if (mode === "custom") $("orchestration-advanced").open = true;
    if (mode === "custom" && !savedCustom().trim()) {
      // Nothing written yet: the editor starts from the mode the user leaves, and its save turns the
      // mode on. The appended T3 suffix is never copied into it.
      if (!editor.value.trim()) {
        editor.value = customRoleText(orchestrationPresetText(viewOf(shown) === "off" ? "split" : viewOf(shown), false) || "");
        customSeed = editor.value;
      }
      customTouched = true;
      renderOrchestration();
      return S.updateControls();
    }
    orchestrationDraft = withMode(shown, followers, mode);
    renderOrchestration();
    advancedEdited();
  }

  function setBossMode(keys, mode) {
    orchestrationDraft = withMode(orchestrationShown(), new Set(keys), mode);
    for (const key of keys) followers?.delete(key);
    // With no boss left for the text being written to turn on, the control shows the modes as they
    // are again; the text stays in the editor.
    if (followers && !orchestration.bosses.some((boss) => boss.keys.some((key) => followers.has(key)))) orchestrationView = null;
    resetView();
    renderOrchestration();
    advancedEdited();
  }

  function saveCustom() {
    const text = customRoleText($("custom-text").value);
    if (!text.trim()) return showNotice(AN.L("自定义规则不能为空；不想写入时选「关闭」", "Custom rules cannot be empty; choose “Off” if you don’t want to write rules"), true);
    $("custom-text").value = text;
    const doc = { ...orchestrationShown(), custom: text };
    orchestrationDraft = orchestrationView === "custom" && followers ? withMode(doc, followers, "custom") : doc;
    advancedEdited();
  }

  // One row per boss under 高级, to set one apart from the mode above.
  function renderBossModes() {
    const box = $("orchestration-bosses");
    if (!orchestration || orchestration.error) return box.replaceChildren();
    const focusKey = document.activeElement?.dataset?.focusKey;
    const shown = orchestrationShown();
    const written = Boolean(savedCustom().trim());
    const row = (key, label, tile, mode, keys) => el("div", { className: "s-row is-compact" },
      el("span", { className: "s-label" }, tile, label),
      reviewSelect(`boss/${key}`, AN.L(`${label}的档位`, `Preset for ${label}`), mode,
        Object.entries(ORCHESTRATION_NAMES).map(([value, text]) => [value, text, value === "custom" && !written && mode !== value]), (next) => setBossMode(keys, next)));
    const bLabels = (boss) => (AN.bossLabels ? AN.bossLabels(boss) : boss.labels || []);
    box.replaceChildren(...orchestration.bosses.map((boss) => {
      const labels = bLabels(boss);
      return row(boss.keys[0], labels.join(AN.L("、", ", ")),
        AN.hostTile ? AN.hostTile(boss.mark, labels[0]) : null, bossMode(shown, boss), boss.keys);
    }),
    row(LATER, AN.L("之后新接入的主管", "Supervisors connected later"), null, shown.preset, [LATER]));
    if (focusKey) box.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
  }
  // The bosses that are not on the mode shown, named beside it.
  function othersText() {
    const shown = orchestrationShown();
    const bLabels = (boss) => (AN.bossLabels ? AN.bossLabels(boss) : boss.labels || []);
    return orchestration.bosses.filter((boss) => bossMode(shown, boss) !== orchestrationView && orchestrationView !== "custom")
      .map((boss) => {
        const labels = bLabels(boss);
        return AN.L(`${labels.join("、")}：${ORCHESTRATION_NAMES[bossMode(shown, boss)]}`, `${labels.join(", ")}: ${ORCHESTRATION_NAMES[bossMode(shown, boss)]}`);
      }).join(AN.L("；", "; "));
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
    const bLabels = (boss) => (AN.bossLabels ? AN.bossLabels(boss) : boss.labels || []);
    const names = on.flatMap(bLabels).join(AN.L("、", ", "));
    return on.length ? AN.L(`${names} 已启用编排，用“编排”里的工位派活；单独干活只提供给未启用编排的主管。`, `${names} use orchestration and dispatch through the seats in Orchestration; solo tasks are offered only to supervisors without orchestration.`) : "";
  }

  function seatRow(group, label, name, seat, onSet, unset = SEAT_UNSET, scene = "task", sub = false, weighted = false) {
    return seatBlock(el("div", { className: `s-row${sub ? " is-sub" : ""}` },
      el("span", { className: "s-label" }, label),
      el("div", { className: "s-seat" }, ...seatSelects(group, name, seat, onSet, unset, undefined, scene))), group, name, seat, onSet, scene, weighted);
  }
  // Task seats draw their candidates by weight while the seat table's random switch is on.
  const randomTiers = () => Boolean(seatsModule()?.randomCandidates?.());

  // Sets one key of the document, or leaves it out.
  function setOption(key, value) {
    const { [key]: _, ...rest } = orchestrationShown();
    orchestrationDraft = value === undefined ? rest : { ...rest, [key]: value };
    renderOrchestration();
    advancedEdited();
  }

  // Whether the boss may call meetings without being asked in meetings-only mode (off by default).
  const meetingsOnlyOn = (doc) => doc.meetings_options?.meetings === true;

  // How much of the work the boss does itself: two switches of the file that exclude each other.
  const shareOf = (doc) => (doc.lead_only === true ? "lead_only" : doc.boss_core === true ? "boss_core" : "auto");
  function setShare(value) {
    const { lead_only: _, boss_core: __, ...rest } = orchestrationShown();
    orchestrationDraft = value === "auto" ? rest : { ...rest, [value]: true };
    renderOrchestration();
    advancedEdited();
  }

  // Split work's own two switches, both off by default, saved as the ones that are on, whoever picks the seats.
  const splitOptionOn = (doc, field) => doc.split_options?.[field] === true;
  function setSplitOption(field, on) {
    const options = Object.fromEntries(Object.entries({ ...orchestrationShown().split_options, [field]: on }).filter(([, value]) => value === true));
    setOption("split_options", Object.keys(options).length ? options : undefined);
  }

  // A switch lives in the control column; its words and hint are the row's label.
  function switchRow(focusKey, checked, onChange, label, tip, sub = false) {
    const id = `switch-${focusKey.replace(/[^\w-]/g, "-")}`;
    return el("div", { className: `s-row${sub ? " is-sub" : ""}` },
      el("label", { className: "s-label", htmlFor: id }, label, tip ? settingTip(tip) : null),
      el("input", { type: "checkbox", id, className: "switch-input", dataset: { focusKey }, checked, onChange: (e) => onChange(e.target.checked) }));
  }

  function shareRow(shown) {
    const label = AN.L("主管参与多少", "Supervisor’s share");
    const choices = [["lead_only", AN.L("只编排", "Only orchestrate")], ["auto", AN.L("自动", "Auto")], ["boss_core", AN.L("亲自写主干", "Write the core")]];
    return el("div", { className: "s-row" },
      el("span", { className: "s-label" }, label, settingTip(AN.L(
        "只编排：主管只拆分、写简报和验收，活都交给员工，更慢，也更费员工额度。自动：手里已有上下文的小块工作自己做，其余派出。亲自写主干：核心设计和主干代码自己写，只派出调查、独立改动和杂活，更稳，也更费主管的额度。用蜂群模式时，主管一律只编排，「亲自写主干」对它不起作用。",
        "Only orchestrate: the supervisor splits work, writes briefs and checks results, and workers do all of it; slower, and uses more of their quota. Auto: it does small pieces it already holds the context for and hands out the rest. Write the core: it writes the core design and main code itself and hands out only investigation, independent changes and chores; steadier, and uses more of its own quota. In Swarm mode the supervisor always only orchestrates, and “Write the core” has no effect."))),
      el("div", { className: "segment-control", role: "radiogroup", "aria-label": label }, ...choices.map(([value, text]) => el("button", {
        type: "button", className: `segment-btn${shareOf(shown) === value ? " active" : ""}`, role: "radio", dataset: { focusKey: `share/${value}` },
        "aria-checked": String(shareOf(shown) === value), onClick: () => setShare(value),
      }, text))));
  }

  function renderSplitOptions(preset, editable) {
    const box = $("orchestration-split");
    box.hidden = !["meetings", "split"].includes(preset) || !editable;
    if (box.hidden) return box.replaceChildren();
    const shown = orchestrationShown();
    const meetingsLabel = AN.L("有分歧时主动开会", "Meet on disagreement");
    const meetingsTip = AN.L("打开后遇到有实质取舍或分歧的问题，主管会自己召集几个员工开会讨论再定，会用到他们的额度；关闭时只在你要求时开会。", "On: when a choice has real trade-offs or disagreement, the supervisor calls a few workers into a meeting before deciding, using their quota. Off: meetings happen only when you ask.");
    if (preset === "meetings") {
      box.replaceChildren(switchRow("meetings/meetings", meetingsOnlyOn(shown), (on) => setOption("meetings_options", on ? { meetings: true } : undefined), meetingsLabel, meetingsTip));
      return;
    }
    const focusKey = document.activeElement?.dataset?.focusKey;
    box.replaceChildren(
      shareRow(shown),
      switchRow("split/parallel-writes", splitOptionOn(shown, "parallel_writes"), (on) => setSplitOption("parallel_writes", on),
        AN.L("允许同时改多处代码", "Parallel code changes"),
        AN.L("打开后，计划确认后互不依赖的写入任务（含主管自己改文件）由主管决定是否同时进行；关闭时须你对当前任务指明，否则一次只进行一个。", "On: once the plan is confirmed, the supervisor decides whether independent write tasks, its own edits included, run at the same time. Off: they run one at a time unless you say so for the task.")),
      switchRow("split/meetings", splitOptionOn(shown, "meetings"), (on) => setSplitOption("meetings", on), meetingsLabel, meetingsTip),
      ...(AN.extensions?.()?.specialists === false ? [] : [switchRow("auto-specialists", shown.auto_specialists !== false,
        (on) => setOption("auto_specialists", on ? undefined : false),
        AN.L("主动使用专业员工", "Auto-use specialists"),
        AN.L("开启后，自动选位与主管会按职责主动匹配已配置的专业员工。关闭后，仅在你明确点名时调用。未配置专业员工时等同关闭。", "When on, automatic selection and the supervisor match configured specialists by responsibility. When off, only specialists you name are used. With no specialists configured, this has no effect."))]));
    if (focusKey) box.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
  }

  // The language of what the App writes into the supervisors' rules files, apart from the interface
  // language. Picking one, or writing again, rewrites the connected supervisors' files at once.
  async function saveRulesLanguage(language) {
    if (languageBusy || !orchestration) return;
    languageBusy = true;
    renderRulesLanguage();
    try {
      const data = await postJson("/app/orchestration/language", { language });
      loadSeq++;
      orchestration.rules_language = data.rules_language;
      takeRules(data);
      // The page's own copies of the generated lines are in the old language until read again.
      await loadOrchestration();
      const failed = (data.failures || []).map((one) => AN.L(`${one.path}（${one.error}）`, `${one.path} (${one.error})`));
      showNotice(failed.length
        ? AN.L(`规则语言已保存，但 ${failed.join("、")} 未能写入`, `Rules language saved, but failed to write ${failed.join(", ")}`)
        : AN.L("规则文件已同步", "Rules files synced"), failed.length > 0);
    } catch (error) {
      showNotice(AN.L(`规则语言没有保存：${error.message}`, `The rules language was not saved: ${error.message}`), true);
    } finally {
      languageBusy = false;
      renderRulesLanguage();
    }
  }

  function renderRulesLanguage() {
    const box = $("orchestration-language");
    const current = orchestration?.rules_language;
    const languages = [["zh", AN.L("中文", "Chinese")], ["en", "English"]];
    box.hidden = !current;
    if (box.hidden) return box.replaceChildren();
    const focusKey = document.activeElement?.dataset?.focusKey;
    const label = AN.L("规则语言", "Rules language");
    box.replaceChildren(el("div", { className: "s-row" },
      el("span", { className: "s-label" }, label, settingTip(AN.L(
        "写进主管全局规则的编排说明和通用记忆说明用哪种语言。它和界面语言分开，切换界面语言不会改动规则文件。在这里切换会立即重写已接入主管的规则文件；自定义规则和已有的记忆内容保持原文。「同步」按当前语言重新写入一次。",
        "The language of the orchestration and General memory instructions written to the supervisors’ global rules. It is separate from the interface language, so changing that never touches the rules files. Switching here rewrites the connected supervisors’ rules files at once; custom rules and existing memories stay as written. Sync writes the files again in the current language."))),
      el("div", { className: "s-control" },
        el("div", { className: "segment-control", role: "radiogroup", "aria-label": label }, ...languages.map(([value, text]) => el("button", {
          type: "button", className: `segment-btn${current === value ? " active" : ""}`, role: "radio", dataset: { focusKey: `rules-language/${value}` },
          "aria-checked": String(current === value), disabled: languageBusy, onClick: () => { if (orchestration.rules_language !== value) void saveRulesLanguage(value); },
        }, text))),
        el("button", { type: "button", dataset: { focusKey: "rules-language/sync" }, disabled: languageBusy, onClick: () => void saveRulesLanguage(orchestration.rules_language) },
          languageBusy ? AN.L("同步中…", "Syncing…") : AN.L("同步", "Sync")))));
    if (focusKey) box.querySelector?.(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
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
    // An unread or broken file cannot take edits: nothing here could be saved.
    const editable = Boolean(orchestration) && !orchestration.error;
    $("orchestration-others").textContent = editable ? othersText() : "";
    seatsModule()?.renderFront?.();
    renderBossModes();
    renderSplitOptions(preset, editable);
    S.meetings.renderMeetingSettings(preset, editable);
    renderRulesLanguage();
    $("orchestration-custom").hidden = !editable || !(preset === "custom" || usesCustom(orchestrationShown()));
    renderCustomState();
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
    renderRules();
    window.AgentNaveT3Seats?.render();
    S.syncScopeViews?.();
  }

  // What follows a save without touching a control: the alerts, the rules text and the files list.
  function renderRules() {
    renderAlerts();
    renderOrchestrationText();
    renderRuleFiles();
    renderCustomState();
  }

  // What needs the user stays above every fold: files that cannot be read, choices the server refused
  // and rules files it could not write.
  function renderAlerts() {
    const box = $("orchestration-alerts");
    const alert = (title, ...lines) => el("div", { className: "s-alert is-bad", role: "alert" }, el("div", { className: "s-alert-body" },
      el("strong", {}, title), ...lines.map((line) => el("p", {}, line))));
    const unwritten = (orchestration?.files || []).filter((file) => file.target && !file.current);
    box.replaceChildren(...[
      orchestration?.error && alert(AN.L("编排配置（orchestration.json）有错误，暂时不能保存", "Orchestration config (orchestration.json) has errors and cannot be saved"), orchestration.error),
      ...(seatsModule()?.alerts?.(alert) || []),
      S.refusedSave("t3") && alert(AN.L("T3 Code 工位没有保存", "T3 Code seats were not saved"), S.refusedSave("t3")),
      window.AgentNaveT3Seats?.problem?.() && alert(AN.L("T3 Code 工位没有保存", "T3 Code seats were not saved"), window.AgentNaveT3Seats.problem()),
      unwritten.length && alert(AN.L("主管的规则文件没有写入", "Some supervisors’ rules files were not written"), ...unwritten.map((file) => `${file.path}${AN.L("：", ": ")}${fileState(file)[1]}`)),
      residueAlert(),
    ].filter(Boolean));
    $("review-alerts").replaceChildren(...[
      ...(window.AgentNaveReviewSwitches?.alerts(alert) || []),
      S.reviewError && alert(AN.L("评审工位配置（review-slots.json）有错误，暂时不能保存", "Review seats config (review-slots.json) has errors and cannot be saved"),
        AN.L(`${S.reviewError}。请修复数据目录里的这个文件（删除会恢复默认、丢失原有设置）后重新打开设置。`, `${S.reviewError}. Fix this file in the data folder (deleting it resets to defaults and removes saved settings), then reopen Settings.`)),
    ].filter(Boolean));
  }

  // The custom text's lines still asking for seat="auto", in red, while the boss picks the seats.
  function residueAlert() {
    const lines = $("orchestration-custom").hidden ? [] : autoResidue($("custom-text").value || "");
    return lines.length ? el("div", { id: "custom-residue", className: "s-alert is-bad", role: "note" }, el("div", { className: "s-alert-body" },
      el("p", {}, AN.L("主管自己挑工位时，自定义规则里这几行的 seat=\"auto\" 不会生效：", "While the supervisor picks seats, seat=\"auto\" in these lines of the custom rules does nothing:")),
      ...lines.map((line) => el("code", { className: "is-bad" }, line.trim())))) : null;
  }

  // Whether the editor's text is in effect, beside the button that saves it.
  function renderCustomState() {
    const unsaved = customUnsaved();
    $("custom-save").disabled = !unsaved;
    const state = $("custom-state");
    const refused = unsaved && customRefused?.text === $("custom-text").value && customRefused.message;
    state.className = `s-muted${refused ? " is-bad" : ""}`;
    state.textContent = refused || (!unsaved ? "" : savedCustom().trim() ? AN.L("有修改，保存后生效", "Edited; takes effect once saved") : AN.L("保存后才会启用自定义规则", "Custom rules turn on once saved"));
  }

  function fileState(file) {
    if (!file.target) return null;
    if (file.current) return ["written", AN.L("已写入", "Written")];
    return ["failed", file.blocked ? AN.L("经过符号链接（软链接），无法写入", "Goes through a symlink; cannot write") : AN.L("未写入", "Not written")];
  }

  function renderRuleFiles() {
    const list = $("rule-files");
    if (!orchestration) return list.replaceChildren();
    list.replaceChildren(...orchestration.files.map((file) => {
      const state = fileState(file);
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
      await postJson("/app/rules/open", { path: file.path });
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
  let reviewRead = false; // Until the first answer the slots show as being read, not as unset.
  let reviewReadError = null;

  async function loadReviewSlots() {
    const saves = S.reviewSaves;
    try {
      const take = await S.readSettled(() => apiGetReviewSlots());
      if (saves === S.reviewSaves || !reviewRead) take();
      reviewRead = true;
      reviewReadError = null;
    } catch (error) {
      reviewReadError = AN.L(`无法读取评审工位：${error.message}`, `Failed to load review slots: ${error.message}`);
      showNotice(reviewReadError, true);
    }
    renderReviewSeats();
    renderAlerts();
    S.renderCards?.();
  }

  // Every seat in use with a model its CLI's pool left out or the CLI no longer lists. Orchestration
  // seats wait unused while no boss runs orchestration.
  function seatConflicts() {
    const review = reviewSlots().map((item) => ({ name: AN.L(`${slotName(item)}评审`, `${slotName(item)} review`), seat: seatsShown()[item.id] }));
    const doc = orchestrationShown();
    const live = Boolean(doc) && [doc.preset, ...Object.values(doc.apps || {})].some(usesSeats);
    const table = live ? seatsModule()?.offeredSeats?.() || [] : [];
    return [...review, ...table]
      .flatMap((one) => [one, ...(one.seat?.fallbacks || []).map((seat, i) => ({ name: AN.L(`${one.name} · 备选 ${i + 1}`, `${one.name} · fallback ${i + 1}`), seat }))])
      .filter(({ seat }) => seat && (outOfPool(seat.provider, seat.model) || unlisted(seat.provider, seat.model)));
  }
  const seatConflictText = ({ name, seat }) => AN.L(`${name} 用的 ${modelText(seat.provider, seat.model)} 不在 ${PROVIDER_NAMES[seat.provider]} 的可用模型里`, `${name} uses ${modelText(seat.provider, seat.model)}, which is not in the available models of ${PROVIDER_NAMES[seat.provider]}`);
  const memberSaveErrors = () => configurationErrors();

  // A picked model missing from that CLI's configured models is added to the last saved
  // members.json, where the server looks for it; unsaved 员工 edits stay unsaved. A CLI with a pool
  // already configures all it may run, so a model it left out is refused instead.
  async function listSeatModel(seat) {
    for (const { provider, model, pinned } of [seat, ...(seat.fallbacks || [])]) {
      if (model || pinned) await listPickModel({ provider, model: model || pinned.model });
    }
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

  // Both halves of review-slots.json, the AgentNave slots and the T3 ones, in one write.
  async function saveReviewSlots() {
    const local = seatsShown();
    const t3Seats = window.AgentNaveT3Seats;
    const t3 = t3Seats?.reviewComplete?.() ?? S.t3ReviewSeats;
    for (const item of reviewSlots()) {
      if (local[item.id] && !sameJson(local[item.id], S.reviewSeats[item.id])) await listSeatModel(local[item.id]);
    }
    const data = await postJson("/app/review-slots", { version: 1, local, t3 });
    S.reviewSeats = local;
    S.t3ReviewSeats = t3;
    S.reviewError = null;
    if (!seatsChanged()) seatsDraft = null;
    t3Seats?.settleReview?.();
    S.reviewSaves += 1;
    return data;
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
  function seatPick(next, model, scene, account, acpProfile) {
    const effort = savedEffort(next, model, sceneEffort(scene, next, model));
    return {
      provider: next,
      ...(account ? { account } : {}),
      ...(next === "acp" && acpProfile ? { acp_profile: acpProfile } : {}),
      model,
      ...(effort ? { effort } : {}),
    };
  }
  const withFallbacks = (pick, list) => (list?.length ? { ...pick, fallbacks: list } : pick);
  // What tells two picks apart: effort does not, an account or ACP profile does.
  const pairKey = (provider, model, account, acpProfile) => `${provider}\u0000${account || ""}\u0000${provider === "acp" ? (acpProfile || "") : ""}\u0000${modelKey(provider, model)}`;
  const choiceKey = (pick, scene) => (scene === "discussion" ? S.meetings.choiceKey(pick) : pairKey(pick.provider, pick.model, pick.account, pick.acp_profile));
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
  // than the seat's own first; a meeting pins a model only once every account is already in the seat.
  function freshPick(scene, taken, own, installedOnly = false) {
    const usable = cliUsable(scene);
    let pinned = null;
    for (const provider of PROVIDERS.filter(usable).sort((a, b) => (a === own) - (b === own))) {
      if (installedOnly && !S.detected[provider]?.installed) continue;
      const models = seatModels(provider);
      if (!models.length) continue;
      for (const account of accountsOf(provider)) {
        if (scene === "discussion") {
          const choice = S.meetings.freeChoice(provider, account, taken);
          if (choice && !choice.pinned) return choice;
          pinned ||= choice;
          continue;
        }
        const free = models.filter((model) => !taken.has(pairKey(provider, model, account)));
        if (!free.length) continue;
        const preferred = slot(scene, provider).model || nativeDefault(provider).model;
        return seatPick(provider, findModel(provider, free, preferred) ?? free[0], scene, account);
      }
    }
    return pinned;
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
    if (pick.fast && !S.takesFast(provider, pick.model)) return true;
    if (scene === "discussion") return S.meetings.pinIssue(pick);
    return Boolean(pick.model) && (outOfPool(provider, pick.model) || unlisted(provider, pick.model));
  }

  // The pick's fast switch, off by default; only for a model that has a fast mode. One saved on a
  // model that no longer has it still shows, so it can be turned off (ADR-0171).
  function fastSwitch(key, name, seat, onSet) {
    const takes = S.takesFast(seat?.provider, seat?.model);
    if (!takes && !seat?.fast) return null;
    const note = takes ? AN.L("更耗额度", "Uses more quota") : AN.L("当前模型不支持", "Not on this model");
    return el("label", { className: "seat-fast", title: takes && seat.provider === "claude" ? AN.L("订阅账号从用量额度另外扣费", "Subscription accounts pay for it from usage credits") : "" },
      el("input", {
        type: "checkbox", className: "switch-input", dataset: { focusKey: `${key}/fast` }, checked: Boolean(seat.fast), "aria-label": AN.L(`${name}的 Fast（${note}）`, `Fast for ${name} (${note})`),
        onChange: (e) => {
          const { fast, ...rest } = seat;
          onSet(e.target.checked ? { ...rest, fast: true } : rest);
        },
      }),
      el("span", {}, "Fast"), el("span", { className: `s-muted${takes ? "" : " is-bad"}` }, note));
  }

  // A seat's CLI, then one of that CLI's models, then an effort or the member's default, and the
  // fast switch under them where the model has one.
  function seatSelects(key, name, seat, onSet, unset = AN.L("自动", "Auto"), modelLabel = AN.L(`${name}的模型`, `Model for ${name}`), scene = "task", taken = new Set((seat?.fallbacks || []).map((pick) => choiceKey(pick, scene)))) {
    const provider = seat?.provider || "";
    const usable = cliUsable(scene);
    const note = (p) => !usable(p) ? AN.L("（已停用）", " (turned off)")
      : seatModels(p).length ? "" : AN.L("（没有可选模型）", " (no models available)");
    const free = (p, account) => seatModels(p).filter((m) => !taken.has(pairKey(p, m, account)));
    const hasChoice = (p, account) => Boolean(scene === "discussion" ? S.meetings.freeChoice(p, account, taken) : free(p, account).length);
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
    if (scene === "discussion") {
      const pickMeeting = (value) => {
        if (!value) return onSet(null);
        const { provider: next, account } = parseCli(value);
        onSet(withFallbacks(S.meetings.freeChoice(next, account, taken), seat?.fallbacks));
      };
      return [
        reviewSelect(`${key}/cli`, AN.L(`${name}的 CLI`, `CLI for ${name}`), shownCli, [...(unset === null ? [] : [["", unset]]), ...clis], pickMeeting),
        ...S.meetings.modelSelects({ key, name, modelLabel, seat, taken, onSet, select: reviewSelect }),
      ];
    }
    const models = provider ? seatModels(provider) : [];
    const excluded = seat?.model && (outOfPool(provider, seat.model) || unlisted(provider, seat.model));
    if (seat?.model && !excluded && !hasModel(provider, models, seat.model)) models.unshift(seat.model);
    // A seat saved under the other name of a listed model shows as that model.
    const shownModel = seat?.model ? findModel(provider, models, seat.model) ?? seat.model : "";
    const levels = seat?.model ? effortLevels(provider, seat.model) : [];
    if (seat?.effort && !levels.includes(seat.effort)) levels.push(seat.effort);
    // A new CLI or model stays in the candidate's place, so it keeps the candidate's weight and ACP profile.
    const seatModel = (next, model, account, acpProfile) => withFallbacks(S.withWeight(seatPick(next, model, scene, account, acpProfile), seat?.weight), seat?.fallbacks);
    const pickCli = (value) => {
      if (!value) return onSet(null);
      const { provider: next, account } = parseCli(value);
      const ids = free(next, account);
      const preferred = slot(scene, next).model || nativeDefault(next).model;
      onSet(seatModel(next, findModel(next, ids, preferred) ?? ids[0], account, next === "acp" ? seat?.acp_profile : undefined));
    };
    const pickModel = (model) => onSet(seatModel(provider, model, seat?.account, seat?.acp_profile));
    const pickEffort = (effort) => onSet({ ...seat, effort });
    const acpProfiles = provider === "acp" ? (AN.acpProfiles?.getProfiles?.() || []) : [];
    const pickAcpProfile = (profileId) => {
      const next = { ...seat };
      if (profileId) next.acp_profile = profileId;
      else delete next.acp_profile;
      onSet(next);
    };
    const acpSelect = provider === "acp" && (acpProfiles.length > 0 || seat?.acp_profile)
      ? [reviewSelect(
        `${key}/acp-profile`,
        AN.L(`${name}的 ACP 配置`, `ACP profile for ${name}`),
        seat?.acp_profile || "",
        [
          ["", AN.L("默认配置", "Default profile")],
          ...acpProfiles.map((p) => [p.id, `${p.label || p.id} (${p.id})`]),
          ...(seat?.acp_profile && !acpProfiles.some((p) => p.id === seat.acp_profile)
            ? [[seat.acp_profile, AN.L(`${seat.acp_profile}（未在 acp.json 中）`, `${seat.acp_profile} (missing in acp.json)`), true]]
            : []),
        ],
        pickAcpProfile,
      )]
      : [];
    const efforts = !seat || !levels.length ? [["", "—"]]
      : [...(seat.effort ? [] : [["", AN.L("选一个档位", "Choose effort"), true]]), ...levels.map((l) => [l, l])];
    return [
      reviewSelect(`${key}/cli`, AN.L(`${name}的 CLI`, `CLI for ${name}`), shownCli, [...(unset === null ? [] : [["", unset]]), ...clis], pickCli),
      ...acpSelect,
      reviewSelect(`${key}/model`, modelLabel, shownModel,
        seat ? [...(excluded ? [[seat.model, AN.L(`${modelText(provider, seat.model)}（不在可用模型里）`, `${modelText(provider, seat.model)} (not available)`), true]] : []), ...models.map((m) => [m, modelChoice(provider, m), taken.has(pairKey(provider, m, seat.account, seat.acp_profile)) && !sameModel(provider, m, seat.model)])] : [["", "—"]], pickModel, !seat),
      reviewSelect(`${key}/effort`, AN.L(`${name}的思考档位`, `Effort for ${name}`), seat?.effort || "", efforts, pickEffort, !seat || !levels.length),
      fastSwitch(key, name, seat, onSet),
    ];
  }

  // One row per slot (review-main, review-quick, review-verify).
  function renderReviewSeats() {
    window.AgentNaveReviewSwitches?.render();
    const box = $("review-seats");
    if (!box) return;
    const focusKey = document.activeElement?.dataset?.focusKey;
    if (S.reviewError) {
      box.replaceChildren();
      window.AgentNaveT3Seats?.renderReview();
      S.syncScopeViews?.();
      return;
    }
    if (!reviewRead || !membersReady()) {
      box.replaceChildren(readingRow(reviewReadError));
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

  // Whether 应用's models are read: until then a seat's menus could only show wrong states.
  const membersReady = () => Boolean(S.savedSnapshot);
  const readingRow = (error = null) => el("div", { className: "s-row is-stack" }, error || S.documentError
    ? el("span", { className: "s-muted is-bad", role: "status" }, error || AN.L(`无法读取应用与模型：${S.documentError}`, `Could not read apps and models: ${S.documentError}`))
    : el("span", { className: "s-muted", role: "status" }, AN.L("正在读取…", "Loading…")));

  // Whether anything on 编排与工位 or 评审 would be lost on leaving: an incomplete card or text not saved yet.
  const seatingUnsaved = () => customUnsaved() || orchestrationChanged()
    || Boolean(seatsModule()?.changed()) || Boolean(window.AgentNaveT3Seats?.seatsChanged?.());
  const reviewUnsaved = () => seatsChanged() || Boolean(window.AgentNaveReviewSwitches?.changed())
    || Boolean(window.AgentNaveT3Seats?.reviewChanged?.()) || Boolean(window.AgentNaveSkills?.changed());
  const orchestrationUnsaved = () => seatingUnsaved() || reviewUnsaved();

  function renderBadge() {
    const saving = Boolean(S.savingNow());
    $("orchestration-badge").hidden = !seatingUnsaved() || saving;
    $("review-badge").hidden = !reviewUnsaved() || saving;
    S.syncScopeViews?.();
  }

  // The one way an edit of this page reaches its file.
  function advancedEdited() {
    const saving = S.autoSave();
    S.updateControls();
    return saving;
  }

  function redrawOrchestration() {
    if (S.deferIfPressed("orchestration", redrawOrchestration)) return;
    renderOrchestration();
    renderReviewSeats();
    window.AgentNaveSkills?.render?.();
  }

  function discardAdvanced() {
    seatsDraft = null;
    customTouched = false;
    customSeed = null;
    expandedRoles.clear();
    if (orchestration) {
      $("custom-text").value = savedCustom();
      revertOrchestration();
    }
    window.AgentNaveReviewSwitches?.discard();
    window.AgentNaveSkills?.discard();
    seatsModule()?.discard();
    window.AgentNaveT3Seats?.discard();
    redrawOrchestration();
    S.updateControls();
  }

  // Old links to 决策模型 open its row on 编排与工位, once that page is drawn.
  let decisionWanted = false;
  function openDecision() {
    decisionWanted = true;
    revealDecision();
  }
  function revealDecision() {
    if (!decisionWanted || !orchestration || $("pane-orchestration").classList.contains?.("is-loading")) return;
    decisionWanted = false;
    seatsModule()?.openDecision?.();
    $("decision-settings").children[0]?.scrollIntoView?.({ block: "center" });
  }

  function bindAdvanced() {
    for (const button of $("orchestration-presets").querySelectorAll("button")) {
      button.addEventListener("click", () => {
        if (button.dataset.preset !== orchestrationView) setMode(button.dataset.preset);
      });
    }
    $("custom-text").addEventListener("input", () => {
      customTouched = true;
      renderAlerts();
      renderCustomState();
      S.updateControls();
    });
    $("custom-save").addEventListener("click", saveCustom);
  }

  S.addSaveSection({
    name: "review", label: AN.L("评审工位", "Review seats"), save: saveReviewSlots,
    due: () => seatsChanged() || Boolean(window.AgentNaveT3Seats?.reviewDue?.()),
    draft: () => [seatsDraft, window.AgentNaveT3Seats?.reviewDraft?.()],
    revert: () => { seatsDraft = null; window.AgentNaveT3Seats?.revertReview?.(); },
  });
  S.addSaveSection({
    name: "orchestration", label: AN.L("编排", "Orchestration"), save: saveOrchestration,
    due: orchestrationChanged, draft: () => [orchestrationDraft], revert: revertOrchestration,
  });

  Object.assign(S, {
    orchestrationWanted, orchestrationChanged, loadOrchestration, orchestrationPresetText,
    renderOrchestrationText, orchestrationSupportsT3: () => orchestrationView !== "meetings", // off still gets the T3-only block
    setMode, setBossMode, saveRulesLanguage, renderRulesLanguage, setShare, setOption, saveCustom, setOrchestrationSeat, taskScopeNote, renderOrchestration, renderRules, renderRuleFiles, takeRules, redrawOrchestration,
    freshBotPick: () => freshPick("task", new Set(), null, true),
    seatsShown, seatConflicts, seatConflictText, memberSaveErrors, listSeatModel, setReviewSeat, seatSelects, seatBlock, seatRow, seatPickIssue, renderReviewSeats,
    loadReviewSlots, reviewSlots, membersReady, readingRow, accountLabel, withFallbacks, orchestrationUnsaved, renderBadge, advancedEdited, discardAdvanced, bindAdvanced, openDecision, revealDecision,
    orchestrationShown, bossMode, roleCatalog, seatPresets, roleName, renderRoleSections, orchestrationSeat, seatModels, customRoleText, autoResidue,
    reviewSeatsChanged: seatsChanged, switchRow,
  });
  S.share({
    orchestration: [() => orchestration, (v) => { orchestration = v; }],
  });
}
