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


def _package_parts(path: Path) -> tuple[str, ...]:
    rel = path.resolve().relative_to((ROOT / "src").resolve())
    return rel.parts[:-1]


def _module_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    pkg = _package_parts(path)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                climb = node.level - 1
                base_parts = pkg[: len(pkg) - climb] if climb <= len(pkg) else ()
                mod_parts = tuple(node.module.split(".")) if node.module else ()
                base = ".".join((*base_parts, *mod_parts))
            else:
                base = node.module or ""
            if base and base != "agentnave":
                found.add(base)
            for alias in node.names:
                if alias.name != "*":
                    found.add(f"{base}.{alias.name}" if base else alias.name)
    return found


def _matches_any(imp: str, forbidden: tuple[str, ...]) -> bool:
    for target in forbidden:
        if target.endswith("_"):
            if imp.startswith(target):
                return True
        elif imp == target or imp.startswith(f"{target}."):
            return True
    return False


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


def _resolve_internal_module(dotted: str) -> str | None:
    parts = dotted.split(".")
    for end in range(len(parts), 0, -1):
        candidate = ROOT / "src" / Path(*parts[:end])
        if candidate.with_suffix(".py").is_file() or (candidate / "__init__.py").is_file():
            return ".".join(parts[:end])
    return None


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
            top = imp.split(".")[0]
            if top == "agentnave":
                internal = _resolve_internal_module(imp)
                if internal is not None:
                    queue.append(internal)
            elif top and top != "__future__" and top not in sys.stdlib_module_names:
                third_party.append((mod, imp))
    assert not third_party, f"relay transitive third-party imports forbidden: {third_party}"
    assert visited <= {"agentnave.relay", "agentnave.service_lease"}, (
        f"relay pulled unexpected internal modules: {sorted(visited)}"
    )


def test_only_decision_http_sends_outbound_http() -> None:
    """Model requests leave the service only through the decision engine (ADR-0149).

    collab/worker_cli.py talks to the local collaboration sidecar on loopback only.
    """
    http_clients = ("urllib.request", "http.client", "httpx", "requests", "aiohttp", "urllib3")
    allowed = {SRC / "decision_http.py", SRC / "collab" / "worker_cli.py"}
    found = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path not in allowed
        and any(_matches_any(imp, http_clients) for imp in _module_imports(path))
    )
    assert not found, f"outbound HTTP outside decision_http.py: {found}"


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


@pytest.mark.claude_tui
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
                if payload.get("type") == "user":
                    # A stream-json user frame (CodeBuddy) carries the prompt as its only text block.
                    message = cast(dict[str, object], payload["message"])
                    blocks = cast(list[dict[str, object]], message["content"])
                    assert [block.get("text") for block in blocks] == [prompt], (
                        f"{provider} altered prompt: {payload}"
                    )
                else:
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


def test_tray_tauri_capabilities_watch_directory_exists() -> None:
    """A missing tauri-build rerun-if-changed directory invalidates every Cargo build."""
    assert (TRAY_SRC.parent / "capabilities").is_dir()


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

    manager_refs = {p.stem for p in (ROOT / "skills" / "agn-manager" / "references").glob("*.md")}
    missing_refs = sorted(expected - manager_refs)
    assert not missing_refs, f"Missing provider skill references: {missing_refs}"


