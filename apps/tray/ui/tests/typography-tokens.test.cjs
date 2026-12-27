"use strict";
// Guards tray UI typography tokens: CSS and JS must use the size and weight tokens in theme.css
// instead of literal numbers. See docs/context/ui-typography.md.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const UI = path.join(__dirname, "..");
const read = (name) => fs.readFileSync(path.join(UI, name), "utf8").replace(/\r\n/g, "\n");

// --text-micro (11px) is strictly limited to chart axis ticks and pure-number badges/counters.
const MICRO_ALLOWED = new Set([
  "chat.css::.hive-map .n",
  "panel.css::.quota-pct small",
  "score.css::.s-hist .s-axis",
  "score.css::.s-hist .s-axis-desc",
  "settings.css::.account-wizard-num",
  "usage.css::.u-axis",
  "usage.css::.u-peak-text",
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

// What stands on the office canvas is set in the world under its camera, whose text units (--u, --tu, --su, --au) grow as the
// camera goes out. There a size is one of the tokens' numbers times such a unit, at most capped for a close camera (--k).
const CANVAS_FILES = new Set(["chat.css", "office-look.css"]);
const CANVAS_UNIT = String.raw`var\(--(?:[tsa]u, (?:var\(--tu, )?var\(--u\)\)?|u)\)`;
const CANVAS_SIZE = new RegExp(String.raw`^(?:calc\((\d+(?:\.\d+)?) \* ${CANVAS_UNIT}\)|min\(calc\((\d+(?:\.\d+)?) \* ${CANVAS_UNIT}\), calc\((\d+(?:\.\d+)?)px / var\(--k, 1\)\)\))$`);
const CANVAS_CAPPED = /^min\(var\((--text-[a-z]+)\), calc\(var\((--text-[a-z]+)\) \/ var\(--k, 1\)\)\)$/;
function onCanvas(file, val, themeTokens) {
  if (!CANVAS_FILES.has(file)) return false;
  const capped = CANVAS_CAPPED.exec(val);
  if (capped) return capped.slice(1).every((name) => name !== "--text-micro" && themeTokens.has(name));
  const size = CANVAS_SIZE.exec(val);
  if (size?.[3] && Number(size[3]) < Number(size[2])) return false; // a cap below the size itself would set it smaller than any token
  return Boolean(size) && EXPECTED_SIZE_TOKENS.some((name) => name !== "--text-micro" && parseFloat(themeTokens.get(name)) === Number(size[1] ?? size[2]));
}

function stripCssComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, ""));
}

