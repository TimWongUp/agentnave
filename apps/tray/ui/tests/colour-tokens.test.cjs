"use strict";
// One palette for every tray page (docs/context/ui-typography.md): greys come in a few tiers without a hue, a state has one
// colour, and all of it is defined in theme.css. Anything else is written down here with its reason, or fails.
const assert = require("node:assert/strict"), fs = require("node:fs"), path = require("node:path"), test = require("node:test");
const UI = path.join(__dirname, "..");
const read = (name) => fs.readFileSync(path.join(UI, name), "utf8").replace(/\r\n/g, "\n");
const bare = (css) => css.replace(/\/\*[\s\S]*?\*\//g, (all) => all.replace(/[^\n]/g, " "));

const FILLS = ["bg", "fill", "fill-strong"], LINES = ["line", "line-strong"], TEXTS = ["ink", "muted", "faint"];
const TIERS = [...FILLS, ...LINES, ...TEXTS];
const STATES = ["run", "ask", "ask-text", "bad"];
// The other tokens with a colour in them. The chat's grounds are tiers by another name, since they swap with the appearance.
const OTHERS = ["on-bright", "show", "task", "boss-crown", "im-boss", ...Array.from({ length: 8 }, (_, i) => `m${i}`)];
const POINTS = ["im-bg", "im-member", "im-raised", "im-inner"];
const ANSI = ["black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"].flatMap((name) => [`term-${name}`, `term-bright-${name}`]);

// Colours written outside theme.css: "file" -> literal -> why it is no token.
const SHORE = "the sand, water and piles tide's desks and tables are made of", BRASS = "clockwork's brass", TIDE = "tide's water, shore and moon", BRAND = "a brand's own tile";
const CHARACTERS = Object.fromEntries(["#ffd0bb", "#ded7ff", "#c9e0ff", "#ecd2fb", "#bdd2fb", "#bfeed8", "#dfe3ee", "#ffbfd0", "#dacdfb", "#bfe9fd", "#fde09a", "#ffc8cd"].map((one) => [one, "a character's colour, for the disc behind it"]));
const LITERALS = {
  "chat.css": { "#fff": "the white a brand's logo is drawn on" },
  "hosts.css": { "#fff": "the white a brand's logo is drawn on" },
  "panel.css": { "#fff": "the white a brand's logo is drawn on", ...CHARACTERS },
  "manage.css": { "#111": BRAND, "#d97757": BRAND },
  "settings.css": { "#fff": "the white a brand's logo is drawn on" },
  "usage.css": { "#fff": "the white a brand's logo is drawn on" },
  "score.css": { "#000": "what a video leaves free of its frame" },
  "office-look.css": {
    "#bda277": BRASS, "#94794a": BRASS,
    "#8ba3ae": TIDE, "#dfe7ea": TIDE, "#0b1215": TIDE, "#b9cdd6": TIDE, "#8fb0bd": TIDE, "#a9c4ce": TIDE, "#738c97": TIDE, "#fffef8": TIDE, "#7d98a4": TIDE, "#3f5b67": TIDE, "#e8f0f3": TIDE, "#a9bfc8": TIDE,
    "#1f5c74": SHORE, "#f4f8f5": SHORE, "#3b8aa6": SHORE, "#cdbd9a": SHORE, "#7d6e54": SHORE, "#a8977a": SHORE, "#2f6277": SHORE, "#14262d": SHORE, "#7fb8cb": SHORE, "#a8d4e2": SHORE, "#0f3543": SHORE, "#ffffff": SHORE, "#66b2ca": SHORE, "#f3e5c5": SHORE, "#a88f60": SHORE, "#d6c197": SHORE, "#6fb0c4": SHORE, "#42697a": SHORE, "#4b8296": SHORE,
  },
  "laptop.js": { "#2a2b30": "the drawn laptop" },
  "chat-office.js": CHARACTERS,
  "avatars/avatars.js": { "#111": BRAND, "hsl(210 18% 38%)": "the tile of a brand without a logo" },
};
// Greys that have to be mixed: "file::selector" -> why.
const MIXES = {
  "panel.css::body.glass": "the system's own glass is under it",
  "chat.css::.tp-im .msg.boss > :is(.bub, .more)": "a tint of the green bubble, no grey",
  "hosts.css::.spin": "the track of a spinner in any text's colour",
  "onboarding.css::.ob-spin": "the track of a spinner in any text's colour",
};
// The one place where a tier is another: what lies on the chat's ground or in a bubble is one step off that.
const RESCOPED = new Set(["chat.css::.tp-im.tp-chat .tl", "chat.css::.tp-im :is(.msg, .note.said) > .bub", "chat.css::.tp-im .msg.boss > :is(.bub, .more)"]);

const files = (dir, ext) => fs.readdirSync(path.join(UI, dir)).filter((name) => name.endsWith(ext)).map((name) => path.posix.join(dir, name));
const CSS = files(".", ".css").filter((name) => name !== "theme.css");
const JS = [...files(".", ".js").filter((name) => !["mock.js", "preview.js"].includes(name)), ...files("avatars", ".js")]; // those two never ship
const HEX = "#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})(?![\\w-])", CALL = "(?<![\\w-])(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\\((?:[^()]|\\((?:[^()]|\\([^()]*\\))*\\))*\\)";
const NAMES = "aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue blueviolet brown burlywood cadetblue chartreuse chocolate coral cornflowerblue cornsilk crimson cyan darkblue darkcyan darkgoldenrod darkgray darkgreen darkgrey darkkhaki darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon darkseagreen darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue dimgray dimgrey dodgerblue firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite gold goldenrod gray green greenyellow grey honeydew hotpink indianred indigo ivory khaki lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon lightseagreen lightskyblue lightslategray lightslategrey lightsteelblue lightyellow lime limegreen linen magenta maroon mediumaquamarine mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue mediumspringgreen mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin navajowhite navy oldlace olive olivedrab orange orangered orchid palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru pink plum powderblue purple rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown seagreen seashell sienna silver skyblue slateblue slategray slategrey snow springgreen steelblue tan teal thistle tomato turquoise violet wheat white whitesmoke yellow yellowgreen";
const COLOUR = new RegExp(`${HEX}|${CALL}|(?<![\\w-])(?:${NAMES.replaceAll(" ", "|")})(?![\\w-])`, "gi");
const rules = (css) => [...bare(css).matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [selector.trim(), body]);
const split = (text) => { const out = [""]; let deep = 0; for (const c of text) { if (c === "(") deep++; if (c === ")") deep--; if (c === "," && !deep) out.push(""); else out[out.length - 1] += c; } return out.map((one) => one.trim()); };
const declarations = (body) => body.split(/;(?![^()]*\))/).map((one) => /^\s*([\w-]+)\s*:\s*([\s\S]*?)\s*$/.exec(one)).filter(Boolean).map(([, name, value]) => [name, value]);

