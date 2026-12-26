"use strict";
// Guards tray UI typography tokens: CSS and JS must use the size and weight tokens in theme.css
// instead of literal numbers. See docs/context/ui-typography.md.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const UI = path.join(__dirname, "..");
const read = (name) => fs.readFileSync(path.join(UI, name), "utf8").replace(/\r\n/g, "\n");

// Round 2 backlog (Office / Chat / mock): currently edited by parallel teams; clear this list in Round 2.
const ROUND2_CSS_TODO = new Set([
  "chat.css",
  "chat-timeline.css",
  "office-look.css",
]);

const ROUND2_JS_TODO = new Set([
  "chat-swarm.js",
  "mock.js",
]);

const EXPECTED_SIZE_TOKENS = [
  "--text-micro",
  "--text-xs",
  "--text-sm",
  "--text-md",
  "--text-lg",
  "--text-metric",
];

const EXPECTED_WEIGHT_TOKENS = [
  "--fw-regular",
  "--fw-medium",
  "--fw-semibold",
];

const EXPECTED_LH_TOKENS = [
  "--lh-tight",
  "--lh-snug",
  "--lh-normal",
  "--lh-relaxed",
];

function stripCssComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, "");
}

function parseThemeTokens(css) {
  const clean = stripCssComments(css);
  const rootMatch = clean.match(/:root\s*\{([^}]*)\}/);
  assert.ok(rootMatch, "theme.css must have a :root block");
  const body = rootMatch[1];
  const tokens = new Map();
  for (const m of body.matchAll(/(--(?:text|fw|lh)-[a-z0-9-]+)\s*:\s*([^;]+);/g)) {
    tokens.set(m[1], m[2].trim());
  }
  return tokens;
}

test("theme.css defines the exact typography size, weight, and line-height tokens", () => {
  const theme = read("theme.css");
  const tokens = parseThemeTokens(theme);

  const sizeKeys = [...tokens.keys()].filter((k) => k.startsWith("--text-"));
  const weightKeys = [...tokens.keys()].filter((k) => k.startsWith("--fw-"));
  const lhKeys = [...tokens.keys()].filter((k) => k.startsWith("--lh-"));

  assert.deepEqual(sizeKeys.sort(), [...EXPECTED_SIZE_TOKENS].sort(), "size tokens in theme.css must match the 5 tiers plus --text-micro");
  assert.deepEqual(weightKeys.sort(), [...EXPECTED_WEIGHT_TOKENS].sort(), "weight tokens in theme.css must stay on 3 tiers");
  assert.deepEqual(lhKeys.sort(), [...EXPECTED_LH_TOKENS].sort(), "line-height tokens in theme.css must match expected tiers");

  // Minimum UI text size is 12px; only --text-micro may be 11px and must document its restricted use.
  const microPx = parseFloat(tokens.get("--text-micro"));
  assert.equal(microPx, 11, "--text-micro must be 11px");
  assert.match(theme, /--text-micro\s*:\s*11px;[^\n]*(?:chart|tick|badge|number)/i, "--text-micro must state its restricted purpose in theme.css");
  for (const key of EXPECTED_SIZE_TOKENS.filter((k) => k !== "--text-micro")) {
    const px = parseFloat(tokens.get(key));
    assert.ok(Number.isFinite(px) && px >= 12, `${key} must be >= 12px, got ${tokens.get(key)}`);
  }

  assert.deepEqual(
    EXPECTED_WEIGHT_TOKENS.map((k) => Number(tokens.get(k))),
    [400, 500, 600],
    "font weights must be restricted to 400, 500, 600",
  );
});

test("Round 2 backlog entries exist so the allowlist stays clean and removable", () => {
  for (const name of [...ROUND2_CSS_TODO, ...ROUND2_JS_TODO]) {
    assert.equal(fs.existsSync(path.join(UI, name)), true, `Round 2 backlog file ${name} no longer exists; remove it from TODO list`);
  }
});

