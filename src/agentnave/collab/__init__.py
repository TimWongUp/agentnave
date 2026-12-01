"""Layer-2 controlled collaboration primitives (ADR-0143)."""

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
