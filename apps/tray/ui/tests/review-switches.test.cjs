const test = require("node:test");
const assert = require("node:assert/strict");
const { createPage, settle } = require("./helpers/dom.cjs");

const AUTO = "review/auto-depth", FAMILY = "review/different-family";

// The two switches over the page's own runner; `state` stands for the seat table and what the server holds.
async function switches(options = {}) {
  const state = { picker: "boss", model: true, document: { version: 1 }, error: null, tableError: null, posts: [], fail: null, ...options };
  const page = createPage({ "/app/review-settings": () => ({ document: state.error ? null : state.document, error: state.error }) });
  page.add("div", { id: "review-switches" });
  const S = page.context.AN.settings = {
    $: page.context.AN.$, L: page.context.AN.L,
    el: (tag, { className, onClick, onChange, htmlFor, dataset, ...rest } = {}, ...children) => {
      const node = page.context.document.createElement(tag);
      if (className) node.className = className;
      if (htmlFor) node.setAttribute("for", htmlFor);
      Object.assign(node.dataset, dataset);
      for (const [key, value] of Object.entries(rest)) if (value !== false && value != null) node.setAttribute(key, value);
      if (onClick) node.addEventListener("click", onClick);
      if (onChange) node.addEventListener("change", onChange);
      node.append(...children.flat().filter(Boolean));
      return node;
    },
    notices: [],
    showNotice: (text) => S.notices.push(text),
    updateControls() {},
    redrawOrchestration: () => page.context.window.AgentNaveReviewSwitches.render(),
    advancedEdited: () => S.autoSave(),
    switchRow: (focusKey, checked, onChange, label, tip) => S.el("div", { className: "s-row" },
      S.el("label", { className: "s-label" }, label, S.el("span", { className: "setting-tip", "aria-label": tip })),
      S.el("input", { type: "checkbox", dataset: { focusKey }, checked, onChange: (e) => onChange(e.target.checked) })),
    postJson: async (url, body) => {
      assert.equal(url, "/app/review-settings");
      state.posts.push({ ...body });
      await state.hold;
      if (state.fail) throw Object.assign(new Error("写不进去"), { status: state.fail });
      state.document = { ...state.document, ...body };
      return { saved: true, document: state.document };
    },
  };
  page.context.window.AgentNaveSeats = {
    picker: () => state.picker, modelConfigured: () => state.model, read: () => state.read !== false,
    readError: () => null, tableError: () => state.tableError,
  };
  page.load("autosave.js");
  page.load("review-switches.js");
  const mod = page.context.window.AgentNaveReviewSwitches;
  await mod.load();
  const box = page.context.AN.$("review-switches");
  const input = (key) => box.querySelector(`[data-focus-key="${key}"]`);
  const turn = (key, on) => input(key).check(on);
  return { state, S, mod, box, input, turn, page, on: (key) => input(key).checked };
}

test("a switch never touched follows the picker, or is on, and drawing it saves nothing", async () => {
  const boss = await switches();
  assert.deepEqual([boss.on(AUTO), boss.on(FAMILY)], [false, true]);
  boss.state.picker = "decision";
  boss.mod.render();
  assert.equal(boss.on(AUTO), true);
  assert.deepEqual(boss.state.posts, []);
  const set = await switches({ picker: "decision", document: { version: 1, auto_depth: false, prefer_different_family: false } });
  assert.deepEqual([set.on(AUTO), set.on(FAMILY)], [false, false], "a saved choice wins over the picker");
});

test("each switch saves itself alone, at once", async () => {
  const page = await switches({ picker: "decision" });
  page.turn(FAMILY, false);
  await page.S.savingNow();
  assert.deepEqual(page.state.posts, [{ prefer_different_family: false }]);
  page.state.picker = "boss";
  page.mod.render();
  assert.equal(page.on(AUTO), false, "自动选 still follows the picker");
  page.turn(AUTO, true);
  await page.S.savingNow();
  assert.deepEqual(page.state.posts[1], { auto_depth: true });
  assert.equal(page.mod.changed(), false);
  assert.deepEqual([page.on(AUTO), page.on(FAMILY)], [true, false]);
});

test("a switch turned back while it is being saved is saved again", async () => {
  let release;
  const page = await switches({ hold: new Promise((resolve) => { release = resolve; }) });
  page.turn(AUTO, true);
  await settle();
  page.turn(AUTO, false);
  release();
  await page.S.savingNow();
  assert.deepEqual(page.state.posts, [{ auto_depth: true }, { auto_depth: false }]);
  assert.equal(page.on(AUTO), false);
});

test("a save that fails goes back to what is saved, and a file damaged since is told", async () => {
  const page = await switches({ fail: 500 });
  page.turn(FAMILY, false);
  await page.S.savingNow();
  assert.equal(page.on(FAMILY), true);
  assert.match(page.S.notices.at(-1), /写不进去/);
  page.state.fail = 409;
  page.state.error = "review-settings.json 损坏";
  page.turn(FAMILY, false);
  await page.S.savingNow();
  await settle();
  assert.equal(page.box.hidden, true);
  assert.equal(page.mod.changed(), false);
});

test("a damaged file is told above and leaves nothing to switch", async () => {
  const page = await switches({ error: "review-settings.json 损坏：x" });
  assert.equal(page.box.hidden, true);
  assert.equal(page.input(AUTO), null);
  const [alert] = page.mod.alerts((title, text) => `${title} ${text}`);
  assert.match(alert, /review-settings\.json[^]*损坏：x/);
});

test("自动选 without a decision model links to its settings, whoever picks seats", async () => {
  const page = await switches({ model: false });
  const setup = () => page.input(`${AUTO}/setup`);
  assert.equal(setup(), null, "off needs none");
  page.turn(AUTO, true);
  await page.S.savingNow();
  assert.match(page.box.textContent, /决策模型未配置/);
  setup().click();
  assert.equal(page.page.context.location.hash, "decision");
  assert.equal(page.state.picker, "boss");
  assert.deepEqual(page.state.posts, [{ auto_depth: true }]);
});

test("a damaged seat table is told only while the switch follows it", async () => {
  const page = await switches({ tableError: "seats.json 损坏" });
  assert.match(page.box.textContent, /工位表读取出错/);
  page.turn(AUTO, true);
  await page.S.savingNow();
  assert.doesNotMatch(page.box.textContent, /工位表读取出错/);
  const waiting = await switches({ read: false });
  assert.match(waiting.box.textContent, /正在读取/);
});
