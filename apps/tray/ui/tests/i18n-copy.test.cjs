"use strict";
// Zero-build static i18n gate for apps/tray/ui/*.js (excluding mock.js) and *.html.
// Checks multi-line and nested calls with a JS tokenizer + HTML tag scanner.
// Whole-file exemptions are forbidden; every exception below is exact (file + literal + reason).

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readdirSync, readFileSync } = require("node:fs");
const path = require("node:path");

const UI_DIR = path.resolve(__dirname, "..");
const CJK_RE = /[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/;
const FULLWIDTH_PUNC_RE = /[\u3000-\u303f\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65]/;
const FORBIDDEN_EN_AGENT_S_RE = /\bagent\(s\)/i;
const FORBIDDEN_EN_BOSS_RE = /\bBoss\b/;

// Exact exceptions only — never exempt an entire file.
const EN_CJK_EXCEPTIONS = new Map([
  ["voice-settings.js|中文", "Language self-name for Chinese reading language option"],
]);

const BARE_CJK_EXCEPTIONS = new Map([
  ["bots-settings.js|总管", "Legacy default steward name check (P1: remove after steward rename migration)"],
  ["common.js|[^副小大]", "Regex character class string passed to new RegExp() in stripRoleEnds"],
  ["hosts.js|安装脚本", "Backend install-method label compatibility match (P1: remove when backend emits structured ID)"],
  ["language-settings.js|中文", "Language self-name for Chinese interface language option"],
  ["member-updates.js|安装脚本", "Backend install-method label compatibility match (P1: remove when backend emits structured ID)"],
  ["memory-dream.js|没有改动", "Backend summary compatibility match (P1: remove when backend emits structured changed flag)"],
]);

const PLACEHOLDER_VAR_EXCEPTIONS = new Map([
  ["memory-settings.js|copies.length|rest", "Idiomatic zh total count (copies.length) vs en remainder count (rest)"],
  ["quota-format.js|d,time|enDate,time", "Locale-specific zh numeric month/day vs preformatted enDate"],
]);

const STRING_TOKEN_TYPES = new Set(["string", "tpl_no_sub", "tpl_head", "tpl_mid", "tpl_tail"]);
const REGEX_PREV_KEYWORDS = new Set([
  "return", "case", "throw", "in", "of", "typeof", "void", "delete", "new", "else", "do", "yield", "await",
]);
const REGEX_PREV_PUNC = new Set([
  "(", "[", "{", ",", ";", ":", "=", "?", "!", "&", "|", "^", "~", "+", "-", "*", "/", "%", "<", ">",
  "=>", "&&", "||", "??", "===", "!==", "==", "!=", "<=", ">=", "+=", "-=", "*=", "/=", "??=", "&&=", "||=",
]);
const JS_KEYWORDS = new Set([
  "true", "false", "null", "undefined", "typeof", "new", "in", "of", "instanceof", "void",
  "Math", "Number", "String", "Boolean", "Array", "Object", "AN", "L", "plural", "LNodes",
]);

function readNormalized(filePath) {
  return readFileSync(filePath, "utf8").replace(/\r\n/g, "\n");
}

function tokenizeJs(src) {
  const tokens = [];
  let i = 0;
  let line = 1;
  const len = src.length;
  const tplBraceStack = [];

  const canBeRegex = () => {
    if (!tokens.length) return true;
    const prev = tokens[tokens.length - 1];
    if (prev.type === "ident" && REGEX_PREV_KEYWORDS.has(prev.value)) return true;
    if (prev.type === "punc" && REGEX_PREV_PUNC.has(prev.value)) return true;
    if (prev.type === "tpl_expr_start") return true;
    return false;
  };

  while (i < len) {
    const ch = src[i];
    if (ch === "\n") { line++; i++; continue; }
    if (ch === " " || ch === "\t" || ch === "\r" || ch === "\f" || ch === "\v") { i++; continue; }
    if (ch === "/" && src[i + 1] === "/") {
      i += 2;
      while (i < len && src[i] !== "\n") i++;
      continue;
    }
    if (ch === "/" && src[i + 1] === "*") {
      i += 2;
      while (i < len && !(src[i] === "*" && src[i + 1] === "/")) {
        if (src[i] === "\n") line++;
        i++;
      }
      i += 2;
      continue;
    }
    if (ch === "\"" || ch === "'") {
      const startLine = line;
      const quote = ch;
      let val = "";
      i++;
      while (i < len && src[i] !== quote) {
        if (src[i] === "\\") {
          const next = src[i + 1];
          if (next === "\n") line++;
          val += next === "n" ? "\n" : next === "t" ? "\t" : next === "r" ? "\r" : (next || "");
          i += 2;
        } else {
          if (src[i] === "\n") line++;
          val += src[i++];
        }
      }
      i++;
      tokens.push({ type: "string", value: val, line: startLine });
      continue;
    }
    if (ch === "`") {
      const startLine = line;
      i++;
      let val = "";
      while (i < len && src[i] !== "`") {
        if (src[i] === "\\") {
          const next = src[i + 1];
          if (next === "\n") line++;
          val += next || "";
          i += 2;
        } else if (src[i] === "$" && src[i + 1] === "{") {
          tokens.push({ type: "tpl_head", value: val, line: startLine });
          tokens.push({ type: "tpl_expr_start", value: "${", line });
          tplBraceStack.push(0);
          i += 2;
          val = null;
          break;
        } else {
          if (src[i] === "\n") line++;
          val += src[i++];
        }
      }
      if (val !== null) {
        i++;
        tokens.push({ type: "tpl_no_sub", value: val, line: startLine });
      }
      continue;
    }
    if (ch === "}" && tplBraceStack.length > 0 && tplBraceStack[tplBraceStack.length - 1] === 0) {
      tplBraceStack.pop();
      tokens.push({ type: "tpl_expr_end", value: "}", line });
      const startLine = line;
      i++;
      let val = "";
      while (i < len && src[i] !== "`") {
        if (src[i] === "\\") {
          const next = src[i + 1];
          if (next === "\n") line++;
          val += next || "";
          i += 2;
        } else if (src[i] === "$" && src[i + 1] === "{") {
          tokens.push({ type: "tpl_mid", value: val, line: startLine });
          tokens.push({ type: "tpl_expr_start", value: "${", line });
          tplBraceStack.push(0);
          i += 2;
          val = null;
          break;
        } else {
          if (src[i] === "\n") line++;
          val += src[i++];
        }
      }
      if (val !== null) {
        i++;
        tokens.push({ type: "tpl_tail", value: val, line: startLine });
      }
      continue;
    }
    if (ch === "/" && canBeRegex()) {
      const startLine = line;
      i++;
      let inClass = false;
      while (i < len) {
        if (src[i] === "\\") { i += 2; continue; }
        if (src[i] === "[") inClass = true;
        else if (src[i] === "]") inClass = false;
        else if (src[i] === "/" && !inClass) { i++; break; }
        else if (src[i] === "\n") { line++; break; }
        i++;
      }
      while (i < len && /[a-zA-Z]/.test(src[i])) i++;
      tokens.push({ type: "regex", value: "/re/", line: startLine });
      continue;
    }
    if (/[A-Za-z_$]/.test(ch)) {
      const startLine = line;
      const start = i;
      while (i < len && /[A-Za-z0-9_$]/.test(src[i])) i++;
      tokens.push({ type: "ident", value: src.slice(start, i), line: startLine });
      continue;
    }
    if (/[0-9]/.test(ch)) {
      const startLine = line;
      const start = i;
      while (i < len && /[0-9a-fA-FxXoObB._eE]/.test(src[i])) i++;
      tokens.push({ type: "number", value: src.slice(start, i), line: startLine });
      continue;
    }
    if (ch === "{" && tplBraceStack.length > 0) tplBraceStack[tplBraceStack.length - 1]++;
    else if (ch === "}" && tplBraceStack.length > 0) tplBraceStack[tplBraceStack.length - 1]--;
    const three = src.slice(i, i + 3);
    const two = src.slice(i, i + 2);
    if (["===", "!==", "??=", "&&=", "||=", "..."].includes(three)) {
      tokens.push({ type: "punc", value: three, line });
      i += 3;
    } else if (["=>", "&&", "||", "??", "==", "!=", "<=", ">=", "+=", "-=", "*=", "/=", "?.", "++", "--"].includes(two)) {
      tokens.push({ type: "punc", value: two, line });
      i += 2;
    } else {
      tokens.push({ type: "punc", value: ch, line });
      i++;
    }
  }
  return tokens;
}

function parseCallArgs(tokens, openParenIndex) {
  const args = [];
  let argStart = openParenIndex + 1;
  let depth = 0;
  let j = openParenIndex + 1;
  for (; j < tokens.length; j++) {
    const tk = tokens[j];
    if (tk.type === "punc" && (tk.value === "(" || tk.value === "[" || tk.value === "{")) depth++;
    else if (tk.type === "punc" && (tk.value === ")" || tk.value === "]" || tk.value === "}")) {
      if (depth === 0 && tk.value === ")") {
        if (j > argStart) args.push({ start: argStart, end: j });
        break;
      }
      depth--;
    } else if (tk.type === "tpl_expr_start") depth++;
    else if (tk.type === "tpl_expr_end") depth--;
    else if (tk.type === "punc" && tk.value === "," && depth === 0) {
      args.push({ start: argStart, end: j });
      argStart = j + 1;
    }
  }
  return { args, closeIndex: j };
}

function findI18nCalls(tokens) {
  const calls = [];
  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i];
    if (t.type !== "ident" || !["L", "plural", "LNodes"].includes(t.value)) continue;
    if (i > 0 && tokens[i - 1].type === "ident" && tokens[i - 1].value === "function") continue;
    if (i > 0 && tokens[i - 1].type === "punc" && tokens[i - 1].value === ".") {
      if (i < 2 || tokens[i - 2].type !== "ident" || tokens[i - 2].value !== "AN") continue;
    }
    if (i + 1 >= tokens.length || tokens[i + 1].type !== "punc" || tokens[i + 1].value !== "(") continue;
    const { args, closeIndex } = parseCallArgs(tokens, i + 1);
    calls.push({ name: t.value, line: t.line, start: i, end: closeIndex, args });
  }
  return calls;
}

