"""The durable message and transport contracts shared with the tray."""

from __future__ import annotations

import json
import random
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, cast

import pytest

from agentnave.db import Database
from agentnave.store import (
    Conversation,
    EntryRecord,
    RoundRecord,
    SeatRecord,
    SeatRunRecord,
    TaskRecord,
)
from agentnave.transport.artifacts import (
    IsolationFacts,
    IsolationObservation,
    artifact_row,
    file_conflicts,
)
from agentnave.transport.history import Source
from agentnave.transport.packer import Body, Snapshots, measure, pack
from agentnave.transport.read_api import (
    _PIECE_TOKENS,  # pyright: ignore[reportPrivateUsage]
    HistoryQuery,
    _ref_pieces,  # pyright: ignore[reportPrivateUsage]
    query_history,
)
from agentnave.transport.references import check_version, extract, parse_reference
from agentnave.transport.search import search_sources
from agentnave.transport.sections import index_message, wait_summary
from agentnave.views import snapshot


def _entry(text: str, *, seat: str | None = None) -> EntryRecord:
    return EntryRecord(round=1, kind="answer" if seat else "host", seat=seat, text=text, time="now")


def test_frozen_sections_cover_middle_and_never_split_fences() -> None:
    text = (
        "## 交付头\r\n- **结论**：已通过\r\n- **产物**：`src/a.py`\r\n\r\n"
        "## 中段\r\n```python\r\n# embedded heading\r\nERROR inside fence\r\n```\r\n"
        "middle evidence src/a.py:23\r\n\r\nTraceback (most recent call last):\r\nFAILED\r\n"
        "## Later\r\nlast line"
    )
    index = index_message(text, capture_incomplete=True)
    assert index.head_source == "author"
    assert index.card == {"conclusion": "已通过", "artifacts": "`src/a.py`"}
    assert [item["heading"] for item in index.sections] == [
        "交付头",
        "中段",
        "Diagnostics",
        "Later",
    ]
    assert "".join(extract(text, index, s["section_id"])[2] for s in index.sections) == text
    assert index.sections[1]["refs"] == ["src/a.py:23"]
    assert extract(text, index, "L10-10")[2] == "middle evidence src/a.py:23\r\n"
    assert index.capture_incomplete
    check_version(parse_reference(f"c:e:0#s2@{index.content_sha[:8]}"), index)
    with pytest.raises(ValueError, match="Version mismatch"):
        check_version(parse_reference("c:e:0@00000000"), index)


def test_wait_summary_reads_the_whole_explicit_opening_section() -> None:
    summary = (
        "改动已完成。\n\n验证：12 项通过。\n\n### 剩余风险\n实机尚未验证。\n\n"
        "```markdown\n## 围栏里的标题\n```\n\n#### 阻塞\n等测试账号。\n\n### 待决定\n何时上线？"
    )
    text = f"\n## Delivery Summary ##\n{summary}\n\n# Evidence\nraw"
    assert wait_summary(text.replace("\n", "\r\n")) == ("author", summary)

    source, truncated = wait_summary("## Summary\n" + "verified " * 200 + "\n## Evidence\nraw")
    assert source == "author"
    assert len(truncated) <= 1200 and truncated.endswith("verified…")


def test_wait_summary_labels_a_regular_heading_as_derived() -> None:
    body = "## 现象\n\n第一次启动较慢。\n日志有两行。\n\n第二段。\n\n## 证据\n" + "日志" * 400
    assert wait_summary(body) == ("derived", "第一次启动较慢。\n日志有两行。")
    assert wait_summary("第一段。\n\n## Summary\n后面的摘要。") == ("derived", "第一段。")
    assert index_message(body).head_source == "author"  # Legacy compact-head classification.


