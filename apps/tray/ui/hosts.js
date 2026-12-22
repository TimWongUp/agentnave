"use strict";
{
"use strict";
// Host integration state and per-host detail helpers for Settings -> Apps.
// Pure DOM construction (h() = createElement/textContent), no innerHTML, no inline style.
// Data comes from GET /app/hosts; every write is a POST with X-AgentNave-Action (AN.post).
const { h, $, load, post, installService, relTime, L } = AN;
const { copyAct, sameCopy, cliCopyAction, cliCopyCwd, copyConfirmState, stopCopy } = AN.hostCopies;


const STATUS = {
  available: [L("未接入", "Not connected"), "info"],
  connected: [L("已接入", "Connected"), "ok"],
  needs_attention: [L("需要处理", "Needs attention"), "warn"],
  orphaned: [L("已卸载但仍有条目", "Uninstalled (entry remains)"), "idle"],
};
const ENTRY = { agentnave: "AgentNave", other: L("自定义命令", "Custom command") };

const S = {
  data: null,
  appVersion: "",
  busy: new Map(), // host id -> "connect" | "remove"
  confirm: null, // host id whose removal is being confirmed
  copyConfirm: null, // {id, kind, pid?, since?, terminal?, cwd?} of the copy whose stop/restart is being confirmed
  detailOpen: new Set(), // host ids whose per-entry "接入详情" fold inside Advanced is open
  othersOpen: false, // the uninstalled apps fold
  localErr: new Map(), // host id -> message when a request itself failed
  newIds: new Set(),
  seen: new Set(),
  firstRun: false, // nothing was ever seen: no per-host "新检测到" badges, the callout covers it
  refreshing: false,
  batch: false,
  install: { busy: false, error: null },
  focus: null, // {id, act} restored after a re-render
  updateKey: null,
  hostCli: null, // { choices, bosses } from GET /app/orchestration: what each boss does with its own CLI
  updating: false,
  refreshResult: "",
};

// ---------------------------------------------------------------- small helpers
// Group multi-row host entries under their product app key (split.rs + WorkBuddy -> CodeBuddy).
function appKeyOfHost(host) {
  const id = String(host?.id || "");
  const boss = host?.boss || (id === "claude-desktop" ? "claude" : id.split("@")[0]);
  return boss === "workbuddy" ? "codebuddy" : boss;
}
const say = (text, bad = false) => {
  const notice = $("notice");
  if (!notice) return;
  notice.textContent = text;
  notice.classList.toggle("error", bad);
};
const shortPath = (p) =>
  String(p || "").replace(/^(\/Users|\/home)\/[^/]+|^[A-Za-z]:\\Users\\[^\\/]+/, "~");
const reloadPending = (host) => ["required", "unverified"].includes(host.reload?.state);
function showHost(match) {
  const host = S.data?.hosts?.find(match);
  if (!host) return;
  AN.settings?.openAppByHost?.(host);
}
function copyButton(text, label = L("复制", "Copy")) {
  const b = h(
    "button.link-btn",
    { type: "button", "aria-label": L(`${label}：${shortPath(text)}`, `${label}: ${shortPath(text)}`) },
    label,
  );
  b.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      b.textContent = L("复制失败", "Copy failed");
      setTimeout(() => (b.textContent = label), 1600);
      return;
    }
    b.textContent = L("已复制", "Copied");
    setTimeout(() => (b.textContent = label), 1600);
  });
  return b;
}
// "~/.gemini/config/" truncates in the middle of the directory part; the file name never does.
// Windows paths split at their last backslash too, or the whole path would be the file name.
function pathRow(full, copy = true) {
  const short = shortPath(full);
  const i = Math.max(short.lastIndexOf("/"), short.lastIndexOf("\\"));
  return h(
    "span.pathrow",
    {},
    h(
      "code.path",
      { title: full },
      h("span.p-dir", {}, short.slice(0, i + 1)),
      h("span.p-file", {}, short.slice(i + 1)),
    ),
    copy && copyButton(full),
  );
}
function sourceText(s) {
  if (s === "path") return L("在 PATH 中找到可执行文件", "Executable found in PATH");
  if (s === "config") return L("只在配置里发现条目", "Entry found in config only");
  if (s === "store") return L("应用商店", "App store");
  if (s === "package") return L("系统软件包", "System package");
  if (s === "app") return L("应用包", "App bundle");
  if (s === "t3") return L("T3 Code 配置目录", "T3 Code profile directory");
  return s?.startsWith("/") ? L(`应用：${s}`, `App: ${s}`) : s || "—";
}
const spinBtn = (label, cls = "") =>
  h(
    "button" + cls + ".pending",
    { type: "button", disabled: true },
    h("i.spin", { "aria-hidden": "true" }),
    label,
  );
function button(label, cls, act, onClick, disabled) {
  const b = h(
    "button" + cls,
    { type: "button", "data-act": act, disabled: disabled || null },
    label,
  );
  b.addEventListener("click", onClick);
  return b;
}

// ---------------------------------------------------------------- seen ("新检测到")
const store = (() => {
  try {
    return localStorage;
  } catch {
    return null;
  }
})();
const seenKey = "agentnave.hosts.seen";
function loadSeen() {
  try {
    const v = JSON.parse(store.getItem(seenKey) || "null");
    if (Array.isArray(v)) return new Set(v);
  } catch {
    /* fall through */
  }
  return new Set();
}
const saveSeen = () => {
  try {
    store.setItem(seenKey, JSON.stringify([...S.seen]));
  } catch {
    /* ignore */
  }
};
function markSeen(ids) {
  for (const id of ids) { const host = S.data.hosts.find((item) => item.id === id); S.seen.add(`${id}@${host?.first_seen || ""}`); }
  saveSeen();
}

// ---------------------------------------------------------------- data
function setData(data) {
  S.data = data;
  // A confirmation for a copy that has since gone never renders, and would hold every refresh.
  const pending = S.copyConfirm;
  const host = pending && data.hosts.find((x) => x.id === pending.id);
  const hasCopy =
    host &&
    ((["required", "unverified"].includes(host.reload?.state) &&
      (host.reload.copies || []).some((copy) => sameCopy(copy, pending))) ||
      (host.fault?.copies || []).some((copy) => sameCopy(copy, pending)));
  if (pending && !(hasCopy && copyAction(host, pending))) S.copyConfirm = null;
  S.newIds = new Set(
    data.hosts
      .filter((x) => x.status === "available" && !S.seen.has(`${x.id}@${x.first_seen || ""}`))
      .map((x) => x.id),
  );
  renderAll();
}
let reloadSeq = 0;
let pendingForce = false;
let selectActive = null;
let selectActiveUntil = 0;
const connectingApps = new Map(); // appKey -> in-flight connect count (locks that app's switch until synced).
const isAppConnecting = (appKey) => Boolean(appKey && (connectingApps.get(appKey) || 0) > 0);

if (typeof window?.addEventListener === "function") {
  window.addEventListener("blur", () => { selectActive = null; selectActiveUntil = 0; });
}

function isTextInput(el) {
  if (!el) return false;
  const tag = String(el.tagName || "").toUpperCase();
  if (tag === "TEXTAREA") return true;
  if (tag === "INPUT") {
    const type = String(el.type || el.getAttribute?.("type") || "text").toLowerCase();
    return !["checkbox", "radio", "button", "submit", "reset"].includes(type);
  }
  return Boolean(el.closest?.("#pane-apps textarea, .account-detail-input"));
}
function isPollIdle() {
  if (AN.settings?.isPointerPressed?.() || S.busy.size || S.confirm || S.copyConfirm) return false;
  if (AN.settings?.busy || AN.settings?.hasToggling?.() || AN.settings?.accountHasDirty?.()) return false;
  const active = document.activeElement;
  if (isTextInput(active)) return false;
  if (active && active === selectActive && Date.now() < selectActiveUntil) return false;
  return true;
}
function applyReload(next, roles, force = false) {
  const dataChanged = JSON.stringify(next) !== JSON.stringify(S.data);
  const rolesChanged = JSON.stringify(roles) !== JSON.stringify(S.hostCli);
  S.hostCli = roles;
  if (dataChanged) setData(next);
  else if (rolesChanged || force) renderAll();
}
// GET /app/hosts and /app/orchestration wait on Rust `self.hosts` Mutex:
// reload-copy holds it up to 30s (hosts/reopen.rs:175), refresh shell probe up to 3s (hosts/roots.rs:105).
// 35s clears legitimate lock contention without letting a wedged read hold connect locks forever.
const DEFAULT_READ_TIMEOUT_MS = 35000;
const readTimeoutMs = () => AN.hosts?.readTimeoutMs ?? DEFAULT_READ_TIMEOUT_MS;

