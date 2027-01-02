use super::*;

fn active_hermes_profile(root: &Root) -> Option<PathBuf> {
    if root.source == "user"
        || root
            .path
            .parent()?
            .file_name()
            .is_some_and(|name| name == "profiles")
    {
        return None;
    }
    let name = read_regular(&root.path.join("active_profile")).ok()?;
    let name = name.trim().trim_start_matches('\u{feff}');
    if name == "default"
        || name.is_empty()
        || name.len() > 64
        || !name.bytes().next()?.is_ascii_alphanumeric()
        || !name.bytes().all(|byte| {
            byte.is_ascii_lowercase() || byte.is_ascii_digit() || matches!(byte, b'_' | b'-')
        })
    {
        return None;
    }
    let profile = root.path.join("profiles").join(name);
    (profile.is_dir() && !root.path.join("profiles/.deleted").join(name).exists())
        .then_some(profile)
}

impl Hosts {
    pub(super) fn registry(&self) -> Vec<Host> {
        let h = &self.context.home;
        let specs = [
            (
                "zcode",
                "ZCode",
                "zcode",
                None,
                h.join(".zcode"),
                "cli/config.json",
                Format::Zcode,
                "servers",
            ),
            (
                "codex",
                "Codex",
                "codex",
                Some("CODEX_HOME"),
                h.join(".codex"),
                "config.toml",
                Format::Toml,
                "mcp_servers",
            ),
            (
                "claude",
                "Claude",
                "claude",
                Some("CLAUDE_CONFIG_DIR"),
                h.join(".claude"),
                ".claude.json",
                Format::Json,
                "mcpServers",
            ),
            (
                "codebuddy",
                "CodeBuddy Code",
                "codebuddy",
                Some("CODEBUDDY_CONFIG_DIR"),
                h.join(".codebuddy"),
                ".mcp.json",
                Format::Json,
                "mcpServers",
            ),
            (
                "workbuddy",
                text("WorkBuddy 桌面", "WorkBuddy Desktop"),
                "workbuddy",
                Some("WORKBUDDY_CONFIG_DIR"),
                h.join(".workbuddy"),
                "mcp.json",
                Format::Json,
                "mcpServers",
            ),
            (
                "grok",
                "Grok CLI",
                "grok",
                Some("GROK_HOME"),
                h.join(".grok"),
                "config.toml",
                Format::Toml,
                "mcp_servers",
            ),
            (
                "antigravity",
                "Antigravity",
                "agy",
                None,
                h.join(".gemini/config"),
                "mcp_config.json",
                Format::Json,
                "mcpServers",
            ),
            (
                "pi",
                "Pi",
                "pi",
                Some("PI_CODING_AGENT_DIR"),
                h.join(".pi/agent"),
                "mcp.json",
                Format::Json,
                "mcpServers",
            ),
            (
                // The home-level patch layer applies to the desktop App and every CLI profile.
                "deepseek",
                "DeepSeek Harness",
                "dsh",
                Some("DSH_HOME"),
                h.join(".dsh"),
                "cordis.patch.yml",
                Format::DshPatch,
                "insert",
            ),
            (
                "hermes",
                "Hermes",
                "hermes",
                Some("HERMES_HOME"),
                hermes_default(h),
                "config.yaml",
                Format::Yaml,
                "mcp_servers",
            ),
            (
                "opencode",
                "OpenCode",
                "opencode",
                Some("OPENCODE_CONFIG_DIR"),
                opencode_default(h, &self.context.env, self.shell.as_ref()),
                "opencode.json",
                Format::Zcode,
                "servers",
            ),
        ];
        let build = |(id, label, binary, var, default, file, format, key): Spec| {
            let boss = crate::providers::boss_of(id);
            let mut root = roots::resolve(
                &self.context,
                &self.settings,
                self.shell.as_ref(),
                id,
                var,
                default,
            );
            if id == "hermes"
                && let Some(profile) = active_hermes_profile(&root)
            {
                root.path = profile;
            }
            // A named account's folder or discovered T3 profile is already concrete on disk.
            if self.manual_roots.contains(id)
                || split::is_account_row(id)
                || split::is_t3_antigravity_row(id)
            {
                root.confirmed = true;
            }
            let mut paths = vec![root.path.join(file)];
            if id == "opencode" {
                let json_path = root.path.join("opencode.json");
                let jsonc_path = root.path.join("opencode.jsonc");
                if !json_path.exists() && jsonc_path.exists() {
                    paths = vec![jsonc_path];
                } else if jsonc_path.exists() {
                    paths = vec![jsonc_path, json_path];
                }
            }
            if matches!(id, "claude" | "claude-desktop") && root.source == "default" {
                paths = vec![h.join(".claude.json")];
            }
            let mut unique = HashSet::new();
            paths.retain(|p| unique.insert(p.clone()));
            let config = if paths.len() == 1 {
                paths[0].clone()
            } else {
                paths
                    .iter()
                    .rev()
                    .find(|p| {
                        if safe_path(p, &self.context.home).is_err() {
                            return p.exists() || p.is_symlink();
                        }
                        read_regular(p).is_ok_and(|raw| match Document::parse(&raw, format, key) {
                            Ok(d) => d.entry.is_some(),
                            Err(_) => true,
                        })
                    })
                    .unwrap_or_else(|| paths.last().unwrap())
                    .clone()
            };
            let skill = Some(skill_path(id, &root.path, h));
            Host {
                home: self.context.home.clone(),
                id,
                boss,
                label,
                binary,
                skill,
                root,
                config,
                format,
                key,
                user_layers: paths,
            }
        };
        let mut hosts: Vec<Host> = specs.into_iter().map(&build).collect();
        // The readers of each row's file show on its card, not in its name (ADR-0071).
        let rows = split::rows(
            &self.context,
            &hosts,
            &self.codex_homes,
            &self.t3_antigravity_homes,
        );
        hosts.extend(rows.into_iter().map(&build));
        hosts
    }
}

