"use strict";
// Loaded before common.js on every page, so all windows use the same preferences.
window.ANAppearance = (() => {
  const root = document.documentElement;
  const light = matchMedia("(prefers-color-scheme: light)");
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const inApp = () => location.protocol === "agentnave:" || location.hostname === "agentnave.localhost";
  let theme = root.dataset.theme || "system";
  let officeTheme = root.dataset.officeTheme || "clockwork";
  let characterStyle = root.dataset.characterStyle || "static";
  let generation = 0;
  const uiReducedMotion = { get matches() {
    return root.dataset.motion === "reduce" || (root.dataset.motion !== "full" && motion.matches);
  } };
  const reducedMotion = { get matches() {
    if (root.dataset.onBattery === "true" && root.dataset.batteryStill === "true") return true;
    return uiReducedMotion.matches;
  } };

  function applyTheme() {
    root.dataset.theme = theme === "system" ? (light.matches ? "light" : "dark") : theme;
    document.querySelectorAll("[data-theme-choice]").forEach(button => {
      button.setAttribute("aria-pressed", String(button.dataset.themeChoice === theme));
    });
  }

  function applyPreferences(general) {
    if (!general) return;
    generation++;
    if (["system", "light", "dark"].includes(general.theme)) theme = general.theme;
    if (["clockwork", "tide", "fan"].includes(general.office_theme)) root.dataset.officeTheme = officeTheme = general.office_theme;
    if (["system", "reduce", "full"].includes(general.motion)) root.dataset.motion = general.motion;
    if (typeof general.battery_still === "boolean") root.dataset.batteryStill = String(general.battery_still);
    if (typeof general.pause_unfocused === "boolean") root.dataset.pauseUnfocused = String(general.pause_unfocused);
    if (["static", "video-272", "video-544"].includes(general.character_style)) {
      characterStyle = general.character_style;
      root.dataset.characterStyle = characterStyle;
    }
    applyTheme();
  }

  function publish(general, expected) {
    if (generation === expected && general) {
      window.dispatchEvent(new CustomEvent("agentnave:preferences", { detail: general }));
    }
  }

  async function saveTheme(choice) {
    const expected = generation;
    const headers = { "X-AgentNave-Action": "1", "Content-Type": "application/json" };
    const response = await fetch("/app/preferences", {
      method: "POST", headers,
      body: JSON.stringify({ general: { theme: choice } }),
    });
    if (!response.ok) throw new Error(`Preferences: ${response.status}`);
    const result = await response.json();
    publish(result.effective?.general || result.preferences?.general, expected);
  }

  async function refresh() {
    if (!inApp()) return;
    const expected = generation;
    try {
      const response = await fetch("/app/preferences", { cache: "no-store" });
      if (!response.ok) return;
      const state = await response.json();
      if (!state.preferences || state.error) return;
      publish(state.effective?.general || state.preferences.general, expected);
    } catch { /* Keep the attributes the App supplied when preferences cannot be read. */ }
  }

  function themeSwitch(h, L) {
    const entries = [
      ["system", "◐", () => L("跟随系统", "System")],
      ["light", "☀", () => L("浅色", "Light")],
      ["dark", "☾", () => L("深色", "Dark")],
    ];
    const buttons = entries.map(([choice, icon, label]) => {
      const title = label();
      const button = h("button", { type: "button", title, "aria-label": title, "data-theme-choice": choice }, icon);
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          if (inApp()) await saveTheme(choice);
          else { theme = choice; applyTheme(); }
        } catch { /* A failed write leaves the saved choice selected. */ }
        finally { button.disabled = false; }
      });
      return [button, label];
    });
    const group = h("div.theme", { role: "group", "aria-label": L("外观", "Appearance") }, ...buttons.map(([b]) => b));
    const syncLabels = () => {
      group.setAttribute("aria-label", L("外观", "Appearance"));
      for (const [button, label] of buttons) {
        const title = label();
        button.setAttribute("title", title);
        button.setAttribute("aria-label", title);
      }
    };
    addEventListener("agentnave:language", syncLabels);
    queueMicrotask(applyTheme);
    return group;
  }

  light.addEventListener("change", applyTheme);
  addEventListener("agentnave:preferences", event => applyPreferences(event.detail));
  addEventListener("focus", refresh);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  addEventListener("DOMContentLoaded", refresh);
  applyTheme();
  return { applyTheme, applyPreferences, themeSwitch, reducedMotion, uiReducedMotion,
    preferences: () => ({ theme, office_theme: officeTheme, motion: root.dataset.motion, character_style: characterStyle,
      battery_still: root.dataset.batteryStill === "true", pause_unfocused: root.dataset.pauseUnfocused !== "false" }) };
})();