def _strip_rust_comments(source: str) -> str:
    """Strip Rust `//` and `/* ... */` comments while preserving string literals intact."""
    out: list[str] = []
    i = 0
    n = len(source)
    block_comment = 0
    raw_hashes: int | None = None
    in_string = False
    while i < n:
        ch = source[i]
        if block_comment > 0:
            if ch == "/" and i + 1 < n and source[i + 1] == "*":
                block_comment += 1
                i += 2
            elif ch == "*" and i + 1 < n and source[i + 1] == "/":
                block_comment -= 1
                i += 2
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
        elif raw_hashes is not None:
            if ch == '"' and source[i + 1 : i + 1 + raw_hashes] == "#" * raw_hashes:
                out.append(source[i : i + 1 + raw_hashes])
                i += 1 + raw_hashes
                raw_hashes = None
            else:
                out.append(ch)
                i += 1
        elif in_string:
            if ch == "\\" and i + 1 < n:
                out.append(source[i : i + 2])
                i += 2
            else:
                out.append(ch)
                if ch == '"':
                    in_string = False
                i += 1
        else:
            if ch == "/" and i + 1 < n and source[i + 1] == "/":
                nl = source.find("\n", i)
                if nl == -1:
                    break
                out.append("\n")
                i = nl + 1
                continue
            if ch == "/" and i + 1 < n and source[i + 1] == "*":
                block_comment = 1
                i += 2
                continue
            if ch in ("r", "b") and (
                i == 0 or not (source[i - 1].isalnum() or source[i - 1] == "_")
            ):
                raw_m = re.match(r"b?r(#*)\"", source[i:])
                if raw_m:
                    raw_hashes = len(raw_m.group(1))
                    out.append(raw_m.group(0))
                    i += raw_m.end()
                    continue
            out.append(ch)
            if ch == '"':
                in_string = True
            i += 1
    return "".join(out)


def _check_git_pr_tokens(rel_path: Path, literals: list[str], forbidden: set[str]) -> list[str]:
    cmd_tokens = literals[: literals.index("--")] if "--" in literals else literals
    violations: list[str] = []
    for token in cmd_tokens:
        if token in forbidden:
            violations.append(f"{rel_path} invokes mutating {token!r}")
    for idx, token in enumerate(cmd_tokens):
        if token == "pr":
            sub = next((t for t in cmd_tokens[idx + 1 :] if not t.startswith("-")), None)
            if sub is not None and sub not in ("view", "list", "status", "checks", "diff"):
                violations.append(f"{rel_path} invokes mutating gh pr {sub!r}")
        elif token == "auth":
            sub = next((t for t in cmd_tokens[idx + 1 :] if not t.startswith("-")), None)
            if sub is not None and sub != "status":
                violations.append(f"{rel_path} invokes non-status gh auth {sub!r}")
    return violations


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
        rel_path = path.relative_to(ROOT)
        text = _strip_rust_comments(path.read_text(encoding="utf-8"))
        # Inspect every array/slice/vec literal (`&[...]`, `args([...])`, `vec![...]`).
        for match in re.finditer(r"\[([^\[\]]+)\]", text):
            literals = re.findall(r'"([^"]+)"', match.group(1))
            if literals:
                violations.extend(_check_git_pr_tokens(rel_path, literals, forbidden_tokens))
        # Also inspect chained `.arg("...")` calls per statement.
        for stmt in text.split(";"):
            arg_tokens = re.findall(r'\.arg\(\s*"([^"]+)"\s*\)', stmt)
            if arg_tokens:
                violations.extend(_check_git_pr_tokens(rel_path, arg_tokens, forbidden_tokens))
                if "token" in arg_tokens:
                    violations.append(f"{rel_path} passes forbidden .arg('token')")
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
        "run_bot_room",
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
        "active_inbox_waits",  # live call-scoped wait sets (blocked by in-flight RPCs)
        "active_waits",  # live call-scoped wait counters (blocked by in-flight RPCs)
        "cancelling",  # active cancel RPC markers
        "writer_starts",  # per-boss in-flight start locks
        "inbox_snapshot",  # published disk snapshot mirror
        "inbox_tracker",  # derived inbox state projector
        "inbox_watchers",  # in-flight waiter wakeup events
        "_inbox_scheduled",  # event-loop coalescing handle
        "_inbox_closed",  # shutdown flag
        "wait_guidance_state",  # dedup cache: losing it on hot-swap only resends full wait guidance once
    }
)


