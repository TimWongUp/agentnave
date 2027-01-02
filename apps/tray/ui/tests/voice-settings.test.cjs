const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

// The voice settings page on a DOM just deep enough to read its rows and press its buttons.
function page(config, models = [], english = false) {
  const posts = [];
  const winListeners = {};
  const setExtensionsCalls = [];
  let voiceGets = 0;
  const node = (tag, attrs = {}) => ({
    tag, attrs: { ...attrs }, children: [], listeners: {}, style: {}, dataset: {}, className: "", open: false, value: "", disabled: false,
    setAttribute(key, value) { this.attrs[key] = value; if (key === "value") this.value = value; if (key === "disabled") this.disabled = true; },
    append(...kids) { this.children.push(...kids); }, replaceChildren(...kids) { this.children = kids; },
    addEventListener(type, fn) { this.listeners[type] = fn; }, querySelector: () => null, querySelectorAll: () => [], contains: () => false,
  });
  const h = (tag, props, ...kids) => {
    const [name, ...classes] = tag.split(".");
    const element = node(name || "div");
    element.className = classes.join(" ");
    for (const [key, value] of Object.entries(props || {})) if (value != null && value !== false) element.setAttribute(key, value === true ? "" : value);
    element.append(...kids.flat(Infinity).filter((kid) => kid != null && kid !== false));
    return element;
  };
  const root = node("div"), notice = node("div");
  const state = { config, models };
  const body = (data) => ({ ok: true, status: 200, json: async () => structuredClone(data) });
  const context = vm.createContext({
    AN: {
      h,
      L: (zh, en) => (english ? en : zh),
      art: { url: (name) => name, head: () => node("span"), character: () => "" },
      settings: { settingTip: () => null },
      setExtensions: (values) => setExtensionsCalls.push({ ...values }),
    },
    Avatars: { families: { gpt: ["GPT"] } }, structuredClone, setTimeout: () => 0, clearTimeout() {}, Promise, JSON, AbortController, Audio: class {}, URL,
    document: { getElementById: (id) => (id === "voice-settings" ? root : id === "notice" ? notice : node("div")), addEventListener() {}, hidden: false, activeElement: null },
    location: { hash: "#voice" },
    addEventListener(type, fn) { (winListeners[type] ||= []).push(fn); },
    window: {},
    fetch: async (path, options = {}) => {
      if (options.method === "POST") posts.push({ path, body: JSON.parse(options.body) });
      if (path === "/app/voice" && options.method === "POST" && state.failSave) return { ok: false, status: 500, json: async () => ({ error: "保存失败" }) };
      if (path === "/app/voice" && options.method === "POST") {
        const sent = JSON.parse(options.body);
        state.config = { ...state.config, ...sent, summary: { ...state.config.summary, ...sent.summary } };
        return body(state.config);
      }
      if (path === "/app/voice/key" && options.method === "POST") {
        const { engine, key } = JSON.parse(options.body);
        state.config = { ...state.config, keys: { ...state.config.keys, [engine]: Boolean(key) } };
        return body(state.config);
      }
      if (path === "/app/voice") { voiceGets++; return body(state.config); }
      if (path === "/app/voice/summary/models") return body(state.models);
      if (path === "/app/voice/speak") return { ok: true, status: 204 };
      if (path === "/app/voice/voices/elevenlabs" && state.voices) return body(state.voices);
      if (path === "/app/voice/cache") return body({ bytes: 0 });
      return body([]);
    },
  });
  vm.runInContext(readFileSync(`${__dirname}/../voice-settings.js`, "utf8"), context);
  const walk = (item, found = []) => {
    if (item && typeof item === "object") { found.push(item); item.children.forEach((child) => walk(child, found)); }
    return found;
  };
  const text = (item) => (typeof item === "string" ? item : (item.children || []).map(text).join(""));
  const rows = () => walk(root).filter((item) => item.className === "s-row");
  const rowOf = (label) => rows().find((row) => text(row.children[0]) === label);
  const labelled = (label) => walk(root).find((item) => item.attrs["aria-label"] === label);
  const open = async () => { await context.window.AgentNaveVoiceSettings.load(); await new Promise(setImmediate); };
  return {
    open, rows, rowOf, labelled, walk, text, posts, state, root,
    api: context.window.AgentNaveVoiceSettings,
    winListeners, setExtensionsCalls, getVoiceGets: () => voiceGets,
  };
}