// Extract receiver expression tokens immediately before `.dataset.<prop>` (e.g. `scoringLink`, `el.firstChild`).
function extractDatasetTarget(tokens, datasetIdx) {
  if (datasetIdx < 2) return null;
  const dot = tokens[datasetIdx - 1];
  if (dot.type !== "punc" || (dot.value !== "." && dot.value !== "?.")) return null;
  const parts = [];
  let j = datasetIdx - 2;
  let bracketDepth = 0;
  while (j >= 0) {
    const tk = tokens[j];
    if (tk.type === "punc" && (tk.value === "]" || tk.value === ")")) {
      bracketDepth++;
      parts.push(tk.value);
      j--;
      continue;
    }
    if (tk.type === "punc" && (tk.value === "[" || tk.value === "(")) {
      if (bracketDepth === 0) break;
      bracketDepth--;
      parts.push(tk.value);
      j--;
      continue;
    }
    if (bracketDepth > 0) {
      parts.push(tk.value);
      j--;
      continue;
    }
    if (tk.type === "ident" && !["return", "const", "let", "var", "else", "case", "throw", "yield", "await"].includes(tk.value)) {
      parts.push(tk.value);
      j--;
      continue;
    }
    if (tk.type === "punc" && (tk.value === "." || tk.value === "?.")) {
      parts.push(".");
      j--;
      continue;
    }
    break;
  }
  if (!parts.length) return null;
  return parts.reverse().join("");
}