# Every attribute InvocationManager.__init__ sets, with why a relay hot-swap may (or may not)
# drop it. Live invocations gate the swap through list_invocations["invocations"].
_AUDITED_INVOCATION_MANAGER_ATTRS = frozenset(
    {
        "_records",  # live invocations and in-flight steer writes checked by restart_safe()
        "_pool",  # kept idle processes: retained only for reuse, safe to cold start
        "_seq",  # per-process event ordering counter
        "_closed",  # shutdown flag
        "_closing",  # shutdown flag: attributes later stops to the host closing
        "on_forget",  # wiring callback set by the runtime
        "on_prompt_change",  # wiring callback set by the runtime
        "on_model_change",  # wiring callback set by the runtime
        "on_late_steer_ack",  # wiring callback set by the runtime to update saved history
        "on_inbox_change",  # wiring callback set by the runtime
        "on_warm_admit",  # wiring callback set by the runtime (worker channel slots)
        "on_warm_end",  # wiring callback set by the runtime (worker channel slots)
        "on_turn_channel_activate",  # wiring callback set by the runtime (worker channel gating)
        "on_turn_channel_pause",  # wiring callback set by the runtime (worker channel gating)
        "session_locks",  # configuration: on-disk lock directory
        "health_root",  # configuration: provider health data root
        "_spawn_locks",  # in-flight spawn serialisation, held only while an invocation starts
        "_last_spawn",  # spawn pacing timestamps; losing them only skips one pause
        "_delivered_bot_context",  # dedup cache: a loss only resends a bot context once
    }
)


def test_timeline_is_read_only_and_gates_restart() -> None:
    source = (SRC / "conversations_store.py").read_text(encoding="utf-8")
    method = next(
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == "restart_safe"
    )
    assert any(
        isinstance(node, ast.Call) and ast.unparse(node.func) == "self.timelines.restart_safe"
        for node in ast.walk(method)
    )
    for name in ("timeline", "timeline_store"):
        imports = _module_imports(SRC / f"{name}.py")
        assert not any(
            _matches_any(
                i,
                (
                    "agentnave.core",
                    "agentnave.db",
                    "agentnave.adapters",
                    "agentnave.conversations",
                    "agentnave.processes",
                ),
            )
            for i in imports
        )
    assert "timeline" not in (SRC / "schema.sql").read_text(encoding="utf-8").lower()


def test_invocation_manager_state_attributes_audited() -> None:
    """New volatile state assigned anywhere on InvocationManager must be classified for restart_safe."""
    all_attrs = _class_self_attrs("core.py", "InvocationManager")
    init_attrs = _init_attrs("core.py", "InvocationManager")
    unaccounted = sorted(all_attrs - _AUDITED_INVOCATION_MANAGER_ATTRS)
    assert not unaccounted, (
        f"InvocationManager added attribute(s) {unaccounted}: gate restart_safe on "
        "them or audit why a hot-swap may drop them in _AUDITED_INVOCATION_MANAGER_ATTRS."
    )
    stale = sorted(_AUDITED_INVOCATION_MANAGER_ATTRS - init_attrs)
    assert not stale, f"Stale _AUDITED_INVOCATION_MANAGER_ATTRS entries: {stale}"


def _runtime_init_attrs() -> set[str]:
    return _init_attrs("mcp_runtime.py", "Runtime")


def _class_self_attrs(module: str, class_name: str) -> set[str]:
    tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            attrs: set[str] = set()
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for sub in ast.walk(item):
                        targets: list[ast.expr] = []
                        if isinstance(sub, ast.Assign):
                            targets = sub.targets
                        elif isinstance(sub, (ast.AnnAssign, ast.AugAssign)):
                            targets = [sub.target]
                        for target in targets:
                            if (
                                isinstance(target, ast.Attribute)
                                and isinstance(target.value, ast.Name)
                                and target.value.id == "self"
                            ):
                                attrs.add(target.attr)
            return attrs
    raise AssertionError(f"{class_name} not found in {module}")


def _init_attrs(module: str, class_name: str) -> set[str]:
    tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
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
    raise AssertionError(f"{class_name}.__init__ not found in {module}")


