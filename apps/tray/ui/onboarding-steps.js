"use strict";
// The first-run guide's rules, read from what the pages already load: when it opens, where it starts
// and what each of its steps offers. No text and no DOM: onboarding.js draws it.
window.ANOnboarding = (() => {
  const SCENES = ["task", "discussion"];
  // Connecting a boss confirms its CLI, so a confirmed employee is any CLI in a scene's list.
  const employeeNames = (document) => [
    ...new Set(SCENES.flatMap((scene) => Object.keys(document?.modes?.[scene] || {}))),
  ];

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

  // Step 1: the local service and the bosses found here. `checked` is what the guide ticks to start.
  function bossStep(hosts, status) {
    const targets = connectTargets(hosts.hosts.filter((host) => host.status === "available"));
    const rows = hosts.hosts.map((host) => ({
      id: host.id,
      mark: host.mark || host.id,
      label: host.label,
      status: host.status,
      checked: host.status === "connected" || targets.includes(host),
    }));
    const service = serviceState(hosts, status);
    const connected = rows.filter((row) => row.status === "connected").length;
    return { done: service.state === "done" && connected > 0, service, rows, connected };
  }

  // Step 2: the CLIs installed here, and any confirmed one that has since gone.
  function employeeStep(members) {
    const confirmed = employeeNames(members.document);
    const detected = members.detected || {};
    const installed = Object.keys(detected).filter((id) => detected[id]?.installed);
    const rows = [...new Set([...installed, ...confirmed])].map((id) => ({
      id,
      confirmed: confirmed.includes(id),
      installed: installed.includes(id),
      error: detected[id]?.error || null,
    }));
    return { done: confirmed.length > 0, rows, count: confirmed.length };
  }

  // Step 3: how the bosses use the employees now. A decision-model or custom setup is offered back as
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

  // The three steps that ask something, or null while the hosts could not be read. The employee step
  // is null while the employees cannot be.
  function evaluate({ status, hosts, members, orchestration }) {
    if (!hosts?.hosts) return null;
    const boss = bossStep(hosts, status);
    const employees = members && !members.error ? employeeStep(members) : null;
    return [boss, employees, modeStep(orchestration, boss.connected)];
  }

  // Whether saving `mode` on step 3 changes anything: "keep current" keeps every boss as it is, and a
  // mode every boss is already on needs no write. Mixed bosses are brought onto the pick.
  function modeChanges(orchestration, mode) {
    const document = orchestration?.document;
    if (!document || !mode || mode === "decision" || mode === "custom") return false;
    const bosses = orchestration.bosses || [];
    return bosses.length
      ? bosses.some((boss) => AN.settings.bossMode(document, boss) !== mode)
      : document.preset !== mode;
  }

  // A user who connected a boss and confirmed an employee is already set up.
  const isNewUser = ([boss, employees]) => !boss.connected || !employees.count;

  // Whether the guide opens by itself: "show", "start" (show and remember it started), "no", or null
  // while that cannot be told. Only the user ends it, so a started guide opens again however much of
  // it is already done.
  function autoOpen(saved, steps) {
    if (saved === null) return null;
    if (saved === "active") return "show";
    if (saved) return "no";
    if (!steps?.[1]) return null;
    return isNewUser(steps) ? "start" : "no";
  }

  // The first step still open, else the summary after them.
  function startStep(steps) {
    const open = steps.findIndex((step) => !step?.done);
    return open < 0 ? steps.length : open;
  }

  return { evaluate, autoOpen, startStep, modeChanges };
})();