async function reload(force = false) {
  if (force) pendingForce = true;
  const seq = ++reloadSeq;
  try {
    const [next, roles] = await Promise.all([load("/app/hosts", { timeoutMs: readTimeoutMs() }), loadHostCli()]);
    if (seq !== reloadSeq) return;
    const mustApply = force || pendingForce;
    pendingForce = false;
    if (mustApply || isPollIdle()) applyReload(next, roles, mustApply);
  } catch {
    if (seq === reloadSeq) {
      const mustApply = force || pendingForce;
      pendingForce = false;
      if (mustApply) renderAll();
    }
  }
}
// A file that cannot be read shows no choice rather than a wrong one; a transient timeout keeps previous choices.
async function loadHostCli() {
  try {
    const roles = await load("/app/orchestration", { timeoutMs: readTimeoutMs() });
    return roles.error ? null : { choices: roles.document.host_cli || {}, bosses: roles.bosses || [] };
  } catch (err) {
    return err?.timedOut ? S.hostCli : null;
  }
}
async function run(id, kind, request) {
  S.busy.set(id, kind);
  S.confirm = null;
  S.copyConfirm = null;
  S.localErr.delete(id);
  renderAll();
  let result = null;
  try {
    result = await request();
  } catch (e) {
    S.localErr.set(
      id,
      L(`请求没有完成（${e.message || "未知错误"}），请刷新核对实际状态。`, `Request did not complete (${e.message || "Unknown error"}); refresh to check actual status.`),
    );
  }
  S.busy.delete(id);
  if (result) say(result.message, !result.ok);
  else renderAll();
  await reload(true);
  return result;
}
async function ensureServiceInstalled() {
  if (S.data?.service?.installed) return true;
  await installSvc();
  return Boolean(S.data?.service?.installed);
}
async function connect(host) {
  const appKey = appKeyOfHost(host);
  if (AN.settings?.isProviderToggling?.(appKey)) return null;
  connectingApps.set(appKey, (connectingApps.get(appKey) || 0) + 1);
  renderAll();
  try {
    if (!S.data?.service?.installed) {
      const ok = await ensureServiceInstalled();
      if (!ok) return null;
    }
    const r = await run(host.id, "connect", () => post("/app/hosts/connect", { id: host.id }));
    if (r?.ok) {
      markSeen([host.id]);
      renderAll();
      await AN.settings?.syncHosts?.({ awaitInFlight: true });
    }
    return r;
  } finally {
    const left = (connectingApps.get(appKey) || 1) - 1;
    if (left <= 0) connectingApps.delete(appKey);
    else connectingApps.set(appKey, left);
    renderAll();
  }
}
const removeEntry = (host) =>
  run(host.id, "remove", () => post("/app/hosts/remove", { id: host.id }));
const reloadCopy = (host, kind) =>
  run(host.id, `copy-${kind}`, () => post("/app/hosts/reload-copy", { id: host.id, kind })).then((r) => {
    if (r && !r.ok) {
      S.localErr.set(host.id, r.message);
      renderAll();
    }
    return r;
  });
async function refreshAll() {
  S.refreshing = true;
  renderAll();
  const before = new Map((S.data?.hosts || []).map((x) => [x.id, x.last_action?.at]));
  let ok = false;
  try {
    const next = await post("/app/hosts/refresh");
    S.data = {
      service: next.service,
      hosts: next.hosts,
      absent: next.absent,
      backups: next.backups,
    };
    const added = next.hosts
      .filter((x) => !before.has(x.id))
      .map((x) => x.label);
    const touched = next.hosts.filter(
      (x) => before.has(x.id) && x.last_action?.at !== before.get(x.id),
    ).length;
    const parts = [
      added.length && L(`发现 ${added.join("、")}`, `found ${added.join(", ")}`),
      touched && L(`更新了 ${touched} 个应用的条目或 Skill`, `updated entries or Skills for ${touched} ${touched === 1 ? "app" : "apps"}`),
    ].filter(Boolean);
    S.refreshResult = parts.length ? L(`检测完成：${parts.join("，")}。`, `Detection complete: ${parts.join(", ")}.`) : L("检测完成，没有变化。", "Detection complete, no changes.");
    say(S.refreshResult);
    ok = true;
  } catch (e) {
    S.refreshResult = L(`刷新检测失败：${e.message || "未知错误"}`, `Refresh detection failed: ${e.message || "Unknown error"}`);
    say(S.refreshResult, true);
  }
  S.refreshing = false;
  if (ok) {
    setData(S.data);
    void reload(true);
  } else {
    renderAll();
  }
}
async function installSvc() {
  S.install = { busy: true, error: null };
  renderAll();
  try {
    await installService();
    say(L("本机服务已安装。", "Local service installed."));
  } catch (e) {
    S.install.error = e.message || L("安装失败，请重试。", "Installation failed. Please try again.");
  }
  S.install.busy = false;
  await reload(true);
  renderAll();
  window.dispatchEvent(new CustomEvent("agentnave:service-installed"));
}
async function connectAll(ids) {
  const lockedKeys = [];
  const targetIds = [];
  for (const id of ids) {
    const host = S.data?.hosts?.find((x) => x.id === id);
    if (!host) continue;
    const appKey = appKeyOfHost(host);
    if (AN.settings?.isProviderToggling?.(appKey)) continue;
    targetIds.push(id);
    if (!lockedKeys.includes(appKey)) lockedKeys.push(appKey);
  }
  S.batch = true;
  for (const appKey of lockedKeys) {
    connectingApps.set(appKey, (connectingApps.get(appKey) || 0) + 1);
  }
  renderAll();
  try {
    if (!S.data?.service?.installed) {
      const ok = await ensureServiceInstalled();
      if (!ok) return;
    }
    for (const id of targetIds) {
      const host = S.data?.hosts?.find((x) => x.id === id);
      if (!host || AN.settings?.isProviderToggling?.(appKeyOfHost(host))) continue;
      await connect(host);
    }
  } finally {
    for (const appKey of lockedKeys) {
      const left = (connectingApps.get(appKey) || 1) - 1;
      if (left <= 0) connectingApps.delete(appKey);
      else connectingApps.set(appKey, left);
    }
    S.batch = false;
    renderAll();
  }
}