// Collect string tokens that belong to verified bilingual pairs:
// - ["zh", "en", ...] tuples where the next element is a non-empty, non-CJK English string
// - { zh: "...", en: "..." } / { labelZh: "...", labelEn: "..." } / { *_zh: "...", *_en: "..." }
// - <el>.dataset.zh = ... when the same <el>.dataset.en = <non-empty> exists in the file
function collectBilingualPairTokens(fileName, tokens) {
  const pairedZh = new Set();
  const pairedEn = new Set();

  // 1. Array tuples: ["中文", "English", ...]
  for (let i = 0; i + 3 < tokens.length; i++) {
    if (tokens[i].type === "punc" && tokens[i].value === "[" &&
        tokens[i + 1].type === "string" && CJK_RE.test(tokens[i + 1].value) &&
        tokens[i + 2].type === "punc" && tokens[i + 2].value === "," &&
        tokens[i + 3].type === "string" && tokens[i + 3].value.trim().length > 0 && !CJK_RE.test(tokens[i + 3].value)) {
      // Only these modules consume translation tuples. An arbitrary [label, id] is not a translation.
      const roleMatch = tokens[i + 1].value === "组长" && tokens[i + 3].value === "Lead" &&
        tokens.slice(Math.max(0, i - 24), i).some(t => ["stripRolePrefix", "stripRoleEnds"].includes(t.value));
      if (!roleMatch && !["common.js", "memory-dream.js", "score-logic.js", "seat-picks-logic.js"].includes(fileName)) continue;
      pairedZh.add(i + 1);
      pairedEn.add(i + 3);
    }
  }

  // 2. Object literals with zh/en, labelZh/labelEn, *_zh/*_en keys
  for (let i = 0; i < tokens.length; i++) {
    if (tokens[i].type !== "punc" || tokens[i].value !== "{") continue;
    const props = new Map();
    let depth = 0;
    for (let j = i + 1; j < tokens.length; j++) {
      const tk = tokens[j];
      if (tk.type === "punc" && (tk.value === "{" || tk.value === "[" || tk.value === "(")) depth++;
      else if (tk.type === "punc" && (tk.value === "}" || tk.value === "]" || tk.value === ")")) {
        if (depth === 0 && tk.value === "}") break;
        depth--;
      } else if (depth === 0 && tk.type === "ident" &&
                 tokens[j + 1]?.type === "punc" && tokens[j + 1].value === ":" &&
                 tokens[j + 2]?.type === "string") {
        props.set(tk.value, j + 2);
      }
    }
    for (const [key, zhIdx] of props.entries()) {
      let enKey = null;
      if (key === "zh") enKey = "en";
      else if (key === "labelZh") enKey = "labelEn";
      else if (key.endsWith("_zh")) enKey = `${key.slice(0, -3)}_en`;
      if (enKey && props.has(enKey)) {
        const enIdx = props.get(enKey);
        if (tokens[enIdx].value.trim().length > 0 && !CJK_RE.test(tokens[enIdx].value)) {
          pairedZh.add(zhIdx);
          pairedEn.add(enIdx);
        }
      }
    }
  }

  // 3. <el>.dataset.zh = ... paired with <el>.dataset.en = <non-empty> on the same element
  const datasetEnTargets = new Set();
  for (let i = 0; i + 4 < tokens.length; i++) {
    if (tokens[i].type === "ident" && tokens[i].value === "dataset" &&
        tokens[i + 1]?.value === "." && tokens[i + 2]?.value === "en" &&
        tokens[i + 3]?.value === "=") {
      const target = extractDatasetTarget(tokens, i);
      const rhsStrings = [];
      for (let j = i + 4; j < tokens.length && tokens[j].value !== ";"; j++) {
        if (STRING_TOKEN_TYPES.has(tokens[j].type)) rhsStrings.push(j);
      }
      if (target && rhsStrings.length > 0 && rhsStrings.every(idx => tokens[idx].value.trim().length > 0)) {
        datasetEnTargets.add(target);
        for (const idx of rhsStrings) pairedEn.add(idx);
      }
    }
  }
  for (let i = 0; i + 4 < tokens.length; i++) {
    if (tokens[i].type === "ident" && tokens[i].value === "dataset" &&
        tokens[i + 1]?.value === "." && tokens[i + 2]?.value === "zh" &&
        tokens[i + 3]?.value === "=") {
      const target = extractDatasetTarget(tokens, i);
      if (!target || !datasetEnTargets.has(target)) continue;
      for (let j = i + 4; j < tokens.length && tokens[j].value !== ";"; j++) {
        if (STRING_TOKEN_TYPES.has(tokens[j].type)) pairedZh.add(j);
      }
    }
  }

  return { pairedZh, pairedEn };
}