const provider = (model, extra = {}) => ({
  extension: true, enabled: true, listen_minutes: 60, continue_read: false, read_scope: "all", code: "skip", cache_limit_mb: 200, engine: "elevenlabs", minimax_region: "cn",
  model: "", models: {}, voices: {}, personas: {}, chatgpt: { signed_in: false },
  keys: { elevenlabs: true, "summary:openai": true }, key_previews: {},
  summary_platforms: [{ id: "chatgpt", name: "ChatGPT" }, { id: "magpie", name: "Magpie" }, { id: "custom", name: "自定义" }, { id: "openai", name: "OpenAI" }],
  summary: { enabled: true, level: "standard", language: "source", provider: "openai", model, effort: "", base_url: "", prompt: "" },
  ...extra,
});
const LISTED = [{ id: "gpt-a", owned_by: "openai" }, { id: "gpt-b", owned_by: "openai" }];
const saves = (app) => app.posts.filter((post) => post.path === "/app/voice");
const MANUAL = "手动输入模型 ID…";
const optionsOf = (page, label) => page.walk(page.labelled(label).parent || page.root).filter(() => false);
const pickerOptions = (app, label) => app.walk(app.root).find((item) => item.attrs.role === "listbox" && item.attrs["aria-label"] === label).children;

test("voice previews follow the active reading language, then the interface for source text", async () => {
  const zh = "大家好，我先说一下我的看法。", en = "Hi everyone, let me share my thoughts first.";
  for (const [english, language, enabled, expected] of [
    [false, "source", true, zh], [true, "source", true, en],
    [false, "en", true, en], [true, "zh", true, zh], [true, "zh", false, en],
  ]) {
    const config = provider("gpt-a");
    Object.assign(config.summary, { language, enabled });
    const app = page(config, LISTED, english);
    app.state.voices = [{ id: "sample", name: "Sample" }];
    await app.open();
    const preview = app.labelled(english ? "Preview GPT voice" : "试听GPT音色");
    assert.equal(preview.disabled, false);
    await preview.listeners.click();
    assert.equal(app.posts.find(p => p.path === "/app/voice/speak").body.text, expected);
  }
});

test("the summary model is a list, and its id is typed only on demand", async () => {
  const app = page(provider("gpt-a"), LISTED);
  await app.open();
  const list = () => app.rowOf("摘要模型");
  assert.ok(list());
  assert.equal(app.rowOf("摘要模型 ID"), undefined);
  assert.deepEqual(pickerOptions(app, "摘要模型").map((item) => app.text(item)), ["openai/gpt-a", "openai/gpt-b", MANUAL]);
  // Asking for it opens the typed row with its Use button, and changes nothing yet.
  pickerOptions(app, "摘要模型").at(-1).listeners.click();
  const typed = () => app.labelled("手填摘要模型 ID");
  assert.ok(typed());
  assert.equal(app.text(app.rowOf("摘要模型 ID")).endsWith("使用"), true);
  assert.equal(saves(app).length, 0);
  assert.equal(app.text(app.labelled("摘要模型")).includes(MANUAL), true);
  typed().value = " vendor/custom-1 ";
  typed().listeners.input();
  app.rowOf("摘要模型 ID").children[1].children[1].listeners.click();
  await new Promise(setImmediate);
  assert.deepEqual(saves(app).at(-1).body.summary.model, "vendor/custom-1");
  assert.equal(saves(app).at(-1).body.summary.effort, "");
  // The model is in no list now, so the row stays; a listed model closes it.
  assert.ok(typed());
  assert.equal(typed().value, "vendor/custom-1");
  pickerOptions(app, "摘要模型")[1].listeners.click();
  await new Promise(setImmediate);
  assert.equal(saves(app).at(-1).body.summary.model, "gpt-b");
  assert.equal(app.rowOf("摘要模型 ID"), undefined);
});

