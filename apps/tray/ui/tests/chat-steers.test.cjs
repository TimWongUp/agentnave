const test = require("node:test");
const assert = require("node:assert/strict");
const { createPage } = require("./helpers/dom.cjs");

for (const english of [false, true]) {
  test(`office steer stays a single supervisor bubble on late delivery updates (${english ? "en" : "zh"})`, () => {
    const page = createPage({}, { L: (zh, en) => english ? en : zh });
    page.run(`
      Object.getPrototypeOf(document.body).toggleAttribute = function (key, on) {
        if (on) this.setAttribute(key, ""); else this.removeAttribute(key);
      };
      const { h, setText, setAttr, setClass, clock, fullTime } = AN;
      const ART = { head: () => h("span"), character: () => "boss", version: () => 1 };
      const state = { expanded: new Set() };
    `);
    page.load("chat-messages.js");
    page.load("chat-topics.js");
    const { createMessage, updateMessage, eventText, tpTopics } = page.context;
    const ctx = { c: {}, desks: new Map(), rooms: new Map() };
    const prompt = {
      id: "c:task:t:prompt", kind: "prompt", speaker: { role: "manager" }, desk: "d",
      thread: { kind: "desk", key: "d" }, to: [{ key: "d" }], time: "2026-10-15T00:00:00Z",
    };
    const steer = {
      ...prompt, id: "c:task:t:steer:s", kind: "steer", reply_to: prompt.id,
      text: "Check **both** cases", status: "delivery_unknown", time: "2026-10-15T00:00:01Z",
    };
    const rec = createMessage(steer);
    const render = (status, detail = "") => updateMessage(rec, { ...steer, status, detail }, ctx, steer.id);
    render(steer.status);
    assert.match(rec.el.className, /\bboss\b/);
    assert.equal(rec.verb.textContent, english ? "Steer" : "插话");
    assert.equal(rec.verb2.textContent, english ? "Delivery unknown" : "投递状态未知");
    assert.equal(rec.md.textContent, "Check both cases");
    assert.match(eventText(steer, ctx).text, english ? /sent a steer/ : /插话/);
    assert.equal(tpTopics([prompt, steer])[0].replies.length, 0);
    const body = rec.md.querySelector("strong");
    assert.ok(body);
    render("rejected", "<script>**literal**</script>");
    assert.equal(rec.verb2.textContent, english ? "Rejected" : "已拒绝");
    assert.equal(rec.metaText.textContent, "<script>**literal**</script>");
    assert.equal(rec.meta.querySelector("script"), null);
    render("delivered_to_runtime");
    assert.equal(rec.verb2.textContent, english ? "Delivery confirmed" : "已确认送达");
    assert.equal(rec.meta.hidden, true);
    assert.equal(rec.md.querySelector("strong"), body);
    assert.equal(rec.el.querySelector("input,textarea,[contenteditable]"), null);
  });
}
