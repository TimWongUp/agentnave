"use strict";
// Native account sign-in dialog controller (ADR-0170).
// Interaction flow and phase taxonomy (starting / waiting / verifying / succeeded / failed /
// cancelled) adapted from t3code (MIT, Ping Labs Inc.) ProviderAuthenticationSection /
// AntigravityAuth / providerSetup contracts, running over AgentNave's existing PTY session routes.
{
  const rootAN = (globalThis.AN ||= {});

  const MAX_URL_LENGTH = 16384;
  const MAX_BUFFER_CHARS = 65536;
  const DEFAULT_FALLBACK_TIMEOUT_MS = 8000;
  const DEFAULT_POLL_INTERVAL_MS = 3000;

  // Known HTTPS sign-in hosts per CLI, verified against real isolated CLI outputs.
  // All three CLIs open the system browser themselves during sign-in.
  const PROVIDERS = {
    antigravity: {
      hosts: ["accounts.google.com"],
      needsCode: true,
      showsCodeInWaiting: true,
    },
    claude: {
      hosts: ["claude.ai", "claude.com", "console.anthropic.com"],
      needsCode: false,
      showsCodeInWaiting: true,
    },
    codex: {
      hosts: ["auth.openai.com", "chatgpt.com"],
      needsCode: false,
      showsCodeInWaiting: false,
    },
  };

  const OSC8_PAIR_RE = /\x1b\]8;[^;\x07\x1b]*;(https:\/\/[^\x07\x1b]+)(?:\x07|\x1b\\)[\s\S]*?\x1b\]8;;(?:\x07|\x1b\\)/g;
  const OSC8_OPEN_RE = /\x1b\]8;[^;\x07\x1b]*;(https:\/\/[^\x07\x1b]+)(?:\x07|\x1b\\)/g;
  const OSC_RE = /\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g;
  const CSI_RE = /\x1b\[[0-?]*[ -/]*[@-~]/g;
  const ESC_RE = /\x1b[@-Z\\-_]/g;
  const URL_CONT_LINE_RE = /^[A-Za-z0-9\-._~:/?#[\]@!$&'()*+,;=%]+$/;
  const TRAILING_PUNCT_RE = /[.,;)\]>'"]+$/;
  const CODE_PROMPT_RE = /paste (?:the )?(?:authorization )?code|enter (?:the )?(?:authorization )?code|verification code/i;
  const CODE_REJECTED_RE = /invalid|incorrect|expired|failed|error|try again|re-?enter|paste.*code|enter.*code/i;
  const INTERACTIVE_PROMPT_RE = /\(y\/n\)|\[y\/n\]|press enter to continue|select (?:a |an )?account|choose (?:a |an )?|do you want to|trust this folder/i;

  function providerConfig(provider) {
    return PROVIDERS[provider] || PROVIDERS.claude;
  }

  function isValidLoginUrl(provider, raw) {
    if (typeof raw !== "string") return false;
    const trimmed = raw.trim();
    if (!trimmed || trimmed.length > MAX_URL_LENGTH) return false;
    let parsed;
    try {
      parsed = new URL(trimmed);
    } catch {
      return false;
    }
    if (parsed.protocol !== "https:") return false;
    if (parsed.username || parsed.password) return false;
    const allowed = providerConfig(provider).hosts;
    return allowed.includes(parsed.hostname.toLowerCase());
  }

  function normalizeOsc8(provider, text) {
    const emit = (_full, href) => {
      const cleaned = href.replace(TRAILING_PUNCT_RE, "");
      return isValidLoginUrl(provider, cleaned) ? `\n${cleaned}\n` : " ";
    };
    return text.replace(OSC8_PAIR_RE, emit).replace(OSC8_OPEN_RE, emit);
  }

  function stripAnsi(text) {
    return text
      .replace(OSC_RE, "")
      .replace(CSI_RE, "")
      .replace(ESC_RE, "")
      .replace(/\r\n/g, "\n")
      .replace(/\r/g, "\n");
  }

  function extractWrappedUrls(cleanText) {
    const lines = cleanText.split("\n");
    const found = [];
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const matches = [...line.matchAll(/https:\/\/[^\s"'<>]+/g)];
      if (!matches.length) continue;
      for (let m = 0; m < matches.length; m++) {
        const match = matches[m];
        let url = match[0];
        const reachesEnd = match.index + match[0].length === line.length;
        // When a long OAuth URL wraps across terminal rows, join contiguous non-blank URL lines.
        if (reachesEnd && m === matches.length - 1) {
          let next = i + 1;
          while (next < lines.length) {
            const cont = lines[next];
            if (!cont || /^\s/.test(cont) || /^https?:\/\//i.test(cont)) break;
            if (!URL_CONT_LINE_RE.test(cont)) break;
            // Avoid joining a single plain sentence-ending word like "Done."
            if (/^[A-Za-z]+\.$/.test(cont)) break;
            url += cont;
            next++;
          }
          i = next - 1;
        }
        url = url.replace(TRAILING_PUNCT_RE, "");
        if (url) found.push(url);
      }
    }
    return found;
  }

  function createParser(provider) {
    const cfg = providerConfig(provider);
    let raw = "";
    let clean = "";
    let latestUrl = null;
    let codePrompted = cfg.needsCode;
    let needsFallbackPrompt = false;
    let submittedAt = -1;
    let codeRejected = false;

    function scan() {
      // Replace OSC 8 hyperlinks in place with their full target URL before stripping ANSI so
      // OSC 8 and plain URLs keep exact stream order and wrapped OSC 8 labels cannot shadow href.
      clean = stripAnsi(normalizeOsc8(provider, raw));
      const plainUrls = extractWrappedUrls(clean);
      let nextUrl = null;
      for (const u of plainUrls) {
        if (isValidLoginUrl(provider, u)) nextUrl = u;
      }
      if (nextUrl) latestUrl = nextUrl;
      if (CODE_PROMPT_RE.test(clean)) codePrompted = true;
      if (INTERACTIVE_PROMPT_RE.test(clean)) needsFallbackPrompt = true;
      if (submittedAt >= 0 && clean.length > submittedAt) {
        const tail = clean.slice(submittedAt);
        if (CODE_REJECTED_RE.test(tail)) {
          codeRejected = true;
          submittedAt = -1;
        }
      }
    }

    return {
      feed(chunk) {
        if (!chunk) return;
        raw += String(chunk);
        if (raw.length > MAX_BUFFER_CHARS) {
          const drop = raw.length - MAX_BUFFER_CHARS;
          raw = raw.slice(drop);
          if (submittedAt >= 0) submittedAt = Math.max(0, submittedAt - drop);
        }
        scan();
      },
      markCodeSubmitted() {
        submittedAt = clean.length;
        codeRejected = false;
      },
      clearCodeRejected() {
        codeRejected = false;
      },
      snapshot() {
        return {
          url: latestUrl,
          codePrompted,
          needsFallbackPrompt,
          codeRejected,
        };
      },
    };
  }

  function sanitizeCode(raw) {
    return String(raw || "").replace(/[\r\n]+/g, "").trim();
  }

  function closeTerminalSession(session) {
    if (session == null) return;
    fetch(`/app/terminal/close?session=${session}`, {
      method: "POST",
      headers: { "X-AgentNave-Action": "1" },
    }).catch(() => {});
  }

  function mount(options) {
    const S = rootAN.settings || {};
    const L = S.L || rootAN.L || ((zh) => zh);
    const el = S.el;
    const {
      account,
      tellsState = false,
      reauth = false,
      readState,
      onRetry,
      onClose,
      onPhaseChange,
      onTerminalToggle,
      isWizard = false,
      fallbackTimeoutMs = DEFAULT_FALLBACK_TIMEOUT_MS,
      pollIntervalMs = DEFAULT_POLL_INTERVAL_MS,
      statusLineRender,
    } = options;

    const provider = account.provider || "claude";
    const cfg = providerConfig(provider);

    let session = options.session ?? null;
    let phase = options.initialError ? "failed" : "starting";
    let errorMessage = options.initialError || "";
    let parser = createParser(provider);
    let url = null;
    let terminalOpen = false;
    let submitting = false;
    let codeSubmitted = false;
    let disposed = false;
    let copiedTimer = null;
    let fallbackTimer = null;
    let pollTimer = null;
    let codeDraft = "";

    const subtitleEl = el("p", { className: "account-login-subtitle" });
    const bodyEl = el("div", { className: "account-login-body" });
    const errorEl = el("p", { className: "account-login-error", role: "alert", hidden: true });
    const frameSlot = el("div", { className: "account-login-frame-slot" });
    const terminalWrap = el("div", {
      className: "account-login-terminal-wrap",
      dataset: { loginRole: "terminal-wrap" },
      hidden: true,
    }, frameSlot);
    const footerEl = el("div", { className: "account-login-footer" });
    const root = el("div", { className: "account-login-panel" }, subtitleEl, bodyEl, errorEl, terminalWrap, footerEl);

    let frameEl = null;

    function createFrame(nextSession) {
      if (nextSession == null) {
        frameEl = null;
        frameSlot.replaceChildren();
        return;
      }
      const frame = el("iframe", {
        className: "account-login-frame",
        src: `/terminal/?session=${nextSession}&stream=1`,
        title: L(`${account.label} 的登录终端`, `Sign-in terminal of ${account.label}`),
      });
      rootAN.onMockTerminalFrame?.(frame, nextSession, account.label, provider);
      frameEl = frame;
      frameSlot.replaceChildren(frame);
    }

    function notifyFrameLayout() {
      if (!frameEl?.contentWindow?.postMessage) return;
      const origin = !globalThis.location?.origin || globalThis.location.origin === "null"
        ? "*"
        : globalThis.location.origin;
      try {
        frameEl.contentWindow.postMessage({ type: "agentnave:terminal", action: "layout" }, origin);
      } catch { /* cross-origin mock srcdoc */ }
    }

    function setTerminalOpen(next) {
      if (terminalOpen === next) return;
      terminalOpen = next;
      terminalWrap.hidden = !terminalOpen;
      onTerminalToggle?.(terminalOpen);
      renderFooter();
      if (terminalOpen) notifyFrameLayout();
    }

    function clearTimer(id) {
      if (id != null && typeof clearTimeout === "function") clearTimeout(id);
    }

    function clearTimers() {
      clearTimer(fallbackTimer); fallbackTimer = null;
      clearTimer(pollTimer); pollTimer = null;
      clearTimer(copiedTimer); copiedTimer = null;
    }

    function scheduleFallback() {
      clearTimer(fallbackTimer); fallbackTimer = null;
      if (typeof setTimeout !== "function" || session == null) return;
      fallbackTimer = setTimeout(() => {
        fallbackTimer = null;
        if (disposed || phase !== "starting" || url) return;
        setTerminalOpen(true);
      }, fallbackTimeoutMs);
    }

    function schedulePoll() {
      clearTimer(pollTimer); pollTimer = null;
      if (disposed || !tellsState || reauth || !readState || typeof setTimeout !== "function") return;
      if (phase !== "starting" && phase !== "waiting" && phase !== "verifying") return;
      pollTimer = setTimeout(async () => {
        pollTimer = null;
        if (disposed) return;
        if (phase !== "starting" && phase !== "waiting" && phase !== "verifying") return;
        const st = await readState();
        if (disposed) return;
        if (st?.logged_in) {
          enterSucceeded();
          return;
        }
        schedulePoll();
      }, pollIntervalMs);
    }

    function setPhase(next, nextError = "") {
      phase = next;
      errorMessage = nextError;
      if (next === "succeeded" || next === "failed" || next === "cancelled") {
        clearTimer(fallbackTimer); fallbackTimer = null;
        clearTimer(pollTimer); pollTimer = null;
      }
      render();
      onPhaseChange?.(phase);
    }

    function enterSucceeded() {
      if (disposed || phase === "succeeded" || phase === "cancelled") return;
      submitting = false;
      codeDraft = "";
      if (terminalOpen) setTerminalOpen(false);
      setPhase("succeeded", "");
    }

    function openValidatedUrl() {
      if (!url || !isValidLoginUrl(provider, url)) {
        errorMessage = L("未识别到有效的登录链接，请展开终端查看。", "No valid sign-in link was found. Open the terminal to continue.");
        renderError();
        return;
      }
      if (typeof globalThis.window?.open !== "function") {
        errorMessage = L("无法打开登录页，请复制链接在浏览器中打开。", "Could not open the sign-in page. Copy the link and open it in your browser.");
        renderError();
        return;
      }
      try {
        // `noopener,noreferrer` and Tauri's on_new_window handler both legitimately return null.
        globalThis.window.open(url, "_blank", "noopener,noreferrer");
        errorMessage = "";
        renderError();
      } catch {
        errorMessage = L("无法打开登录页，请复制链接在浏览器中打开。", "Could not open the sign-in page. Copy the link and open it in your browser.");
        renderError();
      }
    }

    async function copyValidatedUrl(labelEl) {
      if (!url || !isValidLoginUrl(provider, url)) return;
      try {
        await globalThis.navigator?.clipboard?.writeText?.(url);
        if (labelEl) {
          labelEl.textContent = L("已复制", "Copied");
          clearTimer(copiedTimer); copiedTimer = null;
          if (typeof setTimeout === "function") {
            copiedTimer = setTimeout(() => {
              copiedTimer = null;
              if (!disposed) labelEl.textContent = L("复制链接", "Copy link");
            }, 1500);
          }
        }
      } catch {
        errorMessage = L("无法复制链接，请展开终端手动复制。", "Could not copy the link. Open the terminal to copy it manually.");
        renderError();
      }
    }

    function stableButton(attrs, activeText, ...variants) {
      const labelEl = el("span", { className: "account-login-stable-label" }, activeText);
      const measures = variants.map((text) => el("span", {
        className: "account-login-stable-measure",
        "aria-hidden": "true",
      }, text));
      const className = attrs.className ? `account-login-stable-btn ${attrs.className}` : "account-login-stable-btn";
      const btn = el("button", { ...attrs, className }, labelEl, ...measures);
      return { btn, labelEl };
    }

    async function submitCode() {
      if (disposed || submitting || session == null) return;
      if (phase !== "waiting") return;
      const cleaned = sanitizeCode(codeDraft);
      if (!cleaned) return;
      submitting = true;
      codeSubmitted = true;
      parser.markCodeSubmitted();
      codeDraft = "";
      setPhase("verifying", "");
      try {
        const res = await fetch(`/app/terminal/input?session=${session}&source=user`, {
          method: "POST",
          headers: {
            "X-AgentNave-Action": "1",
            "Content-Type": "application/octet-stream",
          },
          body: `${cleaned}\r`,
        });
        if (!res.ok) throw new Error("send_failed");
      } catch {
        if (disposed || phase !== "verifying") return;
        submitting = false;
        codeSubmitted = false;
        setPhase("waiting", L("验证码发送失败，请重试。", "Could not send the code. Please try again."));
      }
    }

    async function handleRetry() {
      if (disposed || !onRetry) return;
      const prevSession = session;
      session = null;
      closeTerminalSession(prevSession);
      url = null;
      submitting = false;
      codeSubmitted = false;
      codeDraft = "";
      parser = createParser(provider);
      setPhase("starting", "");
      try {
        const nextSession = await onRetry();
        if (disposed) {
          closeTerminalSession(nextSession);
          return;
        }
        session = nextSession;
        createFrame(session);
        scheduleFallback();
        schedulePoll();
        render();
      } catch (err) {
        if (disposed) return;
        const msg = err?.message ? String(err.message) : L("无法重新启动登录。", "Could not restart sign-in.");
        setPhase("failed", msg);
      }
    }

    function renderError() {
      errorEl.textContent = errorMessage || "";
      errorEl.hidden = !errorMessage;
    }

    function renderFooter() {
      const showTermBtn = phase !== "succeeded" && session != null
        ? el("button", {
          type: "button",
          className: "account-login-term-toggle",
          dataset: { loginRole: "toggle-terminal" },
          "aria-expanded": String(terminalOpen),
          onClick: () => setTerminalOpen(!terminalOpen),
        }, terminalOpen ? L("隐藏终端", "Hide terminal") : L("显示终端", "Show terminal"))
        : el("span", { className: "account-login-footer-spacer" });

      const rightBtns = [];
      if (phase === "succeeded") {
        rightBtns.push(el("button", {
          type: "button",
          className: "primary",
          dataset: {
            loginRole: "done",
            ...(isWizard ? { focusKey: "claude/accounts/wizard-finish" } : {}),
          },
          onClick: () => onClose?.(),
        }, L("完成", "Done")));
      } else if (phase === "failed") {
        rightBtns.push(el("button", {
          type: "button",
          className: "",
          dataset: {
            loginRole: "cancel",
            ...(isWizard ? { focusKey: "claude/accounts/wizard-finish" } : {}),
          },
          onClick: () => onClose?.(),
        }, isWizard ? L("稍后登录", "Sign in later") : L("取消", "Cancel")));
        if (onRetry) {
          rightBtns.push(el("button", {
            type: "button",
            className: "primary",
            dataset: { loginRole: "retry" },
            onClick: () => void handleRetry(),
          }, L("重试", "Retry")));
        }
      } else {
        rightBtns.push(el("button", {
          type: "button",
          className: "",
          dataset: {
            loginRole: "cancel",
            ...(isWizard ? { focusKey: "claude/accounts/wizard-finish" } : {}),
          },
          onClick: () => onClose?.(),
        }, isWizard ? L("稍后登录", "Sign in later") : L("取消", "Cancel")));
      }

      footerEl.replaceChildren(showTermBtn, el("div", { className: "account-login-footer-actions" }, ...rightBtns));
    }

    function render() {
      renderError();
      if (phase === "starting") {
        subtitleEl.textContent = cfg.needsCode
          ? L("登录后，把网页上的验证码粘贴到这里", "After signing in, paste the code from the page here")
          : L("请在浏览器里完成登录", "Complete sign-in in your browser");
        bodyEl.replaceChildren(
          el("div", { className: "account-login-status-row" },
            el("span", { className: "account-login-spinner", "aria-hidden": "true" }),
            el("span", {}, L("正在启动登录…", "Starting sign-in…"))),
        );
      } else if (phase === "waiting" || phase === "verifying") {
        const needsCode = cfg.needsCode;
        const showCodeInput = cfg.showsCodeInWaiting || needsCode;
        subtitleEl.textContent = needsCode
          ? L("登录后，把网页上的验证码粘贴到这里", "After signing in, paste the code from the page here")
          : L("请在浏览器里完成登录", "Complete sign-in in your browser");

        const rows = [];
        if (!needsCode || phase === "verifying") {
          rows.push(el("div", { className: "account-login-status-row" },
            el("span", { className: "account-login-spinner", "aria-hidden": "true" }),
            el("span", {}, phase === "verifying"
              ? L("正在校验验证码…", "Verifying code…")
              : L("等待登录完成", "Waiting for sign-in…"))));
        }

        if (url) {
          const openBtn = el("button", {
            type: "button",
            className: "account-login-grow",
            dataset: { loginRole: "open-url" },
            disabled: phase === "verifying",
            onClick: () => openValidatedUrl(),
          }, L("重新打开登录页", "Reopen sign-in page"));

          const copyText = L("复制链接", "Copy link");
          const copiedText = L("已复制", "Copied");
          const copy = stableButton({
            type: "button",
            dataset: { loginRole: "copy-url" },
            disabled: phase === "verifying",
            onClick: () => void copyValidatedUrl(copy.labelEl),
          }, copyText, copyText, copiedText);

          rows.push(el("div", { className: "account-login-row" }, openBtn, copy.btn));
        }

        if (showCodeInput) {
          const submitText = L("提交", "Submit");
          const verifyingText = L("校验中…", "Verifying…");
          const submit = stableButton({
            type: "button",
            dataset: { loginRole: "code-submit" },
            disabled: phase === "verifying" || !sanitizeCode(codeDraft),
            onClick: () => void submitCode(),
          }, phase === "verifying" ? verifyingText : submitText, submitText, verifyingText);
          const submitBtn = submit.btn;

          const codeInput = el("input", {
            type: "text",
            className: "account-login-code-input",
            value: codeDraft,
            disabled: phase === "verifying",
            autocomplete: "off",
            autocorrect: "off",
            autocapitalize: "off",
            spellcheck: "false",
            placeholder: needsCode
              ? L("粘贴验证码", "Paste code")
              : L("如需验证码，粘贴到这里", "Paste code here if prompted"),
            dataset: { loginRole: "code-input" },
            onInput: (event) => {
              codeDraft = event.target.value;
              submitBtn.disabled = phase === "verifying" || !sanitizeCode(codeDraft);
            },
            onKeydown: (event) => {
              if (event.key === "Enter") {
                event.preventDefault?.();
                void submitCode();
              }
            },
          });

          rows.push(el("div", { className: "account-login-row" }, codeInput, submitBtn));
        }

        bodyEl.replaceChildren(...rows);
      } else if (phase === "succeeded") {
        const extra = statusLineRender?.();
        subtitleEl.textContent = "";
        bodyEl.replaceChildren(
          el("div", { className: "account-login-success" },
            el("span", { className: "account-login-check", "aria-hidden": "true" }, "✓"),
            el("span", {}, L("已登录", "Signed in")),
            extra || null),
        );
      } else if (phase === "failed") {
        subtitleEl.textContent = "";
        bodyEl.replaceChildren(
          el("div", { className: "account-login-failed" },
            L("登录未完成", "Sign-in did not complete")),
        );
      }
      renderFooter();
    }

    async function handleExit(code) {
      if (disposed || phase === "succeeded" || phase === "cancelled") return;
      submitting = false;
      const exitCode = code == null || code === "" ? null : Number(code);
      const codeFailedReason = () => L(
        "验证码没有通过，可能填错或已过期，请重试。",
        "The code was not accepted. It may be wrong or expired — please try again.",
      );
      if (exitCode != null && Number.isFinite(exitCode) && exitCode !== 0) {
        const reason = codeSubmitted
          ? codeFailedReason()
          : L(`登录进程已退出（退出码 ${exitCode}），请重试。`, `Sign-in exited (code ${exitCode}). Please try again.`);
        setPhase("failed", reason);
        return;
      }
      if (tellsState && readState) {
        setPhase("verifying", "");
        const st = await readState();
        if (disposed || phase === "cancelled") return;
        if (st?.logged_in && (!reauth || exitCode === 0)) {
          enterSucceeded();
        } else {
          const reason = codeSubmitted
            ? codeFailedReason()
            : L("尚未检测到登录状态，请重试。", "Sign-in was not detected. Please try again.");
          setPhase("failed", reason);
        }
        return;
      }
      // Without tellsState, rely strictly on CLI exit code; never report signed in on non-zero/unknown.
      if (exitCode === 0) {
        enterSucceeded();
      } else {
        const reason = codeSubmitted
          ? codeFailedReason()
          : L("登录未完成，请重试。", "Sign-in did not complete. Please try again.");
        setPhase("failed", reason);
      }
    }

    function onMessage(event) {
      if (disposed) return;
      const data = event?.data;
      if (!data || data.type !== "agentnave:terminal" || session == null || data.session !== session) return;
      if (data.action === "output" && typeof data.text === "string") {
        parser.feed(data.text);
        const snap = parser.snapshot();
        if (snap.url && snap.url !== url) {
          url = snap.url;
          clearTimer(fallbackTimer); fallbackTimer = null;
          if (phase === "starting") setPhase("waiting", "");
          else render();
        }
        if (phase === "verifying" && snap.codeRejected) {
          submitting = false;
          parser.clearCodeRejected();
          setPhase("waiting", L("验证码无效或已过期，请重新粘贴。", "Invalid or expired code. Please paste a new one."));
        }
        if (snap.needsFallbackPrompt && !terminalOpen && (phase === "starting" || phase === "waiting")) {
          setTerminalOpen(true);
        }
      } else if (data.action === "exited") {
        void handleExit(data.code);
      }
    }

    globalThis.window?.addEventListener?.("message", onMessage);
    if (session != null) {
      createFrame(session);
      scheduleFallback();
      schedulePoll();
    }
    render();

    return {
      root,
      phase: () => phase,
      session: () => session,
      isTerminalOpen: () => terminalOpen,
      setSession(nextSession) {
        if (disposed) {
          closeTerminalSession(nextSession);
          return;
        }
        session = nextSession;
        createFrame(session);
        scheduleFallback();
        schedulePoll();
        render();
      },
      setFailed(message) {
        if (disposed) return;
        setPhase("failed", message);
      },
      refreshState(state) {
        if (disposed) return;
        if (!reauth && state?.logged_in && phase !== "succeeded" && phase !== "cancelled") {
          enterSucceeded();
        } else if (phase === "succeeded") {
          render();
        }
      },
      dispose() {
        if (disposed) return;
        disposed = true;
        clearTimers();
        globalThis.window?.removeEventListener?.("message", onMessage);
        const closing = session;
        session = null;
        url = null;
        codeDraft = "";
        if (phase !== "succeeded") phase = "cancelled";
        closeTerminalSession(closing);
      },
    };
  }

  rootAN.accountLogin = {
    isValidLoginUrl,
    createParser,
    sanitizeCode,
    mount,
  };
}
