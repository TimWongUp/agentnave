"""Executable architectural invariants converted from repo-dev agent prose.

Enforces module dependency direction, relay stdlib-only closure, no provider-name
branching in core/history layers, adapter no-silent-defaults, cross-language
version/schema/provider parity, tray read-only git_pr, art alpha channels,
retired MCP tool-name hygiene, Runtime volatile-state restart_safe wiring, and
start_agent schema-to-dispatch-reference parity.
"""

from __future__ import annotations

import ast
import asyncio
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import cast, get_args

import pytest

from agentnave.adapters import get_adapter
from agentnave.models import InvocationRequest
from agentnave.orchestration_roles import ProviderName

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "agentnave"
TRAY_SRC = ROOT / "apps" / "tray" / "src"
ALL_PROVIDERS: tuple[str, ...] = tuple(sorted(get_args(ProviderName.__value__)))


def _module_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level
            found.add(f"{prefix}{node.module or ''}")
    return found


def _matches_any(imp: str, forbidden: tuple[str, ...]) -> bool:
    return any(
        imp == target or imp.startswith(f"{target}.") or imp.startswith(target)
        for target in forbidden
    )


def test_service_layer_import_direction() -> None:
    """Enforce mcp_* -> conversations -> group -> core -> processes / adapters and host <-> adapters."""
    adapter_forbidden = (
        "agentnave.host",
        "agentnave.mcp_",
        "agentnave.conversations",
        "agentnave.group",
        "agentnave.core",
        "agentnave.processes",
    )
    for path in sorted((SRC / "adapters").glob("*.py")):
        bad = sorted(imp for imp in _module_imports(path) if _matches_any(imp, adapter_forbidden))
        assert not bad, f"{path.relative_to(ROOT)} violates adapter import boundary: {bad}"

    host_bad = sorted(
        imp
        for imp in _module_imports(SRC / "host.py")
        if _matches_any(imp, ("agentnave.adapters",))
    )
    assert not host_bad, f"host.py must not import adapters: {host_bad}"

    layer_forbidden: dict[str, tuple[str, ...]] = {
        "processes.py": (
            "agentnave.core",
            "agentnave.group",
            "agentnave.conversations",
            "agentnave.mcp_",
        ),
        "core.py": ("agentnave.group", "agentnave.conversations", "agentnave.mcp_"),
        "group.py": ("agentnave.conversations", "agentnave.mcp_"),
        "conversations.py": ("agentnave.mcp_",),
    }
    for filename, forbidden in layer_forbidden.items():
        bad = sorted(imp for imp in _module_imports(SRC / filename) if _matches_any(imp, forbidden))
        assert not bad, f"{filename} violates upward dependency boundary: {bad}"


def test_relay_has_no_third_party_transitive_imports() -> None:
    """relay.py runs before the service process and must stay stdlib-only (+ thin lease helper)."""
    visited: set[str] = set()
    queue = ["agentnave.relay"]
    third_party: list[tuple[str, str]] = []
    while queue:
        mod = queue.pop()
        if mod in visited:
            continue
        visited.add(mod)
        rel = ROOT / "src" / Path(*mod.split("."))
        path = rel.with_suffix(".py") if rel.with_suffix(".py").is_file() else rel / "__init__.py"
        if not path.is_file():
            continue
        for imp in _module_imports(path):
            top = imp.lstrip(".").split(".")[0]
            if top == "agentnave":
                queue.append(imp)
            elif top and top != "__future__" and top not in sys.stdlib_module_names:
                third_party.append((mod, imp))
    assert not third_party, f"relay transitive third-party imports forbidden: {third_party}"
    assert visited <= {"agentnave.relay", "agentnave.service_lease"}, (
        f"relay pulled unexpected internal modules: {sorted(visited)}"
    )


