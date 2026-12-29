"""Check the installed STDIO launcher and saved history listing.

Usage: python verify_install.py <agentnave-mcp> [legacy-studio-launcher]
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp import Client, StdioServerParameters
from mcp.types import TextResourceContents

RUN_CARD_MIME = "text/html;profile=mcp-app"

TOOLS = [
    "start_agent",
    "wait",
    "answer_prompt",
    "cancel",
    "list",
    "list_members",
    "set_provider_cooldown",
    "clear_provider_cooldown",
    "run_round",
    "decide_answers",
    "handoff",
    "read_conversation",
    "isolated_dirs",
    "specialist_library",
    "send_to_agent",
    "workspace_board",
    "score",
    "run_card_state",
]


# Windows reuses PIDs and never updates ParentProcessId, so a process older than the
# one now holding its parent's PID is unrelated and must not count as a descendant.
_WINDOWS_LISTENERS = """
$ids = @({pid}); $all = Get-CimInstance Win32_Process
$created = @{{}}; foreach ($p in $all) {{ $created[$p.ProcessId] = $p.CreationDate }}
do {{
  $new = @($all | Where-Object {{ $ids -contains $_.ParentProcessId -and $ids -notcontains $_.ProcessId -and $_.CreationDate -ge $created[$_.ParentProcessId] }} | ForEach-Object {{ $_.ProcessId }})
  $ids += $new
}} while ($new.Count)
@(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object {{ $ids -contains $_.OwningProcess -and $_.OwningProcess -ne {pid} }}).Count
"""


def _listening() -> bool:
    """Whether a server process started by this script listens on TCP."""
    if os.name == "nt":
        count = subprocess.run(
            ["powershell", "-NoProfile", "-Command", _WINDOWS_LISTENERS.format(pid=os.getpid())],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return int(count.strip()) > 0
    pids: list[str] = []
    parents = [str(os.getpid())]
    while parents:  # launchers may start the server as a grandchild
        parents = subprocess.run(
            ["pgrep", "-P", ",".join(parents)], capture_output=True, text=True
        ).stdout.split()
        pids += parents
    return any(
        subprocess.run(
            ["lsof", "-a", "-p", pid, "-iTCP", "-sTCP:LISTEN", "-t"], capture_output=True
        ).stdout.strip()
        for pid in pids
    )


async def _check(launcher: str, home: Path) -> None:
    env = {key: value for key, value in os.environ.items() if key != "AGENTNAVE_DATA_DIR"}
    env.update(HOME=str(home), USERPROFILE=str(home))
    async with Client(StdioServerParameters(command=launcher, env=env, cwd=home)) as client:
        tools = (await client.list_tools()).tools
        names = [tool.name for tool in tools]
        assert names == TOOLS, names
        assert not any(home.iterdir()), f"{launcher} wrote files before any request"
        assert not _listening(), f"{launcher} listens before a request"
        resources = (await client.list_resources()).resources
        start_meta = next(tool.meta for tool in tools if tool.name == "start_agent") or {}
        card_uri = start_meta["ui"]["resourceUri"]
        card_resource = next((res for res in resources if str(res.uri) == card_uri), None)
        assert card_resource is not None, [str(res.uri) for res in resources]
        assert card_resource.mime_type == RUN_CARD_MIME, card_resource.mime_type
        read_card = await client.read_resource(card_uri)
        assert read_card.contents, "empty run card resource"
        first = read_card.contents[0]
        assert first.mime_type == RUN_CARD_MIME, first.mime_type
        assert isinstance(first, TextResourceContents) and "card-host" in first.text
        digest = hashlib.sha256(first.text.encode("utf-8")).hexdigest()[:8]
        assert card_uri == f"ui://agn/run-card-{digest}.html", card_uri
        assert not any(home.iterdir()), f"{launcher} wrote files while reading run card resource"
        assert not _listening(), f"{launcher} listens after reading run card resource"
        opened = await client.call_tool("list", {"scope": "all"})
        assert not opened.is_error, opened.content
        assert not _listening(), "history listing started a TCP listener"


async def main(launcher: str, *legacy_launchers: str) -> None:
    for legacy in legacy_launchers:
        assert not Path(legacy).exists(), f"legacy launcher still installed: {legacy}"
    import agentnave

    package_root = Path(agentnave.__file__).resolve().parent
    assert (package_root / "run_card.html").is_file(), "missing bundled run_card.html"
    skills = package_root / "skills"
    assert (skills / "agn-manager/SKILL.md").is_file(), "missing bundled agn-manager"
    assert (skills / "agn-swarm/SKILL.md").is_file(), "missing bundled agn-swarm"
    assert (skills / "agn-meeting/SKILL.md").is_file(), "missing bundled agn-meeting"
    assert (skills / "agn-review/SKILL.md").is_file(), "missing bundled agn-review"
    assert (skills / "agn-handoff/SKILL.md").is_file(), "missing bundled agn-handoff"
    assert (skills / "agn-dream/SKILL.md").is_file(), "missing bundled agn-dream"
    assert (skills / "agn-score/SKILL.md").is_file(), "missing bundled agn-score"
    assert (skills / "agn-setup/SKILL.md").is_file(), "missing bundled agn-setup"
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory)
        await _check(launcher, home)
    print("installed launcher verified")


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
