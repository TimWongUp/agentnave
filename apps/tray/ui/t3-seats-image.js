"use strict";
{
  // Settings -> 编排 -> T3 Code (ADR-0121): the image-generation section. Each row is one named
  // style and one T3 seat with up to four candidates; state and saving belong to t3-seats.js.

  function t3SeatImageSection({
    L, el, seatRowItem, candidateBlock, roleMax, maxSeats, count,
    editRow, setCandidates, addRow, removeRow,
  }) {
    // What keeps the rows from being saved, or null: a row may wait for its model.
    function problem(rows) {
      const seen = new Set();
      for (const [index, row] of (rows || []).entries()) {
        const n = index + 1;
        const role = row.role.trim();
        if (!role) return L(`生图工位第 ${n} 行缺少名称`, `Image seats row ${n} has no name`);
        if (seen.has(role)) return L(`生图工位第 ${n} 行的名称“${role}”与前面重复`, `Image seats row ${n} repeats the name “${role}”`);
        if ([...role].length > roleMax) return L(`生图工位“${role}”的名称最多 ${roleMax} 个字`, `Image seat name “${role}” takes at most ${roleMax} characters`);
        seen.add(role);
      }
      return null;
    }

    // One named style: its name, its candidate list and its delete button at the row's end.
    function row(seat, index) {
      const key = `t3/image/${seat.rid}`;
      const rowLabel = (text) => text.trim() || L(`生图工位第 ${index + 1} 行`, `Image seats row ${index + 1}`);
      const name = rowLabel(seat.role);
      let removeBtn = null;
      const nameInput = el("input", {
        type: "text", className: "ds-role", maxlength: String(roleMax), spellcheck: "false", autocorrect: "off",
        autocapitalize: "off", autocomplete: "off", value: seat.role,
        "aria-label": L("名称", "Name"), placeholder: L("名称", "Name"), dataset: { focusKey: `${key}/role` },
        onInput: (e) => {
          editRow(seat.rid, { role: e.target.value }, false);
          const nextName = rowLabel(e.target.value);
          removeBtn?.setAttribute("aria-label", L(`删除${nextName}`, `Delete ${nextName}`));
        },
      });
      const block = candidateBlock(
        key,
        el("div", { className: "s-label" }, nameInput),
        name,
        seat.candidates || [],
        (nextList) => setCandidates(seat.rid, nextList),
        L("未设置", "Not set"),
        false,
      );
      // The add-fallback button goes in before the delete button, which stays in the last column.
      const main = block.className === "s-wrap" ? block.children[0] : block;
      removeBtn = el("button", {
        type: "button", className: "ds-remove", "aria-label": L(`删除${name}`, `Delete ${name}`),
        dataset: { focusKey: `${key}/remove` }, onClick: () => removeRow(seat.rid),
      }, L("删除", "Delete"));
      main.children[1].appendChild(removeBtn);
      return block;
    }

    function section(rows) {
      return el("div", { className: "s-group image-seat-list" },
        el("h2", { className: "s-title" }, L("生图", "Image generation")),
        el("div", { className: "s-card seat-rows-card" },
          ...(rows || []).map((seat, at) => seatRowItem({ inline: true, renderBody: () => [row(seat, at)] })),
          el("div", { className: "s-row" },
            el("button", {
              type: "button", id: "t3-add-image", className: "ds-add-row", disabled: count() >= maxSeats,
              dataset: { focusKey: "t3/add-image" }, onClick: addRow,
            }, L("添加生图工位", "Add image seat")))));
    }

    return { problem, section };
  }

  window.AgentNaveT3SeatsImage = t3SeatImageSection;
}
