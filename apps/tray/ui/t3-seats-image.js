"use strict";
{
  // Settings -> 编排与工位 -> T3 Code (ADR-0121): the image-generation section. Each row is one named
  // style and one T3 seat with up to four candidates; state and saving belong to t3-seats.js.

  function t3SeatImageSection({
    L, el, imageSeatRow, renderImageSeatSection, expanded, render, candidateBlock, primaryModelName, descriptionMax, roleMax, maxSeats, lacks, count,
    editRow, setCandidates, addRow, removeRow,
  }) {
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
        invalid: Boolean(lacks(seat.rid)), isInvalid: () => Boolean(lacks(seat.rid)), problem: () => lacks(seat.rid),
      }, expanded, render);
    }

    function section(rows) {
      return renderImageSeatSection({
        rows: rows.map(row), addId: "t3-add-image", addFocusKey: "t3/add-image",
        disabled: count() >= maxSeats, onAdd: addRow,
      });
    }

    return { section };
  }

  window.AgentNaveT3SeatsImage = t3SeatImageSection;
}
