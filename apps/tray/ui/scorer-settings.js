"use strict";
{
  const { h, $, L, load, post } = AN;
  const root = $("scorer-settings");
  const MAX_DIRS = 20;

  let settingsData = null;
  let decisionData = null;
  let busy = false;
  let loadSeq = 0;

  function say(text, bad = false) {
    const notice = $("notice");
    if (!notice) return;
    notice.textContent = text;
    notice.classList.toggle("error", bad);
  }

  function currentScorer() {
    const scorer = settingsData?.settings?.scorer;
    return {
      default_source: scorer?.default_source ?? null,
      allowed_dirs: Array.isArray(scorer?.allowed_dirs) ? [...scorer.allowed_dirs] : [],
    };
  }

  function configuredProviders() {
    const providers = Array.isArray(decisionData?.providers) ? decisionData.providers : [];
    const keys = decisionData?.keys || {};
    return providers.filter((provider) => keys[provider.id] === true);
  }

  async function saveScorer(nextScorer) {
    if (busy || !settingsData || settingsData.error) return false;
    busy = true;
    render();
    try {
      await post("/app/settings", { version: 1, scorer: nextScorer });
      settingsData = {
        ...settingsData,
        settings: { ...settingsData.settings, scorer: nextScorer },
        error: null,
        scorer_error: null,
      };
      say(L("已保存", "Saved"));
      return true;
    } catch (err) {
      say(err.message || L("保存失败", "Failed to save"), true);
      return false;
    } finally {
      busy = false;
      render();
    }
  }

  async function pickAndAddDir() {
    if (busy || !settingsData || settingsData.error) return;
    const cur = currentScorer();
    if (cur.allowed_dirs.length >= MAX_DIRS) return;
    busy = true;
    render();
    try {
      const picked = await post("/app/settings/scorer/pick", {});
      const dir = typeof picked?.path === "string" ? picked.path : "";
      if (!dir) return;
      if (cur.allowed_dirs.includes(dir)) {
        say(L("该目录已在允许列表中", "Directory is already allowed"));
        return;
      }
      const nextScorer = { ...cur, allowed_dirs: [...cur.allowed_dirs, dir] };
      await post("/app/settings", { version: 1, scorer: nextScorer });
      settingsData = {
        ...settingsData,
        settings: { ...settingsData.settings, scorer: nextScorer },
        error: null,
        scorer_error: null,
      };
      say(L("已保存", "Saved"));
    } catch (err) {
      say(err.message || L("添加目录失败", "Failed to add directory"), true);
    } finally {
      busy = false;
      render();
    }
  }

  function removeDir(index) {
    const cur = currentScorer();
    return saveScorer({
      ...cur,
      allowed_dirs: cur.allowed_dirs.filter((_, i) => i !== index),
    });
  }

  function renderDefaultSourceRow(cur, disabled) {
    const label = L("默认来源", "Default source");
    const configured = configuredProviders();
    const selected = cur.default_source || "";
    // A saved source keeps showing after its key is removed: scoring still asks it first.
    if (selected && !configured.some((provider) => provider.id === selected)) {
      const known = (decisionData?.providers || []).find((provider) => provider.id === selected);
      configured.push(known || { id: selected, name_zh: selected, name_en: selected });
    }
    const options = [
      h("option", { value: "", selected: selected === "" }, L("跟随决策模型", "Follow decision model")),
      ...configured.map((provider) =>
        h("option", { value: provider.id, selected: provider.id === selected }, L(provider.name_zh, provider.name_en)),
      ),
    ];
    const select = h("select", {
      id: "scorer-default-source",
      "aria-label": label,
      disabled,
    }, ...options);
    select.value = selected;
    select.addEventListener("change", () => {
      const latest = currentScorer();
      void saveScorer({ ...latest, default_source: select.value || null });
    });
    return h("div.s-row", {},
      h("label.s-label", { for: "scorer-default-source" }, label),
      select,
    );
  }

  function renderAllowedDirsRow(cur, disabled) {
    const label = L("允许目录", "Allowed directories");
    const labelId = "scorer-allowed-dirs-label";
    const listItems = cur.allowed_dirs.map((dir, index) => {
      const removeBtn = h("button.scorer-dir-remove", {
        type: "button",
        disabled,
        "aria-label": L(`移除 ${dir}`, `Remove ${dir}`),
      }, L("移除", "Remove"));
      removeBtn.addEventListener("click", () => void removeDir(index));
      return h("div.scorer-dir-row", { role: "listitem" },
        h("code.s-value.is-mono.scorer-dir-path", { title: dir }, dir),
        removeBtn,
      );
    });

    const addBtn = h("button", {
      id: "scorer-add-dir",
      type: "button",
      disabled: disabled || cur.allowed_dirs.length >= MAX_DIRS,
      "aria-label": L("添加目录", "Add directory"),
    }, L("添加目录", "Add directory"));
    addBtn.addEventListener("click", () => void pickAndAddDir());

    const stack = h("div.s-stack", { role: "region", "aria-labelledby": labelId },
      listItems.length ? h("div.scorer-dir-list", { role: "list", "aria-labelledby": labelId }, ...listItems) : null,
      h("div.scorer-dir-actions", {}, addBtn),
    );

    return h("div.s-row", {},
      h("span.s-label", { id: labelId }, label),
      stack,
    );
  }

  function render() {
    if (!root || !settingsData) return;
    const cur = currentScorer();
    const disabled = busy || Boolean(settingsData.error);
    root.replaceChildren(
      h("div.s-group", {},
        h("div.s-card", {},
          renderDefaultSourceRow(cur, disabled),
          renderAllowedDirsRow(cur, disabled),
        ),
      ),
    );
  }

  async function refresh() {
    if (!root || busy) return;
    const seq = ++loadSeq;
    try {
      const [settingsRes, decisionRes] = await Promise.all([
        load("/app/settings"),
        load("/app/decision-seats").catch(() => null),
      ]);
      if (seq !== loadSeq) return;
      settingsData = settingsRes;
      if (decisionRes) decisionData = decisionRes;
      const scorerErr = settingsData?.error || settingsData?.scorer_error;
      if (scorerErr) say(scorerErr, true);
      render();
    } catch (err) {
      if (seq !== loadSeq) return;
      say(err.message || L("无法读取打分器设置", "Failed to load scorer settings"), true);
    }
  }

  const visible = () => !$("pane-scorer")?.hidden && !document.hidden;
  document.addEventListener("visibilitychange", () => visible() && refresh());
  addEventListener("focus", () => visible() && refresh());
  addEventListener("hashchange", () => visible() && refresh());
  window.AgentNaveScorerSettings = { load: refresh };
  if (!$("pane-scorer")?.hidden) void refresh();
}
