"use strict";
{
  // Settings -> 编排与工位 and 评审 save every change by themselves. Each file (or half of one) has one section,
  // the only path on these pages that writes it. One runner takes the sections in order, one request at
  // a time; an edit made while it runs gets another pass, whose drafts already hold what came before.
  //
  // A section is { name, label, due, draft, save, revert, typed? }: `due` says something complete is
  // waiting, `draft` lists the references that change with an edit, `save` answers what the server
  // said, `revert` shows what is saved again. A refused save (400) keeps what was `typed` and tells why
  // beside it until the next edit; any other failure goes back to what is saved, keeping what was
  // never sent, unless a later edit came in, which the next pass takes along.

  const S = AN.settings ||= {};
  const { L, showNotice } = S;
  // The decision model before the table that may pick by it, the table before the rules that name its seats.
  const ORDER = ["review-switches", "review", "model", "seats", "orchestration", "t3", "skills"];
  const sections = new Map();
  const refused = new Map(); // section name -> { draft, message }
  let running = null;
  let again = false;
  let runs = 0;

  const same = (a, b) => a.length === b.length && a.every((one, index) => one === b[index]);
  const waiting = (section) => section.due() && !same(section.draft(), refused.get(section.name)?.draft || []);
  const pending = () => ORDER.map((name) => sections.get(name)).filter((section) => section && waiting(section));

  // Rules files the server could not write: the choice itself is saved.
  const unwritten = (failures) => (failures?.length ? [L(
    `已保存，但 ${failures.map((f) => `${f.path}（${f.error}）`).join("、")} 未能写入`,
    `Saved, but failed to write ${failures.map((f) => `${f.path} (${f.error})`).join(", ")}`)] : []);

  // Answers what went wrong, one line each; `putBack` is set when the page has to be drawn again.
  async function saveSection(section, outcome) {
    const before = section.draft();
    try {
      const data = await section.save();
      refused.delete(section.name);
      S.takeRules?.(data);
      if (data?.messages?.length) outcome.putBack = true;
      return [...unwritten(data?.failures), ...(data?.messages || [])];
    } catch (error) {
      const invalid = error.status === 400;
      if (invalid) refused.set(section.name, { draft: before, message: error.message });
      if (same(section.draft(), before) && !(invalid && section.typed)) section.revert(invalid ? error.message : null);
      outcome.putBack = true;
      return [L(`${section.label}：${error.message}`, `${section.label}: ${error.message}`)];
    }
  }

  // Answers whether everything was saved.
  async function run() {
    const outcome = { putBack: false };
    const problems = new Map(); // section name -> what its last save ran into
    do {
      again = false;
      for (const section of pending()) {
        // An edit made while an earlier section was saved may have left this one incomplete.
        if (waiting(section)) problems.set(section.name, await saveSection(section, outcome));
      }
    } while (again);
    const lines = [...problems.values()].flat();
    showNotice(lines.length ? lines.join(L("；", "; ")) : L("设置已保存", "Settings saved"), lines.length > 0);
    // What was saved is already on the page; only a value put back needs drawing again.
    if (outcome.putBack) S.redrawOrchestration?.();
    else S.renderRules?.();
    return !lines.length;
  }

  // Reads a file while no save is under way, once more if one began meanwhile: an answer from around
  // a save may show the file as it was before, and an edit back to that would pass for no edit.
  async function readSettled(read) {
    for (;;) {
      if (running) await running;
      const at = runs;
      const answer = await read();
      if (at === runs) return answer;
    }
  }

  function autoSave() {
    if (running) {
      again = true;
      return running;
    }
    if (!pending().length) return Promise.resolve();
    runs++;
    running = run().finally(() => {
      running = null;
      S.updateControls();
    });
    return running;
  }

  Object.assign(S, {
    autoSave,
    addSaveSection: (section) => { sections.set(section.name, section); },
    savingNow: () => running,
    readSettled,
    // Why the draft shown was refused; a later edit makes it a new one.
    refusedSave: (name) => {
      const last = refused.get(name);
      return last && same(sections.get(name).draft(), last.draft) ? last.message : null;
    },
  });
}
