"""Tests for parent-side cross-process FIFO launch gating of agy ACP cold starts."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fake_cli import fake_cli_launcher, write_fake_cli
from fs_links import link_dir

from agentnave import launch_gate
from agentnave.adapters.antigravity import AntigravityAdapter, mcp_cache_dir
from agentnave.core import InvocationManager
from agentnave.launch_gate import acquire_launch_gate, canonical_gate_key
from agentnave.locks import lock_file
from agentnave.models import InvocationError, InvocationRequest, InvocationStatus

# A fake agy ACP CLI driven by OS locks and marker files so overlap/FIFO/release tests are
# deterministic without relying on sleep timing.
_FAKE_GATED_AGY = r"""
import json, os, pathlib, signal, sys, time

if os.environ.get("FAKE_GATE_IGNORE_SIGTERM") == "1" and hasattr(signal, "SIGTERM"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)

assert sys.argv[1] == "acp", sys.argv

state = pathlib.Path(os.environ["FAKE_GATE_STATE"])
state.mkdir(parents=True, exist_ok=True)
events = state / "events.jsonl"
handshake_dir = state / "in_handshake"
handshake_dir.mkdir(parents=True, exist_ok=True)
tag = os.environ.get("FAKE_GATE_TAG", "") or f"pid-{os.getpid()}"
mode = os.environ.get("FAKE_GATE_MODE", "normal")
sid = os.environ.get("FAKE_GATE_SID", f"agy-{tag}")
alive_lock_path = handshake_dir / f"{tag}-{os.getpid()}.alivelock"
alive_lock = alive_lock_path.open("a+b")
if os.name == "nt":
    import msvcrt
    if os.fstat(alive_lock.fileno()).st_size == 0:
        alive_lock.write(b"0")
        alive_lock.flush()
    alive_lock.seek(0)
    msvcrt.locking(alive_lock.fileno(), msvcrt.LK_NBLCK, 1)
else:
    import fcntl
    fcntl.flock(alive_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

def _is_locked(path):
    try:
        handle = path.open("r+b")
    except OSError:
        return False
    try:
        if os.name == "nt":
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        handle.close()

def log(kind, **extra):
    payload = {"kind": kind, "tag": tag, "pid": os.getpid(), "ts": time.monotonic(), **extra}
    with events.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload) + "\n")

def send(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)

def wait_for(path, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() > deadline:
            raise SystemExit(f"timed out waiting for {path}")
        time.sleep(0.01)

other_active = [
    p.name for p in handshake_dir.glob("*.alivelock") if p != alive_lock_path and _is_locked(p)
]
log("spawn", overlap=other_active)

try:
    for raw in sys.stdin:
        req = json.loads(raw)
        rid = req.get("id")
        method = req.get("method")
        if method == "initialize":
            send(id=rid, result={"protocolVersion": 1, "agentInfo": {"version": "1.6.4"}})
        elif method in ("session/new", "session/resume"):
            (state / f"entered-{tag}").write_text(str(os.getpid()), encoding="utf-8")
            log("open_begin", method=method)
            if mode == "barrier":
                for peer in os.environ["FAKE_GATE_PEERS"].split(","):
                    if peer:
                        wait_for(state / f"entered-{peer}", timeout=6.0)
            elif mode == "hold_open":
                wait_for(state / f"release-{tag}", timeout=10.0)
            elif mode == "fail_slow":
                send(id=rid, error={"code": -32001, "message": "synthetic open failure"})
                # Linger until killed or waited out by supervisor before next launcher starts.
                time.sleep(0.35)
                log("late_write_after_fail")
                break
            elif mode == "hang_after_enter":
                while True:
                    time.sleep(0.05)
            if method == "session/resume":
                sid = req["params"]["sessionId"]
            alive_lock.close()
            log("open_done", method=method, sid=sid)
            send(
                id=rid,
                result={
                    "sessionId": sid,
                    "configOptions": [
                        {
                            "id": "model",
                            "category": "model",
                            "currentValue": "gemini-example",
                            "options": [{"value": "gemini-example"}],
                        }
                    ],
                },
            )
        elif method == "session/prompt":
            (state / f"prompt-{tag}").write_text(str(os.getpid()), encoding="utf-8")
            log("prompt_begin", sid=sid)
            if mode == "prompt_barrier":
                for peer in os.environ["FAKE_GATE_PEERS"].split(","):
                    if peer:
                        wait_for(state / f"prompt-{peer}", timeout=6.0)
            send(
                method="session/update",
                params={
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": f"ok:{tag}"},
                    },
                },
            )
            send(id=rid, result={"stopReason": "end_turn"})
        elif rid is not None:
            send(id=rid, result={})
finally:
    if not alive_lock.closed:
        alive_lock.close()
    log("exit")
