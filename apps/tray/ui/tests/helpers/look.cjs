// The office's look for a page made of plain stand-ins: it draws nothing. A page with the real DOM loads office-look.js.
module.exports = () => ({ theme: () => "clockwork", sign: (node) => node, wear() {}, strip() {}, desk() {}, table() {}, flow() {} });
