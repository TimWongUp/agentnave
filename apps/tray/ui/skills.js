"use strict";
{
// Settings -> 评审. Optional Skills from GET /app/skills, switched per host with
// POST /app/hosts/skill through the page's runner (autosave.js); S.want holds a switch until its save ends.
// The review gate's seats are drawn by advanced.js (renderReviewSeats) into the card built here.
const { h, $, load, post, L } = AN;
const S = { catalog: null, hosts: null, open: new Set(), want: new Map(), saving: false };
// A save starts and ends a new generation, so a refresh that began before either never overwrites what the save returned.
let generation = 0;

// Groups each Skill adds below its own; the review gate's switches and seats are drawn by review-switches.js, advanced.js and t3-seats.js.
const SETTINGS = {
  "agn-review": () => [
    h("div.s-group", {}, h("div.s-card", { id: "review-switches" })),
    h("div.s-tools.scope-bar", { id: "review-scope", hidden: true }),
    h("div.s-group", { id: "review-seats-group" }, h("h2.s-title", {}, L("评审工位", "Review seats"),
      AN.settings.settingTip(L("选“自动”时由主管从已启用的客户端里挑选；你在对话里点名的 CLI 和模型优先于这里。主管用不了所选 CLI 时改用它自己的子代理，所选模型不在已启用的客户端里时改找提供同一模型的其他 CLI。", "When set to “Auto”, the supervisor picks from enabled clients; CLIs and models you name in chat take precedence. If the supervisor cannot use the chosen CLI, it falls back to its own subagent; if the chosen model is not offered by an enabled client, it looks for another CLI offering the same model."))),
    h("div.s-card", {}, h("div.s-wrap", { id: "review-seats" }))),
    h("div.s-group", { id: "t3-review-seats", hidden: true }),
  ],
};

// The page's own title already names this Skill; any other shows its SKILL.md title and description.
const PAGE_SKILL = "agn-review";

const hostName = (host) => AN.i18nCodes?.hostLabel?.(host) || host?.label || "";

const why = (host, state) =>
  state.state === "blocked" ? L("Skill 目录是符号链接（软链接），App 不会改动它；请改成普通文件夹", "Skill folder is a symlink, which the App won’t modify; replace it with a regular folder")
    : !state.enabled ? L(`点选为 ${hostName(host)} 安装`, `Click to install for ${hostName(host)}`)
      : state.state === "app" ? L("已安装，点选停用", "Installed; click to disable") : L("已选，接入这个应用时自动安装", "Selected; will install automatically when connected");

// Whether a host offers the Skill, and whether it is switched on there as saved or as picked.
function switched(skill, host) {
  const state = host.skills?.[skill.name];
  if (!state || state.state === "manual" || host.status === "orphaned") return null;
  const key = `${skill.name}/${host.id}`;
  const blocked = state.state === "blocked";
  const saved = state.enabled && !blocked;
  const pending = S.want.has(key);
  return { state, key, blocked, pending, on: pending ? S.want.get(key).enabled : saved };
}

// One chip per detected host, so a host added later simply appears as another chip.
function chip(skill, host) {
  const found = switched(skill, host);
  if (!found) return null;
  const { state, key, blocked, pending, on } = found;
  const label = hostName(host);
  const b = h("button.skill-chip", {
    type: "button", "data-focus-key": key, "aria-pressed": String(on), title: why(host, state),
    disabled: blocked,
  }, AN.hostTile ? AN.hostTile(host.mark || host.id, label) : null, label,
    !pending && on && state.state !== "app" && h("small", {}, L("待接入", "Pending connection")));
  b.addEventListener("click", () => {
    // A click during a save asks for the other state again; the runner's next pass takes it.
    S.want.set(key, { host, skill: skill.name, enabled: !on });
    render();
    AN.settings.advancedEdited();
  });
  return b;
}

function row(skill) {
  const chips = S.hosts.map((host) => chip(skill, host)).filter(Boolean);
  const installed = S.hosts.filter((host) => host.skills?.[skill.name]?.enabled && host.skills[skill.name].state !== "blocked").length;
  const reading = S.open.has(skill.name);
  const meta = AN.i18nCodes?.skillMeta?.(skill) || { title: skill.title, description: skill.description };
  const more = h("button", { type: "button", "aria-expanded": String(reading), "data-focus-key": `${skill.name}/content` }, reading ? L("收起实际安装内容", "Hide installed file") : L("查看实际安装内容", "View installed file"));
  more.addEventListener("click", () => {
    if (reading) S.open.delete(skill.name);
    else S.open.add(skill.name);
    render();
  });
  const hint = L("点选后立即安装或停用。新接入的应用会自动出现。", "Click to install or disable at once. Newly connected apps appear automatically.");
  const head = skill.name !== PAGE_SKILL && h("h2.s-title", {}, meta.title, AN.settings.settingTip(meta.description),
    h("span.s-title-aside", {}, installed ? L(`已装到 ${installed} 个应用`, `Installed in ${installed} ${installed === 1 ? "app" : "apps"}`) : L("未使用", "Not used")));
  const card = h("div.s-card", {},
    h("div.s-row", {}, h("span.s-label", {}, L("安装到", "Install to"), AN.settings.settingTip(hint)),
      chips.length ? h("div.skill-chips", {}, chips) : h("span.s-muted", {}, L("还没有可安装的应用；在「应用」里接入后会出现在这里。", "No apps available yet; connect apps in “Apps” to see them here."))),
    h("div.s-row", {}, h("span.s-label", {}, L("安装文件", "Installed file")), more),
    reading && h("div.s-row.is-stack", {}, h("pre.skill-content", {}, skill.content)));
  return [
    h("div.s-group", {}, head, card),
    // A Skill's settings show while some host has it on.
    ...(S.hosts.some((host) => switched(skill, host)?.on) ? SETTINGS[skill.name]?.() || [] : []),
  ];
}

function render() {
  const box = $("skill-list");
  if (!S.catalog || !S.hosts) return;
  const focusKey = document.activeElement?.dataset?.focusKey;
  box.replaceChildren(...S.catalog.skills.flatMap(row));
  if (typeof AN.settings.renderReviewSeats === "function") AN.settings.renderReviewSeats();
  if (focusKey) box.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
}

// A host that left, or that reached the picked state some other way, has nothing to save.
function dropStale() {
  for (const [key, want] of S.want) {
    const host = S.hosts.find((x) => x.id === want.host.id);
    const state = host?.skills?.[want.skill];
    if (!state || state.state === "manual" || state.state === "blocked" || host.status === "orphaned" || state.enabled === want.enabled) S.want.delete(key);
  }
}

// Answers what failed; a failed switch goes back to what is installed.
async function save() {
  const messages = [];
  generation++;
  S.saving = true;
  try {
    for (const [key, want] of [...S.want]) {
      try {
        const result = await post("/app/hosts/skill", { id: want.host.id, skill: want.skill, enabled: want.enabled });
        S.hosts = S.hosts.map((x) => (x.id === want.host.id ? result.host : x));
        const label = hostName(want.host);
        if (!result.ok) messages.push(L(`${label}：${result.message}`, `${label}: ${result.message}`));
      } catch (e) {
        const label = hostName(want.host);
        messages.push(L(`${label}：${e.message || "操作没有完成，请刷新核对"}`, `${label}: ${e.message || "Operation did not complete; refresh to check"}`));
      }
      if (S.want.get(key) === want) S.want.delete(key);
    }
  } finally {
    S.saving = false;
    generation++;
  }
  render();
  return { messages };
}

async function refresh() {
  const started = generation;
  try {
    const [catalog, hosts] = await Promise.all([load("/app/skills"), load("/app/hosts")]);
    if (started !== generation || S.saving) return;
    S.catalog = catalog;
    S.hosts = hosts.hosts;
    dropStale();
    render();
    AN.settings.updateControls();
  } catch (e) {
    $("skill-list").replaceChildren(h("p.s-muted", {}, L(`读取评审设置失败：${e.message || "未知错误"}`, `Failed to load review settings: ${e.message || "Unknown error"}`)));
  }
}

function discard() {
  S.want.clear();
  render();
}

const changed = () => S.want.size > 0;
AN.settings.addSaveSection({
  name: "skills", label: L("评审 Skill 安装", "Review Skill"), save, due: changed, draft: () => [...S.want.values()], revert: discard,
});
window.AgentNaveSkills = { load: refresh, changed, render, discard };
// Hosts connected elsewhere (the 接入 page, another window) show up when the page is looked at again.
const visible = () => !$("pane-review").hidden && !document.hidden;
document.addEventListener("visibilitychange", () => visible() && refresh());
addEventListener("focus", () => visible() && refresh());
if (!$("pane-review").hidden) refresh();
}
