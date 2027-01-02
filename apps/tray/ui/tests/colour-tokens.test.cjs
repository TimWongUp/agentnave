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
const SHORE = "the sand, water and piles tide's desks and tables are made of", STEEL = "the steel and nickel silver clockwork is made of", GILT = "clockwork's gilt: a wheel, a setting, a pillar, an hour, and the thin line of a specialist", BLUED = "clockwork's blued steel: hands and springs", STONE = "a jewel a pivot of clockwork's turns in", LEATHER = "the leather of the supervisor's chair and pad", GLASS = "the glass over the balance on the supervisor's desk", TEA = "what is in the cup there", SHEEN = "the light on clockwork's metal, and the shadow under it", TIDE = "tide's water, shore and moon", BRAND = "a brand's own tile";
const SEA = "the sea in tide, one and the same wherever it has come to: its depth, its edge, its foam, and its colour in words", EBB = "what it leaves or lays bare there: slack water, sand, a reef, and a question and a failure in the colours of those", AFLOAT = "what floats there: a buoy, a bottle with a letter, a shell, a piece of a wreck, and the glass float under a table", ISLAND = "the supervisor's island in tide, and the moon over it", SUITE = "the sea glass, limestone, stoneware and shell the supervisor sits at in tide";
const SLATE = "fan's greys a little to the blue, and its furniture, warm in the light", LAMP = "the light of the lamp on the supervisor's desk in fan", PALE = "the thin line of a specialist in fan";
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
    "#3d3e41": STEEL, "#86878a": STEEL, "#2b2c2f": STEEL, "#4b4d51": STEEL, "#333538": STEEL, "#08080a": STEEL, "#85888d": STEEL, "#d3d6da": STEEL, "#404246": STEEL, "#17181a": STEEL, "#3a3c40": STEEL, "#2e3033": STEEL, "#0b0b0c": STEEL, "#6c6f74": STEEL, "#66696e": STEEL, "#3f4145": STEEL, "#2a2b2e": STEEL, "#c3c5c9": STEEL, "#7d828a": STEEL, "#c9cdd3": STEEL, "#44484e": STEEL, "#1b1d20": STEEL, "#e6e6e6": STEEL, "#040405": STEEL, "#1d1f23": STEEL, "#6b7077": STEEL, "#b3b9c1": STEEL, "#eef1f4": STEEL, "#44484f": STEEL, "#5d6269": STEEL, "#0c0d0f": STEEL, "#55585e": STEEL, "#7a7f87": STEEL, "#cfd3d8": STEEL, "#dfe3e8": STEEL, "#7b818a": STEEL, "#8b9098": STEEL, "#4b4e54": STEEL, "#555960": STEEL, "#43464c": STEEL, "#9aa0a8": STEEL, "#5d6168": STEEL, "#7b8088": STEEL, "#44474d": STEEL, "#c3c8ce": STEEL, "#f6f8fa": STEEL, "#25272b": STEEL, "#2c2e32": STEEL, "#6a6e75": STEEL, "#aab0b8": STEEL, "#858b93": STEEL, "#dfdfdf": STEEL, "#8c8c8c": STEEL, "#cbc5b9": STEEL, "#fbf9f5": STEEL, "#dcd7cc": STEEL, "#4a453c": STEEL, "#c9c4b9": STEEL, "#8d8678": STEEL, "#9f988a": STEEL, "#ebe8e1": STEEL, "#f3f1ec": STEEL, "#f6f4f0": STEEL, "#e6e3dc": STEEL, "#cbc6bb": STEEL, "#4b4740": STEEL, "#b0b3b8": STEEL, "#7e8288": STEEL, "#4d5156": STEEL, "#35332f": STEEL, "#77736b": STEEL, "#d9dce0": STEEL, "#7e838a": STEEL, "#a9adb3": STEEL, "#2b2a27": STEEL, "#ebe7df": STEEL, "#a39c8d": STEEL, "#a4a9b0": STEEL, "#b3b6ba": STEEL, "#55524c": STEEL, "#bebdb9": STEEL, "#fbf9f4": STEEL, "#e4e0d6": STEEL, "#cfc9bc": STEEL, "#ddd8cc": STEEL, "#f6f3ec": STEEL, "#bdb6a7": STEEL, "#b9b2a3": STEEL, "#8f8778": STEEL, "#6d675b": STEEL, "#a59d8c": STEEL, "#c9ccd0": STEEL, "#a9adb2": STEEL,
    "#b5965a": GILT, "#f0deb0": GILT, "#6c5630": GILT, "#c39a55": GILT, "#ffe9b8": GILT, "#6b4c1e": GILT, "#c9b184": GILT, "#b8924a": GILT, "#f5e3b3": GILT, "#7b5c26": GILT, "#d3a654": GILT, "#fff0c6": GILT, "#8a6326": GILT, "#ecd9ae": GILT, "#d8b566": GILT,
    "#7c93c4": BLUED, "#d5e0fa": BLUED, "#7fa6ff": BLUED, "#2f5fc4": BLUED, "#a9c6ff": BLUED, "#0a0d14": BLUED, "#dfe6f3": BLUED, "#86aaf7": BLUED, "#1f3f94": BLUED, "#6f95e6": BLUED,
    "#aebbd0": STONE, "#c81e4e": STONE, "#ffb3c6": STONE, "#6d0c27": STONE, "#c9d5e6": STONE, "#c4174a": STONE, "#ffc4d3": STONE, "#7c0d2f": STONE,
    "#34486f": LEATHER, "#22304f": LEATHER, "#151e34": LEATHER, "#47639b": LEATHER, "#2f4674": LEATHER, "#20325a": LEATHER,
    "#bda277": GILT, "#94794a": GILT,
    "#dfe9f5": GLASS, "#6f87a5": GLASS,
    "#4a2c1b": TEA,
    "#00000066": SHEEN, "#000000b3": SHEEN, "#fff": SHEEN, "#000": SHEEN,
    "#8ba3ae": TIDE, "#b9cdd6": TIDE, "#738c97": TIDE, "#3f5b67": TIDE,
    "#1f5c74": SHORE, "#f4f8f5": SHORE, "#3b8aa6": SHORE, "#cdbd9a": SHORE, "#7d6e54": SHORE, "#a8977a": SHORE, "#2f6277": SHORE, "#14262d": SHORE, "#7fb8cb": SHORE, "#a8d4e2": SHORE, "#0f3543": SHORE, "#ffffff": SHORE, "#66b2ca": SHORE, "#f3e5c5": SHORE, "#a88f60": SHORE, "#d6c197": SHORE, "#6fb0c4": SHORE, "#42697a": SHORE, "#4b8296": SHORE,
    "#0d566f": SEA, "#1f87a6": SEA, "#57c3d8": SEA, "#17566b": SEA, "#86dcf0": SEA, "#d9f6ff": SEA, "#6fcbe2": SEA, "#1b4450": SEA, "#126a98": SEA, "#2b9cc2": SEA, "#9fe0e4": SEA, "#a5d6e4": SEA, "#0c628f": SEA, "#0b5c8a": SEA, "#b9cfd3": SEA,
    "#1c5263": EBB, "#5f9fb0": EBB, "#64a5b6": EBB, "#c99a5b": EBB, "#3a352b": EBB, "#85775a": EBB, "#a8987a": EBB, "#7d7460": EBB, "#7c4e46": EBB, "#c98a7e": EBB, "#6d413a": EBB, "#ffe3dc": EBB, "#cfe6ea": EBB, "#7fb0bd": EBB, "#b07a35": EBB, "#efe3c8": EBB, "#b8a070": EBB, "#a88c58": EBB, "#9f9171": EBB, "#e3b9ae": EBB, "#a5564a": EBB, "#d9b17a": EBB, "#d4968a": EBB, "#85561a": EBB, "#9a4b40": EBB,
    "#7a5a2c": AFLOAT, "#f8e6c4": AFLOAT, "#e3b876": AFLOAT, "#35210a": AFLOAT, "#b9e6d8": AFLOAT, "#0a2a33": AFLOAT, "#f4e6bf": AFLOAT, "#f3dccb": AFLOAT, "#7a5148": AFLOAT, "#a87f63": AFLOAT, "#2c1812": AFLOAT, "#2f5a66": AFLOAT, "#1b343d": AFLOAT, "#3f8191": AFLOAT, "#d8f2f6": AFLOAT, "#ecc98f": AFLOAT, "#a8722c": AFLOAT, "#553609": AFLOAT, "#f0cd92": AFLOAT, "#d9f2e6": AFLOAT, "#1d5a62": AFLOAT, "#fbeec6": AFLOAT, "#fff3e8": AFLOAT, "#a06a58": AFLOAT, "#a67655": AFLOAT, "#4f2a1b": AFLOAT, "#f4fbfb": AFLOAT, "#d5ebed": AFLOAT, "#93c6cf": AFLOAT,
    "#0f4257": ISLAND, "#08263b": ISLAND, "#041320": ISLAND, "#1f7f93": ISLAND, "#23211d": ISLAND, "#2b4a52": ISLAND, "#1f88a3": ISLAND, "#a4dcf3": ISLAND, "#effbff": ISLAND, "#020a10": ISLAND, "#7fe0f2": ISLAND, "#8d8674": ISLAND, "#06090b": ISLAND, "#d6f1fa": ISLAND, "#4d7f93": ISLAND, "#1f4152": ISLAND, "#fffdf4": ISLAND, "#f3ecd9": ISLAND, "#b9ad94": ISLAND, "#1b2a36": ISLAND, "#fff3cf": ISLAND, "#4cc3cf": ISLAND, "#1b8fb4": ISLAND, "#d5f1dc": ISLAND, "#fbf4e6": ISLAND, "#a5824e": ISLAND, "#6fd6dc": ISLAND, "#0a5570": ISLAND, "#a98b58": ISLAND, "#dfe8ea": ISLAND, "#bfe6ee": ISLAND, "#3f86a3": ISLAND, "#fbf3e2": ISLAND, "#d3bd95": ISLAND, "#7fa3b8": ISLAND, "#001824": ISLAND, "#00141f": ISLAND,
    "#7fc0d8": SUITE, "#47889f": SUITE, "#2a5f77": SUITE, "#2f8fb4": SUITE, "#14506c": SUITE, "#d6f4ff": SUITE, "#0c2b3b": SUITE, "#a3a7a9": SUITE, "#767b80": SUITE, "#444a51": SUITE, "#1f252b": SUITE, "#33393f": SUITE, "#c3cbd0": SUITE, "#cfd0cc": SUITE, "#2c7ea3": SUITE, "#d9cda9": SUITE, "#a5825a": SUITE, "#10151a": SUITE, "#c9f1ff": SUITE, "#e9e1d8": SUITE, "#b9bcc6": SUITE, "#a793a2": SUITE, "#6f8790": SUITE, "#39434b": SUITE, "#232d38": SUITE, "#e9fdff": SUITE, "#2d7f9c": SUITE, "#f3fcfd": SUITE, "#c3e8ef": SUITE, "#8fcfde": SUITE, "#58b5cf": SUITE, "#1f86a8": SUITE, "#2f7b94": SUITE, "#fffdf7": SUITE, "#ece4d3": SUITE, "#bfb299": SUITE, "#94866b": SUITE, "#c3b595": SUITE, "#fbf7ee": SUITE, "#3d9cc0": SUITE, "#f3e3b8": SUITE, "#b98f5f": SUITE, "#8b6a36": SUITE, "#fffaf1": SUITE, "#f6e3da": SUITE, "#e3d3de": SUITE, "#b9d3d6": SUITE, "#a48f86": SUITE, "#8d6f74": SUITE, "#3f9ab5": SUITE, "#0a1a20": SUITE,
    "#bfa477": PALE, "#222429": SLATE, "#b8bcc4": SLATE, "#2c2f36": SLATE, "#3f434c": SLATE, "#585d68": SLATE, "#454952": SLATE, "#17191d": SLATE, "#21242a": SLATE, "#2f333c": SLATE, "#4e535e": SLATE, "#2f3238": SLATE, "#22252a": SLATE, "#535863": SLATE, "#16181c": SLATE, "#202328": SLATE, "#181a1e": SLATE, "#4a4e57": SLATE, "#30333a": SLATE, "#8b8f99": SLATE, "#3a3e46": SLATE, "#2b2e35": SLATE, "#1f2228": SLATE, "#525761": SLATE, "#cfd3da": SLATE, "#7a808c": SLATE, "#474c56": SLATE, "#9aa0ad": SLATE, "#f5d89a": LAMP, "#434752": SLATE, "#eaedf0": SLATE, "#191919": SLATE, "#2b2e34": SLATE, "#e4e7ec": SLATE, "#cfd4dc": SLATE, "#9aa1ad": SLATE, "#b4bac4": SLATE, "#f7f8fa": SLATE, "#edf0f4": SLATE, "#dce0e6": SLATE, "#c5cbd4": SLATE, "#eeeae1": SLATE, "#ded9ce": SLATE, "#aba598": SLATE, "#e3e6eb": SLATE, "#d4d8e0": SLATE, "#b4b9c2": SLATE, "#ced2d9": SLATE, "#7e8490": SLATE, "#e8eaee": SLATE, "#d9dde4": SLATE, "#c7ccd6": SLATE, "#b5bac4": SLATE, "#a6acb8": SLATE, "#dcd8ce": SLATE, "#f3ce7e": LAMP, "#f4f5f7": SLATE, "#d4d8df": SLATE, "#4a2e1d": TEA,
  },
  "laptop.js": { "#2a2b30": "the drawn laptop" },
  "chat-office.js": CHARACTERS,
  "avatars/avatars.js": { "#111": BRAND, "hsl(210 18% 38%)": "the tile of a brand without a logo" },
};
// Greys that have to be mixed: "file::selector" -> why.
const MIXES = {
  "panel.css::body.glass": "the system's own glass is under it",
  "chat.css::.tp-im .msg.boss > :is(.bub, .more)": "a tint of the green bubble, no grey",
  'office-look.css:::root:root[data-office-theme="fan"] .stage > .floor .worker .finished-face .head': "the edge of a face, over any character's colour",
  "hosts.css::.spin": "the track of a spinner in any text's colour",
  "onboarding.css::.ob-spin": "the track of a spinner in any text's colour",
};
// The one place where a tier is another: what lies on the chat's ground or in a bubble is one step off that. And the one where a state has
// another colour: on the canvas in tide it is the water itself that tells it, so its words have the colour of that (ADR-0173).
const CANVAS = ':root:root[data-office-theme="tide"] .stage > .floor[data-layout="orbit"]', THEIRS = `${CANVAS} :is(.desk, .room, .pod, .strand)`, BY_DAY = THEIRS.replace('"tide"]', '"tide"][data-theme="light"]');
const RESCOPED = new Set([...[CANVAS, THEIRS, BY_DAY].map((one) => `office-look.css::${one}`), "chat.css::.tp-im.tp-chat .tl", "chat.css::.tp-im :is(.msg, .note.said) > .bub", "chat.css::.tp-im .msg.boss > :is(.bub, .more)"]);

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

