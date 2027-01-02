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
  if (["linear", "orbit"].includes(params.get("layout"))) localStorage.setItem("agentnave.office.layout", params.get("layout"));
  const styles = ["clockwork", "tide", "fan"], style = params.get("style");
  if (styles.includes(style)) html.documentElement.dataset.officeTheme = style;
  if (params.get("language") === "en") html.documentElement.lang = "en";
  document.open();
  document.write("<!doctype html>" + html.documentElement.outerHTML);
  document.close();
  if (page !== "chat") return;
  // The office's themes, one press apart: the App has them in its settings.
  addEventListener("load", () => {
    const L = (zh, en) => (typeof AN !== "undefined" && AN.L ? AN.L(zh, en) : (document.documentElement.lang.startsWith("en") ? en : zh));
    const bar = document.createElement("div");
    Object.assign(bar.style, { position: "fixed", zIndex: 40, right: "45%", bottom: "54px", display: "flex", gap: "4px", padding: "4px", borderRadius: "10px", background: "var(--bg)", fontFamily: "var(--sans)", fontSize: "var(--text-xs)" });
    bar.id = "preview-style";
    const FLAT = { border: 0, padding: "4px 8px", background: "none", color: "inherit", font: "inherit", cursor: "pointer" };
    const styleButtons = [
      [styles[0], () => L("机芯", "Clockwork")],
      [styles[1], () => L("潮汐", "Tide")],
      [styles[2], () => L("扇形", "Fan")],
    ].map(([themeId, label]) => {
      const button = document.createElement("button");
      button.type = "button";
      Object.assign(button.style, FLAT);
      button.textContent = label();
      button.onclick = () => dispatchEvent(new CustomEvent("agentnave:preferences", { detail: { office_theme: themeId } }));
      bar.append(button);
      return { button, label };
    });
    let paused = false;
    let play = null;
    const syncPlayLabel = () => {
      if (play) play.textContent = paused ? L("播放", "Play") : L("暂停", "Pause");
    };
    if (params.has("demo")) {
      play = document.createElement("button");
      play.type = "button";
      Object.assign(play.style, FLAT);
      syncPlayLabel();
      play.onclick = () => {
        paused = !paused;
        syncPlayLabel();
        dispatchEvent(new CustomEvent("agentnave:demo", { detail: { paused } }));
      };
      bar.append(play);
    }
    addEventListener("agentnave:language", () => {
      for (const item of styleButtons) item.button.textContent = item.label();
      syncPlayLabel();
    });
    document.body.append(bar);
    const beside = () => { const cam = document.querySelector(".cam")?.getBoundingClientRect(); if (cam?.width) bar.style.right = `${innerWidth - cam.left + 6}px`; };
    beside();
    addEventListener("resize", beside);
  });
})().catch(error => { document.body.textContent = error.message; });