// ---------------------------------------------------------------- page chrome
function renderBanner() {
  const el = $("svc-banner");
  if (!el || !S.data) return;
  const svc = S.data.service;
  el.hidden = false;
  el.className = "s-alert is-warn";
  el.setAttribute("role", "status");
  if (S.install.busy) {
    el.classList.replace("is-warn", "is-run");
    el.replaceChildren(
      h(
        "div.s-alert-body",
        {},
        h("strong", {}, L("正在安装本机服务…", "Installing local service…")),
        h("p", {}, L("从 GitHub 安装，约需一分钟。可以先看看下面检测到的应用。", "Installing from GitHub (~1 min). You can check the detected apps below in the meantime.")),
      ),
      h("div.s-alert-actions", {}, spinBtn(L("安装中…", "Installing…"), ".primary")),
    );
  } else if (S.install.error) {
    el.className = "s-alert is-bad";
    el.setAttribute("role", "alert");
    el.replaceChildren(
      h(
        "div.s-alert-body",
        {},
        h("strong", {}, L("安装本机服务失败", "Failed to install local service")),
        h("p", {}, S.install.error),
      ),
      h(
        "div.s-alert-actions",
        {},
        copyButton(S.data.service.command, L("复制命令", "Copy command")),
        button(L("重试", "Retry"), "", "install", installSvc),
      ),
    );
  } else if (!svc.installed) {
    const available = S.data.hosts.filter((x) => x.status === "available");
    const tested = available.filter((x) => x.tested);
    const targets = available.length === 1 ? available : tested;
    const untested = available.length - tested.length;
    const title = targets.length
      ? L("安装本机服务并接入应用", "Install local service and connect apps")
      : L("请安装或更新本机服务", "Install or update local service");
    const desc = targets.length
      ? L(
          `检测到 ${available.length} 个应用${untested > 0 && available.length > 1 ? `（其中 ${untested} 个未实测，可单独接入）` : ""}。点下方按钮一次完成安装本机服务与接入。`,
          `Detected ${available.length} ${available.length === 1 ? "app" : "apps"}${untested > 0 && available.length > 1 ? ` (${untested} untested, connect individually)` : ""}. One click installs the local service and connects them.`,
        )
      : L("主管通过 agentnave-mcp 启动 AgentNave，保存任务与协作历史。旧版服务需要先升级。", "Supervisors start AgentNave via agentnave-mcp to save task and collaboration history. Older services must be upgraded first.");
    const primaryLabel = available.length === 1
      ? L(`安装服务并接入 ${available[0].label}`, `Install & connect ${available[0].label}`)
      : untested === 0
        ? L("安装服务并全部接入", "Install & connect all")
        : L(`安装服务并接入 ${tested.length} 个已实测应用`, `Install & connect ${tested.length} tested`);
    el.replaceChildren(
      h("div.s-alert-body", {}, h("strong", {}, title), h("p", {}, desc)),
      h(
        "div.s-alert-actions",
        {},
        copyButton(S.data.service.command, L("复制命令", "Copy command")),
        targets.length
          ? button(L("仅安装服务", "Install service only"), "", "install", installSvc, S.batch)
          : null,
        targets.length
          ? button(primaryLabel, ".primary", "install-connect", () => connectAll(targets.map((x) => x.id)), S.batch)
          : button(L("安装本机服务", "Install local service"), ".primary", "install", installSvc, S.batch),
      ),
    );
  } else el.hidden = true;
}

function renderCallout() {
  const el = $("new-callout");
  if (!el || !S.data) return;
  const svcOk = S.data.service.installed;
  const fresh = S.data.hosts.filter((x) => S.newIds.has(x.id));
  el.hidden = !svcOk || !fresh.length;
  if (el.hidden) return;
  const tested = fresh.filter((x) => x.tested);
  const untested = fresh.length - tested.length;
  const names = fresh.map((x) => x.label).join(L("、", ", "));
  const title =
    fresh.length === 1
      ? L(`检测到 ${names}`, `Detected ${names}`)
      : L(`检测到 ${fresh.length} 个可接入的应用`, `Detected ${fresh.length} apps available to connect`);
  const sub =
    fresh.length === 1
      ? untested
        ? L("接入后可以在里面聊天并执行任务；它还没有经过真实接入验证，仍可接入。", "Connect to chat and run tasks; not yet verified with a live connection, but can still be connected.")
        : L("接入后可以在里面聊天并执行任务，已有配置的其他字段保留。", "Connect to chat and run tasks; other fields in existing configs are preserved.")
      : L(`${names}${untested ? `；其中 ${untested} 个未实测，需在各自详情里单独接入` : ""}`, `${names}${untested ? `; ${untested} untested (connect individually in each detail)` : ""}`);
  const targets = fresh.length === 1 ? fresh : tested;
  const goLabel = fresh.length === 1
    ? L(`接入 ${fresh[0].label}`, `Connect ${fresh[0].label}`)
    : untested === 0
      ? L("全部接入", "Connect all")
      : L(`接入其中 ${tested.length} 个已实测的`, `Connect ${tested.length} tested`);
  const go = targets.length
    ? button(goLabel, ".primary", "new-connect", () => connectAll(targets.map((x) => x.id)), S.batch || S.refreshing)
    : null;
  const ignore = button(
    L("忽略", "Ignore"),
    "",
    "new-ignore",
    () => {
      markSeen(S.data.hosts.map((x) => x.id));
      renderAll();
    },
    S.batch,
  );
  el.replaceChildren(
    h("div.s-alert-body", {}, h("strong", {}, title), h("small", {}, sub)),
    h("div.s-alert-actions", {}, go, ignore),
  );
}

function renderSummary() {
  if (!S.data) return;
  const hosts = S.data.hosts;
  const n = (s) => hosts.filter((x) => x.status === s).length;
  const svc = S.data.service;
  const chip = (color, text) =>
    h("span.sum-chip", {}, h("i.dot", { style: `--c:${color}` }), text);
  const attention = n("needs_attention");
  const kids = [];
  if (n("connected")) kids.push(chip("var(--run)", L(`${n("connected")} 已接入`, `${n("connected")} connected`)));
  if (n("available"))
    kids.push(chip("var(--task)", L(`${n("available")} 未接入`, `${n("available")} not connected`)));
  if (attention) {
    const b = h(
      "button.sum-chip",
      { type: "button" },
      L(`${attention} 需要处理`, `${attention} needs attention`),
    );
    b.addEventListener("click", () => showHost((x) => x.status === "needs_attention"));
    kids.push(b);
  }
  const reloads = hosts.filter((x) => ["required", "unverified"].includes(x.reload?.state)).length;
  if (reloads) {
    const b = h("button.sum-chip", { type: "button" }, L(`${reloads} 待重开`, `${reloads} restart pending`));
    b.addEventListener("click", () => showHost(reloadPending));
    kids.push(b);
  }
  const faults = hosts.filter((x) => x.fault).length;
  if (faults) {
    const b = h("button.sum-chip", { type: "button" }, L(`${faults} 连接中断`, `${faults} connection lost`));
    b.addEventListener("click", () => showHost((x) => x.fault));
    kids.push(b);
  }
  if (n("orphaned"))
    kids.push(chip("var(--muted)", L(`${n("orphaned")} 个已卸载但仍有条目`, `${n("orphaned")} uninstalled`)));
  kids.push(
    svc.installed
      ? chip("var(--run)", L("本机服务：已安装 ✓", "Local service: Installed ✓"))
      : chip("var(--accent)", L("本机服务：未安装", "Local service: Not installed")),
  );
  $("hosts-summary")?.replaceChildren(...kids);
  const refresh = $("refresh-hosts");
  if (refresh) {
    refresh.disabled = S.refreshing || S.batch;
    refresh.replaceChildren(
      ...(S.refreshing
        ? [h("i.spin", { "aria-hidden": "true" }), L("检测中…", "Detecting…")]
        : [L("刷新", "Refresh")]),
    );
    refresh.classList?.toggle?.("pending", S.refreshing);
  }
  const refreshResult = $("refresh-result");
  if (refreshResult) refreshResult.textContent = S.refreshing ? "" : S.refreshResult;
  const hostsBadge = $("apps-badge") || $("hosts-badge");
  if (hostsBadge) {
    const badgeParts = [];
    if (attention) badgeParts.push(L(`${attention} 个应用需要处理`, `${attention} app needs attention`));
    if (reloads) badgeParts.push(L(`${reloads} 个应用待重开`, `${reloads} restart pending`));
    if (faults) badgeParts.push(L(`${faults} 个应用连接中断`, `${faults} connection lost`));
    const badgeTip = badgeParts.join(L("、", ", "));
    hostsBadge.hidden = !badgeParts.length;
    if (badgeTip) {
      hostsBadge.setAttribute("title", badgeTip);
      hostsBadge.setAttribute("aria-label", badgeTip);
    } else {
      hostsBadge.removeAttribute?.("title");
      hostsBadge.removeAttribute?.("aria-label");
    }
  }
  // The general reload note only matters while some host still needs a reload.
  const reloadNotice = $("reload-notice");
  if (reloadNotice) reloadNotice.hidden = !reloads;
  AN.settings?.updateControls?.();
}

