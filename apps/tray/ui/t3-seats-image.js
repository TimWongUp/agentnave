"use strict";
{
  // Settings -> 编排 -> T3 Code (ADR-0121): the image-generation section. Each row is one named
  // style and one T3 seat with up to four candidates; state and saving belong to t3-seats.js.

  function t3SeatImageSection({
    L, el, imageSeatRow, renderImageSeatSection, expanded, render, candidateBlock, primaryModelName, descriptionMax, roleMax, maxSeats, count,
    current, editRow, setCandidates, addRow, removeRow,
  }) {
    // What keeps one row from being saved, or null: a row may wait for its model.
    function rowProblem(row, n, named) {
      const role = row.role.trim();
      if (!role) return L(`生图工位第 ${n} 行缺少名称`, `Image seats row ${n} has no name`);
      if (named.has(role)) return L(`生图工位第 ${n} 行的名称“${role}”与前面重复`, `Image seats row ${n} repeats the name “${role}”`);
      if ([...role].length > roleMax) return L(`生图工位“${role}”的名称最多 ${roleMax} 个字`, `Image seat name “${role}” takes at most ${roleMax} characters`);
      if ([...row.description.trim()].length > descriptionMax) return L(`生图工位“${role}”的职责最多 ${descriptionMax} 个字`, `The duty of image seat “${role}” takes at most ${descriptionMax} characters`);
      return null;
    }

    // Each row's problem in order, the names before it counted as taken.
    function problems(rows) {
      const named = new Set();
      return (rows || []).map((row, index) => {
        const found = rowProblem(row, index + 1, named);
        named.add(row.role.trim());
        return found;
      });
    }

    function problem(rows) {
      return problems(rows).find(Boolean) || null;
    }

    function invalidRids(rows) {
      const found = problems(rows);
      return new Set((rows || []).filter((_, index) => found[index]).map((row) => row.rid));
    }

    function row(seat, invalidSet) {
      const key = `t3/image/${seat.rid}`;
      return imageSeatRow({
        key, seat, roleMax, descriptionMax, summary: primaryModelName(seat),
        edit: (patch) => editRow(seat.rid, patch, false),
        remove: () => removeRow(seat.rid),
        modelRow: () => candidateBlock(
          key, el("div", { className: "s-label" }, L("模型", "Model")), seat.role,
          seat.candidates, (next) => setCandidates(seat.rid, next), L("未设置", "Not set"),
        ),
        invalid: invalidSet.has(seat.rid), isInvalid: () => invalidRids(current()).has(seat.rid),
      }, expanded, render);
    }

    function section(rows) {
      const invalidSet = invalidRids(rows);
      return renderImageSeatSection({
        rows: (rows || []).map((seat) => row(seat, invalidSet)), addId: "t3-add-image", addFocusKey: "t3/add-image",
        disabled: count() >= maxSeats, onAdd: addRow,
      });
    }

    return { problem, section };
  }

  window.AgentNaveT3SeatsImage = t3SeatImageSection;
}