function extractVarsFromExpr(exprTokens) {
  const vars = new Set();
  for (let i = 0; i < exprTokens.length; i++) {
    const t = exprTokens[i];
    if (t.type !== "ident" || JS_KEYWORDS.has(t.value)) continue;
    if (i > 0 && exprTokens[i - 1].type === "punc" && (exprTokens[i - 1].value === "." || exprTokens[i - 1].value === "?.")) continue;
    if (i + 1 < exprTokens.length && exprTokens[i + 1].type === "punc" && exprTokens[i + 1].value === "=>") continue;
    if (i > 0 && exprTokens[i - 1].value === "(" && exprTokens[i + 1]?.value === ")" && exprTokens[i + 2]?.value === "=>") continue;
    if (i + 1 < exprTokens.length && exprTokens[i + 1].type === "punc" && exprTokens[i + 1].value === "(") continue;
    let pathExpr = t.value;
    let j = i + 1;
    while (j < exprTokens.length) {
      if (exprTokens[j].type === "punc" && (exprTokens[j].value === "." || exprTokens[j].value === "?.") &&
          exprTokens[j + 1]?.type === "ident") {
        if (exprTokens[j + 2]?.type === "punc" && exprTokens[j + 2].value === "(") break;
        pathExpr += `.${exprTokens[j + 1].value}`;
        j += 2;
        continue;
      }
      break;
    }
    vars.add(pathExpr);
    i = j - 1;
  }
  return [...vars].sort();
}

function extractBraces(tokens, range) {
  const found = new Set();
  for (let k = range.start; k < range.end; k++) {
    if (!STRING_TOKEN_TYPES.has(tokens[k].type)) continue;
    for (const m of tokens[k].value.match(/\{[A-Za-z0-9_]+\}/g) || []) found.add(m);
  }
  return [...found].sort();
}

function extractTemplateVars(tokens, range) {
  const all = [];
  for (let k = range.start; k < range.end; k++) {
    if (tokens[k].type !== "tpl_expr_start") continue;
    let d = 1;
    let m = k + 1;
    const sub = [];
    while (m < range.end && d > 0) {
      if (tokens[m].type === "tpl_expr_start") d++;
      else if (tokens[m].type === "tpl_expr_end") {
        d--;
        if (d === 0) break;
      }
      sub.push(tokens[m]);
      m++;
    }
    all.push(...extractVarsFromExpr(sub));
    k = m;
  }
  return [...new Set(all)].sort();
}

function isSimpleTemplateRange(tokens, range) {
  if (range.start >= range.end) return false;
  const first = tokens[range.start];
  if (first.type === "tpl_no_sub") return range.end === range.start + 1;
  if (first.type !== "tpl_head") return false;
  return tokens[range.end - 1]?.type === "tpl_tail";
}

function isSimpleStringOrTemplate(tokens, range) {
  if (range.start >= range.end) return false;
  if (tokens[range.start].type === "string" && range.end === range.start + 1) return true;
  return isSimpleTemplateRange(tokens, range);
}

function isEmptyStringOrTemplate(tokens, range) {
  if (range.end !== range.start + 1) return false;
  const tk = tokens[range.start];
  return (tk.type === "string" || tk.type === "tpl_no_sub") && tk.value.trim() === "";
}

function isNonEmptyStringOrTemplate(tokens, range) {
  return isSimpleStringOrTemplate(tokens, range) && !isEmptyStringOrTemplate(tokens, range);
}

