const test = require("node:test");
const assert = require("node:assert/strict");
const { common } = require("./helpers/common.cjs");

test("boss and employees are required, Bots optional, each with its one-line note", () => {
  for (const [english, tags] of [[false, ["必选", "必选", "可选"]], [true, ["Required", "Required", "Optional"]]]) {
    const { ROLES, roleTag } = common(english);
    assert.deepEqual(Object.keys(ROLES), ["boss", "employee", "bot"]);
    assert.deepEqual(Object.keys(ROLES).map((key) => roleTag(key).textContent), tags);
    assert.deepEqual(Object.values(ROLES).map((role) => role.required), [true, true, false]);
    for (const role of Object.values(ROLES)) assert.ok(role.note.length > 10);
  }
});

test("one model reads the same whichever CLI, route or date its ID carries", () => {
  const AN = common();
  for (const [id, name] of [
    ["claude-opus-5-6", "Opus 5.6"], ["claude-opus-5-5", "Opus 5.5"], ["claude-sonnet-5", "Sonnet 5"],
    ["claude-haiku-4-5-20251001", "Haiku 4.5"], ["claude-3-5-haiku-20241022", "Haiku 3.5"], ["claude-opus-5-5[1m]", "Opus 5.5"],
    ["anthropic/claude-opus-5.5", "Opus 5.5"], ["claude-opus-5-5-high", "Opus 5.5 (High)"], ["opus", "Opus"],
    ["gpt-6.3-astra", "GPT-6.3-Astra"], ["codex/gpt-6.3-astra", "GPT-6.3-Astra"],
    ["gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"], ["google/models/gemini-4-neon", "Gemini 4 Neon"], ["gemini-helium-medium", "Gemini Helium (Medium)"],
    ["grok/grok-4.7", "Grok 4.7"], ["GLM-5.3", "GLM-5.3"], ["trae-cn/glm-5.3-flash-max", "GLM-5.3-Flash-Max"],
    ["opencode-go/deepseek-v4.1-flash", "DeepSeek V4.1 Flash"], ["kimi-k3.1-pro", "Kimi K3.1 Pro"], ["qwen3.8-flash", "Qwen3.8 Flash"],
    // Unknown families and names a CLI already spelled out stay as they are.
    ["hy4-free", "hy4-free"], ["codex-auto-review", "codex-auto-review"], ["Opus 5.6", "Opus 5.6"], ["Gemini 4 Hydrogen (Medium)", "Gemini 4 Hydrogen (Medium)"], ["", ""],
  ]) assert.equal(AN.modelName(id), name, id);
  assert.equal(AN.modelChoice("google-ai-ultra/gemini-4-neon"), "Gemini 4 Neon · google-ai-ultra", "a list to pick from tells routes apart");
  assert.equal(AN.modelChoice("claude-opus-5-5"), "Opus 5.5");
  assert.equal(AN.modelChoice("claude-opus-5-5[1m]"), "Opus 5.5 · 1M", "the long-context entry is not the plain one");
  assert.equal(AN.modelChoice("sonnet[1m]", AN.listedModel("sonnet[1m]", "Sonnet (1M context)")), "Sonnet · 1M");
  assert.equal(AN.modelChoice("anthropic/claude-3-5-sonnet-20241022"), "Sonnet 3.5 · 20241022 · anthropic");
  assert.notEqual(AN.modelChoice("claude-3-5-sonnet-20240620"), AN.modelChoice("claude-3-5-sonnet-20241022"));
  assert.equal(AN.modelChoice("hy4-20260101"), "hy4-20260101", "an ID shown whole does not repeat its date");
  assert.equal(AN.listedModel(undefined, undefined), "");
  assert.equal(AN.listedModel(null, "Named"), "Named");
  assert.equal(AN.listedModel("space-bunny", "Space Bunny"), "Space Bunny", "an unreadable ID goes by its source's name");
  assert.equal(AN.listedModel("claude-opus-5-5", "Claude Opus 5.5"), "Opus 5.5");
  assert.deepEqual({ ...AN.deskParts({ identity: { provider: "antigravity", model_short: "gemini-4-neon-xhigh", model_source: "native" } }) },
    { name: "Gemini 4 Neon", effort: "xhigh" });
  AN.setFullModelNames(true);
  assert.equal(AN.modelName("anthropic/claude-opus-5.5"), "anthropic/claude-opus-5.5", "the raw ID stays one setting away");
  assert.equal(AN.modelChoice("google-ai-ultra/gemini-4-neon"), "google-ai-ultra/gemini-4-neon");
  assert.equal(AN.listedModel("space-bunny", "Space Bunny"), "space-bunny");
});
