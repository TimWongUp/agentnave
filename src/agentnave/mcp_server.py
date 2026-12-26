"""Agent-only STDIO MCP server entry point and compatibility exports."""

from mcp_types import ToolAnnotations

from agentnave.mcp_bots import bot_memory_action, start_bot
from agentnave.mcp_collab import send_to_agent, workspace_board
from agentnave.mcp_dispatch import start_agent
from agentnave.mcp_history import (
    clear_provider_cooldown,
    handoff,
    list_all,
    list_members,
    read_conversation,
    set_provider_cooldown,
)
from agentnave.mcp_isolated import isolated_dirs
from agentnave.mcp_library import specialist_library
from agentnave.mcp_prompts import answer_prompt
from agentnave.mcp_recommend import recommend_seat
from agentnave.mcp_rounds import decide_answers, run_round
from agentnave.mcp_run_card import (
    RUN_CARD_MIME_TYPE,
    RUN_CARD_RESOURCE_META,
    RUN_CARD_RESOURCE_URI,
    run_card_html,
    run_card_state,
)
from agentnave.mcp_runtime import (
    WAIT_SECONDS,
    Runtime,
    _Server,
    _unreceived,
    mcp,
    round_payload,
)
from agentnave.mcp_score import score
from agentnave.mcp_tasks import cancel, list_invocations, wait

__all__ = [
    "WAIT_SECONDS",
    "Runtime",
    "_Server",
    "_unreceived",
    "answer_prompt",
    "bot_memory_action",
    "cancel",
    "clear_provider_cooldown",
    "decide_answers",
    "handoff",
    "isolated_dirs",
    "list_all",
    "list_invocations",
    "list_members",
    "mcp",
    "read_conversation",
    "recommend_seat",
    "round_payload",
    "run_card_html",
    "run_card_state",
    "run_round",
    "score",
    "send_to_agent",
    "set_provider_cooldown",
    "specialist_library",
    "start_agent",
    "start_bot",
    "wait",
    "workspace_board",
]

mcp.tool(
    title="Start or resume CLI subagents",
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=True,
    ),
)(start_agent)

mcp.tool(
    title="Wait for tasks or rounds",
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    ),
)(wait)

mcp.tool(
    title="Answer a pending native CLI prompt",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
    ),
)(answer_prompt)

mcp.tool(
    title="Cancel a task or round",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
    ),
)(cancel)

mcp.tool(
    title="List invocations for the relay",
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    ),
)(list_invocations)

mcp.tool(
    name="list",
    title="List handles and saved conversations",
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    ),
)(list_all)

mcp.tool(
    title="Read configured members",
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    ),
)(list_members)

mcp.tool(
    title="Recommend one of your own seats for a task",
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    ),
)(recommend_seat)

mcp.tool(
    title="Freeze a CLI until a set time",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
    ),
)(set_provider_cooldown)

mcp.tool(
    title="Clear a CLI cooldown",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    ),
)(clear_provider_cooldown)

mcp.tool(
    title="Run a meeting round",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
    ),
)(run_round)

mcp.tool(
    title="Publish answers under review or keep them private",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    ),
)(decide_answers)

mcp.tool(
    title="Hand off a workspace to another supervisor",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
    ),
)(handoff)

mcp.tool(
    title="Read a saved conversation",
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    ),
)(read_conversation)

mcp.tool(
    title="List or release isolated worktrees",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False
    ),
)(isolated_dirs)

mcp.tool(
    title="List or propose specialist skills and local MCPs",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
    ),
)(specialist_library)

mcp.tool(
    title="Queue, steer, reply to worker ask, or cancel queue on a running task",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
    ),
)(send_to_agent)

mcp.tool(
    title="Start or resume a configured Bot",
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=True,
    ),
)(start_bot)

mcp.tool(
    title="Inspect, review, promote, import, or consolidate Bot memory",
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=True,
    ),
)(bot_memory_action)

mcp.tool(
    title="Read or curate tiered workspace facts",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
    ),
)(workspace_board)

mcp.tool(
    title="Score text or local images, audio, video or PDFs with the decision engine",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    ),
)(score)

mcp.tool(
    title="Read-only status refresh for an active AGN run card",
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    ),
)(run_card_state)

mcp.resource(
    RUN_CARD_RESOURCE_URI,
    name="agn-run-card",
    title="AGN Run Card",
    description="Interactive status card for AgentNave start_agent runs.",
    mime_type=RUN_CARD_MIME_TYPE,
    meta=RUN_CARD_RESOURCE_META,
)(run_card_html)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