def test_v5_history_is_lazy_and_entry_rewrites_keep_matching_section_rows(tmp_path: Path) -> None:
    body = "## Head\noriginal\n\n## Evidence\nthis has been preserved"
    original = Conversation(id="saved", title="saved", kind="show", entries=[_entry(body)])
    db = Database(tmp_path)
    db.save(None, original, None)
    db.close()
    with sqlite3.connect(db.path) as con:
        con.execute("DROP TABLE message_sections")
        con.execute("PRAGMA user_version = 5")
        old_body = con.execute("SELECT body FROM entries").fetchone()[0]
    try:
        sources = list(db.public_sources("saved"))
        assert [source.text for source in sources] == [body]
        index = db.message_index(*sources[0][:3])
        assert extract(body, index, "s2")[2] == "## Evidence\nthis has been preserved"
        with sqlite3.connect(db.path) as con:
            assert con.execute("PRAGMA user_version").fetchone()[0] == 6
            assert con.execute("SELECT body FROM entries").fetchone()[0] == old_body
            assert con.execute("SELECT count(*) FROM message_sections").fetchone()[0] == 0
        rewrite = original.model_copy(update={"entries": [_entry(body + "!"), _entry("second")]})
        db.save(original, rewrite, None)
        again = rewrite.model_copy(
            update={"entries": [_entry("changed at first position"), _entry("second")]}
        )
        db.save(rewrite, again, None)
        with sqlite3.connect(db.path) as con:
            rows = con.execute(
                "SELECT message_id, content_sha FROM message_sections ORDER BY message_id"
            ).fetchall()
            assert rows == [
                ("saved:e:0", index_message("changed at first position").content_sha),
                ("saved:e:1", index_message("second").content_sha),
            ]
            con.execute("PRAGMA foreign_keys = ON")
            con.execute("DELETE FROM conversations WHERE id = 'saved'")
            assert con.execute("SELECT count(*) FROM message_sections").fetchone()[0] == 0
    finally:
        db.close()


def test_preview_locates_all_long_body_fields_in_authority_rows(tmp_path: Path) -> None:
    body = "opening line\n" + ("section with words\n" * 300)
    task = TaskRecord(
        id="t",
        provider="claude",
        model="m",
        cwd=str(tmp_path),
        prompt=body,
        status="succeeded",
        output="x" * 4096,
        time="now",
    )
    private = SeatRunRecord(
        seat_id="b",
        status="succeeded",
        output=body,
        instruction=body,
        review="private",
        committed=True,
    )
    public = SeatRunRecord(seat_id="a", status="succeeded", output=body, committed=True)
    history = Conversation(
        id="m",
        title="meeting",
        kind="show",
        seats=[SeatRecord(id=seat, provider="claude", cwd=str(tmp_path)) for seat in ("a", "b")],
        rounds=[
            RoundRecord(
                id="1", number=1, order="parallel", status="finished", seats=[public, private]
            )
        ],
        entries=[_entry(body, seat="a")],
    )
    tasks = Conversation(id="c", title="task", kind="task", tasks=[task])
    projected = cast(dict[str, Any], snapshot(tasks)["director"])["tasks"][0]
    assert projected["output"] == "x" * 4096 and "output_locator" not in projected
    assert projected["prompt_truncated"] and projected["prompt_chars"] == len(body)
    assert projected["prompt_locator"] == {"kind": "task", "task_id": "t", "field": "prompt"}
    view = snapshot(history)
    director = cast(dict[str, Any], view["director"])
    assert view["version"] == 1
    message = director["messages"][0]
    assert message["truncated"] and message["full_chars"] == len(body)
    assert 0 < len(message["text"]) <= 4096 and message["text"].endswith("\n")
    assert body.startswith(message["text"])
    assert message["body_locator"] == {"kind": "entry", "position": 0}
    for key, field in (("private_messages", "output"), ("instructions", "instruction")):
        assert director[key][0]["body_locator"] == {
            "kind": "seat",
            "round": 1,
            "seat_id": "b",
            "field": field,
        }
    assert director["round"]["seats"][0]["output_locator"] == message["body_locator"]
    assert (
        director["round"]["seats"][1]["instruction_locator"]
        == director["instructions"][0]["body_locator"]
    )
    db = Database(tmp_path)
    try:
        db.save(None, history, None)
        assert db.load("m")[0].rounds[0].seats[0].output == body
        with sqlite3.connect(db.path) as con:
            stored = json.loads(con.execute("SELECT body FROM rounds WHERE id = '1'").fetchone()[0])
            assert "output" not in stored["seats"][0]
            assert stored["seats"][1]["output"] == body
    finally:
        db.close()