fn opencode_default(home: &Path, env: &BTreeMap<String, String>, shell: Option<&Shell>) -> PathBuf {
    let xdg = env
        .get("XDG_CONFIG_HOME")
        .or_else(|| {
            shell
                .and_then(|res| res.as_ref().ok())
                .and_then(|map| map.get("XDG_CONFIG_HOME"))
        })
        .map(|v| v.trim())
        .filter(|v| !v.is_empty());
    if let Some(xdg) = xdg {
        let base = if let Some(rest) = xdg.strip_prefix("~/") {
            home.join(rest)
        } else {
            PathBuf::from(xdg)
        };
        if base.is_absolute() {
            return base.join("opencode");
        }
    }
    home.join(".config/opencode")
}

/// T3 Code symlinks `<profile>/config/skills` to `~/.gemini/config/skills`. Resolve a safe link
/// (or a not-yet-linked T3 profile) to the shared directory so Skill installation neither fails
/// as blocked nor replaces T3's link; unsafe links stay unresolved so `safe_path` still rejects.
fn skill_path(id: &str, root: &Path, home: &Path) -> PathBuf {
    let skills = root.join("skills");
    if !split::is_t3_antigravity_row(id) {
        return skills.join("agn-manager");
    }
    if skills.is_symlink() {
        if let Ok(target) = fs::read_link(&skills) {
            let resolved = if target.is_absolute() {
                target
            } else {
                root.join(target)
            };
            if resolved.starts_with(home) && safe_path(&resolved, home).is_ok() {
                return resolved.join("agn-manager");
            }
        }
        return skills.join("agn-manager");
    }
    if skills.exists() {
        return skills.join("agn-manager");
    }
    home.join(".gemini/config/skills/agn-manager")
}