test("a typed summary model that fails to save stays in its box for another try", async () => {
  const app = page(provider("gpt-a"), LISTED);
  await app.open();
  pickerOptions(app, "摘要模型").at(-1).listeners.click();
  const typed = () => app.labelled("手填摘要模型 ID");
  typed().value = "gpt-b";
  typed().listeners.input();
  app.state.failSave = true;
  app.rowOf("摘要模型 ID").children[1].children[1].listeners.click();
  await new Promise(setImmediate);
  assert.ok(typed(), "the box is still there");
  assert.equal(app.text(app.labelled("摘要模型")).includes(MANUAL), true);
  assert.equal(typed().value, "gpt-b");
  // Trying again after the cause is gone saves it and puts the list back.
  app.state.failSave = false;
  app.rowOf("摘要模型 ID").children[1].children[1].listeners.click();
  await new Promise(setImmediate);
  assert.equal(saves(app).at(-1).body.summary.model, "gpt-b");
  assert.equal(app.rowOf("摘要模型 ID"), undefined);
});

test("a model that is in no list opens the typed row, and the platform choice closes it", async () => {
  const app = page(provider("vendor/odd"), LISTED);
  await app.open();
  assert.equal(app.labelled("手填摘要模型 ID").value, "vendor/odd");
  assert.equal(app.text(app.labelled("摘要模型")).includes(MANUAL), true);
  pickerOptions(app, "摘要平台").find((item) => app.text(item) === "OpenAI").listeners.click();
  await new Promise(setImmediate);
  assert.equal(saves(app).at(-1).body.summary.provider, "openai");
});

test("without a list the typed id, Use and Refresh share one row", async () => {
  const app = page(provider("gpt-a"), []);
  await app.open();
  assert.equal(app.rowOf("摘要模型 ID"), undefined);
  assert.equal(app.labelled("摘要模型"), undefined, "no empty list to open");
  const row = app.rowOf("摘要模型");
  const field = row.children[1];
  assert.deepEqual(field.children.map((item) => item.tag === "button" ? app.text(item) : item.attrs["aria-label"]), ["手填摘要模型 ID", "使用", "刷新"]);
  assert.equal(field.children[0].value, "gpt-a");
  // A list that arrives on refresh puts the select back in place of the typed row.
  app.state.models = LISTED;
  field.children[2].listeners.click();
  await new Promise(setImmediate);
  assert.ok(app.labelled("摘要模型"));
  assert.equal(app.rowOf("摘要模型 ID"), undefined);
});

test("magpie only chooses from its catalog", async () => {
  const app = page(provider("gone-model", { summary: { ...provider("").summary, provider: "magpie" } }), LISTED);
  await app.open();
  assert.deepEqual(pickerOptions(app, "摘要模型").map((item) => app.text(item)), ["openai/gpt-a", "openai/gpt-b"]);
  assert.equal(app.rowOf("摘要模型 ID"), undefined);
  assert.equal(app.labelled("手填摘要模型 ID"), undefined);
  const empty = page(provider("", { summary: { ...provider("").summary, provider: "magpie" } }), []);
  await empty.open();
  assert.equal(empty.labelled("手填摘要模型 ID"), undefined);
});

