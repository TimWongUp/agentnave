"use strict";
{
  // Shared Settings pieces for Orchestration and Review Settings:
  // 1) In-memory "AgentNave / T3 Code" scope switch shared by the seats and the review seats.
  // 2) Single-card expandable seat rows and custom-seat section shared by AgentNave and T3 Code seats.

  const S = AN.settings ||= {};
  const { $, el } = S;
  const L = AN.L || ((zh) => zh);
  const DIFFICULTIES = [["easy", L("简单", "Easy")], ["medium", L("中等", "Medium")], ["hard", L("困难", "Hard")]];

  let scope = "general"; // "general" | "t3", kept in memory only.
  const t3Visible = () => Boolean(window.AgentNaveT3Seats?.visible?.());
  const orchestrationScope = () => (t3Visible() ? scope : "general");

  function scopeSwitch(page) {
    const active = orchestrationScope();
    const t3On = Boolean(window.AgentNaveT3Seats?.enabled?.());
    const t3OnLabel = L("T3 Code · 已开", "T3 Code · On");
    const choices = [["general", "AgentNave", null], ["t3", t3On ? t3OnLabel : "T3 Code", t3OnLabel]];
    return el("div", {
      className: "segment-control",
      role: "radiogroup",
      "aria-label": L("配置范围", "Configuration scope"),
    }, ...choices.map(([id, text, reserve]) => {
      const selected = active === id;
      return el("button", {
        type: "button",
        className: `segment-btn${selected ? " active" : ""}`,
        role: "radio",
        "aria-checked": String(selected),
        dataset: { scope: id, focusKey: `scope/${page}/${id}`, ...(reserve ? { reserve } : {}) },
        onClick: () => setOrchestrationScope(id),
      }, text);
    }));
  }

  function renderScopeBox(box, page, show) {
    if (!box) return;
    const focusKey = document.activeElement?.dataset?.focusKey;
    const keepFocus = typeof focusKey === "string" && focusKey.startsWith(`scope/${page}/`);
    box.hidden = !show;
    if (!show) return box.replaceChildren();
    box.replaceChildren(scopeSwitch(page));
    if (keepFocus) box.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
  }

  function syncScopeViews() {
    const show = t3Visible();
    const showOrch = show && (S.orchestrationSupportsT3 ? S.orchestrationSupportsT3() : true);
    const isOrchT3 = showOrch && orchestrationScope() === "t3";
    const isRevT3 = show && orchestrationScope() === "t3";

    renderScopeBox($("orchestration-scope"), "orchestration", showOrch);
    const orchGeneral = $("orchestration-general");
    if (orchGeneral) orchGeneral.hidden = isOrchT3;
    const t3Section = $("t3-seats-section");
    if (t3Section) t3Section.hidden = !isOrchT3;

    // A broken review-slots.json is told above; there are no seats to pick then.
    const broken = Boolean(S.reviewError);
    renderScopeBox($("review-scope"), "review", show && !broken);
    const revGeneral = $("review-seats-group");
    if (revGeneral) revGeneral.hidden = broken || isRevT3;
    const t3Review = $("t3-review-seats");
    if (t3Review) t3Review.hidden = broken || !isRevT3;
  }

  function setOrchestrationScope(next) {
    const wanted = next === "t3" ? "t3" : "general";
    if (wanted === scope) return;
    scope = wanted;
    syncScopeViews();
  }

  // ---- Summary helpers ----

  function summarizeTiers(entries, showUnset = false) {
    const unset = L("未设置", "Not set");
    if (showUnset) {
      return {
        text: entries.map(([label, model]) => `${label} ${model || unset}`).join(" · "),
        unset: entries.every(([, model]) => !model),
      };
    }
    const parts = entries.filter(([, model]) => Boolean(model)).map(([label, model]) => `${label} ${model}`);
    return parts.length
      ? { text: parts.join(" · "), unset: false }
      : { text: unset, unset: true };
  }

  function summarizeNames(names) {
    const clean = names.map((one) => (one || "").trim()).filter(Boolean);
    return clean.length
      ? { text: clean.join(" · "), unset: false }
      : { text: L("未设置", "Not set"), unset: true };
  }

  // Summarizes broken/unlisted candidates across a card's configured tiers or image rows.
  function summarizeCardHealth(groups) {
    const active = (groups || []).filter((g) => g.total > 0);
    if (!active.length) return null;
    const blocked = active.filter((g) => g.broken >= g.total);
    const partial = active.filter((g) => g.broken > 0 && g.broken < g.total);
    if (!blocked.length && !partial.length) return null;
    const sep = L("、", ", ");
    const parts = [];
    if (blocked.length) {
      parts.push(L(
        `${blocked.map((g) => g.label).join(sep)}：不可用`,
        `${blocked.map((g) => g.label).join(sep)}: unavailable`,
      ));
    }
    if (partial.length) {
      parts.push(L(
        `${partial.map((g) => g.label).join(sep)}：有候选不可用`,
        `${partial.map((g) => g.label).join(sep)}: candidate unavailable`,
      ));
    }
    const title = parts.join(L("；", "; "));
    if (blocked.length === active.length) {
      return { tone: "bad", text: L("不可用", "Unavailable"), title };
    }
    if (blocked.length > 0) {
      return { tone: "bad", text: L("部分不可用", "Partially unavailable"), title };
    }
    return { tone: "warning", text: L("有候选不可用", "Candidate unavailable"), title };
  }

  // ---- Candidate weights of a random draw (ADR-0093) ----

  const WEIGHTS = Array.from({ length: 10 }, (_, i) => i + 1);
  // A candidate's weight; the file leaves out 1.
  const weightOf = (pick) => pick?.weight || 1;
  // A pick carrying a weight, left out at 1 as the file leaves it out.
  function withWeight(pick, weight) {
    if (!pick) return pick;
    const { weight: _, ...rest } = pick;
    return weight && weight !== 1 ? { ...rest, weight } : rest;
  }
  // Each candidate's chance of being drawn first, in whole percent.
  function shares(weights) {
    const total = weights.reduce((sum, one) => sum + one, 0);
    return weights.map((one) => `${Math.round((one / total) * 100)}%`);
  }
  // A labelled 1–10 weight and, beside it, the chance the candidate is drawn. Shown only while the tier is
  // drawn at random with at least two candidates; hidden, a weight stays in the draft as it was.
  function weightControl(key, name, weights, index, onPick) {
    const share = shares(weights)[index];
    return el("span", { className: "seat-weight" },
      el("span", { className: "seat-weight-label", "aria-hidden": "true" }, L("权重", "Weight")),
      el("select", {
        dataset: { focusKey: `${key}/weight` }, "aria-label": L(`${name}的权重`, `Weight of ${name}`),
        onChange: (e) => onPick(Number(e.target.value)),
      }, WEIGHTS.map((one) => el("option", { value: String(one), selected: one === weights[index] }, String(one)))),
      el("span", {
        className: "seat-share", dataset: { focusKey: `${key}/share` },
        title: L("被抽中的概率", "Chance of being drawn"),
      }, L(`抽中 ${share}`, `${share} chance`)));
  }

  // The cards of the file with those of `list` that are incomplete, so never sent, in their place or
  // at the end; null when there are none.
  function unsentCards(list, before, lacking, id) {
    const unsent = list.filter((one) => lacking.has(one[id]));
    if (!unsent.length) return null;
    const known = new Set(before.map((one) => one[id]));
    return [...before.map((old) => unsent.find((one) => one[id] === old[id]) || old), ...unsent.filter((one) => !known.has(one[id]))];
  }

  // ---- Expandable single-card seat rows ----

  function seatRowItem(item, expanded, onToggle) {
    const canExpand = item.enabled !== false;
    const forceOpen = item.expandInvalid !== false;
    const isOpen = canExpand && Boolean((forceOpen && item.invalid) || expanded.has(item.cid));
    const toggle = () => {
      if (!canExpand || (forceOpen && (item.isInvalid ? item.isInvalid() : item.invalid))) return;
      if (expanded.has(item.cid)) expanded.delete(item.cid);
      else expanded.add(item.cid);
      onToggle(item.cid, expanded.has(item.cid));
    };

    const nameEl = el("span", { className: `seat-row-name${item.nameUnset ? " is-unset" : ""}` }, item.name);
    const toggleBtn = el("button", {
      type: "button",
      className: "seat-row-toggle",
      disabled: !canExpand,
      "aria-expanded": String(isOpen),
      dataset: { focusKey: `${item.focusPrefix}/toggle` },
      onClick: toggle,
    }, el("span", { className: "seat-row-chevron", "aria-hidden": "true" }), nameEl);

    const summaryEl = el("span", {
      className: `seat-row-summary${item.summaryUnset || (!forceOpen && item.invalid) ? " is-unset" : ""}`,
      title: item.summary,
    }, item.summary);
    const statusEl = item.status ? el("span", {
      className: `badge badge-${item.status.tone} seat-row-status`,
      title: item.status.title || item.status.text,
      dataset: { focusKey: `${item.focusPrefix}/status`, status: item.status.tone },
    }, item.status.text) : null;

    // A fixed seat has no remove button; the column stays so every row lines up.
    const removeBtn = !item.onRemove ? null : el("button", {
      type: "button",
      className: "ds-remove seat-row-remove",
      "aria-label": L(`删除${item.ariaTitle}`, `Delete ${item.ariaTitle}`),
      dataset: { focusKey: `${item.focusPrefix}/remove` },
      onClick: item.onRemove,
    }, L("删除", "Delete"));

    const enableSwitch = item.onEnable ? el("input", {
      type: "checkbox", className: "switch-input seat-row-switch", checked: item.enabled,
      "aria-label": L(`启用${item.name}`, `Enable ${item.name}`),
      dataset: { focusKey: `${item.focusPrefix}/enabled` },
      onChange: (e) => {
        const checked = e.target.checked;
        if (checked) expanded.add(item.cid);
        else expanded.delete(item.cid);
        item.onEnable(checked);
      },
    }) : null;

    const head = el("div", {
      className: `seat-row-head${canExpand ? "" : " is-disabled"}`,
      onClick: (e) => {
        if (e?.target?.closest?.("button, .setting-tip, input, select, a")) return;
        toggle();
      },
    },
    el("div", { className: "seat-row-lead" }, toggleBtn, item.tip ? S.settingTip(item.tip) : null),
    el("div", { className: "seat-row-meta" },
      item.access ? el("span", { className: "seat-row-access" }, item.access) : null,
      summaryEl,
      statusEl),
    enableSwitch || removeBtn);

    const helpers = {
      setName(text, unset = false) {
        nameEl.textContent = text;
        removeBtn?.setAttribute("aria-label", L(`删除${text}`, `Delete ${text}`));
        nameEl.className = `seat-row-name${unset ? " is-unset" : ""}`;
      },
      setSummary(text, unset = false) {
        summaryEl.textContent = text;
        summaryEl.className = `seat-row-summary${unset ? " is-unset" : ""}`;
        summaryEl.setAttribute("title", text);
      },
    };

    // Why the row is not saved yet, kept current while its fields are typed in.
    const missing = () => item.problem?.() || "";
    const hint = item.problem ? el("p", { className: "seat-row-problem", role: "status" }) : null;
    const tellMissing = () => {
      const text = missing();
      hint.textContent = text && L(`${text}，补全后自动保存`, `${text}. Saves by itself once complete`);
      hint.hidden = !text;
    };
    if (hint) tellMissing();
    const body = isOpen ? el("div", { className: "seat-row-body", ...(hint ? { onInput: tellMissing } : {}) }, ...item.renderBody(helpers), hint) : null;
    return el("div", {
      className: `seat-row${isOpen ? " is-expanded" : ""}`,
      dataset: { cid: item.cid, expanded: String(isOpen), invalid: String(Boolean(item.invalid)) },
    }, head, body);
  }

  function renderSeatRows(items, { expanded, onToggle, groupClass = "" }) {
    if (!items.length) return null;
    const cls = `s-group seat-rows-group${groupClass ? ` ${groupClass}` : ""}`;
    return el("div", { className: cls },
      el("div", { className: "s-card seat-rows-card" },
        ...items.map((item) => seatRowItem(item, expanded, onToggle))));
  }

  function customSeatHeadRows({
    key, role, description, roleMax, descriptionMax,
    onRoleInput, onDescriptionInput,
  }) {
    const text = (field, value, max, label, onInput) => el("input", {
      type: "text", className: "ds-role", maxlength: String(max), spellcheck: "false",
      autocorrect: "off", autocapitalize: "off", autocomplete: "off", value,
      "aria-label": label, placeholder: label, dataset: { focusKey: `${key}/${field}` },
      onInput: (e) => onInput(e.target.value),
      onChange: () => S.advancedEdited(), // Typing saves once the field is left.
    });
    const name = text("role", role, roleMax, L("名称", "Name"), onRoleInput);
    const duty = text("description", description, descriptionMax, L("一句话职责", "One-line duty"), onDescriptionInput);
    return [
      el("div", { className: "s-row is-sub seat-row-custom" },
        el("span", { className: "s-label" }, L("名称", "Name")),
        el("div", { className: "s-control" }, name)),
      el("div", { className: "s-row is-sub" },
        el("span", { className: "s-label" }, L("职责", "Duty")),
        el("div", { className: "s-control" }, duty)),
    ];
  }

  function imageSeatRow({ key, seat, summary, roleMax, descriptionMax, edit, modelRow, remove, invalid, isInvalid, problem }, expanded, render) {
    const title = seat.role.trim() || L("生图", "Image generation");
    return seatRowItem({
      cid: key, focusPrefix: key, name: title, nameUnset: !seat.role.trim(), ariaTitle: title, access: L("可写", "Writable"),
      tip: seat.description.trim() || null, summary: summary || L("未设置", "Not set"), summaryUnset: !summary, onRemove: remove,
      invalid, isInvalid, problem,
      renderBody: (helpers) => [
        ...customSeatHeadRows({
          key, role: seat.role, description: seat.description, roleMax, descriptionMax,
          onRoleInput: (role) => {
            edit({ role });
            helpers.setName(role.trim() || L("生图", "Image generation"), !role.trim());
          },
          onDescriptionInput: (description) => edit({ description }),
        }),
        modelRow(),
      ],
    }, expanded, render);
  }

  function renderCustomSeatSection({ items, expanded, onToggle, addId, addFocusKey, disabled, onAdd }) {
    const presets = S.seatPresets();
    // A "+" box: its hidden first option is the face; picking blank or a preset adds a card.
    const add = el("select", {
      id: addId, className: "seat-add", disabled, dataset: { focusKey: addFocusKey },
      "aria-label": L("添加自定义工位", "Add custom seat"), title: L("添加自定义工位", "Add custom seat"),
      onChange: () => {
        const preset = presets[add.value];
        if (!add.value) return;
        add.value = "";
        onAdd(preset && { role: S.roleName(preset), description: preset.scope_zh });
      },
    }, el("option", { value: "", hidden: true }, "+"),
    el("option", { value: "blank" }, L("空白", "Blank")),
    ...presets.map((preset, index) => el("option", { value: String(index) }, S.roleName(preset))));
    const rows = renderSeatRows(items, { expanded, onToggle, groupClass: "custom-seat-list" });
    return el("div", { className: "s-group custom-seat-list" },
      el("h2", { className: "s-title" }, L("自定义", "Custom"), add),
      rows ? rows.children[0] : null);
  }

  // The image cards under their title, a "+" beside it adding a blank card (no presets).
  function renderImageSeatSection({ rows, addId, addFocusKey, disabled, onAdd }) {
    const add = el("button", {
      type: "button", id: addId, className: "seat-add", disabled, dataset: { focusKey: addFocusKey },
      "aria-label": L("添加生图工位", "Add image seat"), title: L("添加生图工位", "Add image seat"), onClick: onAdd,
    }, "+");
    return el("div", { className: "s-group image-seat-list" },
      el("h2", { className: "s-title" }, L("生图", "Image generation"), add),
      rows.length ? el("div", { className: "s-card seat-rows-card" }, ...rows) : null);
  }

  Object.assign(S, {
    DIFFICULTIES,
    weightOf,
    withWeight,
    weightShares: shares,
    weightControl,
    orchestrationScope,
    setOrchestrationScope,
    syncScopeViews,
    unsentCards,
    summarizeTiers,
    summarizeNames,
    summarizeCardHealth,
    seatRowItem,
    renderSeatRows,
    customSeatHeadRows,
    imageSeatRow,
    renderCustomSeatSection,
    renderImageSeatSection,
  });
}
