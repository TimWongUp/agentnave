"use strict";
{
  const PROVIDER_NAMES = {
    codex: "Codex CLI",
    claude: "Claude Code",
    codebuddy: "CodeBuddy Code",
    grok: "Grok CLI",
    antigravity: "Antigravity CLI",
    pi: "Pi Coding Agent",
    deepseek: "DeepSeek Harness",
    opencode: "OpenCode",
    acp: "ACP CLI",
    zcode: "ZCode",
  };
  // The user's freezes of one CLI, by account and model; "*" is every one of them.
  function freezes(result, provider, frozen) {
    for (const [account, models] of Object.entries(frozen || {})) {
      const all = account === "*";
      for (const [model, until] of Object.entries(models || {}))
        result.push({ provider, ...(all ? {} : { account }), ...(model === "*" ? {} : { model }), item: { code: "frozen", until, all } });
    }
  }
  // Each record of one CLI's entry, or of one named account's, which has the same shape; `account`
  // is the account's id and is absent for the default account.
  function collect(result, provider, group, account) {
    const at = account ? { account } : {};
    if (group?.default) result.push({ provider, ...at, item: group.default });
    for (const [model, item] of Object.entries(group?.models || {})) result.push({ provider, ...at, model, item });
    for (const [quotaGroup, item] of Object.entries(group?.groups || {})) result.push({ provider, ...at, quotaGroup, item });
  }
  function rows(providers) {
    const result = [];
    for (const [provider, group] of Object.entries(providers || {})) {
      if (group?.code) result.push({ provider, item: group });
      freezes(result, provider, group?.frozen);
      collect(result, provider, group);
      for (const [account, entry] of Object.entries(group?.accounts || {})) collect(result, provider, entry, account);
    }
    return result.filter(({ item }) => {
      if (item?.code === "auth" && item.until == null) return true;
      const end = Date.parse(item?.until), now = Date.now();
      if (item?.code === "frozen") return end > now;
      return ["auth", "billing", "quota"].includes(item?.code) && end > now && end <= now + 8 * 86400000;
    });
  }
  // The CLI's name, with the account's after it when the record is a named account's; `labels`
  // maps an account id to the name its owner gave it.
  function name(row, labels) {
    const base = PROVIDER_NAMES[row.provider] || row.provider;
    return row.account ? `${base}（${labels?.[row.account] || row.account}）` : base;
  }
  function reason(item, L) {
    if (item.code === "frozen") return item.all ? L("已冻结（全部账号）", "Frozen (all accounts)") : L("已冻结", "Frozen");
    return { quota: L("额度用完", "Quota exhausted"), billing: L("余额不足或欠费", "Insufficient balance or unpaid bill"), auth: L("未登录或登录失效", "Not signed in or session expired") }[item.code];
  }
  function recovery(item, L) {
    if (item.code === "auth") return L("重新登录后点“立即恢复”", "Sign in again, then select “Resume now”");
    const date = new Date(item.until), now = new Date();
    const time = AN.formatTime
      ? AN.formatTime(date, { hour: "2-digit", minute: "2-digit", hour12: false })
      : date.toLocaleTimeString(L("zh-CN", "en-US"), { hour: "2-digit", minute: "2-digit", hour12: false });
    const day = date.toDateString() === now.toDateString()
      ? ""
      : `${AN.formatDate ? AN.formatDate(date) : date.toLocaleDateString(L("zh-CN", "en-US"))} `;
    if (item.code === "frozen") return L(`${day}${time} 自动恢复`, `Resumes automatically at ${day}${time}`);
    if (item.code === "billing")
      return L(`充值或处理账单后点“立即恢复”（否则约 ${day}${time} 自动重试）`, `Top up or settle billing, then select “Resume now” (otherwise retries around ${day}${time})`);
    return L(`约 ${day}${time} 恢复`, `Resumes around ${day}${time}`);
  }
  // What the tray's clear route needs to take exactly this row away.
  const clearBody = (row) => ({ provider: row.provider, account: row.account, model: row.model, group: row.quotaGroup, ...(row.item.code === "frozen" ? { frozen: true } : {}) });
  const DISMISSED = "agentnave.providerHealthDismissed";
  function dismissed() {
    try { return localStorage.getItem(DISMISSED); } catch { return null; }
  }
  function bindClose(box) {
    const close = box.querySelector(".provider-health-close");
    if (!close || close.dataset.bound) return;
    close.dataset.bound = "1";
    close.addEventListener("click", () => {
      try { localStorage.setItem(DISMISSED, box.dataset.key || ""); } catch { /* Closed for this view only. */ }
      box.hidden = true;
    });
  }
  async function refresh(box) {
    if (!box) return;
    try {
      const response = await fetch("/app/provider-health", { cache: "no-store" });
      if (!response.ok) return;
      const data = await response.json(), L = AN.L || ((zh) => zh), grouped = new Map();
      for (const row of rows(data.providers)) {
        const key = JSON.stringify([row.provider, row.account, row.item.code, row.item.until]);
        if (!grouped.has(key)) grouped.set(key, []);
        grouped.get(key).push(row);
      }
      const texts = [...grouped.values()].map(group => {
        const first = group[0], models = group.filter(row => row.model).length;
        const scopes = group.filter(row => row.quotaGroup).map(row => row.quotaGroup);
        const affected = [
          models
            ? (AN.plural
              ? AN.plural(models, "{count} 个模型暂停派活", "{count} model paused", "{count} models paused")
              : L(`${models} 个模型暂停派活`, `${models} model${models === 1 ? "" : "s"} paused`))
            : "",
          ...scopes.map(name => L(`${name} 暂停派活`, `${name} paused`)),
        ];
        if (group.some(row => !row.model && !row.quotaGroup)) affected.unshift(L("暂停派活", "Dispatch paused"));
        const comma = L("，", ", ");
        return `${name(first, data.accounts)} ${reason(first.item, L)}${comma}${affected.filter(Boolean).join(L("、", ", "))}${comma}${recovery(first.item, L)}`;
      });
      // One line only: the first warning, then how many more; the full list is the tooltip.
      const list = box.querySelector(".provider-health-lines") || box;
      const more = texts.length > 1 ? L(`；另有 ${texts.length - 1} 项`, `; ${texts.length - 1} more`) : "";
      list.textContent = texts.length ? `⚠ ${texts[0]}${more}` : "";
      list.title = texts.join("\n");
      bindClose(box);
      // A closed warning stays closed until what it says changes.
      box.dataset.key = texts.join("\n");
      box.hidden = !texts.length || box.dataset.key === dismissed();
    } catch { /* Keep the previous warning when a refresh fails. */ }
  }
  AN.providerHealth = { names: PROVIDER_NAMES, rows, name, reason, recovery, clearBody, refresh };
}