function lineAt(text, offset) {
  let line = 1;
  for (let i = 0; i < offset; i++) if (text.charCodeAt(i) === 10) line++;
  return line;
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

// Walks CSS rule blocks (including inside @media and respecting quoted strings) so multi-line
// declarations and selector ownership of --text-micro are both checked accurately.
function scanCssSource(file, rawCss, themeTokens) {
  const clean = stripCssComments(rawCss.replace(/\r\n/g, "\n"));
  const violations = [];
  const stack = [];
  let tokenStart = 0;
  let quote = "";

  const checkDecls = (selector, decls, baseOffset) => {
    let cursor = 0;
    for (const part of decls.split(";")) {
      const partOffset = baseOffset + cursor;
      cursor += part.length + 1;
      const colon = part.indexOf(":");
      if (colon < 0) continue;
      const prop = part.slice(0, colon).trim().toLowerCase();
      const rawVal = part.slice(colon + 1).trim();
      if (!rawVal) continue;
      const val = rawVal.replace(/\s*!important\s*$/i, "").replace(/\s+/g, " ").trim();
      const ln = lineAt(clean, partOffset);

      if (prop === "font-size") {
        if (val === "0" || val === "inherit" || onCanvas(file, val, themeTokens)) continue;
        const tok = val.match(/^var\((--text-[a-z0-9-]+)\)$/);
        if (!tok || !themeTokens.has(tok[1])) {
          violations.push(`${file}:${ln} font-size: ${val}`);
        } else if (tok[1] === "--text-micro") {
          const normSel = selector.replace(/\s+/g, " ").trim();
          if (!MICRO_ALLOWED.has(`${file}::${normSel}`)) {
            violations.push(`${file}:${ln} --text-micro used outside chart/badge allowlist (${normSel})`);
          }
        }
      } else if (prop === "font-weight") {
        if (val === "inherit") continue;
        const tok = val.match(/^var\((--fw-[a-z0-9-]+)\)$/);
        if (!tok || !themeTokens.has(tok[1])) {
          violations.push(`${file}:${ln} font-weight: ${val}`);
        }
      } else if (prop === "font") {
        if (val === "inherit") continue;
        const withoutVars = val.replace(/var\([^)]*\)/g, "");
        if (
          /\b\d+(?:\.\d+)?(?:px|rem|em|pt|%)\b/i.test(withoutVars)
          || /\b[1-9]\d{2}\b/.test(withoutVars)
          || /\b(?:bold|bolder|lighter)\b/i.test(withoutVars)
        ) {
          violations.push(`${file}:${ln} font shorthand uses literal size/weight: ${val}`);
        }
      }
    }
  };

  for (let i = 0; i < clean.length; i++) {
    const ch = clean[i];
    if (quote) {
      if (ch === "\\" && i + 1 < clean.length) i++;
      else if (ch === quote) quote = "";
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      continue;
    }
    if (ch === "{") {
      const parent = stack.at(-1);
      const rawHeader = clean.slice(tokenStart, i);
      if (parent && !parent.header.startsWith("@")) {
        const lastSemi = rawHeader.lastIndexOf(";");
        if (lastSemi >= 0) {
          parent.segments.push([rawHeader.slice(0, lastSemi + 1), tokenStart]);
        }
        const header = rawHeader.slice(lastSemi + 1).trim();
        stack.push({ header, segments: [], segStart: i + 1 });
      } else {
        stack.push({ header: rawHeader.trim(), segments: [], segStart: i + 1 });
      }
      tokenStart = i + 1;
    } else if (ch === "}") {
      const frame = stack.pop();
      if (frame && !frame.header.startsWith("@")) {
        frame.segments.push([clean.slice(frame.segStart, i), frame.segStart]);
        for (const [seg, off] of frame.segments) checkDecls(frame.header, seg, off);
      }
      const parent = stack.at(-1);
      if (parent) parent.segStart = i + 1;
      tokenStart = i + 1;
    }
  }
  return violations;
}

const REGEX_PREFIX_KEYWORDS = new Set([
  "return", "case", "throw", "in", "of", "typeof", "void", "delete", "new", "yield", "await", "else", "do",
]);

