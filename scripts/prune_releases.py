"""Keep only the newest N published stable GitHub Releases; git tags are never deleted."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from typing import cast

STABLE_TAG = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")


def stable_version(release: Mapping[str, object]) -> tuple[int, int, int] | None:
    """Semver tuple for a published stable release, or None when it must never be pruned."""
    tag = release.get("tag_name")
    if release.get("draft") is not False or release.get("prerelease") is not False:
        return None
    if not isinstance(tag, str) or not (match := STABLE_TAG.fullmatch(tag)):
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def release_id(release: Mapping[str, object]) -> int | None:
    value = release.get("id")
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def select_releases_to_prune(
    releases: Iterable[Mapping[str, object]],
    *,
    keep: int = 5,
    protected_tags: Iterable[str] = (),
) -> list[Mapping[str, object]]:
    """Return the stable releases past the newest `keep` versions, oldest last.

    A release without a usable id still holds its rank but is never returned; one id listed twice
    (pages overlapping while releases change) counts once.
    """
    if keep < 1:
        raise ValueError("keep must be at least 1")
    protected = set(protected_tags)
    seen: set[int] = set()
    ranked: list[tuple[tuple[int, int, int], Mapping[str, object]]] = []
    for release in releases:
        if (version := stable_version(release)) is None:
            continue
        identifier = release_id(release)
        if identifier is not None:
            if identifier in seen:
                continue
            seen.add(identifier)
        ranked.append((version, release))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [
        release
        for _, release in ranked[keep:]
        if release_id(release) is not None and release.get("tag_name") not in protected
    ]


def gh(*args: str) -> str:
    return subprocess.run(("gh", *args), check=True, capture_output=True, text=True).stdout


def list_releases(repo: str) -> list[Mapping[str, object]]:
    output = gh("api", "--paginate", f"repos/{repo}/releases?per_page=100")
    # --paginate prints one JSON array per page, back to back.
    decoder = json.JSONDecoder()
    releases: list[Mapping[str, object]] = []
    position = 0
    while (position := _skip_space(output, position)) < len(output):
        page, position = decoder.raw_decode(output, position)
        if not isinstance(page, list):
            raise ValueError("unexpected releases page")
        releases.extend(cast(list[Mapping[str, object]], [i for i in page if isinstance(i, dict)]))
    return releases


def latest_release_tag(repo: str) -> str:
    """Fetch the current Latest release tag; raises if unavailable so pruning does not guess."""
    output = gh("api", f"repos/{repo}/releases/latest")
    data = json.loads(output)
    if not isinstance(data, dict) or not isinstance(tag := data.get("tag_name"), str) or not tag:
        raise ValueError("unexpected latest release payload")
    return tag


def get_release(repo: str, identifier: int) -> Mapping[str, object]:
    output = gh("api", f"repos/{repo}/releases/{identifier}")
    data = json.loads(output)
    if not isinstance(data, dict):
        raise ValueError("unexpected release payload")
    return cast(Mapping[str, object], data)


def _skip_space(text: str, position: int) -> int:
    while position < len(text) and text[position].isspace():
        position += 1
    return position


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _still_prunable(
    repo: str,
    identifier: int,
    expected_tag: str,
    protected: set[str],
    *,
    protect_latest: bool,
) -> tuple[bool, str | None]:
    """Re-verify a release right before DELETE.

    Workflow runs are serialized by the `publish-release` concurrency group (`queue: max`), and
    re-checking guards against state/tag changes made before DELETE. GitHub's DELETE release API
    has no conditional precondition, so manual edits made outside this workflow in the moment
    between this check and DELETE remain an inherent API limit.
    """
    if protect_latest and latest_release_tag(repo) == expected_tag:
        return False, "now marked Latest"
    fresh = get_release(repo, identifier)
    if stable_version(fresh) is None:
        return False, "no longer a published stable release"
    fresh_tag = fresh.get("tag_name")
    if fresh_tag != expected_tag:
        return False, f"tag changed from {expected_tag!r} to {fresh_tag!r}"
    if fresh_tag in protected or (protect_latest and latest_release_tag(repo) == fresh_tag):
        return False, f"tag {fresh_tag!r} is protected"
    return True, None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GH_REPO"), help="owner/name")
    parser.add_argument("--keep", type=positive, default=5)
    parser.add_argument("--protect", action="append", default=[], metavar="TAG")
    parser.add_argument(
        "--protect-latest",
        action="store_true",
        help="fetch repos/<repo>/releases/latest and abort pruning if it cannot be verified",
    )
    parser.add_argument("--dry-run", action="store_true", help="only print what would be deleted")
    parser.add_argument(
        "--best-effort", action="store_true", help="warn on API failures and exit 0"
    )
    args = parser.parse_args(argv)
    if not args.repo:
        parser.error("--repo or GH_REPO is required")
    failed = 0 if args.best_effort else 1
    protected = {tag for tag in args.protect if tag}
    if args.protect_latest:
        try:
            protected.add(latest_release_tag(args.repo))
        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            print(
                f"warning: could not verify Latest release, skipping prune: {_describe(exc)}",
                file=sys.stderr,
            )
            return failed
    try:
        releases = list_releases(args.repo)
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        print(f"warning: could not list releases: {_describe(exc)}", file=sys.stderr)
        return failed
    errors = 0
    for release in select_releases_to_prune(releases, keep=args.keep, protected_tags=protected):
        tag = str(release["tag_name"])
        identifier = release_id(release)
        assert identifier is not None
        if args.dry_run:
            print(f"would delete release {tag} ({identifier})")
            continue
        try:
            ok, reason = _still_prunable(
                args.repo, identifier, tag, protected, protect_latest=args.protect_latest
            )
            if not ok:
                print(f"skipped release {tag} ({identifier}): {reason}", file=sys.stderr)
                continue
            gh("api", "--method", "DELETE", f"repos/{args.repo}/releases/{identifier}")
        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            errors += 1
            print(f"warning: could not delete release {tag}: {_describe(exc)}", file=sys.stderr)
            continue
        print(f"deleted release {tag} ({identifier}); its tag stays")
    return failed if errors else 0


def _describe(exc: BaseException) -> str:
    if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
        return str(exc.stderr).strip()
    return str(exc)


if __name__ == "__main__":
    raise SystemExit(main())
