"use strict";
{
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
    busy: new Map(), // host id -> "connect" | "remove" | ...
    confirm: null, // host id whose removal is being confirmed
    copyConfirm: null, // {id, kind, pid?, since?, terminal?, cwd?}
    othersOpen: false, // the uninstalled apps fold
    localErr: new Map(), // host id -> message when a request itself failed
    newIds: new Set(),
    seen: new Set(),
    firstRun: false,
    refreshing: false,
    batch: false,
    install: { busy: false, error: null },
    focus: null, // {id, act} restored after a re-render
    updateKey: null,
    hostCli: null, // { choices, bosses } from GET /app/orchestration
    updating: false,
    refreshResult: "",
  };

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
    for (const id of ids) {
      const host = S.data?.hosts?.find((item) => item.id === id);
      S.seen.add(`${id}@${host?.first_seen || ""}`);
    }
    saveSeen();
  }

  // ---------------------------------------------------------------- data
  function setData(data) {
    S.data = data;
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

  async function reload() {
    try {
      const [next, roles] = await Promise.all([load("/app/hosts"), loadHostCli()]);
      const idle = !S.busy.size && !S.confirm && !S.copyConfirm && !document.activeElement?.closest?.(".app-adv-body, .hc-hostcli");
      const rolesChanged = JSON.stringify(roles) !== JSON.stringify(S.hostCli);
      if (idle) S.hostCli = roles;
      if (idle && JSON.stringify(next) !== JSON.stringify(S.data)) setData(next);
      else if (idle && rolesChanged) renderAll();
    } catch {
      /* keep what is shown */
    }
  }

  async function loadHostCli() {
    try {
      const roles = await load("/app/orchestration");
      return roles.error ? null : { choices: roles.document.host_cli || {}, bosses: roles.bosses || [] };
    } catch {
      return null;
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
    await reload();
    return result;
  }

  const connect = (host) =>
    run(host.id, "connect", () => post("/app/hosts/connect", { id: host.id })).then((r) => {
      if (r?.ok) {
        markSeen([host.id]);
        renderAll();
      }
      return r;
    });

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
    try {
      const next = await post("/app/hosts/refresh");
      S.data = {
        service: next.service,
        hosts: next.hosts,
        absent: next.absent,
        backups: next.backups,
      };
      const added = next.hosts.filter((x) => !before.has(x.id)).map((x) => x.label);
      const touched = next.hosts.filter(
        (x) => before.has(x.id) && x.last_action?.at !== before.get(x.id),
      ).length;
      const parts = [
        added.length && L(`发现 ${added.join("、")}`, `found ${added.join(", ")}`),
        touched && L(`更新了 ${touched} 个应用的条目或 Skill`, `updated entries or Skills for ${touched} ${touched === 1 ? "app" : "apps"}`),
      ].filter(Boolean);
      S.refreshResult = parts.length
        ? L(`检测完成：${parts.join("，")}。`, `Detection complete: ${parts.join(", ")}.`)
        : L("检测完成，没有变化。", "Detection complete, no changes.");
      say(S.refreshResult);
    } catch (e) {
      S.refreshResult = L(`刷新检测失败：${e.message || "未知错误"}`, `Refresh detection failed: ${e.message || "Unknown error"}`);
      say(S.refreshResult, true);
    }
    S.refreshing = false;
    setData(S.data);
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
    await reload();
    window.dispatchEvent(new CustomEvent("agentnave:service-installed"));
  }

  async function connectAll(ids) {
    S.batch = true;
    renderAll();
    for (const id of ids) {
      const host = S.data.hosts.find((x) => x.id === id);
      if (host) await connect(host);
    }
    S.batch = false;
    renderAll();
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
      const title = L("请安装或更新本机服务", "Install or update local service");
      const desc = L("主助手通过 agentnave-mcp 启动 AgentNave，保存任务与协作历史。旧版服务需要先升级。", "Main assistants start AgentNave via agentnave-mcp to save task and collaboration history. Older services must be upgraded first.");
      el.replaceChildren(
        h("div.s-alert-body", {}, h("strong", {}, title), h("p", {}, desc)),
        h(
          "div.s-alert-actions",
          {},
          copyButton(S.data.service.command, L("复制命令", "Copy command")),
          button(L("安装本机服务", "Install local service"), ".primary", "install", installSvc),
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

  function showHost(match) {
    const host = S.data?.hosts?.find(match);
    if (!host) return;
    AN.settings?.openAppByHost?.(host);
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
    if (n("available")) kids.push(chip("var(--task)", L(`${n("available")} 未接入`, `${n("available")} not connected`)));
    if (attention) {
      const b = h("button.sum-chip", { type: "button" }, L(`${attention} 需要处理`, `${attention} needs attention`));
      b.addEventListener("click", () => showHost((x) => x.status === "needs_attention"));
      kids.push(b);
    }
    const reloads = hosts.filter(reloadPending).length;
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
    const refreshResult = $("refresh-result");
    if (refreshResult) refreshResult.textContent = S.refreshing ? "" : S.refreshResult;
    const refreshLegacy = $("refresh-hosts");
    if (refreshLegacy) {
      refreshLegacy.disabled = S.refreshing || S.batch;
      refreshLegacy.replaceChildren(
        ...(S.refreshing
          ? [h("i.spin", { "aria-hidden": "true" }), L("检测中…", "Detecting…")]
          : [L("刷新", "Refresh")]),
      );
      refreshLegacy.classList?.toggle?.("pending", S.refreshing);
    }
    const appsBadge = $("apps-badge") || $("hosts-badge");
    if (appsBadge) {
      const badgeParts = [];
      if (attention) badgeParts.push(L(`${attention} 个应用需要处理`, `${attention} app needs attention`));
      if (reloads) badgeParts.push(L(`${reloads} 个应用待重开`, `${reloads} restart pending`));
      if (faults) badgeParts.push(L(`${faults} 个应用连接中断`, `${faults} connection lost`));
      const badgeTip = badgeParts.join(L("、", ", "));
      appsBadge.hidden = !badgeParts.length;
      if (badgeTip) {
        appsBadge.setAttribute("title", badgeTip);
        appsBadge.setAttribute("aria-label", badgeTip);
      } else {
        appsBadge.removeAttribute?.("title");
        appsBadge.removeAttribute?.("aria-label");
      }
    }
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
          button(L("打开备份目录", "Open backup folder"), "", "reveal", async () => {
            try {
              const r = await post("/app/hosts/reveal-backups");
              say(r.message, !r.ok);
            } catch {
              say(L("无法打开备份目录", "Failed to open backup folder"), true);
            }
          }))));
  }

  // ---------------------------------------------------------------- per-host details & alerts
  function skillNode(host) {
    const s = host.skill;
    if (!s) return h("span.dim", {}, "—");
    if (s.state === "blocked")
      return h("span", {}, h("span.warn-text", {}, L("无法安装", "Cannot install")), h("span.sub", {}, L("· Skill 目录是符号链接（软链接），请改成普通文件夹", "· Skill folder is a symlink; replace it with a regular folder")));
    if (s.state === "manual")
      return h("span", {}, h("span.warn-text", {}, L("无法安装", "Cannot install")), h("span.sub", {}, L("· 暂未找到 Skill 目录，请检查根目录配置", "· Skill folder not found yet; check the root folder config")));
    if (host.status !== "connected") return h("span.dim", {}, L("接入时安装", "Installed on connect"));
    if (s.state === "app" && (!S.appVersion || s.version === S.appVersion)) return h("span", {}, `v${s.version}`);
    if (s.state === "app" && s.newer) return h("span", {}, `v${s.version}`, h("span.sub", {}, L("· 比 App 新", "· Newer than the App")));
    return h("span.warn-text", {}, L("未能安装，点「刷新」重试", "Failed to install; click “Refresh” to retry"));
  }

  function entryNode(host) {
    if (host.status === "available")
      return h("span", {}, h("span.chip", {}, "AgentNave"), h("span.sub", {}, L("接入后使用", "Used after connecting")));
    const kids = [h("span.chip", {}, ENTRY[host.entry] || "—")];
    if (host.entry === "other")
      kids.push(h("span.sub.block", {}, L("命令不是 App 提供的入口", "Command is not the entry provided by the App")));
    if (host.status !== "orphaned" && !host.has_host_env)
      kids.push(h("span.sub.block.warn-text", {}, L("缺少 AGENTNAVE_HOST", "Missing AGENTNAVE_HOST")));
    return h("span", {}, ...kids);
  }

  function detailRow(label, ...content) {
    return h("div.s-row.host-row", {},
      h("span.s-label", {}, label),
      h("div.s-control", {}, ...content.filter(Boolean)));
  }

  function readersText(host) {
    const readers = [...new Set((host.clients || []).map((client) => client.kind))];
    return readers.map((kind) => (kind === "desktop" ? L("桌面端", "Desktop") : "CLI")).join(" · ");
  }

  function renderHostDetails(host) {
    const id = host.id;
    const busy = S.busy.has(id);
    const orphan = host.status === "orphaned";
    const last = host.last_action;
    const readers = readersText(host);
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
        h("strong", {}, orphan ? L(`移除 ${host.label} 的残留条目？`, `Remove leftover entry for ${host.label}?`) : L(`断开 ${host.label} 的接入？`, `Disconnect ${host.label}?`)),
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
        button(orphan ? L("确认移除条目", "Remove entry") : L("确认断开", "Disconnect"), ".danger-solid", "confirm", () => removeEntry(host)),
      ),
    );
  }

  function renderHostDisconnect(host, showLabel = false) {
    if (host.status === "available") return null;
    const id = host.id;
    const busy = S.busy.get(id);
    const btn = busy === "remove"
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
    const labelText = showLabel
      ? L(`断开 ${host.label}`, `Disconnect ${host.label}`)
      : L("接入管理", "Connection");
    return h("div.s-wrap", { "data-host": id },
      detailRow(labelText, btn),
      S.confirm === id && !busy && h("div.app-disconnect-confirm", {}, confirmBlock(host)));
  }

  function renderHostConnectButton(host, { primary = true } = {}) {
    const id = host.id;
    const busy = S.busy.get(id);
    const svcOk = S.data?.service?.installed;
    const dis = !!busy;
    const out = [];
    if (host.status === "available") {
      if (!svcOk) out.push(h("span.fine", {}, S.install.busy ? L("正在安装本机服务…", "Installing local service…") : L("需先安装本机服务", "Install local service first")));
      out.push(busy === "connect"
        ? spinBtn(L("接入中…", "Connecting…"), primary ? ".primary" : "")
        : button(L("接入", "Connect"), primary ? ".primary" : "", "connect", () => connect(host), dis || !svcOk || S.batch));
    } else if (host.status === "needs_attention") {
      out.push(busy === "connect"
        ? spinBtn(L("重试中…", "Retrying…"), ".primary")
        : button(L("重试接入", "Retry"), ".primary", "connect", () => connect(host), dis || !svcOk));
    } else if (host.status === "connected" && host.launcher?.stale && svcOk) {
      out.push(busy === "connect"
        ? spinBtn(L("切换中…", "Switching…"), ".primary")
        : button(L("改用新启动器", "Use new launcher"), ".primary", "connect", () => connect(host), dis));
    }
    return out;
  }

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

  const HOST_CLI_CHOICES = [
    ["subagent", L("用主助手自己的子代理", "Main assistant’s own subagent")],
    ["launch", L("由 AgentNave 另开", "Started by AgentNave")],
    ["skip", L("改用其他应用", "Use another app")],
  ];

  function renderHostCliRow(host) {
    const boss = host.status === "connected" && S.hostCli?.bosses.find((row) => row.keys.includes(host.id));
    if (!boss) return null;
    const choice = S.hostCli.choices[host.id]
      || boss.keys.map((key) => S.hostCli.choices[key]).find(Boolean)
      || host.default_host_cli
      || "subagent";
    const label = L("同款 CLI 的任务", "Tasks for its own CLI");
    const tip = L(
      "工位或任务用的 CLI 和当前主助手相同时（比如在 Claude Code 里派给 Claude 的任务）怎么执行。用主助手自己的子代理：用自带子代理完成，不经过 AgentNave。由 AgentNave 另开：另启动一个同款 CLI，共用账号额度。改用其他应用：跳过它，换用备选或其他应用。开会不受影响。",
      "How a task runs when its seat or CLI matches the main assistant (say, a Claude task sent from Claude Code). Main assistant’s own subagent: runs with its built-in subagent without AgentNave. Started by AgentNave: launches another CLI copy sharing account quota. Use another app: skips it for a fallback or another app. Meetings are unaffected.",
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

  // ---------------------------------------------------------------- reload / fault copies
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
      ["daemon", "gateway"].includes(copy.kind) && AN.settings?.settingTip?.(L("这是应用在后台常驻的进程，关掉窗口也不会退出；它重启后才会用上新配置。", "This is the app’s resident background process; closing the window doesn’t stop it, and it only picks up the new config after a restart.")));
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

  function reloadNote(host) {
    const id = host.id;
    const busy = S.busy.get(id);
    const [title, detail] = RELOAD_REASONS[host.reload.reason] || RELOAD_REASONS.config;
    const trust = !host.trust && host.reload.reason === "unverified" && !host.reload.connections
      ? L("若该应用从未连接过 AgentNave，可能需要在应用内确认信任「agentnave」后才会启动服务。", "If this app has never connected to AgentNave, you may need to trust “agentnave” inside it before the service starts.")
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

  // Always-visible alerts for one host row (rendered outside the Advanced fold).
  function renderHostAlerts(host, multi = false) {
    const id = host.id;
    const busy = S.busy.get(id);
    const orphan = host.status === "orphaned";
    const prefix = multi ? `${host.label}：` : "";
    const out = [];
    const local = S.localErr.get(id);
    const last = host.last_action;
    if (local) {
      out.push(h("div.hc-note.error", { role: "alert", "data-host": id }, `${prefix}${local}`));
    } else if (last && !last.ok) {
      out.push(h("div.hc-note.error.hc-reload", { role: "alert", "data-host": id },
        h("div.hc-reload-head", {},
          h("div", {}, `${prefix}${last.message}`,
            h("small", {}, `${relTime(last.at)}${host.status === "needs_attention" ? L(" · 修好后点「重试接入」", " · Click “Retry” after fixing") : ""}`)),
          host.status === "needs_attention" && renderHostConnectButton(host))));
    } else if (host.attention) {
      out.push(h("div.hc-note.error.hc-reload", { role: "alert", "data-host": id },
        h("div.hc-reload-head", {},
          h("div", {}, `${prefix}${host.attention.message}`),
          host.status === "needs_attention" && renderHostConnectButton(host))));
    } else if (host.status === "needs_attention") {
      out.push(h("div.hc-note.error.hc-reload", { role: "alert", "data-host": id },
        h("div.hc-reload-head", {},
          h("div", {}, L(`${prefix}接入配置需要处理`, `${prefix}Connection needs attention`)),
          renderHostConnectButton(host))));
    }
    if (host.fault) {
      out.push(faultNote(host));
      const copies = host.fault?.copies || [];
      if (copies.length) out.push(h("div.host-copies", { "data-fault-copies": "" }, ...copies.map((copy) => copyRow(host, copy))));
    }
    if (reloadPending(host)) {
      out.push(reloadNote(host));
      const copies = host.reload?.copies || [];
      if (copies.length) out.push(h("div.host-copies", {}, ...copies.map((copy) => copyRow(host, copy))));
    }
    if (host.fault || reloadPending(host)) {
      const pending = S.copyConfirm?.id === id && !busy && copyAction(host, S.copyConfirm);
      if (pending) out.push(copyConfirmBlock(host, S.copyConfirm, pending));
    }
    if (orphan) {
      out.push(h("div.hc-note.info", { "data-host": id },
        L(`本机已检测不到 ${host.label}，但它的配置里还留着 agentnave 条目。留着不影响使用；不再需要时可在下方「高级」里移除。`, `${host.label} is no longer detected locally, but its config still has the agentnave entry. Leaving it is harmless; remove it under “Advanced” below if no longer needed.`)));
    }
    if (host.shadowed_by) {
      out.push(h("div.hc-note.info", { "data-host": id },
        L(`${prefix}项目级配置 `, `${prefix}Project config `), h("code", {}, shortPath(host.shadowed_by)),
        L(" 里也有 agentnave 条目，在那个项目里会优先使用它。App 只看不改项目级配置。", " also has an agentnave entry, which takes precedence in that project. The App never modifies project configs.")));
    }
    if (host.launcher?.stale) {
      out.push(h("div.hc-note.info.hc-reload", { "data-host": id },
        h("div.hc-reload-head", {},
          h("div", {},
            L(`${prefix}配置里的启动器与当前安装不一致（当前为 `, `${prefix}Configured launcher differs from this installation (currently `),
            h("code", {}, shortPath(host.launcher.current || "")),
            L("）；点「改用新启动器」会更新为 ", "); click “Use new launcher” to update it to "),
            h("code", {}, shortPath(host.launcher.expected || ""))),
          renderHostConnectButton(host))));
    }
    return out.filter(Boolean);
  }

  // Unified uninstalled apps fold + other MCP agents setup prompt (Rule 7).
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
    const skillStep = skills ? L(
      `然后把 ${skills} 里的 agentnave-manager 文件夹（有 agentnave-handover 的话也带上）整个复制到你的用户级 Skill 目录；你不支持 Skill 的话，改为每次用 AgentNave 前先读 ${skills}/agentnave-manager/SKILL.md。`,
      ` Then copy the agentnave-manager folder (and agentnave-handover, if present) from ${skills} into your user-level Skill directory; if you do not support Skills, read ${skills}/agentnave-manager/SKILL.md before each use of AgentNave instead.`,
    ) : "";
    const prompt = L(
      `请把 AgentNave 接入你自己：在你的用户级（全局）MCP 配置里加一个名为 agentnave 的本机 STDIO 服务，command 为 ${launcher}，不带参数和环境变量。${skillStep}写入前备份原文件，其他内容原样保留；完成后告诉我改了哪些文件，以及要不要重开会话才能生效。`,
      `Connect AgentNave to yourself: add a local STDIO server named agentnave to your user-level (global) MCP configuration, with command ${launcher} and no arguments or environment variables.${skillStep} Back up each file before writing and leave everything else as it is; then tell me which files you changed and whether I need to restart the session for it to take effect.`,
    );
    const copy = copyButton(prompt, L("复制接入提示词", "Copy setup prompt"));
    copy.setAttribute("aria-label", L("复制接入提示词", "Copy setup prompt"));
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
            renderHostDisconnect(host))));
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
    else reload();
  });

  AN.hosts = {
    get data() { return S.data; },
    isRefreshing: () => S.refreshing,
    isBatch: () => S.batch,
    isBusy: (id) => S.busy.has(id),
    appKeyOfHost,
    reloadPending,
    hostState,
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
    renderHostDisconnect,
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
      if (attempt < 10) { setTimeout(() => boot(attempt + 1), 1000); return; }
      say(L("无法读取接入状态，请稍后点「刷新」重试。", "Failed to load connection status; click “Refresh” to retry."), true);
      $("hosts-summary")?.replaceChildren(h("span.dim", {}, L("读取失败", "Load failed")));
    }
  })();
}
