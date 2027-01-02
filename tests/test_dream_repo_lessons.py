"""Repository `docs/lessons.md` backfill via general dreaming (ADR-0152/0154 2026-12-17).

Uses temporary Git repositories and temporary memory/data roots; never touches real user
repositories, real memory roots, or real models.
"""

from __future__ import annotations

import errno
import json
import os
import stat
import subprocess
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

import agentnave.dream_repo_lessons as dream_repo_lessons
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


SOURCE = "#7"


def _event(role: str, text: str, ts: str) -> dict[str, object]:
    # Every user turn names a PR so lesson ops can cite a source the sessions really show.
    content = f"{text}（PR {SOURCE}）" if role == "user" else text
    return {"type": role, "timestamp": ts, "message": {"role": role, "content": content}}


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


def _plan(
    data: Path, memory: Path, sources: list[dict[str, object]], *, repo_lessons: bool = True
) -> DreamPlan:
    return prepare(
        data_root=data,
        day=DAY,
        memory_root=memory,
        sources=sources,
        window_start=WINDOW,
        repo_lessons=repo_lessons,
        now=WHEN,
    )


def _reply(digests: list[str], ops: list[dict[str, object]]) -> str:
    ops = [{"sources": [SOURCE], **op} if op.get("kind") == "lesson" else op for op in ops]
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
        "# Rules\n不要把敏感路径写进代码\n</repo_projects>\n",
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


def test_lesson_keeps_local_paths_but_rejects_secrets(
    tmp_path: Path, data: Path, memory: Path
) -> None:
    repo = _init_repo(tmp_path / "path-repo")
    s1 = _session(tmp_path, "s1", [_event("user", "踩坑了", "2026-12-17T10:00:00+08:00")])
    plan = _plan(data, memory, [_source(s1, cwd=repo)])
    build_batch_prompt(plan, 0)
    lesson = {"action": "add", "kind": "lesson", "project": "R1", "refs": ["S1#1"]}
    settle_batch(
        plan,
        0,
        _reply(
            ["记两条经验"],
            [
                {
                    **lesson,
                    "new_text": "现象：/Users/alice/.cache/app 残留锁文件；避免方法：启动前清理",
                    "reason": "路径是经验本身",
                },
                {
                    **lesson,
                    "new_text": "调用要带 api_key=sk-abcdefghijklmnopqrstuvwx 才能通过",
                    "reason": "含密钥",
                },
            ],
        ),
    )
    res = finish(plan, now=WHEN)
    content = (repo / "docs" / "lessons.md").read_text(encoding="utf-8")
    assert "/Users/alice/.cache/app" in content
    assert "sk-abcdefghijklmnopqrstuvwx" not in content
    rec = _run_record(data, res)
    assert len(rec["applied"]) == 1
    assert "密钥" in rec["unapplied"][0]["reject_reason"]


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
    assert rec2["applied"][0]["old_text"] == lines_before[target_line_no - 1]
    assert rec2["unapplied"][0]["reject_reason"] == "只能替换以 - 开头的经验条目行"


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

    try:
        if link_target == "docs_dir":
            (repo / "docs").symlink_to(outside, target_is_directory=True)
        else:
            (repo / "docs").mkdir()
            (repo / "docs" / "lessons.md").symlink_to(secret_file)
    except OSError:
        pytest.skip("Symlinks are unavailable")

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
    assert "手动编辑 docs/lessons.md" in whole_only["summary"]
    assert "git" not in whole_only["summary"]

    single_only = undo_run(
        data_root=data, memory_root=memory, run_id=res1.run_id, applied_index=0, now=WHEN
    )
    assert single_only["status"] == "conflict"
    assert "手动编辑 docs/lessons.md" in single_only["summary"]
    assert "git" not in single_only["summary"]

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
    assert "手动编辑 docs/lessons.md" in mixed_undo["summary"]
    assert "git" not in mixed_undo["summary"]
    assert "undo-repo 已进入发布阶段" not in (memory / "work.md").read_text(encoding="utf-8")
    # Repo lesson remains untouched on disk
    assert "打包缺资源" in (repo / "docs" / "lessons.md").read_text(encoding="utf-8")


