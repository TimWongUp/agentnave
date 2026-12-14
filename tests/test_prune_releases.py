from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import prune_releases as prune  # noqa: E402


def release(tag: str, identifier: object = None, **flags: object) -> dict[str, object]:
    value: dict[str, object] = {"tag_name": tag, "draft": False, "prerelease": False, **flags}
    value["id"] = identifier if identifier is not None else abs(hash(tag)) % 10**9 + 1
    return value


def tags(releases: list[Mapping[str, object]]) -> list[object]:
    return [item["tag_name"] for item in releases]


def test_keeps_everything_up_to_keep() -> None:
    releases = [release(f"v1.{minor}.0") for minor in range(5)]
    assert prune.select_releases_to_prune(releases) == []


def test_prunes_oldest_by_semver_not_text() -> None:
    releases = [release(f"v1.{minor}.0") for minor in range(1, 12)]
    # Text order would put v1.9.0 above v1.10.0 and v1.11.0.
    assert tags(prune.select_releases_to_prune(releases)) == [
        "v1.6.0",
        "v1.5.0",
        "v1.4.0",
        "v1.3.0",
        "v1.2.0",
        "v1.1.0",
    ]


def test_never_prunes_drafts_prereleases_other_tags_or_protected() -> None:
    releases = [
        *(release(f"v2.{minor}.0") for minor in range(5)),
        release("v1.0.0"),
        release("v1.1.0"),  # the current Latest, though past the newest five
        release("v1.2.0"),  # this run's RELEASE_TAG
        release("v0.9.0", draft=True),
        release("v0.8.0", prerelease=True),
        release("v0.7.0-rc.1"),
        release("v01.2.3"),
        release("nightly"),
        release("v0.6.0", draft=None),
    ]
    pruned = prune.select_releases_to_prune(releases, protected_tags=("v1.1.0", "v1.2.0"))
    # Protected tags past the cut keep their place; the five newest are untouched.
    assert tags(pruned) == ["v1.0.0"]


def test_duplicate_or_missing_ids_are_safe() -> None:
    releases = [
        *(release(f"v3.{minor}.0", minor + 100) for minor in range(5)),
        release("v2.0.0", 7),
        release("v2.0.0", 7),  # pages overlapping while releases change
        {"tag_name": "v1.9.0", "draft": False, "prerelease": False},
        release("v1.8.0", "12"),
        release("v1.7.0", True),
        release("v1.6.0", 9),
    ]
    pruned = prune.select_releases_to_prune(releases)
    assert [(item["tag_name"], item["id"]) for item in pruned] == [("v2.0.0", 7), ("v1.6.0", 9)]


def test_keep_must_be_positive() -> None:
    with pytest.raises(ValueError):
        prune.select_releases_to_prune([], keep=0)
    with pytest.raises(SystemExit):
        prune.main(["--repo", "o/r", "--keep", "0"])


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """A fake `gh` with seven stable releases on two pages; deleting v1.1.0 fails."""
    calls: list[tuple[str, ...]] = []
    pages = [
        [release(f"v1.{minor}.0", minor + 1) for minor in range(4)],
        [release(f"v1.{minor}.0", minor + 1) for minor in range(4, 7)],
    ]
    by_id = {item["id"]: item for page in pages for item in page}

    def gh(*args: str) -> str:
        calls.append(args)
        if args[:2] == ("api", "--paginate"):
            return "\n".join(json.dumps(page) for page in pages)
        if args == ("api", "repos/o/r/releases/latest"):
            return json.dumps(by_id[7])
        if len(args) == 2 and args[0] == "api" and args[1].startswith("repos/o/r/releases/"):
            identifier = int(args[1].rsplit("/", 1)[1])
            return json.dumps(by_id[identifier])
        if (
            len(args) == 4
            and args[:3] == ("api", "--method", "DELETE")
            and args[3].endswith("/releases/2")
        ):
            raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 502")
        return ""

    monkeypatch.setattr(prune, "gh", gh)
    return calls


