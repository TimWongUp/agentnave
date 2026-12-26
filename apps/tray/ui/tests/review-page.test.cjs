const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { createPage, settle } = require("./helpers/dom.cjs");

const SKILL = { name: "agn-review", title: "AgentNave 评审", description: "评审流程", content: "# 评审" };
const host = (id, enabled, extra = {}) => ({
  id, label: id, status: "connected", skills: { "agn-review": { state: enabled ? "app" : "missing", enabled, ...extra } },
});

async function reviewPage(hosts, skills = [SKILL]) {
  const calls = { edits: 0, sections: [], drawn: 0 };
  const page = createPage({
    "/app/skills": { skills },
    "/app/hosts": () => ({ hosts }),
    "/app/hosts/skill": (body) => ({ ok: true, host: host(body.id, body.enabled) }),
  });
  const pane = page.add("section", { id: "pane-review" });
  const list = page.add("div", { id: "skill-list" }, pane);
  page.context.addEventListener = () => {};
  page.context.CSS = { escape: String };
  page.context.AN.settings = {
    settingTip: (text) => page.context.AN.h("span.setting-tip", { "aria-label": text }),
    addSaveSection: (section) => calls.sections.push(section),
    advancedEdited: () => { calls.edits += 1; },
    renderReviewSeats: () => { calls.drawn += 1; },
    updateControls() {},
  };
  page.load("skills.js");
  await settle();
  return { page, pane, list, calls };
}

test("评审 is a page of its own beside 编排与工位, with nothing of it left behind", () => {
  const html = readFileSync(`${__dirname}/../settings.html`, "utf8");
  const section = (id) => html.slice(html.indexOf(`id="pane-${id}"`)).split("</section>")[0];
  assert.match(html, /id="nav-orchestration"[^\n]*\n\s*<a [^>]*id="nav-review" href="#review" data-en="Review">评审</);
  assert.match(section("review"), /id="review-alerts"[^]*id="skill-list"/);
  assert.doesNotMatch(section("orchestration"), /skill-list|评审/);
});

test("the seats show once some app has the Skill, and the page's title is not repeated", async () => {
  const none = await reviewPage([host("claude", false), host("codex", false)]);
  assert.equal(none.list.querySelectorAll(".skill-chip").length, 2);
  assert.equal(none.list.querySelector('[id="review-seats"]'), null);
  assert.equal(none.list.querySelectorAll(".s-title").length, 0);

  none.list.querySelectorAll(".skill-chip")[0].click();
  assert.equal(none.calls.edits, 1);
  assert.equal(none.calls.sections[0].due(), true);
  assert.ok(none.list.querySelector('[id="review-seats"]'), "shown at once, before the save answers");
  assert.ok(none.list.querySelector('[id="t3-review-seats"]') && none.list.querySelector('[id="review-scope"]'));
  assert.deepEqual([...(await none.calls.sections[0].save()).messages], []);
  assert.equal(none.calls.sections[0].due(), false);
  assert.equal(none.list.querySelectorAll('.skill-chip[aria-pressed="true"]').length, 1);
});

test("a Skill other than the page's own keeps its title", async () => {
  const { list } = await reviewPage([host("claude", true)], [{ ...SKILL, name: "agn-other", title: "其他" }]);
  assert.match(list.querySelector(".s-title").textContent, /^其他/);
});
