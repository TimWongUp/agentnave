"use strict";
{
  const S = AN.settings ||= {};
  const { PROVIDERS, SCENE_IDS, incDocVersion } = S;
  const isRestricted = (scene) => Object.hasOwn(S.currentDoc.modes || {}, scene);

  // The CLI's one model list, shared by its scenes and seats. Once present it replaces the scene
  // lists of older files; null means any model, now or later.
  const hasPool = (provider) => Object.hasOwn(S.currentDoc.clis?.[provider] || {}, "allowed_models");
  const listedPool = (provider) => S.currentDoc.clis?.[provider]?.allowed_models || null;

  // One model can go by two names (Codex lists OpenAI models as `codex/X` behind a gateway, `X`
  // without one); the CLI's listing names the other one as `aliases`. Every check of a saved model
  // against a list goes through these, so a saved name matches either spelling.
  const listedEntry = (provider, id) => {
    const listed = S.detected[provider]?.models || [];
    return listed.find((m) => m.id === id) || listed.find((m) => m.aliases?.includes(id));
  };
  // The listed name of a model; a name the listing lacks stands for itself.
  const modelKey = (provider, id) => (id && listedEntry(provider, id)?.id) || id;
  // What to call a model on screen; what is saved stays the ID. A Claude alias (`opus`) goes by the
  // name in Claude's own picker, which says the version it stands for (`Opus 5.6`).
  const claudeLabel = (provider, id) => provider === "claude" && !AN.fullModelNames?.() && listedEntry(provider, id)?.label;
  const modelText = (provider, id) => claudeLabel(provider, id) || (AN.modelName ? AN.modelName(id) : id);
  // Claude's picker already tells its entries apart.
  const modelChoice = (provider, id) => claudeLabel(provider, id) || (AN.modelChoice ? AN.modelChoice(id) : id);
  const sameModel = (provider, a, b) => a === b || (Boolean(a) && Boolean(b) && modelKey(provider, a) === modelKey(provider, b));
  // The list's own spelling of `id`, if it has the model.
  const findModel = (provider, list, id) => (list || []).find((m) => sameModel(provider, m, id));
  const hasModel = (provider, list, id) => findModel(provider, list, id) !== undefined;
  // The name the employee settings already give a model, so one file never holds it twice.
  const savedName = (provider, id) => (id && findModel(provider, Object.keys(S.currentDoc.clis?.[provider]?.models || {}), id)) || id;

  const outOfPool = (provider, model) => Boolean(listedPool(provider)) && !hasModel(provider, listedPool(provider), model);
  // A saved model the CLI no longer lists. It is marked where it is bound but blocks no save; without
  // a listing (detection pending or failed) nothing counts as unlisted.
  const unlisted = (provider, model) => Boolean(S.detected[provider]?.models?.length) && !hasModel(provider, getAllModelIds(provider), model);

  // A model the App starts configuring keeps the CLI's own default effort until one is chosen (ADR-0028).
  function ensureCliModel(provider, modelId) {
    modelId = savedName(provider, modelId);
    if (!S.currentDoc.clis) S.currentDoc.clis = {};
    if (!S.currentDoc.clis[provider]) S.currentDoc.clis[provider] = { models: {} };
    if (!S.currentDoc.clis[provider].models) S.currentDoc.clis[provider].models = {};
    if (!Object.hasOwn(S.currentDoc.clis[provider].models, modelId)) {
      Object.defineProperty(S.currentDoc.clis[provider].models, modelId, {
        value: {}, enumerable: true, configurable: true, writable: true,
      });
    }
  }

  // What the CLI itself uses when the App sets nothing: its own default model and effort, if known.
  // A default its own listing lacks is no choice to offer, so the scene simply follows the CLI.
  function nativeDefault(provider) {
    const native = S.detected[provider]?.native || {};
    const model = native.model && !unlisted(provider, native.model) ? native.model : null;
    return { model, effort: native.effort || null };
  }

  // The level the CLI runs one model at when a call names none, if known.
  function cliEffort(provider, modelId) {
    const listed = listedEntry(provider, modelId);
    if (listed?.effort) return listed.effort;
    return sameModel(provider, modelId, nativeDefault(provider).model) ? nativeDefault(provider).effort : null;
  }

  const EFFORT_ORDER = ["off", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"];

  // A model's effort levels from low to high: its own detected levels, else its CLI's, plus any
  // configured value a probe no longer lists.
  function effortLevels(provider, modelId) {
    // A model's own list, even an empty one, is what its CLI offers; the CLI's list is the fallback.
    const own = listedEntry(provider, modelId)?.efforts;
    const detectedEfforts = Array.isArray(own) ? own : S.detected[provider]?.efforts || [];
    const saved = savedName(provider, modelId);
    const shared = S.currentDoc.clis?.[provider]?.models?.[saved] || {};
    const overrides = Object.values(S.currentDoc.modes || {})
      .map((providers) => providers?.[provider]?.overrides?.[saved])
      .filter(Boolean);
    const levels = new Set(detectedEfforts);
    for (const config of [shared, ...overrides]) {
      for (const effort of [...(config.efforts || []), config.effort]) {
        if (typeof effort === "string" && effort) levels.add(effort);
      }
    }
    const rank = (effort) => {
      const index = EFFORT_ORDER.indexOf(effort);
      return index < 0 ? EFFORT_ORDER.length : index;
    };
    return [...levels].sort((a, b) => rank(a) - rank(b));
  }

  // The level a chosen model is saved with: the one wanted when it has it, else the CLI's current
  // one, else its only one; "" when it has no levels or none can be told, so the user picks.
  function savedEffort(provider, modelId, wanted) {
    const levels = modelId ? effortLevels(provider, modelId) : [];
    if (levels.includes(wanted)) return wanted;
    const cli = cliEffort(provider, modelId);
    if (levels.includes(cli)) return cli;
    return levels.length === 1 ? levels[0] : "";
  }

  // Exactly what the CLI lists now; a saved model it no longer lists shows only where it is still
  // bound, as unavailable. Without a listing the saved models stand in, so nothing looks removed.
  function getAllModelIds(provider) {
    const listed = S.detected[provider]?.models || [];
    const ids = new Set(listed.map((m) => m.id));
    if (!listed.length) {
      for (const id of Object.keys(S.currentDoc.clis?.[provider]?.models || {})) ids.add(id);
      for (const selection of Object.values(S.currentDoc.modes || {})) {
        for (const id of selection?.[provider]?.models || []) ids.add(id);
      }
    }
    return [...ids].filter((id) => typeof id === "string" && id.trim());
  }

  // A scene's effort for one model: its override, else the shared level; "" follows the CLI.
  function sceneEffort(scene, provider, modelId) {
    if (!modelId) return "";
    const saved = savedName(provider, modelId);
    const override = S.currentDoc.modes?.[scene]?.[provider]?.overrides?.[saved];
    if (override && Object.hasOwn(override, "effort")) return override.effort;
    return S.currentDoc.clis?.[provider]?.models?.[saved]?.effort || "";
  }

  // What one scene runs for one CLI: whether it is used, the default model ("" follows the CLI),
  // the models boss may pick (null: any), and the default model's effort ("" follows the CLI).
  function slot(scene, provider) {
    const selection = isRestricted(scene) ? S.currentDoc.modes[scene][provider] : null;
    // An open scene runs what restrict() would freeze it to, so editing another CLI changes nothing here.
    const enabled = isRestricted(scene) ? Boolean(selection)
      : Boolean(S.detected[provider]?.installed || S.currentDoc.defaults?.[scene]?.[provider]);
    const model = (selection ? selection.default : S.currentDoc.defaults?.[scene]?.[provider]) || "";
    const pool = hasPool(provider) ? listedPool(provider) : selection?.models;
    const allowed = hasPool(provider) && Array.isArray(pool) ? [...pool] : pool?.length ? [...pool] : null;
    const effort = enabled ? sceneEffort(scene, provider, model || nativeDefault(provider).model) : "";
    return { enabled, model: enabled ? model : "", allowed, effort };
  }

  // The pool as the card shows it: an older file's scene lists together, unless a scene is open.
  function shownPool(provider) {
    if (hasPool(provider)) return listedPool(provider);
    const lists = SCENE_IDS.map((s) => slot(s, provider)).filter((s) => s.enabled).map((s) => s.allowed);
    return lists.length && lists.every(Boolean) ? [...new Set(lists.flat())] : null;
  }

  // Scenes that show the same model and effort, followed or chosen, need only one row.
  function shownSlot(scene, provider) {
    const current = slot(scene, provider);
    // A model list without a default runs nothing until one is chosen.
    const model = current.model || (current.allowed ? "" : nativeDefault(provider).model) || "";
    return { ...current, model, effort: current.effort || (model && cliEffort(provider, model)) || "" };
  }
  const splitCards = new Set(); // Cards split by hand while both scenes still match.
  const sceneOverrides = (scene, provider) => JSON.stringify(S.currentDoc.modes?.[scene]?.[provider]?.overrides || {});
  const isSplit = (provider) => splitCards.has(provider) ||
    JSON.stringify(shownSlot("task", provider)) !== JSON.stringify(shownSlot("discussion", provider)) ||
    sceneOverrides("task", provider) !== sceneOverrides("discussion", provider);

  // Keep saved employees in place while their scene membership is being edited.
  const known = (provider, saved) => S.detected[provider]?.installed ||
    SCENE_IDS.some((s) => saved?.modes?.[s]?.[provider] || S.currentDoc.modes?.[s]?.[provider] || S.currentDoc.defaults?.[s]?.[provider]);

  // Handwritten unrestricted scenes remain readable; the App always saves explicit lists.
  function restrict(scene, doc = S.currentDoc) {
    doc.modes ||= {};
    if (Object.hasOwn(doc.modes, scene)) return doc.modes[scene];
    const kept = doc.defaults?.[scene] || {};
    const selection = {};
    for (const p of PROVIDERS) {
      if (!S.detected[p]?.installed && !kept[p]) continue;
      selection[p] = { models: [], overrides: {} };
      if (kept[p]) selection[p].default = kept[p];
    }
    doc.modes[scene] = selection;
    if (doc.defaults) {
      delete doc.defaults[scene];
      if (!Object.keys(doc.defaults).length) delete doc.defaults;
    }
    return selection;
  }

  function confirmScenes(doc = S.currentDoc) {
    for (const scene of SCENE_IDS) restrict(scene, doc);
    delete doc.defaults;
    return doc;
  }

  // A model list needs a default model, so following the CLI pins the CLI's own model.
  function writeSlot(scene, provider, next) {
    if (!next.enabled) {
      delete restrict(scene)[provider];
      return;
    }
    const native = nativeDefault(provider).model;
    const picked = next.model || (next.allowed ? findModel(provider, next.allowed, native) ?? next.allowed[0] : "");
    const model = savedName(provider, picked);
    const allowed = next.allowed?.map((m) => savedName(provider, m));
    const selection = restrict(scene);
    const conf = (selection[provider] ||= { models: [], overrides: {} });
    conf.models = allowed && !hasPool(provider) ? [...new Set([...allowed, model])] : [];
    if (model) conf.default = model;
    else delete conf.default;
    for (const m of [model, ...(allowed || [])]) if (m) ensureCliModel(provider, m);
  }

  // A scene that follows the CLI names the CLI's model once a pool has it, as a model list needs a
  // default. Any other default stays as it is, reported until the user changes it.
  function pinFollowed(provider, conf) {
    const native = findModel(provider, listedPool(provider), nativeDefault(provider).model);
    if (conf.default || !native) return;
    conf.default = native;
    const shared = S.currentDoc.clis[provider].models[native];
    const effort = savedEffort(provider, native, "");
    if (effort && !shared.effort) shared.effort = effort;
  }

  // Editing the pool takes over from the scene lists, so they cannot narrow it a second time.
  function writePool(provider, picked) {
    const allowed = picked && [...new Set(picked.map((m) => savedName(provider, m)))];
    for (const m of allowed || []) ensureCliModel(provider, m);
    const cli = ((S.currentDoc.clis ||= {})[provider] ||= { models: {} });
    if (allowed) cli.allowed_models = [...allowed];
    else delete cli.allowed_models;
    for (const scene of SCENE_IDS) {
      const conf = restrict(scene)[provider];
      if (!conf) continue;
      conf.models = [];
      pinFollowed(provider, conf);
    }
    edited();
  }

  // One model's effort in both scenes: shared when they agree, else a scene override. An override
  // cannot unset the shared level, so a scene that follows the CLI holds the shared one.
  function writeEfforts(provider, modelId, wants) {
    if (!modelId) return;
    modelId = savedName(provider, modelId);
    ensureCliModel(provider, modelId);
    const shared = S.currentDoc.clis[provider].models[modelId];
    let base = wants.task === wants.discussion || !wants.task ? "task"
      : !wants.discussion || isRestricted("task") ? "discussion" : "task";
    const fits = (level) => !level || !shared.efforts?.length || shared.efforts.includes(level);
    const other = base === "task" ? "discussion" : "task";
    if (!fits(wants[base]) && fits(wants[other])) base = other;
    // A level only a scene's own range has stays with the scenes.
    const sharable = fits(wants[base]);
    if (sharable && wants[base]) shared.effort = wants[base];
    else if (sharable) delete shared.effort;
    for (const scene of SCENE_IDS) {
      if (wants[scene] !== wants[base] || !sharable) {
        const conf = restrict(scene)[provider];
        if (!conf) continue;
        conf.overrides ||= {};
        conf.overrides[modelId] = { ...conf.overrides[modelId], effort: wants[scene] };
        continue;
      }
      const overrides = S.currentDoc.modes?.[scene]?.[provider]?.overrides;
      if (!overrides?.[modelId]) continue;
      delete overrides[modelId].effort;
      if (!Object.keys(overrides[modelId]).length) delete overrides[modelId];
    }
  }

  function edited() {
    confirmScenes();
    incDocVersion();
    S.renderCards();
    void S.saveMembers?.();
  }

  function applyDeepSeekRoute(options, route) {
    if (route === "account") {
      options.provider = "deepseek-account";
      options.stored_credentials = true;
    } else if (route === "official") {
      options.provider = "deepseek-official";
      delete options.stored_credentials;
    } else if (route === "default") {
      delete options.provider;
      delete options.stored_credentials;
    }
  }

  const sameOptionField = (a, b, key) =>
    Object.hasOwn(a, key) === Object.hasOwn(b, key) && a[key] === b[key];
  const sameDeepSeekRoute = (a, b) =>
    sameOptionField(a, b, "provider") && sameOptionField(a, b, "stored_credentials");

  // Authentication is an explicit per-model choice shared by scenes and seats.
  function setDeepSeekRoute(modelId, route) {
    if (!["account", "official", "default"].includes(route)) return;
    ensureCliModel("deepseek", modelId);
    const model = S.currentDoc.clis.deepseek.models[modelId];
    const prevOptions = { ...model.options };
    const options = { ...prevOptions };
    applyDeepSeekRoute(options, route);
    if (Object.keys(options).length) model.options = options;
    else delete model.options;
    for (const scene of SCENE_IDS) {
      const sceneOptions = S.currentDoc.modes?.[scene]?.deepseek?.overrides?.[modelId]?.options;
      if (!sceneOptions) continue;
      const synced = sameDeepSeekRoute(sceneOptions, prevOptions) ||
        (route !== "default" && !Object.hasOwn(sceneOptions, "provider") && !Object.hasOwn(sceneOptions, "stored_credentials"));
      if (synced) applyDeepSeekRoute(sceneOptions, route);
    }
    edited();
  }

  // Change one scene, or both while the card is not split.
  function changeSlot(provider, scene, change) {
    if (S.pendingDisable === provider) S.pendingDisable = null;
    const scenes = scene ? [scene] : SCENE_IDS;
    // A joined card shows the private-task row, so both scenes take it.
    const shown = slot(scene || "task", provider);
    for (const s of scenes) {
      const next = { ...shown, ...change };
      writeSlot(s, provider, next);
      if (Object.hasOwn(change, "effort")) {
        const modelId = next.model || nativeDefault(provider).model;
        const other = SCENE_IDS.find((o) => o !== s);
        const follows = !scene || !slot(other, provider).enabled;
        writeEfforts(provider, modelId, {
          [s]: change.effort,
          [other]: follows ? change.effort : sceneEffort(other, provider, modelId),
        });
      }
    }
    edited();
  }

  // Whether leaving the CLI out of both scenes drops settings that adding it again does not restore.
  const dropsSettings = (provider, doc = S.currentDoc) => SCENE_IDS.some((s) => {
    const conf = doc.modes?.[s]?.[provider];
    return conf && (conf.models?.length || conf.default || Object.keys(conf.overrides || {}).length);
  }) || SCENE_IDS.some((s) => doc.defaults?.[s]?.[provider]);

  // The CLI joins or leaves the document's scenes. Turning it off stashes the active scene
  // settings in memory (and members-disabled.json on save) so turning it back on restores them.
  function useProvider(provider, enabled) {
    if (!enabled) {
      const stashed = {};
      for (const scene of SCENE_IDS) {
        const conf = restrict(scene)[provider];
        if (conf) {
          stashed[scene] = structuredClone(conf);
          delete restrict(scene)[provider];
        }
      }
      if (Object.keys(stashed).length) {
        S.disabledMembers = { ...(S.disabledMembers || {}), [provider]: stashed };
      }
      return;
    }
    const stashed = S.disabledMembers?.[provider];
    const restoredScenes = stashed ? SCENE_IDS.filter((scene) => stashed[scene]) : [];
    if (restoredScenes.length) {
      for (const scene of restoredScenes) {
        const conf = structuredClone(stashed[scene]);
        conf.models = Array.isArray(conf.models) ? conf.models : [];
        conf.overrides = conf.overrides && typeof conf.overrides === "object" ? conf.overrides : {};
        for (const m of [conf.default, ...conf.models, ...Object.keys(conf.overrides)]) {
          if (m) ensureCliModel(provider, m);
        }
        if (!hasPool(provider) && conf.models.length && conf.default && !conf.models.includes(conf.default)) {
          conf.models.push(conf.default);
        }
        restrict(scene)[provider] = conf;
        pinFollowed(provider, conf);
      }
      const next = { ...(S.disabledMembers || {}) };
      delete next[provider];
      S.disabledMembers = next;
      return;
    }
    for (const scene of SCENE_IDS) {
      pinFollowed(provider, restrict(scene)[provider] ||= { models: [], overrides: {} });
    }
  }

  function setProviderEnabled(provider, enabled) {
    S.pendingDisable = null;
    useProvider(provider, enabled);
    edited();
  }

  // Joining the scenes again gives meetings what private tasks have.
  function setSplit(provider, split) {
    if (split) {
      splitCards.add(provider);
      return S.renderCards();
    }
    splitCards.delete(provider);
    writeSlot("task", provider, slot("task", provider));
    const task = slot("task", provider);
    writeSlot("discussion", provider, task);
    const overrides = S.currentDoc.modes?.task?.[provider]?.overrides || {};
    const joined = task.enabled && Object.keys(overrides).length
      ? restrict("discussion")[provider]
      : S.currentDoc.modes?.discussion?.[provider];
    if (joined) joined.overrides = structuredClone(overrides);
    const modelId = task.model || nativeDefault(provider).model;
    if (task.enabled) writeEfforts(provider, modelId, { task: task.effort, discussion: task.effort });
    pickerOpen = null;
    edited();
  }

  let pickerOpen = null; // "provider/pool" whose model list is open

  Object.assign(S, {
    isRestricted, hasPool, listedPool, outOfPool, unlisted, modelKey, modelText, modelChoice, sameModel, findModel, hasModel, nativeDefault, cliEffort, effortLevels,
    savedEffort, getAllModelIds, sceneEffort, slot, shownPool, isSplit, known, restrict,
    confirmScenes, writePool, edited, setDeepSeekRoute, changeSlot, dropsSettings, useProvider, setProviderEnabled, setSplit
  });
  S.share({
    pickerOpen: [() => pickerOpen, (v) => { pickerOpen = v; }],
  });
}
