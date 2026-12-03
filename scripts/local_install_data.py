"""Studio data snapshots and SQLite version checks for local_install.py."""

from __future__ import annotations

import filecmp
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

TRANSIENT = {"locks", "live", "connections", "account-slots"}
SQLITE_HEADER_MAGIC = b"SQLite format 3\x00"


def copy_database(source: Path, target: Path) -> None:
    uri = f"file:{quote(os.path.abspath(source), safe='/')}?mode=rw"
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        # Cleanly closed WAL databases have no -shm file, so sqlite3 -readonly fails with
        # SQLITE_CANTOPEN. Use URI mode=rw (never creates a missing file) with query_only instead.
        subprocess.run(
            (
                "/usr/bin/sqlite3",
                "-nofollow",
                "-cmd",
                ".timeout 5000",
                "-cmd",
                "PRAGMA query_only = ON",
                "--",
                uri,
                ".backup copy.db",
            ),
            cwd=staging,
            check=True,
        )
        os.replace(Path(staging) / "copy.db", target)


def raise_walk_error(error: OSError) -> None:
    raise error


def saved_files(root: Path) -> Iterator[Path]:
    if not root.exists():
        return
    for directory, entries, files in root.walk(on_error=raise_walk_error):
        entries[:] = [
            name
            for name in entries
            if not (Path(directory) == root and name in TRANSIENT)
            and not (Path(directory) / name).is_symlink()
        ]
        for name in files:
            source = Path(directory) / name
            if name.endswith((".db-wal", ".db-shm", ".db-journal")) or source.is_symlink():
                continue
            if source.is_file():
                yield source


def snapshot_data(root: Path, target: Path) -> None:
    target.mkdir(mode=0o700)
    for source in saved_files(root):
        destination = target / source.relative_to(root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.suffix == ".db":
            copy_database(source, destination)
        else:
            shutil.copy2(source, destination)


def db_versions(snapshot: Path) -> dict[str, int]:
    # PRAGMA user_version is the big-endian header field at offset 60. A .backup copy holds every
    # committed page, while opening a WAL copy read-only would fail without its -shm file.
    versions: dict[str, int] = {}
    for path in saved_files(snapshot):
        if path.suffix == ".db":
            with path.open("rb") as file:
                header = file.read(64)
            if len(header) < 64 or header[:16] != SQLITE_HEADER_MAGIC:
                raise ValueError(f"SQLite 数据库文件头无效：{path}")
            versions[path.relative_to(snapshot).as_posix()] = int.from_bytes(header[60:64])
    return versions


def data_changes(current: Path, backup: Path) -> list[str]:
    current_paths = {p.relative_to(current) for p in saved_files(current)}
    backup_paths = {p.relative_to(backup) for p in saved_files(backup)}
    return sorted(
        path.as_posix()
        for path in current_paths | backup_paths
        if path not in current_paths
        or path not in backup_paths
        or not filecmp.cmp(current / path, backup / path, shallow=False)
    )
