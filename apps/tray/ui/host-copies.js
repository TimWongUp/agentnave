"use strict";
{
  const { h, L, post } = AN;
  const shortPath = (p) =>
    String(p || "").replace(/^(\/Users|\/home)\/[^/]+|^[A-Za-z]:\\Users\\[^\\/]+/, "~");

  const copyAct = (copy) => (copy.kind === "cli" ? `copy-cli-${copy.pid}` : `copy-${copy.kind}`);
  const sameCopy = (a, b) =>
    a?.kind === b?.kind && (a.kind !== "cli" || (a.pid === b.pid && a.since === b.since));

  const hostName = (host) => AN.i18nCodes?.hostLabel?.(host) || host?.label || "";
  const hostReopenText = (host, kind) => AN.i18nCodes?.hostReopen?.(host, kind) || host?.reopen?.[kind] || "";

  function cliCopyAction(host, copy) {
    // Ending a session is a Unix signal; other platforms only list it so the window can be found.
    if (!host.cli_copy_stop || !copy.pid || !copy.since) return null;
    const where = [copy.terminal, copy.cwd && shortPath(copy.cwd)].filter(Boolean).join(" · ");
    const lead = where
      ? L(`将结束 ${where} 的终端会话。`, `This will end the terminal session in ${where}. `)
      : L("将结束这个终端会话。", "This will end this terminal session. ");
    const resume = L("进行中的回合会中断", "Any running turn will be interrupted");
    const reopenCli = hostReopenText(host, "cli");
    const consequence = reopenCli
      ? `${lead}${resume}${L("。重开方法：", ". How to reopen: ")}${reopenCli}`
      : `${lead}${resume}${L("。", ".")}`;
    return [
      L("结束", "End"),
      L("结束中…", "Ending…"),
      L("结束这个终端会话？", "End this terminal session?"),
      consequence,
    ];
  }

  function faultTime(atMs) {
    const ms = Number(atMs);
    if (!Number.isFinite(ms) || ms <= 0) return "";
    const date = new Date(ms);
    if (Number.isNaN(date.getTime())) return "";
    const now = new Date();
    const time = AN.formatTime
      ? AN.formatTime(date, { hour: "2-digit", minute: "2-digit", hour12: false })
      : date.toLocaleTimeString(L("zh-CN", "en-US"), { hour: "2-digit", minute: "2-digit", hour12: false });
    if (date.toDateString() === now.toDateString()) return time;
    return `${AN.formatDate ? AN.formatDate(date) : date.toLocaleDateString(L("zh-CN", "en-US"))} ${time}`;
  }

  function reopenFallback(host) {
    const kind = host.id === "claude-desktop" ? "desktop" : host.reopen?.app || host.reopen_codes?.app ? "app" : "cli";
    return hostReopenText(host, kind) || host.reload_hint || "";
  }

  function faultCopy(host) {
    const fault = host.fault || {};
    const label = hostName(host);
    const when = faultTime(fault.at_ms);
    const copies = Array.isArray(fault.copies) ? fault.copies : [];
    const otherLive = (host.reload?.connections || 0) > 0;
    const title = when
      ? L(`与 ${label} 的连接于 ${when} 中断`, `Connection to ${label} lost at ${when}`)
      : L(`与 ${label} 的连接已中断`, `Connection to ${label} lost`);
    let detail;
    const liveNote = otherLive ? L("其他连接正常。", " Other connections are unaffected.") : "";
    if (copies.length) {
      detail = L(
        `以下 ${copies.length > 1 ? `${copies.length} 个 ` : ""}${label} 会话打开时 AgentNave 服务退出了，请在对应窗口重连或重启。${liveNote}`,
        `The AgentNave service exited while the ${label} session${copies.length > 1 ? "s" : ""} below ${copies.length > 1 ? "were" : "was"} open. Reconnect or restart ${copies.length > 1 ? "them" : "it"}.${liveNote}`,
      );
    } else {
      detail = L(
        `某个 ${label} 会话打开时 AgentNave 服务退出了。窗口已关可直接点「知道了」，还开着就按下方方法重连或重启。${liveNote}`,
        `The AgentNave service exited while a ${label} session was open. If that window is already closed, click “Dismiss”; otherwise follow the steps below to reconnect or restart it.${liveNote}`,
      );
    }
    return { title, detail, copies, fallback: copies.length ? "" : reopenFallback(host) };
  }

  const cliCopyCwd = (copy) =>
    copy.kind === "cli" && copy.cwd
      ? h("p.hc-copy-cwd", {}, h("code", { title: copy.cwd }, shortPath(copy.cwd)))
      : null;

  const copyConfirmState = (id, copy) => ({
    id,
    kind: copy.kind,
    pid: copy.pid ?? null,
    since: copy.since ?? null,
    terminal: copy.terminal ?? null,
    cwd: copy.cwd ?? null,
  });

  const stopCopy = (host, copy, run, setError, renderAll) =>
    run(host.id, copyAct(copy), () =>
      post("/app/hosts/stop-copy", { id: host.id, pid: copy.pid, since: copy.since }),
    ).then((r) => {
      if (r && !r.ok) setError(host.id, r.message);
      renderAll();
      return r;
    });

  AN.hostCopies = { copyAct, sameCopy, cliCopyAction, cliCopyCwd, copyConfirmState, stopCopy, faultCopy, reopenFallback, shortPath };
}
