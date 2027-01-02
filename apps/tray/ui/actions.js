"use strict";
// Managing history from the office: right-click a workspace or a meeting room to rename or delete
// it, or a workspace to hand it to another boss; ⌘/Ctrl-click and Shift-click pick several workspaces to delete together; "清理" deletes the
// workspaces that have been quiet for a chosen number of days. Deleting takes the same locks as the
// servers, so conversations in use, running or awaiting review are kept and reported.
// Loaded before chat.js, which calls it; it reaches chat.js's globals (state, go, refresh,
// renderList, openScope) only from event handlers, once both scripts have run.
const Actions = {};
{
  const { h, $, L, plural, load, chatName, urgent } = AN;
  const picked = new Set(); // workspace ids picked for a batch action
  let anchor = null; // the last workspace clicked, where a Shift range starts
  const DAYS = [7, 30, 90, 180];

  const menu = h("div.ctx", { role: "menu", hidden: true });
  const dialog = h("dialog.act");
  const toast = h("div.toast", { role: "status", hidden: true });
  document.body.append(menu, dialog, toast);

  // ---- context menu -----------------------------------------------------------------------
  function closeMenu() {
    if (!menu.hidden) menu.hidden = true; // every scroll in the page calls this
  }
  function openMenu(e, items) {
    e.preventDefault();
    e.stopPropagation();
    if (typeof ChatSidebar !== "undefined") {
      ChatSidebar?.closePopover?.();
    }
    menu.replaceChildren(
      ...items.map((item) => {
        const b = h(`button.ctx-item${item.danger ? ".danger" : ""}`, { type: "button", role: "menuitem" }, item.label);
        b.addEventListener("click", () => {
          closeMenu();
          item.run();
        });
        return b;
      }),
    );
    menu.hidden = false;
    // Measure offsetWidth/offsetHeight so any active transition transform never skews clamping.
    const width = menu.offsetWidth || menu.getBoundingClientRect().width;
    const height = menu.offsetHeight || menu.getBoundingClientRect().height;
    const flipX = e.clientX + width + 6 > innerWidth;
    const flipY = e.clientY + height + 6 > innerHeight;
    menu.setAttribute("data-origin", `${flipY ? "b" : "t"}${flipX ? "r" : "l"}`);
    menu.style.left = `${Math.max(6, Math.min(e.clientX, innerWidth - width - 6))}px`;
    menu.style.top = `${Math.max(6, Math.min(e.clientY, innerHeight - height - 6))}px`;
    menu.querySelector("button")?.focus({ preventScroll: true });
  }
  document.addEventListener("pointerdown", (e) => { if (!menu.hidden && !menu.contains(e.target)) closeMenu(); }, true);
  document.addEventListener("scroll", closeMenu, true);
  window.addEventListener("blur", closeMenu);
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!menu.hidden) closeMenu();
    else if (picked.size && !dialog.open) clearPicks();
  });
  menu.addEventListener("keydown", (e) => {
    const buttons = [...menu.querySelectorAll("button")];
    const i = buttons.indexOf(document.activeElement);
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (!step) return;
    e.preventDefault();
    buttons[(i + step + buttons.length) % buttons.length].focus();
  });

  // ---- picking several workspaces ----------------------------------------------------------
  function clearPicks() {
    picked.clear();
    renderList();
  }
  // A click with ⌘/Ctrl toggles one workspace, with Shift picks the range from the last click;
  // returns false for a plain click, which opens the workspace and drops the picks.
  function pick(id, e) {
    if (!(e.metaKey || e.ctrlKey || e.shiftKey)) {
      anchor = id;
      if (picked.size) clearPicks();
      return false;
    }
    // The open workspace counts as picked when a selection starts, as in Finder.
    if (!picked.size && state.selected && state.selected !== id) picked.add(state.selected);
    if (e.metaKey || e.ctrlKey) {
      if (picked.has(id)) picked.delete(id); else picked.add(id);
      anchor = id;
    } else {
      const from = state.order.indexOf(anchor ?? state.selected);
      const to = state.order.indexOf(id);
      if (from < 0) picked.add(id);
      else for (const g of state.order.slice(Math.min(from, to), Math.max(from, to) + 1)) {
        picked.add(g);
      }
    }
    renderList();
    return true;
  }

  // ---- reading what can be deleted --------------------------------------------------------
  async function manageState() {
    const data = await load("/manage/state");
    if (data.error) throw new Error(data.error);
    return { items: data.items || [], workspaces: data.workspaces || [] };
  }
  async function conversations() {
    return (await manageState()).items;
  }
  const groupName = (id) => {
    const g = state.groupsData.find((x) => x.group === id);
    return g ? chatName(g) : id;
  };

  // ---- dialogs ----------------------------------------------------------------------------
  // One modal at a time: a title, a body, and buttons; resolves with the button's value.
  // A button's `check` runs before it closes the dialog (its `busy` label shows meanwhile, and every
  // button waits); `input.validate` judges the text as it is typed and holds the checked buttons back;
  // `disabledWhen` holds a button back while it returns true, re-judged when `bindRefresh`'s function runs.
  // With a `danger` button and no explicit `focus`, the first button without a value (Cancel) takes
  // the focus, so Enter never confirms a deletion.
  function ask({ title, body = [], buttons, input, bindRefresh }) {
    return new Promise((resolve) => {
      const field = input && h("input.act-input", { type: "text", value: input.value, placeholder: input.placeholder || null, "aria-label": input.label, spellcheck: "false", autocorrect: "off", autocapitalize: "off", autocomplete: "off" });
      const error = h("p.act-error", { role: "alert", hidden: true });
      let focusButton = null;
      let busy = false;
      let invalid = false;
      const entries = buttons.map((b) => {
        const button = h(`button${b.danger ? ".danger" : ""}${b.primary ? ".primary" : ""}`, { type: "button" }, b.label);
        if (b.focus) focusButton = button;
        return { b, button };
      });
      const sync = () => {
        for (const { b, button } of entries) button.disabled = busy || (invalid && Boolean(b.check)) || Boolean(b.disabledWhen?.());
      };
      bindRefresh?.(sync);
      const showError = (message) => {
        error.textContent = message;
        error.hidden = !message;
      };
      for (const entry of entries) {
        const { b, button } = entry;
        button.addEventListener("click", async () => {
          if (!b.value) return finish(null);
          if (!b.check) return finish(b.value);
          if (busy) return;
          busy = true;
          if (b.busy) button.textContent = b.busy;
          sync();
          let message;
          try {
            message = await b.check(field?.value ?? "");
          } finally {
            busy = false;
            button.textContent = b.label;
            sync();
          }
          if (message) return showError(message);
          finish(b.value);
        });
      }
      const row = h("div.act-buttons", {}, entries.map((entry) => entry.button));
      dialog.replaceChildren(h("h2.act-title", {}, title), ...body, field || "", error, row);
      // The answer is given once the dialog has closed, so the next question can use the same dialog.
      const finish = (value) => {
        const answer = value === null ? null : { value, text: field?.value };
        if (globalThis.ANMotion?.dialogClose) globalThis.ANMotion.dialogClose(dialog, () => resolve(answer));
        else { dialog.close(); resolve(answer); }
      };
      dialog.oncancel = (e) => { e.preventDefault(); if (!busy) finish(null); };
      if (field) {
        field.addEventListener("input", () => {
          const message = input.validate?.(field.value) || "";
          invalid = Boolean(message);
          showError(message);
          sync();
        });
        field.addEventListener("keydown", (e) => {
          if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) row.querySelector(".primary")?.click();
        });
      }
      sync();
      dialog.showModal();
      globalThis.ANMotion?.dialogEnter?.(dialog);
      const cancel = buttons.some((b) => b.danger) ? entries.find((entry) => !entry.b.value)?.button : null;
      (field || focusButton || cancel || row.querySelector(".primary") || row.querySelector("button")).focus();
      if (field) field.select();
    });
  }
  let toastTimer = null;
  function say(text, bad = false) {
    toast.textContent = text;
    toast.classList.toggle("bad", bad);
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.hidden = true; }, bad ? 8000 : 4000);
  }

  // ---- rename -----------------------------------------------------------------------------
  // The titles' width rule of the servers (48 columns, CJK and fullwidth characters count two); the
  // wide ranges here are the common ones, and the server's answer still has the last word.
  const WIDE = /[\u1100-\u115F\u2E80-\uA4CF\uAC00-\uD7A3\uF900-\uFAFF\uFE30-\uFE6F\uFF00-\uFF60\uFFE0-\uFFE6]|[\u{1F300}-\u{1F64F}\u{1F900}-\u{1F9FF}\u{20000}-\u{3FFFD}]/u;
  const TITLE_WIDTH = 48;
  const titleWidth = (text) => [...text].reduce((sum, c) => sum + (WIDE.test(c) ? 2 : 1), 0);
  const titleTooWide = (text) =>
    titleWidth(text.trim()) > TITLE_WIDTH ? L("名字太长：最多 24 个汉字或 48 个英文字符", "Name too long: up to 24 Chinese or 48 English characters") : "";
  async function rename(id, current, what) {
    await ask({
      title: L(`给${what}改名`, `Rename ${what}`),
      input: { value: current, label: L("新名字", "New name"), validate: titleTooWide },
      buttons: [
        { label: L("取消", "Cancel") },
        {
          label: L("保存", "Save"),
          busy: L("保存中…", "Saving…"),
          primary: true,
          value: "save",
          check: async (text) => {
            const next = text.trim();
            if (!next) return L("名字不能为空", "Name cannot be empty");
            if (next === current) return "";
            try {
              const data = await AN.post("/app/conversations/rename", { id, title: next });
              if (data.status !== "renamed") return data.message || L("未能改名", "Failed to rename");
            } catch (error) {
              return L(`未能改名：${error.message}`, `Failed to rename: ${error.message}`);
            }
            say(L(`已改名为“${next}”`, `Renamed to "${next}"`));
            refresh();
            return "";
          },
        },
      ],
    });
  }

  // ---- delete -----------------------------------------------------------------------------
  // Deletes the given conversations (and expired claimed boss-only workspaces) after confirming.
  async function remove(names, items, what, cutoff = null, emptyIds = [], blocked = false) {
    const free = items.filter((i) => i.deletable);
    const kept = items.filter((i) => !i.deletable);
    if (!free.length && !emptyIds.length) {
      // Conversations that are running or awaiting review are not "no conversations": say why they stay.
      const why = kept.length || blocked
        ? kept[0]?.reason || L("里面的会话都在运行、待审核或被宿主占用，结束后才能删除。", "All conversations here are running, awaiting review, or in use by a host; delete them once they finish.")
        : L("里面没有可删除的会话。", "No deletable conversations found.");
      await ask({
        title: L(`${what}现在不能删除`, `Cannot delete ${what} right now`),
        body: [h("p.act-note", {}, why)],
        buttons: [{ label: L("知道了", "OK"), primary: true }],
      });
      return;
    }
    const note = free.length && emptyIds.length
      ? L(
        `将删除 ${free.length} 个会话与 ${emptyIds.length} 个已过期空工作区的记录，删除后不能恢复；各 CLI 自己的会话文件不受影响。`,
        `Deletes history for ${free.length} ${free.length === 1 ? "conversation" : "conversations"} and ${emptyIds.length} ${emptyIds.length === 1 ? "expired empty workspace" : "expired empty workspaces"}. This cannot be undone; each CLI's own session files are not affected.`,
      )
      : free.length
        ? plural(
          free.length,
          `将删除 ${free.length} 个会话的历史记录，删除后不能恢复；各 CLI 自己的会话文件不受影响。`,
          `Deletes history for ${free.length} conversation. This cannot be undone; each CLI's own session files are not affected.`,
          `Deletes history for ${free.length} conversations. This cannot be undone; each CLI's own session files are not affected.`,
        )
        : L("交接文档和工作区记录会一起删除，删除后不能恢复；各 CLI 自己的会话文件不受影响。", "Handoff notes and workspace records will also be deleted and cannot be recovered; each CLI's own session files are not affected.");
    const answer = await ask({
      title: L(`删除${what}？`, `Delete ${what}?`),
      body: [
        h("ul.act-list", {}, names.map((n) => h("li", {}, n))),
        h("p.act-note", {}, note),
        kept.length > 0 && h("p.act-note.warn", {}, plural(kept.length, `${kept.length} 个会话正在运行、待审核或被宿主占用，这次会保留。`, `${kept.length} conversation is running, awaiting review, or in use by a host and will be kept.`, `${kept.length} conversations are running, awaiting review, or in use by a host and will be kept.`)),
      ].filter(Boolean),
      buttons: [{ label: L("取消", "Cancel") }, { label: L("删除", "Delete"), danger: true, primary: true, value: "delete" }],
    });
    if (!answer) return;
    try {
      const results = [];
      if (free.length) {
        if (cutoff === null) {
          const outcome = await AN.post("/app/conversations/delete", { ids: free.map((i) => i.id) });
          results.push(...(outcome.results || []));
        } else {
          const groups = new Map();
          for (const item of free) {
            const group = item.group;
            if (!groups.has(group)) groups.set(group, []);
            groups.get(group).push(item.id);
          }
          for (const ids of groups.values()) {
            const outcome = await AN.post("/app/conversations/delete", { ids, updated_before: cutoff });
            results.push(...(outcome.results || []));
          }
        }
      }
      if (emptyIds.length) {
        const forgot = await Promise.all(
          emptyIds.map((group) => AN.post("/app/workspaces/forget", cutoff === null ? { group } : { group, updated_before: cutoff })),
        );
        results.push(...forgot);
      }
      const failed = results.filter((r) => !["deleted", "missing"].includes(r.status));
      if (failed.length) say(plural(failed.length, `${failed.length} 项未删除：${failed[0].message}`, `${failed.length} item not deleted: ${failed[0].message}`, `${failed.length} items not deleted: ${failed[0].message}`), true);
      else if (free.length && emptyIds.length) say(L(
        `已删除 ${free.length} 个会话与 ${emptyIds.length} 个工作区`,
        `Deleted ${free.length} ${free.length === 1 ? "conversation" : "conversations"} and ${emptyIds.length} ${emptyIds.length === 1 ? "workspace" : "workspaces"}`,
      ));
      else if (emptyIds.length) say(plural(emptyIds.length, `已删除 ${emptyIds.length} 个工作区`, `Deleted ${emptyIds.length} workspace`, `Deleted ${emptyIds.length} workspaces`));
      else say(plural(free.length, `已删除 ${free.length} 个会话`, `Deleted ${free.length} conversation`, `Deleted ${free.length} conversations`));
    } catch (error) {
      say(L(`删除没有完成：${error.message}。刷新后核对再试。`, `Deletion incomplete: ${error.message}. Refresh and check before trying again.`), true);
    }
    for (const id of picked) if (!state.groupsData.some((g) => g.group === id)) picked.delete(id);
    await refresh();
  }
  // An agent with no conversation exists only as its handoff, with nothing else to delete.
  async function forgetGroups(ids) {
    const answer = await ask({
      title: ids.length > 1 ? L(`删除 ${ids.length} 个只有主管的工作区？`, `Delete ${ids.length} workspaces with only a supervisor?`) : L(`删除工作区“${groupName(ids[0])}”？`, `Delete workspace "${groupName(ids[0])}"?`),
      body: [
        ids.length > 1 && h("ul.act-list", {}, ids.map((id) => h("li", {}, groupName(id)))),
        h("p.act-note", {}, L("交接文档会一起删除，删除后不能恢复；各 CLI 自己的会话文件不受影响。", "Handoff notes will also be deleted and cannot be recovered; each CLI's own session files are not affected.")),
      ].filter(Boolean),
      buttons: [{ label: L("取消", "Cancel") }, { label: L("删除", "Delete"), danger: true, primary: true, value: "delete" }],
    });
    if (!answer) return;
    try {
      const results = await Promise.all(ids.map((group) => AN.post("/app/workspaces/forget", { group })));
      const failed = results.filter((r) => r.status !== "deleted");
      if (failed.length) say(plural(failed.length, `${failed.length} 个工作区未删除：${failed[0].message}`, `${failed.length} workspace not deleted: ${failed[0].message}`, `${failed.length} workspaces not deleted: ${failed[0].message}`), true);
      else say(plural(ids.length, `已删除 ${ids.length} 个工作区`, `Deleted ${ids.length} workspace`, `Deleted ${ids.length} workspaces`));
    } catch (error) {
      say(L(`删除没有完成：${error.message}。刷新后核对再试。`, `Deletion incomplete: ${error.message}. Refresh and check before trying again.`), true);
    }
    await refresh();
  }
  async function removeGroups(ids) {
    const empty = ids.filter((id) => !state.groupsData.find((g) => g.group === id)?.conversations);
    const used = ids.filter((id) => !empty.includes(id));
    if (empty.length) await forgetGroups(empty);
    if (used.length) {
      let all;
      try { all = await conversations(); } catch (error) { say(L(`无法读取会话：${error.message}`, `Failed to load conversations: ${error.message}`), true); return; }
      const set = new Set(used);
      const what = used.length > 1 ? L(` ${used.length} 个工作区`, `${used.length} workspaces`) : L(`工作区“${groupName(used[0])}”`, `workspace "${groupName(used[0])}"`);
      // An agent that is running or awaiting review is kept even when the history lists nothing deletable for it.
      const blocked = used.some((id) => urgent(state.groupsData.find((g) => g.group === id)?.status));
      await remove(used.map(groupName), all.filter((i) => set.has(i.group)), what, null, [], blocked);
    }
    for (const id of ids) picked.delete(id);
    renderList();
    leaveGone(ids);
  }
  // The office on screen may be the one just removed.
  function leaveGone(ids) {
    if (ids.includes(state.selected) && !state.groupsData.some((g) => g.group === state.selected)) go("/chat/");
  }
  async function removeRoom(id, title) {
    let all;
    try { all = await conversations(); } catch (error) { say(L(`无法读取会话：${error.message}`, `Failed to load conversations: ${error.message}`), true); return; }
    await remove([title], all.filter((i) => i.id === id), L(`会议“${title}”`, `meeting "${title}"`));
  }

  // ---- delete isolated directory ----------------------------------------------------------
  let deletingIsolated = false;
  function isolatedConfirmBody(info) {
    const items = [];
    const target = info.branch ? `${info.branch} · ${info.path}` : info.path;
    items.push(h("p.act-note", {}, target));
    if (info.collapsed_rollback) {
      items.push(h("p.act-note", {}, L("这个已收起目录上次重建未完成。确认后将清理残留目录、恢复为已收起状态并保留受管分支；若目录内已有未提交改动、隐藏索引标记或嵌套仓库（含无法检查的目录），则会保留目录并说明原因。", "Rebuilding this collapsed directory did not finish. Confirming cleans up the leftover directory, restores the collapsed state, and keeps the managed branch; if uncommitted changes, hidden index flags, or nested repositories exist, the directory will be kept and the reason shown.")));
    } else if (info.missing_dir) {
      items.push(h("p.act-note", {}, L("目录已不在磁盘上。确认后将清理残留的受管分支和登记记录。", "The directory is no longer on disk. Confirming cleans up the remaining managed branch and registry entry.")));
    } else if (info.rollback_only) {
      items.push(h("p.act-note", {}, L("这个目录上次创建或回滚未完成。确认后将尝试删除残留目录、受管分支和登记记录，目录里被 git 忽略的文件也会一并丢弃；若目录内已有未提交改动、隐藏索引标记或嵌套仓库（含无法检查的目录），则会保留目录并说明原因。", "Creation or rollback of this directory did not finish. Confirming attempts to remove the leftover directory, managed branch, and registry entry, discarding any Git-ignored files; if uncommitted changes, hidden index flags, or nested repositories (including unreadable directories) exist, the directory will be kept and the reason shown.")));
    } else {
      items.push(h("p.act-note", {}, L("将永久删除这个隔离目录、受管分支和登记记录；目录里被 git 忽略的文件（如依赖或构建缓存）也会一并丢弃，无法恢复。", "Permanently deletes this isolated directory, its managed branch, and its registry entry. Any Git-ignored files inside (such as dependencies or build caches) will also be discarded and cannot be recovered.")));
    }
    if (info.attention) {
      items.push(h("p.act-note.warn", {}, L(`上次清理未完成：${info.attention}`, `Last cleanup failed: ${info.attention}`)));
    }
    if (info.orphan) {
      items.push(h("p.act-note.warn", {}, L("这个目录已不是有效的 Git 工作目录，确认后会直接删除里面所有剩余文件，不再检查未提交的改动。", "This folder is no longer a valid Git working tree. Confirming deletes all remaining files inside without checking for uncommitted changes.")));
    } else if (info.uncommitted) {
      const files = info.uncommitted_files || [];
      const total = info.uncommitted_total || files.length;
      items.push(h("p.act-note.warn", {}, total
        ? plural(total, `有 ${total} 处未提交的源码改动或未跟踪文件：`, `Contains ${total} uncommitted source change or untracked file:`, `Contains ${total} uncommitted source changes or untracked files:`)
        : L("存在未提交的源码改动或未跟踪文件。", "Contains uncommitted source changes or untracked files.")));
      if (files.length) {
        const list = files.map((f) => h("li", {}, f));
        if (total > files.length) list.push(h("li", {}, L(`……其余 ${total - files.length} 项`, `…and ${total - files.length} more`)));
        items.push(h("ul.act-list", {}, list));
      }
    }
    if (info.merged_pr?.number) {
      const prLabel = `PR #${info.merged_pr.number}`;
      const prUrl = typeof info.merged_pr.url === "string" && info.merged_pr.url.startsWith("https://github.com/")
        ? info.merged_pr.url
        : null;
      let prNode = prLabel;
      if (prUrl) {
        prNode = h("a.iso-merged-link", { href: prUrl }, prLabel);
        prNode.addEventListener("click", (e) => {
          e.preventDefault();
          e.stopPropagation();
          if (typeof ChatGit !== "undefined" && ChatGit.openUrl) ChatGit.openUrl(prUrl);
          else AN.post("/app/git-pr/open-url", { url: prUrl }).catch(() => {});
        });
      }
      items.push(
        h(
          "p.act-note.iso-merged",
          {},
          L("受管分支上的提交已随 ", "Managed branch commits are already merged via "),
          prNode,
          L(" 合并。", "."),
        ),
      );
    } else if (info.unique_commits) {
      const commits = info.unmerged_commits || [];
      const total = info.unmerged_total || commits.length;
      items.push(h("p.act-note.warn", {}, total
        ? plural(total, `受管分支上有 ${total} 个尚未合入其他分支的提交，删除后很难再找回：`, `Managed branch has ${total} commit not merged into any other branch; it will be hard to recover after deletion:`, `Managed branch has ${total} commits not merged into any other branch; they will be hard to recover after deletion:`)
        : L("受管分支上有尚未合入其他分支的提交，删除后很难再找回。", "Managed branch has commits not merged into any other branch; they will be hard to recover after deletion.")));
      if (commits.length) {
        const list = commits.map((c) => h("li", {}, c));
        if (total > commits.length) list.push(h("li", {}, L(`……其余 ${total - commits.length} 个`, `…and ${total - commits.length} more`)));
        items.push(h("ul.act-list", {}, list));
      }
    }
    if (info.nested_repos?.length) {
      items.push(h("p.act-note.warn", {}, L(`目录内还有其他 Git 仓库且未检查其中的未提交改动：${info.nested_repos.join("、")}`, `Contains other Git repositories whose uncommitted changes were not checked: ${info.nested_repos.join(", ")}`)));
    }
    if (info.nested_truncated) {
      items.push(h("p.act-note.warn", {}, L("目录里文件过多，未能检查所有嵌套的 Git 仓库，可能仍有未检查的未提交改动。", "Too many entries to finish checking all nested Git repositories; unchecked uncommitted changes may remain.")));
    }
    if (info.reason) {
      items.push(h("p.act-note.warn", {}, L("目录状态在确认期间发生变化，请核对以上最新情况后再确认。", "The directory state changed before deletion. Review the updated details above before confirming.")));
    }
    return items;
  }

  async function deleteIsolated(group, dir, button) {
    if (!group || !dir?.id || dialog.open || deletingIsolated) return;
    deletingIsolated = true;
    if (button) button.disabled = true;
    try {
      let info;
      try {
        info = await AN.post("/app/isolated/inspect", { id: dir.id, workspace: group });
      } catch (error) {
        say(error.message || L("无法检查隔离目录", "Failed to inspect isolated directory"), true);
        return;
      }
      if (info.status !== "confirm") {
        say(info.reason || info.message || L("暂时不能删除这个隔离目录", "Cannot delete this isolated directory right now"), true);
        await refresh();
        return;
      }
      while (true) {
        const answer = await ask({
          title: L("删除隔离目录？", "Delete isolated directory?"),
          body: isolatedConfirmBody(info),
          buttons: [{ label: L("取消", "Cancel") }, { label: L("删除", "Delete"), danger: true, primary: true, value: "delete" }],
        });
        if (!answer) return;
        try {
          const result = await AN.post("/app/isolated/delete", { id: dir.id, workspace: group, confirmation: info.confirmation });
          if (result.status === "confirmation_required") {
            info = result;
            continue;
          }
          if (result.status === "deleted") {
            say(result.reason || L("已删除隔离目录", "Deleted isolated directory"));
          } else if (result.status === "collapsed") {
            say(result.reason || result.message || L("已回滚未完成的重建并保留受管分支", "Rolled back unfinished rebuild and preserved managed branch"));
          } else {
            say(result.reason || result.message || L("未能删除隔离目录", "Failed to delete isolated directory"), true);
          }
        } catch (error) {
          say(error.message || L("删除隔离目录失败", "Failed to delete isolated directory"), true);
        }
        await refresh();
        return;
      }
    } finally {
      deletingIsolated = false;
      if (button) button.disabled = false;
    }
  }

  // ---- hand off ---------------------------------------------------------------------------
  // For a boss that can no longer call tools: the workspace waits until a new chat takes it over.
  async function handOff(id) {
    const answer = await ask({
      title: L(`把工作区“${groupName(id)}”交给其他主管？`, `Hand off workspace "${groupName(id)}" to another supervisor?`),
      body: [
        h("p.act-note", {}, L("主管还能回话时，直接对它说「转交这个会话」，它会写好交接文档；这里用于主管已经用不了的情况。", "When the current supervisor can still reply, tell it \"Hand off this session\" directly so it writes handoff notes; use this when that supervisor can no longer be used.")),
        h("p.act-note", {}, L("标为待接手后，你可以在任意宿主的聊天中请主管接手。接手后，两个工作区会关联起来，新主管可以引用这里已完成的结果。原工作区和原主管仍可使用，进行中的任务会留在原处跑完。", "Ask a supervisor in any host to take over this workspace. Once linked, the new supervisor can use completed results from here. The original workspace and supervisor stay available, and running tasks finish here.")),
      ],
      buttons: [{ label: L("取消", "Cancel") }, { label: L("交给其他主管", "Hand off"), primary: true, value: "handoff" }],
    });
    if (!answer) return;
    try {
      const data = await AN.post("/app/workspaces/handoff", { group: id });
      say(data.message || L("已标为待接手", "Marked as awaiting handoff"), data.status !== "waiting");
    } catch (error) {
      say(L(`没有交接：${error.message}`, `Handoff failed: ${error.message}`), true);
    }
    await refresh();
  }
  // For work another chat already took on without claiming it.
  async function markTakenOver(id) {
    try {
      const data = await AN.post("/app/workspaces/mark-taken-over", { group: id });
      const text = {
        marked: L("已标为已接手", "Marked as taken over"),
        not_pending: L("已被接手或已取消，刷新后再看", "Already taken over or cancelled; refresh to check"),
      }[data.status];
      say(text || data.message || L("未能标为已接手", "Failed to mark as taken over"), data.status !== "marked");
    } catch (error) {
      say(L(`未能标为已接手：${error.message}`, `Failed to mark as taken over: ${error.message}`), true);
    }
    await refresh();
  }
  async function cancelHandoff(id) {
    try {
      let data = await AN.post("/app/workspaces/cancel-handoff", { group: id });
      if (data.status === "only_boss") {
        // It exists only as this handoff, so cancelling removes it, note included.
        const answer = await ask({
          title: L(`取消工作区“${groupName(id)}”的交接？`, `Cancel the handoff of workspace "${groupName(id)}"?`),
          body: [h("p.act-note", {}, L("这个工作区没有会话，取消后会从列表消失，交接文档一起删除，不能恢复。", "This workspace has no conversations: cancelling removes it from the list and deletes its handoff notes, which cannot be recovered."))],
          buttons: [{ label: L("返回", "Back") }, { label: L("取消交接", "Cancel handoff"), danger: true, primary: true, value: "cancel" }],
        });
        if (!answer) return;
        data = await AN.post("/app/workspaces/forget", { group: id });
        if (data.status === "deleted") data.status = "cancelled";
      }
      const text = {
        cancelled: L("已取消交接", "Handoff cancelled"),
        not_pending: L("已被接手或已取消，刷新后再看", "Already taken over or cancelled; refresh to check"),
      }[data.status];
      say(text || data.message || L("未能取消交接", "Failed to cancel handoff"), data.status !== "cancelled");
    } catch (error) {
      say(L(`未能取消交接：${error.message}`, `Failed to cancel handoff: ${error.message}`), true);
    }
    await refresh();
    leaveGone([id]);
  }

  // ---- clean up quiet workspaces -----------------------------------------------------------
  async function cleanup() {
    let days = 30;
    const now = Date.now();
    let stateNow;
    try { stateNow = await manageState(); } catch (error) { say(L(`无法读取会话：${error.message}`, `Failed to load conversations: ${error.message}`), true); return; }
    const all = stateNow.items;
    // The office list is capped at 200 workspaces; cleanup uses the complete history listing.
    const groups = (items) => {
      const result = new Map();
      for (const item of items) {
        if (!item.group) continue;
        const id = item.group;
        if (!result.has(id)) result.set(id, []);
        result.get(id).push(item);
      }
      return result;
    };
    const quiet = ({ items, workspaces }) => {
      const cutoff = now - days * 864e5;
      const wsMap = new Map((workspaces || []).map((w) => [w.id, w]));
      const expired = (ts) => Number.isFinite(ts) && ts > 0 && ts < cutoff;
      const convGroups = groups(items);
      const found = [...convGroups]
        .filter(([id, records]) => {
          const ws = wsMap.get(id);
          if (ws?.pending) return false;
          if (ws?.handoff_ms != null && !(Number.isFinite(ws.handoff_ms) && ws.handoff_ms < cutoff)) return false;
          return records.every((i) => i.deletable && expired(AN.at(i.updated)));
        })
        .map(([id, records]) => ({ id, records, ws: wsMap.get(id) || null, empty: false }));
      for (const ws of workspaces || []) {
        if (convGroups.has(ws.id) || !ws.empty_claimed || ws.handoff_ms == null) continue;
        if (Number.isFinite(ws.handoff_ms) && ws.handoff_ms < cutoff) found.push({ id: ws.id, records: [], ws, empty: true });
      }
      return found;
    };
    const ungrouped = all.filter((i) => !i.group || !Number.isFinite(AN.at(i.updated)) || AN.at(i.updated) <= 0);
    const count = h("p.act-note");
    let refreshButtons = () => {}; // handed over by the dialog, so a new day count can re-judge "Next"
    const dayLabel = (d) => L(`${d} 天`, `${d} days`);
    const choices = h("div.act-days", { role: "radiogroup", "aria-label": L("多久没有动静", "Inactive duration") }, DAYS.map((d) => {
      const b = h("button", { type: "button", role: "radio" }, dayLabel(d));
      b.addEventListener("click", () => { days = d; paint(); refreshButtons(); });
      return b;
    }));
    const paint = () => {
      for (const b of choices.children) b.setAttribute("aria-checked", String(b.textContent === dayLabel(days)));
      const n = quiet(stateNow).length;
      count.textContent = n
        ? plural(n, `有 ${n} 个工作区超过 ${days} 天没有动静。`, `${n} workspace has been inactive for over ${days} days.`, `${n} workspaces have been inactive for over ${days} days.`)
        : L(`没有超过 ${days} 天未活动的工作区。`, `No workspaces have been inactive for over ${days} days.`);
    };
    paint();
    const answer = await ask({
      title: L("清理没有动静的工作区", "Clean up inactive workspaces"),
      body: [h("p.act-note", {}, L("进行中和待审核的会保留。", "In-progress and awaiting-review ones are kept.")), choices, count],
      bindRefresh: (fn) => { refreshButtons = fn; },
      buttons: [
        { label: L("取消", "Cancel") },
        ...(ungrouped.length ? [{ label: L(`其他记录（${ungrouped.length}）…`, `Other records (${ungrouped.length})…`), value: "ungrouped" }] : []),
        { label: L("下一步", "Next"), primary: true, value: "next", disabledWhen: () => !quiet(stateNow).length },
      ],
    });
    if (!answer) return;
    if (answer.value === "ungrouped") {
      const selected = new Set();
      const choices = h("ul.act-list", {}, ungrouped.map((item) => {
        const checkbox = h("input", { type: "checkbox" });
        checkbox.addEventListener("change", () => {
          if (checkbox.checked) selected.add(item.id); else selected.delete(item.id);
        });
        return h("li", {}, h("label", {}, checkbox, ` ${item.title || item.id}`));
      }));
      const chosen = await ask({
        title: L("无法归组或时间不明的记录", "Ungrouped or undated records"),
        body: [h("p.act-note", {}, L("这些记录不参与按天数自动清理。请选择要清理的记录，下一步会再次确认。", "These records are excluded from age-based cleanup. Select records to delete; you will confirm in the next step.")), choices],
        buttons: [{ label: L("取消", "Cancel") }, { label: L("下一步", "Next"), primary: true, value: "next", check: () => selected.size ? "" : L("请先选择记录", "Select at least one record") }],
      });
      if (chosen) {
        const records = ungrouped.filter((i) => selected.has(i.id));
        await remove(records.map((i) => i.title || i.id), records, L("这些记录", "these records"));
      }
      return;
    }
    const selected = new Set(quiet(stateNow).map((e) => e.id));
    let fresh;
    try { fresh = await manageState(); } catch (error) { say(L(`无法重新核对会话：${error.message}`, `Failed to recheck conversations: ${error.message}`), true); return; }
    const eligible = quiet(fresh).filter((e) => selected.has(e.id));
    if (!eligible.length) { say(L("没有需要清理的工作区，或工作区已有新活动", "No workspaces to clean up, or new activity occurred")); return; }
    const confirmedIds = new Set(all.map((i) => i.id));
    const confirmedEmpty = new Set((stateNow.workspaces || []).filter((w) => w.empty_claimed).map((w) => w.id));
    await remove(
      eligible.map((e) => state.groupsData.some((g) => g.group === e.id) ? groupName(e.id) : e.records[0]?.title || e.ws?.title || e.id),
      eligible.flatMap((e) => e.records.filter((i) => confirmedIds.has(i.id))),
      plural(eligible.length, eligible.length === 1 ? "这个工作区" : `这 ${eligible.length} 个工作区`, "this workspace", `these ${eligible.length} workspaces`),
      now - days * 864e5,
      eligible.filter((e) => e.empty && confirmedEmpty.has(e.id)).map((e) => e.id),
    );
  }

  // ---- manual projects --------------------------------------------------------------------
  let addingProject = false;
  async function addProject() {
    if (addingProject) return;
    addingProject = true;
    const button = $("add-project");
    if (button) button.disabled = true;
    try {
      const picked = await AN.post("/app/projects/pick", {});
      if (!picked?.cwd) return;
      const result = await AN.post("/app/projects/add", { cwd: picked.cwd });
      if (Array.isArray(result.projects)) state.projects = result.projects;
      state.listKey = null;
      await refresh();
      if (result.project?.key) revealProject(result.project.key);
    } catch (error) {
      say(error.message || L("未能添加项目", "Failed to add project"), true);
    } finally {
      addingProject = false;
      if (button) button.disabled = false;
    }
  }
  async function removeProject(key) {
    try {
      const result = await AN.post("/app/projects/remove", { key });
      if (Array.isArray(result.projects)) state.projects = result.projects;
      state.listKey = null;
      await refresh();
    } catch (error) {
      say(error.message || L("未能移除项目", "Failed to remove project"), true);
    }
  }

  // ---- sidebar state writes ---------------------------------------------------------------
  function applySidebar(result) {
    if (result?.sidebar) {
      state.sidebar = typeof ChatGroups !== "undefined" && ChatGroups.normalizeSidebar
        ? ChatGroups.normalizeSidebar(result.sidebar)
        : result.sidebar;
    }
    state.listKey = null;
    renderList();
  }
  const isProjectPinned = (key) => Boolean(state.sidebar?.pinned_projects?.includes(key));
  const isGroupPinned = (group) => Boolean(state.sidebar?.pinned_groups?.includes(group));
  async function postSidebar(path, body, fallbackError) {
    try {
      const result = await AN.post(path, body);
      applySidebar(result);
      return result;
    } catch (error) {
      say(error.message || fallbackError, true);
      return null;
    }
  }
  async function pinProject(key, pinned) {
    await postSidebar("/app/projects/pin", { key, pinned }, L("未能更新项目置顶状态", "Failed to update project pin"));
  }
  async function pinGroup(group, pinned) {
    await postSidebar("/app/chats/pin", { group, pinned }, L("未能更新工作区置顶状态", "Failed to update workspace pin"));
  }
  async function reorderProjects(order) {
    await postSidebar("/app/projects/order", { order }, L("未能保存项目顺序", "Failed to save project order"));
  }
  async function renameProject(section) {
    const currentAlias = state.sidebar?.project_aliases?.[section.key] || "";
    const rawName = section.rawTitle || section.title || section.key;
    await ask({
      title: L("重命名项目显示名", "Rename project display name"),
      body: [h("p.act-note", {}, L(`留空将恢复为目录名（${rawName}）。`, `Leave empty to restore the folder name (${rawName}).`))],
      input: { value: currentAlias, placeholder: rawName, label: L("显示名", "Display name") },
      buttons: [
        { label: L("取消", "Cancel") },
        {
          label: L("保存", "Save"),
          primary: true,
          value: "save",
          check: async (text) => {
            const alias = text.trim();
            if (alias === currentAlias) return "";
            try {
              const result = await AN.post("/app/projects/rename", { key: section.key, alias });
              applySidebar(result);
            } catch (error) {
              return error.message || L("未能重命名项目", "Failed to rename project");
            }
            say(alias ? L(`已重命名为“${alias}”`, `Renamed to "${alias}"`) : L("已恢复目录名", "Restored folder name"));
            return "";
          },
        },
      ],
    });
  }
  async function copyPath(path) {
    if (!path) return;
    try {
      await navigator.clipboard.writeText(path);
      say(L("已复制路径", "Path copied"));
    } catch {
      say(L("复制失败", "Copy failed"), true);
    }
  }

  // ---- menus ------------------------------------------------------------------------------
  function workspaceRenameItem(g) {
    return g?.title_id ? { label: L("改名…", "Rename…"), run: () => rename(g.title_id, chatName(g), L("工作区", "workspace")) } : null;
  }
  function workspaceLifecycleItems(id, g) {
    if (!g) return [];
    return [
      g.handoff === "pending" && { label: L("标为已接手", "Mark as taken over"), run: () => markTakenOver(id) },
      g.handoff === "pending"
        ? { label: g.conversations ? L("取消交接", "Cancel handoff") : L("取消交接…", "Cancel handoff…"), run: () => cancelHandoff(id) }
        : { label: L("交给其他主管接手…", "Hand off to another supervisor…"), run: () => handOff(id) },
      { label: L("删除工作区…", "Delete workspace…"), danger: true, run: () => removeGroups([id]) },
    ].filter(Boolean);
  }
  function workspaceManageItems(id, g = state.groupsData.find((x) => x.group === id)) {
    if (!g) return [];
    return [workspaceRenameItem(g), ...workspaceLifecycleItems(id, g)].filter(Boolean);
  }
  function workspaceMenu(id, e) {
    if (picked.size && !picked.has(id)) clearPicks();
    if (picked.size > 1) {
      const ids = [...picked];
      openMenu(e, [
        { label: L(`删除所选 ${ids.length} 个工作区…`, `Delete ${ids.length} selected workspaces…`), danger: true, run: () => removeGroups(ids) },
        { label: L("取消选择", "Clear selection"), run: clearPicks },
      ]);
      return;
    }
    const g = state.groupsData.find((x) => x.group === id);
    if (!g) return;
    const pinned = isGroupPinned(id);
    openMenu(e, [
      { label: L("打开", "Open"), run: () => go(`/chat/${id}`) },
      { label: pinned ? L("取消置顶", "Unpin") : L("置顶", "Pin"), run: () => pinGroup(id, !pinned) },
      workspaceRenameItem(g),
      ...workspaceLifecycleItems(id, g),
    ].filter(Boolean));
  }
  function projectMenu(section, e) {
    if (!section || section.pinned) return;
    const pinned = isProjectPinned(section.key);
    openMenu(e, [
      !section.other && { label: pinned ? L("取消置顶", "Unpin") : L("置顶", "Pin"), run: () => pinProject(section.key, !pinned) },
      !section.other && { label: L("重命名显示名…", "Rename display name…"), run: () => renameProject(section) },
      !section.other && { label: L("复制路径", "Copy path"), run: () => copyPath(section.key || section.path) },
      section.manual && !section.items.length && { label: L("移除项目", "Remove project"), run: () => removeProject(section.key) },
    ].filter(Boolean));
  }
  function roomMenu(id, e) {
    const room = state.ctx?.rooms.get(id);
    if (!room) return;
    openMenu(e, [
      { label: L("查看对话", "View conversation"), run: () => openScope({ kind: "room", id }) },
      { label: L("改名…", "Rename…"), run: () => rename(id, room.title, L("会议", "meeting")) },
      { label: L("删除会议…", "Delete meeting…"), danger: true, run: () => removeRoom(id, room.title) },
    ]);
  }

  $("add-project")?.addEventListener("click", addProject);

  Object.assign(Actions, { picked, pick, ask, workspaceManageItems, workspaceMenu, projectMenu, roomMenu, cancelHandoff, markTakenOver, deleteIsolated, openMenu, say, cleanup, pinProject, pinGroup, reorderProjects, renameProject });
}