"""


def _read_events(state: Path) -> list[dict[str, object]]:
    path = state / "events.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


async def _wait_until(predicate: Callable[[], bool], timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition was not met before timeout")
        await asyncio.sleep(0.015)


def _key_for(env: dict[str, str], *, windows: bool | None = None) -> str:
    return canonical_gate_key(mcp_cache_dir(env, windows=windows), windows=windows)


@pytest.fixture
def gated_agy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    script = write_fake_cli(tmp_path, "agy", _FAKE_GATED_AGY)
    launcher = fake_cli_launcher(script)
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data))
    monkeypatch.delenv("GEMINI_HOME", raising=False)
    monkeypatch.setenv("FAKE_GATE_STATE", str(state))

    def resolve(_self: AntigravityAdapter) -> str:
        return str(launcher)

    monkeypatch.setattr(AntigravityAdapter, "executable_path", resolve)
    return home, data, state


def test_mcp_cache_dir_and_gate_key_semantics(tmp_path: Path) -> None:
    home_a = tmp_path / "home-a"
    home_b = tmp_path / "home-b"
    custom_0 = tmp_path / "custom-gemini-0"
    custom_1 = tmp_path / "custom-gemini-1"
    home_a.mkdir()
    home_b.mkdir()
    custom_0.mkdir()
    custom_1.mkdir()

    env_a = {"HOME": str(home_a), "USERPROFILE": str(home_a)}
    env_b = {"HOME": str(home_b), "USERPROFILE": str(home_b)}
    # Real agy 1.6.4 acp ignores GEMINI_HOME for its MCP cache: same HOME with distinct
    # GEMINI_HOME values shares one cache dir, while distinct HOMEs with the same GEMINI_HOME
    # target independent cache dirs.
    env_a_custom0 = {**env_a, "GEMINI_HOME": str(custom_0)}
    env_a_custom1 = {**env_a, "GEMINI_HOME": str(custom_1)}
    env_b_custom0 = {**env_b, "GEMINI_HOME": str(custom_0)}

    assert mcp_cache_dir(env_a) == home_a.resolve() / ".gemini" / "antigravity-cli" / "mcp"
    assert _key_for(env_a_custom0) == _key_for(env_a)
    assert _key_for(env_a_custom1) == _key_for(env_a)
    assert _key_for(env_b_custom0) == _key_for(env_b)
    assert _key_for(env_a_custom0) != _key_for(env_b_custom0)

    # Linked HOME or linked mcp directory resolves to the same shared cache key.
    linked_home = tmp_path / "home-a-link"
    link_dir(linked_home, home_a)
    env_linked_home = {"HOME": str(linked_home), "USERPROFILE": str(linked_home)}
    assert _key_for(env_linked_home) == _key_for(env_a)

    real_mcp = home_a / ".gemini" / "antigravity-cli" / "mcp"
    real_mcp.mkdir(parents=True)
    b_profile = home_b / ".gemini" / "antigravity-cli"
    b_profile.mkdir(parents=True)
    link_dir(b_profile / "mcp", real_mcp)
    assert _key_for(env_b) == _key_for(env_a)

    # On Windows, USERPROFILE governs (ignoring both divergent HOME and GEMINI_HOME).
    win_default = {"USERPROFILE": str(home_a)}
    win_divergent = {
        "USERPROFILE": str(home_a),
        "HOME": str(tmp_path / "msys-home"),
        "GEMINI_HOME": str(custom_0),
    }
    win_other_profile = {
        "USERPROFILE": str(tmp_path / "win-other"),
        "HOME": str(home_a),
        "GEMINI_HOME": str(custom_0),
    }
    assert mcp_cache_dir(win_divergent, windows=True) == mcp_cache_dir(win_default, windows=True)
    assert _key_for(win_divergent, windows=True) == _key_for(win_default, windows=True)
    assert _key_for(win_other_profile, windows=True) != _key_for(win_default, windows=True)

    # Windows extended drive (`\\?\C:\...`) and extended UNC (`\\?\UNC\server\share\...`)
    # normalize identically to standard drive/UNC paths.
    norm = launch_gate._normalize_gate_path  # pyright: ignore[reportPrivateUsage]
    assert norm(r"\\?\C:\Users\Tim\.gemini\antigravity-cli\mcp", windows=True) == norm(
        r"c:\users\tim\.gemini\antigravity-cli\mcp", windows=True
    )
    assert norm(r"\\?\UNC\Server\Share\Tim\.gemini\antigravity-cli\mcp", windows=True) == norm(
        r"\\server\share\tim\.gemini\antigravity-cli\mcp", windows=True
    )


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS F_GETPATH case-insensitive APFS test")
async def test_macos_case_differing_homes_share_one_bucket(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    _home, _data, state = gated_agy
    upper = tmp_path / "CaseHome"
    upper.mkdir()
    lower = tmp_path / "casehome"
    if not (lower.exists() and os.path.samefile(upper, lower)):
        pytest.skip("test volume is case-sensitive")
    assert _key_for({"HOME": str(upper)}) == _key_for({"HOME": str(lower)})

    manager = InvocationManager()
    try:
        inv1 = manager.start(
            InvocationRequest("antigravity", "upper", tmp_path),
            extra_env={
                "HOME": str(upper),
                "FAKE_GATE_TAG": "upper",
                "FAKE_GATE_MODE": "prompt_barrier",
                "FAKE_GATE_PEERS": "upper,lower",
            },
        )
        inv2 = manager.start(
            InvocationRequest("antigravity", "lower", tmp_path),
            extra_env={
                "HOME": str(lower),
                "FAKE_GATE_TAG": "lower",
                "FAKE_GATE_MODE": "prompt_barrier",
                "FAKE_GATE_PEERS": "upper,lower",
            },
        )
        r1, r2 = await asyncio.gather(manager.wait(inv1, 10), manager.wait(inv2, 10))
        assert r1 is not None and r1.status is InvocationStatus.SUCCEEDED
        assert r2 is not None and r2.status is InvocationStatus.SUCCEEDED
        spawns = [e for e in _read_events(state) if e["kind"] == "spawn"]
        assert len(spawns) == 2
        assert all(e["overlap"] == [] for e in spawns)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_same_dir_serializes_handshake_and_releases_on_init_before_model_turn(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    _home, _data, state = gated_agy
    manager = InvocationManager()
    manager.spawn_interval = (2.0, 2.0)
    try:
        inv1 = manager.start(
            InvocationRequest("antigravity", "go-1", tmp_path),
            extra_env={
                "FAKE_GATE_TAG": "t1",
                "FAKE_GATE_MODE": "prompt_barrier",
                "FAKE_GATE_PEERS": "t1,t2",
            },
        )
        inv2 = manager.start(
            InvocationRequest("antigravity", "go-2", tmp_path),
            extra_env={
                "FAKE_GATE_TAG": "t2",
                "FAKE_GATE_MODE": "prompt_barrier",
                "FAKE_GATE_PEERS": "t1,t2",
            },
        )
        r1, r2 = await asyncio.gather(manager.wait(inv1, 10), manager.wait(inv2, 10))
        assert r1 is not None and r1.status is InvocationStatus.SUCCEEDED
        assert r2 is not None and r2.status is InvocationStatus.SUCCEEDED
        spawns = [e for e in _read_events(state) if e["kind"] == "spawn"]
        assert len(spawns) == 2
        assert all(e["overlap"] == [] for e in spawns)
        assert (state / "prompt-t1").exists() and (state / "prompt-t2").exists()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_different_cwds_sharing_same_home_serialize(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    _home, _data, state = gated_agy
    cwd_a = tmp_path / "repo-a"
    cwd_b = tmp_path / "repo-b"
    cwd_a.mkdir()
    cwd_b.mkdir()
    manager = InvocationManager()
    manager.spawn_interval = (2.0, 2.0)
    try:
        inv_a = manager.start(
            InvocationRequest("antigravity", "repo-a", cwd_a),
            extra_env={
                "FAKE_GATE_TAG": "cwda",
                "FAKE_GATE_MODE": "prompt_barrier",
                "FAKE_GATE_PEERS": "cwda,cwdb",
            },
        )
        inv_b = manager.start(
            InvocationRequest("antigravity", "repo-b", cwd_b),
            extra_env={
                "FAKE_GATE_TAG": "cwdb",
                "FAKE_GATE_MODE": "prompt_barrier",
                "FAKE_GATE_PEERS": "cwda,cwdb",
            },
        )
        ra, rb = await asyncio.gather(manager.wait(inv_a, 10), manager.wait(inv_b, 10))
        assert ra is not None and ra.status is InvocationStatus.SUCCEEDED
        assert rb is not None and rb.status is InvocationStatus.SUCCEEDED
        spawns = [e for e in _read_events(state) if e["kind"] == "spawn"]
        assert len(spawns) == 2
        assert all(e["overlap"] == [] for e in spawns)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_same_dir_enforces_fifo_order(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    home, data, state = gated_agy
    bucket = data / "launch-gates" / _key_for({"HOME": str(home), "USERPROFILE": str(home)})
    manager = InvocationManager()
    try:
        inv1 = manager.start(
            InvocationRequest("antigravity", "first", tmp_path),
            extra_env={"FAKE_GATE_TAG": "1", "FAKE_GATE_MODE": "hold_open"},
        )
        await _wait_until(lambda: (state / "entered-1").exists())

        queued: list[str] = []
        for idx, tag in enumerate(("2", "3", "4"), start=1):
            inv = manager.start(
                InvocationRequest("antigravity", f"item-{tag}", tmp_path),
                extra_env={"FAKE_GATE_TAG": tag, "FAKE_GATE_MODE": "normal"},
            )
            queued.append(inv)
            await _wait_until(lambda expected=idx: len(list(bucket.glob("*.ticket"))) >= expected)

        (state / "release-1").write_text("go", encoding="utf-8")
        results = await asyncio.gather(*(manager.wait(i, 12) for i in (inv1, *queued)))
        assert all(r is not None and r.status is InvocationStatus.SUCCEEDED for r in results)

        events = _read_events(state)
        assert all(e["overlap"] == [] for e in events if e["kind"] == "spawn")
        order = [e["tag"] for e in events if e["kind"] == "open_begin"]
        assert order == ["1", "2", "3", "4"]
        assert list(bucket.glob("*.ticket")) == []
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_same_home_with_distinct_gemini_homes_still_serializes(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    """Real agy 1.6.4 acp ignores GEMINI_HOME for its MCP cache, so same HOME must serialize."""
    _home, _data, state = gated_agy
    manager = InvocationManager()
    manager.spawn_interval = (3.0, 3.0)
    try:
        invs: list[str] = []
        for idx in range(4):
            custom = tmp_path / f"custom-gemini-{idx}"
            custom.mkdir()
            invs.append(
                manager.start(
                    InvocationRequest("antigravity", f"task-{idx}", tmp_path),
                    extra_env={
                        "GEMINI_HOME": str(custom),
                        "FAKE_GATE_TAG": f"gh{idx}",
                        "FAKE_GATE_MODE": "prompt_barrier",
                        "FAKE_GATE_PEERS": "gh0,gh1,gh2,gh3",
                    },
                )
            )
        results = await asyncio.gather(*(manager.wait(i, 12) for i in invs))
        assert all(r is not None and r.status is InvocationStatus.SUCCEEDED for r in results)
        spawns = [e for e in _read_events(state) if e["kind"] == "spawn"]
        assert len(spawns) == 4
        assert all(e["overlap"] == [] for e in spawns)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_independent_homes_with_same_gemini_home_launch_in_parallel(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    """Distinct HOME/USERPROFILE dirs target independent MCP caches even with a shared GEMINI_HOME."""
    _home, _data, _state = gated_agy
    home_a = tmp_path / "home-parallel-a"
    home_b = tmp_path / "home-parallel-b"
    shared_gemini = tmp_path / "shared-gemini"
    home_a.mkdir()
    home_b.mkdir()
    shared_gemini.mkdir()
    manager = InvocationManager()
    manager.spawn_interval = (3.0, 3.0)
    try:
        inv_a = manager.start(
            InvocationRequest("antigravity", "a", tmp_path),
            extra_env={
                "HOME": str(home_a),
                "USERPROFILE": str(home_a),
                "GEMINI_HOME": str(shared_gemini),
                "FAKE_GATE_TAG": "a",
                "FAKE_GATE_MODE": "barrier",
                "FAKE_GATE_PEERS": "a,b",
            },
        )
        inv_b = manager.start(
            InvocationRequest("antigravity", "b", tmp_path),
            extra_env={
                "HOME": str(home_b),
                "USERPROFILE": str(home_b),
                "GEMINI_HOME": str(shared_gemini),
                "FAKE_GATE_TAG": "b",
                "FAKE_GATE_MODE": "barrier",
                "FAKE_GATE_PEERS": "a,b",
            },
        )
        r_a, r_b = await asyncio.gather(manager.wait(inv_a, 8), manager.wait(inv_b, 8))
        assert r_a is not None and r_a.status is InvocationStatus.SUCCEEDED
        assert r_b is not None and r_b.status is InvocationStatus.SUCCEEDED
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="agy clean-account HOME is POSIX-only")
async def test_default_and_clean_account_launch_in_parallel(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    _home, data, _state = gated_agy
    clean = tmp_path / "clean-home"
    clean.mkdir()
    (data / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "clean-agy",
                        "provider": "antigravity",
                        "label": "Clean",
                        "dir": str(clean),
                        "managed": True,
                        "kind": "clean",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    manager = InvocationManager()
    manager.spawn_interval = (3.0, 3.0)
    try:
        inv_default = manager.start(
            InvocationRequest("antigravity", "default", tmp_path),
            extra_env={
                "FAKE_GATE_TAG": "def",
                "FAKE_GATE_MODE": "barrier",
                "FAKE_GATE_PEERS": "def,clean",
            },
        )
        inv_clean = manager.start(
            InvocationRequest("antigravity", "clean", tmp_path, account="clean-agy"),
            extra_env={
                "FAKE_GATE_TAG": "clean",
                "FAKE_GATE_MODE": "barrier",
                "FAKE_GATE_PEERS": "def,clean",
            },
        )
        r_def, r_clean = await asyncio.gather(
            manager.wait(inv_default, 8), manager.wait(inv_clean, 8)
        )
        assert r_def is not None and r_def.status is InvocationStatus.SUCCEEDED
        assert r_clean is not None and r_clean.status is InvocationStatus.SUCCEEDED
        assert not (clean / ".agentnave").exists()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_warm_reuse_bypasses_gate_while_cold_resume_gates(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    home, data, state = gated_agy
    bucket = data / "launch-gates" / _key_for({"HOME": str(home), "USERPROFILE": str(home)})
    manager = InvocationManager()
    opts: dict[str, str | bool] = {"dangerously_skip_permissions": True}
    try:
        warm_env = {"FAKE_GATE_TAG": "warm1", "FAKE_GATE_SID": "agy-warm"}
        inv1 = manager.start(
            InvocationRequest("antigravity", "turn-1", tmp_path, provider_options=opts),
            extra_env=warm_env,
        )
        r1 = await manager.wait(inv1, 8)
        assert r1 is not None and r1.status is InvocationStatus.SUCCEEDED
        assert r1.session_id == "agy-warm"

        # Hold active.lock externally: warm reuse must succeed immediately without re-queuing.
        bucket.mkdir(mode=0o700, parents=True, exist_ok=True)
        with lock_file(bucket / "active.lock", "busy"):
            inv2 = manager.start(
                InvocationRequest(
                    "antigravity",
                    "turn-2",
                    tmp_path,
                    session_id="agy-warm",
                    provider_options=opts,
                ),
                extra_env=warm_env,
            )
            r2 = await manager.wait(inv2, 5)
            assert r2 is not None and r2.status is InvocationStatus.SUCCEEDED
            warm_spawns = [
                e for e in _read_events(state) if e["tag"] == "warm1" and e["kind"] == "spawn"
            ]
            assert len(warm_spawns) == 1

            # A cold resume (keep_warm=False on a different session) MUST wait on active.lock.
            inv3 = manager.start(
                InvocationRequest(
                    "antigravity",
                    "cold-resume",
                    tmp_path,
                    session_id="agy-cold-resume",
                ),
                extra_env={"FAKE_GATE_TAG": "coldres"},
                keep_warm=False,
            )
            await _wait_until(lambda: len(list(bucket.glob("*.ticket"))) == 1)
            assert not (state / "entered-coldres").exists()

        r3 = await manager.wait(inv3, 8)
        assert r3 is not None and r3.status is InvocationStatus.SUCCEEDED
        assert r3.session_id == "agy-cold-resume"
        resume_events = [
            e for e in _read_events(state) if e["tag"] == "coldres" and e["kind"] == "open_done"
        ]
        assert resume_events and resume_events[0]["method"] == "session/resume"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("keep_alive", [False, True])
async def test_failure_before_init_reaps_tree_before_releasing_gate(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path, keep_alive: bool
) -> None:
    _home, _data, state = gated_agy
    manager = InvocationManager()
    opts: dict[str, str | bool] = {"dangerously_skip_permissions": True} if keep_alive else {}
    try:
        fail_inv = manager.start(
            InvocationRequest("antigravity", "fail", tmp_path, provider_options=opts),
            extra_env={"FAKE_GATE_TAG": "fail1", "FAKE_GATE_MODE": "fail_slow"},
        )
        await _wait_until(lambda: (state / "entered-fail1").exists())
        next_inv = manager.start(
            InvocationRequest("antigravity", "after-fail", tmp_path, provider_options=opts),
            extra_env={"FAKE_GATE_TAG": "afterfail", "FAKE_GATE_MODE": "normal"},
        )
        r_fail, r_next = await asyncio.gather(
            manager.wait(fail_inv, 10), manager.wait(next_inv, 10)
        )
        assert r_fail is not None and r_fail.status is InvocationStatus.FAILED
        assert r_next is not None and r_next.status is InvocationStatus.SUCCEEDED
        events = _read_events(state)
        assert all(e["overlap"] == [] for e in events if e["kind"] == "spawn")
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_cancel_queued_waiter_sets_never_started_and_unblocks_tail(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    home, data, state = gated_agy
    bucket = data / "launch-gates" / _key_for({"HOME": str(home), "USERPROFILE": str(home)})
    manager = InvocationManager()
    try:
        hold_inv = manager.start(
            InvocationRequest("antigravity", "hold", tmp_path),
            extra_env={"FAKE_GATE_TAG": "hold2", "FAKE_GATE_MODE": "hold_open"},
        )
        await _wait_until(lambda: (state / "entered-hold2").exists())
        drop_inv = manager.start(
            InvocationRequest("antigravity", "drop", tmp_path),
            extra_env={"FAKE_GATE_TAG": "drop2", "FAKE_GATE_MODE": "normal"},
        )
        await _wait_until(lambda: len(list(bucket.glob("*.ticket"))) == 1)
        tail_inv = manager.start(
            InvocationRequest("antigravity", "tail", tmp_path),
            extra_env={"FAKE_GATE_TAG": "tail2", "FAKE_GATE_MODE": "normal"},
        )
        await _wait_until(lambda: len(list(bucket.glob("*.ticket"))) == 2)

        cancelled = await manager.cancel(drop_inv)
        assert cancelled.status is InvocationStatus.CANCELLED
        assert cancelled.never_started is True

        (state / "release-hold2").write_text("go", encoding="utf-8")
        r_hold, r_tail = await asyncio.gather(manager.wait(hold_inv, 8), manager.wait(tail_inv, 8))
        assert r_hold is not None and r_hold.status is InvocationStatus.SUCCEEDED
        assert r_tail is not None and r_tail.status is InvocationStatus.SUCCEEDED
        assert not any(e["tag"] == "drop2" for e in _read_events(state))
        assert list(bucket.glob("*.ticket")) == []
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_cancel_while_holding_gate_reaps_stubborn_child_before_next_starts(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    home, data, state = gated_agy
    bucket = data / "launch-gates" / _key_for({"HOME": str(home), "USERPROFILE": str(home)})
    manager = InvocationManager()
    try:
        first = manager.start(
            InvocationRequest("antigravity", "hang", tmp_path),
            extra_env={
                "FAKE_GATE_TAG": "hang1",
                "FAKE_GATE_MODE": "hang_after_enter",
                "FAKE_GATE_IGNORE_SIGTERM": "1",
            },
        )
        await _wait_until(lambda: (state / "entered-hang1").exists())
        hung_pid = int((state / "entered-hang1").read_text(encoding="utf-8").strip())
        second = manager.start(
            InvocationRequest("antigravity", "after-cancel", tmp_path),
            extra_env={"FAKE_GATE_TAG": "aftercancel", "FAKE_GATE_MODE": "normal"},
        )
        await _wait_until(lambda: len(list(bucket.glob("*.ticket"))) == 1)

        r_cancel = await manager.cancel(first)
        assert r_cancel.status is InvocationStatus.CANCELLED
        r_second = await manager.wait(second, 10)
        assert r_second is not None and r_second.status is InvocationStatus.SUCCEEDED
        if os.name != "nt":
            with pytest.raises(ProcessLookupError):
                os.kill(hung_pid, 0)
        after_spawns = [
            e for e in _read_events(state) if e["tag"] == "aftercancel" and e["kind"] == "spawn"
        ]
        assert len(after_spawns) == 1 and after_spawns[0]["overlap"] == []
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="POSIX non-exec shell wrapper regression")
async def test_non_exec_wrapper_reaped_by_supervisor_before_releasing_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inner = write_fake_cli(tmp_path, "inner_agy", _FAKE_GATED_AGY)
    wrapper = tmp_path / "agy-wrapper"
    # Deliberately omit `exec` so the wrapper is a separate parent of the real agy child.
    wrapper.write_text(f'#!/bin/sh\n"{inner}" "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data))
    monkeypatch.delenv("GEMINI_HOME", raising=False)
    monkeypatch.setenv("FAKE_GATE_STATE", str(state))

    def resolve(_self: AntigravityAdapter) -> str:
        return str(wrapper)

    monkeypatch.setattr(AntigravityAdapter, "executable_path", resolve)
    bucket = data / "launch-gates" / _key_for({"HOME": str(home)})
    manager = InvocationManager()
    try:
        inv1 = manager.start(
            InvocationRequest("antigravity", "wrapped-hang", tmp_path),
            extra_env={
                "FAKE_GATE_TAG": "wrap1",
                "FAKE_GATE_MODE": "hang_after_enter",
                "FAKE_GATE_IGNORE_SIGTERM": "1",
            },
        )
        await _wait_until(lambda: (state / "entered-wrap1").exists())
        inner_pid = int((state / "entered-wrap1").read_text(encoding="utf-8").strip())
        inv2 = manager.start(
            InvocationRequest("antigravity", "wrapped-next", tmp_path),
            extra_env={"FAKE_GATE_TAG": "wrap2", "FAKE_GATE_MODE": "normal"},
        )
        await _wait_until(lambda: len(list(bucket.glob("*.ticket"))) == 1)

        r1 = await manager.cancel(inv1)
        assert r1.status is InvocationStatus.CANCELLED
        r2 = await manager.wait(inv2, 10)
        assert r2 is not None and r2.status is InvocationStatus.SUCCEEDED
        with pytest.raises(ProcessLookupError):
            os.kill(inner_pid, 0)
        wrap2_spawns = [
            e for e in _read_events(state) if e["tag"] == "wrap2" and e["kind"] == "spawn"
        ]
        assert len(wrap2_spawns) == 1
        assert wrap2_spawns[0]["overlap"] == []
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_launch_gate_zero_iterdir_while_waiting_stale_cleanup_and_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_root = tmp_path / "launch-gates"
    target = tmp_path / "home" / ".gemini" / "antigravity-cli" / "mcp"
    bucket = lock_root / canonical_gate_key(target)
    bucket.mkdir(mode=0o700, parents=True, exist_ok=True)

    # Stale unlocked ticket left behind by a crashed process must be swept automatically.
    stale = bucket / "00000000000000000001-deadbeef0000.ticket"
    stale.write_bytes(b"0")
    lease = await acquire_launch_gate(lock_root, target, poll_interval=0.01)
    assert lease is not None and not stale.exists()
    lease.release()

    # Cooperative cancel while waiting removes ticket cleanly and returns None.
    cancel = asyncio.Event()
    with lock_file(bucket / "active.lock", "held"):
        task = asyncio.create_task(
            acquire_launch_gate(lock_root, target, cancel, poll_interval=0.01)
        )
        await _wait_until(lambda: len(list(bucket.glob("*.ticket"))) == 1)
        cancel.set()
        assert await asyncio.wait_for(task, 1.0) is None
        assert list(bucket.glob("*.ticket")) == []

        # Task CancelledError also cleans up its ticket cleanly.
        task2 = asyncio.create_task(acquire_launch_gate(lock_root, target, poll_interval=0.01))
        await _wait_until(lambda: len(list(bucket.glob("*.ticket"))) == 1)
        task2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task2
        assert list(bucket.glob("*.ticket")) == []

    # Waiting in queue performs zero bucket directory scans after _enqueue().
    iterdir_calls = 0
    real_iterdir = Path.iterdir

    def counted_iterdir(self: Path) -> Iterator[Path]:
        nonlocal iterdir_calls
        if self == bucket:
            iterdir_calls += 1
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", counted_iterdir)
    held = lock_file(bucket / "active.lock", "held")

    async def release_later() -> None:
        await asyncio.sleep(0.06)
        held.close()

    releaser = asyncio.create_task(release_later())
    try:
        acquired = await acquire_launch_gate(lock_root, target, poll_interval=0.01)
        assert acquired is not None
        acquired.release()
    finally:
        await releaser
        if not held.closed:
            held.close()
    assert iterdir_calls == 1


def test_multi_process_supervisors_serialize_shared_dir(tmp_path: Path) -> None:
    script = write_fake_cli(tmp_path, "agy", _FAKE_GATED_AGY)
    launcher = fake_cli_launcher(script)
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    state = tmp_path / "state"
    state.mkdir()

    driver = (
        "import asyncio, os, sys\n"
        "from pathlib import Path\n"
        "from agentnave.adapters.antigravity import AntigravityAdapter\n"
        "from agentnave.core import InvocationManager\n"
        "from agentnave.models import InvocationError, InvocationRequest, InvocationStatus\n"
        "AntigravityAdapter.executable_path = lambda _self: os.environ['FAKE_AGY_BIN']\n"
        "async def run():\n"
        "    m = InvocationManager()\n"
        "    m.health_root = Path(os.environ['AGENTNAVE_DATA_DIR'])\n"
        "    try:\n"
        "        inv = m.start(InvocationRequest('antigravity', 'go', Path(sys.argv[1])))\n"
        "        res = await m.wait(inv, 12)\n"
        "        assert res is not None and res.status is InvocationStatus.SUCCEEDED, res\n"
        "    finally:\n"
        "        await m.shutdown()\n"
        "asyncio.run(run())\n"
    )
    base_env = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "AGENTNAVE_DATA_DIR": str(data),
        "AGENTNAVE_HOST": "",
        "FAKE_AGY_BIN": str(launcher),
        "FAKE_GATE_STATE": str(state),
        "FAKE_GATE_MODE": "prompt_barrier",
        "FAKE_GATE_PEERS": "boss1,boss2",
    }
    base_env.pop("GEMINI_HOME", None)
    p1 = subprocess.Popen(
        [sys.executable, "-c", driver, str(tmp_path)],
        env={**base_env, "FAKE_GATE_TAG": "boss1"},
    )
    p2 = subprocess.Popen(
        [sys.executable, "-c", driver, str(tmp_path)],
        env={**base_env, "FAKE_GATE_TAG": "boss2"},
    )
    assert p1.wait(timeout=20) == 0
    assert p2.wait(timeout=20) == 0
    events = _read_events(state)
    spawns = [e for e in events if e["kind"] == "spawn"]
    assert len(spawns) == 2
    assert all(e["overlap"] == [] for e in spawns)
    assert (state / "prompt-boss1").exists() and (state / "prompt-boss2").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("keep_alive", [False, True])
async def test_repeated_task_cancel_during_handshake_still_reaps_before_unlock(
    gated_agy: tuple[Path, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    keep_alive: bool,
) -> None:
    from agentnave.warm_pool import KeptProcess

    home, data, state = gated_agy
    bucket = data / "launch-gates" / _key_for({"HOME": str(home), "USERPROFILE": str(home)})
    manager = InvocationManager()
    opts: dict[str, bool] = {"dangerously_skip_permissions": True} if keep_alive else {}
    kept_end_calls = 0
    orig_kept_end = KeptProcess.end

    async def spy_kept_end(self: KeptProcess) -> None:
        nonlocal kept_end_calls
        kept_end_calls += 1
        await orig_kept_end(self)

    monkeypatch.setattr(KeptProcess, "end", spy_kept_end)
    try:
        inv1 = manager.start(
            InvocationRequest("antigravity", "cancel-storm", tmp_path, provider_options=opts),
            keep_warm=keep_alive,
            extra_env={
                "FAKE_GATE_TAG": "storm1",
                "FAKE_GATE_MODE": "hang_after_enter",
                "FAKE_GATE_IGNORE_SIGTERM": "1",
            },
        )
        await _wait_until(lambda: (state / "entered-storm1").exists())
        hung_pid = int((state / "entered-storm1").read_text(encoding="utf-8").strip())
        inv2 = manager.start(
            InvocationRequest("antigravity", "after-storm", tmp_path, provider_options=opts),
            keep_warm=keep_alive,
            extra_env={"FAKE_GATE_TAG": "storm2", "FAKE_GATE_MODE": "normal"},
        )
        await _wait_until(lambda: len(list(bucket.glob("*.ticket"))) == 1)

        task1 = manager._records[inv1].task  # pyright: ignore[reportPrivateUsage]
        assert task1 is not None
        # Repeatedly cancel the asyncio task while supervisor cleanup is in flight.
        task1.cancel()
        await asyncio.sleep(0.05)
        task1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task1, 10)
        assert (kept_end_calls > 0) is keep_alive

        r2 = await manager.wait(inv2, 10)
        assert r2 is not None and r2.status is InvocationStatus.SUCCEEDED
        if os.name != "nt":
            with pytest.raises(ProcessLookupError):
                os.kill(hung_pid, 0)
        spawns = [e for e in _read_events(state) if e["tag"] == "storm2" and e["kind"] == "spawn"]
        assert len(spawns) == 1 and spawns[0]["overlap"] == []
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="POSIX supervisor_error process-group sweep")
async def test_supervisor_death_before_init_still_sweeps_group_before_unlock(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    assert sys.platform != "win32"
    import signal as _signal

    home, data, state = gated_agy
    bucket = data / "launch-gates" / _key_for({"HOME": str(home), "USERPROFILE": str(home)})
    manager = InvocationManager()
    try:
        inv1 = manager.start(
            InvocationRequest("antigravity", "sup-death", tmp_path),
            extra_env={
                "FAKE_GATE_TAG": "sup1",
                "FAKE_GATE_MODE": "hang_after_enter",
                "FAKE_GATE_IGNORE_SIGTERM": "1",
            },
        )
        await _wait_until(lambda: (state / "entered-sup1").exists())
        inner_pid = int((state / "entered-sup1").read_text(encoding="utf-8").strip())
        inv2 = manager.start(
            InvocationRequest("antigravity", "after-sup", tmp_path),
            extra_env={"FAKE_GATE_TAG": "sup2", "FAKE_GATE_MODE": "normal"},
        )
        await _wait_until(lambda: len(list(bucket.glob("*.ticket"))) == 1)

        sup_proc = manager._records[inv1].process  # pyright: ignore[reportPrivateUsage]
        assert sup_proc is not None
        os.kill(sup_proc.pid, _signal.SIGKILL)

        r1, r2 = await asyncio.gather(manager.wait(inv1, 10), manager.wait(inv2, 10))
        assert r1 is not None and r1.status is InvocationStatus.FAILED
        assert r1.error is not None and r1.error.code == "supervision_lost"
        assert r2 is not None and r2.status is InvocationStatus.SUCCEEDED
        with pytest.raises(ProcessLookupError):
            os.kill(inner_pid, 0)
        spawns = [e for e in _read_events(state) if e["tag"] == "sup2" and e["kind"] == "spawn"]
        assert len(spawns) == 1 and spawns[0]["overlap"] == []
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="POSIX supervisor_error process-group sweep")
@pytest.mark.parametrize("keep_alive", [False, True])
async def test_supervisor_death_with_cancel_during_sweep_reaps_before_unlock(
    gated_agy: tuple[Path, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    keep_alive: bool,
) -> None:
    assert sys.platform != "win32"
    import signal as _signal

    from agentnave.warm_pool import KeptProcess

    home, data, state = gated_agy
    bucket = data / "launch-gates" / _key_for({"HOME": str(home), "USERPROFILE": str(home)})
    manager = InvocationManager()
    opts: dict[str, bool] = {"dangerously_skip_permissions": True} if keep_alive else {}
    kept_end_calls = 0
    orig_kept_end = KeptProcess.end

    async def spy_kept_end(self: KeptProcess) -> None:
        nonlocal kept_end_calls
        kept_end_calls += 1
        await orig_kept_end(self)

    monkeypatch.setattr(KeptProcess, "end", spy_kept_end)
    try:
        inv1 = manager.start(
            InvocationRequest("antigravity", "sup-cancel", tmp_path, provider_options=opts),
            keep_warm=keep_alive,
            extra_env={
                "FAKE_GATE_TAG": "supc1",
                "FAKE_GATE_MODE": "hang_after_enter",
                "FAKE_GATE_IGNORE_SIGTERM": "1",
            },
        )
        await _wait_until(lambda: (state / "entered-supc1").exists())
        inner_pid = int((state / "entered-supc1").read_text(encoding="utf-8").strip())
        inv2 = manager.start(
            InvocationRequest("antigravity", "after-sup-cancel", tmp_path, provider_options=opts),
            keep_warm=keep_alive,
            extra_env={"FAKE_GATE_TAG": "supc2", "FAKE_GATE_MODE": "normal"},
        )
        await _wait_until(lambda: len(list(bucket.glob("*.ticket"))) == 1)

        record1 = manager._records[inv1]  # pyright: ignore[reportPrivateUsage]
        sup_proc = record1.process
        task1 = record1.task
        assert sup_proc is not None and task1 is not None
        sup_pid = sup_proc.pid

        orig_killpg = os.killpg
        cancelled_mid_sweep = False

        def cancel_on_first_term(pgid: int, sig: int) -> None:
            nonlocal cancelled_mid_sweep
            orig_killpg(pgid, sig)
            if pgid == sup_pid and sig == _signal.SIGTERM and not cancelled_mid_sweep:
                cancelled_mid_sweep = True
                task1.cancel()

        monkeypatch.setattr(os, "killpg", cancel_on_first_term)
        os.kill(sup_pid, _signal.SIGKILL)

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task1, 10)
        assert cancelled_mid_sweep
        assert (kept_end_calls > 0) is keep_alive

        r2 = await manager.wait(inv2, 10)
        assert r2 is not None and r2.status is InvocationStatus.SUCCEEDED
        with pytest.raises(ProcessLookupError):
            os.kill(inner_pid, 0)
        spawns = [e for e in _read_events(state) if e["tag"] == "supc2" and e["kind"] == "spawn"]
        assert len(spawns) == 1 and spawns[0]["overlap"] == []
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="POSIX macOS zombie killpg PermissionError")
async def test_supervisor_lost_permission_error_on_second_sweep_keeps_supervision_lost(
    gated_agy: tuple[Path, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert sys.platform != "win32"
    import signal as _signal

    home, data, state = gated_agy
    bucket = data / "launch-gates" / _key_for({"HOME": str(home), "USERPROFILE": str(home)})
    manager = InvocationManager()
    try:
        inv1 = manager.start(
            InvocationRequest("antigravity", "sup-eperm", tmp_path),
            keep_warm=False,
            extra_env={
                "FAKE_GATE_TAG": "eperm1",
                "FAKE_GATE_MODE": "hang_after_enter",
                "FAKE_GATE_IGNORE_SIGTERM": "1",
            },
        )
        await _wait_until(lambda: (state / "entered-eperm1").exists())
        inv2 = manager.start(
            InvocationRequest("antigravity", "after-eperm", tmp_path),
            keep_warm=False,
            extra_env={"FAKE_GATE_TAG": "eperm2", "FAKE_GATE_MODE": "normal"},
        )
        await _wait_until(lambda: len(list(bucket.glob("*.ticket"))) == 1)

        sup_proc = manager._records[inv1].process  # pyright: ignore[reportPrivateUsage]
        assert sup_proc is not None
        sup_pid = sup_proc.pid

        orig_killpg = os.killpg
        sigkill_sent = False
        injected_eperm = False

        def inject_eperm_after_kill(pgid: int, sig: int) -> None:
            nonlocal sigkill_sent, injected_eperm
            if pgid == sup_pid and sigkill_sent and sig == _signal.SIGTERM:
                injected_eperm = True
                raise PermissionError("Operation not permitted")
            orig_killpg(pgid, sig)
            if pgid == sup_pid and sig == _signal.SIGKILL:
                sigkill_sent = True

        monkeypatch.setattr(os, "killpg", inject_eperm_after_kill)
        os.kill(sup_pid, _signal.SIGKILL)

        r1, r2 = await asyncio.gather(manager.wait(inv1, 10), manager.wait(inv2, 10))
        assert injected_eperm
        assert r1 is not None and r1.status is InvocationStatus.FAILED
        assert r1.error is not None and r1.error.code == "supervision_lost"
        assert r2 is not None and r2.status is InvocationStatus.SUCCEEDED
        spawns = [e for e in _read_events(state) if e["tag"] == "eperm2" and e["kind"] == "spawn"]
        assert len(spawns) == 1 and spawns[0]["overlap"] == []
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="POSIX file symlink creation without developer mode")
async def test_symlinked_lock_files_are_rejected_without_creating_external_target(
    tmp_path: Path,
) -> None:
    lock_root = tmp_path / "preview-gates"
    outside = tmp_path / "prod-root" / "outside.lock"
    outside.parent.mkdir(parents=True)
    target = tmp_path / "home" / ".gemini" / "antigravity-cli" / "mcp"
    bucket = lock_root / canonical_gate_key(target)
    bucket.mkdir(mode=0o700, parents=True)

    for name in ("queue.lock", "active.lock"):
        link = bucket / name
        link.symlink_to(outside)
        with pytest.raises(ValueError, match="Unsafe launch lock file"):
            await acquire_launch_gate(lock_root, target, poll_interval=0.01)
        assert not outside.exists()
        link.unlink()


@pytest.mark.asyncio
async def test_queued_waiter_emits_progress_stalled_when_holder_hangs(
    gated_agy: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    home, data, state = gated_agy
    bucket = data / "launch-gates" / _key_for({"HOME": str(home), "USERPROFILE": str(home)})
    manager = InvocationManager()
    manager.progress_stall_seconds = 0.25
    try:
        inv1 = manager.start(
            InvocationRequest("antigravity", "hold", tmp_path),
            extra_env={"FAKE_GATE_TAG": "stall1", "FAKE_GATE_MODE": "hold_open"},
        )
        await _wait_until(lambda: (state / "entered-stall1").exists())
        inv2 = manager.start(
            InvocationRequest("antigravity", "queued", tmp_path),
            extra_env={"FAKE_GATE_TAG": "stall2", "FAKE_GATE_MODE": "normal"},
        )
        await _wait_until(lambda: len(list(bucket.glob("*.ticket"))) == 1)

        doing, _ = manager.progress(inv2)
        assert doing == "waiting for shared launch gate"
        update = await manager.wait_for_update(inv2, 3.0)
        assert isinstance(update, InvocationError)
        assert update.code == "progress_stalled"
        assert "waiting for shared launch gate" in update.message

        (state / "release-stall1").write_text("go", encoding="utf-8")
        r1, r2 = await asyncio.gather(manager.wait(inv1, 8), manager.wait(inv2, 8))
        assert r1 is not None and r1.status is InvocationStatus.SUCCEEDED
        assert r2 is not None and r2.status is InvocationStatus.SUCCEEDED
    finally:
        await manager.shutdown()