// Strips real JS comments (// and /* */) while respecting strings, template literals, and regex literals.
function stripJsComments(rawJs) {
  const src = rawJs.replace(/\r\n/g, "\n");
  let out = "";
  let i = 0;
  let mode = "code"; // code | sq | dq | tpl | regex | line | block
  let inRegexClass = false;
  let lastSig = ""; // last non-whitespace char or identifier
  while (i < src.length) {
    const c = src[i];
    const next = src[i + 1];
    if (mode === "code") {
      if (c === "/" && next === "/") {
        mode = "line";
        out += "  ";
        i += 2;
      } else if (c === "/" && next === "*") {
        mode = "block";
        out += "  ";
        i += 2;
      } else if (c === "/" && (
        lastSig === ""
        || "([{:;,=!?&|^~+-*%<>".includes(lastSig)
        || REGEX_PREFIX_KEYWORDS.has(lastSig)
      )) {
        mode = "regex";
        inRegexClass = false;
        out += c;
        i++;
      } else if (c === "'") {
        mode = "sq";
        out += c;
        i++;
      } else if (c === '"') {
        mode = "dq";
        out += c;
        i++;
      } else if (c === "`") {
        mode = "tpl";
        out += c;
        i++;
      } else {
        if (/[A-Za-z0-9_$]/.test(c)) {
          let j = i;
          while (j < src.length && /[A-Za-z0-9_$]/.test(src[j])) j++;
          const word = src.slice(i, j);
          lastSig = word;
          out += word;
          i = j;
        } else {
          if (!/\s/.test(c)) lastSig = c;
          out += c;
          i++;
        }
      }
    } else if (mode === "regex") {
      if (c === "\\" && i + 1 < src.length) {
        out += c + next;
        i += 2;
      } else if (c === "[") {
        inRegexClass = true;
        out += c;
        i++;
      } else if (c === "]") {
        inRegexClass = false;
        out += c;
        i++;
      } else if (c === "/" && !inRegexClass) {
        mode = "code";
        lastSig = ")";
        out += c;
        i++;
      } else if (c === "\n") {
        // Unterminated regex fallback
        mode = "code";
        out += c;
        i++;
      } else {
        out += c;
        i++;
      }
    } else if (mode === "line") {
      if (c === "\n") {
        mode = "code";
        out += "\n";
      } else {
        out += " ";
      }
      i++;
    } else if (mode === "block") {
      if (c === "*" && next === "/") {
        mode = "code";
        out += "  ";
        i += 2;
      } else {
        out += c === "\n" ? "\n" : " ";
        i++;
      }
    } else if (mode === "sq" || mode === "dq" || mode === "tpl") {
      const quote = mode === "sq" ? "'" : mode === "dq" ? '"' : "`";
      if (c === "\\" && i + 1 < src.length) {
        out += c + next;
        i += 2;
      } else if (c === quote) {
        mode = "code";
        lastSig = ")";
        out += c;
        i++;
      } else {
        out += c;
        i++;
      }
    }
  }
  return out;
}