function renderBackups() {
  const box = $("backups-line");
  if (!box || !S.data) return;
  const b = S.data.backups;
  box.replaceChildren(
    h("div.s-row", {},
      h("span.s-label", {}, L("备份", "Backups")),
      h("div.s-control", {},
        h("span.s-value", {},
          b.config || b.skill
            ? L(`配置文件 ${b.config} 份、Skill 文件 ${b.skill} 份`, `${b.config} config, ${b.skill} Skill`)
            : L("还没有", "None yet")),
        pathRow(b.dir),
        button(L("打开备份目录", "Open backup folder"), "", "reveal", async () => { try { const r = await post("/app/hosts/reveal-backups"); say(r.message, !r.ok); } catch { say(L("无法打开备份目录", "Failed to open backup folder"), true); } }))));
}

// ---------------------------------------------------------------- host list and detail
// Actionable Skill/entry issues that must stay visible outside every fold.
function hostSkillIssues(host) {
  const out = [];
  const s = host.skill;
  if (s?.state === "blocked") {
    out.push({ pill: L("Skill 无法安装", "Skill blocked"), msg: L("Skill 目录是符号链接（软链接），请改成普通文件夹。", "Skill folder is a symlink; replace it with a regular folder.") });
  } else if (s?.state === "manual") {
    out.push({ pill: L("Skill 无法安装", "Skill missing"), msg: L("暂未找到 Skill 目录，请检查配置根目录。", "Skill folder not found yet; check the config root.") });
  } else if (host.status === "connected" && s && s.state !== "app") {
    out.push({ pill: L("Skill 未安装", "Skill failed"), msg: L("Skill 未能安装，点「刷新」重试。", "Failed to install Skill; click “Refresh” to retry.") });
  }
  if (host.status === "connected" && host.entry === "other") {
    out.push({ pill: L("自定义入口", "Custom entry"), msg: L("配置里的命令不是 App 提供的入口。", "Command is not the entry provided by the App.") });
  }
  if (host.status === "connected" && !host.has_host_env) {
    out.push({ pill: L("缺少环境变量", "Missing env"), msg: L("配置缺少 AGENTNAVE_HOST。", "Missing AGENTNAVE_HOST in config.") });
  }
  return out;
}

// The App installs and updates the Skill with every connection, start, update and refresh, so a
// connected app only shows the version, or why it could not be installed.
function skillNode(host) {
  const s = host.skill;
  if (!s) return h("span.dim", {}, "—");
  if (s.state === "blocked")
    return h("span", {}, h("span.warn-text", {}, L("无法安装", "Cannot install")), h("span.sub", {}, L("· Skill 目录是符号链接（软链接），请改成普通文件夹", "· Skill folder is a symlink; replace it with a regular folder")));
  if (s.state === "manual")
    return h("span", {}, h("span.warn-text", {}, L("无法安装", "Cannot install")), h("span.sub", {}, L("· 暂未找到 Skill 目录，请检查配置根目录", "· Skill folder not found yet; check the config root")));
  if (host.status !== "connected") return h("span.dim", {}, L("接入时安装", "Installed on connect"));
  if (s.state === "app" && (!S.appVersion || s.version === S.appVersion)) return h("span", {}, `v${s.version}`);
  if (s.state === "app" && s.newer) return h("span", {}, `v${s.version}`, h("span.sub", {}, L("· 比 App 新", "· Newer than the App")));
  return h("span.warn-text", {}, L("未能安装，点「刷新」重试", "Failed to install; click “Refresh” to retry"));
}

function entryNode(host) {
  if (host.status === "available")
    return h(
      "span",
      {},
      h("span.chip", {}, "AgentNave"),
      h("span.sub", {}, L("接入后使用", "Used after connecting")),
    );
  const kids = [h("span.chip", {}, ENTRY[host.entry] || "—")];
  if (host.entry === "other")
    kids.push(h("span.sub.block", {}, L("命令不是 App 提供的入口", "Command is not the entry provided by the App")));
  if (host.status !== "orphaned" && !host.has_host_env)
    kids.push(h("span.sub.block.warn-text", {}, L("缺少 AGENTNAVE_HOST", "Missing AGENTNAVE_HOST")));
  return h("span", {}, ...kids);
}

// One aligned row: the label in the left column, what it holds on the right.
function detailRow(label, ...content) {
  return h("div.s-row.host-row", {},
    h("span.s-label", {}, label),
    h("div.s-control", {}, ...content.filter(Boolean)));
}

function renderHostDetails(host) {
  const id = host.id;
  const busy = S.busy.has(id);
  const orphan = host.status === "orphaned";
  const last = host.last_action;
  const readers = readersText(host);
  // The root is detected; a path typed in an earlier version can only be dropped again.
  const saveRoot = (path) => run(id, "root", () => post("/app/hosts/root", { id, path })).then((r) => { if (r?.ok) renderAll(); });
  const sources = { user: L("之前手动指定", "Manual (legacy)"), env: L("App 环境变量", "App environment"), shell: L("登录 shell", "Login shell"), default: L("默认目录", "Default directory") };
  const layers = (host.layers || []).filter((l) => l.has_entry);
  const rows = [
    readers && detailRow(L("发现", "Found"), h("span.host-text", {}, readers)),
    detailRow(L("入口", "Entry"), entryNode(host)),
    detailRow("Skill", skillNode(host)),
    host.config_path && detailRow(L("配置文件", "Config file"), pathRow(host.config_path), host.status === "available" && h("span.host-text.dim", {}, L("接入时写入", "Written on connect"))),
    last && last.ok && detailRow(L("最近操作", "Last action"), h("span.host-text.hc-last", {}, h("span.tick", { "aria-hidden": "true" }, "✓"), `${last.message} · ${relTime(last.at)}`)),
  ];
  if (!orphan) {
    rows.push(
      host.root?.path && detailRow(L("配置根目录", "Config root"), pathRow(host.root.path)),
      host.root?.source && detailRow(L("根目录来源", "Root source"), h("span.host-text", {}, sources[host.root.source] || host.root.source),
        host.root.source === "user" && button(L("恢复自动", "Reset to auto"), "", "root-auto", () => saveRoot(null), busy)),
      layers.length > 0 && detailRow(L("已写入的配置", "Written configs"), h("div.host-stack", {},
        layers.map((l) => h("span.host-text", {}, `${l.scope === "project" ? L("项目（只读）", "Project (read-only)") : L("用户层", "User")}：${shortPath(l.path)}`)))),
      detailRow(L("命令", "Command"), host.command ? pathRow(host.command) : h("span.host-text.dim", {}, L("尚未写入", "Not written yet"))),
      detailRow("AGENTNAVE_HOST", host.has_host_env
        ? h("span.host-text", {}, L(`已设置（${host.boss}）`, `Set (${host.boss})`))
        : h("span.host-text.dim", {}, host.status === "available" ? L("接入时写入", "Written on connect") : L("未设置", "Not set"))),
      detailRow(L("Skill 目录", "Skill directory"), host.skill?.path ? pathRow(host.skill.path) : h("span.host-text.dim", {}, L("未确定，无法自动安装", "Undetermined; cannot auto-install"))),
      detailRow(L("检测来源", "Detected via"), h("span.host-text", {}, host.detect_source === "app" ? L(`应用：${host.app_path || "已安装"}`, `App: ${host.app_path || "Installed"}`) : sourceText(host.detect_source))),
    );
  }
  return rows.filter(Boolean);
}