def test_budget_reserves_metadata_and_prioritizes_blockers_with_repeatable_sections() -> None:
    huge = "## Summary\nBlocker: blocked\n" + "\n".join(
        f"## Section {i}\n{('字' * 40)}" for i in range(800)
    )
    rows: list[dict[str, object]] = [
        {"invocation_id": "big", "status": "blocked", "output": huge, "capture_incomplete": True},
        {"invocation_id": "small", "status": "succeeded", "output": "done"},
    ]
    overflow = pack(
        rows, [Body(rows[0], "output", priority=True), Body(rows[1], "output")], max_chars=600
    )
    assert measure(rows)[0] <= 600
    assert rows[0]["delivered"] == "head" and rows[0]["capture_incomplete"]
    assert "output" not in rows[0]
    assert rows[1]["output"] == "done"
    snapshots = Snapshots()
    token = snapshots.put("owner", overflow)
    with pytest.raises(ValueError, match="Unknown or expired"):
        snapshots.page("someone-else", token)
    first, arg = snapshots.page("owner", token)
    assert snapshots.page("owner", token) == (first, arg)
    sections: set[object] = set()
    while True:
        for item in first:
            for section in cast(list[dict[str, object]], item.get("toc", [])):
                sections.add(section["section_id"])
        if arg is None:
            break
        first, arg = snapshots.page("owner", arg)
    assert len(sections) == 801


def test_pending_wait_survives_history_snapshot_pressure() -> None:
    snapshots = Snapshots()
    cursor = snapshots.put("wait:chat", [{"note": "pending"}], pending=True)
    for _ in range(40):
        snapshots.put("history:chat", [{"index": 1}])
    assert not snapshots.restart_safe()
    assert snapshots.page("wait:chat", cursor) == ([{"note": "pending"}], None)
    snapshots.received(cursor)
    assert snapshots.restart_safe()


def test_conflicts_are_scoped_to_parallel_isolation_and_repository() -> None:
    facts: IsolationFacts = {
        "summary_status": "complete",
        "changed_files_from_base": ["a.py"],
        "head_oid": "head",
        "branch": "branch",
        "uncommitted": True,
        "truncated": False,
    }
    observed = [
        IsolationObservation("first", "ws", "repo", "1", facts),
        IsolationObservation("second", "ws", "repo", "2", facts),
        IsolationObservation("other-ws", "other", "repo", "3", facts),
        IsolationObservation("other-repo", "ws", "another", "4", facts),
    ]
    assert file_conflicts(observed) == [{"path": "a.py", "invocation_ids": ["first", "second"]}]


def test_file_conflict_dedup_rolls_back_beyond_five_and_separates_repos() -> None:
    from agentnave.transport.artifacts import FileConflict, FileConflictDedup

    dedup = FileConflictDedup()
    scope_a = ("ws-1", "/repo-a")
    scope_b = ("ws-1", "/repo-b")

    # D1: 10 conflicts recorded under receipt_id=101, then page-1 budget drops all conflict notice.
    ten: list[FileConflict] = [
        {"path": f"file_{i:02d}.py", "invocation_ids": ["inv-1", "inv-2"]} for i in range(10)
    ]
    first = dedup.filter_new({scope_a}, {scope_a: ten}, receipt_id=101)
    assert len(first) == 10
    dedup.finish_delivery(101, delivered=False)
    # Even if the first 5 disappeared before the next wait, items 6..10 must still report.
    tail = ten[5:]
    second = dedup.filter_new({scope_a}, {scope_a: tail}, receipt_id=102)
    assert second == tail
    dedup.finish_delivery(102, delivered=True)
    # Once actually delivered, repeating the same tail stays silent.
    assert dedup.filter_new({scope_a}, {scope_a: tail}, receipt_id=103) == []

    # D2: Same workspace, two separate repos editing the same relative path ("README.md").
    readme_a: list[FileConflict] = [{"path": "README.md", "invocation_ids": ["a1", "a2"]}]
    readme_b: list[FileConflict] = [{"path": "README.md", "invocation_ids": ["b1", "b2"]}]
    both = dedup.filter_new(
        {scope_a, scope_b}, {scope_a: readme_a, scope_b: readme_b}, receipt_id=201
    )
    assert both == [*readme_a, *readme_b]
    dedup.finish_delivery(201, delivered=True)
    # Unchanged across both repos -> silent.
    assert (
        dedup.filter_new({scope_a, scope_b}, {scope_a: readme_a, scope_b: readme_b}, receipt_id=202)
        == []
    )
    # New third invocation joins README.md in repo-a only -> repo-a re-alerts without repo-b collision.
    readme_a_new: list[FileConflict] = [{"path": "README.md", "invocation_ids": ["a1", "a2", "a3"]}]
    retriggered = dedup.filter_new(
        {scope_a, scope_b}, {scope_a: readme_a_new, scope_b: readme_b}, receipt_id=203
    )
    assert retriggered == readme_a_new


