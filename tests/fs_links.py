"""Filesystem link helpers for cross-platform tests."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def link_dir(link: Path, target: Path) -> None:
    """Create a directory link without requiring symlink privilege on Windows."""
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
        )
    else:
        link.symlink_to(target, target_is_directory=True)
