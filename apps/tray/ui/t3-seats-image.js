"use strict";
{
  // Settings -> 编排 -> T3 Code (ADR-0121): the image-generation section. Each row is one named
  // style and one T3 seat with up to four candidates; state and saving belong to t3-seats.js.

  function t3SeatImageSection({
    L, el, imageSeatRow, expanded, render, candidateBlock, primaryModelName, descriptionMax, roleMax, maxSeats, count,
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

    function row(seat) {
      const key = `t3/image/${seat.rid}`;
      return imageSeatRow({
        key, seat, roleMax, descriptionMax, summary: primaryModelName(seat),
        edit: (patch) => editRow(seat.rid, patch, false),
        remove: () => removeRow(seat.rid),
        modelRow: () => candidateBlock(
          key, el("div", { className: "s-label" }, L("模型", "Model")), seat.role,
          seat.candidates, (next) => setCandidates(seat.rid, next), L("未设置", "Not set"),
        ),
      }, expanded, render);
    }

    function section(rows) {
      return el("div", { className: "s-group image-seat-list" },
        el("h2", { className: "s-title" }, L("生图", "Image generation")),
        el("div", { className: "s-card seat-rows-card" },
          ...(rows || []).map(row),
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