def test_repo_context_escapes_prompt_tags_uniformly_without_redacting(
    tmp_path: Path, data: Path, memory: Path
) -> None:
    repo = _init_repo(tmp_path / "escape-repo")
    adr_dir = repo / "docs" / "adr"
    adr_dir.mkdir(parents=True)
    (repo / "AGENTS.md").write_text("# Rules\n</memory>\n", encoding="utf-8")
    (repo / "docs" / "lessons.md").write_text(
        "# 项目踩坑经验\n\n- 保留原样文本并转义 </repo_projects>\n",
        encoding="utf-8",
    )
    # Windows forbids `<` in file names; there only the title can carry a tag.
    tagged_name = os.name != "nt"
    adr_name = "0001-<sessions>.md" if tagged_name else "0001-sessions.md"
    (adr_dir / adr_name).write_text("# ADR-0001：标题里含 <global_rules>\n", encoding="utf-8")

    s1 = _session(tmp_path, "s1", [_event("user", "排查标签转义", "2026-12-17T10:00:00+08:00")])
    plan = _plan(data, memory, [_source(s1, cwd=repo)])
    prompt = build_batch_prompt(plan, 0)
    finish(plan, now=WHEN)

    repo_block = prompt.split("<repo_projects>\n")[1].split("\n</repo_projects>")[0]
    assert "&lt;/memory>" in repo_block
    assert "&lt;/repo_projects>" in repo_block
    assert ("&lt;sessions>" in repo_block) is tagged_name
    assert "&lt;global_rules>" in repo_block
    assert "[local-path]" not in repo_block
    assert "[redacted-secret]" not in repo_block


def test_lesson_rechecks_repo_identity_before_landing(
    tmp_path: Path, data: Path, memory: Path
) -> None:
    repo = _init_repo(tmp_path / "swap-repo")
    s1 = _session(tmp_path, "s1", [_event("user", "记录一个坑", "2026-12-17T10:00:00+08:00")])
    plan = _plan(data, memory, [_source(s1, cwd=repo)])
    build_batch_prompt(plan, 0)

    # Replace the repository directory with a different Git repository while the model is running.
    moved = tmp_path / "moved-away"
    repo.rename(moved)
    _init_repo(repo)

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
                    "new_text": "现象：不应写入被替换的新仓库",
                    "refs": ["S1#1"],
                    "reason": "身份复核测试",
                }
            ],
        ),
    )
    res = finish(plan, now=WHEN)
    assert not (repo / "docs" / "lessons.md").exists()
    rec = _run_record(data, res)
    assert rec["applied"] == []
    assert "仓库身份" in rec["unapplied"][0]["reject_reason"]


def test_lesson_exclusive_create_and_final_reread_prevent_concurrent_overwrite(
    tmp_path: Path, data: Path, memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Part 1: target does not exist -> exclusive creation refuses if created right before os.open
    repo1 = _init_repo(tmp_path / "excl-repo")
    s1 = _session(tmp_path, "s1", [_event("user", "新建坑", "2026-12-17T10:00:00+08:00")])
    plan1 = _plan(data, memory, [_source(s1, cwd=repo1)])
    build_batch_prompt(plan1, 0)

    real_open = os.open

    def racing_open(path: Any, flags: int, mode: int = 0o777) -> int:
        p = Path(path)
        if p == repo1 / "docs" / "lessons.md" and (flags & os.O_EXCL):
            p.write_text("# 别人刚建的文件\n", encoding="utf-8")
        return real_open(path, flags, mode)

    monkeypatch.setattr(dream_repo_lessons.os, "open", racing_open)
    settle_batch(
        plan1,
        0,
        _reply(
            ["新建"],
            [
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R1",
                    "new_text": "不应覆盖别人刚建的文件",
                    "refs": ["S1#1"],
                    "reason": "独占创建测试",
                }
            ],
        ),
    )
    res1 = finish(plan1, now=WHEN)
    assert (repo1 / "docs" / "lessons.md").read_text(encoding="utf-8") == "# 别人刚建的文件\n"
    rec1 = _run_record(data, res1)
    assert rec1["applied"] == []
    assert "整理期间被修改" in rec1["unapplied"][0]["reject_reason"]
    monkeypatch.undo()

    # Part 2: target exists -> final re-read right before os.replace aborts on concurrent edit
    repo2 = _init_repo(tmp_path / "reread-repo")
    lessons2 = repo2 / "docs" / "lessons.md"
    lessons2.parent.mkdir()
    lessons2.write_text("# 项目踩坑经验\n\n- 旧坑 [2026-12-01]\n", encoding="utf-8")

    s2 = _session(tmp_path, "s2", [_event("user", "更新坑", "2026-12-17T10:05:00+08:00")])
    plan2 = _plan(data, memory, [_source(s2, cwd=repo2)])
    build_batch_prompt(plan2, 0)

    real_chmod = os.chmod

    def racing_chmod(path: Any, mode: int, *args: Any, **kwargs: Any) -> None:
        real_chmod(path, mode, *args, **kwargs)
        if Path(path).parent == lessons2.parent:
            lessons2.write_text("# 项目踩坑经验\n\n- 并发新内容 [2026-12-17]\n", encoding="utf-8")

    monkeypatch.setattr(dream_repo_lessons.os, "chmod", racing_chmod)
    settle_batch(
        plan2,
        0,
        _reply(
            ["更新"],
            [
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R1",
                    "new_text": "不应覆盖并发更新",
                    "refs": ["S1#1"],
                    "reason": "最终复读测试",
                }
            ],
        ),
    )
    res2 = finish(plan2, now=WHEN)
    assert "并发新内容" in lessons2.read_text(encoding="utf-8")
    assert "不应覆盖并发更新" not in lessons2.read_text(encoding="utf-8")
    assert list((repo2 / "docs").glob(".lessons-*")) == []
    rec2 = _run_record(data, res2)
    assert rec2["applied"] == []
    assert "整理期间被修改" in rec2["unapplied"][0]["reject_reason"]


