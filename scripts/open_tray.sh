#!/bin/sh
# Open a tray bundle with the environment of a desktop launch.
set -eu

# T3 Code's Antigravity ACP profile markers, judged before ANTIGRAVITY_* goes below; a real SSH
# login, the user's own BROWSER and a GEMINI_HOME of their own stay.
t3_home="${T3CODE_HOME:-$HOME/.t3}"
t3_profiles="${t3_home%/}/userdata/providers/antigravity/"
acp_app_data="${ANTIGRAVITY_APP_DATA_DIR:-}"
t3_agy_profile=0
if [ -n "${AGY_ACP_FORCE_FILE_STORAGE:-}" ]; then t3_agy_profile=1; fi
case "${acp_app_data%/}" in */antigravity-acp) t3_agy_profile=1 ;; esac
case "${GEMINI_HOME:-}" in "$t3_profiles"*) t3_agy_profile=1 ;; esac
if [ "$t3_agy_profile" = 1 ]; then unset GEMINI_HOME AGY_CLI_FORCE_FILE_TOKEN_STORAGE; fi
if [ "${SSH_CONNECTION:-}" = "127.0.0.1 0 127.0.0.1 0" ]; then unset SSH_CONNECTION; fi
case "${BROWSER:-}" in *__T3_ANTIGRAVITY_AUTH_URL__*) unset BROWSER ;; esac
unset AGY_ACP_FORCE_FILE_STORAGE
# Inside a Claude Code session CLAUDE_CONFIG_DIR names that session's account. The App would take
# it as the default account's folder (ADR-0118) and its row would share a named account's file.
if [ -n "${CLAUDECODE:-}" ]; then unset CLAUDE_CONFIG_DIR; fi
unset TMPDIR TEMP TMP CLAUDECODE ELECTRON_RUN_AS_NODE
# A Claude Code session's own markers, as HOST_SESSION_ENV in src/agentnave/adapters/claude.py
# lists them: a tray holding them runs its CLI probes as that session's children, and Claude's
# model listing then fails. The user's own CLAUDE_CODE_* settings stay.
unset CLAUDE_CODE_ENTRYPOINT CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH CLAUDE_CODE_ACCOUNT_UUID \
  CLAUDE_CODE_SESSION_ID CLAUDE_CODE_HOST_SESSION_ID CLAUDE_CODE_CHILD_SESSION \
  CLAUDE_CODE_SESSION_ATTENDED CLAUDE_CODE_MESSAGING_SOCKET CLAUDE_CODE_MESSAGING_TOKEN \
  CLAUDE_CODE_EXECPATH CLAUDE_CODE_DESKTOP_APP_VERSION CLAUDE_EFFORT CLAUDE_PID \
  CLAUDE_AGENT_SDK_VERSION
for var in $(env | awk -F= '/^(ANTIGRAVITY|T3_ACP_MCP|T3CODE)_[A-Za-z0-9_]*=/ && $1 != "T3CODE_HOME" && $1 != "ANTIGRAVITY_CLI_HOME" { print $1 }'); do
  unset "$var"
done
exec /usr/bin/open "$@"