test("saved voice and summary keys show a masked preview that is never a value", async () => {
  const app = page(provider("gpt-a", { key_previews: { elevenlabs: "sk_3…a8b2", "summary:openai": "••••-key" } }), LISTED);
  await app.open();
  const eleven = app.labelled("elevenlabs API 密钥"), summary = app.labelled("summary:openai API 密钥");
  assert.equal(eleven.attrs.placeholder, "sk_3…a8b2 · 粘贴新密钥可替换");
  assert.equal(eleven.attrs.title, "sk_3…a8b2");
  assert.equal(summary.attrs.placeholder, "••••-key · 粘贴新密钥可替换");
  assert.equal(eleven.value, "");
  assert.equal(summary.value, "");
  assert.ok(!app.walk(app.root).some((item) => item.value === "sk_3…a8b2" || item.value === "••••-key"));
  // Without previews, or with no key, the older wording stands.
  const old = page(provider("gpt-a", { key_previews: undefined, keys: { elevenlabs: true, "summary:openai": false } }), LISTED);
  await old.open();
  assert.equal(old.labelled("elevenlabs API 密钥").attrs.placeholder, "已保存，粘贴新密钥可替换");
  assert.equal(old.labelled("elevenlabs API 密钥").attrs.title, undefined);
  assert.equal(old.labelled("summary:openai API 密钥").attrs.placeholder, "粘贴密钥");
  const english = page(provider("gpt-a", { key_previews: { elevenlabs: "sk_3…a8b2" } }), LISTED, true);
  await english.open();
  assert.equal(english.labelled("elevenlabs API key").attrs.placeholder, "sk_3…a8b2 · Paste a new key to replace");
  assert.equal(pickerOptions(english, "Summary model").at(-1).children.at(-1), "Enter model ID manually…");
});

test("failed summary platform switch preserves an open manual model input and typed draft", async () => {
  const app = page(provider("gpt-a"), LISTED);
  await app.open();
  pickerOptions(app, "摘要模型").at(-1).listeners.click();
  const input = app.labelled("手填摘要模型 ID");
  input.value = "my-draft-model";
  input.listeners.input();
  app.state.failSave = true;
  pickerOptions(app, "摘要平台").find((item) => app.text(item) === "自定义").listeners.click();
  await new Promise(setImmediate);
  assert.equal(app.labelled("手填摘要模型 ID").value, "my-draft-model");
  // Re-clicking the already-selected manual option keeps the typed draft too.
  pickerOptions(app, "摘要模型").at(-1).listeners.click();
  assert.equal(app.labelled("手填摘要模型 ID").value, "my-draft-model");
});

test("voice settings has no duplicate master switch, keeps privacy notice, and hides summary sub-controls when summary is off", async () => {
  const on = page(provider("gpt-a", { enabled: true }), LISTED);
  await on.open();
  assert.equal(on.labelled("语音播报"), undefined, "no duplicate master toggle in #pane-voice");
  assert.ok(on.rowOf("点读后连播"));
  assert.ok(on.rowOf("引擎"));
  assert.ok(on.labelled("elevenlabs API 密钥"));
  const note = on.walk(on.root).find((item) => item.className === "s-muted voice-privacy-note");
  assert.ok(note);
  assert.match(on.text(note), /摘要平台.*语音引擎/);

  // Even if legacy config had enabled: false, controls render directly instead of a blank page.
  const legacy = page(provider("gpt-a", { enabled: false }), LISTED);
  await legacy.open();
  assert.equal(legacy.labelled("语音播报"), undefined);
  assert.ok(legacy.rowOf("点读后连播"));
  assert.ok(legacy.rowOf("引擎"));
  assert.ok(legacy.rowOf("使用摘要模型"));

  const noSummary = page({ ...provider("gpt-a"), summary: { ...provider("gpt-a").summary, enabled: false } }, LISTED);
  await noSummary.open();
  assert.ok(noSummary.labelled("elevenlabs API 密钥"));
  assert.ok(noSummary.rowOf("使用摘要模型"));
  const noSummaryNote = noSummary.walk(noSummary.root).find((item) => item.className === "s-muted voice-privacy-note");
  assert.ok(noSummaryNote);
  assert.match(noSummary.text(noSummaryNote), /回答内容会发送给所选语音引擎/);
  assert.equal(noSummary.rowOf("摘要详细程度"), undefined);
  assert.equal(noSummary.rowOf("朗读语言"), undefined);
  assert.equal(noSummary.rowOf("摘要平台"), undefined);
  assert.equal(noSummary.rowOf("摘要模型"), undefined);
  assert.equal(noSummary.labelled("摘要 Prompt"), undefined);
});