def test_cli_deletes_only_release_objects_and_continues_after_a_failure(
    github: list[tuple[str, ...]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert prune.main(["--repo", "o/r", "--keep", "3", "--protect", "v1.2.0", "--best-effort"]) == 0
    deletes = [call for call in github if "DELETE" in call]
    # v1.3.0, v1.1.0 (fails) and v1.0.0; v1.2.0 is protected.
    assert deletes == [
        ("api", "--method", "DELETE", "repos/o/r/releases/4"),
        ("api", "--method", "DELETE", "repos/o/r/releases/2"),
        ("api", "--method", "DELETE", "repos/o/r/releases/1"),
    ]
    assert not any("git/refs" in part for call in github for part in call)
    err = capsys.readouterr().err
    assert "v1.1.0" in err and "HTTP 502" in err


def test_cli_fails_on_errors_without_best_effort(github: list[tuple[str, ...]]) -> None:
    assert prune.main(["--repo", "o/r", "--keep", "3"]) == 1
    assert len([call for call in github if "DELETE" in call]) == 4


def test_cli_dry_run_deletes_nothing(
    github: list[tuple[str, ...]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert prune.main(["--repo", "o/r", "--dry-run"]) == 0
    assert not any("DELETE" in call for call in github)
    assert capsys.readouterr().out.splitlines() == [
        "would delete release v1.1.0 (2)",
        "would delete release v1.0.0 (1)",
    ]


def test_cli_listing_failure_is_a_warning_with_best_effort(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def gh(*args: str) -> str:
        raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 500")

    monkeypatch.setattr(prune, "gh", gh)
    assert prune.main(["--repo", "o/r", "--best-effort"]) == 0
    assert "HTTP 500" in capsys.readouterr().err
    assert prune.main(["--repo", "o/r"]) == 1


def test_protect_latest_aborts_pruning_when_latest_lookup_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[tuple[str, ...]] = []

    def gh(*args: str) -> str:
        calls.append(args)
        if args == ("api", "repos/o/r/releases/latest"):
            raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 503")
        raise AssertionError(f"unexpected gh call after latest lookup failed: {args}")

    monkeypatch.setattr(prune, "gh", gh)
    assert prune.main(["--repo", "o/r", "--protect-latest", "--best-effort"]) == 0
    assert calls == [("api", "repos/o/r/releases/latest")]
    assert "HTTP 503" in capsys.readouterr().err
    assert prune.main(["--repo", "o/r", "--protect-latest"]) == 1


def test_recheck_before_delete_skips_retagged_or_latest_release(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    items = [release(f"v1.{minor}.0", minor + 1) for minor in range(7)]
    latest_tag = "v1.6.0"
    deletes: list[str] = []

    def gh(*args: str) -> str:
        nonlocal latest_tag
        if args[:2] == ("api", "--paginate"):
            # Right after listing, v1.1.0 flips to Latest and v1.0.0 flips to prerelease.
            latest_tag = "v1.1.0"
            return json.dumps(items)
        if args == ("api", "repos/o/r/releases/latest"):
            return json.dumps({"tag_name": latest_tag})
        if args == ("api", "repos/o/r/releases/1"):
            return json.dumps(release("v1.0.0", 1, prerelease=True))
        if args[:3] == ("api", "--method", "DELETE"):
            deletes.append(args[3])
            return ""
        raise AssertionError(f"unexpected call: {args}")

    monkeypatch.setattr(prune, "gh", gh)
    assert prune.main(["--repo", "o/r", "--keep", "5", "--protect-latest", "--protect=-odd"]) == 0
    assert deletes == []
    err = capsys.readouterr().err
    assert "v1.1.0" in err and "v1.0.0" in err


def test_recheck_before_delete_skips_release_retagged_to_higher_version(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    items = [release(f"v1.{minor}.0", minor + 1) for minor in range(6)]
    deletes: list[str] = []

    def gh(*args: str) -> str:
        if args[:2] == ("api", "--paginate"):
            return json.dumps(items)
        if args == ("api", "repos/o/r/releases/latest"):
            return json.dumps({"tag_name": "v1.5.0"})
        if args == ("api", "repos/o/r/releases/1"):
            return json.dumps(release("v1.5.1", 1))
        if args[:3] == ("api", "--method", "DELETE"):
            deletes.append(args[3])
            return ""
        raise AssertionError(f"unexpected call: {args}")

    monkeypatch.setattr(prune, "gh", gh)
    assert prune.main(["--repo", "o/r", "--keep", "5", "--protect-latest"]) == 0
    assert deletes == []
    assert "tag changed" in capsys.readouterr().err