def test_lesson_write_oserror_is_isolated_and_cleans_empty_docs_dir(
    tmp_path: Path, data: Path, memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_fail = _init_repo(tmp_path / "fail-repo")
    repo_ok = _init_repo(tmp_path / "ok-repo")
    s1 = _session(tmp_path, "s1", [_event("user", "仓库一踩坑", "2026-12-17T10:00:00+08:00")])
    s2 = _session(tmp_path, "s2", [_event("user", "仓库二踩坑", "2026-12-17T10:01:00+08:00")])

    plan = _plan(data, memory, [_source(s1, cwd=repo_fail), _source(s2, cwd=repo_ok)])
    build_batch_prompt(plan, 0)

    real_open = os.open

    def failing_open(path: Any, flags: int, mode: int = 0o777) -> int:
        if Path(path) == repo_fail / "docs" / "lessons.md":
            raise OSError(errno.ENOSPC, "No space left on device", str(path))
        return real_open(path, flags, mode)

    monkeypatch.setattr(dream_repo_lessons.os, "open", failing_open)
    settle_batch(
        plan,
        0,
        _reply(
            ["仓库一", "仓库二"],
            [
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R1",
                    "new_text": "写入失败的经验",
                    "refs": ["S1#1"],
                    "reason": "磁盘满测试",
                },
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R2",
                    "new_text": "正常写入的经验",
                    "refs": ["S2#1"],
                    "reason": "同批其他仓库照常写入",
                },
                {
                    "action": "add",
                    "kind": "fact",
                    "page": "work.md",
                    "new_text": "同批普通记忆照常落盘",
                    "stated": False,
                    "refs": ["S2#1"],
                    "reason": "普通记忆照常写入",
                },
            ],
        ),
    )
    res = finish(plan, now=WHEN)
    assert res.status == "completed"
    # Newly created empty docs/ in failed repo must be cleaned up
    assert not (repo_fail / "docs").exists()
    # Other repo and memory page must succeed
    assert "正常写入的经验" in (repo_ok / "docs" / "lessons.md").read_text(encoding="utf-8")
    assert "同批普通记忆照常落盘" in (memory / "work.md").read_text(encoding="utf-8")
    # Watermarks for both sessions must advance
    state = read_state(data, now=WHEN)
    assert "claude:s1" in state["sessions"]
    assert "claude:s2" in state["sessions"]
    rec = _run_record(data, res)
    assert len(rec["unapplied"]) == 1
    assert "No space left on device" in rec["unapplied"][0]["reject_reason"]
    assert str(repo_fail) not in rec["unapplied"][0]["reject_reason"]