function confirmBlock(host) {
  const orphan = host.status === "orphaned";
  const skill = ["app", "external"].includes(host.skill?.state) ? L("Skill 会一并删除", "Skill will also be removed") : "";
  const paths = (host.layers || []).filter((l) => l.scope !== "project" && l.has_entry).map((l) => shortPath(l.path));
  const where = L(`${(paths.length ? paths : [shortPath(host.config_path)]).join("、")} 里名为 agentnave 的条目`, `the agentnave entry in ${(paths.length ? paths : [shortPath(host.config_path)]).join(", ")}`);
  const msg = orphan
    ? L(`将删除 ${where}（写入前会备份），并摘掉不再使用的 AgentNave 规则块${host.id === "antigravity" ? "和交互 hook" : ""}${skill ? `；${skill}` : ""}。${host.label} 本身不会受影响。`, `Removes ${where} (backed up before writing), unused AgentNave rules blocks${host.id === "antigravity" ? " and the interactive hook" : ""}${skill ? `; ${skill}` : ""}. ${host.label} itself is unaffected.`)
    : L(`将删除 ${where}（写入前会备份），并摘掉不再使用的 AgentNave 规则块${host.id === "antigravity" ? "和交互 hook" : ""}${skill ? `；${skill}` : ""}。断开不影响「可执行任务」开关，之后可以随时重新接入。`, `Removes ${where} (backed up before writing), unused AgentNave rules blocks${host.id === "antigravity" ? " and the interactive hook" : ""}${skill ? `; ${skill}` : ""}. Disconnecting does not change “Can run tasks”, and you can reconnect anytime.`);
  return h(
    "div.disable-confirm",
    { role: "group", "aria-label": L(`确认断开 ${host.label}`, `Confirm disconnecting ${host.label}`) },
    h(
      "p",
      {},
      h(
        "strong",
        {},
        orphan
          ? L(`移除 ${host.label} 的残留条目？`, `Remove leftover entry for ${host.label}?`)
          : L(`断开 ${host.label} 的接入？`, `Disconnect ${host.label}?`),
      ),
      msg,
    ),
    h(
      "div.btn-group",
      {},
      button(L("取消", "Cancel"), "", "cancel", () => {
        S.confirm = null;
        S.focus = { id: host.id, act: "remove" };
        renderAll();
      }),
      button(
        orphan ? L("确认移除条目", "Remove entry") : L("确认断开", "Disconnect"),
        ".danger-solid",
        "confirm",
        () => removeEntry(host),
      ),
    ),
  );
}

// Compact 1-line row inside Advanced per host entry: name, status, "接入详情" fold, disconnect.
function renderHostAdvancedEntry(host) {
  const id = host.id;
  const busy = S.busy.get(id);
  const state = hostState(host);
  const open = S.detailOpen.has(id);
  const detailsBtn = h(
    "button.app-adv-detail-toggle",
    { type: "button", "data-act": "adv-detail", "aria-expanded": String(open) },
    h("span.cli-chevron", { "aria-hidden": "true" }),
    L("接入详情", "Connection details"),
  );
  detailsBtn.addEventListener("click", () => {
    if (open) S.detailOpen.delete(id);
    else S.detailOpen.add(id);
    S.focus = { id, act: "adv-detail" };
    renderAll();
  });
  const disconnectBtn = host.status === "available"
    ? null
    : busy === "remove"
      ? spinBtn(L("断开中…", "Disconnecting…"))
      : button(
          host.status === "orphaned" ? L("移除残留条目", "Remove entry") : L("断开接入", "Disconnect"),
          ".danger",
          "remove",
          () => {
            S.confirm = id;
            S.copyConfirm = null;
            S.focus = { id, act: "cancel" };
            renderAll();
          },
          !!busy || S.confirm === id,
        );
  return h(
    "div.s-wrap",
    { "data-host": id },
    h(
      "div.s-row.is-compact.host-row.app-adv-host-row",
      {},
      h("span.s-label", {}, h("span.app-conn-name", { title: host.label }, host.label)),
      h(
        "div.s-control.app-adv-host-ctrl",
        {},
        h("span.hc-status.tone-" + state.tone + (busy ? ".is-busy" : ""), {}, h("i.dot", { "aria-hidden": "true" }), state.text),
        h("div.app-adv-host-actions", {}, detailsBtn, disconnectBtn),
      ),
    ),
    S.confirm === id && !busy && h("div.app-disconnect-confirm", {}, confirmBlock(host)),
    open && h("div.app-adv-host-details", {}, ...renderHostDetails(host)),
  );
}

// Forward action for one host row: stays clickable even before local service is installed.
function renderHostConnectButton(host, { primary = true } = {}) {
  const id = host.id;
  const busy = S.busy.get(id);
  const svcOk = S.data?.service?.installed;
  const toggling = Boolean(AN.settings?.isProviderToggling?.(appKeyOfHost(host)));
  const dis = !!busy || S.install.busy || toggling;
  const out = [];
  if (host.status === "available") {
    if (!svcOk) out.push(h("span.fine", {}, S.install.busy ? L("正在安装本机服务…", "Installing local service…") : L("接入时会先安装本机服务", "Installs local service first")));
    out.push(busy === "connect"
      ? spinBtn(L("接入中…", "Connecting…"), primary ? ".primary" : "")
      : button(L("接入", "Connect"), primary ? ".primary" : "", "connect", () => connect(host), dis || S.batch));
  } else if (host.status === "needs_attention") {
    out.push(busy === "connect"
      ? spinBtn(L("重试中…", "Retrying…"), ".primary")
      : button(L("重试接入", "Retry"), ".primary", "connect", () => connect(host), dis));
  } else if (host.status === "connected" && host.launcher?.stale && svcOk) {
    // A connected host whose entry names another launcher is still writable: the same connect
    // path rewrites just the command and keeps the rest of the entry.
    out.push(busy === "connect"
      ? spinBtn(L("切换中…", "Switching…"), ".primary")
      : button(L("改用新启动器", "Use new launcher"), ".primary", "connect", () => connect(host), dis));
  }
  return out;
}

// What the list row and the detail's status row say: the state, then anything still pending.
function hostState(host) {
  const busy = S.busy.get(host.id);
  const [word, tone] = STATUS[host.status] || [host.status, "idle"];
  const pending = [];
  if (host.fault) pending.push(L("连接中断", "Connection lost"));
  if (host.reload?.state === "required") pending.push(L("待重开", "Restart pending"));
  else if (host.reload?.state === "unverified") pending.push(L("待确认生效", "Pending verification"));
  if (host.launcher?.stale) pending.push(L("启动器过期", "Launcher outdated"));
  const failed = host.status === "needs_attention" || Boolean(S.localErr.get(host.id) || (host.last_action && !host.last_action.ok) || host.attention);
  if (busy) return { text: { connect: L("接入中…", "Connecting…"), remove: L("断开中…", "Disconnecting…") }[busy] || L("处理中…", "Working…"), tone: "run", busy: true, flag: null };
  return {
    text: [word, ...pending].join(" · "),
    tone: failed ? "bad" : pending.length ? "warn" : { ok: "run", info: "muted", warn: "warn", idle: "muted" }[tone] || "muted",
    busy: false,
    flag: failed ? "error" : pending.length ? "pending" : null,
  };
}

function readersText(host) {
  const readers = [...new Set((host.clients || []).map((client) => client.kind))];
  return readers.map((kind) => (kind === "desktop" ? L("桌面端", "Desktop") : "CLI")).join(" · ");
}