function checkJsSource(fileName, src) {
  const tokens = tokenizeJs(src);
  const calls = findI18nCalls(tokens);
  const { pairedZh, pairedEn } = collectBilingualPairTokens(fileName, tokens);
  const errors = [];

  // Track which token indices belong to zh args of L/LNodes/plural, and which belong to en args.
  // Because nested calls exist (e.g. L(`${L("甲", "A")}`, ...)), we record each token's innermost call role.
  const innermostRole = new Map(); // tokenIndex -> "zh" | "en"
  const sortedCalls = [...calls].sort((a, b) => (b.end - b.start) - (a.end - a.start)); // outer first, inner overwrites
  for (const c of sortedCalls) {
    // L(...pair) reads the bilingual tuples checked above. Do not exempt literals in the spread.
    if (c.name === "L" && c.args.length === 1 && tokens[c.args[0].start].value === "...") continue;
    if (c.args.length !== (c.name === "plural" ? 4 : 2)) {
      errors.push(`${fileName}:${c.line} [${c.name}] Incomplete translation`);
      continue;
    }
    const zhIdx = c.name === "plural" ? 1 : 0;
    const enIndices = c.name === "plural" ? [2, 3] : [1];
    if (c.args[zhIdx]) {
      for (let k = c.args[zhIdx].start; k < c.args[zhIdx].end; k++) innermostRole.set(k, "zh");
    }
    for (const ei of enIndices) {
      if (!c.args[ei]) continue;
      for (let k = c.args[ei].start; k < c.args[ei].end; k++) innermostRole.set(k, "en");
    }
  }

  // 1. Check English strings in i18n calls and bilingual pairs for CJK, full-width punctuation, agent(s), Boss.
  const checkEnText = (line, val, origin) => {
    if (CJK_RE.test(val) && !EN_CJK_EXCEPTIONS.has(`${fileName}|${val}`)) {
      errors.push(`${fileName}:${line} [${origin}] English text contains CJK: ${JSON.stringify(val.slice(0, 80))}`);
    }
    if (FULLWIDTH_PUNC_RE.test(val)) {
      errors.push(`${fileName}:${line} [${origin}] English text contains full-width Chinese punctuation: ${JSON.stringify(val.slice(0, 80))}`);
    }
    if (FORBIDDEN_EN_AGENT_S_RE.test(val)) {
      errors.push(`${fileName}:${line} [${origin}] Forbidden "agent(s)" in English copy (use AN.plural): ${JSON.stringify(val.slice(0, 80))}`);
    }
    if (/\bStaff\b/.test(val)) errors.push(`${fileName}:${line} Use Worker for 员工`);
    if (FORBIDDEN_EN_BOSS_RE.test(val)) {
      errors.push(`${fileName}:${line} [${origin}] Forbidden "Boss" in formal English UI copy (use Supervisor): ${JSON.stringify(val.slice(0, 80))}`);
    }
  };

  for (let i = 0; i < tokens.length; i++) {
    const tk = tokens[i];
    if (!STRING_TOKEN_TYPES.has(tk.type)) continue;
    const role = innermostRole.get(i);
    if (role === "zh" && /这个\s*agent\b/i.test(tk.value)) {
      errors.push(`${fileName}:${tk.line} Use 工作区 for the workspace`);
    }
    if (!role && !pairedEn.has(i) && (FORBIDDEN_EN_AGENT_S_RE.test(tk.value) || FORBIDDEN_EN_BOSS_RE.test(tk.value))) {
      errors.push(`${fileName}:${tk.line} Forbidden terminology in UI copy`);
    }
    if (role === "en") {
      checkEnText(tk.line, tk.value, "i18n en");
    } else if (pairedEn.has(i)) {
      checkEnText(tk.line, tk.value, "pair en");
    } else if (role !== "zh" && !pairedZh.has(i) && CJK_RE.test(tk.value)) {
      if (!BARE_CJK_EXCEPTIONS.has(`${fileName}|${tk.value}`)) {
        errors.push(`${fileName}:${tk.line} [bare CJK] Untranslated Chinese string: ${JSON.stringify(tk.value.slice(0, 80))}`);
      }
    }
  }

  // 2. Check L(zh, en) and plural(n, zh, enOne, enOther) empty translations, placeholder & template interpolation parity.
  for (const c of calls) {
    if ((c.name === "L" || c.name === "LNodes") && c.args.length >= 2) {
      const zhArg = c.args[0];
      const enArg = c.args[1];
      if (isNonEmptyStringOrTemplate(tokens, zhArg) && isEmptyStringOrTemplate(tokens, enArg)) {
        errors.push(`${fileName}:${c.line} [${c.name} empty] Empty English translation`);
      }
      if (c.name === "L" && isSimpleStringOrTemplate(tokens, zhArg) && isSimpleStringOrTemplate(tokens, enArg)) {
        const zhBraces = extractBraces(tokens, zhArg);
        const enBraces = extractBraces(tokens, enArg);
        if (zhBraces.join(",") !== enBraces.join(",")) {
          errors.push(`${fileName}:${c.line} [L braces] Placeholder mismatch zh=[${zhBraces}] en=[${enBraces}]`);
        }
        const zhHasSub = tokens[zhArg.start].type === "tpl_head";
        const enHasSub = tokens[enArg.start].type === "tpl_head";
        if (zhHasSub !== enHasSub) {
          errors.push(`${fileName}:${c.line} [L interp] One-sided template interpolation (zh=${zhHasSub}, en=${enHasSub})`);
        } else if (zhHasSub && enHasSub) {
          const zhVars = extractTemplateVars(tokens, zhArg);
          const enVars = extractTemplateVars(tokens, enArg);
          const key = `${fileName}|${zhVars.join(",")}|${enVars.join(",")}`;
          if (zhVars.join(",") !== enVars.join(",") && !PLACEHOLDER_VAR_EXCEPTIONS.has(key)) {
            errors.push(`${fileName}:${c.line} [L vars] Interpolation variable mismatch zh=[${zhVars}] en=[${enVars}]`);
          }
        }
      }
    } else if (c.name === "plural" && c.args.length >= 4) {
      const zhArg = c.args[1];
      const zhBraces = extractBraces(tokens, zhArg);
      const zhNonEmpty = isNonEmptyStringOrTemplate(tokens, zhArg);
      for (const ei of [2, 3]) {
        if (zhNonEmpty && isEmptyStringOrTemplate(tokens, c.args[ei])) {
          errors.push(`${fileName}:${c.line} [plural empty] Empty English translation at arg[${ei}]`);
        }
        const enBraces = extractBraces(tokens, c.args[ei]);
        if (zhBraces.join(",") !== enBraces.join(",")) {
          errors.push(`${fileName}:${c.line} [plural braces] Placeholder mismatch zh=[${zhBraces}] en[${ei}]=[${enBraces}]`);
        }
      }
      if (isSimpleStringOrTemplate(tokens, zhArg)) {
        const zhHasSub = tokens[zhArg.start].type === "tpl_head";
        const zhVars = zhHasSub ? extractTemplateVars(tokens, zhArg) : [];
        const zhVarSet = new Set(zhVars);
        for (const ei of [2, 3]) {
          const enArg = c.args[ei];
          if (!isSimpleStringOrTemplate(tokens, enArg)) continue;
          const enHasSub = tokens[enArg.start].type === "tpl_head";
          if (!zhHasSub && enHasSub) {
            errors.push(`${fileName}:${c.line} [plural interp] One-sided template interpolation at arg[${ei}]`);
          } else if (zhHasSub && !enHasSub) {
            // Singular (arg 2) may idiomatically omit the count interpolation (e.g. "1 file"); plural (arg 3) must keep it.
            if (ei === 3) {
              errors.push(`${fileName}:${c.line} [plural interp] Missing template interpolation in plural form`);
            }
          } else if (zhHasSub && enHasSub) {
            const enVars = extractTemplateVars(tokens, enArg);
            const key = `${fileName}|${zhVars.join(",")}|${enVars.join(",")}`;
            if (ei === 2) {
              // Singular may omit count variable (subset of zhVars), but must not introduce mismatched variables.
              const unexpected = enVars.filter((v) => !zhVarSet.has(v));
              if (unexpected.length && !PLACEHOLDER_VAR_EXCEPTIONS.has(key)) {
                errors.push(`${fileName}:${c.line} [plural vars] Singular interpolation variable mismatch zh=[${zhVars}] enOne=[${enVars}]`);
              }
            } else if (zhVars.join(",") !== enVars.join(",") && !PLACEHOLDER_VAR_EXCEPTIONS.has(key)) {
              errors.push(`${fileName}:${c.line} [plural vars] Plural interpolation variable mismatch zh=[${zhVars}] enOther=[${enVars}]`);
            }
          }
        }
      }
    }
  }

  // 3. Forbid locale-less toLocaleString / toLocaleDateString / toLocaleTimeString / Intl.DateTimeFormat / Intl.NumberFormat.
  const LOCALE_METHODS = new Set(["toLocaleString", "toLocaleDateString", "toLocaleTimeString"]);
  const INTL_CTORS = new Set(["DateTimeFormat", "NumberFormat"]);
  const isMemberOp = (tk) => tk?.type === "punc" && (tk.value === "." || tk.value === "?.");
  for (let i = 0; i < tokens.length; i++) {
    const tk = tokens[i];
    const isLocaleMethod = tk.type === "ident" && LOCALE_METHODS.has(tk.value) && isMemberOp(tokens[i - 1]);
    const isIntlCtor = tk.type === "ident" && INTL_CTORS.has(tk.value) &&
      isMemberOp(tokens[i - 1]) && tokens[i - 2]?.type === "ident" && tokens[i - 2].value === "Intl";
    if (!isLocaleMethod && !isIntlCtor) continue;
    let openIdx = -1;
    if (tokens[i + 1]?.type === "punc" && tokens[i + 1].value === "(") openIdx = i + 1;
    else if (tokens[i + 1]?.type === "punc" && tokens[i + 1].value === "?." &&
             tokens[i + 2]?.type === "punc" && tokens[i + 2].value === "(") openIdx = i + 2;
    if (openIdx === -1) continue;
    const { args } = parseCallArgs(tokens, openIdx);
    const first = args[0];
    const firstTok = first ? tokens[first.start] : null;
    const missingLocale = !first || !firstTok ||
      (firstTok.type === "ident" && (firstTok.value === "undefined" || firstTok.value === "null")) ||
      (firstTok.type === "punc" && (firstTok.value === "{" || (firstTok.value === "[" && tokens[first.start + 1]?.value === "]")));
    if (missingLocale) {
      errors.push(`${fileName}:${tk.line} [locale] ${isIntlCtor ? `Intl.${tk.value}` : tk.value} called without explicit locale`);
    }
  }

  return errors;
}