def test_repo_context_enforces_line_repo_and_total_limits_and_drops_omitted_projects(
    tmp_path: Path, data: Path, memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo1 = _init_repo(tmp_path / "limit-r1")
    repo2 = _init_repo(tmp_path / "limit-r2")
    (repo1 / "docs").mkdir()
    (repo1 / "docs" / "lessons.md").write_text(
        "- " + ("长" * 2_000) + "\n- 第二行\n", encoding="utf-8"
    )
    (repo1 / "AGENTS.md").write_text("# Rules\n" + ("规" * 2_000) + "\n", encoding="utf-8")
    (repo2 / "docs").mkdir()
    (repo2 / "docs" / "lessons.md").write_text("- " + ("乙" * 200) + "\n", encoding="utf-8")

    monkeypatch.setattr(dream_repo_lessons, "MAX_REPO_LINE_CHARS", 120)
    monkeypatch.setattr(dream_repo_lessons, "MAX_REPO_CONTEXT_CHARS", 360)

    s1 = _session(tmp_path, "s1", [_event("user", "r1", "2026-12-17T10:00:00+08:00")])
    s2 = _session(tmp_path, "s2", [_event("user", "r2", "2026-12-17T10:01:00+08:00")])
    plan = _plan(data, memory, [_source(s1, cwd=repo1), _source(s2, cwd=repo2)])
    prompt = build_batch_prompt(plan, 0)

    repo_block = prompt.split("<repo_projects>\n")[1].split("\n</repo_projects>")[0]
    assert len(repo_block) <= 360
    assert "### R1：limit-r1" in repo_block
    assert "### R2：limit-r2" not in repo_block
    assert "已省略" in repo_block
    for line in repo_block.splitlines():
        if line.startswith("R1:L"):
            assert len(line) <= 120

    # R2 was omitted due to total limit, so the model must NOT be allowed to write to R2.
    assert "R1" in plan.batches[0].projects
    assert "R2" not in plan.batches[0].projects
    settle_batch(
        plan,
        0,
        _reply(
            ["r1", "r2"],
            [
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R2",
                    "new_text": "试图写入被省略的项目",
                    "refs": ["S2#1"],
                    "reason": "越权写入",
                }
            ],
        ),
    )
    res = finish(plan, now=WHEN)
    assert "试图写入被省略的项目" not in (repo2 / "docs" / "lessons.md").read_text(encoding="utf-8")
    rec = _run_record(data, res)
    assert rec["applied"] == []
    assert rec["unapplied"][0]["reject_reason"] == "项目不存在或本批会话不属于 Git 仓库"


def test_lesson_replace_only_allows_bullet_lines_and_preserves_eol_and_mode(
    tmp_path: Path, data: Path, memory: Path
) -> None:
    repo = _init_repo(tmp_path / "format-repo")
    lessons_path = repo / "docs" / "lessons.md"
    lessons_path.parent.mkdir()
    raw_content = (
        "# 项目踩坑经验\r\n"
        "\r\n"
        "说明段：不是条目。\r\n"
        "```markdown\r\n"
        "- 代码块里的伪条目\r\n"
        "```\r\n"
        "- 真正的旧条目 [2026-12-01]"
    )
    lessons_path.write_bytes(raw_content.encode("utf-8"))
    if os.name != "nt":
        os.chmod(lessons_path, 0o644)

    s1 = _session(tmp_path, "s1", [_event("user", "更新条目", "2026-12-17T10:00:00+08:00")])
    plan = _plan(data, memory, [_source(s1, cwd=repo)])
    build_batch_prompt(plan, 0)
    settle_batch(
        plan,
        0,
        _reply(
            ["格式与条目校验"],
            [
                {
                    "action": "replace",
                    "kind": "lesson",
                    "project": "R1",
                    "line": 1,
                    "old_text": "# 项目踩坑经验",
                    "new_text": "试图改标题",
                    "refs": ["S1#1"],
                    "reason": "改标题",
                },
                {
                    "action": "replace",
                    "kind": "lesson",
                    "project": "R1",
                    "line": 2,
                    "old_text": "",
                    "new_text": "试图改空行",
                    "refs": ["S1#1"],
                    "reason": "改空行",
                },
                {
                    "action": "replace",
                    "kind": "lesson",
                    "project": "R1",
                    "line": 3,
                    "old_text": "说明段：不是条目。",
                    "new_text": "试图改说明段",
                    "refs": ["S1#1"],
                    "reason": "改说明段",
                },
                {
                    "action": "replace",
                    "kind": "lesson",
                    "project": "R1",
                    "line": 5,
                    "old_text": "- 代码块里的伪条目",
                    "new_text": "试图改代码块内条目",
                    "refs": ["S1#1"],
                    "reason": "改代码块",
                },
                {
                    "action": "replace",
                    "kind": "lesson",
                    "project": "R1",
                    "line": 7,
                    "old_text": "- 真正的旧条目 [2026-12-01]",
                    "new_text": "更新后的真正条目",
                    "refs": ["S1#1"],
                    "reason": "合法替换",
                },
            ],
        ),
    )
    res = finish(plan, now=WHEN)
    rec = _run_record(data, res)
    assert len(rec["applied"]) == 1
    assert rec["applied"][0]["old_text"] == "- 真正的旧条目 [2026-12-01]"
    assert len(rec["unapplied"]) == 4
    assert all(u["reject_reason"] == "只能替换以 - 开头的经验条目行" for u in rec["unapplied"])

    after_bytes = lessons_path.read_bytes()
    expected_bytes = (
        "# 项目踩坑经验\r\n"
        "\r\n"
        "说明段：不是条目。\r\n"
        "```markdown\r\n"
        "- 代码块里的伪条目\r\n"
        "```\r\n"
        "- 更新后的真正条目（出处：PR #7） [2026-12-17]"
    ).encode()
    assert after_bytes == expected_bytes
    if os.name != "nt":
        assert stat.S_IMODE(lessons_path.lstat().st_mode) == 0o644


