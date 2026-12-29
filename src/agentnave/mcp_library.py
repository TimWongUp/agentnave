"""The public specialist skill and local MCP library tool."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from agentnave.library import (
    MAX_NEW_BOTS,
    LibraryConfigError,
    LibraryMcp,
    LibrarySkill,
    ProposalBotAssignment,
    ProposalNewBot,
    create_proposal,
    library_snapshot_for_agent,
)
from agentnave.mcp_runtime import HOST, Runtime
from agentnave.members import data_root


async def specialist_library(
    action: Annotated[
        Literal["list", "propose"], Field(description="list the library or submit a proposal")
    ],
    summary: Annotated[
        str | None, Field(default=None, max_length=300, description="proposal summary")
    ] = None,
    skills: Annotated[
        list[LibrarySkill] | None,
        Field(default=None, max_length=256, description="skills to add or update"),
    ] = None,
    mcps: Annotated[
        list[LibraryMcp] | None,
        Field(default=None, max_length=128, description="local stdio MCPs without secret values"),
    ] = None,
    bot_assignments: Annotated[
        list[ProposalBotAssignment] | None,
        Field(default=None, max_length=256, description="specialist skill and MCP assignments"),
    ] = None,
    new_bots: Annotated[
        list[ProposalNewBot] | None,
        Field(default=None, max_length=MAX_NEW_BOTS, description="specialists to create"),
    ] = None,
    *,
    ctx: Context[Runtime],
) -> dict[str, Any]:
    """List the specialist library or propose additions the user confirms in the App.

    `list` also returns `inventory`: the path and counts of the App's JSON list, refreshed every
    half hour, of the skills and MCP servers each CLI and account already has (versions told
    apart by fingerprint) and where each specialist seat's CLI keeps its own skills folder and
    MCP config. Read or search that file, then the files it names, before acting. For what a specialist needs: 1) its seat's CLI and account
    already has a fitting version: nothing to do; 2) missing, for this specialist only, and a
    local skill or local stdio MCP the same on every CLI: propose it; 3) shared by the whole
    account, a remote MCP, or a version or config one CLI needs: ask the user, then install it
    into that CLI and account's own skills folder or MCP config yourself.

    When asked to create a specialist, infer name, unused English id and duty. Ask once only
    if the duty is unclear. Honor requested account, model, effort and habits; report unavailable
    requests. Check list_members() for host and bots, then list_members(provider="all") for task
    availability by CLI/account/model. Prefer your current CLI and known account (login isn't
    identified; omit account for default), then the task default model or first usable model.
    If unavailable or unknown, take the first usable combination and explain substitutions.
    Check selectable_models. On T3 query each provider instead of "all": meeting rows cannot
    verify task availability or defaults. Prefer known settings or first selectable combination,
    disclosing uncertainty. Report if none. Propose directly in new_bots with a fixed seat,
    recommending skills and MCPs in bot_assignments under the same id in the user's language.
    Wait for the user to click Approve & apply in the App before dispatch.
    """
    del ctx
    root = data_root()
    if action == "list":
        if (
            summary is not None
            or skills is not None
            or mcps is not None
            or bot_assignments is not None
            or new_bots is not None
        ):
            raise ToolError("specialist_library list accepts only action=list")
        try:
            return library_snapshot_for_agent(root)
        except LibraryConfigError as exc:
            raise ToolError(str(exc)) from None
    if not summary or not summary.strip():
        raise ToolError("summary is required for specialist_library propose")
    try:
        return create_proposal(
            root,
            source_host=HOST.name or "agent",
            summary=summary,
            skills=skills,
            mcps=mcps,
            bot_assignments=bot_assignments,
            new_bots=new_bots,
        )
    except LibraryConfigError as exc:
        raise ToolError(str(exc)) from None


__all__ = ["specialist_library"]
