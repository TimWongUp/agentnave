"""Phase 4 (ADR-0153): bots.json v3 root, root-switch guards and project-scoped experience."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Literal

import pytest

from agentnave.bot_memory import (
    ASSETS_LOCK_KEY,
    BotMemoryScope,
    bot_memory_lock,
    list_log_facts,
    recall_memories,
)
from agentnave.bot_projects import (
    apply_project_observations,
    list_projects,
    promote_method,
    read_methods,
    read_project_observations,
    resolve_project,
    retract_method,
)
from agentnave.bot_roots import (
    BOTS_MIGRATION_FILENAME,
    BotAssetsBlocked,
    check_bot_continuation,
    check_bot_start,
)
from agentnave.bots import (
    BOTS_SCHEMA_VERSION,
    BotConfig,
    build_bot_context,
    memory_root,
    read_bots,
)
from agentnave.conversations_store import settle_bot_memory
from agentnave.mcp_bots import _bot_project_scope  # pyright: ignore[reportPrivateUsage]
from agentnave.store import BotProjectRecord, TaskRecord
from agentnave.transport.sections import MemoryProposal

WRITE = "记忆：用 uv 管理环境\n记忆：发布前先跑 review_checks\n\n正文"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=T", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "commit", "-q", "--allow-empty", "-m", "init")
    return path


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data))
    monkeypatch.delenv("AGENTNAVE_PREVIEW", raising=False)
    root = tmp_path / "bots-root"
    (root / "video").mkdir(parents=True)
    (root / "video" / "PERSONA.md").write_text("VIDEO_PERSONA", encoding="utf-8")
    (root / "video" / "PROFILE.md").write_text("- 旧档案：项目甲的私有素材路径\n", "utf-8")
    (root / "video" / "logs").mkdir()
    (root / "video" / "logs" / "2026-01.md").write_text(
        "- [2026-01-02] [f-0000aaaa] 旧日志：项目甲未发布内容\n", encoding="utf-8"
    )
    return {"home": home, "data": data, "root": root, "tmp": tmp_path}


def _write_bots(data: Path, document: dict[str, object]) -> None:
    (data / "bots.json").write_text(json.dumps(document), encoding="utf-8")


def _v3(data: Path, root: Path) -> BotConfig:
    _write_bots(
        data,
        {
            "version": 3,
            "root": str(root),
            "bots": [{"id": "video", "name": "视频制作师", "description": "做宣传片"}],
        },
    )
    document = read_bots(data)
    assert document is not None
    return document.bots[0]


def _record(project_dir: Path) -> BotProjectRecord:
    scope = resolve_project(project_dir)
    assert scope is not None
    return BotProjectRecord(key=scope.key, identity=scope.identity, root=scope.root)


def test_v3_root_is_the_single_home_source_and_reported_version(env: dict[str, Path]) -> None:
    assert BOTS_SCHEMA_VERSION == 3
    bot = _v3(env["data"], env["root"])
    assert bot.scoped_memory and bot.local_dir() == env["root"] / "video"
    # Re-reading from disk (a restarted service) resolves the same home.
    again = read_bots(env["data"])
    assert again is not None and again.bots[0].local_dir() == env["root"] / "video"
    # v1/v2 keep their legacy homes and are not upgraded by reading.
    legacy_dir = env["tmp"] / "old" / "video"
    _write_bots(
        env["data"],
        {
            "version": 2,
            "bots": [{"id": "video", "description": "d", "dir": str(legacy_dir)}],
        },
    )
    legacy = read_bots(env["data"])
    assert legacy is not None and legacy.bots[0].local_dir() == legacy_dir
    assert json.loads((env["data"] / "bots.json").read_text("utf-8"))["version"] == 2


def test_project_identity_worktrees_share_other_projects_and_non_git_do_not(
    env: dict[str, Path],
) -> None:
    alpha = _repo(env["tmp"] / "alpha")
    beta = _repo(env["tmp"] / "beta")
    linked = env["tmp"] / "alpha-linked"
    _git(alpha, "worktree", "add", "-q", "-b", "side", str(linked))
    plain = env["tmp"] / "plain"
    plain.mkdir()
    a, b, w = resolve_project(alpha), resolve_project(beta), resolve_project(linked / ".")
    assert a is not None and b is not None and w is not None
    assert a.key == w.key and a.key != b.key
    assert resolve_project(plain) is None


def test_experience_stays_in_its_project_with_source_and_recall_isolates(
    env: dict[str, Path],
) -> None:
    bot = _v3(env["data"], env["root"])
    alpha = _repo(env["tmp"] / "alpha")
    beta = _repo(env["tmp"] / "beta")
    linked = env["tmp"] / "alpha-linked"
    _git(alpha, "worktree", "add", "-q", "-b", "side", str(linked))

    notes = settle_bot_memory(
        "video", WRITE, env["data"], by="task:inv-1", layout=3, project=_record(linked)
    )
    assert notes == []
    settle_bot_memory(
        "video",
        "记忆：乙项目素材在 /secret/beta",
        env["data"],
        by="task:inv-2",
        layout=3,
        project=_record(beta),
    )
    alpha_key = _record(alpha).key
    facts = read_project_observations(bot, alpha_key)
    assert {f["text"] for f in facts} == {"用 uv 管理环境", "发布前先跑 review_checks"}
    assert {f["source"] for f in facts} == {"task:inv-1"}
    assert list_log_facts(bot.local_dir()) and len(list_log_facts(bot.local_dir())) == 1
    assert {p["key"] for p in list_projects(bot)} == {alpha_key, _record(beta).key}

    # Duplicates in the same project are not written twice; history is kept.
    settle_bot_memory(
        "video", WRITE, env["data"], by="task:inv-3", layout=3, project=_record(alpha)
    )
    assert len(read_project_observations(bot, alpha_key)) == 2
    history = (env["data"] / "memory-history" / "bot-video.jsonl").read_text("utf-8")
    assert "projects/" in history and "task:inv-1" in history

    scoped = recall_memories(bot.local_dir(), None, "素材", scoped=True, project=alpha_key)
    assert all("/secret/beta" not in item["text"] for item in scoped)
    assert {item["scope"] for item in scoped} <= {"method", "project", "legacy"}
    in_alpha = recall_memories(bot.local_dir(), None, "uv", scoped=True, project=alpha_key)
    assert [item["scope"] for item in in_alpha] == ["project"]
    assert recall_memories(bot.local_dir(), None, "uv", scoped=True, project=None) == []
    legacy = recall_memories(bot.local_dir(), None, "旧日志", scoped=True, project=None)
    assert [item["scope"] for item in legacy] == ["legacy"]

    # The context carries persona and this project only; legacy PROFILE/logs and the other
    # project never become general experience.
    context = build_bot_context(bot, project=alpha_key)
    assert "VIDEO_PERSONA" in context and "用 uv 管理环境" in context
    assert "/secret/beta" not in context and "旧档案" not in context and "旧日志" not in context
    unscoped = build_bot_context(bot, project=None)
    assert "用 uv 管理环境" not in unscoped and "不会记录新的工作观察" in unscoped


def test_no_project_v2_hint_import_and_preview(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    bot = _v3(env["data"], env["root"])
    alpha = _repo(env["tmp"] / "alpha")
    [no_project] = settle_bot_memory("video", WRITE, env["data"], by="task:x", layout=3)
    assert "没有可核实的项目归属" in no_project
    [old_run] = settle_bot_memory("video", WRITE, env["data"], by="task:x", layout=None)
    assert "升级前" in old_run
    # An import has no project: it keeps the unscoped legacy targets.
    assert (
        settle_bot_memory("video", "记忆：导入的偏好", env["data"], by="import:i", layout=3) == []
    )
    assert any(f["text"] == "导入的偏好" for f in list_log_facts(bot.local_dir()))

    monkeypatch.setenv("AGENTNAVE_PREVIEW", "1")
    settle_bot_memory("video", WRITE, env["data"], by="task:p", layout=3, project=_record(alpha))
    assert read_project_observations(bot, _record(alpha).key) == []
    monkeypatch.delenv("AGENTNAVE_PREVIEW")

    _write_bots(env["data"], {"version": 2, "bots": [{"id": "video", "description": "d"}]})
    [hint] = settle_bot_memory(
        "video", WRITE, env["data"], by="task:y", layout=3, project=_record(alpha)
    )
    assert "托盘" in hint and "v3" in hint
    assert read_project_observations(bot, _record(alpha).key) == []


def test_migration_marker_root_switch_and_lock_fence(env: dict[str, Path]) -> None:
    bot = _v3(env["data"], env["root"])
    alpha = _repo(env["tmp"] / "alpha")
    project = _record(alpha)
    marker = env["data"] / BOTS_MIGRATION_FILENAME
    marker.write_text("{}", encoding="utf-8")
    with pytest.raises(BotAssetsBlocked, match="切换员工根目录"):
        check_bot_start(bot, env["data"], action="启动")
    [blocked] = settle_bot_memory(
        "video", WRITE, env["data"], by="task:m", layout=3, project=project
    )
    assert "切换员工根目录" in blocked
    marker.unlink()
    # A dangling link counts as a marker too.
    marker.symlink_to(env["tmp"] / "missing")
    with pytest.raises(BotAssetsBlocked):
        check_bot_start(bot, env["data"], action="启动")
    marker.unlink()
    check_bot_start(bot, env["data"], action="启动")

    # The tray holds the shared assets lock: a write cannot slip past it.
    with bot_memory_lock(ASSETS_LOCK_KEY, env["data"]), pytest.raises(TimeoutError):
        apply_project_observations(
            bot,
            resolve_project(alpha),  # pyright: ignore[reportArgumentType]
            [MemoryProposal(action="write", tier="log", text="锁内写入")],
            source="task:l",
            data_root=env["data"],
        )

    # The switch commits by replacing bots.json: a writer holding the old root gives up, the
    # old directory stays, and the next read uses the new root (as after a restart).
    new_root = env["tmp"] / "new-root"
    (new_root / "video").mkdir(parents=True)
    _v3(env["data"], new_root)
    with pytest.raises(BotAssetsBlocked, match="已切换"):
        apply_project_observations(
            bot,
            resolve_project(alpha),  # pyright: ignore[reportArgumentType]
            [MemoryProposal(action="write", tier="log", text="旧根写入")],
            source="task:s",
            data_root=env["data"],
        )
    assert (env["root"] / "video" / "PROFILE.md").exists()
    assert (
        settle_bot_memory("video", WRITE, env["data"], by="task:n", layout=3, project=project) == []
    )
    switched = read_bots(env["data"])
    assert switched is not None
    assert read_project_observations(switched.bots[0], project.key)
    assert read_project_observations(bot, project.key) == []


def test_roots_must_not_overlap_or_escape_through_links(env: dict[str, Path]) -> None:
    # The default general memory root (redirected under the test's tmp dir by conftest).
    memory = memory_root(env["data"])
    memory.mkdir()
    for root in (memory, memory / "bots", memory.parent):
        bot = _v3(env["data"], root)
        with pytest.raises(BotAssetsBlocked, match="重合或互相嵌套"):
            check_bot_start(bot, env["data"], action="启动")
    linked = env["tmp"] / "linked-root"
    linked.symlink_to(env["root"], target_is_directory=True)
    with pytest.raises(BotAssetsBlocked, match="不安全"):
        check_bot_start(_v3(env["data"], linked), env["data"], action="启动")
    (env["data"] / "settings.json").write_text(
        json.dumps({"version": 1, "memory": {"root": str(env["root"] / "video")}}), "utf-8"
    )
    with pytest.raises(BotAssetsBlocked, match="重合或互相嵌套"):
        check_bot_start(_v3(env["data"], env["root"]), env["data"], action="启动")


def test_methods_protocol_requires_sources_and_compares_before_write(
    env: dict[str, Path],
) -> None:
    bot = _v3(env["data"], env["root"])
    alpha = _repo(env["tmp"] / "alpha")
    project = _record(alpha)
    settle_bot_memory("video", WRITE, env["data"], by="task:a", layout=3, project=project)
    fact = read_project_observations(bot, project.key)[0]["fact_id"]
    sha, methods = read_methods(bot)
    assert methods == []
    with pytest.raises(ValueError, match="does not exist"):
        promote_method(
            bot,
            "先跑检查",
            sources=[(project.key, "f-deadbeef")],
            evidence="dream:1",
            expected_sha=sha,
            by="dream:1",
            data_root=env["data"],
        )
    with pytest.raises(ValueError, match="paths"):
        promote_method(
            bot,
            f"在 {project.root} 下先跑检查",
            sources=[(project.key, fact)],
            evidence="dream:1",
            expected_sha=sha,
            by="dream:1",
            data_root=env["data"],
        )
    new_sha = promote_method(
        bot,
        "发布前先跑完整检查",
        sources=[(project.key, fact)],
        evidence="dream:1",
        expected_sha=sha,
        by="dream:1",
        data_root=env["data"],
    )
    with pytest.raises(ValueError, match="changed since"):
        promote_method(
            bot,
            "另一条",
            sources=[(project.key, fact)],
            evidence="dream:2",
            expected_sha=sha,
            by="dream:2",
            data_root=env["data"],
        )
    _, [method] = read_methods(bot)
    assert method["sources"] == [f"{project.key}/{fact}"] and method["evidence"] == "dream:1"
    # Only verified methods reach a different project.
    other = _repo(env["tmp"] / "other")
    context = build_bot_context(bot, project=_record(other).key)
    assert "发布前先跑完整检查" in context and "用 uv 管理环境" not in context
    retract_method(
        bot, method["method_id"], expected_sha=new_sha, by="dream:3", data_root=env["data"]
    )
    assert read_methods(bot)[1] == []


def test_resume_and_continuation_keep_layout_and_project(env: dict[str, Path]) -> None:
    bot = _v3(env["data"], env["root"])
    alpha = _repo(env["tmp"] / "alpha")
    beta = _repo(env["tmp"] / "beta")

    def task(layout: Literal[3] | None, project: BotProjectRecord | None) -> TaskRecord:
        return TaskRecord(
            id="t",
            provider="claude",
            model="m",
            cwd=str(alpha),
            prompt="p",
            time="now",
            bot="video",
            bot_memory_layout=layout,
            bot_project=project,
        )

    same = asyncio.run(_bot_project_scope(bot, str(alpha), task(3, _record(alpha)), "auto"))
    assert same is not None and same.key == _record(alpha).key
    with pytest.raises(ValueError, match="another project"):
        asyncio.run(_bot_project_scope(bot, str(beta), task(3, _record(alpha)), "auto"))
    with pytest.raises(ValueError, match="memory layout"):
        asyncio.run(_bot_project_scope(bot, str(alpha), task(None, None), "auto"))
    assert asyncio.run(_bot_project_scope(bot, str(alpha), None, "import")) is None
    check_bot_continuation(bot, 3, env["data"])
    with pytest.raises(BotAssetsBlocked, match="新开任务"):
        check_bot_continuation(bot, None, env["data"])
    scope = BotMemoryScope(bot.local_dir(), None, scoped=True, project=_record(alpha).key)
    assert scope.project == _record(alpha).key


def test_project_directory_move_starts_new_scope_and_keeps_old_records(
    env: dict[str, Path],
) -> None:
    bot = _v3(env["data"], env["root"])
    alpha = _repo(env["tmp"] / "alpha")
    before = _record(alpha)
    settle_bot_memory("video", WRITE, env["data"], by="task:a", layout=3, project=before)
    moved = env["tmp"] / "alpha-moved"
    alpha.rename(moved)
    after = _record(moved)
    assert after.key != before.key
    assert read_project_observations(bot, after.key) == []
    assert {p["key"] for p in list_projects(bot)} == {before.key}
    assert read_project_observations(bot, before.key)
