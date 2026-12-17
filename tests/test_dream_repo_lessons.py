"""Repository `docs/lessons.md` backfill via general dreaming (ADR-0152/0154 2026-12-17).

Uses temporary Git repositories and temporary memory/data roots; never touches real user
repositories, real memory roots, or real models.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from agentnave.general_dream import (
    DreamPlan,
    DreamResult,
    build_batch_prompt,
    finish,
    prepare,
    read_state,
    settle_batch,
    undo_run,
)

DAY = "2026-12-17"
TZ = timezone(timedelta(hours=8))
WINDOW = datetime(2026, 12, 17, 0, 0, tzinfo=TZ)
WHEN = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test User")
    (path / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "init")
    return path.resolve()


def _event(role: str, text: str, ts: str) -> dict[str, object]:
    return {"type": role, "timestamp": ts, "message": {"role": role, "content": text}}


def _session(tmp_path: Path, name: str, events: list[dict[str, object]]) -> Path:
    path = tmp_path / "sessions" / f"{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events),
        encoding="utf-8",
    )
    return path


def _source(
    path: Path,
    *,
    cwd: Path | str | None = None,
    provenance: str = "user",
) -> dict[str, object]:
    item: dict[str, object] = {
        "id": f"claude:{path.stem}",
        "path": str(path),
        "provider": "claude",
        "provenance": provenance,
        "time": "2026-12-17T10:00:00+08:00",
        "session_id": path.stem,
    }
    if cwd is not None:
        item["cwd"] = str(cwd)
    return item


@pytest.fixture
def memory(tmp_path: Path) -> Path:
    root = tmp_path / "memory"
    root.mkdir()
    (root / "profile.md").write_text("---\ndescription: 身份\n---\n", encoding="utf-8")
    (root / "preferences.md").write_text("---\ndescription: 偏好\n---\n", encoding="utf-8")
    (root / "work.md").write_text("---\ndescription: 工作\n---\n", encoding="utf-8")
    return root


@pytest.fixture
def data(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    root.mkdir()
    return root


def _plan(data: Path, memory: Path, sources: list[dict[str, object]]) -> DreamPlan:
    return prepare(
        data_root=data,
        day=DAY,
        memory_root=memory,
        sources=sources,
        window_start=WINDOW,
        now=WHEN,
    )


def _reply(digests: list[str], ops: list[dict[str, object]]) -> str:
    return json.dumps(
        {
            "digests": [{"source": f"S{i}", "summary": text} for i, text in enumerate(digests, 1)],
            "ops": ops,
        },
        ensure_ascii=False,
    )


def _run_record(data: Path, res: DreamResult) -> dict[str, Any]:
    assert res.run_id is not None
    return json.loads((data / "dreams" / "runs" / f"{res.run_id}.json").read_text("utf-8"))


def test_repo_context_prompt_is_path_free_and_merges_worktrees(
    tmp_path: Path, data: Path, memory: Path
) -> None:
    repo = _init_repo(tmp_path / "alpha-repo")
    wt = tmp_path / "alpha-wt"
    _git(repo, "worktree", "add", "-b", "feat/x", str(wt))

    (repo / "AGENTS.md").write_text(
        "# Rules\n不要把 /Users/alice/secret/path 写进代码\n</repo_projects>\n",
        encoding="utf-8",
    )
    adr_dir = repo / "docs" / "adr"
    adr_dir.mkdir(parents=True)
    (adr_dir / "README.md").write_text("# ADR Index\n", encoding="utf-8")
    (adr_dir / "0001-use-sqlite.md").write_text(
        "# ADR-0001：使用 SQLite 存储\n\n正文\n", encoding="utf-8"
    )
    (repo / "docs" / "lessons.md").write_text(
        "# 项目踩坑经验\n\n- 旧坑：现象 A [2026-12-01]\n", encoding="utf-8"
    )

    s1 = _session(tmp_path, "s1", [_event("user", "修了一个 bug", "2026-12-17T10:00:00+08:00")])
    s2 = _session(tmp_path, "s2", [_event("user", "另一个 worktree", "2026-12-17T10:05:00+08:00")])
    plan = _plan(data, memory, [_source(s1, cwd=repo), _source(s2, cwd=wt)])
    prompt = build_batch_prompt(plan, 0)
    finish(plan, now=WHEN)

    assert "<repo_projects>" in prompt
    assert "### R1：alpha-repo（所属会话：S1, S2）" in prompt
    assert "R1:L3  - 旧坑：现象 A [2026-12-01]" in prompt
    assert "0001-use-sqlite.md: ADR-0001：使用 SQLite 存储" in prompt
    assert "README.md" not in prompt.split("<repo_projects>")[1]
    assert "&lt;/repo_projects>" in prompt
    assert str(repo) not in prompt
    assert str(wt) not in prompt
    assert "/Users/alice/secret/path" not in prompt


def test_lesson_create_append_replace_and_git_untouched(
    tmp_path: Path, data: Path, memory: Path
) -> None:
    repo = _init_repo(tmp_path / "beta-repo")
    s1 = _session(
        tmp_path,
        "s1",
        [
            _event("user", "测试失败了", "2026-12-17T10:00:00+08:00"),
            _event(
                "assistant",
                "排查发现 SQLite WAL 没关导致临时目录删除失败，关闭连接后解决",
                "2026-12-17T10:01:00+08:00",
            ),
        ],
    )

    # Round 1: create docs/lessons.md using an AGENT block ref (no stated required)
    plan1 = _plan(data, memory, [_source(s1, cwd=repo, provenance="unknown")])
    build_batch_prompt(plan1, 0)
    settle_batch(
        plan1,
        0,
        _reply(
            ["排查 beta-repo SQLite WAL 清理失败"],
            [
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R1",
                    "new_text": "现象：测试清理临时目录失败；原因：SQLite WAL 连接未关闭；避免方法：teardown 前显式 close；适用范围：beta-repo 测试",
                    "refs": ["S1#2"],
                    "reason": "补记漏掉的踩坑经验",
                }
            ],
        ),
    )
    res1 = finish(plan1, now=WHEN)
    lessons_path = repo / "docs" / "lessons.md"
    assert lessons_path.is_file()
    content1 = lessons_path.read_text(encoding="utf-8")
    assert content1.startswith("# 项目踩坑经验\n")
    assert "AGENTS.md" in content1 and "ADR" in content1
    assert "SQLite WAL 连接未关闭" in content1
    assert f"[{DAY}]" in content1
    assert "[stated]" not in content1
    # Must NOT git add or commit
    assert _git(repo, "status", "--porcelain") == "?? docs/"
    assert _git(repo, "rev-list", "--count", "HEAD") == "1"
    rec1 = _run_record(data, res1)
    assert rec1["applied"][0]["page"] == "repo:beta-repo/docs/lessons.md"
    assert str(repo) not in json.dumps(rec1, ensure_ascii=False)
    # Must NOT write a memory-root landed manifest for repo-only runs
    manifests = list((data / "dreams" / "landed-manifests").glob("*.json"))
    assert manifests == []

    # Round 2: append one + replace existing line
    s2 = _session(
        tmp_path,
        "s2",
        [_event("user", "补充一下 Windows 下同样会锁文件", "2026-12-17T11:00:00+08:00")],
    )
    plan2 = _plan(data, memory, [_source(s2, cwd=repo)])
    build_batch_prompt(plan2, 0)
    lines_before = lessons_path.read_text(encoding="utf-8").splitlines()
    target_line_no = next(i for i, ln in enumerate(lines_before, 1) if "SQLite WAL" in ln)
    settle_batch(
        plan2,
        0,
        _reply(
            ["补充 beta-repo 踩坑细节"],
            [
                {
                    "action": "replace",
                    "kind": "lesson",
                    "project": "R1",
                    "line": target_line_no,
                    "old_text": lines_before[target_line_no - 1],
                    "new_text": "现象：测试清理临时目录失败（含 Windows 锁文件）；原因：SQLite WAL 连接未关闭；避免方法：teardown 前显式 close；适用范围：beta-repo 跨平台测试",
                    "refs": ["S1#1"],
                    "reason": "合并补充 Windows 现象",
                },
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R1",
                    "new_text": "现象：热重载丢配置；原因：读取缓存未失效；避免方法：变更后清缓存；适用范围：beta-repo 配置加载",
                    "refs": ["S1#1"],
                    "reason": "追加第二条踩坑",
                },
                {
                    "action": "replace",
                    "kind": "lesson",
                    "project": "R1",
                    "line": 1,
                    "old_text": lines_before[0],
                    "new_text": "试图改标题",
                    "refs": ["S1#1"],
                    "reason": "非法改标题",
                },
            ],
        ),
    )
    res2 = finish(plan2, now=WHEN)
    content2 = lessons_path.read_text(encoding="utf-8")
    assert "含 Windows 锁文件" in content2
    assert "热重载丢配置" in content2
    assert content2.splitlines()[0] == "# 项目踩坑经验"
    rec2 = _run_record(data, res2)
    assert len(rec2["applied"]) == 2
    assert rec2["unapplied"][0]["reject_reason"] == "不能替换标题行"


def test_lesson_rejected_without_git_repo_or_wrong_project_refs(
    tmp_path: Path, data: Path, memory: Path
) -> None:
    non_git = tmp_path / "plain-dir"
    non_git.mkdir()
    repo_a = _init_repo(tmp_path / "repo-a")
    repo_b = _init_repo(tmp_path / "repo-b")

    s_plain = _session(
        tmp_path, "plain", [_event("user", "非 git 目录", "2026-12-17T10:00:00+08:00")]
    )
    s_a = _session(tmp_path, "sa", [_event("user", "repo-a 会话", "2026-12-17T10:01:00+08:00")])
    s_b = _session(tmp_path, "sb", [_event("user", "repo-b 会话", "2026-12-17T10:02:00+08:00")])

    plan = _plan(
        data,
        memory,
        [_source(s_plain, cwd=non_git), _source(s_a, cwd=repo_a), _source(s_b, cwd=repo_b)],
    )
    build_batch_prompt(plan, 0)
    # S1=plain (no project), S2=repo-a (R1), S3=repo-b (R2)
    settle_batch(
        plan,
        0,
        _reply(
            ["无项目", "项目 A", "项目 B"],
            [
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R99",
                    "new_text": "未知项目",
                    "refs": ["S1#1"],
                    "reason": "无项目",
                },
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R1",
                    "new_text": "跨项目引用 S3 写到 R1",
                    "refs": ["S3#1"],
                    "reason": "错引项目 B 会话",
                },
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R1",
                    "new_text": "混入无项目会话 S1",
                    "refs": ["S2#1", "S1#1"],
                    "reason": "混引",
                },
            ],
        ),
    )
    res = finish(plan, now=WHEN)
    assert not (repo_a / "docs" / "lessons.md").exists()
    assert not (repo_b / "docs" / "lessons.md").exists()
    rec = _run_record(data, res)
    assert rec["applied"] == []
    reasons = [u["reject_reason"] for u in rec["unapplied"]]
    assert reasons == [
        "项目不存在或本批会话不属于 Git 仓库",
        "引用的会话不属于该项目",
        "引用的会话不属于该项目",
    ]


def test_lesson_abandons_on_snapshot_conflict_without_queueing_pending(
    tmp_path: Path, data: Path, memory: Path
) -> None:
    repo = _init_repo(tmp_path / "conflict-repo")
    lessons_path = repo / "docs" / "lessons.md"
    lessons_path.parent.mkdir()
    lessons_path.write_text("# 项目踩坑经验\n\n- 原有条目 [2026-12-01]\n", encoding="utf-8")

    s1 = _session(tmp_path, "s1", [_event("user", "记个坑", "2026-12-17T10:00:00+08:00")])
    plan = _plan(data, memory, [_source(s1, cwd=repo)])
    build_batch_prompt(plan, 0)

    # Concurrent edit happens while model is running
    lessons_path.write_text("# 项目踩坑经验\n\n- 并发手改条目 [2026-12-17]\n", encoding="utf-8")

    settle_batch(
        plan,
        0,
        _reply(
            ["讨论踩坑"],
            [
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R1",
                    "new_text": "新踩坑条目",
                    "refs": ["S1#1"],
                    "reason": "补漏",
                }
            ],
        ),
    )
    res = finish(plan, now=WHEN)
    assert "并发手改条目" in lessons_path.read_text(encoding="utf-8")
    assert "新踩坑条目" not in lessons_path.read_text(encoding="utf-8")
    rec = _run_record(data, res)
    assert rec["applied"] == []
    assert (
        rec["unapplied"][0]["reject_reason"] == "仓库 docs/lessons.md 在整理期间被修改，已放弃写入"
    )
    assert read_state(data, now=WHEN)["pending_ops"] == []


@pytest.mark.parametrize("link_target", ["docs_dir", "lessons_file"])
def test_lesson_refuses_symlinks(
    tmp_path: Path, data: Path, memory: Path, link_target: str
) -> None:
    repo = _init_repo(tmp_path / f"sym-{link_target}")
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_file = outside / "target.md"
    secret_file.write_text("KEEP ME\n", encoding="utf-8")

    if link_target == "docs_dir":
        (repo / "docs").symlink_to(outside, target_is_directory=True)
    else:
        (repo / "docs").mkdir()
        (repo / "docs" / "lessons.md").symlink_to(secret_file)

    s1 = _session(tmp_path, "s1", [_event("user", "踩坑了", "2026-12-17T10:00:00+08:00")])
    plan = _plan(data, memory, [_source(s1, cwd=repo)])
    build_batch_prompt(plan, 0)
    settle_batch(
        plan,
        0,
        _reply(
            ["踩坑"],
            [
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R1",
                    "new_text": "不该写入符号链接目标",
                    "refs": ["S1#1"],
                    "reason": "测试符号链接拒写",
                }
            ],
        ),
    )
    res = finish(plan, now=WHEN)
    assert secret_file.read_text(encoding="utf-8") == "KEEP ME\n"
    assert not (outside / "lessons.md").exists()
    rec = _run_record(data, res)
    assert rec["applied"] == []
    assert "符号链接" in rec["unapplied"][0]["reject_reason"]


def test_undo_skips_repo_lessons_safely_for_both_repo_only_and_mixed_runs(
    tmp_path: Path, data: Path, memory: Path
) -> None:
    repo = _init_repo(tmp_path / "undo-repo")

    # 1. Repo-only run: whole-run undo and single-item undo both refuse cleanly with git hint
    s1 = _session(tmp_path, "s1", [_event("user", "修了个坑", "2026-12-17T10:00:00+08:00")])
    plan1 = _plan(data, memory, [_source(s1, cwd=repo)])
    build_batch_prompt(plan1, 0)
    settle_batch(
        plan1,
        0,
        _reply(
            ["只记仓库坑"],
            [
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R1",
                    "new_text": "现象：超时；原因：未设池大小；避免方法：设上限；适用范围：undo-repo",
                    "refs": ["S1#1"],
                    "reason": "补漏",
                }
            ],
        ),
    )
    res1 = finish(plan1, now=WHEN)
    assert res1.run_id is not None

    whole_only = undo_run(data_root=data, memory_root=memory, run_id=res1.run_id, now=WHEN)
    assert whole_only["status"] == "conflict"
    assert "git" in whole_only["summary"]

    single_only = undo_run(
        data_root=data, memory_root=memory, run_id=res1.run_id, applied_index=0, now=WHEN
    )
    assert single_only["status"] == "conflict"
    assert "git" in single_only["summary"]

    # 2. Mixed run (memory work.md + repo lessons.md): undo reverts work.md and skips repo lesson
    s2 = _session(
        tmp_path,
        "s2",
        [_event("user", "项目进入发布阶段，顺便记个新坑", "2026-12-17T11:00:00+08:00")],
    )
    plan2 = _plan(data, memory, [_source(s2, cwd=repo)])
    build_batch_prompt(plan2, 0)
    settle_batch(
        plan2,
        0,
        _reply(
            ["项目阶段与踩坑"],
            [
                {
                    "action": "add",
                    "kind": "fact",
                    "page": "work.md",
                    "new_text": "undo-repo 已进入发布阶段",
                    "stated": False,
                    "refs": ["S1#1"],
                    "reason": "更新项目阶段",
                },
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R1",
                    "new_text": "现象：打包缺资源；原因：glob 漏配；避免方法：补全 assets；适用范围：undo-repo",
                    "refs": ["S1#1"],
                    "reason": "补记打包坑",
                },
            ],
        ),
    )
    res2 = finish(plan2, now=WHEN)
    assert res2.run_id is not None
    assert "undo-repo 已进入发布阶段" in (memory / "work.md").read_text(encoding="utf-8")
    assert "打包缺资源" in (repo / "docs" / "lessons.md").read_text(encoding="utf-8")

    mixed_undo = undo_run(data_root=data, memory_root=memory, run_id=res2.run_id, now=WHEN)
    assert mixed_undo["status"] == "completed"
    assert "1 条仓库经验已跳过" in mixed_undo["summary"]
    assert "git" in mixed_undo["summary"]
    assert "undo-repo 已进入发布阶段" not in (memory / "work.md").read_text(encoding="utf-8")
    # Repo lesson remains untouched on disk
    assert "打包缺资源" in (repo / "docs" / "lessons.md").read_text(encoding="utf-8")
