"use strict";
// Settings → Specialists: Skill library, local stdio MCP library, what the CLIs already have, and Agent proposal
// confirmation UI (ADR-0162). Loaded before bots-settings.js.
{
  const { h, L } = AN;
  const ID_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
  const RESERVED_MCP = new Set(["agentnave", "agentnave-lib", "agn"]);

  const slugId = (raw) =>
    String(raw || "")
      .toLowerCase()
      .replace(/[^a-z0-9_]+/g, "-")
      .replace(/^[-_]+|[-_]+$/g, "")
      .slice(0, 64);

  const normRoot = (root) => String(root || "").replace(/[\\/]+$/, "").toLowerCase();
  const skillMatchKey = (item) => `${normRoot(item.root)}\0${item.path}`;
  const skillPath = (skill) => ({ "data-skill-path": `${skill.root.replace(/[\\/]+$/, "")}/${skill.path}` });
  const isNativeMcp = (mcp, nativeNames) => {
    const set = new Set((nativeNames || []).map((n) => String(n).toLowerCase()));
    return set.has(String(mcp.id || "").toLowerCase()) || set.has(String(mcp.name || "").toLowerCase());
  };

  const btn = (label, onClick, attrs = {}, cls = "") => {
    const node = h(`button${cls}`, { type: "button", ...attrs }, label);
    node.addEventListener("click", onClick);
    return node;
  };
  const field = (label, control) => h("label.bot-field", {}, h("span", {}, label), control);
  const textInput = (value, attrs = {}) => {
    const node = h("input", {
      type: "text",
      spellcheck: "false",
      autocomplete: "off",
      autocorrect: "off",
      autocapitalize: "off",
      ...attrs,
    });
    node.value = value ?? "";
    return node;
  };
  const guardImeEnter = (input, onEnter) => {
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        onEnter();
      }
    });
  };

  // Track per-MCP test results in memory across re-renders within the session.
  const mcpTestResults = new Map();

  function parseEnvLines(text) {
    const env = {};
    for (const rawLine of String(text || "").split(/\r?\n/)) {
      const line = rawLine.trim();
      if (!line) continue;
      const eq = line.indexOf("=");
      if (eq <= 0) throw new Error(L(`环境变量格式应为 KEY=VALUE：${line}`, `Expected KEY=VALUE: ${line}`));
      const k = line.slice(0, eq).trim();
      const v = line.slice(eq + 1);
      if (!k || k.includes("=")) throw new Error(L(`无效环境变量名：${k}`, `Invalid env key: ${k}`));
      env[k] = v;
    }
    return env;
  }

  function parseKeyLines(text) {
    const seen = new Set();
    const out = [];
    for (const rawLine of String(text || "").split(/\r?\n/)) {
      const k = rawLine.trim();
      if (!k) continue;
      if (k.includes("=")) throw new Error(L(`密钥环境变量只填名称（不含值）：${k}`, `Enter key names only (no '='): ${k}`));
      if (!seen.has(k)) {
        seen.add(k);
        out.push(k);
      }
    }
    return out;
  }

  // ---------------------------------------------------------------- Agent proposals banner
  // What one proposal changes, by the specialist it is for: each skill and MCP server once, with
  // what it does; a skill's path stays in its tooltip, its folder is named once per list.
  function proposalSections(prop, library, hooks) {
    const byId = (items) => new Map((items || []).map((item) => [item.id, item]));
    const [oldSkills, oldMcps] = [byId(library?.skills), byId(library?.mcps)];
    const [newSkills, newMcps] = [byId(prop.skills), byId(prop.mcps)];
    const placed = new Set();
    const resolve = (ids, added, old) => (ids || []).map((id) => added.get(id) || old.get(id) || { id, name: id });
    const take = (kind, ids, added, old) => (ids || []).map((id) => {
      placed.add(`${kind}:${id}`);
      return added.get(id) || old.get(id) || { id, name: id };
    });
    const row = (item, old, extra, tip) => h("li.bot-proposal-item", { title: tip || null },
      h("b", {}, item.name),
      old.has(item.id) && (item.command ? newMcps : newSkills).has(item.id)
        && h("span.bot-skill-badge.is-warn", {}, L("更新库中已有项", "Updates library entry")),
      item.description && h("span.s-muted", {}, item.description),
      extra);
    const skillList = (items) => items.length > 0 && h("div.bot-proposal-group", { "data-kind": "skills" },
      h("div.bot-proposal-label", {}, AN.plural(items.length, "技能 {count} 项", "{count} Skill", "{count} Skills"),
        ...[...new Set(items.map((item) => item.root).filter(Boolean))].map((root) => h("code", {}, root))),
      h("ul.bot-proposal-list", {}, ...items.map((item) => row(item, oldSkills, null, item.root && `${item.root}/${item.path}`))));
    const mcpList = (items) => items.length > 0 && h("div.bot-proposal-group", { "data-kind": "mcps" },
      h("div.bot-proposal-label", {}, `MCP ${items.length}`),
      h("ul.bot-proposal-list", {}, ...items.map((item) => row(item, oldMcps,
        item.command && h("code", {}, [item.command, ...(item.args || [])].join(" "))))));

    const section = (title, id, head, assignment) => {
      const removed = [
        ...resolve(assignment?.remove_skills, newSkills, oldSkills),
        ...resolve(assignment?.remove_mcps, newMcps, oldMcps),
      ].map((item) => item.name);
      return h("section.bot-proposal-bot", { "data-proposal-bot": id },
        h("div.bot-name-row", {}, h("b.bot-name", {}, title), h("span.bot-id-tag", {}, id)),
        ...head,
        skillList(take("skill", assignment?.add_skills, newSkills, oldSkills)),
        mcpList(take("mcp", assignment?.add_mcps, newMcps, oldMcps)),
        removed.length > 0 && h("p.bot-proposal-removed", {}, L(`移除：${removed.join("、")}`, `Removes: ${removed.join(", ")}`)));
    };
    const assignments = new Map((prop.bot_assignments || []).map((item) => [item.bot, item]));
    const sections = (prop.new_bots || []).map((bot) => {
      const assignment = assignments.get(bot.id);
      assignments.delete(bot.id);
      const picks = [bot, ...(bot.fallbacks || []).filter((pick) => pick && typeof pick === "object")].map(hooks.pickText);
      return section(L(`新员工：${bot.name}`, `New specialist: ${bot.name}`), bot.id, [
        h("p.bot-desc", {}, bot.description),
        h("dl.bot-proposal-seat", {},
          ...picks.flatMap((text, index) => [
            h("dt", {}, index ? L(`备选 ${index}`, `Fallback ${index}`) : L("固定工位", "Seat")),
            h("dd", {}, text)])),
        bot.persona && h("details.bot-proposal-persona", {},
          h("summary", {}, L("人设", "Persona")),
          h("pre", {}, bot.persona)),
      ], assignment);
    });
    for (const [id, assignment] of assignments) sections.push(section(hooks.botName(id), id, [], assignment));
    const loose = (kind, items) => (items || []).filter((item) => !placed.has(`${kind}:${item.id}`));
    const [skills, mcps] = [loose("skill", prop.skills), loose("mcp", prop.mcps)];
    if (skills.length || mcps.length) {
      sections.push(h("section.bot-proposal-bot", {},
        h("div.bot-name-row", {}, h("b.bot-name", {}, L("只加入库，不分配给员工", "Library only, not assigned"))),
        skillList(skills), mcpList(mcps)));
    }
    return sections;
  }

  function renderProposals(container, libState, hooks) {
    const proposals = Array.isArray(libState?.proposals) ? libState.proposals : [];
    container.hidden = proposals.length === 0;
    if (!proposals.length) {
      container.replaceChildren();
      return;
    }
    const configured = libState?.configured_secret_keys || {};
    container.replaceChildren(
      ...proposals.map((prop) => {
        const secretInputs = new Map(); // `${mcpId}\0${key}` -> input element
        for (const m of prop.mcps || []) {
          const have = new Set(configured[m.id] || []);
          for (const key of m.secret_env_keys || []) {
            if (!have.has(key)) {
              const inp = h("input", {
                type: "password",
                autocomplete: "off",
                placeholder: L(`可选：填写 ${m.id} 的 ${key}`, `Optional: ${key} for ${m.id}`),
                "data-proposal-secret": `${m.id}:${key}`,
              });
              secretInputs.set(`${m.id}\0${key}`, inp);
            }
          }
        }

        const secretBox = secretInputs.size
          ? h("div.bot-proposal-secrets", {},
              ...[...secretInputs.entries()].map(([compound, inp]) => {
                const [mcpId, key] = compound.split("\0");
                return h("label.bot-proposal-secret-row", {}, h("code", {}, `${mcpId}.${key}`), inp);
              }))
          : null;

        const confirmBtn = btn(
          L("同意并应用", "Approve & apply"),
          () => hooks.write(async () => {
            const secret_values = {};
            for (const [compound, inp] of secretInputs.entries()) {
              const val = inp.value;
              if (!val) continue;
              const [mcpId, key] = compound.split("\0");
              (secret_values[mcpId] ||= {})[key] = val;
            }
            const body = { id: prop.id };
            if (prop.proposal_sha256) body.proposal_sha256 = prop.proposal_sha256;
            if (Object.keys(secret_values).length) body.secret_values = secret_values;
            const res = await AN.post("/app/bots/library/proposals/confirm", body);
            if (res?.members_document) hooks.applyMembers?.(res.members_document);
            await hooks.reload();
            const failure = res?.failures?.[0];
            if (failure) hooks.say(failure.error || L("已应用，但部分宿主规则同步失败", "Applied, but some host rule updates failed"), true);
            else hooks.say(L("已应用主管提议", "Proposal applied"));
          }),
          { disabled: hooks.isMigrationBlocked() },
          ".primary.bot-proposal-confirm",
        );
        const rejectBtn = btn(
          L("拒绝", "Reject"),
          () => hooks.write(async () => {
            await AN.post("/app/bots/library/proposals/reject", { id: prop.id });
            await hooks.reload();
            hooks.say(L("已拒绝该提议", "Proposal rejected"));
          }),
          {},
          ".bot-proposal-reject",
        );

        return h("article.s-card.bot-proposal-card", { "data-proposal-id": prop.id },
          h("div.bot-proposal-head", {},
            h("strong", {}, L(`待确认提议（来自 ${prop.source_host}）`, `Pending proposal (from ${prop.source_host})`)),
            h("div.bot-proposal-actions", {}, rejectBtn, confirmBtn)),
          h("p.bot-proposal-summary", {}, prop.summary),
          ...proposalSections(prop, libState?.library, hooks),
          secretBox);
      }),
    );
  }

  // ---------------------------------------------------------------- Skills Library tab
  function openSkillModal(existing, libState, hooks) {
    const taken = new Set((libState?.library?.skills || []).map((s) => s.id).filter((id) => id !== existing?.id));
    const name = textInput(existing?.name || "", { name: "name", placeholder: L("例如：ChatCut 视频剪辑", "e.g. Video Editing") });
    const id = textInput(existing?.id || "", existing ? { name: "id", readonly: "" } : { name: "id", placeholder: "chatcut-editing" });
    const description = textInput(existing?.description || "", { name: "description", maxlength: "500", placeholder: L("可选简介", "Optional description") });
    const root = textInput(existing?.root || "", { name: "root", placeholder: L("技能库目录绝对路径", "Absolute library directory path") });
    const path = textInput(existing?.path || "", { name: "path", placeholder: "my-skill/SKILL.md" });
    let idTouched = Boolean(existing);
    name.addEventListener("input", () => {
      if (!idTouched) {
        let base = slugId(name.value) || "skill";
        let cand = base;
        for (let n = 2; taken.has(cand); n += 1) cand = `${base}-${n}`;
        id.value = name.value.trim() ? cand : "";
      }
    });
    if (!existing) id.addEventListener("input", () => { idTouched = true; });

    const submit = async () => {
      const skill = {
        id: id.value.trim(),
        name: name.value.trim(),
        description: description.value.trim(),
        root: root.value.trim(),
        path: path.value.trim(),
      };
      if (!ID_RE.test(skill.id)) throw new Error(L("ID 仅支持小写字母、数字、- 和 _", "Invalid ID"));
      if (!skill.name) throw new Error(L("请填写技能名称", "Name is required"));
      if (!skill.root || !skill.path) throw new Error(L("请填写目录和相对路径", "Root and path are required"));
      await AN.post("/app/bots/library/skills/save", { skill });
      await hooks.reload();
      hooks.say(existing ? L("技能已更新", "Skill updated") : L("已添加到技能库", "Skill added"));
    };

    const dlg = hooks.openDialog({
      title: existing ? L("编辑技能", "Edit skill") : L("手动添加技能", "Add skill"),
      body: [
        field(L("名称", "Name"), name),
        field(L("标识（ID）", "ID"), id),
        field(L("简介", "Description"), description),
        field(L("库目录", "Root"), root),
        field(L("相对路径", "Path"), path),
      ],
      confirm: L("保存", "Save"),
      submit,
    });
    guardImeEnter(name, () => dlg?.ok?.click?.());
  }

  async function openScanSkillsFlow(hooks) {
    let scanned;
    try {
      scanned = await AN.post("/app/bots/library/skills/scan-folder", {});
    } catch (error) {
      hooks.say(error.message, true);
      return;
    }
    if (scanned?.cancelled) return;
    const found = Array.isArray(scanned?.skills) ? scanned.skills : [];
    if (!found.length) {
      hooks.say(L("所选目录下未找到 SKILL.md", "No SKILL.md found in the selected folder"));
      return;
    }
    const checks = found.map((item) => {
      const cb = h("input", {
        type: "checkbox",
        checked: !item.already_in_library ? "" : null,
        disabled: item.already_in_library ? "" : null,
      });
      cb.checked = !item.already_in_library;
      return { item, cb };
    });
    const list = h("div.bot-lib-pick-list", {},
      ...checks.map(({ item, cb }) =>
        h("label.bot-lib-pick-row", {},
          cb,
          h("div.bot-lib-pick-main", {},
            h("div.bot-lib-pick-head", {},
              h("b", {}, item.name),
              h("code", {}, item.path),
              item.already_in_library && h("span.bot-skill-badge.is-ok", {}, L("已在库中", "In library"))),
            item.description && h("p.s-muted", {}, item.description)))));

    hooks.openDialog({
      title: L(`导入技能（共发现 ${found.length} 项）`, `Import skills (${found.length} found)`),
      body: [h("code.bot-path", {}, scanned.root || ""), list],
      confirm: L("导入所选", "Import selected"),
      submit: async () => {
        const selected = checks
          .filter(({ cb, item }) => cb.checked && !item.already_in_library)
          .map(({ item }) => ({
            id: item.suggested_id,
            name: item.name,
            description: item.description || "",
            root: item.root,
            path: item.path,
          }));
        if (!selected.length) throw new Error(L("请至少勾选一项新技能", "Select at least one new skill"));
        await AN.post("/app/bots/library/skills/save", { skills: selected });
        await hooks.reload();
        hooks.say(AN.plural(selected.length, "已导入 {count} 项技能", "Imported {count} Skill", "Imported {count} Skills"));
      },
    });
  }

  function renderSkillsTab(container, libState, bots, hooks) {
    const skills = libState?.library?.skills || [];
    const statusMap = new Map((libState?.skill_statuses || []).map((s) => [s.id, s]));
    const usageCount = (skill) => {
      const key = skillMatchKey(skill);
      return (bots || []).filter((b) =>
        b.id !== "steward" && (b.skills || []).some((ref) => skillMatchKey(ref) === key),
      ).length;
    };

    const bar = h("div.bot-lib-bar", {},
      btn(L("从其他文件夹添加", "Add from folder"), () => openScanSkillsFlow(hooks), {}, ".bot-lib-scan-skills"),
      btn(L("手动添加", "Add manually"), () => openSkillModal(null, libState, hooks), {}, ".bot-lib-add-skill"));
    const list = h("div.s-card.bot-list");
    if (!skills.length) {
      list.replaceChildren(
        h("div.bot-empty", {},
          h("span.s-muted", {}, L(
            "技能库还是空的。让助手从本机 CLI 已有的技能里挑合适的提议进来，或从文件夹添加。",
            "No skills in library yet. Ask an agent to propose fitting ones your CLIs already have, or add from a folder.",
          ))));
    } else {
      list.replaceChildren(
        ...skills.map((skill) => {
          const st = statusMap.get(skill.id);
          const ok = st ? Boolean(st.ok) : true;
          const used = usageCount(skill);
          return h("article.bot-row.bot-lib-skill-row", { "data-lib-skill": skill.id },
            h("div.bot-row-main", { tabindex: "0", ...skillPath(skill) },
              h("div.bot-name-row", {},
                h("b.bot-name", {}, skill.name),
                h("span.bot-id-tag", {}, skill.id),
                h(`span.bot-skill-badge.${ok ? "is-ok" : "is-warn"}`, {}, ok ? L("可用", "Ready") : L("缺失", "Missing"))),
              skill.description && h("p.bot-desc", { title: skill.description }, skill.description),
              !ok && st.reason && h("p.bot-skill-reason", {}, st.reason),
              used > 0 && h("p.bot-meta", {}, L(`${used} 位员工使用`, `Used by ${used}`))),
            h("div.bot-row-actions", {},
              btn(L("编辑", "Edit"), () => openSkillModal(skill, libState, hooks), {}, ".ghost.bot-lib-skill-edit"),
              btn(L("删除", "Delete"), () => hooks.write(async () => {
                await AN.post("/app/bots/library/skills/delete", { id: skill.id });
                await hooks.reload();
                hooks.say(L("已从技能库删除", "Skill removed from library"));
              }), {}, ".danger.bot-lib-skill-delete")));
        }),
      );
    }
    container.replaceChildren(bar, list);
  }

  // ---------------------------------------------------------------- MCP Library tab
  function openMcpModal(existing, libState, hooks) {
    const taken = new Set((libState?.library?.mcps || []).map((m) => m.id).filter((id) => id !== existing?.id));
    const maskedExisting = libState?.masked_keys?.[existing?.id] || {};
    const name = textInput(existing?.name || "", { name: "name", placeholder: "ChatCut" });
    const id = textInput(existing?.id || "", existing ? { name: "id", readonly: "" } : { name: "id", placeholder: "chatcut" });
    const description = textInput(existing?.description || "", { name: "description", maxlength: "500", placeholder: L("可选简介", "Optional description") });
    const command = textInput(existing?.command || "", { name: "command", placeholder: "npx" });
    const args = h("textarea", { name: "args", spellcheck: "false", placeholder: L("每行一个参数，例如：\n-y\n@chatcut/mcp", "One arg per line") });
    args.value = (existing?.args || []).join("\n");
    const env = h("textarea", { name: "env", spellcheck: "false", placeholder: L("每行一个非敏感变量：KEY=VALUE", "One non-secret var per line: KEY=VALUE") });
    env.value = Object.entries(existing?.env || {}).map(([k, v]) => `${k}=${v}`).join("\n");
    const secretKeys = h("textarea", { name: "secret_env_keys", spellcheck: "false", placeholder: L("每行一个密钥变量名（如 CHATCUT_API_KEY）", "One secret key name per line") });
    secretKeys.value = (existing?.secret_env_keys || []).join("\n");
    const secretValuesBox = h("div.bot-lib-secret-inputs");
    const secretValMap = new Map();
    const cwd = textInput(existing?.cwd || "", { name: "cwd", placeholder: L("可选工作目录绝对路径", "Optional working directory") });

    let idTouched = Boolean(existing);
    name.addEventListener("input", () => {
      if (!idTouched) {
        let base = slugId(name.value) || "mcp";
        let cand = base;
        for (let n = 2; taken.has(cand) || RESERVED_MCP.has(cand); n += 1) cand = `${base}-${n}`;
        id.value = name.value.trim() ? cand : "";
      }
    });
    if (!existing) id.addEventListener("input", () => { idTouched = true; });

    function renderSecretInputs() {
      let keys = [];
      try { keys = parseKeyLines(secretKeys.value); } catch { keys = []; }
      if (!keys.length) {
        secretValuesBox.replaceChildren();
        return;
      }
      secretValuesBox.replaceChildren(
        ...keys.map((key) => {
          let inp = secretValMap.get(key);
          if (!inp) {
            const masked = maskedExisting[key];
            inp = h("input", {
              type: "password",
              autocomplete: "off",
              "data-secret-input": key,
              placeholder: masked
                ? L(`已保存（${masked}），留空保持不变`, `Saved (${masked}); leave blank to keep`)
                : L(`输入 ${key} 的值`, `Enter value for ${key}`),
            });
            secretValMap.set(key, inp);
          }
          return field(key, inp);
        }),
      );
    }
    secretKeys.addEventListener("input", renderSecretInputs);
    renderSecretInputs();

    const dlg = hooks.openDialog({
      title: existing ? L("编辑 MCP", "Edit MCP") : L("新增本地 stdio MCP", "Add local stdio MCP"),
      body: [
        field(L("名称", "Name"), name),
        field(L("标识（ID）", "ID"), id),
        field(L("简介", "Description"), description),
        field(L("启动命令", "Command"), command),
        h("label.bot-field.is-block", {}, h("span", {}, L("参数（每行一个）", "Args (one per line)")), args),
        h("label.bot-field.is-block", {}, h("span", {}, L("环境变量（非敏感，KEY=VALUE）", "Env (non-secret, KEY=VALUE)")), env),
        h("label.bot-field.is-block", {}, h("span", {}, L("密钥变量名（单独加密保存）", "Secret env key names")), secretKeys),
        secretValuesBox,
        field(L("工作目录", "Working dir"), cwd),
      ],
      confirm: L("保存", "Save"),
      submit: async () => {
        const mcpId = id.value.trim();
        if (!ID_RE.test(mcpId) || RESERVED_MCP.has(mcpId)) {
          throw new Error(L("无效或系统保留的 MCP ID", "Invalid or reserved MCP ID"));
        }
        const parsedEnv = parseEnvLines(env.value);
        const parsedSecretKeys = parseKeyLines(secretKeys.value);
        const parsedArgs = args.value.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
        const mcp = {
          id: mcpId,
          name: name.value.trim(),
          description: description.value.trim(),
          command: command.value.trim(),
          args: parsedArgs,
          env: parsedEnv,
          secret_env_keys: parsedSecretKeys,
          cwd: cwd.value.trim() || null,
          source_host: existing?.source_host || "manual",
        };
        if (!mcp.name || !mcp.command) throw new Error(L("请填写名称和启动命令", "Name and command are required"));
        const secret_values = {};
        for (const k of parsedSecretKeys) {
          const val = secretValMap.get(k)?.value || "";
          if (val) secret_values[k] = val;
        }
        await AN.post("/app/bots/library/mcps/save", { mcp, secret_values });
        mcpTestResults.delete(mcp.id);
        await hooks.reload();
        hooks.say(existing ? L("MCP 已更新", "MCP updated") : L("已添加到 MCP 库", "MCP added"));
      },
    });
    guardImeEnter(name, () => dlg?.ok?.click?.());
  }

  function renderMcpsTab(container, libState, bots, hooks) {
    const mcps = libState?.library?.mcps || [];
    const botMcps = libState?.library?.bot_mcps || {};
    const maskedKeys = libState?.masked_keys || {};
    const configured = libState?.configured_secret_keys || {};
    const nativeNames = libState?.native_mcp_names || [];

    const bar = h("div.bot-lib-bar", {},
      btn(L("新增 MCP", "Add MCP"), () => openMcpModal(null, libState, hooks), {}, ".bot-lib-add-mcp"));
    const list = h("div.s-card.bot-list");
    if (!mcps.length) {
      list.replaceChildren(
        h("div.bot-empty", {},
          h("span.s-muted", {}, L(
            "MCP 库还是空的。让助手从本机 CLI 已有的 MCP 里挑合适的提议进来，或手动新增。",
            "No MCP servers yet. Ask an agent to propose fitting ones your CLIs already have, or add one manually.",
          ))));
    } else {
      list.replaceChildren(
        ...mcps.map((mcp) => {
          const used = Object.values(botMcps).filter((ids) => Array.isArray(ids) && ids.includes(mcp.id)).length;
          const cmd = [mcp.command, ...(mcp.args || [])].join(" ");
          const haveKeys = new Set(configured[mcp.id] || []);
          const missingKeys = (mcp.secret_env_keys || []).filter((k) => !haveKeys.has(k));
          const nativeDup = isNativeMcp(mcp, nativeNames);
          const testResult = mcpTestResults.get(mcp.id);

          const meta = [
            h("code", { title: cmd }, cmd),
            ...(mcp.secret_env_keys || []).map((k) => {
              const mask = maskedKeys[mcp.id]?.[k];
              return mask
                ? h("span.bot-skill-badge.is-ok", {}, `${k}: ${mask}`)
                : h("span.bot-skill-badge.is-warn", {}, L(`${k}: 待填写`, `${k}: missing`));
            }),
            used > 0 && h("span", {}, L(`${used} 位员工使用`, `Used by ${used}`)),
          ].filter(Boolean);

          const testLine = testResult
            ? testResult.testing
              ? h("p.bot-meta", {}, L("正在测试连接…", "Testing connection…"))
              : testResult.ok
                ? h("p.bot-meta", {},
                    h("span.bot-skill-badge.is-ok", {}, L(`已连接 · ${testResult.tool_count} 个工具`, `Connected · ${testResult.tool_count} tools`)),
                    testResult.warning && h("span.is-warn", {}, testResult.warning))
                : h("p.bot-meta", {}, h("span.is-bad", {}, testResult.error || L("连接失败", "Connection failed")))
            : null;

          const runTest = () => {
            mcpTestResults.set(mcp.id, { testing: true });
            hooks.rerender();
            void AN.post("/app/bots/library/mcps/test", { id: mcp.id })
              .then((res) => { mcpTestResults.set(mcp.id, res); })
              .catch((err) => { mcpTestResults.set(mcp.id, { ok: false, error: err.message }); })
              .finally(() => { hooks.rerender(); });
          };

          return h("article.bot-row.bot-lib-mcp-row", { "data-lib-mcp": mcp.id },
            h("div.bot-row-main", {},
              h("div.bot-name-row", {},
                h("b.bot-name", {}, mcp.name),
                h("span.bot-id-tag", {}, mcp.id),
                nativeDup && h("span.badge.badge-muted", {
                  title: L("你的默认 CLI 配置里也装有同名 MCP；默认账号运行时注意避免重复开启", "Also configured in a default CLI"),
                }, L("默认账号已自带", "In default CLI")),
                missingKeys.length > 0 && h("span.bot-skill-badge.is-warn", {}, L("待填密钥", "Secret needed"))),
              mcp.description && h("p.bot-desc", { title: mcp.description }, mcp.description),
              h("p.bot-meta", {}, ...meta.flatMap((n, i) => (i ? [h("span.bot-sep", {}, "·"), n] : [n]))),
              testLine),
            h("div.bot-row-actions", {},
              btn(L("测试连接", "Test"), runTest, { disabled: Boolean(testResult?.testing) }, ".ghost.bot-lib-mcp-test"),
              btn(L("编辑", "Edit"), () => openMcpModal(mcp, libState, hooks), {}, ".ghost.bot-lib-mcp-edit"),
              btn(L("删除", "Delete"), () => hooks.write(async () => {
                await AN.post("/app/bots/library/mcps/delete", { id: mcp.id });
                mcpTestResults.delete(mcp.id);
                await hooks.reload();
                hooks.say(L("已从 MCP 库删除", "MCP removed from library"));
              }), {}, ".danger.bot-lib-mcp-delete")));
        }),
      );
    }
    container.replaceChildren(bar, list);
  }

  AN.botsLibrary = {
    skillMatchKey,
    skillPath,
    isNativeMcp,
    renderProposals,
    renderSkillsTab,
    renderMcpsTab,
    openScanSkillsFlow,
  };
}
