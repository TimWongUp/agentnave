"""Generic ACP helper CLI entry point: ``python -m agentnave.acp_core -- <acp-cli> [args...]``."""

from __future__ import annotations

import argparse
import os
from typing import cast

from agentnave.acp_core.prompts import PermissionPolicy
from agentnave.acp_core.protocol import TURN_OPTIONS
from agentnave.acp_core.runner import emit, serve
from agentnave.native_prompts import mask_secrets


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--one-shot", action="store_true", help="Run a single turn and exit (default)"
    )
    modes.add_argument("--keep-alive", action="store_true", help="Keep session alive across turns")
    parser.add_argument(
        "--permission-mode",
        choices=("ask", "allow_all", "deny_all"),
        default="ask",
        help="How to handle ACP session/request_permission calls",
    )
    parser.add_argument(
        "--resume-method",
        default="session/load",
        help="ACP JSON-RPC method used when resuming an existing session_id",
    )
    parser.add_argument(
        "--turn-option",
        action="append",
        choices=TURN_OPTIONS,
        default=None,
        help="Allowed per-turn configuration options (defaults to all standard ACP options)",
    )
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("provide the ACP CLI command after --")
    strict_options = args.turn_option is not None
    allowed = (
        frozenset(args.turn_option) if args.turn_option is not None else frozenset(TURN_OPTIONS)
    )
    try:
        status = serve(
            command,
            allowed,
            bool(args.keep_alive),
            permission_policy=cast(PermissionPolicy, args.permission_mode),
            resume_method=args.resume_method,
            strict_options=strict_options,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        emit({"event": "result", "result": {"status": "FAILED", "error": mask_secrets(str(exc))}})
        status = 1
    # The reader for the supervisor's stdin can still be blocked inside its buffered read.
    os._exit(status)


if __name__ == "__main__":
    main()
