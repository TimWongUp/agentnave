"use strict";
// Sign-in terminal frame (ADR-0103, ADR-0153): runs the CLI named by ?session inside the
// account sign-in dialog, follows appearance changes and notifies the parent on focus and exit.
document.addEventListener("DOMContentLoaded", () => {
  const params = new URLSearchParams(location.search);
  const id = Number(params.get("session"));
  const streamOutput = params.get("stream") === "1";
  const postToParent = (payload) => {
    if (window.parent && window.parent !== window) {
      const origin = !location.origin || location.origin === "null" ? "*" : location.origin;
      window.parent.postMessage(payload, origin);
    }
  };
  window.addEventListener("focus", () => {
    postToParent({ type: "agentnave:terminal", action: "focus" });
  });
  const view = new TerminalView(
    id,
    (session, code) => postToParent({ type: "agentnave:terminal", action: "exited", session, code }),
    streamOutput ? (session, text) => postToParent({ type: "agentnave:terminal", action: "output", session, text }) : null,
  );
  window.addEventListener("message", (event) => {
    if (event.data?.type === "agentnave:terminal" && event.data.action === "layout") {
      view.layout();
      view.focus();
    }
  });
  AN.$("term").append(view.element);
  view.open();
  new MutationObserver(() => view.restyle()).observe(document.documentElement, {
    attributes: true, attributeFilter: ["data-theme"],
  });
});
