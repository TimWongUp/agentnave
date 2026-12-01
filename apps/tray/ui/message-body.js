"use strict";
(() => {
  function path(m) {
    const loc = m?.body_locator;
    if (m?.truncated !== true || !loc || typeof m.conversation !== "string" || !m.conversation)
      return null;
    const id = value => typeof value === "string" && /^[a-zA-Z0-9_-]{1,64}$/.test(value);
    const index = value => Number.isSafeInteger(value) && value >= 0;
    const part = encodeURIComponent;
    const base = `/app/conversations/${part(m.conversation)}/body/`;
    if (loc.kind === "task" && id(loc.task_id) && ["output", "prompt"].includes(loc.field))
      return `${base}task/${part(loc.task_id)}/${loc.field}`;
    if (loc.kind === "entry" && index(loc.position))
      return `${base}entry/${loc.position}`;
    if (loc.kind === "seat" && index(loc.round) && id(loc.seat_id) && ["output", "instruction"].includes(loc.field))
      return `${base}seat/${loc.round}/${part(loc.seat_id)}/${loc.field}`;
    return null;
  }

  async function fetchText(url, signal) {
    const response = await fetch(url, { signal });
    if (!response.ok) throw new Error("Message body unavailable");
    const { text } = await response.json();
    if (typeof text !== "string") throw new Error("Invalid message body");
    return text;
  }

  AN.messageBody = { path, fetchText };
})();
