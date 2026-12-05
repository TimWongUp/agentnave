# Contributing to AgentNave

Contributions are welcome via GitHub Issues and PRs (`TimWongUp/agentnave`). Agent-facing architecture and delivery rules live in [AGENTS.md](AGENTS.md) and [docs/context/architecture.md](docs/context/architecture.md); security disclosures follow [SECURITY.md](SECURITY.md).

## Setup & Checks

Requires Python 3.12+ and `uv` (plus Rust + Node for `apps/tray`):

```bash
uv sync --locked --all-groups
uv run ruff format --check . && uv run ruff check . && uv run pyright && uv run pytest
```

Tray release bundle (macOS): `cd apps/tray && npx @tauri-apps/cli@2 build --bundles app`. Automated tests must use fake executables and never consume live provider quota.

## 静态 mock 自查（不启动托盘 App）

从仓库根目录建临时静态路由目录（不要直接以 `apps/tray/ui` 为根目录，否则 `/chat/common.js` 等路径会 404）：

```bash
preview_root=$(mktemp -d) && preview_home=$(mktemp -d)
for section in settings chat panel manage; do
  mkdir -p "$preview_root/$section"
  for asset in "$PWD"/apps/tray/ui/*; do ln -s "$asset" "$preview_root/$section/$(basename "$asset")"; done
  ln -s "$PWD/apps/tray/ui/$section.html" "$preview_root/$section/index.html"
done
ln -s "$PWD/apps/tray/ui/avatars/avatars.js" "$preview_root/avatars.js"
for asset in "$PWD"/apps/tray/ui/avatars/avatar-*; do ln -s "$asset" "$preview_root/$(basename "$asset")"; done
printf '{}\n' > "$preview_root/avatar-settings"
HOME="$preview_home" python3 -m http.server 8765 --bind 127.0.0.1 --directory "$preview_root"
```

访问 `/settings/?mock#hosts`、`/chat/?mock&hosts=fresh`、`/panel/?mock&hosts=fresh`（支持 `hosts=typical|midway|done` 与 `scene=empty|quiet|live`）。只有真实 App 验收可改 `tested` 标记。