// Always-visible notes outside the Advanced fold: something this host needs from the user.
function renderHostAlerts(host, multi = false) {
  const id = host.id;
  const busy = S.busy.get(id);
  const orphan = host.status === "orphaned";
  const prefix = multi ? `${host.label}：` : "";
  const out = [];
  const local = S.localErr.get(id);
  const last = host.last_action;
  if (local) out.push(h("div.hc-note.error", { role: "alert", "data-host": id }, `${prefix}${local}`));
  else if (last && !last.ok)
    out.push(h("div.hc-note.error.hc-reload", { role: "alert", "data-host": id },
      h("div.hc-reload-head", {},
        h("div", {}, `${prefix}${last.message}`,
          h("small", {}, `${relTime(last.at)}${host.status === "needs_attention" ? L(" · 修好后点「重试接入」", " · Click “Retry” after fixing") : ""}`)),
        host.status === "needs_attention" && renderHostConnectButton(host))));
  else if (host.attention)
    out.push(h("div.hc-note.error.hc-reload", { role: "alert", "data-host": id },
      h("div.hc-reload-head", {},
        h("div", {}, `${prefix}${host.attention.message}`),
        host.status === "needs_attention" && renderHostConnectButton(host))));
  else if (host.status === "needs_attention")
    out.push(h("div.hc-note.error.hc-reload", { role: "alert", "data-host": id },
      h("div.hc-reload-head", {},
        h("div", {}, L(`${prefix}接入配置需要处理`, `${prefix}Connection needs attention`)),
        renderHostConnectButton(host))));
  if (host.fault) out.push(faultNote(host), faultCopiesGroup(host));
  // Configuration changes remain visible until the host stops or a new connection is observed.
  if (reloadPending(host)) out.push(reloadNote(host), copiesGroup(host));
  if (host.fault || reloadPending(host)) {
    const pending = S.copyConfirm?.id === id && !busy && copyAction(host, S.copyConfirm);
    if (pending) out.push(copyConfirmBlock(host, S.copyConfirm, pending));
  }
  for (const issue of hostSkillIssues(host)) {
    out.push(h("div.hc-note.info", { "data-host": id }, `${prefix}${issue.msg}`));
  }
  if (orphan)
    out.push(h("div.hc-note.info", { "data-host": id }, L(`本机已检测不到 ${host.label}，但它的配置里还留着 agentnave 条目。留着不影响使用；不再需要时可在下方「高级」里移除。`, `${host.label} is no longer detected locally, but its config still has the agentnave entry. Leaving it is harmless; remove it under “Advanced” below if no longer needed.`)));
  if (host.shadowed_by)
    out.push(h("div.hc-note.info", { "data-host": id }, L(`${prefix}项目级配置 `, `${prefix}Project config `), h("code", {}, shortPath(host.shadowed_by)), L(" 里也有 agentnave 条目，在那个项目里会优先使用它。App 只看不改项目级配置。", " also has an agentnave entry, which takes precedence in that project. The App never modifies project configs.")));
  if (host.launcher?.stale)
    out.push(h("div.hc-note.info.hc-reload", { "data-host": id },
      h("div.hc-reload-head", {},
        h("div", {},
          L(`${prefix}配置里的启动器与当前安装不一致（当前为 `, `${prefix}Configured launcher differs from this installation (currently `), h("code", {}, shortPath(host.launcher.current || "")),
          L("）；点「改用新启动器」会更新为 ", "); click “Use new launcher” to update it to "), h("code", {}, shortPath(host.launcher.expected || ""))),
        renderHostConnectButton(host))));
  return out.filter(Boolean);
}

// What a connected main assistant does with a task whose CLI is its own; a choice equal to the
// host's default stays out of the file. Rows that share rules files share the choice.
const HOST_CLI_CHOICES = [
  ["subagent", L("用主管自己的子代理", "Supervisor's own subagent")],
  ["launch", L("由 AgentNave 另开", "Started by AgentNave")],
  ["skip", L("改用其他应用", "Use another app")],
];
function renderHostCliRow(host, opts = {}) {
  const boss = host.status === "connected" && S.hostCli?.bosses.find((row) => row.keys.includes(host.id));
  if (!boss) return null;
  const choice = S.hostCli.choices[host.id]
    || boss.keys.map((key) => S.hostCli.choices[key]).find(Boolean)
    || host.default_host_cli
    || "subagent";
  const label = opts.entryLabel
    ? L(`同款 CLI 的任务（${opts.entryLabel}）`, `Tasks for its own CLI (${opts.entryLabel})`)
    : L("同款 CLI 的任务", "Tasks for its own CLI");
  const tip = L(
    "工位或任务用的 CLI 和当前主管相同时（比如在 Claude Code 里派给 Claude 的任务）怎么执行。用主管自己的子代理：主管用自带的子代理完成，不经过 AgentNave。由 AgentNave 另开：另启动一个同款 CLI，和主管共用账号额度。改用其他应用：跳过它，换用备选或其他应用。开会不受影响。",
    "How a task runs when its seat or CLI matches the supervisor (say, a Claude task sent from Claude Code). Supervisor's own subagent: finishes it with its built-in subagent, without AgentNave. Started by AgentNave: another copy of the CLI starts, sharing account quota. Use another app: skipped for a fallback or another app. Meetings are not affected.",
  );
  const select = h("select.member-model", { "aria-label": label, "data-act": "host-cli", disabled: Boolean(S.busy.get(host.id)) },
    HOST_CLI_CHOICES.map(([value, text]) => h("option", { value, selected: value === choice }, text)));
  select.addEventListener("change", async () => {
    S.focus = { id: host.id, act: "host-cli" };
    S.localErr.delete(host.id);
    try {
      const saved = await post("/app/orchestration/host-cli", { keys: boss.keys, choice: select.value });
      S.hostCli.choices = saved.host_cli;
      window.dispatchEvent(new CustomEvent("agentnave:host-cli", { detail: saved.host_cli }));
      void reload(true);
    } catch (e) {
      S.localErr.set(host.id, L(`没有保存（${e.message || "未知错误"}）`, `Not saved (${e.message || "Unknown error"})`));
    }
    renderAll();
  });
  return {
    bossKey: boss.keys.join(","),
    node: h("div.s-row.host-row.hc-hostcli", { "data-host": host.id },
      h("span.s-label", {}, label, h("span.setting-tip", { tabindex: "0", role: "note", "aria-label": tip }, "?")),
      h("div.s-control", {}, select)),
  };
}

// Why a reload is required; the per-copy instructions below the title say how to reopen.
// All but a config change clear themselves.
const RELOAD_REASONS = {
  config: [L("接入配置已更新", "Connection config updated"), L("应用可能还在用旧配置。重开或重连后会自动消除，也可点「我已重新加载」。", "The app may still use the old config. Reopening or reconnecting clears this automatically, or click “I’ve reloaded”.")],
  host_running: [L("接入配置已更新", "Connection config updated"), L("应用仍在运行旧配置。", "The app is still running with the old config.")],
  tools_upgrade: [L("服务工具已更新", "Service tools updated"), L("重新连接后自动消除提示。", "This notice clears after reconnecting.")],
  unverified: [L("接入配置已更新", "Connection config updated"), L("尚未确认应用是否已用上新配置；重开应用或新建会话连上 AgentNave 后会自动消除。", "Not yet verified that the app loaded the new config. Reopen the app or start a new session to clear this notice automatically.")],
  tools: [L("有连接仍在用旧工具接口", "A connection is still using the old tool interface"), L("在应用里重新连接 AgentNave MCP 也可以；完成后提示自动消除。", "Reconnecting AgentNave MCP in the app also works; this notice clears automatically once done.")],
  stale: [L("需要重连", "Reconnect required"), L("在应用里重新连接 AgentNave MCP 也可以让新版服务生效。", "Reconnecting AgentNave MCP in the app also loads the new service.")],
};
const COPY_KIND = {
  daemon: L("后台服务", "Background service"),
  desktop: L("桌面端", "Desktop app"),
  app: L("桌面端", "Desktop app"),
  cli: L("终端会话", "Terminal session"),
  ide: L("编辑器插件", "Editor extension"),
  gateway: L("网关", "Gateway"),
};
// Labels for the copies the host's own CLI can stop or restart: [button, busy label, confirm
// title, consequence]. The snapshot's copy_actions decides which ones the host offers.
const COPY_ACTIONS = {
  "claude/daemon": [L("停止", "Stop"), L("停止中…", "Stopping…"), L("停止 Claude 后台服务？", "Stop the Claude background service?"), L("将结束 Claude 的全部后台会话。", "All Claude background sessions will end.")],
  "codex/daemon": [L("重启", "Restart"), L("重启中…", "Restarting…"), L("重启 Codex 后台服务？", "Restart the Codex background service?"), L("正在运行的后台任务和远程任务会中断。", "Running background and remote tasks will be interrupted.")],
  "hermes/gateway": [L("重启", "Restart"), L("重启中…", "Restarting…"), L("重启 Hermes 网关？", "Restart the Hermes gateway?"), L("消息平台上的对话会短暂中断，随后自动重连。", "Conversations on messaging platforms will briefly drop and then reconnect.")],
};
const copyAction = (host, copy) =>
  copy.kind === "cli"
    ? cliCopyAction(host, copy)
    : (host.copy_actions || []).includes(copy.kind) && COPY_ACTIONS[`${host.boss}/${copy.kind}`];
const bundleName = (path) => String(path || "").replace(/\\/g, "/").split("/").pop().replace(/\.(app|exe)$/i, "");