test("all in-scope CSS files use typography tokens for font-size, font-weight, and font shorthands", () => {
  const themeTokens = parseThemeTokens(read("theme.css"));
  const cssFiles = fs.readdirSync(UI)
    .filter((name) => name.endsWith(".css") && name !== "theme.css" && !ROUND2_CSS_TODO.has(name))
    .sort();

  assert.ok(cssFiles.length >= 13, `expected at least 13 in-scope CSS files, found ${cssFiles.length}`);

  const violations = [];
  for (const file of cssFiles) {
    const clean = stripCssComments(read(file));
    const lines = clean.split("\n");
    lines.forEach((line, idx) => {
      const ln = idx + 1;
      for (const m of line.matchAll(/\bfont-size\s*:\s*([^;{}]+)/g)) {
        const val = m[1].trim().replace(/\s*!important\s*$/, "");
        if (val === "0" || val === "inherit") continue;
        const tok = val.match(/^var\((--text-[a-z0-9-]+)\)$/);
        if (!tok || !themeTokens.has(tok[1])) {
          violations.push(`${file}:${ln} font-size: ${val}`);
        }
      }
      for (const m of line.matchAll(/\bfont-weight\s*:\s*([^;{}]+)/g)) {
        const val = m[1].trim().replace(/\s*!important\s*$/, "");
        if (val === "inherit") continue;
        const tok = val.match(/^var\((--fw-[a-z0-9-]+)\)$/);
        if (!tok || !themeTokens.has(tok[1])) {
          violations.push(`${file}:${ln} font-weight: ${val}`);
        }
      }
      for (const m of line.matchAll(/(?<![-\w])font\s*:\s*([^;{}]+)/g)) {
        const val = m[1].trim().replace(/\s*!important\s*$/, "");
        if (val === "inherit") continue;
        if (/\b\d+(?:\.\d+)?(?:px|rem|em|pt|%)\b/i.test(val) || /(?:^|\s)[1-9]00(?:\s|$)/.test(val)) {
          violations.push(`${file}:${ln} font shorthand uses literal size/weight: ${val}`);
        }
      }
    });
  }

  assert.deepEqual(violations, [], `Found raw font-size / font-weight literals:\n${violations.join("\n")}`);
});

test("all in-scope JS files avoid literal font-size and font-weight numbers", () => {
  const jsFiles = fs.readdirSync(UI)
    .filter((name) => name.endsWith(".js") && !ROUND2_JS_TODO.has(name))
    .sort();

  const violations = [];
  for (const file of jsFiles) {
    const lines = read(file).split("\n");
    let inBlockComment = false;
    lines.forEach((rawLine, idx) => {
      let line = rawLine;
      if (inBlockComment) {
        const end = line.indexOf("*/");
        if (end < 0) return;
        line = line.slice(end + 2);
        inBlockComment = false;
      }
      line = line.replace(/\/\*[\s\S]*?\*\//g, "");
      const blockStart = line.indexOf("/*");
      if (blockStart >= 0) {
        line = line.slice(0, blockStart);
        inBlockComment = true;
      }
      const trimmed = line.trim();
      if (!trimmed || trimmed.startsWith("//")) return;
      const ln = idx + 1;

      if (/\bfont-size\s*:\s*(?!var\(--text-|inherit\b|0\b)[^;'"`}]*\d/i.test(line)) {
        violations.push(`${file}:${ln} inline font-size literal: ${trimmed}`);
      }
      if (/\bfont-weight\s*:\s*(?!var\(--fw-|inherit\b)[^;'"`}]*\d/i.test(line)) {
        violations.push(`${file}:${ln} inline font-weight literal: ${trimmed}`);
      }
      if (/\bfontSize\s*[:=]\s*['"`]?\d/.test(line)) {
        violations.push(`${file}:${ln} JS fontSize literal: ${trimmed}`);
      }
      if (/\bfontWeight(?:Bold)?\s*[:=]\s*['"`]?\d/.test(line)) {
        violations.push(`${file}:${ln} JS fontWeight literal: ${trimmed}`);
      }
      if (/["']font-size["']\s*:\s*(?!["']var\(--text-)/.test(line)) {
        violations.push(`${file}:${ln} SVG font-size attribute literal: ${trimmed}`);
      }
      if (/(?<![-\w])font\s*[:=]\s*['"`][^'"`]*\b\d+(?:\.\d+)?(?:px|rem|em|pt)\b/i.test(line)) {
        violations.push(`${file}:${ln} JS font shorthand literal: ${trimmed}`);
      }
    });
  }

  assert.deepEqual(violations, [], `Found raw JS font-size / font-weight literals:\n${violations.join("\n")}`);
});
