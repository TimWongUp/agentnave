"use strict";
{
  // Settings -> Apps (#pane-apps): Custom ACP CLI profiles stored in <data_root>/acp.json (ADR-0182).
  // Manages user-defined third-party ACP agents; OpenCode is built-in and managed in Apps above.

  const S = AN.settings ||= {};
  const { $, el } = S;
  const L = (zh, en) => (AN.L ? AN.L(zh, en) : zh);

  const PROFILE_ID_RE = /^[a-z0-9][a-z0-9-]{0,31}$/;
  const RESUME_RE = /^[a-zA-Z0-9_/-]{1,64}$/;
  const RESERVED_IDS = new Set(["default", "opencode"]);

  const TEMPLATES = [
    {
      key: "generic",
      title: () => L("通用 ACP 模板", "Generic ACP template"),
      data: {
        id: "my-acp",
        label: "Custom ACP Agent",
        command: ["my-acp-cli", "acp"],
        env: {},
        resume_method: "session/load",
        models: [],
      },
    },
    {
      key: "goose",
      title: () => L("Goose ACP", "Goose ACP"),
      data: {
        id: "goose",
        label: "Goose ACP",
        command: ["goose", "acp"],
        env: {},
        resume_method: "session/load",
        models: [],
      },
    },
  ];

  let doc = { version: 1, default_profile: null, profiles: {} };
  let detected = {};
  let revision = null;
  let editingBaseRevision = null;
  let loadError = null;
  let formOpen = false;
  let editingId = null; // null when adding a new profile
  let formState = emptyForm();
  let formError = null;
  let noticeMessage = null;
  let saving = false;

  function emptyForm() {
    return {
      id: "",
      label: "",
      commandText: "",
      envText: "",
      resume_method: "session/load",
      modelsText: "",
    };
  }

  function hasControlChars(str) {
    for (let i = 0; i < str.length; i += 1) {
      const code = str.charCodeAt(i);
      if (code < 32 || code === 127) return true;
    }
    return false;
  }

  function parseCommandInput(raw) {
    const trimmed = String(raw || "").trim();
    if (!trimmed) return { error: L("命令不能为空", "Command cannot be empty") };
    if (trimmed.startsWith("[")) {
      try {
        const parsed = JSON.parse(trimmed);
        if (!Array.isArray(parsed) || !parsed.length) {
          return { error: L("JSON 命令必须为非空字符串数组", "JSON command must be a non-empty string array") };
        }
        for (const item of parsed) {
          if (typeof item !== "string" || !item || hasControlChars(item)) {
            return { error: L("命令参数必须为不含控制字符的非空字符串", "Command arguments must be non-empty strings without control characters") };
          }
        }
        return { command: parsed };
      } catch {
        return { error: L("JSON 命令数组格式无效", "Invalid JSON command array") };
      }
    }
    const lines = trimmed
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    if (!lines.length) return { error: L("命令不能为空", "Command cannot be empty") };
    for (const arg of lines) {
      if (hasControlChars(arg)) {
        return { error: L("命令参数不能包含控制字符", "Command arguments cannot contain control characters") };
      }
    }
    return { command: lines };
  }

  function parseEnvInput(raw) {
    const text = String(raw || "");
    const trimmedAll = text.trim();
    if (!trimmedAll) return { env: {} };
    if (trimmedAll.startsWith("{")) {
      try {
        const parsed = JSON.parse(trimmedAll);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          return { error: L("JSON 环境变量必须为字符串键值对象", "JSON environment must be an object of string pairs") };
        }
        const env = {};
        for (const [k, v] of Object.entries(parsed)) {
          if (!k || k.includes("=") || hasControlChars(k) || typeof v !== "string" || v.includes("\0")) {
            return { error: L(`环境变量无效：${k}`, `Invalid environment variable: ${k}`) };
          }
          env[k] = v;
        }
        return { env };
      } catch {
        return { error: L("JSON 环境变量对象格式无效", "Invalid JSON environment object") };
      }
    }
    const env = {};
    const lines = text.split(/\r?\n/);
    for (const line of lines) {
      if (!line.trim()) continue;
      const eq = line.indexOf("=");
      if (eq <= 0) {
        return { error: L(`环境变量格式错误：${line.trim()}（需为 KEY=VALUE）`, `Invalid env entry: ${line.trim()} (expected KEY=VALUE)`) };
      }
      const key = line.slice(0, eq).trim();
      const val = line.slice(eq + 1);
      if (!key || key.includes("=") || hasControlChars(key) || val.includes("\0")) {
        return { error: L(`环境变量名无效：${key}`, `Invalid environment variable name: ${key}`) };
      }
      env[key] = val;
    }
    return { env };
  }

  function parseModelsInput(raw) {
    const models = [];
    for (const line of String(raw || "").split(/\r?\n/)) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      if (hasControlChars(trimmed)) {
        return { error: L("模型名不能包含控制字符", "Model names cannot contain control characters") };
      }
      models.push(trimmed);
    }
    return { models };
  }

  function formatEnv(env) {
    const entries = Object.entries(env || {});
    if (!entries.length) return "";
    const needsJson = entries.some(([, v]) => typeof v === "string" && (v.includes("\n") || v.includes("\r")));
    if (needsJson) return JSON.stringify(env, null, 2);
    return entries.map(([k, v]) => `${k}=${v}`).join("\n");
  }

  async function apiRequest(method, path, body) {
    const headers = {};
    if (method !== "GET") {
      headers["X-AgentNave-Action"] = "1";
      headers["Content-Type"] = "application/json";
    }
    const res = await fetch(path, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    const text = await res.text();
    let payload = null;
    try {
      payload = text ? JSON.parse(text) : null;
    } catch {
      payload = null;
    }
    if (!res.ok) {
      const msg = payload?.error || payload?.message || text || `HTTP ${res.status}`;
      throw new Error(msg);
    }
    return payload;
  }

  function applyState(payload) {
    if (!payload) return;
    if (payload.document) doc = payload.document;
    if (payload.detected) detected = payload.detected;
    if (Object.hasOwn(payload, "revision")) revision = payload.revision;
    loadError = payload.error || null;
  }

  async function refresh() {
    try {
      const payload = await apiRequest("GET", "/api/acp-profiles");
      applyState(payload);
      if (formOpen && editingId && !Object.hasOwn(doc.profiles || {}, editingId)) {
        formOpen = false;
        editingId = null;
        editingBaseRevision = null;
        formState = emptyForm();
        formError = null;
        noticeMessage = L(
          "正在编辑的配置已被其他操作删除，已关闭表单",
          "The profile you were editing was deleted elsewhere; form closed",
        );
      }
    } catch (err) {
      loadError = err?.message || L("无法读取自定义 ACP 配置", "Could not load custom ACP profiles");
    }
    render();
    S.renderSeats?.();
    S.renderReviewSeats?.();
  }

  async function persistDocument(nextDoc, expectedRevision = null) {
    if (loadError) {
      formError = loadError;
      render();
      return;
    }
    saving = true;
    formError = null;
    render();
    try {
      const rev = expectedRevision ?? revision;
      const body = rev ? { document: nextDoc, expected_revision: rev } : { document: nextDoc };
      const payload = await apiRequest("PUT", "/api/acp-profiles", body);
      applyState(payload);
      formOpen = false;
      editingId = null;
      editingBaseRevision = null;
      formState = emptyForm();
      formError = null;
    } catch (err) {
      formError = err?.message || L("保存失败", "Failed to save");
    } finally {
      saving = false;
      render();
      S.renderSeats?.();
      S.renderReviewSeats?.();
    }
  }

  async function removeProfile(id) {
    saving = true;
    formError = null;
    render();
    try {
      const body = revision ? { id, expected_revision: revision } : { id };
      const payload = await apiRequest("POST", "/api/acp-profiles/delete", body);
      applyState(payload);
      if (editingId === id) {
        formOpen = false;
        editingId = null;
        editingBaseRevision = null;
        formState = emptyForm();
      }
    } catch (err) {
      loadError = err?.message || L("删除失败", "Failed to delete");
    } finally {
      saving = false;
      render();
      S.renderSeats?.();
      S.renderReviewSeats?.();
    }
  }

  function openNew(template = null) {
    editingId = null;
    editingBaseRevision = null;
    formError = null;
    noticeMessage = null;
    if (template) {
      formState = {
        id: template.id,
        label: template.label,
        commandText: (template.command || []).join("\n"),
        envText: formatEnv(template.env),
        resume_method: template.resume_method || "session/load",
        modelsText: (template.models || []).join("\n"),
      };
    } else {
      formState = emptyForm();
    }
    formOpen = true;
    render();
  }

  function openEdit(id) {
    const profile = doc.profiles?.[id];
    if (!profile) return;
    editingId = id;
    editingBaseRevision = revision;
    formError = null;
    noticeMessage = null;
    formState = {
      id,
      label: profile.label || id,
      commandText: (profile.command || []).join("\n"),
      envText: formatEnv(profile.env),
      resume_method: profile.resume_method || "session/load",
      modelsText: (profile.models || []).join("\n"),
    };
    formOpen = true;
    render();
  }

  function submitForm(event) {
    event?.preventDefault?.();
    if (loadError) {
      formError = loadError;
      render();
      return;
    }
    const id = (editingId || formState.id || "").trim();
    if (!PROFILE_ID_RE.test(id) || RESERVED_IDS.has(id)) {
      formError = L(
        "ID 需为 1-32 位小写字母、数字或连字符，且不能为 default 或 opencode",
        "ID must be 1–32 lowercase letters, digits, or hyphens, and cannot be default or opencode",
      );
      render();
      return;
    }
    if (!editingId && Object.hasOwn(doc.profiles || {}, id)) {
      formError = L(
        `配置 ID “${id}” 已存在，请改用编辑或更换其他 ID`,
        `Profile ID "${id}" already exists; edit it instead or choose another ID`,
      );
      render();
      return;
    }
    const label = (formState.label || "").trim() || id;
    if (hasControlChars(label)) {
      formError = L("显示名称不能包含控制字符", "Display name cannot contain control characters");
      render();
      return;
    }
    const cmdRes = parseCommandInput(formState.commandText);
    if (cmdRes.error) {
      formError = cmdRes.error;
      render();
      return;
    }
    const envRes = parseEnvInput(formState.envText);
    if (envRes.error) {
      formError = envRes.error;
      render();
      return;
    }
    const resume = (formState.resume_method || "").trim() || "session/load";
    if (!RESUME_RE.test(resume)) {
      formError = L("resume_method 格式无效", "Invalid resume_method");
      render();
      return;
    }
    const modelsRes = parseModelsInput(formState.modelsText);
    if (modelsRes.error) {
      formError = modelsRes.error;
      render();
      return;
    }
    const nextProfiles = { ...(doc.profiles || {}) };
    nextProfiles[id] = {
      label,
      command: cmdRes.command,
      ...(Object.keys(envRes.env).length ? { env: envRes.env } : {}),
      resume_method: resume,
      ...(modelsRes.models.length ? { models: modelsRes.models } : {}),
    };
    const nextDoc = {
      version: 1,
      default_profile: doc.default_profile || (Object.keys(nextProfiles).length === 1 ? id : null),
      profiles: nextProfiles,
    };
    persistDocument(nextDoc, editingId ? editingBaseRevision : revision);
  }

  function setDefaultProfile(id) {
    const nextDoc = {
      version: 1,
      default_profile: doc.default_profile === id ? null : id,
      profiles: { ...(doc.profiles || {}) },
    };
    persistDocument(nextDoc, editingId ? editingBaseRevision : revision);
  }

  function renderProfileRow(id, profile) {
    const info = detected[id] || {};
    const isDefault = doc.default_profile === id;
    const statusText = info.installed
      ? L("已检测到", "Detected")
      : L("未找到可执行文件", "Executable not found");
    const statusClass = info.installed ? "acp-badge is-ok" : "acp-badge is-warn";
    const cmdPreview = (profile.command || []).join(" ");
    return el("div", { className: "acp-item", dataset: { profileId: id } },
      el("div", { className: "acp-item-main" },
        el("div", { className: "acp-item-title" },
          el("strong", { className: "acp-label" }, profile.label || id),
          el("code", { className: "acp-id" }, id),
          isDefault ? el("span", { className: "acp-badge is-default" }, L("默认", "Default")) : null,
          el("span", { className: statusClass, title: info.path || "" }, statusText),
        ),
        el("code", { className: "acp-cmd" }, cmdPreview),
      ),
      el("div", { className: "acp-item-actions" },
        el("button", {
          type: "button",
          disabled: saving,
          onClick: () => setDefaultProfile(id),
        }, isDefault ? L("取消默认", "Unset default") : L("设为默认", "Set default")),
        el("button", {
          type: "button",
          disabled: saving,
          onClick: () => openEdit(id),
        }, L("编辑", "Edit")),
        el("button", {
          type: "button",
          className: "danger",
          disabled: saving,
          onClick: () => removeProfile(id),
        }, L("删除", "Delete")),
      ),
    );
  }

  function textareaControl(rows, value, placeholder, onInput) {
    const text = value == null ? "" : String(value);
    const node = el("textarea", { rows, disabled: saving, placeholder, onInput }, text);
    node.value = text;
    return node;
  }

  function renderForm() {
    return el("form", { className: "acp-form", onSubmit: submitForm },
      el("div", { className: "acp-form-head" },
        el("strong", {}, editingId
          ? L(`编辑 ACP 配置：${editingId}`, `Edit ACP profile: ${editingId}`)
          : L("添加自定义 ACP CLI", "Add custom ACP CLI")),
        !editingId ? el("div", { className: "acp-templates" },
          ...TEMPLATES.map((tpl) => el("button", {
            type: "button",
            className: "acp-tpl-btn",
            onClick: () => openNew(tpl.data),
          }, tpl.title())),
        ) : null,
      ),
      formError ? el("p", { className: "acp-error", role: "alert" }, formError) : null,
      el("div", { className: "acp-grid" },
        el("label", { className: "acp-field" },
          el("span", { className: "acp-field-label" }, L("配置 ID", "Profile ID")),
          el("input", {
            type: "text",
            value: formState.id,
            disabled: Boolean(editingId) || saving,
            placeholder: "goose",
            onInput: (e) => { formState.id = e.target.value; },
          }),
        ),
        el("label", { className: "acp-field" },
          el("span", { className: "acp-field-label" }, L("显示名称", "Display name")),
          el("input", {
            type: "text",
            value: formState.label,
            disabled: saving,
            placeholder: "Goose ACP",
            onInput: (e) => { formState.label = e.target.value; },
          }),
        ),
      ),
      el("label", { className: "acp-field" },
        el("span", { className: "acp-field-label" }, L("命令参数数组（每行一项，或输入 JSON 字符串数组）", "Command arguments (one per line, or JSON string array)")),
        textareaControl(3, formState.commandText, "goose\nacp", (e) => { formState.commandText = e.target.value; }),
      ),
      el("div", { className: "acp-grid" },
        el("label", { className: "acp-field" },
          el("span", { className: "acp-field-label" }, L("环境变量（可选，每行 KEY=VALUE）", "Environment (optional, KEY=VALUE per line)")),
          textareaControl(2, formState.envText, "GOOSE_MODE=auto", (e) => { formState.envText = e.target.value; }),
        ),
        el("label", { className: "acp-field" },
          el("span", { className: "acp-field-label" }, L("模型列表（可选，每行一个）", "Models (optional, one per line)")),
          textareaControl(2, formState.modelsText, "claude-sonnet-4-5", (e) => { formState.modelsText = e.target.value; }),
        ),
      ),
      el("label", { className: "acp-field" },
        el("span", { className: "acp-field-label" }, L("续接方法（默认 session/load）", "Resume method (default session/load)")),
        el("input", {
          type: "text",
          value: formState.resume_method,
          disabled: saving,
          placeholder: "session/load",
          onInput: (e) => { formState.resume_method = e.target.value; },
        }),
      ),
      el("div", { className: "acp-form-actions" },
        el("button", { type: "submit", className: "primary", disabled: saving }, saving ? L("保存中…", "Saving…") : L("保存", "Save")),
        el("button", {
          type: "button",
          disabled: saving,
          onClick: () => {
            formOpen = false;
            editingId = null;
            formError = null;
            render();
          },
        }, L("取消", "Cancel")),
      ),
    );
  }

  function render() {
    const mount = $("acp-profiles-section");
    if (!mount) return;
    const locked = Boolean(loadError);
    const entries = Object.entries(doc.profiles || {}).sort(([a], [b]) => (a < b ? -1 : 1));
    mount.replaceChildren(
      el("div", { className: "acp-section-head" },
        el("h2", { className: "s-title" }, L("自定义 ACP CLI", "Custom ACP CLIs")),
        !formOpen && !locked ? el("button", {
          type: "button",
          disabled: saving,
          onClick: () => openNew(),
        }, L("添加 ACP CLI", "Add ACP CLI")) : null,
      ),
      el("div", { className: "s-card acp-card" },
        el("p", { className: "acp-note" }, L(
          "用于接入支持标准 Agent Client Protocol (ACP) 的第三方员工 CLI（保存在 acp.json）。OpenCode 已作为内置应用直接在上方面板管理。",
          "Connect third-party worker CLIs that speak standard Agent Client Protocol (ACP), stored in acp.json. OpenCode is built-in and managed directly in the Apps panel above.",
        )),
        loadError ? el("p", { className: "acp-error", role: "alert" }, loadError) : null,
        !loadError && noticeMessage ? el("p", { className: "acp-error", role: "alert" }, noticeMessage) : null,
        entries.length
          ? el("div", { className: "acp-list" }, ...entries.map(([id, profile]) => renderProfileRow(id, profile)))
          : el("div", { className: "acp-empty" },
            el("span", { className: "s-muted" }, L("尚未添加自定义 ACP CLI。", "No custom ACP CLIs configured yet.")),
            !formOpen && !locked ? el("div", { className: "acp-templates" },
              ...TEMPLATES.map((tpl) => el("button", {
                type: "button",
                className: "acp-tpl-btn",
                onClick: () => openNew(tpl.data),
              }, tpl.title())),
            ) : null,
          ),
        formOpen && !locked ? renderForm() : null,
      ),
    );
  }

  AN.acpProfiles = {
    getDocument: () => doc,
    getProfiles: () => Object.entries(doc.profiles || {}).map(([id, p]) => ({ id, ...p })),
    refresh,
    render,
    parseCommandInput,
    parseEnvInput,
  };

  if (typeof document !== "undefined") {
    document.addEventListener("DOMContentLoaded", () => {
      render();
      refresh();
      $("refresh-apps")?.addEventListener("click", () => { refresh(); });
    });
  }
}