def test_lesson_requires_sources_seen_in_project_sessions(
    tmp_path: Path, data: Path, memory: Path
) -> None:
    repo = _init_repo(tmp_path / "src-repo")
    lessons_path = repo / "docs" / "lessons.md"
    lessons_path.parent.mkdir()
    lessons_path.write_text(
        "# 项目踩坑经验\n\n"
        "- 现象：旧坑 A（出处：PR #3） [2026-12-01]\n"
        "- 现象：旧坑 B（出处：PR #4） [2026-12-01]\n"
        "- 旧格式条目：没有出处 [2026-11-01]\n"
        "- 手写条目，没有日期也没有出处\n",
        encoding="utf-8",
    )
    s1 = _session(
        tmp_path,
        "s1",
        [
            _event("user", "Windows 上测试又挂了，看看 main.py", "2026-12-17T10:00:00+08:00"),
            _event(
                "assistant",
                "在分支 t3/fix-binary 上查明：Windows 的 os.open 默认文本模式，加 O_BINARY 后解决。"
                "已开 PR 683，CI 见 https://github.com/o/r/pull/684，另见 #685。",
                "2026-12-17T10:01:00+08:00",
            ),
        ],
    )
    plan = _plan(data, memory, [_source(s1, cwd=repo)])
    prompt = build_batch_prompt(plan, 0)
    assert "拿不准就不写" in prompt
    assert "机制已兜住" in prompt and "不是仓库的坑" in prompt
    assert "sources 必填" in prompt
    assert "S1#1" in prompt and "claude" in prompt  # service labels the model must not cite
    lesson: dict[str, object] = {
        "action": "add",
        "kind": "lesson",
        "project": "R1",
        "refs": ["S1#2"],
    }
    rejected: list[tuple[list[str], str]] = [
        ([], "lesson 需要 1～3 个出处（PR 号或分支名）"),
        (["#99"], "出处在该项目的会话里找不到：#99"),
        (["#1"], "出处在该项目的会话里找不到：#1"),
        (["USER"], "出处只能是 PR 号或含 / 的分支名：USER"),
        (["S1"], "出处只能是 PR 号或含 / 的分支名：S1"),
        (["claude"], "出处只能是 PR 号或含 / 的分支名：claude"),
        (["main"], "出处只能是 PR 号或含 / 的分支名：main"),
        (["a"], "出处只能是 PR 号或含 / 的分支名：a"),
        (["fix-binary"], "出处只能是 PR 号或含 / 的分支名：fix-binary"),
        (["t3/fix"], "出处在该项目的会话里找不到：t3/fix"),
        (["no such"], "出处只能是 PR 号或含 / 的分支名：no such"),
    ]
    ops: list[dict[str, object]] = [
        {**lesson, "sources": sources, "new_text": f"被拒条目 {i}", "reason": "看不到"}
        for i, (sources, _reason) in enumerate(rejected)
    ]
    accepted: list[dict[str, object]] = [
        {
            **lesson,
            "sources": ["#7"],
            "new_text": "现象：旧坑 A（出处：PR #7）",
            "reason": "正文相同只是出处不同",
        },
        {
            **lesson,
            "sources": ["t3/fix-binary", "PR #7"],
            "new_text": "现象：Windows 写文件多出 CR；原因：os.open 默认文本模式；"
            "避免方法：加 O_BINARY；适用范围：Windows（出处：模型自带）",
            "reason": "可推广的平台坑",
        },
        {
            **lesson,
            "sources": ["#683", "PR 684", "https://github.com/o/r/pull/685"],
            "new_text": "三种 PR 写法都认",
            "reason": "PR 写法归一",
        },
        {
            "action": "replace",
            "kind": "lesson",
            "project": "R1",
            "line": 4,
            "old_text": "- 现象：旧坑 B（出处：PR #4） [2026-12-01]",
            "sources": ["#4", "#7"],
            "new_text": "现象：旧坑 B，补充 Windows 也会发生",
            "refs": ["S1#2"],
            "reason": "合并更新，保留原出处",
        },
        {
            "action": "replace",
            "kind": "lesson",
            "project": "R1",
            "line": 5,
            "old_text": "- 旧格式条目：没有出处 [2026-11-01]",
            "sources": ["#683"],
            "new_text": "旧格式条目：补上出处",
            "refs": ["S1#2"],
            "reason": "旧格式行补出处",
        },
        {
            "action": "replace",
            "kind": "lesson",
            "project": "R1",
            "line": 6,
            "old_text": "- 手写条目，没有日期也没有出处",
            "sources": ["t3/fix-binary"],
            "new_text": "手写条目，改写后带日期和出处",
            "refs": ["S1#2"],
            "reason": "手写行可替换",
        },
    ]
    ops += accepted
    settle_batch(plan, 0, _reply(["记经验"], ops))
    res = finish(plan, now=WHEN)
    content = lessons_path.read_text(encoding="utf-8")
    assert (
        "- 现象：Windows 写文件多出 CR；原因：os.open 默认文本模式；避免方法：加 O_BINARY；"
        f"适用范围：Windows（出处：分支 t3/fix-binary、PR #7） [{DAY}]"
    ) in content
    assert f"- 三种 PR 写法都认（出处：PR #683、PR #684、PR #685） [{DAY}]" in content
    assert f"- 现象：旧坑 B，补充 Windows 也会发生（出处：PR #4、PR #7） [{DAY}]" in content
    assert f"- 旧格式条目：补上出处（出处：PR #683） [{DAY}]" in content
    assert f"- 手写条目，改写后带日期和出处（出处：分支 t3/fix-binary） [{DAY}]" in content
    assert "没有出处" not in content and "被拒条目" not in content and "模型自带" not in content
    rec = _run_record(data, res)
    reasons = [u["reject_reason"] for u in rec["unapplied"]]
    assert reasons == [reason for _sources, reason in rejected] + ["已有相同内容"]