const theme = bare(read("theme.css"));
const block = (start) => { const from = theme.indexOf(start); assert.ok(from >= 0, start); return Object.fromEntries(declarations(theme.slice(theme.indexOf("{", from) + 1, theme.indexOf("}", from))).filter(([name]) => name.startsWith("--")).map(([name, value]) => [name.slice(2), value])); };
const PALETTES = [":root", ':root[data-theme="light"]', ':root[data-theme="system"]'], [DARK, LIGHT, SYSTEM] = PALETTES.map((one) => block(`${one} {`));
const rgb = (hex) => { assert.match(hex, /^#[0-9a-f]{6}$/, "a tier is opaque, or it is another grey on every ground"); return [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)); };
const lum = (hex) => rgb(hex).map((c) => c / 255).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)).reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
const contrast = (a, b) => { const [low, high] = [lum(a), lum(b)].sort((x, y) => x - y); return (high + 0.05) / (low + 0.05); };

test("greys are three fills, two lines and three texts without a hue, each apart from the next", () => {
  for (const [name, t] of [["dark", DARK], ["light", LIGHT]]) {
    for (const tier of TIERS) assert.equal(new Set(rgb(t[tier])).size, 1, `${name} --${tier} has a hue`);
    for (const group of [FILLS, LINES]) for (let i = 1; i < group.length; i++) assert.ok(contrast(t[group[i - 1]], t[group[i]]) >= 1.15, `${name}: --${group[i - 1]} and --${group[i]} look the same`);
    for (let i = 1; i < TEXTS.length; i++) assert.ok(contrast(t[TEXTS[i - 1]], t[TEXTS[i]]) >= 1.5, `${name}: --${TEXTS[i - 1]} and --${TEXTS[i]} look the same`);
  }
});