const JS_PATTERNS = [
  ["inline font-size literal", /\bfont-size\s*:\s*(?!var\(--text-|inherit\b|0\b)[^;'"`}]*\d/gi],
  ["inline font-weight literal", /\bfont-weight\s*:\s*(?!var\(--fw-|inherit\b)[^;'"`}]*(?:\d|\bbold(?:er)?\b|\blighter\b)/gi],
  ["inline font shorthand literal", /(?<![-\w])font\s*:\s*(?!var\(|inherit\b)[^;'"`}]*\d(?:px|rem|em|pt)\b/gi],
  ["JS fontSize literal", /(?:["']font-size["']|\bfontSize)\s*[:=]\s*(?:['"`][^'"`]*(?:\d|\$\{[^}]+\}\s*(?:px|rem|em|pt))|\d)/gi],
  ["JS fontWeight literal", /(?:["']font-weight["']|\bfontWeight(?:Bold)?)\s*[:=]\s*['"`]?(?:\d|\bbold(?:er)?\b|\blighter\b)/gi],
  ["setAttribute/setProperty font literal", /\b(?:setAttribute|setProperty)\s*\(\s*['"]font-(?:size|weight)['"]\s*,\s*(?!['"]var\(--(?:text|fw)-)/gi],
  ["JS font shorthand literal", /(?<![-\w])font\s*[:=]\s*['"`][^'"`]*(?:\d+(?:\.\d+)?|\$\{[^}]+\})\s*(?:px|rem|em|pt)\b/gi],
];

function scanJsSource(file, rawJs) {
  const clean = stripJsComments(rawJs);
  const violations = [];
  for (const [label, regex] of JS_PATTERNS) {
    regex.lastIndex = 0;
    for (const m of clean.matchAll(regex)) {
      const ln = lineAt(clean, m.index);
      const snippet = m[0].replace(/\s+/g, " ").trim().slice(0, 80);
      violations.push(`${file}:${ln} ${label}: ${snippet}`);
    }
  }
  return violations;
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

test("all CSS files use typography tokens and keep --text-micro inside the allowlist", () => {
  const themeTokens = parseThemeTokens(read("theme.css"));
  const cssFiles = fs.readdirSync(UI)
    .filter((name) => name.endsWith(".css") && name !== "theme.css")
    .sort();

  assert.ok(cssFiles.length >= 16, `expected at least 16 CSS files, found ${cssFiles.length}`);

  const violations = [];
  for (const file of cssFiles) {
    violations.push(...scanCssSource(file, read(file), themeTokens));
  }
  assert.deepEqual(violations, [], `Found CSS typography violations:\n${violations.join("\n")}`);
});

test("all JS files avoid literal font-size and font-weight numbers", () => {
  const jsFiles = fs.readdirSync(UI)
    .filter((name) => name.endsWith(".js"))
    .sort();

  const violations = [];
  for (const file of jsFiles) {
    violations.push(...scanJsSource(file, read(file)));
  }
  assert.deepEqual(violations, [], `Found JS typography violations:\n${violations.join("\n")}`);
});

test("scanners catch multi-line CSS, non-hundred/keyword font shorthands, JS setters/templates, comments in strings, and CRLF", () => {
  const themeTokens = parseThemeTokens(read("theme.css"));

  const cssCases = [
    ["non-hundred shorthand", ".a { font: 650 var(--text-sm)/1.2 var(--sans); }"],
    ["bold keyword shorthand", ".a { font: bold var(--text-sm) var(--sans); }"],
    ["multiline font-size", ".a {\r\n  font-size:\r\n    14px;\r\n}"],
    ["unauthorized --text-micro", ".hint { font-size: var(--text-micro); }"],
    ["quoted closing brace in content", '.a { content: "}"; font-size: 11px; }'],
    ["parent decl before nested rule", ".a { font-size: 11px; & .b { color: red; } }"],
  ];
  for (const [name, sample] of cssCases) {
    assert.ok(scanCssSource("test.css", sample, themeTokens).length > 0, `CSS scanner must catch: ${name}`);
  }
  const canvas = (size, file = "chat.css") => scanCssSource(file, `.a { font-size: ${size}; }`, themeTokens).length;
  for (const size of ["calc(12 * var(--u))", "calc(13 * var(--tu, var(--u)))", "calc(12 * var(--su, var(--tu, var(--u))))", "min(calc(15 * var(--tu, var(--u))), calc(19.5px / var(--k, 1)))", "min(var(--text-xs), calc(var(--text-md) / var(--k, 1)))"]) {
    assert.equal(canvas(size), 0, `the canvas may use: ${size}`);
    assert.ok(canvas(size, "panel.css") > 0, `and nothing else may: ${size}`);
  }
  for (const size of ["calc(11 * var(--u))", "calc(11.5 * var(--u))", "calc(14 * var(--tu, var(--u)))", "calc(.72 * var(--size))", "calc(12px * 1)", "min(12px, calc(15px / var(--k, 1)))", "min(calc(10.5 * var(--tu, var(--u))), calc(15px / var(--k, 1)))", "min(calc(12 * var(--tu, var(--u))), calc(9px / var(--k, 1)))", "min(var(--text-micro), calc(var(--text-md) / var(--k, 1)))"])
    assert.ok(canvas(size) > 0, `CSS scanner must catch on the canvas as well: ${size}`);

  const jsCases = [
    ["quoted font-weight", 'const a = { "font-weight": 700 };'],
    ["setAttribute font-size", 'node.setAttribute("font-size", 11);'],
    ["setProperty font-size", 'el.style.setProperty("font-size", "14px");'],
    ["font shorthand in an inline style", '`<b style="margin:0;font:13px/1.6 monospace">`;'],
    ["template literal font", "el.style.font = `${n}px sans-serif`;"],
    ["/* inside string does not mask violation", 'const x = "/*"; el.style.fontSize = "11px";\r\n'],
    ["/* inside regex literal does not mask violation", 'const re = /:\\/*[^/]*@/; el.style.fontSize = "11px";\n'],
  ];
  for (const [name, sample] of jsCases) {
    assert.ok(scanJsSource("test.js", sample).length > 0, `JS scanner must catch: ${name}`);
  }
});

test("every in-scope JS file remains scanned all the way to EOF (no regex/string comment-mode leak)", () => {
  const jsFiles = fs.readdirSync(UI)
    .filter((name) => name.endsWith(".js"))
    .sort();
  for (const file of jsFiles) {
    const poisoned = `${read(file)}\nconst __eofProbe = { fontSize: "11px" };\n`;
    assert.ok(scanJsSource(file, poisoned).length > 0, `${file} must still be scanned at EOF`);
  }
});

test("ScoreChart prevents overlapping level descriptions at 9 and 10 levels", () => {
  const mkNode = (tag, attrs = {}, kids = []) => ({
    tag, attrs, kids,
    setAttribute(k, v) { this.attrs[k] = String(v); },
    append(...xs) { this.kids.push(...xs); },
  });
  const ctx = vm.createContext({
    AN: { L: (zh) => zh },
    document: { createElementNS: (_, tag) => mkNode(tag) },
  });
  ctx.window = ctx;
  vm.runInContext(read("score-chart.js"), ctx);

  const walk = (n, out = []) => {
    if (!n || typeof n === "string") return out;
    out.push(n);
    for (const k of n.kids || []) walk(k, out);
    return out;
  };
  const mkBins = (n) => Array.from({ length: n }, (_, i) => ({ index: i, count: i + 1, label: `档位说明${i}` }));

  // 9 levels (slot 30.2px, maxCols 4): truncated descriptions fit within 4 cols (e.g. 1 CJK + ellipsis).
  const descs9 = walk(ctx.ScoreChart.histogram({ mode: "levels", min: 0, max: 8, bins: mkBins(9) }, 4))
    .filter((n) => n.tag === "text" && String(n.attrs.class || "").includes("s-axis-desc"))
    .map((n) => n.kids.join(""));
  assert.equal(descs9.length, 9);
  for (const d of descs9) {
    const cols = [...d].reduce((a, ch) => a + (ch.charCodeAt(0) > 127 ? 2 : 1), 0);
    assert.ok(cols <= 4, `9-level label "${d}" must fit within 4 visual cols, got ${cols}`);
  }

  // 10 levels (slot 27.2px, maxCols 3 < 4): omit crowded sub-labels and keep full text in <title>.
  const nodes10 = walk(ctx.ScoreChart.histogram({ mode: "levels", min: 0, max: 9, bins: mkBins(10) }, 5));
  assert.equal(nodes10.filter((n) => n.tag === "text" && String(n.attrs.class || "").includes("s-axis-desc")).length, 0);
  assert.ok(nodes10.some((n) => n.tag === "title" && n.kids.join("").includes("档位说明9")));
});

test("TerminalView omits fontSize/fontWeightBold when CSS tokens are missing so xterm keeps defaults", () => {
  let receivedOpts = null;
  const ctx = vm.createContext({
    document: {
      documentElement: { dataset: { theme: "dark", motion: "full" } },
      createElement: () => ({ className: "", addEventListener() {} }),
    },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    Terminal: class {
      constructor(opts) { receivedOpts = opts; }
      loadAddon() {}
    },
    FitAddon: { FitAddon: class {} },
    crypto: { randomUUID: () => "test-id" },
  });
  ctx.window = ctx;
  vm.runInContext(read("terminal-view.js"), ctx);

  new ctx.TerminalView(1);
  assert.equal("fontSize" in receivedOpts, false, "fontSize key must be omitted when --text-sm is unavailable");
  assert.equal("fontWeightBold" in receivedOpts, false, "fontWeightBold key must be omitted when --fw-semibold is unavailable");
});
