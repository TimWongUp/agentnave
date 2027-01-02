"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const { createPage, settle } = require("./helpers/dom.cjs");

const CJK_RE = /[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/;
const FULLWIDTH_PUNC_RE = /[\u3000-\u303f\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65]/;
const FORBIDDEN_EN_RE = /\b(Boss|Staff)\b|\bagent\(s\)/i;

function makePage(lang = "en-US", routes = {}) {
  const page = createPage(routes);
  page.document.documentElement.lang = lang;
  return page;
}

test("common.js no longer contains englishLabels regex patch", () => {
  const src = readFileSync(path.resolve(__dirname, "../common.js"), "utf8");
  assert.doesNotMatch(src, /\benglishLabels\b/);
  assert.doesNotMatch(src, /\/ 桌面\$\//);
});

test("voice.js no longer uses Chinese regex to classify configuration errors", () => {
  const src = readFileSync(path.resolve(__dirname, "../voice.js"), "utf8");
  assert.doesNotMatch(src, /\/未配置\|尚未开启\|密钥\//);
});

test("every code in AN.i18nCodes renders non-empty zh and clean English without CJK or forbidden terms", () => {
  const zhPage = makePage("zh-CN");
  const enPage = makePage("en-US");
  const zhCodes = zhPage.context.AN.i18nCodes;
  const enCodes = enPage.context.AN.i18nCodes;
  const sampleParams = { status: "503", platform: "zhipu", page: "profile.md", detail: "timeout" };

  for (const code of Object.keys(zhCodes.CODES)) {
    const zh = zhCodes.render(code, sampleParams, "");
    const en = enCodes.render(code, sampleParams, "");
    assert.ok(zh.trim().length > 0, `${code}: empty zh`);
    assert.ok(en.trim().length > 0, `${code}: empty en`);
    assert.doesNotMatch(en, CJK_RE, `${code}: English contains CJK: ${en}`);
    assert.doesNotMatch(en, FULLWIDTH_PUNC_RE, `${code}: English contains full-width punc: ${en}`);
    assert.doesNotMatch(en, FORBIDDEN_EN_RE, `${code}: English uses forbidden term: ${en}`);
  }

  // Unknown code safely falls back.
  assert.equal(enCodes.render("unknown.code", {}, "Fallback error"), "Fallback error");
  assert.equal(enCodes.errorMessage({ code: "unknown.code", error: "Raw backend error" }, "Default"), "Raw backend error");
  assert.equal(enCodes.errorMessage({ error: "Legacy error" }, "Default"), "Legacy error");
  assert.equal(enCodes.errorMessage({}, "Default"), "Default");
});

test("update blockers render bilingual copy for all known kinds and fall back for unknown kinds", () => {
  const zh = makePage("zh-CN").context.AN.i18nCodes;
  const en = makePage("en-US").context.AN.i18nCodes;

  for (const kind of en.BLOCKER_KINDS) {
    const item = { kind, count: 2, source: "Claude Code", summary: "旧中文摘要", action: "旧中文指引" };
    const rZh = zh.updateBlocker(item);
    const rEn = en.updateBlocker(item);
    assert.ok(rZh.summary && rZh.action, `${kind}: empty zh blocker`);
    assert.ok(rEn.summary && rEn.action, `${kind}: empty en blocker`);
    assert.doesNotMatch(rEn.summary, CJK_RE, `${kind}: en summary has CJK: ${rEn.summary}`);
    assert.doesNotMatch(rEn.action, CJK_RE, `${kind}: en action has CJK: ${rEn.action}`);
    assert.doesNotMatch(rEn.summary, FULLWIDTH_PUNC_RE, `${kind}: en summary has full-width punc: ${rEn.summary}`);
  }

  // Singular vs plural in English.
  assert.match(en.updateBlocker({ kind: "running_invocation", count: 1, source: "Codex" }).summary, /1 background task is still running/);
  assert.match(en.updateBlocker({ kind: "running_invocation", count: 3, source: "Codex" }).summary, /3 background tasks are still running/);

  // Unknown blocker falls back to raw summary/action.
  const unknown = en.updateBlocker({ kind: "future_blocker", summary: "Future summary", action: "Future action" });
  assert.equal(unknown.summary, "Future summary");
  assert.equal(unknown.action, "Future action");
});

test("hosts, stage, voice platforms, skills, dream, and quota render native bilingual copy", () => {
  const zh = makePage("zh-CN").context.AN.i18nCodes;
  const en = makePage("en-US").context.AN.i18nCodes;

  // Hosts
  const wb = { id: "workbuddy", boss: "workbuddy", label: "WorkBuddy 桌面", display: { kind: "desktop", base: "WorkBuddy" } };
  assert.equal(zh.hostLabel(wb), "WorkBuddy 桌面");
  assert.equal(en.hostLabel(wb), "WorkBuddy Desktop");

  const cd = { id: "claude-desktop", boss: "claude", label: "Claude 桌面", display: { kind: "desktop", base: "Claude" } };
  assert.equal(en.hostLabel(cd), "Claude Desktop");

  const t3 = { id: "antigravity@t3-a1", boss: "antigravity", label: "Antigravity（T3 Code · a1）", display: { kind: "t3", base: "Antigravity", detail: "a1" } };
  assert.equal(en.hostLabel(t3), "Antigravity (T3 Code · a1)");
  assert.doesNotMatch(en.hostReopen(t3, "app"), CJK_RE);

  assert.equal(en.hostInstallMethod({ kind: "install_script", label: "安装脚本" }), "Install script");
  assert.equal(zh.hostInstallMethod({ kind: "install_script", label: "Install script" }), "安装脚本");

  // Stage
  assert.equal(en.stageBossLabel(null, null, "未知主管"), "Unknown supervisor");
  assert.equal(en.stageBossLabel("claude", "claude-desktop", "Claude 桌面"), "Claude Desktop");
  assert.equal(en.stageSpeakerLabel({ label_code: "stage.manager_forward", label: "主管转发" }), "Forwarded by supervisor");
  assert.equal(en.stageLine({ line_code: "stage.review_pending", line: "待审核：请在主管对话中决定" }), "Pending review: decide in the supervisor chat");

  // Voice platforms & config errors
  for (const id of en.VOICE_PLATFORM_IDS) {
    const nameEn = en.voicePlatformName(id, "");
    const nameZh = zh.voicePlatformName(id, "");
    assert.ok(nameEn && nameZh, `platform ${id} missing name`);
    assert.doesNotMatch(nameEn, CJK_RE, `platform ${id} English name has CJK: ${nameEn}`);
  }
  assert.equal(en.voicePlatformName("zhipu"), "Zhipu GLM");
  assert.equal(en.voicePlatformName("qwen"), "Qwen");
  assert.equal(en.voicePlatformName("volcengine"), "Volcengine Ark (Doubao)");
  assert.equal(en.voicePlatformName("siliconflow"), "SiliconFlow");
  assert.equal(en.isVoiceConfigError("voice.api_key_missing", ""), true);
  assert.equal(en.isVoiceConfigError("voice.extension_off", ""), true);
  assert.equal(en.isVoiceConfigError("voice.rate_limited", ""), false);

  // Skills
  for (const name of en.SKILL_NAMES) {
    const metaEn = en.skillMeta({ name, title: "中文标题", description: "中文描述" });
    const metaZh = zh.skillMeta({ name, title: "English", description: "English" });
    assert.ok(metaEn.title && metaEn.description);
    assert.ok(metaZh.title && metaZh.description);
    assert.doesNotMatch(metaEn.title, CJK_RE);
    assert.doesNotMatch(metaEn.description, CJK_RE);
  }

  // Dream structured item details
  const dreamAdded = { bot: null, status: "completed", changed: true, stats: { added: 2, removed: 1, splits: 0 } };
  assert.equal(zh.dreamItemDetail(dreamAdded), "新增 2 条、删除 1 条");
  assert.equal(en.dreamItemDetail(dreamAdded), "2 added, 1 removed");
  const dreamNoChange = { bot: null, status: "completed", changed: false, status_code: "no_changes", stats: { added: 0, removed: 0, splits: 0 } };
  assert.equal(en.dreamItemDetail(dreamNoChange), "no changes");

  // Quota errors
  const qHttp = { error_code: "quota.grok_http_error", error_params: { status: "502" }, error: "Grok quota check failed (HTTP 502)" };
  assert.equal(zh.quotaError(qHttp), "Grok 查询失败（HTTP 502）");
  assert.equal(en.quotaError(qHttp), "Grok quota check failed (HTTP 502)");
  assert.equal(en.quotaError({ error: "Legacy quota error" }), "Legacy quota error");
});

test("update-dialog renders bilingual notes_i18n, falls back to legacy notes, and renders structured blockers in English with zero CJK", async () => {
  const routes = {
    "/app/status": { version: "1.22.1", update: { state: "idle" }, service: { state: "ok", version: "1.22.1" } },
    "/app/update/check": {
      version: "1.22.1",
      update: {
        state: "available",
        version: "1.23.0",
        notes: {
          items: [
            { version: "1.23.0", notes: "- 中文说明", notes_i18n: { zh: "- 中文说明", en: "- Native English notes" } },
            { version: "1.22.2", notes: "- Legacy notes fallback" },
          ],
        },
      },
      service: { state: "ok", version: "1.22.1" },
    },
  };
  const page = makePage("en-US", routes);
  page.context.window.dispatchEvent = () => {};
  page.context.CustomEvent = function CustomEvent(type, init) { this.type = type; this.detail = init?.detail; };
  page.context.addEventListener = () => {};
  page.load("update-dialog.js");
  page.context.AN.updateFlow();
  await settle();
  const dialog = page.document.querySelector("dialog.upd");
  assert.ok(dialog, "update dialog should open");
  const text = dialog.textContent;
  assert.match(text, /Native English notes/);
  assert.match(text, /Legacy notes fallback/);
  assert.doesNotMatch(text, CJK_RE, `English update dialog leaked CJK: ${text}`);
});

test("AN.post renders structured HTTP error codes in English without CJK", async () => {
  const page = makePage("en-US");
  page.context.fetch = async () => ({
    ok: false,
    status: 400,
    json: async () => ({ code: "voice.api_key_missing", error: "请先保存所选引擎的 API 密钥" }),
  });
  await assert.rejects(
    () => page.context.AN.post("/app/voice/speak", {}),
    (err) => {
      assert.equal(err.code, "voice.api_key_missing");
      assert.match(err.message, /Save the API key/);
      assert.doesNotMatch(err.message, CJK_RE);
      return true;
    },
  );
});

test("AN.groupLabel, AN.hostLabel, AN.bossLabels, blocker internal sources, and dream generic failures work cleanly in English", () => {
  const enPage = makePage("en-US");
  const { groupLabel, hostLabel, bossLabels, i18nCodes } = enPage.context.AN;

  // Desktop labels localize cleanly without englishLabels().
  assert.equal(hostLabel({ id: "workbuddy", label: "WorkBuddy 桌面" }), "WorkBuddy Desktop");
  assert.equal(hostLabel({ id: "claude-desktop", label: "Claude 桌面" }), "Claude Desktop");
  assert.equal(groupLabel({ host: "claude", app: "claude-desktop", label: "Claude 桌面" }), "Claude Desktop");
  assert.equal(groupLabel({ host: "codex", app: "codex-desktop", label: "Codex 桌面" }), "Codex Desktop");
  assert.equal(groupLabel({ host: null, app: null, label: "未知主管" }), "Unknown supervisor");
  assert.deepEqual(
    [...bossLabels({ keys: ["workbuddy", "claude-desktop"], labels: ["WorkBuddy 桌面", "Claude 桌面"] })],
    ["WorkBuddy Desktop", "Claude Desktop"],
  );

  // Internal sources like tray-private-service are not prefixed onto blocker summaries.
  const b = i18nCodes.updateBlocker({ kind: "running_invocation", count: 1, source: "tray-private-service" });
  assert.equal(b.summary, "1 background task is still running");
  assert.doesNotMatch(b.summary, /tray-private-service/);

  // Generic dream failure/conflict does not mask specific summary text.
  assert.equal(
    i18nCodes.dreamItemDetail({ bot: null, status: "failed", status_code: "failed", reason_code: "batch_failed", summary: "specific err" }),
    null,
  );
  assert.equal(
    i18nCodes.dreamItemDetail({ bot: "b1", status: "conflict", status_code: "conflict", summary: "specific conflict" }),
    null,
  );
});
