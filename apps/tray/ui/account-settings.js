"use strict";
{
  // Settings -> 员工 -> Claude Code accounts (ADR-0108): default account status at top of
  // Claude Code detail, expandable account list (default + named accounts), and a 2-step add
  // wizard (name -> in-dialog sign-in). Each CLI's detail also lists its clean accounts
  // (ADR-0144), added through the same wizard by name and the account whose quota they spend. Sign-in state is read on demand,
  // from each CLI on demand, and never saved to disk.

  const S = AN.settings ||= {};
  const { $, L, el } = S;
  const PROVIDER = "claude";
  const DEFAULT_ID = "default";

  // Where the sign-in states stand: id -> { loading } | { state } | { error }.
  const states = new Map();
  const revealedEmails = new Set(); // Account IDs whose email is currently unmasked in the UI.
  let expandedAccountId = null; // Only one account row expands in place at a time.
  let renameDraft = null; // { id, value } while the user is typing in the display-name field.
  let removing = null; // { id, deleteDir } while the removal confirmation is open in detail.
  let busy = false;
  let login = null; // The open sign-in dialog: { dialog, session, id }.
  let addDialog = null; // The open 2-step add-account wizard dialog state.

  // Every account the page lists, named and clean alike; ids are unique across both.
  const allAccounts = () => [...(S.accounts || []), ...(S.clean || [])];
  const providerOf = (id) => allAccounts().find((account) => account.id === id)?.provider || PROVIDER;
  // Claude accounts and every clean account tell their sign-in state; Codex and Antigravity name
  // no e-mail or plan.
  const tellsState = (id) => providerOf(id) === PROVIDER || (S.clean || []).some((account) => account.id === id);

  const post = async (path, body = {}) => {
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-AgentNave-Action": "1" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.error) throw new Error(data.error || L(`操作失败（${res.status}）`, `Failed (${res.status})`));
    return data;
  };

  const METHODS = () => ({
    "claude.ai": L("订阅登录", "Subscription"),
    api_key: "API Key",
    oauth_token: "OAuth Token",
  });

  function maskEmail(email) {
    const text = String(email || "").trim();
    if (!text) return "";
    const at = text.lastIndexOf("@");
    if (at <= 0) {
      const keep = text.slice(0, text.length > 2 ? 2 : 1);
      return `${keep}***`;
    }
    const local = text.slice(0, at);
    const domain = text.slice(at + 1);
    const localShown = local.slice(0, local.length > 2 ? 2 : 1);
    const dot = domain.lastIndexOf(".");
    const domainMasked = dot > 0 ? `***${domain.slice(dot)}` : "***";
    return `${localShown}***@${domainMasked}`;
  }

  function statusTag(state) {
    return state?.plan || (state?.method && state.method !== "claude.ai"
      ? METHODS()[state.method] || state.method : null);
  }

  function emailToggleButton(id, email, focusKey) {
    const value = String(email || "").trim();
    if (!value) return null;
    const revealed = revealedEmails.has(id);
    const label = revealed ? L("点击隐藏邮箱", "Click to hide email") : L("点击显示邮箱", "Click to reveal email");
    return el("button", {
      type: "button",
      className: `account-email-toggle${revealed ? " is-revealed" : ""}`,
      "aria-pressed": String(revealed),
      "aria-label": label,
      title: label,
      dataset: focusKey ? { focusKey } : undefined,
      onClick: () => {
        if (revealedEmails.has(id)) revealedEmails.delete(id);
        else revealedEmails.add(id);
        S.renderCards();
        renderWizardStatus();
      },
    }, revealed ? value : maskEmail(value));
  }

  function statusLine(id, focusKey) {
    const entry = states.get(id);
    if (!entry || entry.loading) return el("span", { className: "member-muted" }, L("读取中…", "Reading…"));
    if (entry.error) return el("span", { className: "member-muted" }, L("无法读取登录状态", "Could not read the sign-in state"));
    const { logged_in: signedIn, email } = entry.state;
    if (!signedIn) return el("span", { className: "badge badge-warning" }, L("未登录", "Not signed in"));
    const tag = statusTag(entry.state);
    return el("span", { className: "account-status" },
      el("span", { className: "badge badge-run" }, L("已登录", "Signed in")),
      emailToggleButton(id, email, focusKey),
      tag ? el("span", { className: "member-muted" }, `· ${tag}`) : null);
  }

  function claudeDefaultListStatus(info) {
    if (!info?.installed) return null;
    void readState(DEFAULT_ID);
    const entry = states.get(DEFAULT_ID);
    if (!entry || entry.loading) return { text: L("读取中…", "Reading…"), tone: "muted" };
    if (entry.error) return { text: L("无法读取状态", "Status unavailable"), tone: "bad" };
    if (!entry.state.logged_in) return { text: L("未登录", "Not signed in"), tone: "warn" };
    const tag = statusTag(entry.state);
    return { text: tag ? L(`已登录 · ${tag}`, `Signed in · ${tag}`) : L("已登录", "Signed in"), tone: "run" };
  }

  function renderClaudeTopStatus(info) {
    if (!info?.installed) return null;
    void readState(DEFAULT_ID);
    const entry = states.get(DEFAULT_ID);
    if (!entry || entry.loading) {
      return el("div", { className: "detail-account-bar", dataset: { status: "loading" } },
        el("span", { className: "member-status-dot tone-muted", "aria-hidden": "true" }),
        el("span", { className: "member-muted" }, L("读取中…", "Reading…")));
    }
    if (entry.error) {
      return el("div", { className: "detail-account-bar", dataset: { status: "error" } },
        el("span", { className: "member-status-dot tone-bad", "aria-hidden": "true" }),
        el("span", { className: "member-muted" }, L("无法读取登录状态", "Could not read the sign-in state")));
    }
    if (!entry.state.logged_in) {
      return el("div", { className: "detail-account-bar", dataset: { status: "signed-out" } },
        el("span", { className: "member-status-dot tone-warn", "aria-hidden": "true" }),
        el("span", { className: "detail-account-text" }, L("未登录", "Not signed in")));
    }
    const tag = statusTag(entry.state);
    const emailBtn = emailToggleButton(DEFAULT_ID, entry.state.email, "claude/default-email");
    return el("div", { className: "detail-account-bar", dataset: { status: "signed-in" } },
      el("span", { className: "member-status-dot tone-run", "aria-hidden": "true" }),
      el("span", { className: "detail-account-text" }, L("已登录", "Signed in")),
      emailBtn,
      tag ? el("span", { className: "detail-account-plan" }, `· ${tag}`) : null);
  }

  function accountListStatus(account) {
    void readState(account.id);
    const provider = account.provider || PROVIDER;
    const healthRows = (AN.providerHealth?.rows?.(S.providerHealth || {}) || [])
      .filter((row) => row.provider === provider && (account.isDefault ? !row.account : row.account === account.id));
    const entry = states.get(account.id);
    if (healthRows.length) {
      const plan = entry?.state?.logged_in ? entry.state.plan : null;
      return { text: plan ? L(`冷却中 · ${plan}`, `Cooldown · ${plan}`) : L("冷却中", "Cooldown"), tone: "warn" };
    }
    if (!tellsState(account.id)) return null;
    if (!entry || entry.loading) return { text: L("读取中…", "Reading…"), tone: "muted" };
    if (entry.error) return { text: L("无法读取状态", "Status unavailable"), tone: "bad" };
    if (!entry.state.logged_in) return { text: L("未登录", "Not signed in"), tone: "warn" };
    const email = entry.state.email ? (revealedEmails.has(account.id) ? entry.state.email : maskEmail(entry.state.email)) : null;
    const tag = statusTag(entry.state);
    const parts = [email || L("已登录", "Signed in"), tag].filter(Boolean);
    return { text: parts.join(" · "), tone: "run" };
  }

  async function readState(id, force = false) {
    if (!tellsState(id) || (!force && states.has(id))) return;
    states.set(id, { loading: true });
    try {
      const state = await (await fetch(`/app/accounts/status?id=${encodeURIComponent(id)}`, { cache: "no-store" })).json();
      states.set(id, state.error ? { error: state.error } : { state });
    } catch (error) {
      states.set(id, { error: String(error?.message || error) });
    }
    S.renderCards();
    renderWizardStatus();
  }

  function take(data) {
    if (data.state) {
      S.accounts = data.state.accounts || [];
      S.clean = data.state.clean || [];
      S.defaultLabels = data.state.default_labels || {};
      S.accountsError = data.state.error || null;
    }
  }

  function sync(data) {
    if (data.sync && data.sync.ok === false) {
      S.showNotice(L(`账号已添加，但接入没有同步成功：${data.sync.message}`, `Account added, but its connection was not synced: ${data.sync.message}`), true);
    }
  }

  async function act(run, failure) {
    if (busy) return null;
    busy = true;
    S.renderCards();
    try {
      return await run();
    } catch (error) {
      S.showNotice(`${failure}${error.message}`, true);
      return null;
    } finally {
      busy = false;
      S.renderCards();
    }
  }

  async function startLogin(account) {
    const data = await post("/app/accounts/login", { id: account.id, cols: 96, rows: 22 });
    openLogin(account, data.session);
  }

  // A default account's name may be emptied: it then goes back to its plain name.
  async function commitRename(account, input, fromBlur = false) {
    const label = input.value.trim();
    const saved = account.isDefault ? account.custom : account.label;
    if ((!label && !account.isDefault) || label === saved) {
      renameDraft = null;
      input.value = saved;
      if (fromBlur) S.refreshClaudeFlags?.();
      else S.renderCards();
      return;
    }
    if (busy) return;
    busy = true;
    input.disabled = true;
    try {
      const data = await post("/app/accounts/rename", account.isDefault
        ? { id: account.id, provider: account.provider, label } : { id: account.id, label });
      renameDraft = null;
      take(data);
    } catch (error) {
      S.showNotice(`${L("改名失败：", "Could not rename: ")}${error.message}`, true);
      input.value = saved;
      renameDraft = null;
    } finally {
      busy = false;
      S.renderCards();
    }
  }

  async function remove(account) {
    const { deleteDir } = removing;
    const data = await act(() => post("/app/accounts/remove", { id: account.id, delete_dir: deleteDir }), L("移除失败：", "Could not remove: "));
    if (!data) return;
    if (expandedAccountId === account.id) expandedAccountId = null;
    removing = null;
    renameDraft = null;
    states.delete(account.id);
    revealedEmails.delete(account.id);
    take(data);
    if (data.delete_error) S.showNotice(L(`账号已移除，但目录没有删除：${data.delete_error}`, `Account removed, but its folder was not deleted: ${data.delete_error}`), true);
  }

  function createLoginFrame(session, label) {
    const frame = el("iframe", {
      className: "account-login-frame",
      src: `/terminal/?session=${session}`,
      title: L(`${label} 的登录终端`, `Sign-in terminal of ${label}`),
    });
    AN.onMockTerminalFrame?.(frame, session, label);
    return frame;
  }

  // `agy acp --login` waits for the code the Google page shows; its own prompt is easy to miss.
  function loginHint(provider) {
    return provider === "antigravity"
      ? el("p", { className: "account-login-hint" }, L(
        "在浏览器打开下面的链接并登录，把网页显示的验证码粘贴到终端里，按回车。",
        "Open the link below in a browser and sign in, then paste the code the page shows into the terminal and press Enter."))
      : null;
  }

  function closeTerminal(session) {
    fetch(`/app/terminal/close?session=${session}`, { method: "POST", headers: { "X-AgentNave-Action": "1" } }).catch(() => {});
  }

  // ------------------------------------------------------------------ standalone sign-in dialog
  function closeLogin() {
    if (!login) return;
    const { dialog, session, id } = login;
    login = null;
    closeTerminal(session);
    const gone = () => { dialog.remove(); };
    if (dialog.open && globalThis.ANMotion?.dialogClose) globalThis.ANMotion.dialogClose(dialog, gone);
    else { if (dialog.open) dialog.close(); gone(); }
    void readState(id, true);
  }

  function openLogin(account, session) {
    closeLogin();
    const frame = createLoginFrame(session, account.label);
    const done = el("button", { type: "button", className: "primary", onClick: closeLogin }, L("完成", "Done"));
    const dialog = el("dialog", { className: "upd account-login", "aria-label": L(`登录 ${account.label}`, `Sign in ${account.label}`) },
      el("h2", {}, account.label), loginHint(account.provider), frame, el("div", { className: "upd-row" }, done));
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); closeLogin(); });
    document.body.appendChild(dialog);
    login = { dialog, session, id: account.id };
    dialog.showModal();
    globalThis.ANMotion?.dialogEnter?.(dialog);
  }

  // The login CLI ends by itself once the browser step is done; the state is read again then.
  window.addEventListener("message", (event) => {
    if (event.data?.type !== "agentnave:terminal" || event.data.action !== "exited") return;
    if (login && event.data.session === login.session) {
      void readState(login.id, true);
    }
    if (addDialog?.step === 2 && addDialog.account && event.data.session === addDialog.session) {
      void readState(addDialog.account.id, true);
    }
  });

  // ------------------------------------------------------------------ 2-step add-account wizard dialog
  function renderWizardStatus() {
    if (!addDialog || addDialog.step !== 2 || !addDialog.account) return;
    const { account, statusBox, finishBtn } = addDialog;
    const entry = states.get(account.id);
    const told = tellsState(account.id);
    const signedIn = !told || Boolean(entry?.state?.logged_in);
    if (statusBox?.replaceChildren) {
      statusBox.replaceChildren(...(told ? [statusLine(account.id, `claude/accounts/${account.id}/wizard-email`)] : []));
    }
    if (finishBtn) {
      finishBtn.replaceChildren(signedIn ? L("完成", "Done") : L("稍后登录", "Sign in later"));
      finishBtn.className = signedIn ? "primary" : "";
    }
  }

  function scheduleWizardPoll(accountId) {
    if (!addDialog || addDialog.step !== 2 || addDialog.account?.id !== accountId) return;
    if (typeof setTimeout !== "function" || !tellsState(accountId)) return;
    if (addDialog.pollTimer) clearTimeout(addDialog.pollTimer);
    addDialog.pollTimer = setTimeout(async () => {
      if (!addDialog || addDialog.step !== 2 || addDialog.account?.id !== accountId) return;
      if (states.get(accountId)?.state?.logged_in) return;
      await readState(accountId, true);
      if (addDialog && addDialog.step === 2 && !states.get(accountId)?.state?.logged_in) {
        scheduleWizardPoll(accountId);
      }
    }, 3000);
  }

  function addSubmittable() {
    const d = addDialog;
    if (!d || d.dialogBusy || !d.input.value.trim()) return false;
    if (d.mode === "existing") return Boolean(d.pickedDir);
    if (d.mode === "path") return Boolean(d.pathInput.value.trim());
    return true;
  }

  function refreshSubmit() {
    if (addDialog?.step === 1) addDialog.submit.disabled = !addSubmittable();
  }

  function setDialogBusy(nextBusy) {
    if (!addDialog || addDialog.step !== 1) return;
    const d = addDialog;
    d.dialogBusy = nextBusy;
    d.input.disabled = nextBusy;
    d.pathInput.disabled = nextBusy;
    d.cancel.disabled = nextBusy;
    for (const button of d.modeButtons.values()) button.disabled = nextBusy;
    if (d.pick) d.pick.disabled = nextBusy;
    refreshSubmit();
    d.submit.replaceChildren(nextBusy
      ? (d.mode === "create" ? L("创建中…", "Creating…") : L("关联中…", "Linking…"))
      : L("下一步", "Continue"));
  }

  function setDialogError(message) {
    if (!addDialog) return;
    const { errorEl } = addDialog;
    errorEl.textContent = message || "";
    errorEl.hidden = !message;
  }

  function closeAddDialog() {
    if (!addDialog || addDialog.dialogBusy) return;
    const { dialog, session, account, pollTimer } = addDialog;
    if (pollTimer && typeof clearTimeout === "function") clearTimeout(pollTimer);
    addDialog = null;
    if (session != null) {
      closeTerminal(session);
    }
    if (dialog.open && globalThis.ANMotion?.dialogClose) globalThis.ANMotion.dialogClose(dialog, () => dialog.remove());
    else { if (dialog.open) dialog.close(); dialog.remove(); }
    if (account) {
      void readState(account.id, true);
      window.dispatchEvent(new CustomEvent("agentnave:accounts-changed", { detail: { account } }));
    }
  }

  async function enterWizardLoginStep(account) {
    if (!addDialog) return;
    addDialog.step = 2;
    addDialog.account = account;
    addDialog.dialogBusy = false;
    addDialog.dialog.className = "upd account-add-dialog is-login-step";
    addDialog.step1Badge.className = "account-wizard-step is-done";
    addDialog.step2Badge.className = "account-wizard-step is-active";

    const statusBox = el("div", { className: "account-wizard-status" });
    const frameSlot = el("div", { className: "account-wizard-frame-slot" });
    const finishBtn = el("button", {
      type: "button",
      dataset: { focusKey: `${PROVIDER}/accounts/wizard-finish` },
      onClick: closeAddDialog,
    }, L("稍后登录", "Sign in later"));

    addDialog.statusBox = statusBox;
    addDialog.finishBtn = finishBtn;
    addDialog.stepBody.replaceChildren(...[statusBox, loginHint(account.provider), frameSlot].filter(Boolean));
    addDialog.footer.replaceChildren(finishBtn);
    setDialogError("");
    renderWizardStatus();

    try {
      const data = await post("/app/accounts/login", { id: account.id, cols: 96, rows: 22 });
      // The wizard was closed while the terminal was starting: nothing shows it, so it ends here.
      if (!addDialog || addDialog.account?.id !== account.id) {
        closeTerminal(data.session);
        return;
      }
      addDialog.session = data.session;
      frameSlot.replaceChildren(createLoginFrame(data.session, account.label));
      scheduleWizardPoll(account.id);
    } catch (error) {
      if (!addDialog || addDialog.account?.id !== account.id) return;
      setDialogError(`${L("无法打开登录终端：", "Could not open the sign-in terminal: ")}${error.message}`);
    }
    void readState(account.id, true);
  }

  async function createFromDialog() {
    if (!addDialog || addDialog.step !== 1 || addDialog.dialogBusy || busy || !addSubmittable()) return;
    const { mode } = addDialog;
    const label = addDialog.input.value.trim();
    const { cleanProvider } = addDialog;
    const request = cleanProvider ? ["/app/accounts/create-clean", { provider: cleanProvider, label, shares: addDialog.shares || null }]
      : mode === "create" ? ["/app/accounts/create", { label }]
        : ["/app/accounts/link", { label, dir: mode === "existing" ? addDialog.pickedDir : addDialog.pathInput.value.trim() }];
    setDialogError("");
    setDialogBusy(true);
    let created;
    try {
      created = await post(...request);
    } catch (error) {
      setDialogBusy(false);
      setDialogError(`${mode === "create" ? L("新建失败：", "Could not create: ") : L("关联失败：", "Could not link: ")}${error.message}`);
      addDialog?.input.focus?.();
      return;
    }
    take(created);
    sync(created);
    S.selectedMember = `cli:${cleanProvider || PROVIDER}`;
    expandedAccountId = created.account.id;
    removing = null;
    S.renderCards();
    if (mode !== "create") {
      // A folder that is already signed in needs no sign-in step.
      await readState(created.account.id, true);
      if (addDialog && states.get(created.account.id)?.state?.logged_in) {
        addDialog.dialogBusy = false;
        closeAddDialog();
        return;
      }
    }
    await enterWizardLoginStep(created.account);
  }

  // ------------------------------------------------------------------ add dialog, step 1 fields
  const ADD_MODES = () => [
    ["create", L("新建", "New")],
    ["existing", L("已有目录", "Existing")],
    ["path", L("填写路径", "Path")],
  ];

  function candidateText(item) {
    const state = item.state || {};
    if (state.error) return L("无法读取状态", "Status unavailable");
    if (!state.logged_in) return L("未登录", "Not signed in");
    return maskEmail(state.email) || L("已登录", "Signed in");
  }

  // The folders found in the home folder, as a drop-down below its label.
  function candidatePicker(d) {
    const list = d.candidates?.list || [];
    const placeholder = d.candidates?.loading ? L("读取中…", "Reading…")
      : list.length ? L("选择目录", "Choose a folder") : L("没有可关联的目录", "No folder to link");
    const pick = el("select", {
      id: "account-add-pick",
      disabled: !list.length,
      dataset: { focusKey: `${PROVIDER}/accounts/pick` },
      onChange: (event) => {
        d.pickedDir = event.target.value;
        setDialogError("");
        refreshSubmit();
      },
    },
    el("option", { value: "", selected: !d.pickedDir }, placeholder),
    ...list.map((item) => el("option", { value: item.dir, selected: item.dir === d.pickedDir }, `${item.name} · ${candidateText(item)}`)));
    d.pick = pick;
    return pick;
  }

  function renderAddExtra() {
    const d = addDialog;
    if (!d || d.step !== 1) return;
    d.pick = null;
    if (d.mode === "path") {
      d.extra.replaceChildren(el("label", { htmlFor: "account-add-path" }, L("目录路径", "Folder path")), d.pathInput);
    } else if (d.mode === "existing") {
      d.extra.replaceChildren(el("label", { htmlFor: "account-add-pick" }, L("目录", "Folder")), candidatePicker(d));
    }
    refreshSubmit();
  }

  async function loadCandidates(d) {
    if (d.candidates) return;
    d.candidates = { loading: true };
    renderAddExtra();
    let failure = "";
    try {
      const data = await (await fetch("/app/accounts/discover", { cache: "no-store" })).json();
      failure = data.error || "";
      // A failed read is not kept, so choosing this mode again retries it.
      d.candidates = failure ? null : { list: data.candidates || [] };
    } catch (error) {
      failure = String(error?.message || error);
      d.candidates = null;
    }
    if (addDialog !== d || d.step !== 1 || d.mode !== "existing") return;
    if (failure) setDialogError(`${L("无法读取目录：", "Could not read folders: ")}${failure}`);
    renderAddExtra();
  }

  function setAddMode(mode) {
    const d = addDialog;
    if (!d || d.step !== 1 || d.dialogBusy || d.mode === mode) return;
    d.mode = mode;
    for (const [id, button] of d.modeButtons) {
      button.className = `segment-btn${id === mode ? " active" : ""}`;
      button.setAttribute("aria-checked", String(id === mode));
    }
    setDialogError("");
    d.form.replaceChildren(d.modeControl, d.nameField, ...(mode === "create" ? [] : [d.extra]));
    renderAddExtra();
    if (mode === "existing") void loadCandidates(d);
  }

  // `cleanProvider` names the CLI of a new clean account; without it the dialog adds a named account.
  function openAddDialog(cleanProvider = null) {
    if (busy || S.accountsError) return;
    if (addDialog) return;
    const step1Badge = el("span", { className: "account-wizard-step is-active" },
      el("span", { className: "account-wizard-num" }, "1"),
      cleanProvider ? L("环境", "Environment") : L("账号", "Account"));
    const step2Badge = el("span", { className: "account-wizard-step" },
      el("span", { className: "account-wizard-num" }, "2"),
      L("登录", "Sign in"));
    const steps = el("div", { className: "account-wizard-steps", "aria-hidden": "true" }, step1Badge, step2Badge);

    const input = el("input", {
      id: "account-add-name",
      type: "text",
      maxlength: "40",
      spellcheck: "false",
      autocorrect: "off",
      autocapitalize: "off",
      autocomplete: "off",
      placeholder: L("例如：工作、个人", "e.g. Work, Personal"),
      dataset: { focusKey: `${cleanProvider || PROVIDER}/accounts/new` },
      onInput: () => {
        setDialogError("");
        refreshSubmit();
      },
    });
    const pathInput = el("input", {
      id: "account-add-path",
      type: "text",
      maxlength: "1024",
      spellcheck: "false",
      placeholder: "~/.claude_personal",
      dataset: { focusKey: `${PROVIDER}/accounts/path` },
      onInput: () => {
        setDialogError("");
        refreshSubmit();
      },
    });
    const modeControl = el("div", { className: "segment-control", role: "radiogroup", "aria-label": L("添加方式", "How to add") });
    const modeButtons = new Map(ADD_MODES().map(([id, text]) => {
      const button = el("button", {
        type: "button",
        role: "radio",
        className: `segment-btn${id === "create" ? " active" : ""}`,
        "aria-checked": String(id === "create"),
        dataset: { focusKey: `${PROVIDER}/accounts/mode-${id}` },
        onClick: () => setAddMode(id),
      }, text);
      modeControl.appendChild(button);
      return [id, button];
    }));
    const nameField = el("div", { className: "account-add-field" },
      el("label", { htmlFor: "account-add-name" }, L("显示名", "Display name")),
      input);
    const extra = el("div", { className: "account-add-field" });
    // A clean account spends the quota of one account of its CLI: the default one unless chosen.
    const sharable = cleanProvider ? (S.accounts || []).filter((account) => account.provider === cleanProvider) : [];
    const reuseNote = cleanProvider ? el("p", { className: "account-add-note account-reuse-note", hidden: true }) : null;
    const syncReuseNote = (sharesValue = "") => {
      if (!reuseNote || !cleanProvider) return;
      const sameSource = (S.clean || []).filter((account) => account.provider === cleanProvider && (account.shares || "") === (sharesValue || ""));
      if (!sameSource.length) {
        reuseNote.hidden = true;
        reuseNote.textContent = "";
        return;
      }
      const names = sameSource.map((account) => account.label).join(L("、", ", "));
      reuseNote.textContent = L(
        `该原账号已有独立运行环境（${names}），多位专业员工可直接复用，无需重复添加。`,
        `This origin account already has an isolated environment (${names}); multiple specialists can reuse it without adding another.`,
      );
      reuseNote.hidden = false;
    };
    const sharesField = sharable.length ? el("div", { className: "account-add-field" },
      el("label", { htmlFor: "account-add-shares" }, L("共用额度的账号", "Shares quota with")),
      el("select", {
        id: "account-add-shares",
        dataset: { focusKey: `${cleanProvider}/accounts/shares` },
        onChange: (event) => {
          if (addDialog) addDialog.shares = event.target.value;
          syncReuseNote(event.target.value);
        },
      },
      el("option", { value: "", selected: true }, S.defaultLabels?.[cleanProvider] || L("默认账号", "Default account")),
      ...sharable.map((account) => el("option", { value: account.id }, account.label)))) : null;
    syncReuseNote("");
    const agyNote = cleanProvider === "antigravity"
      ? el("p", { className: "account-add-note" }, L("只能登录和平时同一个 Google 账号", "Sign in with the same Google account you normally use"))
      : null;
    const form = el("form", {
      id: "account-add-form",
      className: "account-add-form",
      onSubmit: (event) => {
        event.preventDefault();
        void createFromDialog();
      },
    }, ...(cleanProvider ? [] : [modeControl]), nameField, ...[sharesField, reuseNote, agyNote].filter(Boolean));
    const stepBody = el("div", { className: "account-wizard-body" }, form);
    const errorEl = el("p", { className: "member-error account-add-error", role: "status", hidden: true });
    const cancel = el("button", {
      type: "button",
      onClick: closeAddDialog,
    }, L("取消", "Cancel"));
    const submit = el("button", {
      type: "submit",
      form: "account-add-form",
      className: "primary",
      disabled: true,
      dataset: { focusKey: `${cleanProvider || PROVIDER}/accounts/create` },
    }, L("下一步", "Continue"));
    const footer = el("div", { className: "upd-row" }, cancel, submit);
    const dialog = el("dialog", {
      className: "upd account-add-dialog",
      "aria-labelledby": "account-add-title",
    },
    el("h2", { id: "account-add-title", className: "upd-title" },
      cleanProvider ? L("添加独立运行环境", "Add isolated environment") : L("添加账号", "Add account")),
    steps,
    stepBody,
    errorEl,
    footer);
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      closeAddDialog();
    });
    addDialog = {
      dialog, step: 1, input, submit, cancel, stepBody, footer, errorEl,
      step1Badge, step2Badge, dialogBusy: false, account: null, session: null,
      statusBox: null, finishBtn: null, pollTimer: null,
      mode: "create", form, modeControl, modeButtons, nameField, extra, pathInput,
      candidates: null, pickedDir: "", pick: null, cleanProvider, shares: "",
    };
    document.body.appendChild(dialog);
    dialog.showModal();
    globalThis.ANMotion?.dialogEnter?.(dialog);
    input.focus?.({ preventScroll: true });
  }

  // ------------------------------------------------------------------ Claude detail accounts group
  // Only Claude's list flags its CLI; a clean account's name is saved on Enter or leaving the field.
  function accountHasDirty() {
    if (!renameDraft || providerOf(renameDraft.id) !== PROVIDER) return false;
    const account = allAccounts().find((a) => a.id === renameDraft.id);
    if (!account) return false;
    const trimmed = renameDraft.value.trim();
    return Boolean(trimmed) && trimmed !== account.label;
  }

  function accountHasError() {
    if (S.accountsError) return true;
    // An emptied default account name is no error: it goes back to its plain name.
    if (!renameDraft || renameDraft.id === DEFAULT_ID || providerOf(renameDraft.id) !== PROVIDER) return false;
    return renameDraft.value.trim() === "";
  }

  function clearAccountPending() {
    removing = null;
  }

  function confirmRemoval(account) {
    const folder = account.managed
      ? el("label", { className: "account-delete" },
        el("input", {
          type: "checkbox", checked: removing.deleteDir, dataset: { focusKey: `${account.provider || PROVIDER}/accounts/${account.id}/delete-dir` },
          onChange: (event) => { removing = { ...removing, deleteDir: event.target.checked }; S.renderCards(); },
        }), L("同时删除账号目录（登录和聊天记录一并删除）", "Also delete the account folder (sign-in and chats)"))
      : null;
    return el("div", { className: "disable-confirm", role: "group", "aria-label": L(`确认移除 ${account.label}`, `Confirm removing ${account.label}`) },
      el("p", {}, L(`移除“${account.label}”后不再用它派活，账号目录里的登录和聊天记录保留。`, `After removing “${account.label}” it is no longer used for dispatching; the sign-in and chats in its folder stay.`)),
      folder,
      el("div", { className: "btn-group" },
        el("button", { type: "button", disabled: busy, onClick: () => { removing = null; S.renderCards(); } }, L("保留", "Keep")),
        el("button", {
          type: "button", className: "danger", disabled: busy, dataset: { focusKey: `${account.provider || PROVIDER}/accounts/${account.id}/confirm-remove` },
          onClick: () => void remove(account),
        }, removing.deleteDir ? L("移除并删除目录", "Remove and delete folder") : L("确认移除", "Remove"))));
  }

  function renderAddAccountButton(cleanProvider = null) {
    return el("button", {
      type: "button",
      className: "accounts-add-btn",
      disabled: busy || Boolean(S.accountsError),
      dataset: { focusKey: `${cleanProvider || PROVIDER}/accounts/${cleanProvider ? "add-clean" : "add"}` },
      onClick: () => openAddDialog(cleanProvider),
    }, cleanProvider ? L("添加独立运行环境", "Add isolated environment") : L("添加账号", "Add account"));
  }

  function renderAccountItem(account) {
    const expanded = expandedAccountId === account.id;
    const status = accountListStatus(account);
    const toggle = el("button", {
      type: "button",
      className: "account-item-toggle",
      "aria-expanded": String(expanded),
      dataset: {
        focusKey: `${account.provider || PROVIDER}/accounts/${account.id}/toggle`,
        account: account.id,
      },
      onClick: () => {
        if (expanded) {
          expandedAccountId = null;
          if (removing?.id === account.id) removing = null;
        } else {
          expandedAccountId = account.id;
          removing = null;
        }
        S.renderCards();
      },
    },
    el("span", { className: "account-item-name", title: account.label }, account.label),
    el("span", { className: "account-item-meta" },
      status ? el("span", { className: `member-status-dot tone-${status.tone}`, "aria-hidden": "true" }) : null,
      status ? el("span", { className: "account-item-status", title: status.text }, status.text) : null,
      el("span", { className: "cli-chevron account-item-chevron", "aria-hidden": "true" })));

    if (!expanded) {
      return el("div", { className: "account-item", dataset: { account: account.id } }, toggle);
    }

    const signedIn = states.get(account.id)?.state?.logged_in;
    const loginBtn = el("button", {
      type: "button",
      className: "member-toggle account-action-login",
      disabled: busy,
      dataset: { focusKey: `${account.provider || PROVIDER}/accounts/${account.id}/login` },
      onClick: () => void act(() => startLogin(account), L("无法打开登录终端：", "Could not open the sign-in terminal: ")),
    }, signedIn ? L("重新登录", "Sign in again") : L("登录", "Sign in"));

    const statusRow = el("div", { className: "account-field-row" },
      el("span", { className: "account-field-label" }, L("登录状态", "Sign-in status")),
      el("div", { className: "account-detail-status" },
        tellsState(account.id) ? statusLine(account.id, `${account.provider || PROVIDER}/accounts/${account.id}/email`) : null,
        loginBtn));

    const nameRow = labelRow(account);
    if (account.isDefault) {
      return el("div", { className: "account-item is-expanded is-default", dataset: { account: account.id } },
        toggle,
        el("div", { className: "account-item-body" }, nameRow, statusRow));
    }

    const isClean = (S.clean || []).some((item) => item.id === account.id);
    const sharesLabel = isClean
      ? ((account.shares && (S.accounts || []).find((a) => a.id === account.shares)?.label)
        || S.defaultLabels?.[account.provider || PROVIDER]
        || L("默认账号", "Default account"))
      : null;
    const sharesRow = sharesLabel ? el("div", { className: "account-field-row" },
      el("span", { className: "account-field-label" }, L("共用额度", "Shares quota")),
      el("div", { className: "account-field-control member-muted" }, sharesLabel)) : null;

    const removeBtn = el("button", {
      type: "button",
      className: "member-toggle account-action-remove",
      disabled: busy || removing !== null,
      dataset: { focusKey: `${account.provider || PROVIDER}/accounts/${account.id}/remove` },
      onClick: () => { removing = { id: account.id, deleteDir: false }; S.renderCards(); },
    }, L("移除", "Remove"));

    const body = el("div", { className: "account-item-body" },
      nameRow,
      sharesRow,
      statusRow,
      removing?.id === account.id ? confirmRemoval(account) : null,
      el("div", { className: "account-item-actions" }, removeBtn));

    return el("div", { className: "account-item is-expanded", dataset: { account: account.id } }, toggle, body);
  }

  // The display name field; a default account's stays empty until named, showing its plain name.
  function labelRow(account) {
    const saved = account.isDefault ? account.custom : account.label;
    const inputId = `account-label-${account.provider || PROVIDER}-${account.id}`;
    const value = renameDraft?.id === account.id && renameDraft.provider === account.provider ? renameDraft.value : saved;
    const nameInput = el("input", {
      id: inputId,
      type: "text",
      className: "account-detail-input",
      maxlength: "40",
      spellcheck: "false",
      autocorrect: "off",
      autocapitalize: "off",
      autocomplete: "off",
      value,
      placeholder: account.isDefault ? L("默认", "Default") : null,
      disabled: busy,
      dataset: { focusKey: `${account.provider || PROVIDER}/accounts/${account.id}/label-input` },
      onInput: (event) => {
        renameDraft = { id: account.id, provider: account.provider, value: event.target.value };
        S.refreshClaudeFlags?.();
      },
      onKeydown: (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          void commitRename(account, event.target);
        } else if (event.key === "Escape") {
          event.preventDefault();
          renameDraft = null;
          event.target.value = saved;
          S.refreshClaudeFlags?.();
          event.target.blur?.();
        }
      },
      onBlur: (event) => { void commitRename(account, event.target, true); },
    });
    return el("div", { className: "account-field-row" },
      el("label", { className: "account-field-label", htmlFor: inputId }, L("显示名", "Display name")),
      el("div", { className: "account-field-control" }, nameInput));
  }

  // A CLI's default account as a row: its given name, or its plain one.
  function defaultAccount(provider) {
    const custom = S.defaultLabels?.[provider] || "";
    return { id: DEFAULT_ID, provider, label: custom || L("默认", "Default"), custom, isDefault: true };
  }

  // An expanded row or open removal of an account that is gone closes.
  function dropStale() {
    const accounts = allAccounts();
    if (expandedAccountId && expandedAccountId !== DEFAULT_ID && !accounts.some((account) => account.id === expandedAccountId)) {
      expandedAccountId = null;
    }
    if (removing && !accounts.some((account) => account.id === removing.id)) {
      removing = null;
    }
  }

  function renderClaudeAccountsSection() {
    const accounts = S.accounts || [];
    dropStale();
    const items = [
      defaultAccount(PROVIDER),
      ...accounts,
    ];
    return el("div", { className: "s-row claude-accounts-row" },
      el("span", { className: "s-label" }, L("账号", "Accounts")),
      el("div", { className: "accounts-group" },
        el("div", { className: "accounts-list" }, ...items.map(renderAccountItem)),
        el("div", { className: "accounts-group-actions" }, renderAddAccountButton())));
  }

  // The clean accounts of one CLI, in a row of their own below its other settings.
  function renderCleanAccountsSection(provider) {
    if (!(S.cleanProviders || []).includes(provider)) return null;
    dropStale();
    const cleans = (S.clean || []).filter((account) => account.provider === provider);
    const bySource = new Map();
    for (const account of cleans) {
      const key = account.shares || "";
      bySource.set(key, (bySource.get(key) || 0) + 1);
    }
    const hasAmbiguity = [...bySource.values()].some((count) => count > 1);
    const ambiguityNote = hasAmbiguity ? el("p", { className: "account-add-note account-clean-warn" }, L(
      "同源存在多个独立环境，派发前需在工位中明确指定。",
      "Multiple isolated environments share one origin account; specify one explicitly in a seat before dispatching.",
    )) : null;
    const defaultRow = provider === PROVIDER ? null : el("div", { className: "s-row claude-accounts-row", dataset: { kind: "default" } },
      el("span", { className: "s-label" }, L("默认账号", "Default account")),
      el("div", { className: "accounts-group" }, labelRow(defaultAccount(provider))));
    return [defaultRow, el("div", { className: "s-row claude-accounts-row", dataset: { kind: "clean" } },
      el("span", { className: "s-label" }, L("独立运行环境", "Isolated environments")),
      el("div", { className: "accounts-group" },
        cleans.length ? el("div", { className: "accounts-list" }, ...cleans.map(renderAccountItem)) : null,
        ambiguityNote,
        el("div", { className: "accounts-group-actions" }, renderAddAccountButton(provider))))];
  }

  Object.assign(S, {
    renderClaudeAccountsSection,
    renderCleanAccountsSection,
    renderClaudeTopStatus,
    claudeDefaultListStatus,
    accountHasDirty,
    accountHasError,
    clearAccountPending,
    accountListStatus,
    openAddDialog,
  });
  S.share({
    expandedAccountId: [() => expandedAccountId, (v) => { expandedAccountId = v; }],
  });
}