def _attr_chain(expr: ast.expr) -> list[str]:
    parts: list[str] = []
    cur: ast.expr = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    parts.reverse()
    return parts


def _resolve_runtime_chain(parts: list[str], aliases: dict[str, list[str]]) -> list[str]:
    if not parts:
        return []
    expanded = [*aliases[parts[0]], *parts[1:]] if parts[0] in aliases else list(parts)
    if "lifespan_context" in expanded:
        idx = expanded.index("lifespan_context")
        return expanded[idx + 1 :]
    return expanded


def _collect_and_restart_safe_calls(
    expr: ast.expr, aliases: dict[str, list[str]]
) -> tuple[set[str], set[str]]:
    roots: set[str] = set()
    chains: set[str] = set()
    if isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.And):
        for value in expr.values:
            sub_roots, sub_chains = _collect_and_restart_safe_calls(value, aliases)
            roots |= sub_roots
            chains |= sub_chains
    elif (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr == "restart_safe"
    ):
        resolved = _resolve_runtime_chain(_attr_chain(expr.func.value), aliases)
        if resolved:
            roots.add(resolved[0])
            chains.add(".".join(resolved))
    return roots, chains


def _list_invocations_restart_safe_roots() -> tuple[set[str], set[str]]:
    tree = ast.parse((SRC / "mcp_tasks.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
            node.name == "list_invocations"
        ):
            aliases: dict[str, list[str]] = {}
            for stmt in node.body:
                if (
                    isinstance(stmt, ast.Assign)
                    and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name)
                ):
                    target_name = stmt.targets[0].id
                    if isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Name):
                        if stmt.value.func.id == "_conversations":
                            aliases[target_name] = ["conversations"]
                        elif stmt.value.func.id == "_manager":
                            aliases[target_name] = ["manager"]
                        else:
                            aliases.pop(target_name, None)
                    else:
                        chain = _attr_chain(stmt.value)
                        if chain:
                            aliases[target_name] = _resolve_runtime_chain(chain, aliases)
                        else:
                            aliases.pop(target_name, None)
                if isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Dict):
                    for key, val in zip(stmt.value.keys, stmt.value.values, strict=True):
                        if isinstance(key, ast.Constant) and key.value == "restart_safe":
                            return _collect_and_restart_safe_calls(val, aliases)
            raise AssertionError("list_invocations must return a dict with a 'restart_safe' key")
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

    dispatch_doc = (ROOT / "skills" / "agn-manager" / "references" / "dispatch.md").read_text(
        encoding="utf-8"
    )
    missing = [name for name in props if f"`{name}`" not in dispatch_doc]
    assert not missing, (
        "Published start_agent top-level parameter(s) missing from "
        f"skills/agn-manager/references/dispatch.md: {missing}"
    )


def test_dreams_run_the_model_read_only() -> None:
    """Every dream (general and specialist) calls `run_dream_target` with `access="read"`
    (ADR-0154 §2): the service validates and lands proposals; the model never writes."""
    tree = ast.parse((SRC / "dream.py").read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "run_dream_target"
    ]
    assert len(calls) >= 2, "expected general and specialist dream calls to run_dream_target"
    for call in calls:
        access = next((kw.value for kw in call.keywords if kw.arg == "access"), None)
        assert isinstance(access, ast.Constant) and access.value == "read", (
            f"dream.py:{call.lineno} must call run_dream_target with access='read'"
        )