def test_lesson_cannot_rest_only_on_t3_relays(tmp_path: Path, data: Path, memory: Path) -> None:
    repo = _init_repo(tmp_path / "relay-repo")
    s1 = _session(
        tmp_path,
        "s1",
        [
            _event("user", "看看评审结果", "2026-12-17T10:00:00+08:00"),
            _event(
                "user",
                "Delegated task node:delegated-task:abc (评审 #7) in child thread "
                "thread:delegated-task:abc [completed]:\n评审员推测并发写入可能丢数据",
                "2026-12-17T10:01:00+08:00",
            ),
            _event(
                "assistant",
                "实测复现：macOS WKWebView 输入法回车时 keyCode 为 229，已加判断解决",
                "2026-12-17T10:02:00+08:00",
            ),
        ],
    )
    plan = _plan(data, memory, [_source(s1, cwd=repo)])
    prompt = build_batch_prompt(plan, 0)
    assert "[S1#2 AGENT" in prompt and "〔T3 子任务回执，不是用户原话〕" in prompt
    lesson = {"action": "add", "kind": "lesson", "project": "R1"}
    settle_batch(
        plan,
        0,
        _reply(
            ["评审与修复"],
            [
                {**lesson, "refs": ["S1#2"], "new_text": "并发写入可能丢数据", "reason": "推测"},
                {
                    **lesson,
                    "refs": ["S1#2", "S1#3"],
                    "new_text": "现象：中文输入法回车误提交；原因：WKWebView 组字时 keyCode 为 229；"
                    "避免方法：先判断 229；适用范围：macOS 托盘输入框",
                    "reason": "实测复现并解决",
                },
            ],
        ),
    )
    res = finish(plan, now=WHEN)
    content = (repo / "docs" / "lessons.md").read_text(encoding="utf-8")
    assert "keyCode 为 229" in content
    assert "丢数据" not in content
    rec = _run_record(data, res)
    assert [u["reject_reason"] for u in rec["unapplied"]] == ["只引用了不是用户原话的转述块"]


def test_lesson_sources_accept_names_written_against_chinese_text() -> None:
    from agentnave.dream_repo_lessons import lesson_sources

    texts = [
        "看#683的改动，见PR 684，合并PR#685；分支t3/x修复了，详见 https://github.com/o/r/pull/686/files"
    ]
    labels, problem = lesson_sources(["#683", "PR 684", "#685"], texts)
    assert problem is None and labels == ["PR #683", "PR #684", "PR #685"]
    labels, problem = lesson_sources(["t3/x", "https://github.com/o/r/pull/686/files"], texts)
    assert problem is None and labels == ["分支 t3/x", "PR #686"]