test("voice key deletion requires inline confirmation, inputs save on Enter, and drafts report hasDrafts", async () => {
  const app = page(provider("gpt-a", {
    summary: { ...provider("gpt-a").summary, provider: "custom", base_url: "https://old.example/v1", model: "" },
  }), []);
  await app.open();
  const api = app.walk(app.root);
  assert.ok(api);

  // Voice key Enter-to-save and inline Delete confirmation.
  const keyInput = app.labelled("elevenlabs API 密钥");
  keyInput.value = "el-secret-1";
  keyInput.listeners.input();
  keyInput.listeners.keydown({ key: "Enter", preventDefault() {} });
  await new Promise(setImmediate);
  assert.deepEqual(app.posts.at(-1), { path: "/app/voice/key", body: { engine: "elevenlabs", key: "el-secret-1" } });

  const removeBtn = app.rowOf("ElevenLabs API 密钥").children[1].children[0].children[2];
  removeBtn.listeners.click();
  const confirm = app.walk(app.root).find((item) => item.className === "disable-confirm");
  assert.ok(confirm, "inline delete confirmation appears");
  const [keepBtn] = confirm.children[1].children;
  keepBtn.listeners.click();
  assert.equal(app.walk(app.root).find((item) => item.className === "disable-confirm"), undefined);
  assert.equal(app.posts.filter((p) => p.path === "/app/voice/key").length, 1);

  app.rowOf("ElevenLabs API 密钥").children[1].children[0].children[2].listeners.click();
  app.walk(app.root).find((item) => item.className === "disable-confirm").children[1].children[1].listeners.click();
  await new Promise(setImmediate);
  assert.deepEqual(app.posts.at(-1), { path: "/app/voice/key", body: { engine: "elevenlabs", key: "" } });

  // Summary API URL Enter-to-save and custom model ID Enter-to-save.
  const urlInput = app.labelled("摘要 API 地址");
  urlInput.value = "https://new.example/v1";
  urlInput.listeners.input();
  urlInput.listeners.keydown({ key: "Enter", preventDefault() {} });
  await new Promise(setImmediate);
  assert.equal(saves(app).at(-1).body.summary.base_url, "https://new.example/v1");

  const modelInput = app.labelled("手填摘要模型 ID");
  modelInput.value = "custom-enter-model";
  modelInput.listeners.input();
  modelInput.listeners.keydown({ key: "Enter", preventDefault() {} });
  await new Promise(setImmediate);
  assert.equal(saves(app).at(-1).body.summary.model, "custom-enter-model");
  assert.equal(app.api.hasDrafts(), false);

  // Unsaved key / URL / prompt drafts report hasDrafts() until saved or discarded.
  app.labelled("elevenlabs API 密钥").value = "unsaved-key";
  app.labelled("elevenlabs API 密钥").listeners.input();
  assert.equal(app.api.hasDrafts(), true);
  app.api.discardDrafts();
  assert.equal(app.api.hasDrafts(), false);
  assert.equal(app.labelled("elevenlabs API 密钥").value, "");
});

test("voice-settings avoids redundant reload on initial extensions broadcast and syncs off on focus", async () => {
  const app = page(provider("gpt-a", { extension: true, enabled: true }), LISTED);
  await app.open();
  const afterOpen = app.getVoiceGets();
  // Late /app/settings broadcast with voice: true while already on must not reload.
  for (const fn of app.winListeners["agentnave:extensions"] || []) fn({ detail: { voice: true } });
  await new Promise(setImmediate);
  assert.equal(app.getVoiceGets(), afterOpen);
  // Turning voice off then back on reloads once.
  for (const fn of app.winListeners["agentnave:extensions"] || []) fn({ detail: { voice: false } });
  for (const fn of app.winListeners["agentnave:extensions"] || []) fn({ detail: { voice: true } });
  await new Promise(setImmediate);
  assert.equal(app.getVoiceGets(), afterOpen + 1);
  // Refocusing after another window turned voice off propagates extension=false.
  app.state.config = { ...app.state.config, extension: false, enabled: false };
  for (const fn of app.winListeners.focus || []) await fn();
  assert.deepEqual(app.setExtensionsCalls, [{ voice: false }]);
});