def test_general_dream_prompt_never_exposes_raw_session_paths(tmp_path: Path) -> None:
    """The general dream prompt is built from service-cut plain text and never names a raw
    session path (ADR-0154 §1): no `path=` in the prompt builders, none in a built prompt."""
    for module in ("general_dream.py", "dream_sources.py"):
        tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
        leaks = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "path=" in node.value
        ]
        assert not leaks, f"{module} string constants mention 'path=' at lines {leaks}"

    from datetime import UTC, datetime

    from agentnave.general_dream import build_batch_prompt, finish, prepare

    session = tmp_path / "secret-session-dir" / "s1.jsonl"
    session.parent.mkdir()
    session.write_text(
        json.dumps(
            {
                "type": "user",
                "timestamp": "2026-12-14T02:00:00Z",
                "message": {"role": "user", "content": "记住我用 Mac"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    memory = tmp_path / "memory"
    memory.mkdir()
    (memory / "environment.md").write_text("- 用 Linux\n", encoding="utf-8")
    plan = prepare(
        data_root=tmp_path / "data",
        day="2026-12-14",
        memory_root=memory,
        sources=[
            {
                "id": "claude:s1",
                "path": str(session),
                "provider": "claude",
                "provenance": "user",
                "time": "2026-12-14T10:00:00+08:00",
            }
        ],
        window_start=datetime(2026, 12, 13, tzinfo=UTC),
    )
    try:
        prompt = build_batch_prompt(plan, 0)
        assert "path=" not in prompt
        assert str(session) not in prompt and "secret-session-dir" not in prompt
        assert str(memory) not in prompt
    finally:
        finish(plan)


def _strip_fences_and_inline_code(text: str) -> str:
    lines: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if not in_fence:
            lines.append(line)
    return re.sub(r"(`+)(?:(?!\1).)*?\1", " ", "\n".join(lines))


def test_skills_relative_markdown_links_resolve() -> None:
    """Every relative markdown link inside skills/**/*.md must resolve on disk (ADR-0161)."""
    md_link = re.compile(r"\[[^\]]+\]\(([^)\n]+)\)")
    url_scheme = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
    broken: list[str] = []
    for path in sorted((ROOT / "skills").rglob("*.md")):
        cleaned = _strip_fences_and_inline_code(path.read_text(encoding="utf-8"))
        for match in md_link.finditer(cleaned):
            raw = match.group(1).strip()
            target = raw.split(None, 1)[0].split("#", 1)[0].strip()
            if not target or url_scheme.match(target):
                continue
            if not (path.parent / target).resolve().exists():
                broken.append(f"{path.relative_to(ROOT)} -> {target!r}")
    assert not broken, f"Broken skill markdown links: {broken}"


def test_agentnave_manager_routing_skill_pointers() -> None:
    """agn-manager/SKILL.md routes to its references and gated Skills."""
    manager_path = ROOT / "skills" / "agn-manager" / "SKILL.md"
    text = manager_path.read_text(encoding="utf-8")
    for ref in (
        "references/dispatch.md",
        "references/briefs.md",
        "references/workflows.md",
        "references/studio.md",
        "references/decision.md",
        "references/fixed-seats.md",
        "references/models.md",
        "references/headless.md",
        "references/t3.md",
        "references/collab.md",
        "references/bots.md",
    ):
        assert ref in text, f"agn-manager/SKILL.md missing route to {ref}"
        assert (manager_path.parent / ref).is_file(), f"missing reference file {ref}"
    for gated in ("agn-review", "agn-handoff", "agn-score"):
        assert gated in text, f"agn-manager/SKILL.md missing pointer to {gated}"
    assert "review=true" in text, "agn-manager must clarify meeting review=true != code review"


def test_swarm_shortcut_is_user_invoked_and_routes_to_manager() -> None:
    text = (ROOT / "skills/agn-swarm/SKILL.md").read_text(encoding="utf-8")
    _, metadata, body = text.split("---", 2)
    assert "disable-model-invocation: true" in metadata.splitlines()
    assert "Use ONLY when explicitly selected or named by the user" in metadata
    assert (
        "agn-manager" in body
        and "Applies to the current task only; does NOT change saved settings." in body
    )


def test_swarm_leads_return_the_candidate_before_supervisor_requests_review() -> None:
    from agentnave import core, t3_recommend

    for note in (core.SUB_BOSS_INSTRUCTIONS_ZH, t3_recommend.T3_SUB_BOSS_ZH):
        handback, review = note.split("待确认，未评审")
        assert "负责整组交付" in handback
        assert re.search(r"自查.*交回成果.*有改动.*候选提交号", handback)
        assert re.search(r"结束本轮.*主管确认候选.*要求评审后.*才派", review)
        assert re.search(r"才派.*整改.*复核.*交付评审记录", review)
    for note in (core.SUB_BOSS_INSTRUCTIONS, t3_recommend.T3_SUB_BOSS_SUFFIX):
        handback, review = note.split("pending confirmation, unreviewed")
        assert "Own team delivery" in handback
        assert re.search(r"Check your work.*return results.*for changes.*candidate SHA", handback)
        assert re.search(
            r"end the turn.*only after the supervisor confirms the candidate.*requests review",
            review,
        )
        assert re.search(r"requests review.*Fix issues.*recheck.*deliver the review record", review)


def test_swarm_handback_only_requires_a_commit_for_changes() -> None:
    text = (ROOT / "skills/agn-manager/references/collab.md").read_text(encoding="utf-8")
    handback = next(
        line for line in text.splitlines() if "pending confirmation, unreviewed" in line
    )
    assert handback.index("self-check") < handback.index("For changes") < handback.index("commit")
    assert handback.index("SHA") < handback.index("pending confirmation, unreviewed")


def test_agentnave_meeting_skill_excludes_swarm_bots_and_private_title() -> None:
    """Meetings-only Skill and its references must not leak sub_boss, start_bot, or private-chat rules."""
    meeting_dir = ROOT / "skills" / "agn-meeting"
    text = (meeting_dir / "SKILL.md").read_text(encoding="utf-8")
    for forbidden in (
        "sub_boss",
        "start_bot",
        "omitting `title` in a private chat",
        "私聊可省略",
        "私聊省略",
    ):
        assert forbidden not in text, f"agn-meeting/SKILL.md leaked forbidden term {forbidden!r}"
    assert "review=true" in text and "agn-review" in text
    for ref in sorted((meeting_dir / "references").glob("*.md")):
        ref_text = ref.read_text(encoding="utf-8")
        for forbidden in ("start_agent", "sub_boss", "start_bot"):
            assert forbidden not in ref_text, (
                f"agn-meeting/references/{ref.name} leaked forbidden term {forbidden!r}"
            )


def test_score_tool_description_points_to_score_skill(monkeypatch: pytest.MonkeyPatch) -> None:
    """Published `score` MCP tool description points callers to the independent agn-score Skill."""
    from agentnave.extensions import EXTENSION_TOOLS, EXTENSIONS
    from agentnave.mcp_server import mcp

    monkeypatch.setattr(mcp, "published_extensions", frozenset[str]())
    core = {tool.name for tool in asyncio.run(mcp.list_tools())}
    assert not core.intersection(EXTENSION_TOOLS)
    assert {"start_agent", "run_round", "decide_answers", "handoff"} <= core
    monkeypatch.setattr(mcp, "published_extensions", EXTENSIONS)
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
    # start_bot also needs a configured specialist.
    assert set(tools) == core | (set(EXTENSION_TOOLS) - {"start_bot"})
    desc = tools["score"].description or ""
    assert "agn-score" in desc, f"score tool description missing Skill pointer: {desc!r}"


def test_bundled_and_host_skill_lists_stay_in_sync() -> None:
    """Every Skill in skills/ is bundled in pyproject.toml, verify_install.py, and tray build.rs."""
    disk_skills = {path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md")}
    assert disk_skills, "no skills found under skills/"

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    force_include = cast(
        dict[str, str],
        pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"],
    )
    pyproject_skills: set[str] = set()
    for src, dst in force_include.items():
        if src.startswith("skills/"):
            name = src.removeprefix("skills/")
            assert dst == f"agentnave/skills/{name}", (
                f"pyproject force-include mismatch: {src!r} -> {dst!r}"
            )
            pyproject_skills.add(name)
    assert pyproject_skills == disk_skills, (
        f"pyproject.toml skills {sorted(pyproject_skills)} != disk {sorted(disk_skills)}"
    )

    verify_text = (ROOT / "scripts" / "verify_install.py").read_text(encoding="utf-8")
    verify_skills = set(re.findall(r'skills\s*/\s*"([^"]+)/SKILL\.md"', verify_text))
    assert verify_skills == disk_skills, (
        f"scripts/verify_install.py skills {sorted(verify_skills)} != disk {sorted(disk_skills)}"
    )

    build_rs = _strip_rust_comments(
        (ROOT / "apps" / "tray" / "build.rs").read_text(encoding="utf-8")
    )
    wheel_match = re.search(
        r"fn\s+write_embedded_wheel\b.*?for\s+skill\s+in\s*\[(.*?)\]", build_rs, re.S
    )
    assert wheel_match is not None, "for skill in [...] not found in apps/tray/build.rs"
    wheel_skills = set(re.findall(r'"([^"]+)"', wheel_match.group(1)))
    assert wheel_skills == disk_skills, (
        f"apps/tray/build.rs embedded wheel skills {sorted(wheel_skills)} != disk {sorted(disk_skills)}"
    )

    host_match = re.search(r"for\s*\(\s*constant\s*,\s*name\s*\)\s*in\s*\[(.*?)\]", build_rs, re.S)
    assert host_match is not None, "host skill tuple list not found in apps/tray/build.rs"
    host_pairs = re.findall(r'\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*\)', host_match.group(1))
    host_skills = {name for _, name in host_pairs}
    # Service-internal (`agn-dream`) and headless-only (`agn-setup`) Skills ship in
    # the runtime wheel but are never installed into desktop hosts by the tray App.
    non_host_skills = {"agn-dream", "agn-setup"}
    assert host_skills == disk_skills - non_host_skills, (
        f"apps/tray/build.rs host skills {sorted(host_skills)} != "
        f"expected {sorted(disk_skills - non_host_skills)}"
    )
    skill_rs = _strip_rust_comments((TRAY_SRC / "hosts" / "skill.rs").read_text(encoding="utf-8"))
    for constant, name in host_pairs:
        assert re.search(rf"\b{re.escape(constant)}\b", skill_rs), (
            f"apps/tray/build.rs embeds {constant} ({name}) not referenced in hosts/skill.rs"
        )


def test_tray_never_spawns_bare_git_command() -> None:
    """Tray Rust code must resolve `git` to an absolute path via `isolated::git::git_command()`."""
    bare_git = re.compile(r'\bCommand::new\s*\(\s*"git"\s*\)')
    offenders: list[str] = []
    for path in sorted(TRAY_SRC.rglob("*.rs")):
        text = _strip_rust_comments(path.read_text(encoding="utf-8"))
        if bare_git.search(text):
            offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, (
        f'Use `isolated::git::git_command()` instead of bare `Command::new("git")`: {offenders}'
    )


def test_tray_terminal_initializes_libnotify_before_macos_fork() -> None:
    """`Session::start` must pre-initialize macOS `libsystem_notify` before `portable-pty` forks."""
    session_rs = _strip_rust_comments(
        (TRAY_SRC / "terminal" / "session.rs").read_text(encoding="utf-8")
    )
    assert re.search(r"\bnotify_is_valid_token\b", session_rs), (
        "apps/tray/src/terminal/session.rs must initialize libsystem_notify via notify_is_valid_token"
    )
    start_match = re.search(r"fn\s+start\s*\(.*?\n\s*\}\n", session_rs, re.S)
    assert start_match is not None, "Session::start not found in apps/tray/src/terminal/session.rs"
    start_body = start_match.group(0)
    preinit_pos = start_body.find("ensure_libnotify_initialized()")
    spawn_pos = start_body.find("spawn_command(")
    assert preinit_pos != -1, "Session::start must call ensure_libnotify_initialized() on macOS"
    assert spawn_pos != -1, "Session::start must call spawn_command()"
    assert preinit_pos < spawn_pos, (
        "ensure_libnotify_initialized() must run before spawn_command() forks"
    )
