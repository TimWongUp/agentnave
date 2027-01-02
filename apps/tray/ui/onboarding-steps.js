"use strict";
// The first-run guide's rules, read from what the pages already load: when it opens, where it starts
// and what each of its steps offers. No text and no DOM: onboarding.js draws it.
window.ANOnboarding = (() => {
  // A row's product: one app has a row for each entry, account and folder it reads.
  const ALIASES = { workbuddy: "codebuddy", "claude-desktop": "claude" };
  const productOf = (id) => {
    const base = id.split("@")[0];
    return ALIASES[base] || base;
  };

  // The account whose sign-in a Claude row uses, or null for every other app.
  function claudeAccount(id) {
    if (productOf(id) !== "claude") return null;
    return id.startsWith("claude@") ? id.slice("claude@".length) : "default";
  }

  // Whether a dispatch already found this row's CLI signed out.
  function signedOut(id, members) {
    const account = id.startsWith("claude@") ? claudeAccount(id) : undefined;
    return (AN.providerHealth?.rows?.(members?.provider_health) || []).some((entry) =>
      entry.item?.code === "auth" && entry.provider === productOf(id) && (entry.account || undefined) === account);
  }

  // One available app connects as it is; several only when the App has tested them.
  function connectTargets(available) {
    return available.length === 1 ? available : available.filter((host) => host.tested);
  }

  function serviceState(hosts, status) {
    const state = status?.service?.state;
    if (["installing", "upgrading"].includes(state)) return { state: "busy" };
    if (hosts.service?.installed) return { state: "done" };
    if (state === "failed") return { state: "failed", error: status.service.error || "" };
    return { state: "todo" };
  }

  // Step 1: the local service and the apps found here. `checked` is what the guide ticks to start.
  function appsStep(hosts, status, members) {
    const targets = connectTargets(hosts.hosts.filter((host) => host.status === "available"));
    const rows = hosts.hosts.map((host) => ({
      id: host.id,
      boss: host.boss || productOf(host.id),
      mark: host.mark || host.id,
      label: AN.hostLabel ? AN.hostLabel(host) : host.label,
      status: host.status,
      checked: host.status === "connected" || targets.includes(host),
      signedOut: signedOut(host.id, members),
    }));
    const service = serviceState(hosts, status);
    const connected = rows.filter((row) => row.status === "connected");
    return {
      done: service.state === "done" && connected.length > 0,
      service,
      rows,
      connected: connected.length,
      connectedApps: new Set(connected.map((row) => productOf(row.id))).size,
    };
  }

  // Step 2: how the connected apps work together now. A decision-model or custom setup is offered back as
  // it is; with nothing on yet, splitting work is picked.
  function modeStep(orchestration, connected) {
    const document = orchestration?.document;
    const bosses = orchestration?.bosses || [];
    const used = document
      ? (bosses.length ? bosses.map((boss) => AN.settings.bossMode(document, boss)) : [document.preset])
      : [];
    const current = used.find((mode) => mode === "decision" || mode === "custom")
      || used.find((mode) => mode !== "off") || "off";
    return {
      done: current !== "off",
      locked: !connected || !document || Boolean(orchestration.error),
      current,
      keep: current === "decision" || current === "custom" ? current : null,
      picked: current === "off" ? "split" : current,
    };
  }

  // Both steps, or null while the hosts could not be read.
  function evaluate({ status, hosts, members, orchestration }) {
    if (!hosts?.hosts) return null;
    const apps = appsStep(hosts, status, members);
    return [apps, modeStep(orchestration, apps.connected)];
  }

  // Whether saving `mode` on step 2 changes anything: "keep current" keeps every boss as it is, and a
  // mode every boss is already on needs no write. Mixed bosses are brought onto the pick.
  function modeChanges(orchestration, mode) {
    const document = orchestration?.document;
    if (!document || !mode || mode === "decision" || mode === "custom") return false;
    const bosses = orchestration.bosses || [];
    return bosses.length
      ? bosses.some((boss) => AN.settings.bossMode(document, boss) !== mode)
      : document.preset !== mode;
  }

  // A user who connected an app is already set up.
  const isNewUser = ([apps]) => !apps.connected;

  // Whether the guide opens by itself: "show", "start" (show and remember it started), "no", or null
  // while that cannot be told. Only the user ends it, so a started guide opens again however much of
  // it is already done.
  function autoOpen(saved, steps) {
    if (saved === null) return null;
    if (saved === "active") return "show";
    if (saved) return "no";
    if (!steps?.[0]) return null;
    return isNewUser(steps) ? "start" : "no";
  }

  // The first step still open, else the last one.
  function startStep(steps) {
    const open = steps.findIndex((step) => !step?.done);
    return open < 0 ? steps.length - 1 : open;
  }

  return { evaluate, autoOpen, startStep, modeChanges, claudeAccount };
})();
