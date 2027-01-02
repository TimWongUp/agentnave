"use strict";
{
  const { h, $, L, plural, load, post } = AN;
  const root = $("memory-settings");

  let memoryData = null;
  let pages = null; // GET /app/memory/pages rows; null until loaded or when it failed
  const pageDraft = { name: "", description: "" };
  const descDrafts = new Map(); // page name -> description being edited
  let confirmDelete = null; // page name whose move to the trash is being confirmed
  let busy = false;
  let loadSeq = 0;
  let permsOpen = false; // redraws replace the fold, so remember whether it was opened
  let pendingFocusKey = null; // survive busy=true disabled redraws so keyboard focus returns to the toggled chip

  function say(text, bad = false) {
    const notice = $("notice");
    if (!notice) return;
    notice.textContent = text;
    notice.classList.toggle("error", bad);
  }

  function currentApps() {
    const apps = memoryData?.apps;
    return apps && typeof apps === "object" ? { ...apps } : {};
  }

  function publishBosses() {
    if (!AN.settings || typeof AN.settings !== "object") AN.settings = {};
    AN.settings.memoryBosses = Array.isArray(memoryData?.bosses) ? memoryData.bosses : [];
    if (typeof dispatchEvent === "function" && typeof CustomEvent === "function") {
      dispatchEvent(new CustomEvent("agentnave:memory-apps-changed"));
    }
  }

  async function saveApps(nextApps, focusKey = null) {
    if (busy || !memoryData || memoryData.error) return false;
    const activeKey = typeof document !== "undefined" ? document.activeElement?.dataset?.focusKey : null;
    pendingFocusKey = focusKey || activeKey || null;
    busy = true;
    render();
    try {
      const saveRes = await post("/app/settings", {
        version: 1,
        memory: {
          root: memoryData.configured_root ?? null,
          apps: nextApps,
        },
      });
      const fresh = await load("/app/memory").catch(() => null);
      if (fresh) {
        memoryData = fresh;
      } else {
        memoryData = { ...memoryData, apps: nextApps, memory_error: null };
      }
      publishBosses();
      if (Array.isArray(saveRes?.failures) && saveRes.failures.length > 0) {
        const first = saveRes.failures[0];
        say(
          first?.error || L("已保存，但部分宿主规则或权限同步失败", "Saved, but some host updates failed"),
          true,
        );
      } else {
        say(L("已保存", "Saved"));
      }
      return true;
    } catch (err) {
      say(err.message || L("保存失败", "Failed to save"), true);
      return false;
    } finally {
      busy = false;
      render();
    }
  }

  async function pickAndRelocate() {
    if (busy || !memoryData || memoryData.error) return;
    busy = true;
    render();
    try {
      const picked = await post("/app/memory/pick", {});
      const target = typeof picked?.path === "string" ? picked.path : "";
      if (!target) return;
      const res = await post("/app/memory/relocate", { target });
      const [fresh] = await Promise.all([load("/app/memory").catch(() => null), loadPages()]);
      if (fresh) memoryData = fresh;
      if (Array.isArray(res?.failures) && res.failures.length > 0) {
        const first = res.failures[0];
        say(
          L("已迁移到新目录，部分宿主同步失败：", "Relocated, some host updates failed: ")
            + (first?.error || ""),
          true,
        );
      } else {
        say(L("已迁移到新目录，原目录已保留", "Relocated to new folder; original kept"));
      }
    } catch (err) {
      say(err.message || L("迁移目录失败", "Failed to relocate folder"), true);
    } finally {
      busy = false;
      render();
    }
  }

  // The specialist root moves through the tray's guarded switch: the new folder must be empty,
  // the old one is kept, and old app versions stop writing once it is done.
  async function pickAndSwitchSpecialists() {
    if (busy || !memoryData || memoryData.error) return;
    busy = true;
    render();
    try {
      const picked = await post("/app/memory/pick", {});
      const target = typeof picked?.path === "string" ? picked.path : "";
      if (!target) return;
      await post("/app/bots/root", { target });
      const fresh = await load("/app/memory").catch(() => null);
      if (fresh) memoryData = fresh;
      say(L("专业员工已迁移到新目录，原目录已保留", "Specialists moved to the new folder; original kept"));
    } catch (err) {
      say(err.message || L("迁移目录失败", "Failed to relocate folder"), true);
    } finally {
      busy = false;
      render();
    }
  }

  function renderRootRow({ id, label, path, disabled, onPick }) {
    const relocateBtn = h("button", {
      id: `${id}-relocate`,
      type: "button",
      disabled,
      "aria-label": `${label} · ${L("更换目录", "Relocate")}`,
    }, L("更换目录", "Relocate"));
    relocateBtn.addEventListener("click", () => void onPick());

    return h("div.s-row", {},
      h("span.s-label", { id: `${id}-root-label` }, label),
      h("div.memory-root-control", {},
        h("code.s-value.is-mono.memory-root-path", { id: `${id}-root-path`, title: path }, path || "—"),
        relocateBtn,
      ),
    );
  }

  function memoryTools(disabled) {
    const open = h("button", { type: "button", disabled, id: "memory-open" }, L("打开记忆目录", "Open memory folder"));
    open.addEventListener("click", async () => {
      try { await post("/app/memory/open", {}); }
      catch (err) { say(err.message || L("无法打开记忆目录", "Cannot open memory folder"), true); }
    });
    const preview = h("pre.memory-l0", { id: "memory-l0", hidden: true });
    const toggle = h("button", { type: "button", disabled, id: "memory-preview", "aria-controls": "memory-l0", "aria-expanded": "false" },
      L("预览常驻块（L0）", "Preview always-loaded summary (L0)"));
    toggle.addEventListener("click", async () => {
      if (preview.hidden) {
        toggle.disabled = true;
        try { preview.textContent = (await load("/app/memory/l0")).text; }
        catch (err) { say(err.message || L("无法读取常驻块", "Cannot load always-loaded summary"), true); return; }
        finally { toggle.disabled = false; }
      }
      preview.hidden = !preview.hidden;
      toggle.setAttribute("aria-expanded", String(!preview.hidden));
    });
    return h("div.s-row.is-stack", {}, h("div.s-control", {}, open, toggle), preview);
  }

  const specialistsOn = () => AN.extensions?.()?.specialists !== false;

  function renderRootRows(disabled) {
    const memoryPath = typeof memoryData?.root === "string" ? memoryData.root : "";
    const botsPath = typeof memoryData?.bots_root === "string" ? memoryData.bots_root : "";
    const botsBlocked = Boolean(memoryData?.bots_migration || memoryData?.bots_error);
    return [
      renderRootRow({
        id: "memory",
        label: L("通用记忆", "General memory"),
        path: memoryPath,
        disabled,
        onPick: pickAndRelocate,
      }),
      memoryTools(disabled),
      ...(specialistsOn() ? [renderRootRow({
        id: "specialist",
        label: L("专业员工", "Specialists"),
        path: botsPath,
        disabled: disabled || botsBlocked,
        onPick: pickAndSwitchSpecialists,
      })] : []),
    ];
  }

  // A migration under way or a damaged file blocks writes, so it stays in plain sight.
  function renderSpecialistNotes() {
    const blocked = memoryData?.bots_migration || memoryData?.bots_error;
    return specialistsOn() && typeof blocked === "string" && blocked
      ? [h("div.s-alert.is-warn.specialist-root-note", {}, h("div.s-alert-body", {}, blocked))]
      : [];
  }

  function renderConflictBanner(disabled) {
    const copies = Array.isArray(memoryData?.conflict_copies)
      ? memoryData.conflict_copies.filter((item) => typeof item === "string" && item.trim())
      : [];
    if (!copies.length) return [];
    const shown = copies.slice(0, 5);
    const rest = copies.length - shown.length;
    const listText = shown.join(L("、", ", ")) + (rest > 0 ? L(` 等共 ${copies.length} 个`, ` and ${rest} more`) : "");
    const openBtn = h("button.memory-conflict-open", { type: "button", disabled }, L("打开目录", "Open folder"));
    openBtn.addEventListener("click", async () => {
      try { await post("/app/memory/open", {}); }
      catch (err) { say(err.message || L("无法打开记忆目录", "Cannot open memory folder"), true); }
    });
    return [
      h("div.s-alert.is-warn.memory-conflict-note", {},
        h("div.s-alert-body", {},
          h("span", {}, plural(
            copies.length,
            `检测到 ${copies.length} 个云同步冲突副本，建议打开目录合并清理：`,
            `Found ${copies.length} cloud sync conflict copy. Open the folder to merge and clean up: `,
            `Found ${copies.length} cloud sync conflict copies. Open the folder to merge and clean up: `,
          )),
          h("code.is-mono.memory-conflict-list", {}, listText)),
        openBtn),
    ];
  }

  // Switching the specialist folder upgrades a v1/v2 file: say so beside that button.
  function renderUpgradeRow() {
    const version = memoryData?.bots_version;
    if (!specialistsOn() || renderSpecialistNotes().length || !Number.isInteger(version) || version >= 3) return [];
    return [h("div.s-row.specialist-upgrade-note", {}, h("span.s-muted", {}, L(
      "更换专业员工目录后，旧版应用不能再写入员工经验。",
      "After changing the specialists folder, older app versions can no longer write specialist experience.",
    )))];
  }

  async function loadPages() {
    pages = await load("/app/memory/pages").then((res) => (Array.isArray(res?.pages) ? res.pages : null)).catch(() => null);
  }

  // Add a page, edit a description, turn a page off or on, or move it to the trash; the tray
  // refreshes every Agent's memory index right after. Focus goes back to the control that was
  // used once the busy (disabled) redraw is over.
  async function editPage(route, payload, done, focusKey = null) {
    if (busy || !memoryData || memoryData.error) return;
    const activeKey = typeof document !== "undefined" ? document.activeElement?.dataset?.focusKey : null;
    pendingFocusKey = focusKey || activeKey || null;
    busy = true;
    render();
    try {
      const res = await post(`/app/memory/pages/${route}`, payload);
      done?.();
      await loadPages();
      const first = Array.isArray(res?.failures) ? res.failures[0] : null;
      if (first) say(first?.error || L("已保存，但部分宿主同步失败", "Saved, but some host updates failed"), true);
      else say(L("已保存", "Saved"));
    } catch (err) {
      say(err.message || L("保存失败", "Failed to save"), true);
    } finally {
      busy = false;
      render();
    }
  }

  function addPage() {
    const name = pageDraft.name.trim();
    const description = pageDraft.description.trim();
    if (!name) return say(L("请输入页面名", "Enter a page name"), true);
    if (!description) return say(L("请输入页面说明", "Enter a page description"), true);
    void editPage("create", { name, description }, () => {
      pageDraft.name = "";
      pageDraft.description = "";
    });
  }

  function saveDescription(name) {
    const draft = descDrafts.get(name);
    const saved = pages?.find((page) => page.name === name)?.description || "";
    if (draft != null && !draft.trim()) return say(L("请输入页面说明", "Enter a page description"), true);
    if (draft == null || draft.trim() === saved) {
      descDrafts.delete(name);
      return;
    }
    void editPage("describe", { name, description: draft.trim() }, () => descDrafts.delete(name));
  }

  function textInput(focusKey, value, label, disabled, onInput, onCommit) {
    const input = h("input.memory-page-input", {
      type: "text", value, placeholder: label, "aria-label": label, maxlength: "200",
      spellcheck: "false", autocomplete: "off", disabled, "data-focus-key": focusKey,
    });
    input.addEventListener("input", (e) => onInput(e.target.value));
    input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) onCommit(); });
    return input;
  }

  // A description is one line, but too long for its box: it shows in full, wrapped, while
  // focused and folds back to one line after.
  function descField(focusKey, value, label, disabled, onInput, onCommit) {
    const field = h("textarea.memory-page-input.memory-page-desc-field", {
      rows: "1", placeholder: label, "aria-label": label, maxlength: "200",
      spellcheck: "false", autocomplete: "off", disabled, "data-focus-key": focusKey,
    }, value);
    const fit = () => {
      field.rows = 1;
      while (field.scrollHeight > field.clientHeight && field.rows < 8) field.rows += 1;
    };
    field.addEventListener("focus", fit);
    field.addEventListener("blur", () => { field.rows = 1; field.scrollTop = 0; });
    field.addEventListener("input", (e) => {
      const flat = e.target.value.replace(/[\r\n]+/g, " ");
      if (flat !== e.target.value) e.target.value = flat;
      onInput(flat);
      fit();
    });
    field.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
      e.preventDefault?.();
      onCommit();
    });
    return field;
  }

  const pageStem = (name) => name.replace(/\.md$/, "");

  function renderPageRow(page, disabled) {
    const name = typeof page.name === "string" ? page.name : "";
    const stem = pageStem(name);
    if (page.fixed) {
      return h("div.s-row.is-compact", { "data-page": name }, h("span.s-label.memory-page-name", { title: name }, stem),
        h("span.s-muted.memory-page-desc", {}, L("常驻页", "Always-loaded page")));
    }
    const description = descDrafts.get(name) ?? (page.description || "");
    const input = descField(`page/${name}/description`, description, L("说明", "Description"), disabled,
      (value) => descDrafts.set(name, value), () => saveDescription(name));
    input.setAttribute("aria-label", L(`${stem} 的说明`, `${stem} description`));
    input.addEventListener("change", () => saveDescription(name));
    const off = Boolean(page.disabled);
    const toggleKey = `page/${name}/enabled`;
    const toggle = h("input.switch-input", {
      type: "checkbox", role: "switch", checked: !off, disabled, "data-focus-key": toggleKey,
      "aria-label": L(`启用 ${stem}`, `Use ${stem}`),
    });
    toggle.addEventListener("change", () => void editPage("disable", { name, disabled: !off }, null, toggleKey));
    const remove = h("button.memory-page-remove", {
      type: "button", disabled, "data-focus-key": `page/${name}/remove`,
      "aria-label": L(`删除 ${stem}`, `Delete ${stem}`),
    }, L("删除", "Delete"));
    remove.addEventListener("click", () => {
      confirmDelete = name;
      render();
      focusByKey(`page/${name}/keep`);
    });
    // Not the shared `.is-off`: that dims the switch and Delete as if they were unavailable.
    const row = h(`div.s-row.is-compact${off ? ".is-page-off" : ""}`, { "data-page": name },
      h("span.s-label.memory-page-name", { title: name }, stem,
        off ? h("span.memory-page-off", {}, L("已停用", "Off")) : null),
      h("div.s-control.memory-page-control", {}, input, toggle, remove));
    return confirmDelete === name ? [row, renderDeleteConfirm(name, stem, disabled)] : row;
  }

  function renderDeleteConfirm(name, stem, disabled) {
    const keep = h("button", { type: "button", disabled, "data-focus-key": `page/${name}/keep` }, L("取消", "Cancel"));
    keep.addEventListener("click", () => {
      confirmDelete = null;
      render();
      focusByKey(`page/${name}/remove`);
    });
    const go = h("button.danger", { type: "button", disabled, "data-focus-key": `page/${name}/confirm` }, L("移到废纸篓", "Move to Trash"));
    go.addEventListener("click", () => void editPage("delete", { name }, () => { confirmDelete = null; }));
    return h("div.disable-confirm", { role: "group", "aria-label": L(`确认删除 ${stem}`, `Confirm deleting ${stem}`) },
      h("p", {},
        h("strong", {}, L(`删除 ${stem}？`, `Delete ${stem}?`)),
        L(`${name} 会连同子页目录 ${stem}/（如有）一起移到废纸篓，可从废纸篓找回。`,
          `${name} and its subpage folder ${stem}/ (if any) move to the Trash, where you can restore them.`)),
      h("div.btn-group", {}, keep, go));
  }

  function renderAddRow(disabled) {
    const nameInput = textInput("page/new/name", pageDraft.name, L("页面名，eg：reading", "Page name, e.g. reading"), disabled,
      (value) => { pageDraft.name = value; }, addPage);
    nameInput.setAttribute("maxlength", "64");
    const descInput = descField("page/new/description", pageDraft.description, L("说明", "Description"), disabled,
      (value) => { pageDraft.description = value; }, addPage);
    const add = h("button", { type: "button", disabled, "data-focus-key": "page/new/add" }, L("添加", "Add"));
    add.addEventListener("click", addPage);
    return h("div.s-row.is-compact.memory-page-add", {},
      h("div.s-label", {}, nameInput),
      h("div.s-control.memory-page-control", {}, descInput, add));
  }

  function renderPagesGroup(disabled) {
    return h("div.s-group", {},
      h("h2.s-title", {},
        L("页面", "Pages"),
        h("span.s-title-aside", {}, L("说明会给做梦模型看，也列在各 Agent 的记忆目录里", "Descriptions guide auto-organize and appear in each agent's memory index")),
      ),
      h("div.s-card.memory-pages", {}, ...pages.flatMap((page) => renderPageRow(page, disabled)), renderAddRow(disabled)),
    );
  }

  function renderBossRows(disabled) {
    const bosses = Array.isArray(memoryData?.bosses) ? memoryData.bosses : [];
    if (!bosses.length) {
      return [
        h("div.s-row", {},
          h("span.s-muted", {}, L("暂无已接入的主管", "No connected supervisors")),
        ),
      ];
    }
    const chips = bosses.map((boss, index) => {
      const labels = AN.bossLabels ? AN.bossLabels(boss) : (Array.isArray(boss.labels) ? boss.labels : []);
      const keys = Array.isArray(boss.keys) ? boss.keys : [];
      const labelText = labels.join(L("、", ", "));
      const tile = AN.hostTile ? AN.hostTile(boss.mark, labels[0] || "") : null;
      const enabled = Boolean(boss.enabled);
      const focusKey = `boss/${keys[0] || index}`;
      const chip = h(tile ? "button.skill-chip" : "button.skill-chip.no-tile", {
        type: "button",
        "aria-pressed": String(enabled),
        disabled,
        "data-focus-key": focusKey,
      }, tile, labelText);
      chip.addEventListener("click", () => {
        const nextApps = currentApps();
        const next = !enabled;
        for (const key of keys) {
          nextApps[key] = next;
        }
        void saveApps(nextApps, focusKey);
      });
      return chip;
    });
    return [
      h("div.s-row.is-stack", {},
        h("div.skill-chips", {}, ...chips),
        h("span.s-muted.memory-boss-note", {},
          L("关闭开关将同时停止写入常驻记忆和采集该客户端的聊天记录",
            "Turning a switch off stops both writing resident memory and collecting chat history from that client"))),
    ];
  }

  function renderLegacyPermissions() {
    const warnings = Array.isArray(memoryData?.legacy_clean_permissions)
      ? memoryData.legacy_clean_permissions
      : [];
    if (!warnings.length) return [];
    const fold = h("details.s-fold", {},
      h("summary", {}, L("独立环境仍有目录访问权限", "Isolated environments still have directory access")),
      ...warnings.map((item) =>
        h("p.s-muted.memory-legacy-perm", { "data-account": item.account_id }, item.message || "")));
    fold.open = permsOpen;
    fold.addEventListener("toggle", () => { permsOpen = fold.open; });
    return [h("div.s-row.is-stack", {}, fold)];
  }

  function render() {
    if (!root || !memoryData) return;
    const activeEl = typeof document !== "undefined" ? document.activeElement : null;
    const focusKey = activeEl?.dataset?.focusKey || null;
    const disabled = busy || Boolean(memoryData.error);
    const bosses = Array.isArray(memoryData?.bosses) ? memoryData.bosses : [];
    const enabledCount = bosses.filter((boss) => Boolean(boss.enabled)).length;
    root.replaceChildren(
      ...renderSpecialistNotes(),
      ...renderConflictBanner(disabled),
      h("div.s-group", {},
        h("div.s-card", {}, ...renderRootRows(disabled), ...renderUpgradeRow(), ...renderLegacyPermissions()),
      ),
      ...(pages ? [renderPagesGroup(disabled)] : []),
      h("div.s-group", {},
        h("h2.s-title", {},
          L("接入的主管", "Connected supervisors"),
          bosses.length
            ? h("span.s-title-aside", {}, L(`已开启 ${enabledCount} / ${bosses.length}`, `${enabledCount} / ${bosses.length} on`))
            : null,
        ),
        h("div.s-card", {}, ...renderBossRows(disabled)),
      ),
    );
    const canRestorePending = !disabled && pendingFocusKey
      && (!activeEl || activeEl === document?.body || root.contains?.(activeEl));
    const restoreKey = focusKey || (canRestorePending ? pendingFocusKey : null);
    if (!disabled) pendingFocusKey = null;
    if (!disabled && restoreKey) focusByKey(restoreKey);
  }

  function focusByKey(key) {
    if (typeof root?.querySelector !== "function") return;
    const esc = typeof CSS !== "undefined" && typeof CSS.escape === "function"
      ? CSS.escape(key)
      : key.replace(/["\\]/g, "\\$&");
    root.querySelector(`[data-focus-key="${esc}"]`)?.focus({ preventScroll: true });
  }

  async function refresh() {
    if (!root || busy) return;
    const seq = ++loadSeq;
    try {
      const [res] = await Promise.all([load("/app/memory"), loadPages()]);
      if (seq !== loadSeq) return;
      memoryData = res;
      publishBosses();
      const memErr = memoryData?.error || memoryData?.memory_error;
      if (memErr) say(memErr, true);
      render();
    } catch (err) {
      if (seq !== loadSeq) return;
      say(err.message || L("无法读取记忆设置", "Failed to load memory settings"), true);
    }
  }

  const visible = () => !$("pane-memory")?.hidden && !document.hidden;
  document.addEventListener("visibilitychange", () => visible() && refresh());
  addEventListener("focus", () => visible() && refresh());
  addEventListener("agentnave:extensions", () => { if (memoryData && !busy) render(); });
  window.AgentNaveMemorySettings = { load: refresh };
  if (!$("pane-memory")?.hidden) void refresh();
}
