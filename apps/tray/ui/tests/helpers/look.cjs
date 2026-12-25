// The office's look for a page made of plain stand-ins: it draws nothing. A page with the real DOM loads office-look.js.
module.exports = () => ({ theme: () => "clockwork", level: () => 0, glyph: () => null, sign: (node) => node, wear() {}, strip() {}, flow() {} });