// Shared lightweight motion primitives for every tray page (zero dependencies, VM-test safe).
globalThis.ANMotion = (() => {
  const root = document.documentElement;
  // The curves live in theme.css; these are the fallbacks for a page that has no theme loaded.
  function curve(name, fallback) {
    if (typeof getComputedStyle !== "function") return fallback;
    return getComputedStyle(root).getPropertyValue(name)?.trim() || fallback;
  }
  const easeOut = () => curve("--ease-out", "cubic-bezier(0.23, 1, 0.32, 1)");
  const easeInOut = () => curve("--ease-inout", "cubic-bezier(0.77, 0, 0.175, 1)");
  const reduced = () => Boolean(globalThis.ANAppearance?.uiReducedMotion?.matches);
  const visibleAndFocused = () => typeof document !== "undefined" && !document.hidden
    && !root.classList?.contains?.("paused") && !root.classList?.contains?.("blurred")
    && !root.hasAttribute?.("data-window-hidden");

  function ms(name, fallback) {
    if (typeof getComputedStyle !== "function") return fallback;
    const raw = getComputedStyle(root).getPropertyValue(name)?.trim();
    if (!raw) return fallback;
    const n = parseFloat(raw);
    if (!Number.isFinite(n)) return fallback;
    return raw.endsWith("ms") ? n : (raw.endsWith("s") ? n * 1000 : n);
  }

  function scrollBehavior() {
    return reduced() ? "auto" : "smooth";
  }

  // Single-layout vertical FLIP using offsetTop so scroll anchoring never skews deltas.
  function flipY(nodes, mutate, opts = {}) {
    const list = [...(nodes || [])].filter(n => n && typeof n.offsetTop === "number" && typeof n.animate === "function");
    if (!list.length || reduced() || !visibleAndFocused()) { mutate(); return; }
    const before = new Map();
    for (const n of list) {
      if (n.offsetParent !== null) before.set(n, n.offsetTop);
    }
    mutate();
    const duration = opts.duration ?? ms("--dur-view", 280);
    const easing = opts.easing || easeInOut();
    for (const [n, oldTop] of before) {
      if (!n.isConnected || n.offsetParent === null) continue;
      const dy = oldTop - n.offsetTop;
      if (Math.abs(dy) < 1) continue;
      n.animate(
        [{ transform: `translate3d(0, ${dy}px, 0)` }, { transform: "translate3d(0, 0, 0)" }],
        { duration, easing },
      );
    }
  }

  // Modal <dialog> entrance via WAAPI so blurred/unfocused launches never freeze at opacity 0.
  const escapes = new WeakSet();
  function dialogEnter(dialog) {
    if (!dialog || typeof dialog.animate !== "function") return;
    leaving.get(dialog)?.cancel();
    // Escape closes with the same exit, unless a handler registered earlier took the key over (it then
    // decides itself whether and how to close). Added once, after the dialog's own handlers.
    if (!escapes.has(dialog) && typeof dialog.addEventListener === "function") {
      escapes.add(dialog);
      dialog.addEventListener("cancel", (event) => {
        if (event.defaultPrevented || !dialog.open) return;
        event.preventDefault();
        dialogClose(dialog);
      });
    }
    if (!visibleAndFocused()) return;
    const isRed = reduced();
    const duration = isRed ? ms("--dur-pop", 100) : ms("--dur-pop", 210);
    const frames = isRed
      ? [{ opacity: 0 }, { opacity: 1 }]
      : [
          { opacity: 0, transform: "translate3d(0, 6px, 0) scale(0.97)" },
          { opacity: 1, transform: "translate3d(0, 0, 0) scale(1)" },
        ];
    dialog.animate(frames, { duration, easing: isRed ? "linear" : easeOut() });
  }

  // The way out mirrors dialogEnter: a short fade (and a small drop) over the dialog, then the real close.
  // Input stops at once; a dialog asked to close twice finishes once and runs every `after`; one shown again
  // mid-exit (dialogEnter) is kept. Without animation support or while the window is hidden it closes directly.
  // While it plays the dialog is still `open`, so a caller reopening it asks dialogClosing first.
  const leaving = new WeakMap();
  const dialogClosing = (dialog) => Boolean(dialog && leaving.has(dialog));
  function dialogClose(dialog, after) {
    if (!dialog) return;
    const open = leaving.get(dialog);
    if (open) { if (after) open.afters.push(after); return; }
    const finish = (afters) => {
      if (dialog.open) dialog.close?.();
      for (const fn of afters) fn?.();
    };
    if (!dialog.open || typeof dialog.animate !== "function" || !visibleAndFocused()) return finish([after]);
    const isRed = reduced();
    const frames = isRed
      ? [{ opacity: 1 }, { opacity: 0 }]
      : [{ opacity: 1, transform: "translate3d(0, 0, 0) scale(1)" }, { opacity: 0, transform: "translate3d(0, 6px, 0) scale(0.97)" }];
    dialog.style.pointerEvents = "none";
    const run = dialog.animate(frames, { duration: ms("--dur-pop-out", 150), easing: isRed ? "linear" : easeOut(), fill: "forwards" });
    const entry = { afters: [after], cancel() { leaving.delete(dialog); dialog.style.pointerEvents = ""; run.cancel(); } };
    leaving.set(dialog, entry);
    run.onfinish = () => {
      leaving.delete(dialog);
      dialog.style.pointerEvents = "";
      finish(entry.afters);
      run.cancel();
    };
  }

  // Subtle GPU-only reveal for newly shown content blocks (never loops, skips when reduced/blurred).
  // opts.duration is a number of ms or the name of a duration token; "reduce" ignores both, and a node
  // that is revealed again drops its earlier reveal first.
  const reveals = new WeakMap();
  function reveal(node, opts = {}) {
    if (!node || typeof node.animate !== "function" || !visibleAndFocused()) return null;
    reveals.get(node)?.cancel?.();
    const isRed = reduced();
    const wanted = typeof opts.duration === "string" ? ms(opts.duration, 180) : opts.duration;
    const duration = isRed ? ms("--dur-pop", 100) : (wanted ?? ms("--dur-in", 180));
    const dx = isRed ? 0 : (opts.dx || 0);
    const dy = isRed ? 0 : (opts.dy ?? 4);
    const delay = isRed ? 0 : (opts.delay || 0);
    const frames = (dx || dy)
      ? [{ opacity: 0, transform: `translate3d(${dx}px, ${dy}px, 0)` }, { opacity: 1, transform: "translate3d(0, 0, 0)" }]
      : [{ opacity: 0 }, { opacity: 1 }];
    const run = node.animate(frames, { duration, easing: isRed ? "linear" : easeOut(), delay, fill: delay ? "backwards" : "none" });
    reveals.set(node, run);
    return run;
  }

  // Sliding thumb controller for persistent segmented controls via ::before (zero extra child DOM).
  function attachThumb(container, activeSelector = '[aria-checked="true"], .active') {
    if (!container || !container.style) return { measure: () => null, apply() {}, sync() {}, destroy() {} };
    let ready = false;
    let raf = 0;
    let lastX = null;
    let lastW = null;
    let disposed = false;

    function measure() {
      if (disposed) return null;
      const btn = container.querySelector?.(activeSelector);
      const btns = container.children ? [...container.children].filter(b => b.offsetWidth > 0 && b.offsetHeight > 0) : [];
      const wrapped = btns.length > 1 && btns.some(b => Math.abs(b.offsetTop - btns[0].offsetTop) > 2);
      if (!btn || !container.offsetWidth || !btn.offsetWidth || wrapped) return null;
      return { x: btn.offsetLeft, w: btn.offsetWidth };
    }

    function apply(snap, instant = false) {
      if (disposed) return;
      if (!snap) {
        ready = false;
        lastX = lastW = null;
        container.removeAttribute?.("data-thumb-ready");
        return;
      }
      const isRed = reduced();
      if (instant || !ready || isRed) {
        ready = false;
        container.removeAttribute?.("data-thumb-ready");
      }
      if (snap.x !== lastX) {
        lastX = snap.x;
        container.style.setProperty("--thumb-x", `${snap.x}px`);
      }
      if (snap.w !== lastW) {
        lastW = snap.w;
        container.style.setProperty("--thumb-w", `${snap.w}px`);
      }
      if (!ready && !isRed && typeof requestAnimationFrame === "function") {
        cancelAnimationFrame(raf);
        raf = requestAnimationFrame(() => {
          if (!disposed && container.offsetWidth && !reduced()) {
            ready = true;
            container.setAttribute?.("data-thumb-ready", "1");
          }
        });
      }
    }

    function sync(instant = false) {
      apply(measure(), instant);
    }

    let ro = null;
    if (typeof ResizeObserver === "function") {
      ro = new ResizeObserver(() => sync(true));
      ro.observe(container);
    }
    if (typeof document !== "undefined" && document.fonts?.ready) {
      document.fonts.ready.then(() => { if (!disposed) sync(true); }, () => {});
    }
    function destroy() {
      disposed = true;
      cancelAnimationFrame(raf);
      ro?.disconnect?.();
    }
    return { measure, apply, sync, destroy };
  }

  // Batch read-then-write sync across multiple segmented controls to prevent interleaved reflows.
  function syncThumbs(thumbs, instant = false) {
    const entries = (thumbs || []).map((item) => {
      if (!item) return null;
      const thumb = typeof item.measure === "function" ? item : item.thumb;
      if (!thumb) return null;
      const force = typeof item.measure === "function" ? instant : Boolean(item.instant ?? instant);
      return { thumb, force, snap: thumb.measure() };
    }).filter(Boolean);
    for (const { thumb, force, snap } of entries) thumb.apply(snap, force);
  }

  return { get EASE_OUT() { return easeOut(); }, get EASE_INOUT() { return easeInOut(); }, reduced, visibleAndFocused, ms, scrollBehavior, flipY, dialogEnter, dialogClose, dialogClosing, reveal, attachThumb, syncThumbs };
})();