def test_repo_lessons_off_never_reads_prompts_or_writes_repositories(
    tmp_path: Path, data: Path, memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path / "off-repo")
    (repo / "docs").mkdir()
    lessons_path = repo / "docs" / "lessons.md"
    lessons_path.write_text("# 项目踩坑经验\n\n- 旧坑：现象 A [2026-12-01]\n", encoding="utf-8")
    before = lessons_path.read_bytes()

    def _no_repo_read(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("repository context must not be read while repo_lessons is off")

    monkeypatch.setattr("agentnave.general_dream.resolve_batch_projects", _no_repo_read)
    monkeypatch.setattr("agentnave.general_dream.read_repo_lessons", _no_repo_read)
    monkeypatch.setattr("agentnave.general_dream.write_repo_lessons", _no_repo_read)

    s1 = _session(tmp_path, "s1", [_event("user", "修了一个缓存坑", "2026-12-17T10:00:00+08:00")])
    plan = _plan(data, memory, [_source(s1, cwd=repo)], repo_lessons=False)
    prompt = build_batch_prompt(plan, 0)
    assert "<repo_projects>" not in prompt
    assert "lesson" not in prompt
    assert "off-repo" not in prompt

    settle_batch(
        plan,
        0,
        _reply(
            ["修缓存"],
            [
                {
                    "action": "add",
                    "kind": "lesson",
                    "project": "R1",
                    "refs": ["S1#1"],
                    "new_text": "现象：构建命中旧缓存；原因：未清 dist；避免方法：构建前清理",
                    "reason": "模型仍然输出了 lesson",
                },
                {
                    "action": "add",
                    "kind": "fact",
                    "page": "work.md",
                    "refs": ["S1#1"],
                    "new_text": "在做缓存相关的修复",
                    "reason": "普通记忆照常写",
                },
            ],
        ),
    )
    res = finish(plan, now=WHEN)

    assert lessons_path.read_bytes() == before
    assert "在做缓存相关的修复" in (memory / "work.md").read_text(encoding="utf-8")
    rec = _run_record(data, res)
    assert [(u["kind"], u["reject_reason"]) for u in rec["unapplied"]] == [
        ("lesson", "未开启补写项目踩坑经验")
    ]
    assert all(not str(a["page"]).startswith("repo:") for a in rec["applied"])
    assert all(not str(f["file"]).startswith("repo:") for f in rec["files"])


def test_repo_lessons_defaults_off(tmp_path: Path, data: Path, memory: Path) -> None:
    repo = _init_repo(tmp_path / "default-repo")
    s1 = _session(tmp_path, "s1", [_event("user", "修了一个坑", "2026-12-17T10:00:00+08:00")])
    plan = prepare(
        data_root=data,
        day=DAY,
        memory_root=memory,
        sources=[_source(s1, cwd=repo)],
        window_start=WINDOW,
        # The packaged dream Skill goes into every real prompt, so it must not name the kind.
        skill=(Path(__file__).parents[1] / "skills/agn-dream/SKILL.md").read_text("utf-8"),
        now=WHEN,
    )
    assert plan.repo_lessons is False
    prompt = build_batch_prompt(plan, 0)
    finish(plan, now=WHEN)
    assert "<repo_projects>" not in prompt and "lesson" not in prompt


def test_repo_lesson_rejects_source_only_present_in_prior_context(
    tmp_path: Path, data: Path, memory: Path
) -> None:
    repo = _init_repo(tmp_path / "ctx-lesson-repo")
    # Run 1 advances watermark across 3 turns; only the oldest (1st of 3 prior exchanges) mentions PR #777.
    path = _session(
        tmp_path,
        "ctx-s1",
        [
            _event("user", "之前 PR #777 修过构建缓存", "2026-12-17T09:00:00+08:00"),
            _event("assistant", "记下了", "2026-12-17T09:01:00+08:00"),
            _event("user", "第二问", "2026-12-17T09:02:00+08:00"),
            _event("assistant", "第二答", "2026-12-17T09:03:00+08:00"),
            _event("user", "第三问", "2026-12-17T09:04:00+08:00"),
            _event("assistant", "第三答", "2026-12-17T09:05:00+08:00"),
        ],
    )
    plan1 = _plan(data, memory, [_source(path, cwd=repo)])
    build_batch_prompt(plan1, 0)
    settle_batch(plan1, 0, _reply(["第一轮"], []))
    finish(plan1, now=WHEN)

    # Append a new turn that does NOT mention PR #777; PR #777 only appears in CONTEXT.
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_event("user", "新问题已解决", "2026-12-17T10:00:00+08:00")) + "\n")
    plan2 = _plan(data, memory, [_source(path, cwd=repo)])
    prompt = build_batch_prompt(plan2, 0)
    assert "PR #777" in prompt
    settle_batch(
        plan2,
        0,
        json.dumps(
            {
                "digests": [{"source": "S1", "summary": "第二轮"}],
                "ops": [
                    {
                        "action": "add",
                        "kind": "lesson",
                        "project": "R1",
                        "refs": ["S1#1"],
                        "sources": ["#777"],
                        "new_text": "现象：缓存失效；原因：旧逻辑；避免方法：清理缓存",
                        "reason": "借用前情里的 PR 号",
                    }
                ],
            },
            ensure_ascii=False,
        ),
    )
    res = finish(plan2, now=WHEN)
    assert not (repo / "docs" / "lessons.md").exists()
    rec = _run_record(data, res)
    assert len(rec["unapplied"]) == 1
    assert "出处" in rec["unapplied"][0]["reject_reason"]