def test_snapshots_report_missing_manager_session_id_without_leaking_across_bosses() -> None:
    snapshots = Snapshots()
    token = snapshots.put("wait:s-boss-a", [{"message_id": "c:e:0"}])
    with pytest.raises(ValueError, match="manager_session_id"):
        snapshots.page("wait:", token)
    with pytest.raises(ValueError, match="Unknown or expired"):
        snapshots.page("wait:s-boss-b", token)
    with pytest.raises(ValueError, match="Unknown or expired"):
        snapshots.page("history:", token)
    assert snapshots.page("wait:s-boss-a", token)[0] == [{"message_id": "c:e:0"}]


def test_artifact_row_skips_unc_paths_and_search_respects_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = tmp_path / "ok.txt"
    local.write_text("ok", encoding="utf-8")
    body = "## 交付头\n- **产物**：`\\\\attacker\\share\\secret.txt`, `//remote/share/x.py`, `ok.txt`\n"
    index = index_message(body)
    checked: list[str] = []
    real_exists = Path.exists

    def tracked_exists(self: Path) -> bool:
        checked.append(str(self))
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", tracked_exists)
    row = artifact_row(
        Source("c:e:0", body, False, "answer", "succeeded", 1), index, str(tmp_path), None
    )
    assert row is not None
    by_path = {
        str(item["path"]): item["exists"]
        for item in cast(list[dict[str, object]], row["artifacts"])
    }
    assert by_path["ok.txt"] is True
    assert by_path["\\\\attacker\\share\\secret.txt"] is None
    assert by_path["//remote/share/x.py"] is None
    assert all("attacker" not in path and "remote" not in path for path in checked)

    sources = [Source("c:e:0", "match here\n", False, "answer", "succeeded", 1)]
    with pytest.raises(ValueError, match="timed out"):
        search_sources(
            sources,
            lambda _k, text, _p: index_message(text),
            "match",
            None,
            regex=False,
            limit=5,
            deadline_seconds=-1.0,
        )


def test_ref_pieces_split_at_lines_and_cut_only_an_overlong_line() -> None:
    lines = [f"line {n:04} " + "x" * 90 + "\n" for n in range(400)]
    text = "".join(lines[:300]) + "中" * 9000 + "\n" + "".join(lines[300:]) + "tail"
    item: dict[str, object] = {
        "message_id": "c:t:1",
        "conversation_id": "c",
        "kind": "task",
        "status": "succeeded",
        "line_start": 5,
        "line_end": 5 + len(text.splitlines()) - 1,
        "content_sha": "abc",
        "capture_incomplete": True,
        "text": text,
    }
    assert _ref_pieces(item | {"text": "small\n"}) == [item | {"text": "small\n"}]
    pieces = _ref_pieces(item)
    assert len(pieces) > 3
    assert "".join(cast(str, piece["text"]) for piece in pieces) == text
    assert all(measure(piece["text"])[1] <= _PIECE_TOKENS + 2 for piece in pieces)
    assert pieces[0]["line_start"] == 5 and pieces[-1]["line_end"] == item["line_end"]
    for number, piece in enumerate(pieces, 1):
        assert piece["part"] == number and piece["parts"] == len(pieces)
        assert piece["content_sha"] == "abc" and piece["capture_incomplete"] is True
        body = cast(str, piece["text"])
        first, last = cast(int, piece["line_start"]), cast(int, piece["line_end"])
        assert text.splitlines(keepends=True)[first - 5 : last - 4] == body.splitlines(
            keepends=True
        ) or (first == last and body in text.splitlines(keepends=True)[first - 5])
    # The CJK line is longer than a piece: it is cut, and each cut keeps line 305.
    cut = [piece for piece in pieces if "中" in cast(str, piece["text"])]
    assert len(cut) >= 2 and {(p["line_start"], p["line_end"]) for p in cut} == {(305, 305)}


