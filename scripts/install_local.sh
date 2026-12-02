#!/bin/sh
# Install or roll back a local AgentNave macOS bundle and its matching service.
set -eu

[ "$(uname)" = Darwin ] || { echo "本机安装脚本只支持 macOS" >&2; exit 1; }
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
exec uv run --no-project --python 3.12 python "$SCRIPT_DIR/local_install.py" "$@"
