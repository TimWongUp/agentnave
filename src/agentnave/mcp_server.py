"""Agent-only STDIO MCP server entry point and compatibility exports."""

from mcp_types import ToolAnnotations

from agentnave.mcp_bots import bot_memory_action, start_bot
from agentnave.mcp_collab import send_to_agent, workspace_board
from agentnave.mcp_dispatch import start_agent
from agentnave.mcp_history import (
    _handoff_conversations,
    _workspace_label,
    clear_provider_cooldown,
    handoff,
    list_all,
    list_members,
    read_conversation,
)
from agentnave.mcp_isolated import isolated_dirs
from agentnave.mcp_library import specialist_library
from agentnave.mcp_prompts import answer_prompt
from agentnave.mcp_recommend import recommend_seat
from agentnave.mcp_rounds import (
    _WORKSPACE_ID,
    ReviewReceipt,
    _add_started,
    _open_show,
    _retry_seats,
    decide_answers,
    run_round,
)
from agentnave.mcp_runtime import (
    _CHAT_TOOLS,
    _HIDDEN_TOOLS,
    _TITLE_WIDE_RANGES,
    ACCESS,
    EXCLUDED_PROVIDERS,
    HOST,
    PROVIDER_OPTIONS,
    PROVIDER_SELECTION,
    TITLE_WIDTH,
    WAIT_SECONDS,
    GroupSeatSpec,
    ManagerModel,
    ManagerSessionId,
    Runtime,
    _check_arguments,
    _committed_payload,
    _conversations,
    _lifespan,
    _manager,
    _read_excluded_providers,
    _rejected,
    _review_map,
    _Server,
    _short_title,
    _unknown_handle,
    _unreceived,
    finished_payload,
    invocation_request_error,
    mcp,
    round_payload,
    started_payload,
    update_payload,
)
from agentnave.mcp_score import score
from agentnave.mcp_tasks import (
    _invocation_items,
    _known_invocation,
    _known_round,
    _ready_handles,
    cancel,
    list_invocations,
    wait,
)

__all__ = [
    "_handoff_conversations",
    "_workspace_label",
    "clear_provider_cooldown",
    "handoff",
    "isolated_dirs",
    "specialist_library",
    "list_all",
    "list_members",
    "read_conversation",
    "_WORKSPACE_ID",
    "ReviewReceipt",
    "_add_started",
    "_open_show",
    "_retry_seats",
    "decide_answers",
    "run_round",
    "_CHAT_TOOLS",
    "_HIDDEN_TOOLS",
    "_TITLE_WIDE_RANGES",
    "ACCESS",
    "EXCLUDED_PROVIDERS",
    "HOST",
    "PROVIDER_SELECTION",
    "TITLE_WIDTH",
    "WAIT_SECONDS",
    "GroupSeatSpec",
    "ManagerModel",
    "ManagerSessionId",
    "Runtime",
    "_check_arguments",
    "_committed_payload",
    "_conversations",
    "_lifespan",
    "_manager",
    "_read_excluded_providers",
    "_rejected",
    "_review_map",
    "_Server",
    "_short_title",
    "_unknown_handle",
    "_unreceived",
    "finished_payload",
    "invocation_request_error",
    "mcp",
    "round_payload",
    "started_payload",
    "update_payload",
    "PROVIDER_OPTIONS",
    "_invocation_items",
    "_known_invocation",
    "_known_round",
    "_ready_handles",
    "answer_prompt",
    "bot_memory_action",
    "recommend_seat",
    "score",
    "send_to_agent",
    "cancel",
    "list_invocations",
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


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