def test_history_and_forward_authorization_ordering_and_error_priority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from mcp.server.mcpserver.exceptions import ToolError

    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager
    from agentnave.mcp_recommend import forwarded_decision_brief

    def _no_host_session(_host: object) -> None:
        return None

    monkeypatch.setattr("agentnave.conversations_store.host_session_id", _no_host_session)
    conv = Conversations(InvocationManager(), root=tmp_path)
    db = conv.db
    ws_main = conv.reading_workspace("ws-main")
    assert ws_main is not None

    def _seed(cid: str, manager_session: str | None, created: str, output: str) -> str:
        task_id = f"inv-{cid}"
        state = Conversation(
            id=cid,
            kind="task",
            title=cid,
            created=created,
            manager_session=manager_session,
            tasks=[
                TaskRecord(
                    id=task_id,
                    provider="claude",
                    model="sonnet",
                    cwd="/tmp",
                    time=created,
                    prompt="p",
                    output=output,
                    status="succeeded",
                )
            ],
        )
        db.save(None, state, None)
        return f"{cid}:t:{task_id}"

    ref_b = _seed("conv-b", ws_main, "2026-01-01T00:00:00Z", "body-b")
    body = "## Summary\nConclusion: body-a\n\n### Risks\ndetail-below-the-legacy-card\n"
    ref_a = _seed("conv-a", ws_main, "2026-01-02T00:00:00Z", body)
    ref_direct = _seed("conv-0", "ws-src", "2026-01-03T00:00:00Z", "body-direct")
    ref_hop2 = _seed("conv-hop2", "ws-hop2", "2026-01-04T00:00:00Z", "body-hop2")
    ref_other = _seed("conv-other", "ws-other", "2026-01-05T00:00:00Z", "body-other")
    ref_orphan = _seed("conv-orphan", None, "2026-01-06T00:00:00Z", "body-orphan")

    # Direct handoff ws-src -> ws_main, and ws-hop2 -> ws-src (non-transitive for ws_main).
    with sqlite3.connect(db.path) as conn:
        conn.execute(
            "INSERT INTO workspace_links (source_workspace, target_boss, target_workspace, claimed_at) "
            "VALUES ('ws-src', ?, ?, '2026-01-03T00:00:00Z'), "
            "('ws-hop2', 'ws-src', 'ws-src', '2026-01-02T00:00:00Z')",
            (ws_main, ws_main),
        )
        conn.commit()

    def _q(
        *,
        cid: str | None = None,
        mode: str | None = None,
        scope: str = "workspace",
        session: str | None = "ws-main",
        refs: list[str] | None = None,
    ) -> dict[str, object]:
        return query_history(
            conv,
            HistoryQuery(
                conversation_id=cid,
                mode=cast(Any, mode or ("timeline" if refs is not None else "index")),
                scope=cast(Any, scope),
                manager_session_id=session,
                refs=refs,
                query=None,
                file_filter=None,
                regex=False,
                since_round=0,
                limit=None,
            ),
            Snapshots(),
            "owner",
        )

    # Workspace history requires a known manager_session_id (both range and refs paths).
    with pytest.raises(ValueError, match="Workspace history requires a known manager_session_id"):
        _q(scope="workspace", session=None)
    with pytest.raises(ValueError, match="Workspace history requires a known manager_session_id"):
        _q(scope="workspace", session=None, refs=[ref_a])

    # Workspace range query includes own + direct handoff only, ordered by conversation id (not created).
    listed = cast(list[dict[str, object]], _q()["items"])
    assert [item["message_id"] for item in listed] == [ref_direct, ref_a, ref_b]

    # Explicit refs keep caller order and duplicates, and allow direct handoff.
    got = cast(list[dict[str, object]], _q(refs=[ref_b, ref_direct, ref_b])["items"])
    assert [item["message_id"] for item in got] == [ref_b, ref_direct, ref_b]

    # Non-transitive hop-2 is rejected.
    with pytest.raises(ValueError, match="Unknown or inaccessible message reference"):
        _q(refs=[ref_hop2])

    # A later malformed ref must not override an earlier ref's authorization error.
    with pytest.raises(ValueError, match="Unknown or inaccessible message reference"):
        _q(refs=["conv-missing:t:1", "not-a-valid-ref"])

    # Missing key vs owner=None vs owned conversation when manager_session_id is omitted.
    orphan = cast(
        list[dict[str, object]],
        _q(cid="conv-orphan", scope="conversation", session=None, refs=[ref_orphan])["items"],
    )
    assert [item["text"] for item in orphan] == ["body-orphan"]
    with pytest.raises(ValueError, match="belongs to a workspace; pass manager_session_id"):
        _q(cid="conv-other", scope="conversation", session=None)
    with pytest.raises(ValueError, match="Unknown or inaccessible conversation_id"):
        _q(cid="conv-missing", scope="conversation", session=None)
    with pytest.raises(ValueError, match="belongs to a workspace; pass manager_session_id"):
        _q(cid=None, scope="conversation", session=None, refs=[ref_other])
    with pytest.raises(ValueError, match="Unknown or inaccessible message reference"):
        _q(cid=None, scope="conversation", session=None, refs=["conv-missing:t:1"])

    # forwarded_decision_brief allows direct handoff and preserves first-error priority over later bad refs.
    ctx = cast(
        Any,
        SimpleNamespace(
            request_context=SimpleNamespace(lifespan_context=SimpleNamespace(conversations=conv))
        ),
    )
    brief = forwarded_decision_brief(ctx, "do work", [ref_direct, ref_a], "ws-main")
    assert "do work" in brief and "body-a" in brief
    assert "detail-below-the-legacy-card" not in brief
    frozen = db.message_index(ref_a, body)
    assert frozen.head_source == "author" and frozen.card == {"conclusion": "body-a"}
    with pytest.raises(ToolError, match="is not in this manager workspace"):
        forwarded_decision_brief(ctx, "do work", [ref_hop2, "not-a-valid-ref"], "ws-main")