def test_core_and_history_layers_do_not_branch_on_provider_names() -> None:
    """Provider-specific logic belongs in adapters; core/history must stay provider-agnostic."""
    provider_set = set(ALL_PROVIDERS)
    targets = ("core.py", "group.py", "conversations.py", "store.py", "db.py")
    violations: list[str] = []
    for name in targets:
        tree = ast.parse((SRC / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            for expr in (node.left, *node.comparators):
                values: list[object] = []
                if isinstance(expr, ast.Constant):
                    values.append(expr.value)
                elif isinstance(expr, ast.Tuple | ast.Set | ast.List):
                    values.extend(elt.value for elt in expr.elts if isinstance(elt, ast.Constant))
                for val in values:
                    if isinstance(val, str) and val in provider_set:
                        violations.append(f"{name}:{node.lineno} compares provider {val!r}")
    assert not violations, f"Provider-name branching in core/history: {violations}"


@pytest.mark.parametrize("provider", ALL_PROVIDERS)
def test_adapters_do_not_inject_silent_defaults_or_prompt_additions(
    provider: str, tmp_path: Path
) -> None:
    """With empty provider_options, no adapter may set model, effort, permission, or alter prompt."""
    prompt = "INVARIANT_PROBE_PROMPT_7391"
    cmd = get_adapter(provider).prepare(InvocationRequest(provider, prompt, tmp_path))
    try:
        argv_str = " ".join(cmd.argv)
        forbidden_flags = (
            "--model",
            "--effort",
            "--reasoning-effort",
            "--thinking",
            "--permission-mode",
            "--dangerously-skip-permissions",
            "--full-auto",
            "--sandbox",
            "--approval-mode",
            "--append-system-prompt",
            "--system-prompt",
        )
        for flag in forbidden_flags:
            assert flag not in argv_str, f"{provider} injected silent flag {flag!r}: {cmd.argv}"
        assert dict(cmd.extra_env) == {}, f"{provider} set unexpected extra_env: {cmd.extra_env}"

        if cmd.stdin:
            decoded = cmd.stdin.decode("utf-8")
            if decoded.lstrip().startswith("{"):
                payload = cast(dict[str, object], json.loads(decoded))
                assert payload.get("prompt") == prompt, f"{provider} altered prompt: {payload}"
                assert payload.get("model") is None, f"{provider} set silent model: {payload}"
                assert payload.get("effort") is None, f"{provider} set silent effort: {payload}"
            else:
                assert decoded == prompt, f"{provider} altered raw stdin prompt: {decoded!r}"
        else:
            prompt_files = [p for p in cmd.cleanup_paths if p.is_file()]
            assert prompt_files, f"{provider} passed prompt via neither stdin nor cleanup file"
            assert prompt_files[0].read_text(encoding="utf-8") == prompt
    finally:
        for path in cmd.cleanup_paths:
            path.unlink(missing_ok=True)


def test_python_and_tray_package_versions_match() -> None:
    py_version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    cargo_version = tomllib.loads(
        (ROOT / "apps" / "tray" / "Cargo.toml").read_text(encoding="utf-8")
    )["package"]["version"]
    init_tree = ast.parse((SRC / "__init__.py").read_text(encoding="utf-8"))
    init_versions = [
        ast.literal_eval(node.value)
        for node in init_tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets)
    ]
    assert init_versions == [py_version], (
        f"__init__.py ({init_versions}) != pyproject ({py_version})"
    )
    assert cargo_version == py_version, f"Cargo.toml ({cargo_version}) != pyproject ({py_version})"


def _extract_int(path: Path, pattern: str) -> int:
    match = re.search(pattern, path.read_text(encoding="utf-8"))
    assert match is not None, f"Pattern {pattern!r} not found in {path.relative_to(ROOT)}"
    return int(match.group(1))


def test_python_and_tray_sqlite_schema_versions_match() -> None:
    pairs = (
        (
            "agentnave.db",
            SRC / "db.py",
            r"^SCHEMA_VERSION\s*=\s*(\d+)",
            TRAY_SRC / "db.rs",
            r"const SCHEMA_VERSION:\s*i64\s*=\s*(\d+);",
        ),
        (
            "worktrees.db",
            SRC / "isolated" / "store.py",
            r"^SCHEMA_VERSION\s*=\s*(\d+)",
            TRAY_SRC / "isolated" / "store.rs",
            r"const VERSION:\s*i64\s*=\s*(\d+);",
        ),
        (
            "mail.db",
            SRC / "collab" / "mail_db.py",
            r"^MAIL_SCHEMA_VERSION\s*=\s*(\d+)",
            TRAY_SRC / "manage" / "mail.rs",
            r"const SUPPORTED_MAIL_SCHEMA_VERSION:\s*i64\s*=\s*(\d+);",
        ),
    )
    for db_name, py_path, py_pat, rs_path, rs_pat in pairs:
        py_ver = _extract_int(py_path, f"(?m){py_pat}")
        rs_ver = _extract_int(rs_path, rs_pat)
        assert py_ver == rs_ver, f"{db_name} schema mismatch: Python={py_ver} vs Rust={rs_ver}"


def test_provider_registries_stay_in_sync_across_python_rust_and_skills() -> None:
    expected = set(ALL_PROVIDERS)
    for name in expected:
        assert get_adapter(name).name == name

    rules = json.loads((SRC / "orchestration_rules.json").read_text(encoding="utf-8"))
    assert set(rules["meeting_defaults"]["provider_names"]) == expected

    providers_rs = (TRAY_SRC / "providers.rs").read_text(encoding="utf-8")
    rs_block = re.search(
        r"pub const PROVIDERS:\s*\[&str;\s*\d+\]\s*=\s*\[(.*?)\];", providers_rs, re.S
    )
    assert rs_block is not None
    rs_providers = set(re.findall(r'"([a-z0-9_-]+)"', rs_block.group(1)))
    assert rs_providers == expected, f"providers.rs mismatch: {rs_providers} != {expected}"

    launch_block = re.search(
        r"pub const LAUNCH_HOST_CLIS:\s*\[&str;\s*\d+\]\s*=\s*\[(.*?)\];", providers_rs, re.S
    )
    assert launch_block is not None
    rs_launch = set(re.findall(r'"([a-z0-9_-]+)"', launch_block.group(1)))
    py_launch = {p for p in expected if get_adapter(p).default_host_cli_mode == "launch"}
    assert rs_launch == py_launch, (
        f"LAUNCH_HOST_CLIS mismatch: Rust={rs_launch} vs Python={py_launch}"
    )

    manager_refs = {
        p.stem for p in (ROOT / "skills" / "agentnave-manager" / "references").glob("*.md")
    }
    missing_refs = sorted(expected - manager_refs)
    assert not missing_refs, f"Missing provider skill references: {missing_refs}"


def test_tray_git_pr_contains_no_mutating_git_or_gh_subcommands() -> None:
    """ADR-0126: tray git/PR status inspection must remain strictly read-only."""
    forbidden_tokens = {
        "commit",
        "push",
        "pull",
        "merge",
        "rebase",
        "cherry-pick",
        "reset",
        "checkout",
        "switch",
        "add",
        "rm",
        "tag",
        "stash",
        "fetch",
        "clean",
    }
    git_pr_files = [
        p
        for p in [TRAY_SRC / "git_pr.rs", *sorted((TRAY_SRC / "git_pr").rglob("*.rs"))]
        if p.is_file() and p.name != "tests.rs" and "tests" not in p.parts
    ]
    violations: list[str] = []
    for path in git_pr_files:
        text = path.read_text(encoding="utf-8")
        # Inspect string array literals passed to git.run / run_gh / .args([...])
        for match in re.finditer(r"&\s*\[([^\]]+)\]", text):
            literals = re.findall(r'"([^"]+)"', match.group(1))
            if not literals:
                continue
            first = literals[0]
            if first in forbidden_tokens:
                violations.append(f"{path.relative_to(ROOT)} invokes mutating {first!r}")
            if (
                first == "pr"
                and len(literals) > 1
                and literals[1] not in ("view", "list", "status", "checks", "diff")
            ):
                violations.append(
                    f"{path.relative_to(ROOT)} invokes mutating gh pr {literals[1]!r}"
                )
    assert not violations, f"Non-read-only git/gh command in tray git_pr: {violations}"


def _png_has_alpha(data: bytes) -> bool:
    if data[:8] != b"\x89PNG\r\n\x1a\n" or len(data) < 26:
        return False
    return data[25] in (4, 6) or b"tRNS" in data


def _webp_has_alpha(data: bytes) -> bool:
    if len(data) < 21 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return False
    chunk = data[12:16]
    if chunk == b"VP8X":
        return bool(data[20] & 0x10)
    return chunk == b"VP8L"


def test_tray_art_png_and_webp_assets_carry_alpha_channel() -> None:
    """Every PNG/WebP art asset under apps/tray/ui/art/ must have a true alpha channel."""
    art_root = ROOT / "apps" / "tray" / "ui" / "art"
    missing_alpha: list[str] = []
    for path in sorted(art_root.rglob("*")):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if (suffix == ".png" and not _png_has_alpha(path.read_bytes())) or (
            suffix == ".webp" and not _webp_has_alpha(path.read_bytes())
        ):
            missing_alpha.append(str(path.relative_to(ROOT)))
    assert not missing_alpha, f"Art assets without alpha channel: {missing_alpha[:10]}"


def test_skills_and_rules_do_not_reference_removed_mcp_tools() -> None:
    removed_tools = (
        "wait_any",
        "start_round",
        "review_round",
        "start_agents",
        "agentnave-studio-mcp",
    )
    targets = [*sorted((ROOT / "skills").rglob("*.md")), SRC / "orchestration_rules.json"]
    hits: list[str] = []
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for tool in removed_tools:
            if re.search(rf"\b{re.escape(tool)}\b", text):
                hits.append(f"{path.relative_to(ROOT)} references removed tool {tool!r}")
    assert not hits, f"Stale tool names found: {hits}"


_NON_RESTART_GATING_RUNTIME_ATTRS = frozenset(
    {
        "transport_snapshots",  # ephemeral per-call delivery snapshots
        "manager",  # active invocations reported directly in list_invocations["invocations"]
        "active_inbox_waits",  # live call-scoped wait sets (blocked by in-flight RPCs)
        "active_waits",  # live call-scoped wait counters (blocked by in-flight RPCs)
        "cancelling",  # active cancel RPC markers
        "writer_starts",  # per-boss in-flight start locks
        "inbox_snapshot",  # published disk snapshot mirror
        "inbox_tracker",  # derived inbox state projector
        "inbox_watchers",  # in-flight waiter wakeup events
        "_inbox_scheduled",  # event-loop coalescing handle
        "_inbox_closed",  # shutdown flag
    }
)


def _runtime_init_attrs() -> set[str]:
    tree = ast.parse((SRC / "mcp_runtime.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "Runtime":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                    attrs: set[str] = set()
                    for sub in ast.walk(item):
                        targets: list[ast.expr] = []
                        if isinstance(sub, ast.Assign):
                            targets = sub.targets
                        elif isinstance(sub, ast.AnnAssign):
                            targets = [sub.target]
                        for target in targets:
                            if (
                                isinstance(target, ast.Attribute)
                                and isinstance(target.value, ast.Name)
                                and target.value.id == "self"
                            ):
                                attrs.add(target.attr)
                    return attrs
    raise AssertionError("Runtime.__init__ not found in mcp_runtime.py")


def _list_invocations_restart_safe_roots() -> tuple[set[str], set[str]]:
    tree = ast.parse((SRC / "mcp_tasks.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
            node.name == "list_invocations"
        ):
            roots: set[str] = set()
            chains: set[str] = set()
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "restart_safe"
                ):
                    parts: list[str] = []
                    cur: ast.expr = sub.func.value
                    while isinstance(cur, ast.Attribute):
                        parts.append(cur.attr)
                        cur = cur.value
                    if isinstance(cur, ast.Name):
                        parts.append(cur.id)
                    parts.reverse()
                    chains.add(".".join(parts))
                    if "lifespan_context" in parts:
                        idx = parts.index("lifespan_context")
                        if idx + 1 < len(parts):
                            roots.add(parts[idx + 1])
                    elif parts:
                        roots.add(parts[0])
            return roots, chains
    raise AssertionError("list_invocations not found in mcp_tasks.py")


def test_runtime_state_attributes_accounted_for_in_restart_safe() -> None:
    """Every volatile state attribute on Runtime must wire restart_safe() into list_invocations."""
    runtime_attrs = _runtime_init_attrs()
    wired_roots, wired_chains = _list_invocations_restart_safe_roots()

    unaccounted = sorted(runtime_attrs - wired_roots - _NON_RESTART_GATING_RUNTIME_ATTRS)
    assert not unaccounted, (
        "Runtime.__init__ added stateful attribute(s) not wired into "
        f"mcp_tasks.list_invocations()['restart_safe']: {unaccounted}. "
        "Wire <attr>.restart_safe() into list_invocations() or explicitly audit why it is "
        "safe across relay hot-swaps in _NON_RESTART_GATING_RUNTIME_ATTRS."
    )
    stale = sorted(_NON_RESTART_GATING_RUNTIME_ATTRS - runtime_attrs)
    assert not stale, f"Stale _NON_RESTART_GATING_RUNTIME_ATTRS entries: {stale}"
    assert "conversations.isolated" in wired_chains, (
        "conversations.isolated.restart_safe() must remain wired in list_invocations()"
    )


def test_start_agent_top_level_params_documented_in_dispatch_reference() -> None:
    """Published top-level start_agent schema parameters must stay documented in dispatch.md."""
    from agentnave.mcp_server import mcp

    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
    start_agent_tool = tools["start_agent"]
    raw_props = start_agent_tool.input_schema.get("properties", {})
    assert isinstance(raw_props, dict), "Expected dict properties in start_agent input_schema"
    props_map = cast(dict[str, object], raw_props)
    props = sorted(props_map)
    assert props, "Expected non-empty start_agent top-level schema properties"

    dispatch_doc = (ROOT / "skills" / "agentnave-manager" / "references" / "dispatch.md").read_text(
        encoding="utf-8"
    )
    missing = [name for name in props if f"`{name}`" not in dispatch_doc]
    assert not missing, (
        "Published start_agent top-level parameter(s) missing from "
        f"skills/agentnave-manager/references/dispatch.md: {missing}"
    )