def test_repo_lessons_english_prompt_creation_and_rejections(
    tmp_path: Path, data: Path, memory: Path
) -> None:
    import re

    from agentnave.dream_repo_lessons import LESSONS_HEADER_EN, strip_lesson_source

    cjk = re.compile(r"[\u3400-\u9fff：（）「」、。！？]")
    repo = _init_repo(tmp_path / "en-lesson-repo")
    s1 = _session(
        tmp_path,
        "en-l1",
        [
            {
                "type": "user",
                "timestamp": "2026-12-17T10:00:00+08:00",
                "message": {
                    "role": "user",
                    "content": "PR #677 on branch fix/cache-hit solved stale dist cache in CI.",
                },
            }
        ],
    )
    plan = prepare(
        data_root=data,
        day=DAY,
        memory_root=memory,
        sources=[_source(s1, cwd=repo)],
        window_start=WINDOW,
        repo_lessons=True,
        lang="en",
        now=WHEN,
    )
    prompt = build_batch_prompt(plan, 0)
    assert "## Git repositories in this batch" in prompt
    assert "<repo_projects>" in prompt
    prompt_without_memory = re.sub(r"<memory>.*?</memory>", "", prompt, flags=re.S)
    assert not cjk.search(prompt_without_memory), "unexpected CJK in English repo lessons prompt"

    settle_batch(
        plan,
        0,
        json.dumps(
            {
                "digests": [{"source": "S1", "summary": "Fixed stale dist cache in PR #677."}],
                "ops": [
                    {
                        "action": "add",
                        "kind": "lesson",
                        "project": "R1",
                        "refs": ["S1#1"],
                        "sources": ["#677", "fix/cache-hit"],
                        "new_text": "Clean dist before building in CI to avoid stale cache hits.",
                        "reason": "Verified real CI pitfall",
                    },
                    {
                        "action": "add",
                        "kind": "lesson",
                        "project": "R1",
                        "refs": ["S1#1"],
                        "sources": ["#999"],
                        "new_text": "Unverified pitfall citing missing PR.",
                        "reason": "Should be rejected with English reason",
                    },
                ],
            }
        ),
    )
    res = finish(plan, now=WHEN)
    assert res.status == "completed"
    assert not cjk.search(res.summary), f"unexpected CJK in English summary: {res.summary}"

    lessons_text = (repo / "docs" / "lessons.md").read_text(encoding="utf-8")
    assert lessons_text.startswith(LESSONS_HEADER_EN)
    assert "(source: PR #677, branch fix/cache-hit)" in lessons_text
    assert not cjk.search(lessons_text), (
        f"unexpected CJK in English docs/lessons.md: {lessons_text}"
    )

    assert (
        strip_lesson_source("Pitfall body (source: PR #677, branch fix/cache-hit)")
        == "Pitfall body"
    )
    assert strip_lesson_source("坑正文（出处：PR #677）") == "坑正文"

    rec = _run_record(data, res)
    assert len(rec["unapplied"]) == 1
    assert "Source not found" in rec["unapplied"][0]["reject_reason"]
    assert not cjk.search(rec["unapplied"][0]["reject_reason"])