# The single pattern refs used before; correct, but quadratic on runs of backslashes.
_ONE_PATTERN_REF = re.compile(r"(?<![\w/])((?:[\w./\\-]+[/\\])?[\w.-]+\.[\w-]+):([1-9]\d*)")


def _refs_of(line: str) -> list[str]:
    return [ref for section in index_message(line).sections for ref in section["refs"]]


@pytest.mark.parametrize(
    ("line", "refs"),
    [
        (r"见 C:\Users\tim\app.py:12", [r"\Users\tim\app.py:12"]),
        (r"\\server\share\a.py:3", [r"\\server\share\a.py:3"]),
        (r"..\src\a.py:3 ./b/c.ts:40", [r"..\src\a.py:3", "./b/c.ts:40"]),
        ("src/a.py:23, src/b.py:4 和 src/a.py:23", ["src/a.py:23", "src/b.py:4"]),
        ("/abs/path/a.py:7", ["/abs/path/a.py:7"]),
        ("/a-b.py:3", ["b.py:3"]),
        ("a.py:12b/c.py:3", ["a.py:12"]),
        ("a.py:1.5/b.py:3", ["a.py:1", "5/b.py:3"]),
        ("foo:12/b.py:3 x.py:0 .py:1 a.:2 https://h.io:80", ["12/b.py:3", "//h.io:80"]),
        ("目录/文件.py:9", ["目录/文件.py:9"]),
    ],
)
def test_refs_of_ordinary_lines(line: str, refs: list[str]) -> None:
    assert _refs_of(line) == refs
    assert list(dict.fromkeys(":".join(ref) for ref in _ONE_PATTERN_REF.findall(line))) == refs


def test_refs_match_the_single_pattern_they_replace() -> None:
    rng = random.Random(20261225)
    pieces = [*"ab_.-/\\:: 105\t\n中", "a.py", ":1", ":12", "\\\\", "../", "C:\\", "src/", "٣"]
    for _ in range(60_000):
        line = "".join(rng.choices(pieces, k=rng.randint(1, 14)))
        expected = dict.fromkeys(f"{p}:{n}" for p, n in _ONE_PATTERN_REF.findall(line))
        assert _refs_of(line) == list(expected), repr(line)


@pytest.mark.parametrize("unit", ["\\", "a\\", "a-", "a.", "a/b.c\\"])
def test_refs_of_a_huge_line_take_no_quadratic_time(unit: str) -> None:
    # 60,000 characters: tens of seconds with the single pattern, milliseconds now. The wide
    # limit only tells those two apart, so a busy machine does not fail it.
    line = (unit * 60_000)[:60_000]
    started = time.perf_counter()
    _refs_of(line + " src/a.py:1")
    assert time.perf_counter() - started < 5
