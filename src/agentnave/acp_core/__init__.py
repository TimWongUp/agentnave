"""Generic ACP (Agent Client Protocol) core client package.

Shared JSON-RPC 2.0 transport, protocol handshake, permission/form bridging,
outcome/usage extraction, and session loop for ACP-compatible CLIs.
"""

from __future__ import annotations

from agentnave.acp_core.connection import (
    LINE_LIMIT,
    AuthenticationError,
    Connection,
    Frame,
    Message,
    RpcError,
    Source,
    obj,
    objects,
    response,
)
from agentnave.acp_core.outcome import (
    Tool,
    classify_failure,
    extract_usage,
    reset_at,
    tool_category,
    tool_name,
)
from agentnave.acp_core.prompts import Emit, FormField, PermissionPolicy, Prompts, Reply
from agentnave.acp_core.protocol import (
    TURN_OPTIONS,
    configure,
    current_model,
    current_model_effort,
    initialize,
    open_session,
)
from agentnave.acp_core.runner import (
    NullTurnHooks,
    SteerState,
    Turn,
    TurnHooks,
    cancel_turn,
    check_turn,
    emit,
    emit_steer_ack,
    next_turn,
    reject_startup_steer,
    run_turn,
    serve,
)

__all__ = [
    "AuthenticationError",
    "Connection",
    "Emit",
    "FormField",
    "Frame",
    "LINE_LIMIT",
    "Message",
    "NullTurnHooks",
    "PermissionPolicy",
    "Prompts",
    "Reply",
    "RpcError",
    "Source",
    "SteerState",
    "TURN_OPTIONS",
    "Tool",
    "Turn",
    "TurnHooks",
    "cancel_turn",
    "check_turn",
    "classify_failure",
    "configure",
    "current_model",
    "current_model_effort",
    "emit",
    "emit_steer_ack",
    "extract_usage",
    "initialize",
    "next_turn",
    "obj",
    "objects",
    "open_session",
    "reject_startup_steer",
    "reset_at",
    "response",
    "run_turn",
    "serve",
    "tool_category",
    "tool_name",
]
