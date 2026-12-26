"use strict";
// Static-only entry: serve ui/ and open preview.html?mock&page=chat&scene=live, or preview.html?mock&demo for an office at work.
// Neither this loader nor mock.js is embedded in the App.
(async () => {
  const params = new URLSearchParams(location.search);
  if (!params.has("mock")) return;
  const page = ["chat", "panel", "settings", "score"].includes(params.get("page")) ? params.get("page") : "chat";
  const response = await fetch(`${page}.html`);
  if (!response.ok) throw new Error(`Preview: ${response.status}`);
  const html = new DOMParser().parseFromString(await response.text(), "text/html");
  for (const node of html.querySelectorAll("script[src], link[rel=stylesheet]")) {
    const attr = node.tagName === "SCRIPT" ? "src" : "href";
    const path = node.getAttribute(attr);
    node.setAttribute(attr, path === "/avatars.js" ? "avatars/avatars.js" : path.replace(/^\/(chat|panel|settings|manage|score)\//, ""));
  }
  // Install fetch before avatars and common.js ask for character settings.
  const mock = html.createElement("script");
  mock.src = "mock.js";
  mock.defer = true;
  html.querySelector("script[src]").before(mock);
  html.head.append(document.querySelector("link[rel=icon]")); // the browser asks for a favicon otherwise, and there is none
  if (["light", "dark"].includes(params.get("theme"))) html.documentElement.dataset.theme = params.get("theme");
  const styles = ["clockwork", "tide"], style = params.get("style");
  if (styles.includes(style)) html.documentElement.dataset.officeTheme = style;
  html.documentElement.dataset.officeTone = params.get("tone") === "a" ? "a" : "b"; // clockwork, lighter or fuller: for choosing one
  if (params.get("language") === "en") html.documentElement.lang = "en";
  document.open();
  document.write("<!doctype html>" + html.documentElement.outerHTML);
  document.close();
  if (page !== "chat") return;
  // The office's themes, one press apart: the App has them in its settings.
  addEventListener("load", () => {
    const bar = document.createElement("div");
    Object.assign(bar.style, { position: "fixed", zIndex: 40, right: "45%", bottom: "54px", display: "flex", gap: "4px", padding: "4px", borderRadius: "10px", background: "var(--bg)", font: "12px system-ui" });
    bar.id = "preview-style";
    for (const [i, name] of ["机芯", "潮汐"].entries()) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "pod-talk";
      button.textContent = name;
      button.onclick = () => dispatchEvent(new CustomEvent("agentnave:preferences", { detail: { office_theme: styles[i] } }));
      bar.append(button);
    }
    for (const [tone, name] of [["a", "淡"], ["b", "浓"]]) {
      const button = document.createElement("button");
      Object.assign(button, { type: "button", className: "pod-talk", textContent: name });
      button.onclick = () => { document.documentElement.dataset.officeTone = tone; };
      bar.append(button);
    }
    if (params.has("demo")) {
      const play = document.createElement("button");
      Object.assign(play, { type: "button", className: "pod-talk", textContent: "暂停" });
      play.onclick = () => {
        const paused = play.textContent === "暂停";
        play.textContent = paused ? "播放" : "暂停";
        dispatchEvent(new CustomEvent("agentnave:demo", { detail: { paused } }));
      };
      bar.append(play);
    }
    document.body.append(bar);
    const beside = () => { const cam = document.querySelector(".cam")?.getBoundingClientRect(); if (cam?.width) bar.style.right = `${innerWidth - cam.left + 6}px`; };
    beside();
    addEventListener("resize", beside);
  });
})().catch(error => { document.body.textContent = error.message; });