// One row per old copy still holding the previous config: what it is, since when, how to reopen it.
function copyRow(host, copy) {
  const id = host.id;
  const busy = S.busy.get(id);
  const action = copyAction(host, copy);
  const act = copyAct(copy);
  const which = [copy.bundle && bundleName(copy.bundle), copy.kind === "cli" && copy.terminal].filter(Boolean).join(" · ");
  const since = copy.since ? relTime(new Date(copy.since).toISOString()) : "";
  const pid = copy.kind === "cli" && copy.pid ? `PID ${copy.pid}` : "";
  let control = null;
  if (action)
    control = busy === act
      ? spinBtn(action[1])
      : button(action[0], "", act, () => {
          S.copyConfirm = copyConfirmState(id, copy);
          S.confirm = null;
          S.focus = { id, act: "copy-cancel" };
          renderAll();
        }, Boolean(busy) || S.updating || S.copyConfirm?.id === id);
  const label = h("span.s-label", {}, COPY_KIND[copy.kind] || copy.kind,
    ["daemon", "gateway"].includes(copy.kind) &&
      AN.settings?.settingTip?.(L("这是应用在后台常驻的进程，关掉窗口也不会退出；它重启后才会用上新配置。", "This is the app’s resident background process; closing the window doesn’t stop it, and it only picks up the new config after a restart.")));
  return h("div.s-row.host-row.host-copy-row", { "data-host": id },
    label,
    h("div.s-control", {},
      h("div.host-copy-body", {},
        (which || since || pid) && h("p.host-text", {}, which && h("strong", {}, which),
          since && h("span.hc-since", {}, which ? L(` · ${since}${/\d$/.test(since) ? " " : ""}启动`, ` · started ${since}`) : L(`${since}${/\d$/.test(since) ? " " : ""}启动`, `started ${since}`)),
          pid && h("span.hc-since", {}, `${which || since ? " · " : ""}${pid}`)),
        cliCopyCwd(copy),
        host.reopen?.[copy.kind] && h("p.host-text.dim", {}, host.reopen[copy.kind])),
      h("div.hc-copy-act", {}, control)));
}

// The service died while the host was still connected; the user's confirmation, that host
// process exiting, or a newer healthy connection of the row clears it (ADR-0088, ADR-0096).
function faultNote(host) {
  const id = host.id;
  const info = AN.hostCopies.faultCopy(host);
  return h("div.hc-reload.hc-note.info", { "data-fault": "", "data-host": id },
    h("div.hc-reload-head", {},
      h("div", {}, h("strong", {}, info.title), h("p", {}, info.detail)),
      button(L("知道了", "Dismiss"), "", "dismiss-fault", () =>
        run(id, "dismiss-fault", () => post("/app/hosts/dismiss-fault", { id })),
        Boolean(S.busy.get(id)) || S.updating),
    ),
    info.fallback && h("p.hc-reopen", {}, info.fallback),
  );
}

function faultCopiesGroup(host) {
  const copies = host.fault?.copies || [];
  return copies.length ? h("div.host-copies", { "data-fault-copies": "" }, ...copies.map((copy) => copyRow(host, copy))) : null;
}

function reloadNote(host) {
  const id = host.id;
  const busy = S.busy.get(id);
  const [title, detail] = RELOAD_REASONS[host.reload.reason] || RELOAD_REASONS.config;
  // A host that never connected may be waiting for its own in-app trust prompt, which this App
  // cannot click; a host with a known trust step names it on its own line instead.
  const trust = !host.trust && host.reload.reason === "unverified" && !host.reload.connections
    ? L("若该应用从未连接过 AgentNave，可能需要在它的应用内确认信任「agentnave」后才会启动服务。", "If this app has never connected to AgentNave, you may need to trust “agentnave” inside it before the service starts.")
    : "";
  const auto = host.reload.reason in RELOAD_REASONS && host.reload.reason !== "config";
  const copies = host.reload.copies || [];
  const fallback = AN.hostCopies.reopenFallback(host);
  return h("div.hc-reload.hc-note.info", { "data-host": id },
    h("div.hc-reload-head", {},
      h("div", {}, h("strong", {}, title), h("p", {}, detail + (trust ? ` ${trust}` : ""))),
      !auto && button(L("我已重新加载", "I’ve reloaded"), "", "confirm-reload", () =>
        run(id, "confirm-reload", () => post("/app/hosts/confirm-reload", { id, token: host.reload.token })),
        Boolean(busy) || S.updating || host.status !== "connected"),
    ),
    !copies.length && fallback && h("p.hc-reopen", {}, fallback),
    host.trust && h("p.hc-trust", {}, host.trust),
  );
}

// The old copies of a host whose reload is pending, one aligned row each.
function copiesGroup(host) {
  const copies = host.reload.copies || [];
  return copies.length ? h("div.host-copies", {}, ...copies.map((copy) => copyRow(host, copy))) : null;
}

function copyConfirmBlock(host, confirm, [label, , title, consequence]) {
  const cancel = () => {
    S.copyConfirm = null;
    S.focus = { id: host.id, act: copyAct(confirm) };
    renderAll();
  };
  return h(
    "div.hc-confirm",
    { role: "group", "aria-label": title, "data-host": host.id },
    h("div.msg", {}, h("strong", {}, title), consequence),
    h("div.acts", {},
      button(L("取消", "Cancel"), "", "copy-cancel", cancel),
      button(L(`确认${label}`, `Confirm ${label.toLowerCase()}`), ".danger-solid", "copy-confirm", () =>
        confirm.kind === "cli"
          ? stopCopy(host, confirm, run, (hid, msg) => S.localErr.set(hid, msg), renderAll)
          : reloadCopy(host, confirm.kind)),
    ),
  );
}

// Below the list: supported apps not installed here (with install commands), and a prompt any other MCP agent can follow.
function renderOthers(missingProviders = []) {
  const box = $("host-others");
  if (!box || !S.data) return;
  const absent = S.data.absent || [];
  const installCommands = AN.settings?.cliInstallCommands || {};
  const copyCmd = AN.settings?.copyInstallCommand;
  const providerNames = AN.providerHealth?.names || {};
  const presentKeys = new Set((S.data.hosts || []).map(appKeyOfHost));
  const items = [];
  const seenKeys = new Set();
  for (const x of absent) {
    const key = x.mark === "workbuddy" ? "workbuddy" : (x.mark || x.label);
    if (seenKeys.has(key)) continue;
    seenKeys.add(key);
    const provider = AN.settings?.PROVIDERS?.includes(key) ? key : null;
    items.push({ key, mark: x.mark, label: x.label, commands: provider ? (installCommands[provider] || []) : [] });
  }
  for (const provider of missingProviders) {
    if (seenKeys.has(provider) || presentKeys.has(provider)) continue;
    seenKeys.add(provider);
    items.push({ key: provider, mark: provider, label: providerNames[provider] || provider, commands: installCommands[provider] || [] });
  }
  const { launcher, skills } = S.data.service || {};
  // A service too old to carry the Skills leaves that step out.
  const skillStep = skills ? L(
    `然后把 ${skills} 里的 agentnave-manager 文件夹（有 agentnave-fleet、agentnave-handover 的话也带上）整个复制到你的用户级 Skill 目录；你不支持 Skill 的话，改为每次用 AgentNave 前先读 ${skills}/agentnave-manager/SKILL.md。`,
    ` Then copy the agentnave-manager folder (and agentnave-fleet and agentnave-handover, if present) from ${skills} into your user-level Skill directory; if you do not support Skills, read ${skills}/agentnave-manager/SKILL.md before each use of AgentNave instead.`,
  ) : "";
  const prompt = L(
    `请把 AgentNave 接入你自己：在你的用户级（全局）MCP 配置里加一个名为 agentnave 的本机 STDIO 服务，command 为 ${launcher}，不带参数和环境变量。${skillStep}写入前备份原文件，其他内容原样保留；完成后告诉我改了哪些文件，以及要不要重开会话才能生效。`,
    `Connect AgentNave to yourself: add a local STDIO server named agentnave to your user-level (global) MCP configuration, with command ${launcher} and no arguments or environment variables.${skillStep} Back up each file before writing and leave everything else as it is; then tell me which files you changed and whether I need to restart the session for it to take effect.`,
  );
  const copy = copyButton(prompt, L("复制接入提示词", "Copy setup prompt"));
  copy.setAttribute("aria-label", L("复制接入提示词", "Copy setup prompt")); // not the whole prompt
  copy.disabled = !launcher;
  copy.className = "";
  const toggle = h("button.cli-missing-toggle", { type: "button", "data-act": "others", "aria-expanded": String(S.othersOpen) },
    h("span.cli-chevron", { "aria-hidden": "true" }),
    items.length ? L(`未安装的应用（${items.length}）`, `Uninstalled apps (${items.length})`) : L("其他应用", "Other apps"));
  toggle.addEventListener("click", () => {
    S.othersOpen = !S.othersOpen;
    S.focus = { act: "others" };
    renderAll();
  });
  let hasNpm = false;
  const itemRows = items.map((item) => {
    if (!item.commands.length) {
      return h("div.s-row.host-row.is-compact", {},
        h("span.s-label", {}, h("span.others-item", {}, h("span.others-icon", {}, AN.hostTile(item.mark, item.label)), item.label)),
        h("div.s-control", {}, h("span.s-muted", {}, L("未安装", "Not installed"))));
    }
    const methods = h("div.cli-install-methods", {}, ...item.commands.map((entry) => {
      hasNpm ||= entry.label === "npm";
      const btn = h("button.cli-install-copy", { type: "button" }, L("复制", "Copy"));
      btn.addEventListener("click", () => copyCmd ? copyCmd(entry.command, btn) : navigator.clipboard?.writeText?.(entry.command));
      return h("div.cli-install-command", {},
        h("span.badge.badge-muted", {}, entry.label === "安装脚本" ? L("安装脚本", "Install script") : entry.label),
        h("code", {}, entry.command),
        btn);
    }));
    return h("div.s-row.cli-install-row", {},
      h("span.s-label", {}, h("span.others-item", {}, h("span.others-icon", {}, AN.hostTile(item.mark, item.label)), item.label)),
      methods);
  });
  box.replaceChildren(
    h("div.cli-missing", {}, toggle,
      S.othersOpen && h("div.s-card.host-others-list", {},
        ...itemRows,
        h("div.s-row.host-row", {},
          h("span.s-label", {}, L("其他支持 MCP 的 Agent", "Other MCP agents")),
          h("div.s-control", {},
            !launcher && h("span.fine", {}, S.install.busy ? L("正在安装本机服务…", "Installing local service…") : L("需先安装本机服务", "Install local service first")),
            copy)),
        items.length > 0 && h("div.s-row.is-stack.is-compact", {},
          hasNpm && h("p.s-muted", {}, L("npm 命令需要先装 Node.js。", "Install Node.js before using npm commands.")),
          h("p.s-muted", {}, L("装好后点「刷新」。", "After installing, click “Refresh”."))))));
}

