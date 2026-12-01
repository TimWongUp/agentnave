"""Layer-2 controlled collaboration primitives (ADR-0143).

Keep top-level imports stdlib-only so `python -S -m agentnave.collab.worker_cli`
runs without any third-party packages installed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agentnave.collab.dropbox import MAIL_DIR_NAME
    from agentnave.collab.mail_db import MAIL_DB_NAME, MAIL_SCHEMA_VERSION, MailDB
    from agentnave.collab.queue import TurnQueue

__all__ = [
    "MAIL_DB_NAME",
    "MAIL_DIR_NAME",
    "MAIL_SCHEMA_VERSION",
    "MailDB",
    "TurnQueue",
]


def __getattr__(name: str) -> Any:
    if name == "MAIL_DIR_NAME":
        from agentnave.collab.dropbox import MAIL_DIR_NAME

        return MAIL_DIR_NAME
    if name in ("MAIL_DB_NAME", "MAIL_SCHEMA_VERSION", "MailDB"):
        from agentnave.collab import mail_db

        return getattr(mail_db, name)
    if name == "TurnQueue":
        from agentnave.collab.queue import TurnQueue

        return TurnQueue
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