test("the names at a meeting can be read on its table, in every theme", () => {
  const css = rules(read("office-look.css")), own = (selector) => Object.fromEntries(css.filter(([one]) => one === selector).flatMap(([, body]) => declarations(body)));
  const root = ":root:root", light = ':root[data-theme="light"]', tide = `${root}[data-office-theme="tide"]`, fan = `${root}[data-office-theme="fan"]`;
  assert.equal(own(":is(.l-desk, .bench) .board").fill, "var(--board)");
  assert.equal(own(".stage .seat .card text").fill, "var(--on-board)");
  for (const [name, palette, blocks] of [["clockwork, dark", DARK, [root]], ["clockwork, light", LIGHT, [root, light]], ["tide, dark", DARK, [root, tide]], ["tide, light", LIGHT, [root, light, tide, `${tide}[data-theme="light"]`]], ["fan, dark", DARK, [root, fan]], ["fan, light", LIGHT, [root, light, fan, `${fan}[data-theme="light"]`]]]) {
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

test("on tide's canvas a state has the colours of the water, in which it can be read as well, and nowhere else", () => {
  const css = rules(read("office-look.css")), own = (selector) => Object.fromEntries(css.filter(([one]) => one === selector).flatMap(([, body]) => declarations(body)));
  const tide = ':root:root[data-office-theme="tide"]', dark = { ...own(tide), ...own(THEIRS) }, light = { ...dark, ...own(`${tide}[data-theme="light"]`), ...own(BY_DAY) };
  assert.deepEqual([own(CANVAS), Object.keys(own(THEIRS)), Object.keys(own(BY_DAY))], [{ "--run": "var(--sw-ink)" }, ["--ask", "--ask-text", "--bad"], ["--ask", "--ask-text", "--bad"]]);
  for (const [name, t, { bg }] of [["dark", dark, DARK], ["light", light, LIGHT]]) {
    for (const token of ["--sw-ink", "--ask-text", "--bad"]) assert.ok(contrast(t[token], bg) >= 4.5, `${name} ${token} ${contrast(t[token], bg)}`);
    assert.ok(contrast(t["--ask"], bg) >= 3, `${name} --ask ${contrast(t["--ask"], bg)}`);
    for (const ground of ["buoy", "rock"]) assert.ok(contrast(t[`--on-${ground}`], t[`--${ground}`]) >= 4.5, `${name}: a mark on --${ground} ${contrast(t[`--on-${ground}`], t[`--${ground}`])}`);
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
