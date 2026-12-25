"use strict";
// Sign-in terminal frame (ADR-0103, ADR-0153): runs the CLI named by ?session inside the
// account sign-in dialog, follows appearance changes and notifies the parent on focus and exit.
document.addEventListener("DOMContentLoaded", () => {
  const id = Number(new URLSearchParams(location.search).get("session"));
  window.addEventListener("focus", () => {
    if (window.parent && window.parent !== window) {
      const origin = !location.origin || location.origin === "null" ? "*" : location.origin;
      window.parent.postMessage({ type: "agentnave:terminal", action: "focus" }, origin);
    }
  });
  const view = new TerminalView(id, (session, code) => {
    if (window.parent && window.parent !== window) {
      const origin = !location.origin || location.origin === "null" ? "*" : location.origin;
      window.parent.postMessage({ type: "agentnave:terminal", action: "exited", session, code }, origin);
    }
  });
  AN.$("term").append(view.element);
  view.open();
  new MutationObserver(() => view.restyle()).observe(document.documentElement, {
    attributes: true, attributeFilter: ["data-theme"],
  });
});