function checkHtmlSource(fileName, src) {
  const errors = [];
  let cleaned = src.replace(/<!--[\s\S]*?-->/g, (m) => m.replace(/[^\n]/g, " "));
  cleaned = cleaned.replace(/<(script|style)\b[^>]*>[\s\S]*?<\/\1>/gi, (m) => m.replace(/[^\n]/g, " "));

  const stack = [];
  const VOID = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"]);
  const tokenRe = /<\/?([A-Za-z][A-Za-z0-9-]*)((?:[^>"']|"[^"]*"|'[^']*')*?)\s*(\/?)>|([^<]+)/g;
  const lineAt = (pos) => cleaned.slice(0, pos).split("\n").length;

  let m;
  while ((m = tokenRe.exec(cleaned)) !== null) {
    if (m[4] !== undefined) {
      const text = m[4];
      const ln = lineAt(m.index);
      if (CJK_RE.test(text)) {
        const parent = stack[stack.length - 1];
        if (!parent || !parent.attrs.has("data-en") || parent.attrs.get("data-en").trim() === "") {
          errors.push(`${fileName}:${ln} [html text] Bare Chinese text outside [data-en]: ${JSON.stringify(text.trim().slice(0, 80))}`);
        }
      }
      if (FORBIDDEN_EN_BOSS_RE.test(text)) {
        errors.push(`${fileName}:${ln} [html text] Forbidden "Boss" in HTML text: ${JSON.stringify(text.trim().slice(0, 80))}`);
      }
      if (FORBIDDEN_EN_AGENT_S_RE.test(text)) {
        errors.push(`${fileName}:${ln} [html text] Forbidden "agent(s)" in HTML text: ${JSON.stringify(text.trim().slice(0, 80))}`);
      }
      continue;
    }
    const isClose = m[0].startsWith("</");
    const tag = m[1].toLowerCase();
    if (isClose) {
      while (stack.length && stack[stack.length - 1].tag !== tag) stack.pop();
      if (stack.length) stack.pop();
      continue;
    }
    const attrStr = m[2] || "";
    const selfClose = m[3] === "/" || VOID.has(tag);
    const attrs = new Map();
    const attrRe = /([A-Za-z0-9_:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
    let am;
    while ((am = attrRe.exec(attrStr)) !== null) {
      attrs.set(am[1].toLowerCase(), am[2] ?? am[3] ?? am[4] ?? "");
    }
    const ln = lineAt(m.index);
    for (const [attr, enAttr] of [
      ["title", "data-en-title"],
      ["aria-label", "data-en-label"],
      ["placeholder", "data-en-placeholder"],
      ["alt", "data-en-alt"],
      ["value", "data-en-value"],
    ]) {
      if (attrs.has(attr) && CJK_RE.test(attrs.get(attr)) && (!attrs.has(enAttr) || attrs.get(enAttr).trim() === "")) {
        errors.push(`${fileName}:${ln} [html attr] <${tag} ${attr}> has Chinese without ${enAttr}`);
      }
    }
    for (const enAttr of ["data-en", "data-en-title", "data-en-label", "data-en-placeholder", "data-en-alt", "data-en-value"]) {
      if (!attrs.has(enAttr)) continue;
      const val = attrs.get(enAttr);
      if (val.trim() === "") {
        errors.push(`${fileName}:${ln} [html en] ${enAttr} must not be empty`);
        continue;
      }
      if (CJK_RE.test(val) || FULLWIDTH_PUNC_RE.test(val)) {
        errors.push(`${fileName}:${ln} [html en] ${enAttr} contains CJK or full-width Chinese punctuation: ${JSON.stringify(val.slice(0, 80))}`);
      }
      if (FORBIDDEN_EN_AGENT_S_RE.test(val)) {
        errors.push(`${fileName}:${ln} [html en] ${enAttr} contains forbidden "agent(s)": ${JSON.stringify(val.slice(0, 80))}`);
      }
      if (/\bStaff\b/.test(val)) {
        errors.push(`${fileName}:${ln} [html en] ${enAttr} contains forbidden "Staff" (use Worker): ${JSON.stringify(val.slice(0, 80))}`);
      }
      if (FORBIDDEN_EN_BOSS_RE.test(val)) {
        errors.push(`${fileName}:${ln} [html en] ${enAttr} contains forbidden "Boss": ${JSON.stringify(val.slice(0, 80))}`);
      }
    }
    if (!selfClose) stack.push({ tag, attrs });
  }
  return errors;
}

test("all apps/tray/ui/*.js (except mock.js) pass static i18n copy gate", () => {
  const jsFiles = readdirSync(UI_DIR)
    .filter((f) => f.endsWith(".js") && f !== "mock.js")
    .sort();
  assert.ok(jsFiles.length >= 60, `Expected at least 60 UI JS files, found ${jsFiles.length}`);
  const allErrors = [];
  for (const f of jsFiles) {
    allErrors.push(...checkJsSource(f, readNormalized(path.join(UI_DIR, f))));
  }
  assert.deepEqual(allErrors, [], allErrors.join("\n"));
});

test("all apps/tray/ui/*.html pass static i18n copy gate", () => {
  const htmlFiles = readdirSync(UI_DIR)
    .filter((f) => f.endsWith(".html"))
    .sort();
  assert.ok(htmlFiles.length >= 5, `Expected at least 5 UI HTML files, found ${htmlFiles.length}`);
  const allErrors = [];
  for (const f of htmlFiles) {
    allErrors.push(...checkHtmlSource(f, readNormalized(path.join(UI_DIR, f))));
  }
  assert.deepEqual(allErrors, [], allErrors.join("\n"));
});

test("static i18n gate catches multi-line, nested, placeholder, terminology, and locale-less violations", () => {
  const sampleJs = [
    // Multi-line L with CJK and full-width punctuation in English arg
    "const a = L(\n  '保存',\n  'Save，中文'\n);",
    // Nested L inside template literal with Boss and agent(s)
    "const b = L(`通知 ${L('主管', 'Boss')}`, `Notify ${L('主管', '1 agent(s)')}`);",
    // Bare Chinese outside L
    "const c = '裸中文提示';",
    // Mismatched interpolation vars and curly-brace placeholders
    "const d = L(`共 ${count} 条`, `Total ${other} items`);",
    "const e = L('共 {count} 条', 'Total {total} items');",
    // Multi-line locale-less formatting calls
    "const f = dt.toLocaleString(\n);",
    "const g = dt.toLocaleDateString(\n  undefined,\n  { month: 'short' }\n);",
    "const h = dt.toLocaleTimeString(\n  { hour: '2-digit' }\n);",
    "const i = new Intl.DateTimeFormat(\n  { year: 'numeric' }\n);",
  ].join("\n");
  const jsErrors = checkJsSource("synthetic.js", sampleJs);
  assert.ok(jsErrors.some((e) => e.includes("English text contains CJK")), `missing CJK check: ${jsErrors}`);
  assert.ok(jsErrors.some((e) => e.includes("full-width Chinese punctuation")), `missing full-width check: ${jsErrors}`);
  assert.ok(jsErrors.some((e) => e.includes('Forbidden "Boss"')), `missing Boss check: ${jsErrors}`);
  assert.ok(jsErrors.some((e) => e.includes('Forbidden "agent(s)"')), `missing agent(s) check: ${jsErrors}`);
  assert.ok(jsErrors.some((e) => e.includes("[bare CJK]")), `missing bare CJK check: ${jsErrors}`);
  assert.ok(jsErrors.some((e) => e.includes("[L vars]")), `missing template var parity check: ${jsErrors}`);
  assert.ok(jsErrors.some((e) => e.includes("[L braces]")), `missing brace placeholder parity check: ${jsErrors}`);
  assert.equal(jsErrors.filter((e) => e.includes("[locale]")).length, 4, `expected 4 locale errors, got: ${jsErrors}`);

  for (const bad of [
    'L("漏翻")',
    'L("保存失败", "")',
    '["按钮", "id"]',
    'L("员工", "Staff")',
    'L("这个 agent", "This workspace")',
    'date.toLocaleString([])',
    'd?.toLocaleString()',
    'd?.toLocaleDateString(undefined)',
    'd.toLocaleTimeString?.()',
    'new Intl.NumberFormat()',
    'Intl?.NumberFormat({ notation: "compact" })',
    'L(`完成 ${s.done}`, `Done ${s.total}`)',
    'plural(n, `${n} 个文件`, `${m} file`, `${n} files`)',
    'plural(n, `${n} 个文件`, "1 file", `${m} files`)',
    'a.dataset.en = "OK"; b.dataset.zh = "不同元素裸中文";',
    'a.dataset.en = ""; a.dataset.zh = "空英文配对";',
    '"Boss"',
  ]) {
    assert.ok(checkJsSource("synthetic.js", bad).length > 0, `expected failure for: ${bad}`);
  }

  // Reasonable singular omission in plural() and same-element dataset.zh/en pairing must pass.
  for (const ok of [
    'plural(n, `${n} 个文件`, "1 file", `${n} files`)',
    'plural(n, `${name} 有 ${n} 项`, `${name} has 1 item`, `${name} has ${n} items`)',
    'el.dataset.zh = "打分"; el.dataset.en = "Scoring";',
    'new Intl.NumberFormat("en-US", { notation: "compact" })',
  ]) {
    assert.deepEqual(checkJsSource("synthetic.js", ok), [], `unexpected failure for: ${ok}`);
  }

  const sampleHtml = [
    "<div><span>未翻译正文</span></div>",
    '<button title="提示" data-en="Boss agent(s)，中文">按钮</button>',
    '<span data-en="">空翻译</span>',
    '<img alt="中文图片说明">',
    '<input type="button" value="提交">',
    "<p>Ask the Boss</p>",
    '<span data-en="Staff list">员工列表</span>',
  ].join("\n");
  const htmlErrors = checkHtmlSource("synthetic.html", sampleHtml);
  assert.ok(htmlErrors.some((e) => e.includes("[html text]")), `missing html text check: ${htmlErrors}`);
  assert.ok(htmlErrors.some((e) => e.includes("[html attr]") && e.includes("title")), `missing html title check: ${htmlErrors}`);
  assert.ok(htmlErrors.some((e) => e.includes("[html attr]") && e.includes("alt")), `missing html alt check: ${htmlErrors}`);
  assert.ok(htmlErrors.some((e) => e.includes("[html attr]") && e.includes("value")), `missing html value check: ${htmlErrors}`);
  assert.ok(htmlErrors.some((e) => e.includes("must not be empty")), `missing empty data-en check: ${htmlErrors}`);
  assert.ok(htmlErrors.some((e) => e.includes('Forbidden "Boss" in HTML text')), `missing html text Boss check: ${htmlErrors}`);
  assert.ok(htmlErrors.some((e) => e.includes('forbidden "Staff"')), `missing html Staff check: ${htmlErrors}`);
  assert.ok(htmlErrors.some((e) => e.includes('forbidden "Boss"')), `missing html Boss check: ${htmlErrors}`);
  assert.ok(htmlErrors.some((e) => e.includes('forbidden "agent(s)"')), `missing html agent(s) check: ${htmlErrors}`);
  assert.ok(htmlErrors.some((e) => e.includes("CJK or full-width")), `missing html en CJK check: ${htmlErrors}`);
});