test("theme.css has no colour beyond the tiers, the states and what is listed", () => {
  const known = new Set([...TIERS, ...STATES, ...OTHERS, ...POINTS, ...ANSI]);
  for (const [name, t] of [["dark", DARK], ["light", LIGHT]]) for (const [token, value] of Object.entries(t)) {
    if (/^(#|rgb|hsl|color-mix|var\()/.test(value)) assert.ok(known.has(token), `${name} --${token} is a new colour: use a tier, or list it with its reason`);
    if (POINTS.includes(token)) assert.match(value, /^var\(--(bg|fill|fill-strong)\)$/, `${name} --${token}`);
  }
  assert.deepEqual(SYSTEM, LIGHT, "the system's light is the same light");
  const all = rules(read("theme.css"));
  for (const one of PALETTES) assert.equal(all.filter(([selector]) => selector === one).length, 1, `${one} is written once, or the second one is not looked at`);
  for (const [selector, body] of all) if (!PALETTES.includes(selector)) for (const [name, value] of declarations(body)) {
    assert.doesNotMatch(value, COLOUR, `${selector} ${name}`);
    assert.ok(!known.has(name.slice(2)), `${selector} gives ${name} another value`);
  }
});

test("text and signs can be read on the grounds they stand on", () => {
  const wash = (state, ground) => `#${[1, 3, 5].map((i) => Math.round(parseInt(state.slice(i, i + 2), 16) * 0.14 + parseInt(ground.slice(i, i + 2), 16) * 0.86).toString(16).padStart(2, "0")).join("")}`;
  for (const [name, t] of [["dark", DARK], ["light", LIGHT]]) {
    // Any of them may be written on a chosen row, and a state's word on its own wash.
    for (const ground of FILLS) for (const token of ["ink", "muted", "run", "ask-text", "bad", "show", "task"]) assert.ok(contrast(t[token], t[ground]) >= 4.5, `${name} --${token} on --${ground}`);
    for (const [token, tint] of [["run", "run"], ["ask-text", "ask"], ["bad", "bad"], ["show", "show"], ["task", "task"]]) assert.ok(contrast(t[token], wash(t[tint], t.bg)) >= 4.5, `${name} --${token} on its wash`);
    for (const [token, grounds] of [["ask", FILLS], ["faint", ["bg", "fill"]]]) for (const ground of grounds) assert.ok(contrast(t[token], t[ground]) >= 3, `${name} --${token} on --${ground}`);
  }
});

test("the names at a meeting can be read on its table, in either theme", () => {
  const css = rules(read("office-look.css")), own = (selector) => Object.fromEntries(css.filter(([one]) => one === selector).flatMap(([, body]) => declarations(body)));
  const root = ":root:root", light = ':root[data-theme="light"]', tide = `${root}[data-office-theme="tide"]`;
  assert.equal(own(":is(.l-desk, .bench) .board").fill, "var(--board)");
  assert.equal(own(".stage .seat .card text").fill, "var(--on-board)");
  for (const [name, palette, blocks] of [["clockwork, dark", DARK, [root]], ["clockwork, light", LIGHT, [root, light]], ["tide, dark", DARK, [root, tide]], ["tide, light", LIGHT, [root, light, tide, `${tide}[data-theme="light"]`]]]) {
    const all = Object.assign({}, ...blocks.map(own));
    const hex = (value) => {
      const [, token] = /^var\((--[\w-]+)\)$/.exec(value) || [];
      if (token) return hex(all[token] ?? palette[token.slice(2)]);
      const [, a, share, b] = /^color-mix\(in srgb, (.+) (\d+)%, (.+)\)$/.exec(value) || [];
      return a ? `#${[1, 3, 5].map((i) => Math.round((parseInt(hex(a).slice(i, i + 2), 16) * share + parseInt(hex(b).slice(i, i + 2), 16) * (100 - share)) / 100).toString(16).padStart(2, "0")).join("")}` : value;
    };
    assert.ok(contrast(hex("var(--on-board)"), hex("var(--board)")) >= 4.5, `${name}: ${hex("var(--on-board)")} on ${hex("var(--board)")}`);
  }
});

test("what a theme calls its materials is no other rule's variable", () => {
  const named = new Set(rules(read("office-look.css")).filter(([selector]) => selector.startsWith(":root") && !/\s/.test(selector)).flatMap(([, body]) => declarations(body)).map(([name]) => name).filter((name) => name.startsWith("--")));
  assert.ok(named.has("--board") && named.has("--sand"));
  for (const file of CSS) if (file !== "office-look.css") for (const [selector, body] of rules(read(file))) for (const [name, value] of declarations(body)) {
    assert.ok(!named.has(name), `${file}: ${selector} sets ${name} as well`);
    for (const [, used] of value.matchAll(/var\((--[\w-]+),/g)) assert.ok(!named.has(used), `${file}: ${selector} has something else for ${used}`);
  }
});

test("no other file writes a colour of its own, but for the ones listed with their reason", () => {
  const seen = {}, found = (file, literal) => { (seen[file] ??= new Set()).add(literal.toLowerCase()); };
  for (const file of CSS) for (const [selector, body] of rules(read(file))) for (const [name, value] of declarations(body)) {
    if (/^(-webkit-)?mask/.test(name) || name === "--fan" || /url\(/.test(value)) continue; // a mask's black is no colour, nor is a drawing used as one
    const dark = (name === "box-shadow" || /::backdrop$/.test(selector)) && /^#000[0-9a-f]$|^#0{6}[0-9a-f]{2}$|^rgb\(0 0 0 \/ [^)]*\)$/i; // shadows and what dims the page
    for (const [literal] of value.matchAll(COLOUR)) if (!(dark && dark.test(literal))) found(file, literal);
  }
  const inScript = new RegExp(`(?<![\\w&/])${HEX}|(?<![\\w-])(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\\(\\s*(?:from\\b|calc\\(|[a-z-]*\\s*[\\d.])(?:[^()]|\\((?:[^()]|\\([^()]*\\))*\\))*\\)`, "gi");
  const script = (file, text) => { for (const line of text.split("\n")) if (!/^\s*(\/\/|\*)/.test(line)) for (const [literal] of line.matchAll(inScript)) found(file, literal); };
  for (const file of JS) script(file, read(file));
  for (const file of files(".", ".html").filter((name) => name !== "preview.html")) for (const [, attribute, block] of read(file).matchAll(/\sstyle=("[^"]*"|'[^']*')|<style[^>]*>([\s\S]*?)<\/style>/g)) for (const [literal] of (attribute ?? block).matchAll(COLOUR)) found(file, literal);
  for (const [file, literals] of Object.entries(seen)) for (const literal of literals) assert.ok(LITERALS[file]?.[literal], `${file}: ${literal} is no token of theme.css`);
  for (const [file, literals] of Object.entries(LITERALS)) for (const literal of Object.keys(literals)) assert.ok(seen[file]?.has(literal), `${file}: ${literal} is listed and no longer there`);
});

test("no grey is mixed out of the others, and no tier means something else in a corner of the App", () => {
  const COLOURS = new Set([...TIERS, ...STATES, ...OTHERS, ...POINTS, ...ANSI]);
  const plain = new RegExp(`^(var\\(--(?:${[...TIERS, ...POINTS, "im-ink", "on-bright"].join("|")})\\)|currentColor|transparent)( [\\d.]+%)?$`, "i"), used = new Set();
  for (const file of CSS) for (const [selector, body] of rules(read(file))) {
    const at = `${file}::${selector}`;
    for (const [mix] of body.matchAll(/color-mix\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)/g)) {
      const [, ...parts] = split(mix.slice("color-mix(".length, -1));
      if (parts.every((one) => plain.test(one))) { used.add(at); assert.ok(MIXES[at], `${at}: ${mix} is one more grey: use a tier`); }
    }
    if (!RESCOPED.has(at)) for (const [name] of declarations(body)) assert.ok(!name.startsWith("--") || !COLOURS.has(name.slice(2)) || name === "--show", `${at} gives ${name} another value`);
  }
  assert.deepEqual([...used].sort(), Object.keys(MIXES).sort(), "every exception is still needed");
});

test("a state's sign has one colour on the canvas, beside a name and in a message", () => {
  const css = CSS.map((file) => bare(read(file))).join("\n");
  for (const [tone, token] of [["run", "run"], ["ask", "ask"], ["bad", "bad"]]) {
    assert.ok(css.includes(`.sign[data-tone="${tone}"] { --tone: var(--${token}); }`), `the sign: ${tone}`);
    assert.ok(css.includes(`.stage [data-tone="${tone}"] { --state: var(--${token}); }`), `the canvas: ${tone}`);
    assert.ok(css.includes(`.strand.${tone} { --part: var(--${token}); }`), `a line: ${tone}`);
  }
  assert.doesNotMatch(css, /:root\[data-theme="light"\][^{]*\[data-tone=/, "no page has a light of its own for a state");
});