function renderAll() {
  if (!S.data) return;
  window.dispatchEvent(new CustomEvent("agentnave:hosts", { detail: S.data }));
  if (AN.settings?.deferIfPressed?.("hosts", renderAll)) return;
  renderBanner();
  renderCallout();
  renderSummary();
  renderBackups();
  if (typeof AN.settings?.renderCards === "function") {
    AN.settings.renderCards();
  } else {
    // Standalone unit-test fallback when member-cards.js is not loaded.
    const hostCards = $("host-cards");
    if (hostCards) {
      hostCards.replaceChildren(...(S.data.hosts || []).map((host) =>
        h("div.detail-panel.host-detail", { "data-host": host.id },
          ...renderHostAlerts(host),
          ...renderHostDetails(host),
          renderHostAdvancedEntry(host))));
    }
    renderOthers();
  }
  if (S.focus) {
    const { id, act } = S.focus;
    S.focus = null;
    const within = id ? `[data-host="${id}"]` : "#host-others";
    document
      .querySelector?.(`${within}[data-act="${act}"], ${within} [data-act="${act}"]`)
      ?.focus?.({ preventScroll: true });
  }
}

$("refresh-hosts")?.addEventListener("click", refreshAll);
$("reload-notice")?.querySelector?.("a")?.addEventListener("click", (e) => {
  e.preventDefault();
  showHost(reloadPending);
});
const appsPane = $("pane-apps") || $("pane-hosts");
if (appsPane?.addEventListener) {
  const markSelect = (el) => {
    if (String(el?.tagName || "").toUpperCase() === "SELECT") {
      selectActive = el;
      selectActiveUntil = Date.now() + 15000;
    }
  };
  const clearSelect = (el) => {
    if (!el || el === selectActive) {
      selectActive = null;
      selectActiveUntil = 0;
    }
  };
  appsPane.addEventListener("pointerdown", (e) => markSelect(e.target), true);
  appsPane.addEventListener("keydown", (e) => {
    if ([" ", "Enter", "ArrowUp", "ArrowDown"].includes(e.key)) markSelect(e.target);
  }, true);
  appsPane.addEventListener("change", (e) => clearSelect(e.target), true);
  appsPane.addEventListener("blur", (e) => clearSelect(e.target), true);
}
setInterval(() => {
  const hidden = AN.isHidden ? AN.isHidden() : document.hidden;
  const pane = $("pane-apps") || $("pane-hosts");
  if (!hidden && pane && !pane.hidden && !S.refreshing) reload();
}, 10000);
window.addEventListener("agentnave:status", ({ detail }) => {
  if (!S.data) return;
  const state = detail.service;
  S.updating = ["checking", "installing"].includes(detail.update?.state) || ["upgrading", "installing"].includes(state?.state);
  const key = JSON.stringify([detail.version, state]);
  if (S.updateKey !== key) {
    S.updateKey = key;
    reload();
  }
  const installing = state?.state === "installing";
  if (!installing && (!S.install.busy || !["done", "failed"].includes(state?.state))) return;
  S.install.busy = installing;
  S.install.error = state?.state === "failed" ? state.error : null;
  if (installing) renderAll();
  else void reload(true);
});

AN.hosts = {
  get data() { return S.data; },
  isRefreshing: () => S.refreshing,
  isBatch: () => S.batch,
  isInstallBusy: () => S.install.busy,
  isBusy: (id) => S.busy.has(id),
  isAppConnecting,
  appKeyOfHost,
  reloadPending,
  hostState,
  hostSkillIssues,
  readersText,
  connect,
  removeEntry,
  connectAll,
  refreshAll,
  reload,
  clearTransientConfirm: () => { S.confirm = null; S.copyConfirm = null; },
  handleEscape: (hostIds) => {
    if (S.confirm && hostIds.includes(S.confirm)) {
      const id = S.confirm;
      S.confirm = null;
      S.focus = { id, act: "remove" };
      renderAll();
      return true;
    }
    if (S.copyConfirm && hostIds.includes(S.copyConfirm.id)) {
      const confirm = S.copyConfirm;
      S.copyConfirm = null;
      S.focus = { id: confirm.id, act: copyAct(confirm) };
      renderAll();
      return true;
    }
    return false;
  },
  renderHostAlerts,
  renderHostConnectButton,
  renderHostCliRow,
  renderHostDetails,
  renderHostAdvancedEntry,
  renderOthers,
  pathRow,
  shortPath,
};

// ---------------------------------------------------------------- boot
(async function boot(attempt = 0) {
  const pane = $("pane-apps") || $("pane-hosts");
  if (pane && !pane.hidden) say(L("正在读取接入状态…", "Loading connection status…"));
  S.seen = loadSeen();
  S.firstRun = S.seen.size === 0;
  try {
    const [hosts, status, roles] = await Promise.all([
      load("/app/hosts"),
      load("/app/status"),
      loadHostCli(),
    ]);
    S.hostCli = roles;
    S.appVersion = status.version || "";
    S.install.busy = status.service?.state === "installing";
    S.install.error = status.service?.state === "failed" ? status.service.error : null;
    setData(hosts);
    if (pane && !pane.hidden) say("");
  } catch {
    // The tray answers 503 until its first host detection finishes; retry briefly before giving up.
    if (attempt < 10) { setTimeout(() => boot(attempt + 1), 1000); return; }
    say(L("无法读取接入状态，请稍后点「刷新」重试。", "Failed to load connection status; click “Refresh” to retry."), true);
    $("hosts-summary")?.replaceChildren(h("span.dim", {}, L("读取失败", "Load failed")));
  }
})();

}
